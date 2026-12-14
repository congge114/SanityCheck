from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Literal

from pydantic import BaseModel, ConfigDict

from core.models import (
    AgentId, AppliedModelStandard, BenchmarkSuite, CapabilityBand, ModelStandardRule, ReasoningTelemetryMode,
    ModelTrackInfo, ModelVendorInfo, VendorDetectionResult,
)

ModelProfileId = Literal["auto", "flagship_reasoning", "balanced_coding", "fast_lightweight"]

MODEL_VENDORS: tuple[ModelVendorInfo, ...] = tuple(
    ModelVendorInfo(vendor_id=key, name=name, short_name=short_name, description=description, example_models=examples)
    for key, name, short_name, description, examples in (
        ("openai", "OpenAI", "OpenAI", "GPT、Codex 与 o 系列推理模型。",
         ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-luna"]),
        ("anthropic", "Anthropic · Claude", "Claude", "Claude Fable、Opus、Sonnet 与 Haiku 系列。",
         ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-4-6", "claude-haiku-4-5"]),
        ("google", "Google · Gemini", "Gemini", "Gemini 与 Gemma 系列。",
         ["gemini-4-carbon-xhigh", "gemini-4-neon-high", "gemini-4-hydrogen", "gemini-2.5-flash"]),
        ("deepseek", "DeepSeek", "DeepSeek", "R1 推理系列与 V3 编程模型。",
         ["deepseek-v4-pro", "deepseek-flash", "deepseek-r1", "deepseek-reasoner", "deepseek-v3.2", "deepseek-chat"]),
        ("qwen", "Qwen · 通义千问", "Qwen", "通义千问的编程、推理与通用系列。",
         ["qwen3-coder-plus", "qwen3-max", "qwq-32b", "qwen2.5-coder-32b"]),
        ("glm", "GLM · 智谱", "GLM", "智谱 GLM 与 ChatGLM 系列。",
         ["glm-5", "glm-4.7", "glm-4.5", "glm-z1-air"]),
        ("kimi", "Kimi · 月之暗面", "Kimi", "Kimi K2 与 Moonshot 系列。",
         ["kimi-k2.5", "kimi-k2-thinking", "kimi-k2-instruct", "moonshot-v1-128k"]),
        ("minimax", "MiniMax", "MiniMax", "MiniMax M 系列与 abab 模型。",
         ["minimax-m2.5", "minimax-m2.1", "minimax-m1"]),
        ("doubao", "Doubao · 豆包 Seed", "Doubao", "豆包与 Seed 系列。",
         ["doubao-seed-code", "doubao-seed-1.6-thinking", "doubao-1.5-pro"]),
        ("xai", "xAI · Grok", "Grok", "Grok 推理、编程与轻量系列。",
         ["grok-4", "grok-code-fast-1", "grok-3", "grok-3-mini"]),
        ("mistral", "Mistral", "Mistral", "Devstral、Codestral、Magistral 与 Mistral 系列。",
         ["devstral-medium", "codestral-latest", "magistral-medium", "mistral-large"]),
        ("meta", "Meta · Llama", "Llama", "Meta Llama 系列。",
         ["llama-4-maverick", "llama-4-scout", "llama-3.3-70b-instruct"]),
        ("generic", "通用模型", "通用", "用于未知模型、私有别名及其他厂商。", []),
    )
)
MODEL_VENDOR_MAP: dict[str, ModelVendorInfo] = {vendor.vendor_id: vendor for vendor in MODEL_VENDORS}
VALID_VENDOR_IDS: frozenset[str] = frozenset(MODEL_VENDOR_MAP)

MODEL_TRACK_SPECS: tuple[tuple[str, str, str, CapabilityBand, str], ...] = (
    ("gpt_6_3_astra", "GPT-6.3 Astra", "openai", "apex", "*gpt-6.3-astra*|*6.3-astra*|*6-3-astra*"),
    ("gpt_6_2_astra", "GPT-6.2 Astra", "openai", "apex", "*gpt-6.2-astra*|*6.2-astra*|*6-2-astra*"),
    ("gpt_6_2_sol", "GPT-6.2 Sol", "openai", "flagship", "*gpt-6.2-sol*|*6.2-sol*"),
    ("gpt_6_1_sol", "GPT-6.1 Sol", "openai", "flagship", "*gpt-6.1-sol*|*6.1-sol*"),
    ("gpt_6_1_terra", "GPT-6.1 Terra", "openai", "balanced", "*gpt-6.1-terra*|*6.1-terra*"),
    ("gpt_6_1_luna", "GPT-6.1 Luna", "openai", "fast", "*gpt-6.1-luna*|*6.1-luna*"),
    ("gpt_5_6_luna", "GPT-5.6 Luna", "openai", "fast", "*gpt-5.6-luna*|*5.6-luna*"),
    ("claude_fable_5_2", "Claude Fable 5.2", "anthropic", "apex", "*fable*|*mythos*"),
    ("claude_opus_5_5", "Claude Opus", "anthropic", "flagship", "*claude-opus*|*opus*"),
    ("gemini_4_neon", "Gemini 4 Neon", "google", "apex", "*gemini*neon*"),
    ("gemini_4_carbon", "Gemini 4 Carbon", "google", "apex", "*gemini*carbon*"),
    ("gemini_4_hydrogen", "Gemini 4 Hydrogen", "google", "balanced", "*gemini*hydrogen*"),
    ("deepseek_v4_pro", "DeepSeek V4 Pro", "deepseek", "balanced", "*deepseek*v4*pro*|*deepseek-v4-pro*"),
    ("deepseek_v4_1_flash", "DeepSeek V4.1 Flash", "deepseek", "fast", "*deepseek*v4*flash*|*deepseek-flash*"),
)
# Internal 6-tier AA Intelligence Index v5.x calibration ladder (E=25-35 .. S=63-66+).
TRACK_DIFFICULTY_LEVEL: dict[str, str] = {
    "gpt_6_3_astra": "S",
    "claude_fable_5_2": "S",
    "gpt_6_2_astra": "A+",
    "gemini_4_neon": "A+",
    "gemini_4_carbon": "A-",
    "claude_opus_5_5": "B+",
    "gpt_6_2_sol": "B",
    "gpt_6_1_sol": "B-",
    "gemini_4_hydrogen": "C+",
    "gpt_6_1_terra": "C",
    "deepseek_v4_pro": "C",
    "gpt_6_1_luna": "D",
    "gpt_5_6_luna": "E",
    "deepseek_v4_1_flash": "E",
}
MODEL_TRACKS: tuple[ModelTrackInfo, ...] = tuple(
    ModelTrackInfo(track_id=key, label=label, vendor_id=vendor_id, capability_band=band)
    for key, label, vendor_id, band, _ in MODEL_TRACK_SPECS
)
MODEL_TRACK_MAP = {track.track_id: track for track in MODEL_TRACKS}
VALID_MODEL_TRACKS = frozenset(MODEL_TRACK_MAP)

_MODEL_VENDOR_PATTERNS = (
    ("deepseek", "*deepseek*", "deepseek-ai/*"),
    ("anthropic", "*claude*|*fable*|*mythos*|*opus*|*sonnet*|*haiku*", "anthropic/*"),
    ("google", "*gemini*|*gemma*", "google/*|vertex*gemini*"),
    ("qwen", "*qwen*|*qwq*|*qvq*", "qwen/*|alibaba/*"),
    ("glm", "*glm*|*chatglm*", "zai-org/*|zhipu*/*"),
    ("kimi", "*kimi*|*moonshot*", "moonshotai/*"),
    ("minimax", "*minimax*|*abab*", "minimax/*"),
    ("doubao", "*doubao*|*seed-code*|*seed-1.*|*seed-2.*|*seed-thinking*", "bytedance/*|volcengine/*"),
    ("xai", "*grok*", "x-ai/*|xai/*"),
    ("mistral", "*mistral*|*devstral*|*codestral*|*magistral*|*mixtral*", "mistralai/*"),
    ("meta", "*llama*", "meta-llama/*"),
    ("openai", "gpt-*|chatgpt-*|*codex*|*astra*|*-sol|*-sol-*|*-terra|*-terra-*|*-luna|*-luna-*|o1|o1-*|o3|o3-*|o4|o4-*", "openai/*"),
)
_AGENT_DEFAULT_VENDORS = {"codex": "openai", "claude_code": "anthropic", "gemini_cli": "google", "deepseek_harness": "deepseek"}


class ModelProfileSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: Literal["flagship_reasoning", "balanced_coding", "fast_lightweight"]
    name: str
    bench_pass_threshold: float
    fast_downgrade_ratio: float
    slow_ratio_threshold: float
    judge_divergence_threshold: float = 25.0
    severe_cap_threshold: int = 40
    moderate_cap_threshold: int = 60


MODEL_PROFILES = {
    "flagship_reasoning": ModelProfileSpec(
        id="flagship_reasoning", name="旗舰深度推理", bench_pass_threshold=80,
        fast_downgrade_ratio=0.50, slow_ratio_threshold=1.60,
    ),
    "balanced_coding": ModelProfileSpec(
        id="balanced_coding", name="均衡编程主力", bench_pass_threshold=75,
        fast_downgrade_ratio=0.45, slow_ratio_threshold=1.40,
    ),
    "fast_lightweight": ModelProfileSpec(
        id="fast_lightweight", name="轻量极速", bench_pass_threshold=65,
        fast_downgrade_ratio=0.30, slow_ratio_threshold=1.25,
        severe_cap_threshold=35, moderate_cap_threshold=55,
    ),
}
_APEX = re.compile(r"\b(?:astra|fable|mythos|carbon)\b")
_LIGHT = re.compile(r"\b(?:mini|flash|haiku|nano|lite|luna|hydrogen|turbo|air|7b|8b|14b)\b")
_BALANCED = re.compile(r"\b(?:terra|sonnet)\b")
_FLAGSHIP = re.compile(
    r"\b(?:o[134]|astra|fable|mythos|opus|gpt-6|sol|pro|carbon|neon|deepseek-r1|reasoner|qwq|glm-5|glm-4\.7|"
    r"kimi-k2|minimax-m2|grok-4|devstral|maverick|405b)\b"
)
_EFFORT_SUFFIX = re.compile(r".+-(low|medium|high|xhigh)")
_GATEWAY_SUFFIX = re.compile(r"(?::(?:free|thinking))+$")


def resolve_model_profile(
    requested: ModelProfileId, agent_id: AgentId, model: str | None, reasoning_effort: str | None,
) -> ModelProfileSpec:
    if requested != "auto":
        return MODEL_PROFILES[requested]
    name = _model_slug(model)
    effort = (reasoning_effort or "").strip().lower() or infer_effort_from_slug(model)
    if effort in {"high", "xhigh", "max", "ultra"}:
        return MODEL_PROFILES["flagship_reasoning"]
    if effort == "low" or _LIGHT.search(name):
        return MODEL_PROFILES["fast_lightweight"]
    if _FLAGSHIP.search(name) and not _BALANCED.search(name):
        return MODEL_PROFILES["flagship_reasoning"]
    return MODEL_PROFILES["balanced_coding"]


def _family_standards(
    family: str,
    name: str,
    pattern: str,
    telemetry: ReasoningTelemetryMode,
    fast_ratio: float,
    slow_ratio: float,
    rows: tuple[tuple[str, float, float, float, float, int, int, Literal["lite", "standard", "deep", "ultra"]], ...],
) -> tuple[tuple[str, ModelStandardRule], ...]:
    return tuple(
        (family, ModelStandardRule(
            model_pattern=pattern, effort=effort, label=f"{name} ({effort})",
            correctness_pass=passing, correctness_full=full, discipline_pass=discipline, craft_pass=craft,
            reasoning_telemetry_mode=telemetry, min_reasoning_tokens=tokens,
            min_reasoning_duration_ms=duration, fast_downgrade_ratio=fast_ratio,
            slow_ratio_threshold=slow_ratio, recommended_tier=tier,
        ))
        for efforts, passing, full, discipline, craft, tokens, duration, tier in rows
        for effort in efforts.split("/")
    )


# Rows are effort(s), correctness pass/full, discipline, craft, tokens, milliseconds, and tier.
# Use named vendor families before broad mini/nano matches, and specific OpenAI families
# before the broader GPT/Codex patterns.
BUILTIN_MODEL_STANDARDS: tuple[tuple[str, ModelStandardRule], ...] = (
    *_family_standards(
        "claude_opus", "Claude Opus", "*claude-fable*|*fable*|*claude-mythos*|*mythos*|*claude-opus*|*opus*", "duration_or_density", 0.50, 1.60, (
            ("xhigh/max", 90, 96, 96, 90, 0, 3600, "ultra"),
            ("high", 88, 95, 95, 88, 0, 2300, "deep"),
            ("medium", 87, 94, 94, 85, 0, 900, "deep"),
            ("low", 85, 93, 92, 82, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "claude_sonnet", "Claude Sonnet", "*claude-sonnet*|*sonnet*", "duration_or_density", 0.45, 1.45, (
            ("xhigh/max", 85, 93, 93, 85, 0, 2600, "deep"),
            ("high", 83, 91, 91, 83, 0, 1700, "deep"),
            ("medium", 78, 88, 88, 79, 0, 700, "standard"),
            ("low", 72, 83, 85, 74, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "claude_haiku", "Claude Haiku", "*claude-haiku*|*haiku*", "none", 0.30, 1.25, (
            ("low/medium/high/xhigh/max", 65, 78, 82, 69, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "gemini_pro", "Gemini Pro", "*gemini*pro*|*gemini*carbon*",
        "tokens_and_duration", 0.48, 1.60, (
            ("max", 89, 96, 95, 89, 700, 3600, "ultra"),
            ("xhigh", 87, 95, 94, 87, 550, 2800, "ultra"),
            ("high", 85, 93, 92, 85, 400, 2100, "deep"),
            ("medium", 79, 88, 87, 79, 150, 800, "standard"),
            ("low", 72, 82, 83, 73, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "gemini_balanced", "Gemini 均衡", "*gemini*neon*", "tokens_and_duration", 0.42, 1.45, (
            ("xhigh/max", 82, 91, 90, 82, 320, 1600, "deep"),
            ("high", 80, 89, 88, 80, 220, 1100, "deep"),
            ("medium", 75, 85, 85, 75, 80, 500, "standard"),
            ("low", 69, 80, 82, 71, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "gemini_flash", "Gemini Flash", "*gemini*flash*|*gemini*hydrogen*", "tokens_and_duration", 0.32, 1.30, (
            ("xhigh/max", 76, 86, 87, 76, 160, 750, "standard"),
            ("high", 73, 84, 85, 74, 90, 450, "standard"),
            ("medium/low", 67, 79, 82, 70, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "deepseek_reasoning", "DeepSeek 推理", "*deepseek*v4*pro*|*deepseek*r1*|*deepseek*reasoner*|*deepseek*thinking*|*deepseek*speciale*",
        "tokens_and_duration", 0.50, 1.60, (
            ("low", 78, 88, 85, 76, 0, 0, "standard"),
            ("medium", 82, 91, 89, 81, 160, 850, "deep"),
            ("high", 84, 93, 92, 84, 300, 1900, "deep"),
            ("xhigh", 87, 95, 94, 87, 450, 2800, "ultra"),
            ("max", 89, 96, 95, 89, 600, 3600, "ultra"),
        ),
    ),
    *_family_standards(
        "deepseek_coding", "DeepSeek 编程", "*deepseek*v3*|*deepseek*chat*|*deepseek*coder*|*deepseek*",
        "none", 0.43, 1.45, (
            ("low", 76, 86, 85, 75, 0, 0, "standard"),
            ("medium", 79, 89, 88, 79, 0, 0, "standard"),
            ("high", 82, 90, 90, 82, 0, 0, "deep"),
            ("xhigh/max", 84, 92, 92, 84, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "qwen_fast", "Qwen 轻量", "*qwen*turbo*|*qwen*flash*|*qwen*-7b*|*qwen*-8b*|*qwen*-14b*|*qwen*mini*",
        "none", 0.31, 1.27, (
            ("low", 66, 77, 81, 68, 0, 0, "lite"),
            ("medium", 69, 80, 83, 71, 0, 0, "lite"),
            ("high/xhigh/max", 73, 84, 85, 74, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "qwen_flagship", "Qwen 旗舰", "*qwen3*max*|*qwen3*coder*|*qwen*coder*max*|*qwen*thinking*|*qwq*|*qvq*",
        "tokens_and_duration", 0.47, 1.55, (
            ("low", 78, 88, 85, 76, 0, 0, "standard"),
            ("medium", 81, 90, 88, 80, 100, 650, "standard"),
            ("high", 84, 93, 91, 83, 270, 1500, "deep"),
            ("xhigh", 86, 94, 93, 85, 380, 2200, "deep"),
            ("max", 87, 95, 94, 87, 500, 2900, "ultra"),
        ),
    ),
    *_family_standards(
        "qwen_balanced", "Qwen 均衡", "*qwen*", "none", 0.41, 1.40, (
            ("low", 73, 83, 83, 73, 0, 0, "lite"),
            ("medium", 76, 86, 86, 76, 0, 0, "standard"),
            ("high", 79, 89, 88, 79, 0, 0, "deep"),
            ("xhigh/max", 82, 91, 90, 82, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "glm_fast", "GLM 轻量", "*glm*air*|*glm*flash*|*glm*lite*", "none", 0.31, 1.27, (
            ("low", 66, 77, 81, 68, 0, 0, "lite"),
            ("medium", 69, 80, 83, 71, 0, 0, "lite"),
            ("high/xhigh/max", 73, 84, 85, 74, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "glm_flagship", "GLM 旗舰", "*glm-5*|*glm-4.7*|*glm-4.6*|*glm-4.5*|*glm-z1*|*glm*thinking*",
        "tokens_and_duration", 0.47, 1.55, (
            ("low", 78, 88, 85, 76, 0, 0, "standard"),
            ("medium", 81, 90, 88, 80, 120, 700, "standard"),
            ("high", 84, 93, 91, 83, 280, 1550, "deep"),
            ("xhigh", 86, 94, 93, 85, 400, 2300, "deep"),
            ("max", 87, 95, 94, 87, 520, 3000, "ultra"),
        ),
    ),
    *_family_standards(
        "glm_balanced", "GLM 均衡", "*glm*|*chatglm*", "none", 0.41, 1.40, (
            ("low", 72, 82, 83, 72, 0, 0, "lite"),
            ("medium", 75, 85, 86, 75, 0, 0, "standard"),
            ("high", 78, 88, 88, 78, 0, 0, "deep"),
            ("xhigh/max", 81, 90, 90, 81, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "kimi_flagship", "Kimi 旗舰", "*kimi-k2*|*kimi*thinking*", "tokens_and_duration", 0.48, 1.55, (
            ("low", 79, 88, 86, 77, 0, 0, "standard"),
            ("medium", 82, 90, 89, 81, 120, 750, "standard"),
            ("high", 85, 93, 92, 84, 280, 1650, "deep"),
            ("xhigh", 87, 94, 93, 86, 420, 2400, "ultra"),
            ("max", 88, 95, 94, 88, 550, 3200, "ultra"),
        ),
    ),
    *_family_standards(
        "kimi_balanced", "Kimi 均衡", "*kimi*|*moonshot*", "none", 0.41, 1.40, (
            ("low", 73, 83, 83, 73, 0, 0, "lite"),
            ("medium", 76, 86, 86, 76, 0, 0, "standard"),
            ("high", 79, 88, 88, 79, 0, 0, "deep"),
            ("xhigh/max", 81, 90, 90, 81, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "minimax_flagship", "MiniMax 旗舰", "*minimax-m2*|*minimax-m1*|*minimax*reasoning*",
        "tokens_and_duration", 0.46, 1.52, (
            ("low", 78, 87, 85, 76, 0, 0, "standard"),
            ("medium", 81, 90, 88, 79, 100, 650, "standard"),
            ("high", 83, 92, 91, 82, 250, 1450, "deep"),
            ("xhigh", 85, 93, 92, 84, 360, 2050, "deep"),
            ("max", 86, 94, 93, 86, 480, 2750, "ultra"),
        ),
    ),
    *_family_standards(
        "minimax_balanced", "MiniMax 均衡", "*minimax*|*abab*", "none", 0.40, 1.40, (
            ("low", 72, 82, 83, 72, 0, 0, "lite"),
            ("medium", 75, 85, 86, 75, 0, 0, "standard"),
            ("high", 78, 87, 88, 78, 0, 0, "deep"),
            ("xhigh/max", 80, 89, 89, 80, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "doubao_fast", "Doubao 轻量", "*doubao*lite*|*doubao*mini*|*doubao*flash*", "none", 0.31, 1.27, (
            ("low", 66, 77, 81, 68, 0, 0, "lite"),
            ("medium", 69, 80, 83, 71, 0, 0, "lite"),
            ("high/xhigh/max", 73, 84, 85, 74, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "doubao_flagship", "Doubao 旗舰",
        "*doubao*seed*code*|*doubao*seed-2*|*doubao*seed-1.6*|*doubao*thinking*|*seed-code*|*seed-thinking*",
        "tokens_and_duration", 0.46, 1.52, (
            ("low", 78, 87, 85, 76, 0, 0, "standard"),
            ("medium", 81, 90, 88, 79, 100, 650, "standard"),
            ("high", 83, 92, 91, 82, 250, 1450, "deep"),
            ("xhigh", 85, 93, 92, 84, 360, 2050, "deep"),
            ("max", 86, 94, 93, 86, 480, 2750, "ultra"),
        ),
    ),
    *_family_standards(
        "doubao_balanced", "Doubao 均衡", "*doubao*|*seed-1.*|*seed-2.*", "none", 0.41, 1.40, (
            ("low", 72, 82, 83, 72, 0, 0, "lite"),
            ("medium", 75, 85, 86, 75, 0, 0, "standard"),
            ("high", 78, 88, 88, 78, 0, 0, "deep"),
            ("xhigh/max", 81, 90, 90, 81, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "xai_fast", "Grok 极速", "*grok*mini*|*grok*fast*", "none", 0.33, 1.30, (
            ("low", 70, 81, 82, 70, 0, 0, "lite"),
            ("medium", 73, 84, 85, 73, 0, 0, "standard"),
            ("high/xhigh/max", 76, 86, 87, 76, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "xai_flagship", "Grok 旗舰", "*grok*", "tokens_and_duration", 0.48, 1.56, (
            ("low", 79, 89, 86, 77, 0, 0, "standard"),
            ("medium", 82, 91, 89, 81, 130, 800, "standard"),
            ("high", 85, 93, 92, 85, 300, 1700, "deep"),
            ("xhigh", 87, 94, 94, 87, 440, 2500, "ultra"),
            ("max", 88, 95, 95, 88, 570, 3300, "ultra"),
        ),
    ),
    *_family_standards(
        "mistral_flagship", "Mistral 旗舰", "*devstral*|*magistral*|*mistral-large*|*codestral*",
        "none", 0.44, 1.46, (
            ("low", 75, 85, 84, 75, 0, 0, "standard"),
            ("medium", 79, 88, 87, 78, 0, 0, "standard"),
            ("high", 82, 90, 90, 81, 0, 0, "deep"),
            ("xhigh", 84, 92, 91, 83, 0, 0, "deep"),
            ("max", 85, 93, 92, 85, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "mistral_balanced", "Mistral 均衡", "*mistral*|*mixtral*", "none", 0.39, 1.38, (
            ("low", 70, 80, 82, 71, 0, 0, "lite"),
            ("medium", 73, 83, 85, 74, 0, 0, "standard"),
            ("high", 76, 86, 87, 76, 0, 0, "standard"),
            ("xhigh/max", 78, 88, 89, 78, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "meta_flagship", "Llama 旗舰", "*llama-4*maverick*|*llama-3.1-405b*|*llama-3.3-70b*|*llama-4*",
        "none", 0.44, 1.45, (
            ("low", 74, 84, 84, 74, 0, 0, "standard"),
            ("medium", 78, 87, 87, 77, 0, 0, "standard"),
            ("high", 81, 89, 89, 80, 0, 0, "deep"),
            ("xhigh", 83, 91, 91, 82, 0, 0, "deep"),
            ("max", 84, 92, 92, 84, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "meta_balanced", "Llama 均衡", "*llama*", "none", 0.38, 1.36, (
            ("low", 68, 78, 81, 69, 0, 0, "lite"),
            ("medium", 71, 81, 84, 72, 0, 0, "standard"),
            ("high", 74, 84, 86, 74, 0, 0, "standard"),
            ("xhigh/max", 76, 86, 88, 76, 0, 0, "deep"),
        ),
    ),
    *_family_standards(
        "openai_fast", "OpenAI 轻量", "*mini*|*nano*|*luna*|*lite*", "tokens_and_duration", 0.30, 1.25, (
            ("high/xhigh/max", 73, 84, 85, 74, 0, 0, "standard"),
            ("medium", 69, 81, 83, 71, 0, 0, "lite"),
            ("low", 65, 78, 81, 68, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "openai_flagship", "OpenAI 旗舰", "*astra*|gpt-5.4*|gpt-5.3*|gpt-5.2*|gpt-6*|o3*|o4*|*codex-max*",
        "tokens_and_duration", 0.50, 1.60, (
            ("max", 90, 97, 96, 90, 900, 4500, "ultra"),
            ("xhigh", 88, 95, 94, 88, 700, 3500, "ultra"),
            ("high", 85, 93, 92, 85, 450, 2200, "deep"),
            ("medium", 80, 88, 88, 80, 150, 800, "standard"),
            ("low", 72, 82, 84, 72, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "openai_balanced", "OpenAI 均衡", "*terra*|gpt-5*|gpt-4.1*|*codex*", "tokens_and_duration", 0.45, 1.45, (
            ("xhigh/max", 83, 92, 91, 83, 360, 1800, "deep"),
            ("high", 81, 90, 89, 81, 260, 1300, "deep"),
            ("medium", 76, 86, 86, 76, 100, 600, "standard"),
            ("low", 70, 81, 82, 71, 0, 0, "lite"),
        ),
    ),
)


def _model_slug(model: str | None) -> str:
    return (model or "").casefold().replace("_", "-").rsplit("/", 1)[-1]


def infer_effort_from_slug(model: str | None) -> str | None:
    match = _EFFORT_SUFFIX.fullmatch(_GATEWAY_SUFFIX.sub("", _model_slug(model)))
    return match[1] if match else None


def _pattern_parts(pattern: str) -> list[str]:
    return pattern.casefold().replace("_", "-").split("|")


def _match_slug(slug: str, pattern: str) -> bool:
    return any(fnmatchcase(slug, part) for part in _pattern_parts(pattern))


def _matches_model_pattern(model: str | None, pattern: str) -> bool:
    return _match_slug(_model_slug(model), pattern)


def resolve_model_track(model: str | None) -> ModelTrackInfo | None:
    slug = _model_slug((model or "").strip())
    return next((MODEL_TRACK_MAP[key] for key, _, _, _, pattern in MODEL_TRACK_SPECS
                 if _match_slug(slug, pattern)), None)


def _builtin_model_standard(model: str | None, effort: str) -> tuple[str, ModelStandardRule | None]:
    slug = _model_slug(model)
    base_slug = _GATEWAY_SUFFIX.sub("", slug)
    family = next((name for name, rule in BUILTIN_MODEL_STANDARDS
                   if _match_slug(slug, rule.model_pattern) or _match_slug(base_slug, rule.model_pattern)), "generic")
    if family == "openai_flagship" and (_match_slug(slug, "*terra*") or _match_slug(base_slug, "*terra*")):
        family = "openai_balanced"
    builtin_effort = "low" if effort in {"minimal", "none"} else (effort or "medium")
    rule = next((rule for name, rule in BUILTIN_MODEL_STANDARDS
                 if name == family and rule.effort == builtin_effort), None)
    return family, rule


_APEX_SLUG_PATTERNS = "*astra*|*fable*|*mythos*|*gemini*carbon*|*gemini*neon*"


def resolve_model_capability_band(model: str | None, agent_id: AgentId | None = None) -> CapabilityBand:
    model = (model or "").strip()
    if (track := resolve_model_track(model)) is not None:
        return track.capability_band
    slug = _model_slug(model)
    base_slug = _GATEWAY_SUFFIX.sub("", slug)
    if _match_slug(slug, _APEX_SLUG_PATTERNS) or _match_slug(base_slug, _APEX_SLUG_PATTERNS):
        return "apex"
    family, _ = _builtin_model_standard(model, "")
    if family.endswith("_fast") or family in {"claude_haiku", "gemini_flash"}:
        return "fast"
    if family.endswith("_flagship") or family in {"claude_opus", "gemini_pro", "gemini_balanced", "deepseek_reasoning"}:
        return "flagship"
    if family == "generic":
        if _APEX.search(slug):
            return "apex"
        if _LIGHT.search(slug):
            return "fast"
        if _FLAGSHIP.search(slug) and not _BALANCED.search(slug):
            return "flagship"
    return "balanced"


def detect_model_vendor(
    model: str | None,
    agent_id: AgentId | None = None,
    vendor_override: str | None = None,
) -> VendorDetectionResult:
    model = (model or "").strip()
    vendor_id = (vendor_override or "").casefold()
    matched_by: Literal["model", "agent_default", "manual", "fallback"] = "manual"
    if vendor_id not in MODEL_VENDOR_MAP:
        matched_by = "model"
        slug = _model_slug(model)
        base_slug = _GATEWAY_SUFFIX.sub("", slug)
        vendor_id = next((key for key, pattern, _ in _MODEL_VENDOR_PATTERNS
                          if _match_slug(slug, pattern) or _match_slug(base_slug, pattern)), "")
        if not vendor_id:
            path = model.casefold().replace("_", "-")
            vendor_id = next((key for key, _, pattern in _MODEL_VENDOR_PATTERNS if _match_slug(path, pattern)), "")
        if not vendor_id:
            vendor_id = _AGENT_DEFAULT_VENDORS.get(agent_id, "generic") if not model else "generic"
            matched_by = "fallback" if vendor_id == "generic" else "agent_default"

    vendor = MODEL_VENDOR_MAP[vendor_id]
    track = resolve_model_track(model)
    if track is not None and track.vendor_id != vendor_id:
        track = None
    family, rule = _builtin_model_standard(model, infer_effort_from_slug(model) or "")
    tier = rule.recommended_tier if rule is not None else None
    if tier == "frontier":
        tier = "deep"
    return VendorDetectionResult(
        vendor_id=vendor_id, name=vendor.name, short_name=vendor.short_name,
        matched_by=matched_by, model_family=family,
        recommended_tier=tier if tier in {"lite", "standard", "deep", "ultra"} else "standard",
        capability_band=resolve_model_capability_band(model, agent_id),
        model_track=track.track_id if track else None,
        model_track_label=track.label if track else None,
    )


def _suite_match_rank(model: str | None, effort: str, rule: ModelStandardRule) -> tuple[int, bool]:
    slug = _model_slug(model)
    parts = _pattern_parts(rule.model_pattern)
    specific_model = bool(slug) and any(part != "*" and fnmatchcase(slug, part) for part in parts)
    return 2 * specific_model + (rule.effort == effort), bool(slug) and slug in parts


def _apply_model_standard(
    rule: ModelStandardRule, source: Literal["suite", "builtin", "profile"], family: str,
) -> AppliedModelStandard:
    return AppliedModelStandard(
        source=source, vendor_family=family, matched_pattern=rule.model_pattern, matched_effort=rule.effort,
        **rule.model_dump(exclude={"model_pattern", "effort"}),
    )


def resolve_model_standard(
    requested: ModelProfileId, agent_id: AgentId, model: str | None, reasoning_effort: str | None,
    suite: BenchmarkSuite | None = None,
) -> tuple[ModelProfileSpec, AppliedModelStandard]:
    """Resolve suite rules, then the built-in matrix, then the legacy profile.

    Auto ranks model+effort above model+wildcard, wildcard+effort, and both wildcards.
    Literal names win ties; otherwise declaration order wins. A manual profile
    bypasses the matrix and broad suite rules, but a suite rule naming the exact
    model still takes precedence. An unspecified effort matches wildcard rules.
    """
    profile = resolve_model_profile(requested, agent_id, model, reasoning_effort)
    explicit_effort = (reasoning_effort or "").strip().lower()
    effort = explicit_effort or (infer_effort_from_slug(model) or "")
    family, builtin = _builtin_model_standard(model, effort)
    candidates = []
    if suite is not None:
        for rule in suite.model_standards:
            if rule.effort not in {"*", effort} or not _matches_model_pattern(model, rule.model_pattern):
                continue
            rank = _suite_match_rank(model, effort, rule)
            if requested == "auto" or rank[1]:
                candidates.append((rank, rule))
    suite_match = max(candidates, key=lambda candidate: candidate[0], default=None)
    if suite_match is not None:
        standard = _apply_model_standard(suite_match[1], "suite", family)
    elif requested == "auto" and builtin is not None:
        standard = _apply_model_standard(builtin, "builtin", family)
    else:
        standard = _apply_model_standard(ModelStandardRule(
            model_pattern="*", label=profile.name, correctness_pass=profile.bench_pass_threshold,
            correctness_full=min(100.0, profile.bench_pass_threshold + 10.0),
            reasoning_telemetry_mode="none", fast_downgrade_ratio=profile.fast_downgrade_ratio,
            slow_ratio_threshold=profile.slow_ratio_threshold,
        ), "profile", family)
        return profile, standard

    return profile.model_copy(update={
        "bench_pass_threshold": standard.correctness_pass,
        "fast_downgrade_ratio": standard.fast_downgrade_ratio,
        "slow_ratio_threshold": standard.slow_ratio_threshold,
    }), standard
