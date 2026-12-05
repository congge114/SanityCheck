from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Literal

from pydantic import BaseModel, ConfigDict

from core.models import (
    AgentId, AppliedModelStandard, BenchmarkSuite, ModelStandardRule, ReasoningTelemetryMode,
)

ModelProfileId = Literal["auto", "flagship_reasoning", "balanced_coding", "fast_lightweight"]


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
_LIGHT = re.compile(r"\b(?:mini|flash|haiku|nano|lite|luna)\b")
_FLAGSHIP = re.compile(r"\b(?:o[134]|opus|gpt-6|sol|pro|neon|hydrogen)\b")
_EFFORT_SUFFIX = re.compile(r".+-(low|medium|high|xhigh)")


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
    if _FLAGSHIP.search(name):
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
        "claude_opus", "Claude Opus", "*claude-opus*|*opus*", "duration_or_density", 0.50, 1.60, (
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
        "gemini_pro", "Gemini Pro", "*gemini*pro*|*gemini-4-neon*|*gemini-4-hydrogen*",
        "tokens_and_duration", 0.48, 1.60, (
            ("max", 89, 96, 95, 89, 700, 3600, "ultra"),
            ("xhigh", 87, 95, 94, 87, 550, 2800, "ultra"),
            ("high", 85, 93, 92, 85, 400, 2100, "deep"),
            ("medium", 79, 88, 87, 79, 150, 800, "standard"),
            ("low", 72, 82, 83, 73, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "gemini_balanced", "Gemini 均衡", "*gemini-4-carbon*", "tokens_and_duration", 0.42, 1.45, (
            ("xhigh/max", 82, 91, 90, 82, 320, 1600, "deep"),
            ("high", 80, 89, 88, 80, 220, 1100, "deep"),
            ("medium", 75, 85, 85, 75, 80, 500, "standard"),
            ("low", 69, 80, 82, 71, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "gemini_flash", "Gemini Flash", "*gemini*flash*", "tokens_and_duration", 0.32, 1.30, (
            ("xhigh/max", 76, 86, 87, 76, 160, 750, "standard"),
            ("high", 73, 84, 85, 74, 90, 450, "standard"),
            ("medium/low", 67, 79, 82, 70, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "openai_fast", "OpenAI 轻量", "*mini*|*nano*", "tokens_and_duration", 0.30, 1.25, (
            ("high/xhigh/max", 73, 84, 85, 74, 0, 0, "standard"),
            ("medium", 69, 81, 83, 71, 0, 0, "lite"),
            ("low", 65, 78, 81, 68, 0, 0, "lite"),
        ),
    ),
    *_family_standards(
        "openai_flagship", "OpenAI 旗舰", "gpt-5.4*|gpt-5.3*|gpt-5.2*|gpt-6*|o3*|o4*|*codex-max*",
        "tokens_and_duration", 0.50, 1.60, (
            ("max", 90, 97, 96, 90, 900, 4500, "ultra"),
            ("xhigh", 88, 95, 94, 88, 700, 3500, "ultra"),
            ("high", 85, 93, 92, 85, 450, 2200, "deep"),
            ("medium", 80, 88, 88, 80, 150, 800, "standard"),
            ("low", 72, 82, 84, 72, 0, 0, "standard"),
        ),
    ),
    *_family_standards(
        "openai_balanced", "OpenAI 均衡", "gpt-5*|gpt-4.1*|*codex*", "tokens_and_duration", 0.45, 1.45, (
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
    match = _EFFORT_SUFFIX.fullmatch(_model_slug(model))
    return match[1] if match else None


def _pattern_parts(pattern: str) -> list[str]:
    return pattern.casefold().replace("_", "-").split("|")


def _matches_model_pattern(model: str | None, pattern: str) -> bool:
    slug = _model_slug(model)
    return any(fnmatchcase(slug, part) for part in _pattern_parts(pattern))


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
    family = next((
        name for name, rule in BUILTIN_MODEL_STANDARDS if _matches_model_pattern(model, rule.model_pattern)
    ), "generic")
    candidates = []
    if suite is not None:
        for rule in suite.model_standards:
            if rule.effort not in {"*", effort} or not _matches_model_pattern(model, rule.model_pattern):
                continue
            rank = _suite_match_rank(model, effort, rule)
            if requested == "auto" or rank[1]:
                candidates.append((rank, rule))
    suite_match = max(candidates, key=lambda candidate: candidate[0], default=None)
    builtin_effort = "low" if effort in {"minimal", "none"} else (effort or "medium")
    if suite_match is not None:
        standard = _apply_model_standard(suite_match[1], "suite", family)
    elif requested == "auto" and (builtin := next(
        (rule for name, rule in BUILTIN_MODEL_STANDARDS if name == family and rule.effort == builtin_effort), None,
    )) is not None:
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
