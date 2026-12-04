from __future__ import annotations

import os
import re
import subprocess
from typing import Any
from urllib.request import getproxies

from core.models import ProxyDetectResult, RoutingMode
from core.platform import get_subprocess_creation_kwargs, is_macos, is_windows


def normalize_proxy_url(url: str, default_scheme: str = "http") -> str:
    url = url.strip()
    if not url:
        return ""
    scheme, separator, address = url.partition("://")
    if not separator:
        scheme, address = default_scheme, url.removeprefix("//")
    scheme = scheme.lower()
    return f"{'socks5h' if scheme == 'socks5' else scheme}://{address}"


def parse_scutil_proxy_output(output: str) -> dict[str, Any]:
    fields = dict(re.findall(r"^[ \t]*(\w+)[ \t]*:[ \t]*([^\r\n]+)", output, re.MULTILINE))
    result: dict[str, Any] = {}
    for prefix, key, scheme in (
        ("HTTP", "http", "http"), ("HTTPS", "https", "http"), ("SOCKS", "socks", "socks5h"),
    ):
        host = fields.get(f"{prefix}Proxy", "").strip()
        port = fields.get(f"{prefix}Port", "").strip()
        if fields.get(f"{prefix}Enable", "").strip() == "1" and host and port.isdecimal():
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            result[key] = normalize_proxy_url(f"{host}:{port}", scheme)

    exceptions = re.search(r"ExceptionsList\s*:\s*<array>\s*\{([^}]*?)\}", output, re.DOTALL)
    result["exceptions"] = (
        re.findall(r"^[ \t]*\d+[ \t]*:[ \t]*(\S[^\r\n]*?)\s*$", exceptions[1], re.MULTILINE)
        if exceptions else []
    )
    return result


def parse_windows_proxy_settings(
    proxy_enable: int, proxy_server: str, proxy_override: str = ""
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "exceptions": [entry.strip() for entry in proxy_override.split(";") if entry.strip()],
    }
    if not proxy_enable or not proxy_server.strip():
        return result

    if "=" not in proxy_server:
        url = normalize_proxy_url(proxy_server)
        result.update(http=url, https=url)
        return result

    for entry in proxy_server.split(";"):
        key, separator, address = entry.partition("=")
        key = key.strip().lower()
        if separator and key in {"http", "https", "socks"} and address.strip():
            result[key] = normalize_proxy_url(address, "socks5h" if key == "socks" else "http")
    return result


def _run_command(*command: str) -> str:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=3, check=True, **get_subprocess_creation_kwargs(),
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _windows_proxies() -> dict[str, Any]:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as settings:
            enabled, _ = winreg.QueryValueEx(settings, "ProxyEnable")
            server, _ = winreg.QueryValueEx(settings, "ProxyServer") if enabled else ("", None)
            try:
                exceptions, _ = winreg.QueryValueEx(settings, "ProxyOverride")
            except FileNotFoundError:
                exceptions = ""
        return parse_windows_proxy_settings(int(enabled), str(server), str(exceptions))
    except (OSError, ValueError):
        proxies = getproxies()
        return dict(proxies, exceptions=proxies.get("no", "").split(",") if proxies.get("no") else [])


class ProxyDetector:
    def detect(self, manual_override: str | None = None) -> ProxyDetectResult:
        if manual_override and manual_override.strip():
            return ProxyDetectResult(
                routing_mode=RoutingMode.MANUAL_PROXY,
                proxy_url=normalize_proxy_url(manual_override),
                source="manual_override",
            )

        for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
            value = os.environ.get(key, "").strip()
            if value:
                return ProxyDetectResult(
                    routing_mode=RoutingMode.ENV_PROXY, proxy_url=normalize_proxy_url(value), source=key,
                )

        proxies: dict[str, Any] = {}
        source = None
        if is_macos():
            proxies = parse_scutil_proxy_output(_run_command("scutil", "--proxy"))
            source = "scutil"
        elif is_windows():
            proxies = _windows_proxies()
            source = "windows_internet_settings"

        for protocol in ("https", "http", "socks", "all"):
            if proxies.get(protocol):
                return ProxyDetectResult(
                    routing_mode=RoutingMode.SYSTEM_PROXY, source=source,
                    proxy_url=normalize_proxy_url(
                        proxies[protocol], "socks5h" if protocol == "socks" else "http"
                    ),
                    exceptions=proxies.get("exceptions", []),
                )

        if is_macos():
            route = _run_command("route", "-n", "get", "default")
            if re.search(r"^\s*interface:\s*utun\d*\s*$", route, re.MULTILINE):
                return ProxyDetectResult(routing_mode=RoutingMode.TUN_TRANSPARENT, source="route")
        elif is_windows():
            route = _run_command(
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-NetRoute -DestinationPrefix '0.0.0.0/0','0.0.0.0/1','128.0.0.0/1','::/0' "
                "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty InterfaceAlias",
            )
            if re.search(r"wintun|\bmeta|clash", route, re.IGNORECASE):
                return ProxyDetectResult(routing_mode=RoutingMode.TUN_TRANSPARENT, source="Get-NetRoute")

        return ProxyDetectResult(routing_mode=RoutingMode.DIRECT)
