from __future__ import annotations

import asyncio
import json
from math import isfinite
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from core.models import (
    AgentId, TokenizerDimension, TokenizerDimensionMeasurement, TokenizerFamily, TokenizerFingerprintReport,
    TokenizerProbeStatus, TokenizerStreamEvidence,
)
from core.profiles import detect_model_vendor
from probe.runners.base import BaseAgentRunner, redact_secrets
from probe.runners.openai_api import OpenAIAPIRunner, api_client, api_key, api_secrets, valid_api_model

FAMILY_LABELS: dict[TokenizerFamily, str] = {
    "openai_o200k": "OpenAI o200k",
    "openai_cl100k": "OpenAI cl100k",
    "anthropic_claude": "Anthropic Claude",
    "google_gemini": "Google Gemini",
    "deepseek_qwen": "DeepSeek / Qwen",
    "unknown": "未知",
}
FAMILY_PROFILES: dict[TokenizerFamily, dict[TokenizerDimension, tuple[float, float, float]]] = {
    "openai_o200k": {
        "digits": (0.30, 0.335, 0.38), "cjk": (0.72, 0.88, 1.08),
        "whitespace_code": (0.18, 0.27, 0.38), "multilingual": (0.68, 0.95, 1.30),
    },
    "openai_cl100k": {
        "digits": (0.30, 0.335, 0.38), "cjk": (1.35, 1.75, 2.20),
        "whitespace_code": (0.24, 0.33, 0.45), "multilingual": (1.65, 2.35, 3.10),
    },
    "anthropic_claude": {
        "digits": (0.34, 0.46, 0.62), "cjk": (1.22, 1.58, 2.15),
        "whitespace_code": (0.30, 0.44, 0.62), "multilingual": (1.25, 1.78, 2.55),
    },
    "google_gemini": {
        "digits": (0.92, 1.00, 1.08), "cjk": (0.85, 1.05, 1.30),
        "whitespace_code": (0.34, 0.49, 0.68), "multilingual": (0.85, 1.15, 1.55),
    },
    "deepseek_qwen": {
        "digits": (0.92, 1.00, 1.08), "cjk": (0.48, 0.66, 0.84),
        "whitespace_code": (0.26, 0.39, 0.55), "multilingual": (0.95, 1.28, 1.75),
    },
}
_VENDOR_FAMILIES: dict[str, TokenizerFamily] = {
    "anthropic": "anthropic_claude", "google": "google_gemini", "deepseek": "deepseek_qwen",
    "qwen": "deepseek_qwen", "zhipu": "deepseek_qwen",
}
_GROUPED_FAMILIES = {"openai_o200k", "openai_cl100k"}
_SINGLE_FAMILIES = {"google_gemini", "deepseek_qwen"}
BASELINE_PREFIX = "Reply with OK only.\nDATA:\n"
_PROBE_TIMEOUT = 35


def _digits(length: int, seed: int) -> str:
    random = Random(seed)
    alphabet = "0123456789"
    result: list[str] = []
    for _ in range(length):
        choices = alphabet.replace(result[-1], "") if result else alphabet
        result.append(random.choice(choices))
    return "".join(result)


STREAM_ECHO_DIGITS = _digits(60, seed=2718)
_CJK = (
    "清晨薄雾飘过田野村庄逐渐苏醒远处群山映着浅蓝晴空河边柳枝随风摇摆"
    "孩子背着书包穿过石桥沿着弯曲小路走向学校街角店铺开始营业新鲜蔬菜摆满木架"
    "旅客提着行李等候列车工作人员检查车票提醒大家依据顺序进入站台"
    "午后阳光洒进屋里爷爷戴上眼镜翻阅报纸奶奶正在厨房准备晚饭邻居送来刚摘的橘子"
    "傍晚广场亮起路灯青年沿着河岸慢跑老人牵着小狗散步渔船披着霞光划向码头"
    "夜深房间安静下来窗外星星隐约闪烁远方传来钟声城市慢慢进入梦乡"
)
_CODE = (
    '{\n\t"items": [\n\t\t{\n\t\t\t"id": 17,\n\t\t\t"active": true,\n'
    '\t\t\t"name": "ridge",\n\t\t\t"tags": [ "map", "sky" ]\n\t\t},\n'
    '\t\t{\n\t\t\t"id": 29,\n\t\t\t"active": false,\n\t\t\t"name": "shore",\n'
    '\t\t\t"tags": [ "water", "sand" ]\n\t\t}\n\t],\n\t"version": 3\n'
)
_MULTILINGUAL = (
    "雨上がりの街を歩いて駅へ向かいます。朝の電車が到着しました。🗾"
    "새벽에 일어나 따뜻한 차를 마시고 친구에게 편지를 썼어요.🌧️"
    "عادت الطيور إلى الحديقة مع أول ضوء وبدأت الأشجار تتحرك في الريح.🌿"
    "सुबह की रोशनी में बच्चे नदी के किनारे खेल रहे थे और नाव धीरे चल रही थी।🚲"
    "電車の窓から海が見えた。 오늘은 맑은 날이에요.🌊"
)
PROBE_PAYLOADS: dict[TokenizerDimension, str] = {
    "digits": _digits(240, seed=31415),
    "cjk": _CJK[:180],
    "whitespace_code": _CODE + " " * (239 - len(_CODE)) + "}",
    "multilingual": _MULTILINGUAL[:180],
}


def resolve_expected_tokenizer_family(
    model: str | None, agent_id: AgentId = "codex", vendor_id: str | None = None,
) -> tuple[TokenizerFamily, str]:
    detected = detect_model_vendor(model, agent_id, vendor_id)
    if detected.vendor_id == "openai":
        name = (model or "").casefold().rsplit("/", 1)[-1]
        legacy = name.startswith("gpt-3.5") or (
            name.startswith("gpt-4") and not name.startswith(("gpt-4o", "gpt-4.1"))
        )
        family: TokenizerFamily = "openai_cl100k" if legacy else "openai_o200k"
    else:
        family = _VENDOR_FAMILIES.get(detected.vendor_id, "unknown")
    return family, FAMILY_LABELS[family]


def analyze_stream_digit_chunks(chunks: list[str]) -> TokenizerStreamEvidence:
    digits = [chunk for chunk in map(str.strip, chunks) if chunk.isascii() and chunk.isdecimal()]
    count = len(digits)
    if not count:
        return TokenizerStreamEvidence()
    single = sum(len(chunk) == 1 for chunk in digits) / count
    multi = 1.0 - single
    mode = "unknown"
    if count >= 8:
        if single >= 0.80:
            mode = "single_digit"
        elif multi >= 0.55:
            mode = "grouped_digits"
    return TokenizerStreamEvidence(
        digit_chunks=count, single_digit_ratio=single, multi_digit_ratio=multi, digit_mode=mode,
    )


def _gap(value: float, low: float, high: float) -> float:
    return max(low - value, value - high, 0.0)


def classify_tokenizer_measurements(
    expected_family: TokenizerFamily,
    measurements: list[TokenizerDimensionMeasurement],
    stream_evidence: TokenizerStreamEvidence | None = None,
) -> tuple[TokenizerProbeStatus, TokenizerFamily, float, dict[str, float], str, list[str]]:
    ratios = {
        item.dimension: item.ratio for item in measurements
        if item.delta_tokens > 0 and isfinite(item.ratio) and item.ratio > 0
    }
    if expected_family == "unknown":
        return "inconclusive", "unknown", 0.0, {}, "声明模型的 Tokenizer 家族未知。", []

    distances: dict[TokenizerFamily, float] = {}
    center_distances: dict[TokenizerFamily, float] = {}
    if len(ratios) >= 2:
        for family, profile in FAMILY_PROFILES.items():
            distance = center_distance = 0.0
            for dimension, ratio in ratios.items():
                low, center, high = profile[dimension]
                half_width = (high - low) / 2
                distance += _gap(ratio, low, high) / half_width
                center_distance += abs(ratio - center) / half_width
            distances[family] = distance
            center_distances[family] = center_distance
    reported_distances: dict[str, float] = {
        family: round(distance, 4) for family, distance in distances.items()
    }

    def rank(family: TokenizerFamily) -> tuple[float, float]:
        return distances[family], center_distances[family]

    digits = ratios.get("digits")
    mode = stream_evidence.digit_mode if stream_evidence else "unknown"
    candidate_families = None
    usage_conflicts = False
    if expected_family in _GROUPED_FAMILIES and mode == "single_digit":
        candidate_families = _SINGLE_FAMILIES
        usage_conflicts = digits is not None and 0.30 <= digits <= 0.38
    elif expected_family in _SINGLE_FAMILIES and mode == "grouped_digits":
        candidate_families = _GROUPED_FAMILIES
        usage_conflicts = digits is not None and 0.92 <= digits <= 1.08
    if candidate_families is not None:
        observed = (
            min((family for family in distances if family in candidate_families), key=rank)
            if distances else ("deepseek_qwen" if candidate_families is _SINGLE_FAMILIES else "openai_o200k")
        )
        evidence = "流式数字分块与声明家族的分词特征不符。"
        if usage_conflicts:
            return "spoofed_usage", observed, 0.95, reported_distances, (
                evidence + " 返回的输入 Token 用量也与流式分块矛盾。"
            ), ["疑似代理改写了 usage.prompt_tokens。"]
        return "mismatch", observed, 0.92, reported_distances, evidence, []

    if len(ratios) < 2:
        return "inconclusive", "unknown", 0.0, {}, "有效的输入 Token 差分不足。", []

    expected_distance = distances[expected_family]
    if expected_distance <= 0.35:
        return "matched", expected_family, 0.88, reported_distances, "输入 Token 差分符合声明家族。", []

    best = min(distances, key=rank)
    profile = FAMILY_PROFILES[expected_family]
    gaps = {
        dimension: _gap(ratio, profile[dimension][0], profile[dimension][2])
        for dimension, ratio in ratios.items()
    }
    clearly_outside = (
        gaps.get("digits", 0.0) >= 0.25
        or sum(gap > 0 for gap in gaps.values()) >= 2
        or (expected_distance >= 1.0 and distances[best] <= 0.45)
    )
    if best != expected_family and clearly_outside:
        summary = f"输入 Token 差分偏离 {FAMILY_LABELS[expected_family]}，更接近 {FAMILY_LABELS[best]}。"
        confidence = min(0.92, 0.78 + 0.03 * (expected_distance - distances[best]))
        return "mismatch", best, round(confidence, 2), reported_distances, summary, []
    return "inconclusive", "unknown", 0.0, reported_distances, "输入 Token 差分不足以区分候选家族。", []


def _token_count(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def _api_usage(data: dict) -> tuple[int, int]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    input_tokens = _token_count(usage.get("prompt_tokens", usage.get("input_tokens")))
    output_tokens = _token_count(usage.get("completion_tokens", usage.get("output_tokens")))
    return input_tokens, _token_count(usage.get("total_tokens")) or input_tokens + output_tokens


async def _read_digit_stream(response: httpx.Response) -> tuple[TokenizerStreamEvidence, int]:
    chunks: list[str] = []
    total_tokens = 0
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            event = json.loads(data)
            _, total = _api_usage(event)
            total_tokens = total or total_tokens
            content = event["choices"][0]["delta"].get("content")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            continue
        if isinstance(content, str):
            chunks.append(content)
    return analyze_stream_digit_chunks(chunks), total_tokens


class TokenizerFingerprinter:
    def __init__(self, runner: BaseAgentRunner) -> None:
        self.runner = runner

    async def run(
        self, model: str | None, *, cancel_event: asyncio.Event | None = None,
    ) -> TokenizerFingerprintReport:
        started = perf_counter()
        runner = self.runner
        is_api = isinstance(runner, OpenAIAPIRunner)
        if is_api:
            model = model or "gpt-4o"
        family, label = resolve_expected_tokenizer_family(model, runner.agent_id)
        claimed_model = redact_secrets(model, api_secrets(runner.settings)) if is_api else model
        report = TokenizerFingerprintReport(
            agent_id=runner.agent_id, claimed_model=claimed_model, expected_family=family, expected_family_label=label,
        )
        if family == "unknown":
            report.summary = "声明模型的 Tokenizer 家族未知。"
            return report
        if cancel_event is not None and cancel_event.is_set():
            report.status, report.summary = "skipped", "词表指纹检测已取消。"
            return report

        collect = asyncio.create_task(
            self._collect_api(report, model) if is_api else self._collect_cli(report, model, cancel_event)
        )
        stopper = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            if stopper is not None:
                await asyncio.wait({collect, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if cancel_event is not None and cancel_event.is_set():
                report.status, report.summary = "skipped", "词表指纹检测已取消。"
            else:
                await collect
        except Exception:
            report.summary = "无法完成词表指纹检测。"
            report.warnings.append("探针调用失败或超时。")
        finally:
            tasks = [collect, stopper] if stopper is not None else [collect]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            report.duration_ms = (perf_counter() - started) * 1000
        return report

    @staticmethod
    def _measure(
        report: TokenizerFingerprintReport, baseline: tuple[int, int],
        probes: dict[TokenizerDimension, tuple[int, int]],
    ) -> None:
        report.baseline_input_tokens = baseline[0]
        report.total_tokens += baseline[1] + sum(total for _, total in probes.values())
        if report.baseline_input_tokens:
            for dimension, (input_tokens, _) in probes.items():
                char_count = len(PROBE_PAYLOADS[dimension])
                delta = input_tokens - report.baseline_input_tokens
                report.measurements.append(TokenizerDimensionMeasurement(
                    dimension=dimension, char_count=char_count, input_tokens=input_tokens,
                    delta_tokens=delta, ratio=delta / char_count,
                ))
        status, detected, confidence, distances, summary, warnings = classify_tokenizer_measurements(
            report.expected_family, report.measurements, report.stream_evidence,
        )
        if not report.baseline_input_tokens and status == "inconclusive":
            report.summary = "基线未返回有效的输入 Token 用量。"
            return
        report.status, report.detected_family, report.confidence = status, detected, confidence
        report.detected_family_label = FAMILY_LABELS[detected]
        report.family_distances, report.summary = distances, summary
        report.warnings.extend(warnings)

    async def _collect_cli(
        self, report: TokenizerFingerprintReport, model: str | None, cancel_event: asyncio.Event | None,
    ) -> None:
        runner = self.runner
        async with asyncio.timeout(_PROBE_TIMEOUT):
            cli = runner.cli_info or await runner.detect_cli()
        if not cli.available:
            report.summary = "当前 CLI 不可用，未采集词表指纹。"
            return

        async def probe(prompt: str) -> tuple[int, int]:
            with TemporaryDirectory() as directory:
                async with asyncio.timeout(_PROBE_TIMEOUT):
                    result = await runner.execute_turn(
                        prompt, Path(directory), sandbox_mode="read-only", codex_model=model,
                        timeout_sec=_PROBE_TIMEOUT, cancel_event=cancel_event,
                        **({"reasoning_effort": "low"} if runner.supports_reasoning_effort else {}),
                    )
            input_tokens = _token_count(result.input_tokens)
            total = input_tokens + _token_count(result.output_tokens)
            failed = result.failed or result.cancelled or result.timed_out or result.exit_code not in (None, 0)
            return (0 if failed else input_tokens), total

        baseline = await probe(BASELINE_PREFIX)
        probes: dict[TokenizerDimension, tuple[int, int]] = {}
        if baseline[0]:
            for dimension in ("digits", "cjk"):
                probes[dimension] = await probe(BASELINE_PREFIX + PROBE_PAYLOADS[dimension])
        self._measure(report, baseline, probes)

    async def _collect_api(self, report: TokenizerFingerprintReport, model: str | None) -> None:
        runner = self.runner
        assert isinstance(runner, OpenAIAPIRunner)
        settings = runner.settings
        key = api_key(settings)
        if key is None or model is None or not valid_api_model(model) or report.claimed_model != model:
            report.summary = "API 凭证缺失或模型 ID 无效。"
            return

        async with asyncio.timeout(_PROBE_TIMEOUT):
            async with await api_client(settings, key, timeout=_PROBE_TIMEOUT) as client:
                async def usage_probe(prompt: str) -> tuple[int, int]:
                    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 1}
                    try:
                        response = await client.post("chat/completions", json=body)
                        if response.status_code == 400 and "max_completion_tokens" in response.text:
                            del body["max_tokens"]
                            body["max_completion_tokens"] = 16
                            response = await client.post("chat/completions", json=body)
                        response.raise_for_status()
                        return _api_usage(response.json())
                    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                        return 0, 0

                async def stream_probe() -> tuple[TokenizerStreamEvidence, int] | None:
                    body = {
                        "model": model, "stream": True, "max_tokens": 80,
                        "messages": [{"role": "user", "content":
                                      "Repeat these digits exactly, with no spaces or other text:\n" + STREAM_ECHO_DIGITS}],
                    }
                    try:
                        async with client.stream("POST", "chat/completions", json=body) as response:
                            if response.status_code != 400:
                                response.raise_for_status()
                                return await _read_digit_stream(response)
                            if b"max_completion_tokens" not in await response.aread():
                                return None
                        del body["max_tokens"]
                        body["max_completion_tokens"] = 256
                        async with client.stream("POST", "chat/completions", json=body) as response:
                            response.raise_for_status()
                            return await _read_digit_stream(response)
                    except httpx.HTTPError:
                        return None

                baseline, *results = await asyncio.gather(
                    usage_probe(BASELINE_PREFIX),
                    *(usage_probe(BASELINE_PREFIX + suffix) for suffix in PROBE_PAYLOADS.values()),
                    stream_probe(),
                )
        *measurements, stream = results
        if stream is None:
            report.warnings.append("流式探针不可用，诊断使用输入 Token 差分。")
        else:
            report.stream_evidence, stream_total = stream
            report.total_tokens += stream_total
        self._measure(report, baseline, dict(zip(PROBE_PAYLOADS, measurements, strict=True)))
