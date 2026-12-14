from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Mapping
from ipaddress import ip_address
from time import monotonic, perf_counter
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from core.events import EventBus
from core.models import (
    AgentId,
    DataSourceType, DomainRouteObservation, DomainRoutingConsistency, DualChannelComparison,
    GatewayProbeResult, GatewayStatus, IPPureInfo, IPType, NetworkProbeReport, ProxyDetectResult,
    RoutingConsistencyStatus, RoutingMode,
)
from core.proxy_detect import ProxyDetector, normalize_proxy_url

IPPURE_URL = "https://my.ippure.com/v1/info"
IPAPI_IS_URL = "https://api.ipapi.is/"
IP_API_URL = (
    "http://ip-api.com/json/?fields=status,message,country,countryCode,regionName,"
    "city,timezone,isp,org,as,hosting,proxy,mobile,query"
)
IPINFO_URL = "https://ipinfo.io/json"
TRACE_URL = "https://1.1.1.1/cdn-cgi/trace"
IPIFY_URL = "https://api.ipify.org?format=json"
AUTH_OPENAI_URL = "https://auth.openai.com/"
OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
CHATGPT_URL = "https://chatgpt.com/"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_WEB_URL = "https://claude.ai/"
DEEPSEEK_MODELS_URL = "https://api.deepseek.com/v1/models"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

_IPPURE_TIMEOUT = httpx.Timeout(10.0, connect=6.0)
_IPPURE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
_GATEWAY_SCORE_PENALTIES = {
    GatewayStatus.HIGH_LATENCY: 8.0,
    GatewayStatus.RATE_LIMITED: 15.0,
    GatewayStatus.CF_CHALLENGED: 25.0,
    GatewayStatus.GEO_RESTRICTED: 40.0,
    GatewayStatus.UNREACHABLE: 40.0,
}
_EXPLICIT_MODES = frozenset({
    RoutingMode.SYSTEM_PROXY, RoutingMode.ENV_PROXY, RoutingMode.MANUAL_PROXY,
})
_CHALLENGE_MARKERS = (
    "just a moment", "cf-turnstile", "challenges.cloudflare.com", "_cf_chl_opt",
)


def _challenge_marker(response: httpx.Response) -> str | None:
    mitigated = response.headers.get("cf-mitigated", "").strip().casefold()
    if mitigated == "challenge":
        return "cf-mitigated: challenge"
    try:
        body = response.text.casefold()
    except httpx.ResponseNotRead:
        return None
    is_html = "html" in response.headers.get("content-type", "").casefold()
    if is_html or body.lstrip("\ufeff \t\r\n").startswith("<"):
        return next((marker for marker in _CHALLENGE_MARKERS if marker in body), None)
    return None


def detect_cloudflare_challenge(response: httpx.Response) -> str | None:
    marker = _challenge_marker(response)
    if marker:
        return f"Cloudflare challenge (HTTP {response.status_code}, {marker})"
    if response.status_code in {403, 429, 503} and (
        "cloudflare" in response.headers.get("server", "").casefold()
        or "cf-mitigated" in response.headers
    ):
        return f"Cloudflare blocked IPPure (HTTP {response.status_code})"
    return None


def _proxy_for_httpx(proxy_url: str | None) -> str | httpx.Proxy | None:
    if not proxy_url:
        return None
    url = normalize_proxy_url(proxy_url)
    if url.startswith("socks5h://"):
        try:
            return httpx.Proxy(url)
        except ValueError:
            # HTTPX 0.27 accepts the socks5 spelling. HTTPCore still sends the
            # destination hostname in the SOCKS5 CONNECT request.
            return httpx.Proxy(url.replace("socks5h://", "socks5://", 1))
    return url


def _ip(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(ip_address(value.strip()))
    except ValueError:
        return None


def _asn(value: Any) -> int | None:
    match = re.match(r"^(?:AS)?([0-9]+)(?:\s|$)", str(value).strip(), re.IGNORECASE)
    if match is None:
        return None
    try:
        return int(match[1])
    except ValueError:
        return None


def _text(*values: Any) -> str | None:
    return next((value.strip() for value in values if isinstance(value, str) and value.strip()), None)


def _country_code(*values: Any) -> str | None:
    code = _text(*values)
    return code.upper() if code and re.fullmatch(r"[a-zA-Z]{2}", code) else None


def _object(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _risk_level(fraud_score: float) -> Literal["safe", "low", "medium", "high"]:
    if fraud_score <= 25:
        return "safe"
    if fraud_score <= 50:
        return "low"
    return "medium" if fraud_score <= 70 else "high"


def compute_ip_composite_score(
    ippure: IPPureInfo, dual_channel: DualChannelComparison, api_gateway: GatewayProbeResult,
    domain_routing: DomainRoutingConsistency | None = None, vendor_gateway: GatewayProbeResult | None = None,
) -> float:
    """Score the observed exit, route consistency, and API gateway availability."""
    if ippure.ip is None:
        return 0.0

    score = 100.0 - ippure.fraud_score
    if ippure.ip_type is IPType.RESIDENTIAL_ISP and ippure.is_native is True:
        score += 5.0
    if ippure.ip_type is IPType.DATACENTER_IDC:
        score -= 12.0
    if ippure.is_native is False:
        score -= 8.0
    if dual_channel.proxy_effective is False:
        score -= 25.0
    score -= _GATEWAY_SCORE_PENALTIES.get((vendor_gateway or api_gateway).status, 0.0)
    score = min(100.0, score)
    if domain_routing is not None and domain_routing.status is RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK:
        score -= 20.0
    return round(max(0.0, score), 1)


def _parse_ippure(data: Mapping[str, Any]) -> IPPureInfo:
    ip = _ip(data.get("ip"))
    raw_score = next((data[key] for key in ("fraudScore", "fraud_score", "score")
                      if data.get(key) is not None), None)
    if not ip or raw_score is None or isinstance(raw_score, bool):
        raise ValueError("IPPure response is missing an IP or fraud score")
    try:
        score = float(raw_score)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("IPPure returned an invalid fraud score") from None
    if not math.isfinite(score) or not 0 <= score <= 100:
        raise ValueError("IPPure returned a fraud score outside 0..100")

    broadcast = data.get("isBroadcast")
    if data.get("isDataCenter") is True:
        ip_type = IPType.DATACENTER_IDC
    elif data.get("isResidential") is True:
        ip_type = IPType.RESIDENTIAL_ISP
    else:
        ip_type = IPType.UNKNOWN

    tags = [key for key, flag in (
        ("proxy", "isProxy"), ("vpn", "isVpn"), ("tor", "isTor"), ("broadcast", "isBroadcast"),
    ) if data.get(flag) is True]
    if isinstance(data.get("proxyTags"), list):
        tags.extend(tag for tag in data["proxyTags"] if isinstance(tag, str) and tag)
    return IPPureInfo(
        ip=ip, fraud_score=score, purity_score=round(100.0 - score, 1),
        risk_level=_risk_level(score), is_native=not broadcast if isinstance(broadcast, bool) else None,
        ip_type=ip_type, proxy_tags=list(dict.fromkeys(tags)), asn=_asn(data.get("asn")),
        as_org=_text(data.get("asOrganization"), data.get("org")),
        country=_text(data.get("country")), country_code=_country_code(data.get("countryCode")),
        region=_text(data.get("region")), city=_text(data.get("city")),
        timezone=_text(data.get("timezone")), data_source=DataSourceType.IPPURE_API,
    )


def _estimated(
    ip: str | None, score: float, source: DataSourceType, confidence: float, reason: str,
    **fields: Any,
) -> IPPureInfo:
    score = min(100.0, max(0.0, score))
    return IPPureInfo(
        ip=ip, fraud_score=score, purity_score=round(100.0 - score, 1),
        risk_level=_risk_level(score), data_source=source, is_estimated=True,
        source_confidence=confidence, fallback_reason=reason, **fields,
    )


async def _get_json(client: httpx.AsyncClient, url: str) -> Mapping[str, Any]:
    try:
        response = await client.get(url)
        response.raise_for_status()
        return _object(response.json())
    except (httpx.HTTPError, ValueError, RecursionError):
        return {}


async def _get_trace(client: httpx.AsyncClient) -> tuple[str | None, str | None]:
    try:
        response = await client.get(TRACE_URL)
        response.raise_for_status()
    except (httpx.HTTPError, ValueError):
        return None, None
    fields = _trace_fields(response.text)
    return _ip(fields.get("ip")), _country_code(fields.get("loc"))


def _trace_fields(body: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in body.splitlines() if "=" in line)


async def _observe_domain(
    client: httpx.AsyncClient, domain: str, gateway: GatewayProbeResult,
) -> DomainRouteObservation:
    observation = DomainRouteObservation(
        domain=domain, gateway_status=gateway.status, edge_pop=gateway.edge_pop,
        cf_ray=gateway.cf_ray, cf_mitigated=gateway.cf_mitigated,
    )
    try:
        response = await client.get(f"https://{domain}/cdn-cgi/trace")
        response.raise_for_status()
        if _challenge_marker(response):
            observation.error = "Cloudflare challenge on trace"
            return observation
    except httpx.HTTPStatusError as exc:
        observation.error = f"Trace HTTP {exc.response.status_code}"
        return observation
    except (httpx.HTTPError, ValueError) as exc:
        observation.error = f"Trace request failed ({type(exc).__name__})"
        return observation

    fields = _trace_fields(response.text)
    observation.egress_ip = _ip(fields.get("ip"))
    observation.country_code = _country_code(fields.get("loc"))
    colo = _text(fields.get("colo"))
    if colo and re.fullmatch(r"[A-Za-z]{3}", colo):
        observation.edge_pop = colo.upper()
    if observation.egress_ip is None:
        observation.error = "Trace did not return a valid IP"
    return observation


async def _lookup_route_ip(
    client: httpx.AsyncClient, ip: str,
) -> tuple[int | None, str | None, str | None]:
    data = await _get_json(client, f"{IPAPI_IS_URL}?q={ip}")
    asn, as_org, country_code = None, None, None
    if not data.get("error") and ("ip" not in data or _ip(data["ip"]) == ip):
        network = _object(data.get("asn"))
        asn = _asn(network.get("asn", data.get("asn")))
        as_org = _text(network.get("org"), network.get("descr"), _object(data.get("company")).get("name"))
        country_code = _country_code(_object(data.get("location")).get("country_code"))
    if asn is not None and country_code is not None:
        return asn, as_org, country_code

    fallback = await _get_json(client, f"http://ip-api.com/json/{ip}")
    if fallback.get("status") == "success" and ("query" not in fallback or _ip(fallback["query"]) == ip):
        if asn is None:
            asn = _asn(fallback.get("as"))
            as_org = _text(fallback.get("org"), fallback.get("isp"), as_org)
        country_code = country_code or _country_code(fallback.get("countryCode"))
    return asn, as_org, country_code


def _summarize_domain_routes(observations: list[DomainRouteObservation]) -> DomainRoutingConsistency:
    ips = sorted({item.egress_ip for item in observations if item.egress_ip is not None})
    countries = sorted({item.country_code for item in observations if item.country_code is not None})
    asns = sorted({item.asn for item in observations if item.asn is not None})
    reasons = []
    if len(countries) > 1:
        reasons.append(f"Exit country codes differ: {', '.join(countries)}")
    if len(asns) > 1:
        reasons.append(f"Exit ASNs differ: {', '.join(f'AS{asn}' for asn in asns)}")
    if not asns and len(ips) > 1:
        reasons.append(f"Exit IPs differ with no ASN data: {', '.join(ips)}")

    status = RoutingConsistencyStatus.PARTIAL_UNKNOWN
    if reasons:
        status = RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK
    elif all(item.egress_ip is not None for item in observations) and (
        len(ips) == 1 or all(item.asn is not None and item.country_code for item in observations)
    ):
        status = RoutingConsistencyStatus.CONSISTENT
    return DomainRoutingConsistency(
        status=status, observations=observations, distinct_ips=ips, distinct_countries=countries,
        distinct_asns=asns, mismatch_reasons=reasons,
        warning_code="SPLIT_ROUTING_HIGH_RISK" if reasons else None,
    )


def _fallback_ipapi_is(data: Mapping[str, Any], reason: str) -> IPPureInfo | None:
    ip = _ip(data.get("ip"))
    if ip is None:
        return None

    weights = {"datacenter": 35, "proxy": 25, "vpn": 15, "abuser": 30, "tor": 40}
    tags = [tag for tag in weights if data.get(f"is_{tag}") is True]
    score = 10.0 + sum(weights[tag] for tag in tags)
    location, asn, company = (_object(data.get(key)) for key in ("location", "asn", "company"))
    ip_type = IPType.UNKNOWN
    if data.get("is_datacenter") is True:
        ip_type = IPType.DATACENTER_IDC
    elif data.get("is_mobile") is True:
        ip_type = IPType.MOBILE
    elif data.get("is_residential") is True:
        ip_type = IPType.RESIDENTIAL_ISP

    loc_cc = _country_code(location.get("country_code"))
    asn_cc = _country_code(asn.get("country"))

    return _estimated(
        ip, score, DataSourceType.FALLBACK_IPAPI_IS, 0.90, reason,
        is_native=loc_cc == asn_cc if loc_cc and asn_cc else None,
        ip_type=ip_type, proxy_tags=tags, asn=_asn(asn.get("asn", data.get("asn"))),
        as_org=_text(asn.get("org"), asn.get("descr"), company.get("name")),
        country=_text(location.get("country")),
        country_code=loc_cc,
        region=_text(location.get("state"), location.get("region")),
        city=_text(location.get("city")), timezone=_text(location.get("timezone")),
    )


def _fallback_ip_api_ipinfo(
    data: Mapping[str, Any], info: Mapping[str, Any], reason: str
) -> IPPureInfo | None:
    ip = _ip(data.get("query"))
    if ip is None or data.get("status") != "success":
        return None
    info_ip = _ip(info.get("ip"))
    if info_ip != ip:
        reason = f"{reason}; ipinfo.io " + ("returned a different IP" if info_ip else "unavailable")
        info = {}

    weights = {"hosting": 40, "proxy": 30, "mobile": -5}
    tags = [tag for tag in weights if data.get(tag) is True]
    score = 15.0 + sum(weights[tag] for tag in tags)
    ip_type = IPType.DATACENTER_IDC if "hosting" in tags else (
        IPType.MOBILE if "mobile" in tags else IPType.UNKNOWN
    )
    org = _text(info.get("org"))
    if org and _asn(org) is not None:
        org = _text(org.partition(" ")[2])
    return _estimated(
        ip, score, DataSourceType.FALLBACK_IP_API_IPINFO, 0.85, reason,
        ip_type=ip_type, proxy_tags=tags, asn=_asn(data.get("as")) or _asn(info.get("org")),
        as_org=_text(data.get("org"), org, data.get("isp")), country=_text(data.get("country")),
        country_code=_country_code(data.get("countryCode"), info.get("country")),
        region=_text(data.get("regionName"), info.get("region")),
        city=_text(data.get("city"), info.get("city")),
        timezone=_text(data.get("timezone"), info.get("timezone")),
    )


def _report_route(route: ProxyDetectResult) -> ProxyDetectResult:
    if route.proxy_url and "@" in route.proxy_url:
        try:
            parsed = urlsplit(route.proxy_url)
            url = urlunsplit(parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]))
        except ValueError:
            url = None
        route = route.model_copy(update={"proxy_url": url})
    return route


def _gateway_status(
    response: httpx.Response, total_ms: float, expected_statuses: frozenset[int] = frozenset({401}),
) -> GatewayStatus:
    if "cf-mitigated" in response.headers or _challenge_marker(response):
        return GatewayStatus.CF_CHALLENGED
    body = response.text.casefold()
    if "unsupported_country_region_territory" in body or (
        response.status_code in {400, 401, 403, 451}
        and any(phrase in body for phrase in (
            "user location is not supported", "location is not supported", "unsupported_region",
            "country is not supported", "not available in your country", "not available in your region",
            "not available in this location", "region is not supported", "unsupported country",
            "not supported in your country", "not supported in your region",
        ))
    ):
        return GatewayStatus.GEO_RESTRICTED
    if response.status_code == 429:
        return GatewayStatus.RATE_LIMITED
    if response.status_code in expected_statuses or 200 <= response.status_code < 400:
        return GatewayStatus.HIGH_LATENCY if total_ms > 1200 else GatewayStatus.CLEAN
    return GatewayStatus.HTTP_ERROR


class NetworkProbe:
    def __init__(self, event_bus: EventBus | None = None, cache_ttl_sec: float = 60.0) -> None:
        self.event_bus = event_bus
        self.cache_ttl_sec = cache_ttl_sec
        self.proxy_detector = ProxyDetector()
        self._cache: dict[str, tuple[float, IPPureInfo]] = {}

    async def probe_ippure(
        self, proxy_url: str | None, force_refresh: bool = False
    ) -> IPPureInfo:
        key = proxy_url or "direct"
        now = monotonic()
        self._cache = {key: entry for key, entry in self._cache.items() if entry[0] > now}
        cached = self._cache.get(key)
        if not force_refresh and cached:
            return cached[1].model_copy(deep=True, update={"from_cache": True})

        info, reason = await self._fetch_ippure(proxy_url, http2=True)
        if info is None and reason in {"HTTP 502", "HTTP 504", "HTTP protocol error"}:
            await asyncio.sleep(0.5)
            info, retry_reason = await self._fetch_ippure(proxy_url, http2=False)
            reason = f"{reason}; HTTP/1.1 retry: {retry_reason}"
        if info is None:
            info = await self._fallback(proxy_url, reason)
        if info.ip is not None and self.cache_ttl_sec > 0:
            self._cache[key] = (monotonic() + self.cache_ttl_sec, info.model_copy(deep=True))
        return info

    @staticmethod
    async def _fetch_ippure(
        proxy_url: str | None, *, http2: bool
    ) -> tuple[IPPureInfo | None, str]:
        blocked_reason = None
        try:
            async with httpx.AsyncClient(
                proxy=_proxy_for_httpx(proxy_url), trust_env=False, http2=http2,
                timeout=_IPPURE_TIMEOUT,
            ) as client:
                async with client.stream("GET", IPPURE_URL, headers=_IPPURE_HEADERS) as response:
                    blocked_reason = detect_cloudflare_challenge(response)
                    if response.status_code in {403, 429}:
                        blocked_reason = blocked_reason or f"HTTP {response.status_code}"
                    if blocked_reason:
                        return None, blocked_reason
                    await response.aread()
                    blocked_reason = detect_cloudflare_challenge(response)
                    if blocked_reason:
                        return None, blocked_reason
                    if not response.is_success:
                        return None, f"HTTP {response.status_code}"
                    return _parse_ippure(_object(response.json())), ""
        except httpx.ProtocolError:
            return None, blocked_reason or "HTTP protocol error"
        except httpx.HTTPError as exc:
            return None, blocked_reason or f"IPPure request failed ({type(exc).__name__})"
        except (httpx.InvalidURL, ValueError, RecursionError):
            return None, "Invalid IPPure response or proxy configuration"

    @staticmethod
    async def _fallback(proxy_url: str | None, reason: str) -> IPPureInfo:
        try:
            async with httpx.AsyncClient(
                proxy=_proxy_for_httpx(proxy_url), trust_env=False, timeout=_IPPURE_TIMEOUT,
            ) as client:
                data = await _get_json(client, IPAPI_IS_URL)
                if info := _fallback_ipapi_is(data, reason):
                    return info
                reason = f"{reason}; ipapi.is unavailable"
                data, ipinfo = await asyncio.gather(
                    _get_json(client, IP_API_URL), _get_json(client, IPINFO_URL),
                )
                if info := _fallback_ip_api_ipinfo(data, ipinfo, reason):
                    return info
                reason = f"{reason}; ip-api.com unavailable"
                ip, code = await _get_trace(client)
        except (httpx.InvalidURL, ValueError):
            ip, code = None, None
        if ip is None:
            reason = f"{reason}; no public IP could be determined"
        return _estimated(
            ip, 50.0, DataSourceType.DEGRADED_MINIMAL, 0.75 if ip else 0.0, reason,
            country_code=code if ip else None,
        )

    async def probe_dual_channel(
        self, proxy_info: ProxyDetectResult, proxy_ip: str | None, proxy_cc: str | None
    ) -> DualChannelComparison:
        async with httpx.AsyncClient(trust_env=False, proxy=None, timeout=5.0) as client:
            data = await _get_json(client, IPIFY_URL)
            direct_ip, direct_cc = _ip(data.get("ip")), None
            if direct_ip is None:
                direct_ip, direct_cc = await _get_trace(client)

        effective = None
        compared_ip = _ip(proxy_ip)
        if proxy_info.routing_mode in _EXPLICIT_MODES and direct_ip and compared_ip:
            effective = direct_ip != compared_ip
        elif proxy_info.routing_mode is RoutingMode.TUN_TRANSPARENT and compared_ip:
            effective = True
        return DualChannelComparison(
            direct_ip=direct_ip, direct_country_code=direct_cc, proxy_ip=proxy_ip,
            proxy_country_code=proxy_cc, proxy_effective=effective,
            warning_code="PROXY_INEFFECTIVE_SAME_IP" if effective is False else None,
        )

    @staticmethod
    async def _probe_gateway(
        method: Literal["GET", "HEAD"], url: str, proxy_url: str | None,
        *, expected_statuses: frozenset[int] = frozenset({401}),
    ) -> GatewayProbeResult:
        started = perf_counter()
        result = GatewayProbeResult(url=url, method=method, status=GatewayStatus.UNREACHABLE)
        try:
            async with httpx.AsyncClient(
                trust_env=False, proxy=_proxy_for_httpx(proxy_url), timeout=_IPPURE_TIMEOUT,
            ) as client:
                started = perf_counter()
                async with client.stream(method, url) as response:
                    result.ttfb_ms = (perf_counter() - started) * 1000
                    result.http_status = response.status_code
                    result.cf_ray = response.headers.get("cf-ray")
                    result.cf_mitigated = response.headers.get("cf-mitigated")
                    if pop := re.search(r"-([A-Za-z]{3})$", result.cf_ray or ""):
                        result.edge_pop = pop[1].upper()
                    if result.cf_mitigated is None:
                        await response.aread()
                    result.total_ms = (perf_counter() - started) * 1000
                    result.status = _gateway_status(response, result.total_ms, expected_statuses)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            result.total_ms = (perf_counter() - started) * 1000
            result.error = type(exc).__name__
        return result

    @staticmethod
    async def probe_openai_gateways(
        proxy_url: str | None
    ) -> tuple[GatewayProbeResult, GatewayProbeResult]:
        api, chatgpt = await asyncio.gather(
            NetworkProbe._probe_gateway("GET", OPENAI_MODELS_URL, proxy_url),
            NetworkProbe._probe_gateway("HEAD", CHATGPT_URL, proxy_url),
        )
        return api, chatgpt

    async def _probe_vendor_gateways(
        self, agent: AgentId, custom_base_url: str | None, proxy_url: str | None,
    ) -> tuple[GatewayProbeResult | None, GatewayProbeResult | None]:
        if agent == "claude_code":
            primary, web = await asyncio.gather(
                self._probe_gateway("GET", ANTHROPIC_URL, proxy_url, expected_statuses=frozenset({400, 401})),
                self._probe_gateway("HEAD", CLAUDE_WEB_URL, proxy_url),
            )
            return primary, web
        if agent in {"gemini_cli", "deepseek_harness"}:
            url = DEEPSEEK_MODELS_URL if agent == "deepseek_harness" else GEMINI_MODELS_URL
            return await self._probe_gateway(
                "GET", url, proxy_url, expected_statuses=frozenset({400, 401}),
            ), None
        if agent == "openai_api":
            url = custom_base_url.rstrip("/") + "/models" if custom_base_url else OPENAI_MODELS_URL
            if url != OPENAI_MODELS_URL:
                try:
                    endpoint = urlsplit(url)
                    if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname
                            or endpoint.username is not None or endpoint.query or endpoint.fragment):
                        raise ValueError
                except ValueError:
                    return GatewayProbeResult(
                        url="", status=GatewayStatus.UNREACHABLE, error="Invalid compatible API URL",
                    ), None
                if endpoint.hostname in {"localhost", "127.0.0.1", "::1"}:
                    proxy_url = None
                return await self._probe_gateway("GET", url, proxy_url), None
        return None, None

    @staticmethod
    async def probe_domain_routing_consistency(
        proxy_url: str | None, ippure: IPPureInfo, auth_gw: GatewayProbeResult,
        api_gw: GatewayProbeResult, chatgpt_gw: GatewayProbeResult,
    ) -> DomainRoutingConsistency:
        gateways = (("auth.openai.com", auth_gw), ("api.openai.com", api_gw), ("chatgpt.com", chatgpt_gw))
        try:
            client = httpx.AsyncClient(
                trust_env=False, proxy=_proxy_for_httpx(proxy_url), timeout=_IPPURE_TIMEOUT,
            )
        except (httpx.InvalidURL, ValueError):
            return _summarize_domain_routes([
                DomainRouteObservation(
                    domain=domain, gateway_status=gateway.status, edge_pop=gateway.edge_pop,
                    cf_ray=gateway.cf_ray, cf_mitigated=gateway.cf_mitigated,
                    error="Invalid proxy configuration",
                ) for domain, gateway in gateways
            ])

        async with client:
            observations = await asyncio.gather(*(
                _observe_domain(client, domain, gateway) for domain, gateway in gateways
            ))
            ippure_ip = _ip(ippure.ip)
            other_ips = dict.fromkeys(
                item.egress_ip for item in observations
                if item.egress_ip is not None and item.egress_ip != ippure_ip
            )
            metadata = dict(zip(other_ips, await asyncio.gather(*(
                _lookup_route_ip(client, ip) for ip in other_ips
            )), strict=True))

        for item in observations:
            if item.egress_ip is None:
                continue
            if item.egress_ip == ippure_ip:
                item.asn, item.as_org = ippure.asn, ippure.as_org
                item.country_code = _country_code(ippure.country_code) or item.country_code
            else:
                item.asn, item.as_org, lookup_country = metadata[item.egress_ip]
                item.country_code = item.country_code or lookup_country
        return _summarize_domain_routes(observations)

    async def run_full_probe(
        self, proxy_override: str | None = None, force_refresh: bool = False,
        run_id: str | None = None, target_agent: AgentId = "codex", custom_base_url: str | None = None,
    ) -> NetworkProbeReport:
        if self.event_bus is not None:
            await self.event_bus.publish("network.progress", {"stage": "detect_routing"}, run_id)
        route = await asyncio.to_thread(self.proxy_detector.detect, proxy_override)
        if self.event_bus is not None:
            await self.event_bus.publish(
                "network.progress",
                {"stage": "probe_ip_and_gateways", "routing_mode": route.routing_mode.value}, run_id,
            )
        async def probe_auth() -> GatewayProbeResult | None:
            if target_agent == "codex":
                return await self._probe_gateway("HEAD", AUTH_OPENAI_URL, route.proxy_url)
            return None

        ippure, (api_gateway, chatgpt_gateway), auth_gateway, (vendor, vendor_web) = await asyncio.gather(
            self.probe_ippure(route.proxy_url, force_refresh),
            self.probe_openai_gateways(route.proxy_url),
            probe_auth(), self._probe_vendor_gateways(target_agent, custom_base_url, route.proxy_url),
        )
        if self.event_bus is not None:
            await self.event_bus.publish(
                "network.progress",
                {"stage": "compare_exits", "data_source": ippure.data_source.value,
                 "fallback_reason": ippure.fallback_reason}, run_id,
            )
        async def compare_domains() -> DomainRoutingConsistency | None:
            if auth_gateway is not None:
                return await self.probe_domain_routing_consistency(
                    route.proxy_url, ippure, auth_gateway, api_gateway, chatgpt_gateway,
                )
            return None

        channels, domain_routing = await asyncio.gather(
            self.probe_dual_channel(route, ippure.ip, ippure.country_code), compare_domains(),
        )
        vendor = vendor or api_gateway
        report = NetworkProbeReport(
            proxy_info=_report_route(route), ippure=ippure, dual_channel=channels,
            api_gateway=api_gateway, chatgpt_gateway=chatgpt_gateway, auth_gateway=auth_gateway,
            domain_routing=domain_routing,
            target_agent=target_agent, vendor_gateway=vendor, vendor_web_gateway=vendor_web,
            ip_composite_score=compute_ip_composite_score(ippure, channels, api_gateway, domain_routing, vendor),
        )
        if self.event_bus is not None:
            await self.event_bus.publish("network.completed", report.model_dump(mode="json"), run_id)
        return report
