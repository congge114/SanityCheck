from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from core.models import AgentId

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
_FLAGSHIP = re.compile(r"\b(?:o[134]|opus|gpt-6|sol|pro)\b")


def resolve_model_profile(
    requested: ModelProfileId, agent_id: AgentId, model: str | None, reasoning_effort: str | None,
) -> ModelProfileSpec:
    if requested != "auto":
        return MODEL_PROFILES[requested]
    name = (model or "").casefold().replace("_", "-").rsplit("/", 1)[-1]
    effort = (reasoning_effort or "").casefold()
    if effort in {"high", "xhigh", "max", "ultra"}:
        return MODEL_PROFILES["flagship_reasoning"]
    if effort == "low" or _LIGHT.search(name):
        return MODEL_PROFILES["fast_lightweight"]
    if _FLAGSHIP.search(name):
        return MODEL_PROFILES["flagship_reasoning"]
    return MODEL_PROFILES["balanced_coding"]
