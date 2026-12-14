from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from core.models import (
    AgentId, AstValidatorSpec, BenchmarkCase, BenchmarkSuite, CapabilityBand, FormatValidatorSpec, LlmJudgeValidatorSpec,
    SandboxStateValidatorSpec, SuiteMetadata, UnitTestValidatorSpec, VisionCaptchaValidatorSpec,
)
from core.paths import get_builtin_suites_dir, get_custom_suites_dir, get_suites_dir
from core.profiles import MODEL_TRACK_MAP, MODEL_VENDOR_MAP, VALID_MODEL_TRACKS, VALID_VENDOR_IDS
from probe.case_generator import CaseTemplateEngine
from probe.codex_runner import case_path_parts, safe_resolve_under_sandbox, sandbox_path_parts

_COMMON_BUILTINS = ("lite", "standard", "deep", "frontier", "ultra")
_VENDOR_BUILTINS = ("codex_suite", "claude_suite", "gemini_suite", "openai_api_suite")
_BUILTINS = (*_COMMON_BUILTINS, *_VENDOR_BUILTINS)
VendorTier = Literal["lite", "standard", "deep", "ultra"]
_VENDOR_TIERS: dict[VendorTier, tuple[int, str, float]] = {
    "lite": (2, "轻量", 0.86),
    "standard": (4, "标准", 0.94),
    "deep": (6, "深度", 0.97),
    "ultra": (8, "极限压测", 0.99),
}
_LEGACY_RESERVED = {*_BUILTINS, "template"}
_RESERVED = {
    *_LEGACY_RESERVED, "vendor_cases", "tier_cases",
    *(f"{vendor}_{tier}" for vendor in VALID_VENDOR_IDS for tier in _VENDOR_TIERS),
    *(f"{vendor}_{band}_{tier}" for vendor in VALID_VENDOR_IDS
      for band in ("fast", "flagship", "apex") for tier in _VENDOR_TIERS),
    *(f"model_{track_id}_{tier}" for track_id in VALID_MODEL_TRACKS for tier in _VENDOR_TIERS),
}

_VENDOR_SIGNATURES = {
    "deepseek": ("deepseek-seeded-ledger-verify", "deepseek-iterative-interval-index"),
    "qwen": ("qwen-seeded-schedule-audit", "qwen-patch-config-merger"),
    "glm": ("glm-seeded-ledger-audit", "glm-quota-window-guard"),
    "kimi": ("kimi-seeded-schedule-audit", "kimi-multi-doc-precedence"),
    "minimax": ("minimax-seeded-ledger-audit", "minimax-retry-backoff-fsm"),
    "doubao": ("doubao-seeded-schedule-audit", "doubao-order-idempotency-fix"),
    "xai": ("xai-seeded-ledger-audit", "xai-dag-topo-planner"),
    "mistral": ("mistral-seeded-schedule-audit", "mistral-stream-chunk-framer"),
    "meta": ("meta-seeded-ledger-audit", "meta-lru-ttl-shard-fix"),
}
_VENDOR_ANCHORS = {
    "openai": (
        "codex-seeded-ledger-audit", "codex-sliding-rate-limiter",
        "api-tool-single-file-fix", "codex-two-turn-protocol-patch",
        "frontier-anti-sycophancy", "frontier-surgical-refactor",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "anthropic": (
        "frontier-seeded-scheduler", "claude-anti-sycophancy-contract",
        "claude-cross-module-rollback", "claude-two-turn-spec-evolution",
        "claude-surgical-stream-dedup", "order-invariant",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "google": (
        "gemini-seeded-scheduler-trace", "gemini-conflict-doc-synthesis",
        "gemini-iterative-dag-engine", "gemini-two-turn-query-patch",
        "frontier-surgical-refactor", "order-invariant",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "deepseek": (
        "api-algorithm-ttl-cache", "codex-two-turn-protocol-patch",
        "order-invariant", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    "qwen": (
        "codex-sliding-rate-limiter", "claude-two-turn-spec-evolution",
        "frontier-surgical-refactor", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "glm": (
        "claude-surgical-stream-dedup", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "order-invariant",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "kimi": (
        "api-algorithm-ttl-cache", "claude-two-turn-spec-evolution",
        "frontier-conflicting-spec-audit", "unicode-fuzz",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "minimax": (
        "codex-sliding-rate-limiter", "codex-two-turn-protocol-patch",
        "frontier-surgical-refactor", "order-invariant",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    "doubao": (
        "claude-surgical-stream-dedup", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "xai": (
        "codex-sliding-rate-limiter", "codex-two-turn-protocol-patch",
        "frontier-surgical-refactor", "order-invariant",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "mistral": (
        "claude-surgical-stream-dedup", "claude-two-turn-spec-evolution",
        "frontier-surgical-refactor", "unicode-fuzz",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    "meta": (
        "api-algorithm-ttl-cache", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "unicode-fuzz",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "generic": (
        "api-seeded-ledger-json", "merge-intervals",
        "api-tool-single-file-fix", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "frontier-surgical-refactor",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
}
_FAST_BAND_SEQUENCE = (
    "fast-seeded-invoice-json", "merge-intervals", "api-tool-single-file-fix",
    "fast-two-turn-config-defaults", "fast-clean-csv-normalizer", "codex-sliding-rate-limiter",
    "warehouse-balance", "reservation-cache",
)
_FLAGSHIP_ANCHORS = {
    "openai": (
        "codex-seeded-ledger-audit", "frontier-surgical-refactor",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "codex-two-turn-protocol-patch", "ultra-async-singleflight",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "anthropic": (
        "frontier-seeded-scheduler", "claude-cross-module-rollback",
        "claude-anti-sycophancy-contract", "claude-two-turn-spec-evolution",
        "frontier-conflicting-spec-audit", "claude-surgical-stream-dedup",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "google": (
        "gemini-seeded-scheduler-trace", "gemini-iterative-dag-engine",
        "gemini-conflict-doc-synthesis", "gemini-two-turn-query-patch",
        "frontier-surgical-refactor", "frontier-conflicting-spec-audit",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "deepseek": (
        "frontier-surgical-refactor", "codex-two-turn-protocol-patch",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    "qwen": (
        "frontier-surgical-refactor", "claude-two-turn-spec-evolution",
        "gemini-conflict-doc-synthesis", "frontier-conflicting-spec-audit",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "glm": (
        "claude-cross-module-rollback", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "kimi": (
        "frontier-surgical-refactor", "claude-two-turn-spec-evolution",
        "frontier-conflicting-spec-audit", "gemini-conflict-doc-synthesis",
        "ultra-deep-context-audit", "ultra-three-turn-query",
    ),
    "minimax": (
        "claude-surgical-stream-dedup", "codex-two-turn-protocol-patch",
        "frontier-surgical-refactor", "frontier-anti-sycophancy",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    "doubao": (
        "frontier-surgical-refactor", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "xai": (
        "gemini-iterative-dag-engine", "gemini-two-turn-query-patch",
        "frontier-surgical-refactor", "frontier-conflicting-spec-audit",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "mistral": (
        "claude-surgical-stream-dedup", "claude-two-turn-spec-evolution",
        "frontier-surgical-refactor", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
    "meta": (
        "claude-cross-module-rollback", "api-two-turn-state-machine",
        "frontier-anti-sycophancy", "frontier-conflicting-spec-audit",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "generic": (
        "api-seeded-ledger-json", "frontier-surgical-refactor",
        "frontier-anti-sycophancy", "api-two-turn-state-machine",
        "frontier-conflicting-spec-audit", "gemini-iterative-dag-engine",
        "ultra-async-singleflight", "ultra-deep-context-audit",
    ),
}
_APEX_ANCHORS = {
    "openai": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "frontier-anti-sycophancy",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "anthropic": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "claude-anti-sycophancy-contract",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "google": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "gemini-conflict-doc-synthesis",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "deepseek": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "frontier-surgical-refactor",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "qwen": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "frontier-surgical-refactor",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "glm": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "claude-cross-module-rollback",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "kimi": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "gemini-conflict-doc-synthesis",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "minimax": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "frontier-surgical-refactor",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "doubao": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "frontier-anti-sycophancy",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "xai": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "gemini-iterative-dag-engine",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "mistral": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "claude-surgical-stream-dedup",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "meta": (
        "ultra-async-singleflight", "frontier-conflicting-spec-audit",
        "ultra-deep-context-audit", "claude-cross-module-rollback",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "generic": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "frontier-conflicting-spec-audit",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
}
_MODEL_TRACK_SEQUENCES = {
    # S · Sovereign (AA 63-66+): GPT-6.3 Astra, Claude Fable 5.2
    "gpt_6_3_astra": (
        "sovereign-seeded-constrained-reconfiguration", "sovereign-seeded-branch-merge-replay",
        "apex-seeded-optimal-migration-recovery", "apex-three-turn-transactional-lock-manager",
        "apex-causal-patch-ledger", "apex-two-turn-compensating-workflow",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "claude_fable_5_2": (
        "sovereign-seeded-constrained-reconfiguration", "sovereign-seeded-branch-merge-replay",
        "apex-seeded-optimal-migration-recovery", "apex-three-turn-transactional-lock-manager",
        "apex-causal-patch-ledger", "apex-two-turn-compensating-workflow",
        "ultra-deep-context-audit", "ultra-three-turn-query",
    ),
    # A+ · Frontier-Apex (AA 61-62): GPT-6.2 Astra, Gemini 4 Neon
    "gpt_6_2_astra": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "apex-three-turn-transactional-lock-manager",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    "gemini_4_neon": (
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "flagship-seeded-retroactive-window", "apex-three-turn-transactional-lock-manager",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    # A- · Frontier-Apex (AA 59-60): Gemini 4 Carbon
    "gemini_4_carbon": (
        "flagship-seeded-retroactive-window", "apex-seeded-bitemporal-index",
        "apex-causal-patch-ledger", "apex-two-turn-compensating-workflow",
        "apex-seeded-optimal-migration-recovery", "gemini-conflict-doc-synthesis",
        "ultra-deep-context-audit", "ultra-three-turn-query",
    ),
    # B+ / B / B- · High-Flagship (AA 55-59): Claude Opus 5.5, GPT-6.2 Sol, GPT-6.1 Sol
    "claude_opus_5_5": (
        "flagship-seeded-retroactive-window", "apex-seeded-bitemporal-index",
        "claude-cross-module-rollback", "apex-two-turn-compensating-workflow",
        "apex-causal-patch-ledger", "claude-anti-sycophancy-contract",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "gpt_6_2_sol": (
        "flagship-seeded-retroactive-window", "apex-seeded-bitemporal-index",
        "frontier-surgical-refactor", "apex-two-turn-lock-escalation",
        "frontier-conflicting-spec-audit", "apex-causal-patch-ledger",
        "ultra-async-singleflight", "ultra-three-turn-query",
    ),
    "gpt_6_1_sol": (
        "apex-seeded-dependency-budget", "apex-mvcc-snapshot-store",
        "flagship-seeded-retroactive-window", "apex-two-turn-lock-escalation",
        "frontier-conflicting-spec-audit", "apex-seeded-bitemporal-index",
        "ultra-async-singleflight", "ultra-incremental-dag",
    ),
    # C+ / C · Mid-Strong (AA 48-54): Gemini 4 Hydrogen, GPT-6.1 Terra, DeepSeek V4 Pro
    "gemini_4_hydrogen": (
        "apex-seeded-dependency-budget", "apex-mvcc-snapshot-store",
        "gemini-iterative-dag-engine", "apex-two-turn-lock-escalation",
        "frontier-conflicting-spec-audit", "ultra-async-singleflight",
        "ultra-incremental-dag", "ultra-deep-context-audit",
    ),
    "gpt_6_1_terra": (
        "apex-seeded-dependency-budget", "codex-sliding-rate-limiter",
        "apex-mvcc-snapshot-store", "codex-two-turn-protocol-patch",
        "frontier-surgical-refactor", "ultra-async-singleflight",
        "ultra-incremental-dag", "ultra-dynamic-ledger",
    ),
    "deepseek_v4_pro": (
        "apex-seeded-dependency-budget", "apex-mvcc-snapshot-store",
        "frontier-surgical-refactor", "apex-two-turn-lock-escalation",
        "frontier-conflicting-spec-audit", "ultra-async-singleflight",
        "ultra-incremental-dag", "ultra-three-turn-query",
    ),
    # D · Economy-Fast (AA 36-47): GPT-6.1 Luna
    "gpt_6_1_luna": (
        "fast-plus-seeded-tiered-invoice", "fast-plus-rule-router",
        "fast-clean-csv-normalizer", "fast-plus-two-turn-window-agg",
        "merge-intervals", "codex-sliding-rate-limiter",
        "warehouse-balance", "reservation-cache",
    ),
    # E · Lightweight (AA 25-35): GPT-5.6 Luna, DeepSeek V4.1 Flash
    "gpt_5_6_luna": (
        "fast-seeded-invoice-json", "fast-clean-csv-normalizer",
        "merge-intervals", "fast-two-turn-config-defaults",
        "api-tool-single-file-fix", "codex-sliding-rate-limiter",
        "warehouse-balance", "reservation-cache",
    ),
    "deepseek_v4_1_flash": (
        "fast-seeded-invoice-json", "fast-clean-csv-normalizer",
        "merge-intervals", "fast-two-turn-config-defaults",
        "fast-plus-rule-router", "codex-sliding-rate-limiter",
        "warehouse-balance", "reservation-cache",
    ),
}
_ANCHOR_IDS = {
    case_id for anchor_ids in (*_VENDOR_ANCHORS.values(), *_FLAGSHIP_ANCHORS.values(), *_APEX_ANCHORS.values(),
                              *_MODEL_TRACK_SEQUENCES.values(), _FAST_BAND_SEQUENCE)
    for case_id in anchor_ids
    if not case_id.startswith(("fast-", "flagship-", "apex-", "sovereign-"))
}
_EXTENSIONS = {".yaml", ".yml", ".json"}
_MAX_BYTES = 2 * 1024 * 1024
_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


class SuiteValidationError(ValueError):
    def __init__(self, field_errors: list[dict[str, Any]]) -> None:
        self.field_errors = field_errors
        super().__init__("; ".join(
            f"{'.'.join(map(str, item['path'])) or '<suite>'}: {item['message']}"
            for item in field_errors
        ))


def _error(path: list[str | int], message: str) -> SuiteValidationError:
    return SuiteValidationError([{"path": path, "message": message}])


def _assert_json_tree(value: Any) -> None:
    # SafeLoader allows shared and recursive aliases. Cap the expanded input before validation.
    pending = [(value, 0)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if depth > 80 or nodes > 100_000:
            raise _error([], "Suite structure exceeds the nesting or item limit")
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                raise _error([], "Mapping keys must be strings")
            pending.extend((entry, depth + 1) for entry in item.values())
        elif isinstance(item, list):
            pending.extend((entry, depth + 1) for entry in item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise _error([], "Non-finite numbers are not valid JSON")
        elif item is not None and not isinstance(item, (str, bool, int, float)):
            raise _error([], "Suite may only contain JSON-compatible values")


def _safe_case_path(path: str, location: list[str | int], errors: list[dict[str, Any]]) -> tuple[str, ...]:
    try:
        return tuple(part.casefold() for part in case_path_parts(path))
    except ValueError as exc:
        errors.append({"path": location, "message": str(exc)})
        return ()


def _check_cases(suite: BenchmarkSuite) -> None:
    errors: list[dict[str, Any]] = []
    case_ids = set()
    for index, case in enumerate(suite.cases):
        path: list[str | int] = ["cases", index]
        if case.id in case_ids:
            errors.append({"path": [*path, "id"], "message": "Duplicate case ID"})
        case_ids.add(case.id)
        if case.generator is not None:
            try:
                CaseTemplateEngine.materialize_case(case, 0)
            except ValueError as exc:
                errors.append({"path": [*path, "generator"], "message": str(exc)})
        fixture_files = set()
        fixture_parents = set()
        for fixture_index, fixture in enumerate(case.fixtures):
            loc = [*path, "fixtures", fixture_index, "path"]
            if parts := _safe_case_path(fixture.path, loc, errors):
                parents = {parts[:size] for size in range(1, len(parts))}
                if parts in fixture_files or parts in fixture_parents or fixture_files & parents:
                    errors.append({"path": loc, "message": "Fixture paths overlap"})
                fixture_files.add(parts)
                fixture_parents.update(parents)

        spec_ids = set()
        for spec_index, spec in enumerate(case.validators):
            loc = [*path, "validators", spec_index]
            if spec.id in spec_ids:
                errors.append({"path": [*loc, "id"], "message": "Duplicate validator ID"})
            spec_ids.add(spec.id)
            config_loc = [*loc, "config"]
            match spec:
                case AstValidatorSpec() if spec.config.target_file != "__stdout__":
                    _safe_case_path(spec.config.target_file, [*config_loc, "target_file"], errors)
                case FormatValidatorSpec() if spec.config.target != "agent_message":
                    _safe_case_path(spec.config.target, [*config_loc, "target"], errors)
                case UnitTestValidatorSpec():
                    if spec.config.test_file is not None:
                        _safe_case_path(spec.config.test_file, [*config_loc, "test_file"], errors)
                case SandboxStateValidatorSpec():
                    for key in ("files_must_exist", "files_must_not_exist", "files_must_be_unchanged"):
                        for pos, target in enumerate(getattr(spec.config, key)):
                            _safe_case_path(target, [*config_loc, key, pos], errors)
                    for pos, assertion in enumerate(spec.config.file_content_assertions):
                        _safe_case_path(assertion.path, [*config_loc, "file_content_assertions", pos, "path"], errors)
                case VisionCaptchaValidatorSpec():
                    image_loc = [*config_loc, "image_path"]
                    if parts := _safe_case_path(spec.config.image_path, image_loc, errors):
                        parents = {parts[:size] for size in range(1, len(parts))}
                        if parts in fixture_files or parts in fixture_parents or fixture_files & parents:
                            errors.append({"path": image_loc, "message": "Captcha image path overlaps a case file"})
                        fixture_files.add(parts)
                        fixture_parents.update(parents)
                case LlmJudgeValidatorSpec():
                    for pos, target in enumerate(spec.config.target_files):
                        _safe_case_path(target, [*config_loc, "target_files", pos], errors)
                    ids = [item.id for item in spec.config.rubric]
                    if len(set(ids)) != len(ids):
                        errors.append({"path": [*config_loc, "rubric"], "message": "Duplicate rubric item ID"})
    if errors:
        raise SuiteValidationError(errors)


class SuiteLoader:
    def __init__(self, builtin_dir: Path | None = None, custom_dir: Path | None = None) -> None:
        self.builtin_dir = builtin_dir if builtin_dir is not None else get_builtin_suites_dir()
        self.custom_dir = custom_dir
        schema = json.loads((get_suites_dir() / "schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        self._validator = Draft202012Validator(schema)

    def _custom_root(self) -> Path:
        root = get_custom_suites_dir() if self.custom_dir is None else self.custom_dir
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _decode(self, filename: str, content: bytes, *, custom: bool) -> BenchmarkSuite:
        if len(content) > _MAX_BYTES:
            raise _error([], "Suite exceeds the 2 MB size limit")
        suffix = Path(filename).suffix.lower()
        if suffix not in _EXTENSIONS:
            raise _error([], "Supported extensions are .yaml, .yml and .json")
        try:
            text = content.decode("utf-8-sig")
            data = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
        except (ValueError, yaml.YAMLError, RecursionError) as exc:
            raise _error([], f"Invalid {suffix} input: {exc}") from exc
        _assert_json_tree(data)
        if custom and isinstance(data, dict):
            metadata, cases = data.get("metadata"), data.get("cases")
            if isinstance(metadata, dict) and "detection_confidence" not in metadata and isinstance(cases, list):
                kinds = {spec["type"] for case in cases if isinstance(case, dict)
                         and isinstance(case.get("validators"), list) for spec in case["validators"]
                         if isinstance(spec, dict) and isinstance(spec.get("type"), str)}
                metadata["detection_confidence"] = round(min(0.95, max(0.70, 0.65 + 0.04 * len(cases)
                                                                       + 0.04 * len(kinds))), 2)

        errors = sorted(self._validator.iter_errors(data), key=lambda error: error.json_path)
        if errors:
            # A discriminator failure can hide the precise config field under oneOf.
            def most_specific(error: Any) -> list[Any]:
                if not error.context:
                    return [error]
                deepest = max(len(child.absolute_path) for child in error.context)
                return [leaf for child in error.context if len(child.absolute_path) == deepest
                        for leaf in most_specific(child)]

            raise SuiteValidationError([
                {"path": list(leaf.absolute_path), "message": leaf.message}
                for error in errors for leaf in most_specific(error)
            ])
        try:
            # Pydantic checks model-standard glob syntax and cross-field thresholds.
            # Preserve the rule index and field name in import errors.
            suite = BenchmarkSuite.model_validate(data)
        except ValidationError as exc:
            raise SuiteValidationError([
                {"path": list(error["loc"]), "message": error["msg"]}
                for error in exc.errors(include_url=False, include_input=False)
            ]) from exc
        if not _ID_PATTERN.fullmatch(suite.id):
            raise _error(["id"], "Invalid suite ID")
        try:
            sandbox_path_parts(f"{suite.id}.json")
        except ValueError as exc:
            raise _error(["id"], str(exc)) from exc
        if custom and (suite.id.casefold() in _LEGACY_RESERVED or suite.is_builtin or suite.tier != "custom"):
            raise _error(["id"] if suite.id.casefold() in _LEGACY_RESERVED else ["tier"],
                         "Custom suites must use an unreserved ID, tier custom, and is_builtin false")
        _check_cases(suite)
        return suite

    def _load_path(self, path: Path, *, custom: bool) -> BenchmarkSuite:
        try:
            path = safe_resolve_under_sandbox(path.parent, path.name)
            if not path.is_file():
                raise FileNotFoundError(path)
            with path.open("rb") as stream:
                content = stream.read(_MAX_BYTES + 1)
        except (OSError, ValueError) as exc:
            raise _error([], f"Cannot read suite {path.name!r}: {exc}") from exc
        return self._decode(path.name, content, custom=custom)

    def _custom_suites(self) -> list[tuple[Path, BenchmarkSuite]]:
        root = self._custom_root()
        seen: set[str] = set()
        result = []
        for path in sorted(root.iterdir(), key=lambda entry: entry.name.casefold()):
            if path.suffix.lower() not in _EXTENSIONS or path.name.startswith("."):
                continue
            suite = self._load_path(path, custom=True)
            key = suite.id.casefold()
            if key in _RESERVED:
                # A custom suite saved before this ID was reserved is shadowed by the built-in.
                continue
            if key in seen:
                raise _error(["id"], f"Duplicate custom suite ID: {suite.id!r}")
            seen.add(key)
            result.append((path, suite))
        return result

    def _load_vendor_cases_map(self) -> dict[str, BenchmarkCase]:
        suite = self._load_path(self.builtin_dir / "vendor_cases.yaml", custom=False)
        if suite.id != "vendor_cases" or suite.tier != "vendor" or not suite.is_builtin:
            raise _error(["id"], "Built-in suite does not match 'vendor_cases'")
        return {case.id: case for case in suite.cases}

    def _load_tier_cases_map(self) -> dict[str, BenchmarkCase]:
        suite = self._load_path(self.builtin_dir / "tier_cases.yaml", custom=False)
        if suite.id != "tier_cases" or suite.tier != "vendor" or not suite.is_builtin:
            raise _error(["id"], "Built-in suite does not match 'tier_cases'")
        return {case.id: case for case in suite.cases}

    def _load_anchor_cases_map(self) -> dict[str, BenchmarkCase]:
        return {case.id: case for suite_id in _BUILTINS for case in self.get_suite(suite_id).cases
                if case.id in _ANCHOR_IDS}

    def _vendor_case_sequence(
        self, vendor_id: str, capability_band: CapabilityBand | None = None,
    ) -> list[BenchmarkCase]:
        if vendor_id not in VALID_VENDOR_IDS:
            raise KeyError(vendor_id)
        cases_by_id = self._load_anchor_cases_map()
        if capability_band in ("fast", "apex"):
            cases_by_id.update(self._load_tier_cases_map())
        if capability_band == "fast":
            case_ids = _FAST_BAND_SEQUENCE
        else:
            signatures = _VENDOR_SIGNATURES.get(vendor_id, ())
            if signatures:
                cases_by_id.update(self._load_vendor_cases_map())
            anchors = (
                _APEX_ANCHORS if capability_band == "apex" else
                _FLAGSHIP_ANCHORS if capability_band == "flagship" else _VENDOR_ANCHORS
            )
            case_ids = (*signatures, *anchors[vendor_id])
        missing = set(case_ids) - cases_by_id.keys()
        if missing:
            raise _error(["cases"], f"Missing built-in vendor cases: {', '.join(sorted(missing))}")
        return [cases_by_id[case_id] for case_id in case_ids]

    def _compose_vendor_suite(
        self, vendor_id: str, tier: VendorTier, sequence: list[BenchmarkCase],
        capability_band: CapabilityBand | None = None, model_track: str | None = None,
    ) -> BenchmarkSuite:
        count, label, confidence = _VENDOR_TIERS[tier]
        vendor = MODEL_VENDOR_MAP[vendor_id]
        band = capability_band or "balanced"
        suite_id = f"{vendor_id}_{tier}"
        name = f"{vendor.short_name} · {label}"
        description = f"{vendor.name}的种子推演与本地代码评测。"
        if band == "fast":
            suite_id = f"{vendor_id}_fast_{tier}"
            name = f"{vendor.short_name} 轻量 · {label}"
            description = f"{vendor.name}轻量专属校准题库，准确区分轻量模型满血与降智。"
        elif band == "flagship":
            suite_id = f"{vendor_id}_flagship_{tier}"
            name = f"{vendor.short_name} 旗舰 · {label}"
            description = f"{vendor.name}主力旗舰高区分度题库，弱模型替换或降智会显著掉分。"
        elif band == "apex":
            suite_id = f"{vendor_id}_apex_{tier}"
            name = f"{vendor.short_name} 顶配 · {label}"
            description = f"{vendor.name}顶级旗舰极限压测题库，面向超旗舰推演与深度跨级检验。"
        if model_track is not None:
            track = MODEL_TRACK_MAP[model_track]
            suite_id = f"model_{model_track}_{tier}"
            name = f"{track.label} 专属 · {label}"
            description = f"{track.label}的种子推演与本地代码评测。"
        cases = [case.model_copy(deep=True) for case in sequence[:count]]
        for case in cases:
            case.validators = [spec for spec in case.validators if spec.type != "llm_judge"]
        # Budget about a third of each turn's timeout, plus prompt, fixture and reply tokens.
        duration = sum((case.timeout_sec // 3) * (1 + len(case.follow_up_turns)) for case in cases)
        tokens = sum(
            1200 * (1 + len(case.follow_up_turns))
            + (len(case.prompt) + sum(map(len, case.follow_up_turns))
               + sum(len(fixture.content) for fixture in case.fixtures)) // 3
            for case in cases
        )
        return BenchmarkSuite(
            id=suite_id, name=name, capability_band=band, model_track=model_track,
            description=description,
            tier=tier, version="3.2.0", vendor_id=vendor_id, is_builtin=True,
            metadata=SuiteMetadata(estimated_duration_sec=duration, estimated_tokens=tokens,
                                   detection_confidence=confidence),
            cases=cases,
        )

    def list_vendor_suites(
        self, vendor_id: str, capability_band: CapabilityBand | None = None,
    ) -> list[BenchmarkSuite]:
        cases = self._vendor_case_sequence(vendor_id, capability_band)
        return [self._compose_vendor_suite(vendor_id, tier, cases, capability_band) for tier in _VENDOR_TIERS]

    def get_vendor_suite(
        self, vendor_id: str, tier: VendorTier, capability_band: CapabilityBand | None = None,
    ) -> BenchmarkSuite:
        cases = self._vendor_case_sequence(vendor_id, capability_band)
        return self._compose_vendor_suite(vendor_id, tier, cases, capability_band)

    def _model_track_case_sequence(self, track_id: str) -> list[BenchmarkCase]:
        case_ids = _MODEL_TRACK_SEQUENCES[track_id]
        cases_by_id = self._load_anchor_cases_map()
        cases_by_id.update(self._load_tier_cases_map())
        missing = set(case_ids) - cases_by_id.keys()
        if missing:
            raise _error(["cases"], f"Missing built-in model track cases: {', '.join(sorted(missing))}")
        return [cases_by_id[case_id] for case_id in case_ids]

    def list_model_track_suites(self, track_id: str) -> list[BenchmarkSuite]:
        track = MODEL_TRACK_MAP[track_id]
        cases = self._model_track_case_sequence(track_id)
        return [self._compose_vendor_suite(track.vendor_id, tier, cases, track.capability_band, track_id)
                for tier in _VENDOR_TIERS]

    def get_model_track_suite(self, track_id: str, tier: VendorTier) -> BenchmarkSuite:
        track = MODEL_TRACK_MAP[track_id]
        cases = self._model_track_case_sequence(track_id)
        return self._compose_vendor_suite(track.vendor_id, tier, cases, track.capability_band, track_id)

    def list_all_suites(
        self, agent_id: AgentId | None = None, vendor_id: str | None = None,
        capability_band: CapabilityBand | None = None, model_track: str | None = None,
    ) -> list[BenchmarkSuite]:
        if model_track is not None:
            return [*self.list_model_track_suites(model_track), *(suite for _, suite in self._custom_suites())]
        if vendor_id is not None:
            return [*self.list_vendor_suites(vendor_id, capability_band), *(suite for _, suite in self._custom_suites())]
        suites = [*(self.get_suite(suite_id) for suite_id in _BUILTINS),
                  *(suite for _, suite in self._custom_suites())]
        if agent_id is None:
            return suites
        suites = [suite for suite in suites if not suite.target_agents or agent_id in suite.target_agents]
        return sorted(suites, key=lambda suite: agent_id not in suite.target_agents)

    def get_suite(self, suite_id: str) -> BenchmarkSuite:
        key = suite_id.casefold()
        if key in _BUILTINS:
            suite = self._load_path(self.builtin_dir / f"{key}.yaml", custom=False)
            if (suite.id != key or not suite.is_builtin
                    or (key in _COMMON_BUILTINS and suite.tier != key)
                    or (key in _VENDOR_BUILTINS and (suite.tier != "vendor" or not suite.target_agents))):
                raise _error(["id"], f"Built-in suite does not match {key!r}")
            return suite
        vendor_id, _, tier = key.rpartition("_")
        if tier in _VENDOR_TIERS:
            if vendor_id.startswith("model_") and (track_id := vendor_id[6:]) in VALID_MODEL_TRACKS:
                return self.get_model_track_suite(track_id, tier)
            if vendor_id in VALID_VENDOR_IDS:
                return self.get_vendor_suite(vendor_id, tier)
            vendor_id, _, band = vendor_id.rpartition("_")
            if vendor_id in VALID_VENDOR_IDS and band in ("fast", "flagship", "apex"):
                return self.get_vendor_suite(vendor_id, tier, band)
        if key in {"vendor_cases", "tier_cases"}:
            raise KeyError(suite_id)
        for _, suite in self._custom_suites():
            if suite.id.casefold() == key:
                return suite
        raise KeyError(suite_id)

    def import_suite_bytes(self, filename: str, content: bytes) -> BenchmarkSuite:
        try:
            if len(sandbox_path_parts(filename)) != 1:
                raise ValueError("Expected a file name")
        except ValueError as exc:
            raise _error(["filename"], str(exc)) from exc
        suite = self._decode(filename, content, custom=True)
        if suite.id.casefold() in _RESERVED:
            raise _error(["id"], "Custom suites must use an unreserved ID")
        for _, existing in self._custom_suites():
            if existing.id.casefold() == suite.id.casefold():
                if existing == suite:
                    return existing
                raise _error(["id"], f"Custom suite already exists: {suite.id!r}")

        root = self._custom_root()
        target = safe_resolve_under_sandbox(root, f"{suite.id.casefold()}.json")
        temporary = None
        try:
            with NamedTemporaryFile("w", dir=root, encoding="utf-8", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(suite.model_dump_json(indent=2))
            # Publish atomically and fail if a concurrent import already claimed the ID.
            target.hardlink_to(temporary)
        except FileExistsError as exc:
            raise _error(["id"], f"Custom suite already exists: {suite.id!r}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return suite

    def delete_custom_suite(self, suite_id: str) -> None:
        if suite_id.casefold() in _RESERVED:
            raise PermissionError("Built-in suites cannot be deleted")
        for path, suite in self._custom_suites():
            if suite.id.casefold() == suite_id.casefold():
                safe_resolve_under_sandbox(path.parent, path.name).unlink()
                return
        raise KeyError(suite_id)

    def export_template(self, fmt: Literal["yaml", "json"]) -> tuple[str, str, bytes]:
        template = safe_resolve_under_sandbox(self.builtin_dir, "template.yaml")
        content = template.read_bytes()
        suite = self._decode(template.name, content, custom=False)
        if fmt == "yaml":
            return "template.yaml", "application/yaml", content
        if fmt == "json":
            return "template.json", "application/json", suite.model_dump_json(indent=2).encode("utf-8")
        raise ValueError(f"Unsupported template format: {fmt}")
