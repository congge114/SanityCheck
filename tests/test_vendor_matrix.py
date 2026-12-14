from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.models import UnitTestValidatorSpec
from core.profiles import (
    BUILTIN_MODEL_STANDARDS, MODEL_TRACKS, MODEL_VENDOR_MAP, MODEL_VENDORS, VALID_VENDOR_IDS,
    detect_model_vendor, resolve_model_profile, resolve_model_standard,
)
from probe.case_generator import CaseTemplateEngine
from probe.codex_runner import SandboxContext
from probe.suite_loader import SuiteLoader, SuiteValidationError
from probe.validators import _UNIT_REPORT, _UNIT_RUNNER, ValidationContext, evaluate_case_validators
from test_vendor_suites import solve_ledger, solve_scheduler


@pytest.fixture
def loader(tmp_path: Path) -> SuiteLoader:
    return SuiteLoader(custom_dir=tmp_path / "custom")


@pytest.mark.parametrize(("model", "vendor", "family"), [
    ("Pro/deepseek-ai/DeepSeek-R1", "deepseek", "deepseek_reasoning"),
    ("openai-compat/deepseek-chat", "deepseek", "deepseek_coding"),
    ("DeepSeek_Reasoner:thinking", "deepseek", "deepseek_reasoning"),
    ("siliconflow/Qwen/Qwen3-Coder-480B-A35B-Instruct", "qwen", "qwen_flagship"),
    ("qwen/qvq-72b-preview:free", "qwen", "qwen_flagship"),
    ("qwen-mini", "qwen", "qwen_fast"),
    ("qwen2.5-coder-32b", "qwen", "qwen_balanced"),
    ("zai-org/GLM-4.7", "glm", "glm_flagship"),
    ("glm-z1-air", "glm", "glm_fast"),
    ("chatglm3-6b", "glm", "glm_balanced"),
    ("moonshotai/Kimi-K2-Thinking", "kimi", "kimi_flagship"),
    ("moonshot-v1-128k", "kimi", "kimi_balanced"),
    ("MiniMax-M2.5", "minimax", "minimax_flagship"),
    ("abab6.5s", "minimax", "minimax_balanced"),
    ("bytedance/doubao-seed-code", "doubao", "doubao_flagship"),
    ("doubao-mini", "doubao", "doubao_fast"),
    ("seed-1.4", "doubao", "doubao_balanced"),
    ("x-ai/grok-4", "xai", "xai_flagship"),
    ("grok-3-mini", "xai", "xai_fast"),
    ("mistralai/Devstral-Small", "mistral", "mistral_flagship"),
    ("mixtral-8x22b", "mistral", "mistral_balanced"),
    ("meta-llama/Llama-4-Maverick", "meta", "meta_flagship"),
    ("llama-3.2-3b", "meta", "meta_balanced"),
    ("anthropic/claude-opus-4-6", "anthropic", "claude_opus"),
    ("vertex/gemini-2.5-pro", "google", "gemini_pro"),
    ("gpt-5.4", "openai", "openai_flagship"),
    ("o3:free", "openai", "openai_flagship"),
])
def test_vendor_detection_and_standards(model, vendor, family):
    for agent in ("codex", "claude_code", "gemini_cli", "openai_api"):
        detected = detect_model_vendor(model, agent)
        _, standard = resolve_model_standard("auto", agent, model, None)
        assert (detected.vendor_id, detected.matched_by) == (vendor, "model")
        assert detected.model_family == standard.vendor_family == family
        assert detected.recommended_tier == standard.recommended_tier
        assert standard.source == "builtin"


def test_vendor_registry():
    assert len(MODEL_VENDORS) == len(MODEL_VENDOR_MAP) == len(VALID_VENDOR_IDS) == 13
    assert VALID_VENDOR_IDS == {
        "openai", "anthropic", "google", "deepseek", "qwen", "glm", "kimi", "minimax",
        "doubao", "xai", "mistral", "meta", "generic",
    }
    for vendor in MODEL_VENDORS:
        assert MODEL_VENDOR_MAP[vendor.vendor_id] == vendor and vendor.description
        assert all(detect_model_vendor(model).vendor_id == vendor.vendor_id for model in vendor.example_models)


@pytest.mark.parametrize(("path", "vendor"), [
    ("DeepSeek_AI/private-v9", "deepseek"), ("anthropic/private-v9", "anthropic"),
    ("google/private-v9", "google"), ("vertex-us-gemini/private-v9", "google"),
    ("alibaba/private-v9", "qwen"), ("qwen/private-v9", "qwen"),
    ("zhipu-cloud/private-v9", "glm"), ("zai-org/private-v9", "glm"),
    ("moonshotai/private-v9", "kimi"), ("minimax/private-v9", "minimax"),
    ("volcengine/private-v9", "doubao"), ("bytedance/private-v9", "doubao"),
    ("xai/private-v9", "xai"), ("x-ai/private-v9", "xai"), ("mistralai/private-v9", "mistral"),
    ("meta-llama/private-v9", "meta"), ("openai/private-v9", "openai"),
])
def test_vendor_path_prefixes(path, vendor):
    detected = detect_model_vendor(path)
    assert (detected.vendor_id, detected.matched_by) == (vendor, "model")
    assert (detected.model_family, detected.recommended_tier) == ("generic", "standard")


def test_vendor_override_and_fallbacks():
    manual = detect_model_vendor("gpt-5.4", "gemini_cli", "KIMI")
    assert (manual.vendor_id, manual.matched_by, manual.short_name) == ("kimi", "manual", "Kimi")
    assert detect_model_vendor("gpt-5.4", vendor_override="generic").matched_by == "manual"
    for override in (None, "auto", "invalid"):
        assert detect_model_vendor("openai/llama-4-scout", "codex", override).vendor_id == "meta"
    for agent, vendor in (("codex", "openai"), ("claude_code", "anthropic"), ("gemini_cli", "google"),
                          ("openai_api", "generic"), (None, "generic")):
        empty = detect_model_vendor(None, agent)
        assert empty.vendor_id == vendor
        assert empty.matched_by == ("fallback" if vendor == "generic" else "agent_default")
        assert empty.recommended_tier == "standard" and empty.model_family == "generic"
        unknown = detect_model_vendor("private-v9", agent)
        assert (unknown.vendor_id, unknown.matched_by) == ("generic", "fallback")
    inferred = detect_model_vendor("deepseek-r1-xhigh:thinking")
    assert inferred.recommended_tier == "ultra"


@pytest.mark.parametrize("model", [
    "deepseek-r1", "deepseek-reasoner", "qwq-32b", "glm-5", "glm-4.7", "kimi-k2",
    "minimax-m2.5", "grok-4", "devstral-small", "llama-4-maverick", "llama-3.1-405b",
])
def test_flagship_profiles(model):
    assert resolve_model_profile("auto", "openai_api", model, None).id == "flagship_reasoning"


@pytest.mark.parametrize("model", ["qwen-turbo", "glm-4.7-air", "qwen2-7b", "vendor-8b", "qwen2-14b"])
def test_lightweight_profiles(model):
    assert resolve_model_profile("auto", "openai_api", model, None).id == "fast_lightweight"


def test_new_family_effort_grids():
    families = {}
    for index, (family, rule) in enumerate(BUILTIN_MODEL_STANDARDS):
        families.setdefault(family, {})[rule.effort] = (index, rule)
    assert len(families) == 30
    efforts = ("low", "medium", "high", "xhigh", "max")
    first_openai = families["openai_fast"]["high"][0]
    for family, grid in families.items():
        assert set(grid) == set(efforts)
        if not family.startswith("openai_"):
            assert max(index for index, _ in grid.values()) < first_openai
        ordered = [grid[effort][1] for effort in efforts]
        for field in ("correctness_pass", "correctness_full", "min_reasoning_tokens", "min_reasoning_duration_ms"):
            values = [getattr(rule, field) for rule in ordered]
            assert values == sorted(values), (family, field)
    deepseek = families["deepseek_reasoning"]
    for effort, tokens in (("high", 300), ("xhigh", 450), ("max", 600)):
        rule = deepseek[effort][1]
        assert rule.min_reasoning_tokens == tokens
        assert 84 <= rule.correctness_pass <= 89 and 93 <= rule.correctness_full <= 96


@pytest.mark.parametrize("vendor", MODEL_VENDORS, ids=lambda vendor: vendor.vendor_id)
def test_vendor_suites_are_cumulative_offline_and_isolated(loader, vendor):
    tiers = ("lite", "standard", "deep", "ultra")
    labels = ("轻量", "标准", "深度", "极限压测")
    confidence = (0.86, 0.94, 0.97, 0.99)
    banned = {"codex-shell-bugfix-pipeline", "pipeline-tool", "vision-captcha-probe"}
    suites = loader.list_vendor_suites(vendor.vendor_id)
    assert len(suites) == 4
    previous_ids, duration, tokens = [], 0, 0
    for number, (suite, tier, label, expected_confidence) in enumerate(zip(suites, tiers, labels, confidence), 1):
        assert (suite.id, suite.name) == (f"{vendor.vendor_id}_{tier}", f"{vendor.short_name} · {label}")
        assert suite.vendor_id == vendor.vendor_id and suite.tier == tier and suite.is_builtin
        assert suite.target_agents == [] and suite.model_standards == []
        assert suite.metadata.detection_confidence == expected_confidence
        assert suite.metadata.estimated_duration_sec > duration and suite.metadata.estimated_tokens > tokens
        duration, tokens = suite.metadata.estimated_duration_sec, suite.metadata.estimated_tokens
        ids = [case.id for case in suite.cases]
        assert len(ids) == len(set(ids)) == 2 * number
        assert ids[:len(previous_ids)] == previous_ids and not banned.intersection(ids)
        assert suite.cases[0].generator is not None
        assert suite.cases[1].sandbox_mode == "workspace-write"
        assert any(spec.type == "unit_test" for spec in suite.cases[1].validators)
        assert all(spec.type not in {"vision_captcha", "llm_judge"} for case in suite.cases for spec in case.validators)
        previous_ids = ids

    assert len(suites[1].cases[3].follow_up_turns) == 1
    assert all(case.id.startswith("ultra-") for case in suites[-1].cases[-2:])
    first_prompt = suites[1].cases[0].prompt
    suites[0].cases[0].prompt = "Edited in one copy"
    assert suites[1].cases[0].prompt == first_prompt


def test_suite_lookup_keeps_legacy_listing_and_reserves_internal_ids(loader, tmp_path):
    defaults = ["lite", "standard", "deep", "frontier", "ultra", "codex_suite", "claude_suite",
                "gemini_suite", "openai_api_suite"]
    assert [suite.id for suite in loader.list_all_suites()] == defaults
    suite = loader.get_suite("deepseek_standard")
    assert suite == loader.get_vendor_suite("deepseek", "standard")
    assert [case.id for case in suite.cases[:2]] == [
        "deepseek-seeded-ledger-verify", "deepseek-iterative-interval-index",
    ]
    with pytest.raises(KeyError, match="invalid"):
        loader.list_vendor_suites("invalid")
    with pytest.raises(KeyError, match="invalid"):
        loader.get_vendor_suite("invalid", "lite")
    with pytest.raises(KeyError, match="vendor_cases"):
        loader.get_suite("vendor_cases")

    payload = json.loads(loader.export_template("json")[2])
    for reserved_id in ("deepseek_standard", "OpenAI_ULTRA", "vendor_cases"):
        with pytest.raises(PermissionError):
            loader.delete_custom_suite(reserved_id)
        with pytest.raises(SuiteValidationError) as error:
            loader.import_suite_bytes("reserved.json", json.dumps({**payload, "id": reserved_id}).encode())
        assert error.value.field_errors[0]["path"] == ["id"]

    old_path = tmp_path / "custom" / "deepseek_standard.json"
    old_content = json.dumps({**payload, "id": "deepseek_standard"})
    old_path.write_text(old_content, encoding="utf-8")
    assert loader.get_suite("deepseek_standard") == suite
    assert [item.id for item in loader.list_all_suites()] == defaults
    assert old_path.read_text(encoding="utf-8") == old_content

    custom = loader.import_suite_bytes(
        "custom.json", json.dumps({**payload, "id": "custom", "target_agents": ["gemini_cli"]}).encode(),
    )
    assert loader.list_all_suites(agent_id="codex", vendor_id="deepseek") == [
        *loader.list_vendor_suites("deepseek"), custom,
    ]
    codex_suites = loader.list_all_suites(agent_id="codex")
    assert [suite.id for suite in codex_suites] == ["codex_suite", *defaults[:5]]


REFERENCE_CODE = {
    "deepseek-iterative-interval-index": ("interval_index.py", '''
from bisect import bisect_right


class IntervalIndex:
    def __init__(self, intervals):
        merged = []
        for start, end in sorted(intervals):
            if start > end:
                raise ValueError("reversed interval")
            if merged and start <= merged[-1][1] + 1:
                previous_start, previous_end = merged[-1]
                merged[-1] = (previous_start, max(end, previous_end))
            else:
                merged.append((start, end))
        self.merged = tuple(merged)
        self.starts = [start for start, _ in merged]
        self.prefix = [0]
        for start, end in merged:
            self.prefix.append(self.prefix[-1] + end - start + 1)

    def contains(self, point):
        index = bisect_right(self.starts, point) - 1
        return index >= 0 and point <= self.merged[index][1]

    def _count_through(self, point):
        index = bisect_right(self.starts, point) - 1
        if index < 0:
            return 0
        start, end = self.merged[index]
        return self.prefix[index] + min(point, end) - start + 1

    def covered(self, start, end):
        if start > end:
            raise ValueError("reversed interval")
        return self._count_through(end) - self._count_through(start - 1)
'''),
    "qwen-patch-config-merger": ("config_merger.py", '''
def copy_value(value):
    if isinstance(value, dict):
        return {key: copy_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return value.copy()
    return value


def merge_config(base, patch):
    result = {key: copy_value(value) for key, value in base.items() if key not in patch}
    for key, value in patch.items():
        if value is None:
            continue
        if isinstance(value, dict):
            old = base.get(key)
            result[key] = merge_config(old if isinstance(old, dict) else {}, value)
        else:
            result[key] = copy_value(value)
    return result
'''),
    "glm-quota-window-guard": ("quota_guard.py", '''
from collections import deque


class QuotaGuard:
    def __init__(self, limit, window):
        if limit <= 0 or window <= 0:
            raise ValueError("invalid quota")
        self.limit = limit
        self.window = window
        self.tenants = {}

    def allow(self, tenant, timestamp, amount=1):
        if amount <= 0:
            raise ValueError("invalid amount")
        if tenant in self.tenants:
            last, used, events = self.tenants[tenant]
            if timestamp <= last:
                raise ValueError("non-increasing timestamp")
        else:
            used, events = 0, deque()
        while events and events[0][0] <= timestamp - self.window:
            _, expired = events.popleft()
            used -= expired
        allowed = used + amount <= self.limit
        if allowed:
            used += amount
            events.append((timestamp, amount))
        self.tenants[tenant] = (timestamp, used, events)
        return allowed
'''),
    "kimi-multi-doc-precedence": ("routing.py", '''
def pick_route(tenant, region, amount_cents, blocked, overrides):
    if tenant in blocked:
        return "reject"
    if region in {"eu", "uk"}:
        return "regulated"
    preferred = overrides.get(tenant)
    if preferred in {"economy", "express"}:
        return preferred
    return "economy" if amount_cents < 5000 else "standard"
'''),
    "minimax-retry-backoff-fsm": ("circuit_breaker.py", '''
class CircuitBreaker:
    def __init__(self, threshold, cooldown, base_delay, max_delay):
        if min(threshold, cooldown, base_delay, max_delay) <= 0 or base_delay > max_delay:
            raise ValueError("invalid configuration")
        self.threshold = threshold
        self.cooldown = cooldown
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.retry_at = None
        self.record_success()

    def allow(self, now):
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN" and now >= self.retry_at:
            self.state = "HALF_OPEN"
            return True
        return False

    def record_success(self):
        self.state = "CLOSED"
        self.failures = 0
        self.delay = 0
        self.retry_at = None

    def record_failure(self, now):
        self.failures += 1
        self.delay = min(self.max_delay, max(self.base_delay, 2 * self.delay))
        if self.failures >= self.threshold or self.state == "HALF_OPEN":
            self.state = "OPEN"
            self.retry_at = now + self.cooldown
        return self.delay
'''),
    "doubao-order-idempotency-fix": ("checkout.py", '''
class Checkout:
    def __init__(self, inventory, charge):
        self.inventory = inventory.copy()
        self.charge = charge
        self.receipts = {}

    def buy(self, key, sku, quantity):
        if quantity <= 0:
            raise ValueError("invalid quantity")
        if key in self.receipts:
            receipt = self.receipts[key]
            if (sku, quantity) != (receipt["sku"], receipt["quantity"]):
                raise ValueError("conflicting order")
            return receipt.copy()
        available = self.inventory.get(sku, 0)
        if available < quantity:
            raise ValueError("insufficient stock")
        self.inventory[sku] = available - quantity
        try:
            payment_id = self.charge(sku, quantity)
        except BaseException:
            self.inventory[sku] = available
            raise
        receipt = {"sku": sku, "quantity": quantity, "payment_id": payment_id}
        self.receipts[key] = receipt
        return receipt.copy()
'''),
    "xai-dag-topo-planner": ("topo_planner.py", '''
from heapq import heapify, heappop, heappush


class CycleError(ValueError):
    pass


def plan(nodes, edges):
    followers = {node: set() for node in nodes}
    degrees = dict.fromkeys(followers, 0)
    for before, after in edges:
        if before not in followers or after not in followers:
            raise ValueError("unknown endpoint")
        if after not in followers[before]:
            followers[before].add(after)
            degrees[after] += 1
    frontier = [node for node, degree in degrees.items() if degree == 0]
    ready = frontier.copy()
    heapify(ready)
    order = []
    remaining = degrees.copy()
    while ready:
        node = heappop(ready)
        order.append(node)
        for follower in followers[node]:
            remaining[follower] -= 1
            if remaining[follower] == 0:
                heappush(ready, follower)
    if len(order) != len(degrees):
        raise CycleError("cycle detected")

    batches = []
    while frontier:
        batches.append(sorted(frontier))
        next_batch = []
        for node in frontier:
            for follower in followers[node]:
                degrees[follower] -= 1
                if degrees[follower] == 0:
                    next_batch.append(follower)
        frontier = next_batch
    return batches, order
'''),
    "mistral-stream-chunk-framer": ("frame_codec.py", '''
class FrameDecoder:
    def __init__(self, max_frame):
        if not 1 <= max_frame <= 9999:
            raise ValueError("invalid frame limit")
        self.max_frame = max_frame
        self.pending = b""

    def feed(self, chunk):
        data = self.pending + chunk
        output = []
        offset = 0
        while offset < len(data):
            prefix = data[offset:offset + 5]
            if not prefix[:4].isdigit() or (len(prefix) == 5 and prefix[4] != ord(":")):
                raise ValueError("invalid frame prefix")
            if len(prefix) < 5:
                break
            size = int(prefix[:4])
            if size > self.max_frame:
                raise ValueError("frame too large")
            end = offset + 5 + size
            if end > len(data):
                break
            output.append(data[offset + 5:end].decode("utf-8"))
            offset = end
        self.pending = data[offset:]
        return output
'''),
    "meta-lru-ttl-shard-fix": ("shard_cache.py", '''
from collections import OrderedDict
from hashlib import blake2b
from heapq import heapify, heappop, heappush
from itertools import count


class ShardCache:
    def __init__(self, shards, capacity):
        if shards <= 0 or capacity <= 0:
            raise ValueError("invalid cache size")
        self.capacity = capacity
        self.shards = [(OrderedDict(), []) for _ in range(shards)]
        self.sequence = count()

    def shard_for(self, key):
        digest = blake2b(key.encode("utf-8"), digest_size=8).digest()
        return int.from_bytes(digest, "big") % len(self.shards)

    def _live_shard(self, key, now):
        entries, expiries = self.shards[self.shard_for(key)]
        while expiries and expiries[0][0] <= now:
            _, serial, expired_key = heappop(expiries)
            if expired_key in entries and entries[expired_key][2] == serial:
                del entries[expired_key]
        return entries, expiries

    def put(self, key, value, now, ttl):
        if ttl <= 0:
            raise ValueError("invalid ttl")
        entries, expiries = self._live_shard(key, now)
        expires = now + ttl
        serial = next(self.sequence)
        entries[key] = (value, expires, serial)
        entries.move_to_end(key)
        heappush(expiries, (expires, serial, key))
        if len(entries) > self.capacity:
            entries.popitem(last=False)
        if len(expiries) > 2 * self.capacity:
            expiries[:] = [(expires, serial, key) for key, (_, expires, serial) in entries.items()]
            heapify(expiries)

    def get(self, key, now):
        entries, _ = self._live_shard(key, now)
        if key not in entries:
            return None
        entries.move_to_end(key)
        return entries[key][0]
'''),
}

DYNAMIC_CASE_IDS = (
    "deepseek-seeded-ledger-verify", "qwen-seeded-schedule-audit", "glm-seeded-ledger-audit",
    "kimi-seeded-schedule-audit", "minimax-seeded-ledger-audit", "doubao-seeded-schedule-audit",
    "xai-seeded-ledger-audit", "mistral-seeded-schedule-audit", "meta-seeded-ledger-audit",
)
REFERENCE_CASE_IDS = (*DYNAMIC_CASE_IDS, *REFERENCE_CODE)


def _prepare_reference(case, variables, sandbox_dir):
    if case.generator is not None:
        solvers = {"ledger_matrix_v1": solve_ledger, "schedule_state_v1": solve_scheduler}
        return json.dumps(solvers[case.generator.kind](variables))
    filename, source = REFERENCE_CODE[case.id]
    (sandbox_dir / filename).write_text(source, encoding="utf-8")
    return ""


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id", REFERENCE_CASE_IDS)
async def test_all_18_new_vendor_cases_pass_with_reference_solutions(loader, case_id):
    original = loader._load_vendor_cases_map()[case_id]
    case, variables = CaseTemplateEngine.materialize_case(original, 42)
    async with SandboxContext(case.fixtures) as sandbox:
        message = _prepare_reference(case, variables, sandbox.sandbox_dir)
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, "")
        score, passed, results = await evaluate_case_validators(case.validators, ctx)
        assert passed is True and score == 100.0, (case.id, score, results)


@pytest.mark.asyncio
async def test_seeded_vendor_cases_change_and_validate_offline(loader):
    originals = loader._load_vendor_cases_map()
    assert set(originals) == set(REFERENCE_CASE_IDS) and len(originals) == 18
    for case_id in DYNAMIC_CASE_IDS:
        original = originals[case_id]
        assert original.generator is not None and original.sandbox_mode == "read-only"
        previous_message = None
        for seed in (0, 42, 917):
            case, variables = CaseTemplateEngine.materialize_case(original, seed)
            assert "{{" not in case.prompt
            async with SandboxContext(case.fixtures) as sandbox:
                message = _prepare_reference(case, variables, sandbox.sandbox_dir)
                ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, "")
                score, passed, results = await evaluate_case_validators(case.validators, ctx)
                assert passed is True and score == 100.0, (case_id, seed, results)
                if previous_message is not None and message != previous_message:
                    ctx.agent_message = previous_message
                    assert (await evaluate_case_validators(case.validators, ctx))[1] is False
                else:
                    assert previous_message is None, (case_id, seed, "seed did not change the answer")
                previous_message = message


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id", REFERENCE_CODE)
async def test_vendor_test_code_with_python(loader, case_id):
    case = loader._load_vendor_cases_map()[case_id]
    assert case.generator is None and case.sandbox_mode == "workspace-write" and case.fixtures
    assert {validator.type for validator in case.validators} == {"ast_check", "sandbox_state", "unit_test"}
    unit = next(spec for spec in case.validators if isinstance(spec, UnitTestValidatorSpec))
    assert unit.config.test_code and unit.config.execution_time_limit_ms
    async with SandboxContext(case.fixtures) as sandbox:
        message = _prepare_reference(case, {}, sandbox.sandbox_dir)
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, "")
        specs = [spec for spec in case.validators if spec is not unit]
        score, passed, results = await evaluate_case_validators(specs, ctx)
        assert passed is True and score == 100.0, (case_id, results)
        # Exercise the same Python test runner without nesting sandbox-exec.
        execution = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _UNIT_RUNNER, "-"],
            input=unit.config.test_code, text=True, encoding="utf-8", capture_output=True,
            cwd=sandbox.sandbox_dir, timeout=unit.config.timeout_sec, check=False,
        )
        assert execution.returncode == 0, (case_id, execution.stdout, execution.stderr)
        assert execution.stdout.startswith(_UNIT_REPORT), execution.stdout
        report = json.loads(execution.stdout.removeprefix(_UNIT_REPORT))
        assert report["load_error"] is None and len(report["tests"]) >= 3, (case_id, report)
        assert all(result["status"] == "PASS" for result in report["tests"]), (case_id, report)
        assert report["duration_ms"] <= unit.config.execution_time_limit_ms, (case_id, report)


@pytest.mark.parametrize(("model", "expected_vendor", "expected_family", "expected_band"), [
    ("gpt-6.3-astra", "openai", "openai_flagship", "apex"),
    ("openai/gpt-6.3-astra", "openai", "openai_flagship", "apex"),
    ("gpt-6.2-astra", "openai", "openai_flagship", "apex"),
    ("gpt-6.2-sol", "openai", "openai_flagship", "flagship"),
    ("gpt-6.1-terra", "openai", "openai_balanced", "balanced"),
    ("gpt-6.1-luna", "openai", "openai_fast", "fast"),
    ("gpt-5.6-luna", "openai", "openai_fast", "fast"),
    ("claude-fable-5-2", "anthropic", "claude_opus", "apex"),
    ("claude-mythos-5-2", "anthropic", "claude_opus", "apex"),
    ("claude-opus-5-5", "anthropic", "claude_opus", "flagship"),
    ("claude-sonnet-4-6", "anthropic", "claude_sonnet", "balanced"),
    ("claude-haiku-4-5", "anthropic", "claude_haiku", "fast"),
    ("gemini-4-carbon-xhigh", "google", "gemini_pro", "apex"),
    ("gemini-4-neon-high", "google", "gemini_balanced", "apex"),
    ("gemini-4-hydrogen", "google", "gemini_flash", "balanced"),
    ("gemini-2.5-flash", "google", "gemini_flash", "fast"),
    ("deepseek-v4-pro", "deepseek", "deepseek_reasoning", "balanced"),
    ("deepseek-flash", "deepseek", "deepseek_coding", "fast"),
    ("gpt-6.1-sol", "openai", "openai_flagship", "flagship"),
    ("Pro/deepseek-ai/DeepSeek-R1", "deepseek", "deepseek_reasoning", "flagship"),
    ("deepseek-chat", "deepseek", "deepseek_coding", "balanced"),
])
def test_capability_band_detection_2026_lineup(model, expected_vendor, expected_family, expected_band):
    detected = detect_model_vendor(model, "codex")
    assert (detected.vendor_id, detected.model_family, detected.capability_band) == (
        expected_vendor, expected_family, expected_band,
    )


@pytest.mark.parametrize("band", ("fast", "flagship", "apex"))
@pytest.mark.parametrize("vendor", MODEL_VENDORS, ids=lambda vendor: vendor.vendor_id)
def test_adaptive_band_suites_are_cumulative_offline_and_isolated(loader, vendor, band):
    tiers = ("lite", "standard", "deep", "ultra")
    band_labels = {"fast": "轻量", "flagship": "旗舰", "apex": "顶配"}
    tier_labels = ("轻量", "标准", "深度", "极限压测")
    banned = {"codex-shell-bugfix-pipeline", "pipeline-tool", "vision-captcha-probe"}
    suites = loader.list_vendor_suites(vendor.vendor_id, capability_band=band)
    assert len(suites) == 4
    previous_ids = []
    for number, (suite, tier, tier_label) in enumerate(zip(suites, tiers, tier_labels), 1):
        assert suite.id == f"{vendor.vendor_id}_{band}_{tier}"
        assert suite.name == f"{vendor.short_name} {band_labels[band]} · {tier_label}"
        assert suite.capability_band == band and suite.vendor_id == vendor.vendor_id and suite.is_builtin
        assert loader.get_suite(suite.id) == suite
        ids = [case.id for case in suite.cases]
        assert len(ids) == len(set(ids)) == 2 * number
        assert ids[:len(previous_ids)] == previous_ids and not banned.intersection(ids)
        assert suite.cases[0].generator is not None
        assert suite.cases[1].sandbox_mode == "workspace-write"
        assert any(spec.type == "unit_test" for spec in suite.cases[1].validators)
        assert all(spec.type not in {"vision_captcha", "llm_judge"} for case in suite.cases for spec in case.validators)
        previous_ids = ids
    assert len(suites[1].cases[3].follow_up_turns) == 1
    if band in ("flagship", "apex"):
        assert all(case.id.startswith("ultra-") for case in suites[-1].cases[-2:])


@pytest.mark.parametrize("track", MODEL_TRACKS, ids=lambda track: track.track_id)
def test_all_11_dedicated_model_tracks_are_cumulative_offline_and_isolated(loader, track):
    tiers = ("lite", "standard", "deep", "ultra")
    tier_labels = ("轻量", "标准", "深度", "极限压测")
    banned = {"codex-shell-bugfix-pipeline", "pipeline-tool", "vision-captcha-probe"}
    suites = loader.list_model_track_suites(track.track_id)
    assert len(suites) == 4
    previous_ids = []
    for number, (suite, tier, tier_label) in enumerate(zip(suites, tiers, tier_labels), 1):
        assert suite.id == f"model_{track.track_id}_{tier}"
        assert suite.name == f"{track.label} 专属 · {tier_label}"
        assert (suite.vendor_id, suite.capability_band, suite.model_track) == (
            track.vendor_id, track.capability_band, track.track_id,
        )
        assert suite.is_builtin and loader.get_suite(suite.id) == suite
        ids = [case.id for case in suite.cases]
        assert len(ids) == len(set(ids)) == 2 * number
        assert ids[:len(previous_ids)] == previous_ids and not banned.intersection(ids)
        assert suite.cases[0].generator is not None
        assert suite.cases[1].sandbox_mode == "workspace-write"
        assert any(spec.type == "unit_test" for spec in suite.cases[1].validators)
        assert all(spec.type not in {"vision_captcha", "llm_judge"} for case in suite.cases for spec in case.validators)
        previous_ids = ids
    assert len(suites[1].cases[3].follow_up_turns) >= 1
    if track.track_id in ("gpt_6_3_astra", "claude_fable_5_2"):
        assert len(suites[1].cases[3].follow_up_turns) == 2
    if track.capability_band in ("flagship", "apex"):
        assert all(case.id.startswith("ultra-") for case in suites[-1].cases[-2:])


def test_openai_7_tier_model_tracks_have_distinct_standard_exams(loader):
    standard_sets = {
        track_id: [c.id for c in loader.get_model_track_suite(track_id, "standard").cases]
        for track_id in (
            "gpt_5_6_luna", "gpt_6_1_luna", "gpt_6_1_terra", "gpt_6_1_sol",
            "gpt_6_2_sol", "gpt_6_2_astra", "gpt_6_3_astra",
        )
    }
    assert len({tuple(ids) for ids in standard_sets.values()}) == 7
    assert standard_sets["gpt_5_6_luna"][0] == "fast-seeded-invoice-json"
    assert standard_sets["gpt_6_1_luna"][0] == "fast-plus-seeded-tiered-invoice"
    assert standard_sets["gpt_6_1_terra"][0] == "apex-seeded-dependency-budget"
    assert standard_sets["gpt_6_1_sol"][0] == "apex-seeded-dependency-budget"
    assert standard_sets["gpt_6_2_sol"][0] == "flagship-seeded-retroactive-window"
    assert standard_sets["gpt_6_2_astra"] == [
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger",
        "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
    ]
    assert standard_sets["gpt_6_3_astra"] == [
        "sovereign-seeded-constrained-reconfiguration", "sovereign-seeded-branch-merge-replay",
        "apex-seeded-optimal-migration-recovery", "apex-three-turn-transactional-lock-manager",
    ]


@pytest.mark.asyncio
async def test_tier_cases_pass_with_reference_solutions(loader):
    tier_cases = loader._load_tier_cases_map()
    assert set(tier_cases) == {
        "fast-seeded-invoice-json", "fast-clean-csv-normalizer", "fast-two-turn-config-defaults",
        "fast-plus-seeded-tiered-invoice", "fast-plus-rule-router", "fast-plus-two-turn-window-agg",
        "apex-seeded-dependency-budget", "apex-mvcc-snapshot-store", "apex-two-turn-lock-escalation",
        "apex-seeded-optimal-migration-recovery", "apex-causal-patch-ledger", "apex-three-turn-transactional-lock-manager",
        "flagship-seeded-retroactive-window", "apex-seeded-bitemporal-index", "apex-two-turn-compensating-workflow",
        "sovereign-seeded-constrained-reconfiguration", "sovereign-seeded-branch-merge-replay",
    }
    with pytest.raises(KeyError, match="tier_cases"):
        loader.get_suite("tier_cases")

    # 1. Seeded invoice case changes answer across seeds and validates strictly.
    previous = None
    for seed in (0, 42, 917):
        case, variables = CaseTemplateEngine.materialize_case(tier_cases["fast-seeded-invoice-json"], seed)
        assert "{{" not in case.prompt
        payload = json.dumps({
            "subtotal_cents": variables["subtotal_cents"],
            "discount_cents": variables["discount_cents"],
            "shipping_cents": variables["shipping_cents"],
            "total_cents": variables["total_cents"],
        })
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, results = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, results)
            if previous is not None and payload != previous:
                ctx.agent_message = previous
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            previous = payload

    # 2. Seeded tiered invoice case (6.1-luna / gemini-4-hydrogen).
    previous = None
    for seed in (0, 42, 917):
        case, variables = CaseTemplateEngine.materialize_case(tier_cases["fast-plus-seeded-tiered-invoice"], seed)
        assert "{{" not in case.prompt
        items = variables["items"]
        subtotal = sum(v["qty"] * v["unit_cents"] for v in items.values())
        vol_disc = sum(v["qty"] * v["unit_cents"] // 10 for v in items.values() if v["category"] == "core" and v["qty"] >= 4)
        after_vol = subtotal - vol_disc
        disc = vol_disc + (variables["coupon_cents"] if after_vol >= variables["coupon_threshold"] else 0)
        after_coupon = subtotal - disc
        tax = after_coupon * variables["tax_pct"] // 100
        payload = json.dumps({
            "subtotal_cents": subtotal, "discount_cents": disc,
            "tax_cents": tax, "total_cents": after_coupon + tax,
        })
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, results = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, results)
            if previous is not None and payload != previous:
                ctx.agent_message = previous
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            previous = payload

    # 3. Seeded dependency budget case (apex).
    previous = None
    for seed in (0, 42, 917):
        case, variables = CaseTemplateEngine.materialize_case(tier_cases["apex-seeded-dependency-budget"], seed)
        assert "{{" not in case.prompt
        payload = json.dumps({
            "committed_order": variables["committed_order"],
            "revoked_tasks": variables["revoked_tasks"],
            "spent_budget": variables["spent_budget"],
            "remaining_budget": variables["remaining_budget"],
        })
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, results = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, results)
            if previous is not None and payload != previous:
                ctx.agent_message = previous
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            previous = payload

    # 3b. Seeded migration planner case (gpt-6.3-astra).
    previous = None
    for seed in (0, 42, 917):
        case, variables = CaseTemplateEngine.materialize_case(tier_cases["apex-seeded-optimal-migration-recovery"], seed)
        assert "{{" not in case.prompt
        payload = json.dumps(_migration_reference(variables))
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, results = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, results)
            if previous is not None and payload != previous:
                ctx.agent_message = previous
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            previous = payload

    # 4. All 8 workspace-write tier cases pass with clean reference implementations.
    tier_references = {
        "fast-clean-csv-normalizer": ("csv_cleaner.py", "", (
            "def normalize_rows(lines):\n"
            "    order, values = [], {}\n"
            "    for raw in lines:\n"
            "        line = raw.strip()\n"
            "        if not line or line.startswith('#'):\n"
            "            continue\n"
            "        if ',' not in line:\n"
            "            raise ValueError('missing comma')\n"
            "        key, value = line.split(',', 1)\n"
            "        key, value = key.strip().lower(), value.strip()\n"
            "        if key not in order:\n"
            "            order.append(key)\n"
            "        if value:\n"
            "            values[key] = value\n"
            "    return [(key, values[key]) for key in order if key in values]\n"
        )),
        "fast-two-turn-config-defaults": ("config_defaults.py", '{"status":"ready"}', (
            "def merge_config(defaults, overrides, drop_empty=False):\n"
            "    merged = dict(defaults)\n"
            "    for key, value in overrides.items():\n"
            "        if value is None or (drop_empty and value == ''):\n"
            "            continue\n"
            "        merged[key] = value\n"
            "    return merged\n"
        )),
        "fast-plus-rule-router": ("rule_router.py", "", (
            "def _segs(text):\n"
            "    stripped = text.rstrip('/')\n"
            "    return [] if not stripped else stripped.lstrip('/').split('/')\n"
            "def route(rules, path):\n"
            "    target = _segs(path)\n"
            "    best = None\n"
            "    for idx, (pattern, handler) in enumerate(rules):\n"
            "        psegs = _segs(pattern)\n"
            "        has_wild = bool(psegs and psegs[-1].startswith('*'))\n"
            "        fixed = psegs[:-1] if has_wild else psegs\n"
            "        if (len(target) < len(fixed)) or (not has_wild and len(target) != len(fixed)):\n"
            "            continue\n"
            "        params, ranks, ok = {}, [], True\n"
            "        for p, t in zip(fixed, target):\n"
            "            if p.startswith(':'):\n"
            "                params[p[1:]] = t\n"
            "                ranks.append(1)\n"
            "            elif p == t:\n"
            "                ranks.append(2)\n"
            "            else:\n"
            "                ok = False\n"
            "                break\n"
            "        if not ok:\n"
            "            continue\n"
            "        if has_wild:\n"
            "            params[psegs[-1][1:]] = '/'.join(target[len(fixed):])\n"
            "            ranks.extend([0] * max(1, len(target) - len(fixed)))\n"
            "        else:\n"
            "            ranks.append(3)\n"
            "        key = (tuple(ranks), -idx)\n"
            "        if best is None or key > best[0]:\n"
            "            best = (key, (handler, params))\n"
            "    return None if best is None else best[1]\n"
        )),
        "fast-plus-two-turn-window-agg": ("window_agg.py", '{"status":"ready"}', (
            "def bucket_sum(events, window_sec, min_total=None):\n"
            "    if window_sec <= 0:\n"
            "        raise ValueError('window_sec must be positive')\n"
            "    totals = {}\n"
            "    for ts, amount in events:\n"
            "        bucket = (ts // window_sec) * window_sec\n"
            "        totals[bucket] = totals.get(bucket, 0) + amount\n"
            "    return {b: v for b, v in totals.items() if v != 0 and (min_total is None or v >= min_total)}\n"
        )),
        "apex-mvcc-snapshot-store": ("mvcc_store.py", "", (
            "_DELETED = object()\n"
            "class ConflictError(Exception):\n"
            "    pass\n"
            "class MVCCStore:\n"
            "    def __init__(self):\n"
            "        self._version = 0\n"
            "        self._next_tx = 0\n"
            "        self._history = {}\n"
            "        self._txs = {}\n"
            "    def begin(self):\n"
            "        self._next_tx += 1\n"
            "        tx = self._next_tx\n"
            "        self._txs[tx] = (self._version, {})\n"
            "        return tx\n"
            "    def get(self, tx, key):\n"
            "        snap, writes = self._txs[tx]\n"
            "        if key in writes:\n"
            "            val = writes[key]\n"
            "            return None if val is _DELETED else val\n"
            "        for ver, val in reversed(self._history.get(key, ())):\n"
            "            if ver <= snap:\n"
            "                return None if val is _DELETED else val\n"
            "        return None\n"
            "    def put(self, tx, key, value):\n"
            "        self._txs[tx][1][key] = value\n"
            "    def delete(self, tx, key):\n"
            "        self._txs[tx][1][key] = _DELETED\n"
            "    def commit(self, tx):\n"
            "        snap, writes = self._txs.pop(tx)\n"
            "        for key in writes:\n"
            "            versions = self._history.get(key)\n"
            "            if versions and versions[-1][0] > snap:\n"
            "                raise ConflictError(key)\n"
            "        if writes:\n"
            "            self._version += 1\n"
            "            for key, val in writes.items():\n"
            "                self._history.setdefault(key, []).append((self._version, val))\n"
            "    def abort(self, tx):\n"
            "        self._txs.pop(tx, None)\n"
        )),
        "apex-two-turn-lock-escalation": ("lock_mgr.py", '{"status":"ready"}', (
            "class DeadlockError(Exception):\n"
            "    pass\n"
            "class LockManager:\n"
            "    def __init__(self):\n"
            "        self._holders = {}\n"
            "        self._waiters = {}\n"
            "        self._savepoints = {}\n"
            "    def _can_grant(self, tx, res, mode):\n"
            "        holders = self._holders.get(res, {})\n"
            "        others = {h: m for h, m in holders.items() if h != tx}\n"
            "        if mode == 'S':\n"
            "            return all(m == 'S' for m in others.values())\n"
            "        return not others\n"
            "    def _wait_graph(self):\n"
            "        graph = {}\n"
            "        for res, queue in self._waiters.items():\n"
            "            holders = self._holders.get(res, {})\n"
            "            for idx, (tx, mode) in enumerate(queue):\n"
            "                edges = graph.setdefault(tx, set())\n"
            "                for h, hm in holders.items():\n"
            "                    if h != tx and (mode == 'X' or hm == 'X'):\n"
            "                        edges.add(h)\n"
            "                for prev_tx, _ in queue[:idx]:\n"
            "                    if prev_tx != tx:\n"
            "                        edges.add(prev_tx)\n"
            "        return graph\n"
            "    def _has_cycle(self, start):\n"
            "        graph = self._wait_graph()\n"
            "        stack = list(graph.get(start, ()))\n"
            "        seen = set()\n"
            "        while stack:\n"
            "            node = stack.pop()\n"
            "            if node == start:\n"
            "                return True\n"
            "            if node not in seen:\n"
            "                seen.add(node)\n"
            "                stack.extend(graph.get(node, ()))\n"
            "        return False\n"
            "    def _grant(self, tx, res, mode):\n"
            "        holders = self._holders.setdefault(res, {})\n"
            "        holders[tx] = 'X' if (mode == 'X' or holders.get(tx) == 'X') else 'S'\n"
            "    def _wake(self, res):\n"
            "        queue = self._waiters.get(res)\n"
            "        if not queue:\n"
            "            return\n"
            "        while queue:\n"
            "            tx, mode = queue[0]\n"
            "            if self._can_grant(tx, res, mode):\n"
            "                queue.pop(0)\n"
            "                self._grant(tx, res, mode)\n"
            "            else:\n"
            "                break\n"
            "        if not queue:\n"
            "            self._waiters.pop(res, None)\n"
            "    def acquire(self, tx, res, mode):\n"
            "        holders = self._holders.get(res, {})\n"
            "        cur = holders.get(tx)\n"
            "        if cur == 'X' or (cur == 'S' and mode == 'S'):\n"
            "            return True\n"
            "        queue = self._waiters.get(res, [])\n"
            "        if not queue and self._can_grant(tx, res, mode):\n"
            "            self._grant(tx, res, mode)\n"
            "            return True\n"
            "        if (tx, mode) in queue:\n"
            "            return False\n"
            "        self._waiters.setdefault(res, []).append((tx, mode))\n"
            "        if self._has_cycle(tx):\n"
            "            self._waiters[res].pop()\n"
            "            if not self._waiters[res]:\n"
            "                self._waiters.pop(res, None)\n"
            "            raise DeadlockError(tx)\n"
            "        return False\n"
            "    def release_all(self, tx):\n"
            "        touched = set()\n"
            "        for res in list(self._holders):\n"
            "            if tx in self._holders[res]:\n"
            "                del self._holders[res][tx]\n"
            "                if not self._holders[res]:\n"
            "                    del self._holders[res]\n"
            "                touched.add(res)\n"
            "        for res in list(self._waiters):\n"
            "            before = len(self._waiters[res])\n"
            "            self._waiters[res] = [item for item in self._waiters[res] if item[0] != tx]\n"
            "            if not self._waiters[res]:\n"
            "                del self._waiters[res]\n"
            "            if before != len(self._waiters.get(res, ())):\n"
            "                touched.add(res)\n"
            "        self._savepoints.pop(tx, None)\n"
            "        for res in touched:\n"
            "            self._wake(res)\n"
            "    def savepoint(self, tx, name):\n"
            "        snap = {res: holders[tx] for res, holders in self._holders.items() if tx in holders}\n"
            "        self._savepoints.setdefault(tx, {})[name] = snap\n"
            "    def rollback_to(self, tx, name):\n"
            "        sp = self._savepoints.get(tx, {})\n"
            "        if name not in sp:\n"
            "            raise KeyError(name)\n"
            "        snap = sp[name]\n"
            "        touched = set()\n"
            "        for res in list(self._holders):\n"
            "            if tx in self._holders[res]:\n"
            "                if res not in snap:\n"
            "                    del self._holders[res][tx]\n"
            "                    if not self._holders[res]:\n"
            "                        del self._holders[res]\n"
            "                    touched.add(res)\n"
            "                elif self._holders[res][tx] == 'X' and snap[res] == 'S':\n"
            "                    self._holders[res][tx] = 'S'\n"
            "                    touched.add(res)\n"
            "        for res in touched:\n"
            "            self._wake(res)\n"
        )),
        "apex-causal-patch-ledger": ("patch_engine.py", "", _PATCH_SOURCE),
        "apex-three-turn-transactional-lock-manager": ("tx_lock_mgr.py", '{"status":"ready"}', _LOCK_SOURCE),
    }
    for case_id, (filename, message, source) in tier_references.items():
        case = tier_cases[case_id]
        async with SandboxContext(case.fixtures) as sandbox:
            (sandbox.sandbox_dir / filename).write_text(source, encoding="utf-8")
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, "")
            score, passed, results = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (case_id, score, results)


_PATCH_SOURCE = """class PatchConflictError(Exception):
    pass
class PatchLedger:
    def __init__(self, initial_files=None):
        self._files = {k: list(v) for k, v in (initial_files or {}).items()}
        self._seen = set()
        self._history = []
    def apply_patch(self, patch_id, ops):
        if patch_id in self._seen:
            raise PatchConflictError(patch_id)
        by_path = {}
        for op in ops:
            if not op:
                raise PatchConflictError('empty op')
            kind, path = op[0], op[1]
            by_path.setdefault(path, []).append(op)
        next_files = {k: list(v) for k, v in self._files.items()}
        before_map = {}
        for path, path_ops in by_path.items():
            existed = path in self._files
            before_map[path] = list(self._files[path]) if existed else None
            kinds = {item[0] for item in path_ops}
            if kinds == {'create'}:
                if existed or len(path_ops) != 1:
                    raise PatchConflictError(path)
                next_files[path] = list(path_ops[0][2])
            elif kinds == {'delete'}:
                if not existed or len(path_ops) != 1:
                    raise PatchConflictError(path)
                del next_files[path]
            elif kinds == {'replace'}:
                if not existed:
                    raise PatchConflictError(path)
                lines = list(self._files[path])
                spans = []
                for _, _, start, end, new_lines in path_ops:
                    if not (0 <= start <= end <= len(lines)):
                        raise PatchConflictError(path)
                    spans.append((start, end, list(new_lines)))
                spans.sort(key=lambda item: (item[0], item[1]))
                for idx in range(len(spans) - 1):
                    s1, e1, _ = spans[idx]
                    s2, e2, _ = spans[idx + 1]
                    if s2 < e1 or (s1 == e1 == s2 == e2):
                        raise PatchConflictError(path)
                for start, end, new_lines in reversed(spans):
                    lines[start:end] = new_lines
                next_files[path] = lines
            else:
                raise PatchConflictError(path)
        self._files = next_files
        self._seen.add(patch_id)
        self._history.append({'id': patch_id, 'before': before_map, 'active': True})
    def revert_patch(self, patch_id):
        target_idx = None
        for idx, entry in enumerate(self._history):
            if entry['id'] == patch_id and entry['active']:
                target_idx = idx
                break
        if target_idx is None:
            raise KeyError(patch_id)
        touched = set(self._history[target_idx]['before'])
        for later in self._history[target_idx + 1:]:
            if later['active'] and touched.intersection(later['before']):
                raise PatchConflictError(patch_id)
        for path, old in self._history[target_idx]['before'].items():
            if old is None:
                self._files.pop(path, None)
            else:
                self._files[path] = list(old)
        self._history[target_idx]['active'] = False
    def snapshot(self):
        return {k: list(v) for k, v in self._files.items()}
"""

_LOCK_SOURCE = """from collections import defaultdict

class DeadlockError(Exception):
    pass

def reachable(graph, start):
    seen, todo = set(), [start]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(graph[node])
    return seen

class LockManager:
    def __init__(self):
        self.h = defaultdict(dict)
        self.q = defaultdict(list)
        self.points = defaultdict(dict)

    def holders(self, r):
        return self.h[r].copy()

    def waiters(self, r):
        return self.q[r].copy()

    def blockers(self, t, r, mode):
        return {u for u, m in self.h[r].items() if u != t and 'X' in (m, mode)}

    def wake(self):
        for r, queue in self.q.items():
            while queue:
                t, mode = queue[0]
                if self.blockers(t, r, mode):
                    break
                queue.pop(0)
                self.h[r][t] = mode

    def request(self, tx, res, mode, abort):
        if self.h[res].get(tx) in (mode, 'X'):
            return True, None
        if (tx, mode) in self.q[res]:
            return False, None
        self.q[res].append((tx, mode))
        graph, reverse = defaultdict(set), defaultdict(set)
        for r, queue in self.q.items():
            earlier = set()
            for t, m in queue:
                graph[t].update(self.blockers(t, r, m) | earlier)
                earlier.add(t)
        for t, edges in graph.items():
            for u in edges:
                reverse[u].add(t)
        cycle = reachable(graph, tx) & reachable(reverse, tx)
        victim = None
        if len(cycle) > 1:
            if not abort:
                self.q[res].pop()
                raise DeadlockError()
            victim = max(cycle)
            self.release_all(victim)
        self.wake()
        return self.h[res].get(tx) == mode, victim

    def acquire(self, tx, res, mode):
        return self.request(tx, res, mode, False)[0]

    def acquire_or_abort(self, tx, res, mode):
        granted, victim = self.request(tx, res, mode, True)
        return dict(granted=granted, aborted=victim)

    def restore(self, tx, saved):
        for q in self.q.values():
            q[:] = [item for item in q if item[0] != tx]
        for r, holders in self.h.items():
            if r in saved:
                holders[tx] = saved[r]
            else:
                holders.pop(tx, None)
        self.wake()

    def release_all(self, tx):
        self.points.pop(tx, None)
        self.restore(tx, {})

    def savepoint(self, tx, name):
        self.points[tx].pop(name, None)
        self.points[tx][name] = {r: h[tx] for r, h in self.h.items() if tx in h}

    def rollback_to(self, tx, name):
        points = self.points[tx]
        saved = points[name]
        while next(reversed(points)) != name:
            points.popitem()
        self.restore(tx, saved)
"""


@pytest.mark.asyncio
async def test_apex_mutation_kills(loader):
    cases = loader._load_tier_cases_map()
    for cid, file, msg, source, mutations in [
        ("apex-causal-patch-ledger", "patch_engine.py", "", _PATCH_SOURCE, [
            ("if later['active'] and touched.intersection(later['before']):", "if later['active']:"),
            ("by_path = {}", "self._seen.add(patch_id)\n        by_path = {}"),
            ("s2 < e1", "max(s1, s2) < min(e1, e2)"),
            ("return {k: list(v) for k, v in self._files.items()}", "return self._files.copy()"),
            ("next_files = {k: list(v) for k, v in self._files.items()}", "next_files = self._files"),
        ]),
        ("apex-three-turn-transactional-lock-manager", "tx_lock_mgr.py", '{"status":"ready"}', _LOCK_SOURCE, [
            (" | earlier", ""),
            ("self.q[res].pop()", "pass"),
            ("holders[tx] = saved[r]", "holders.setdefault(tx, saved[r])"),
            ("max(cycle)", "min(cycle)"),
        ]),
    ]:
        case = cases[cid]
        for old, new in mutations:
            assert source.count(old) == 1
            mutant = source.replace(old, new)
            compile(mutant, file, "exec")
            async with SandboxContext(case.fixtures) as sandbox:
                (sandbox.sandbox_dir / file).write_text(mutant, encoding="utf-8")
                ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, msg, "")
                unit = [spec for spec in case.validators if spec.type == "unit_test"]
                assert not (await evaluate_case_validators(unit, ctx))[1], old


def _migration_reference(data, bug=None):
    from itertools import combinations

    mods = data["mig_modules"]
    b1, b2, b3 = data["mig_budgets"]
    cap = data["mig_cap"] if bug != "ignore" else 0
    target = data["mig_incident"][1]
    direct = {n: set(m["requires"]) for n, m in mods.items()}
    deps = {n: parents.copy() for n, parents in direct.items()}
    for _ in mods:
        for parents in deps.values():
            parents.update(*(direct[p] for p in parents))

    def total(group, key):
        return sum(mods[n][key] for n in group)

    def zones(group):
        return {mods[n]["zone"] for n in group}

    def local(group):
        return len(zones(group)) == len(group) and not any(
            group.intersection(mods[n]["blocks"]) for n in group
        )

    groups = [set(g) for size in range(len(mods)+1) for g in combinations(sorted(mods), size)
              if local(set(g)) and total(g, "downtime") <= max(b1, b2, b3) + cap]

    def waves(budget, done, last, frozen):
        cold = zones(last) if bug != "ignore" else set()

        def fits(g):
            return not (g & (done | frozen) or zones(g) & cold) and total(g, "downtime") <= budget

        if bug in ("greedy", "bundle"):
            chosen = set()
            for n in sorted(mods, key=lambda n: (-mods[n]["value"], n)):
                bundle = direct[n] if bug == "bundle" else deps[n]
                candidate = chosen | ((bundle | {n}) - done)
                if local(candidate) and fits(candidate):
                    chosen = candidate
            yield chosen
        else:
            for g in groups:
                if fits(g) and all(direct[n] <= done | g for n in g):
                    yield g

    def carry(budget, group):
        return min(cap, budget - total(group, "downtime"))

    pairs = ((a, b) for a in waves(b1, set(), set(), set())
             for b in waves(b2 + carry(b1, a), a, a, set()))
    a, b = min(pairs, key=lambda pair: (
        -total(pair[0] | pair[1], "value"), total(pair[0] | pair[1], "downtime"),
        sorted(pair[0]), sorted(pair[1])))
    parents = direct if bug == "rollback" else deps
    rolled = {n for n in a | b if n == target or target in parents[n]}
    remaining = (a | b) - rolled
    c = min(waves(b3 + carry(b2 + carry(b1, a), b), remaining, b, rolled),
            key=lambda g: (-total(g, "value"), total(g, "downtime"), sorted(g)))
    return dict(wave1=sorted(a), wave2=sorted(b), rolled_back=sorted(rolled), wave3=sorted(c),
                final_value=total(remaining | c, "value"), final_downtime=total(remaining | c, "downtime"))


@pytest.mark.asyncio
async def test_migration_hardness(loader):
    template = loader._load_tier_cases_map()["apex-seeded-optimal-migration-recovery"]
    for seed in range(15):
        case, data = CaseTemplateEngine.materialize_case(template, seed)
        mods = data["mig_modules"]
        assert 10 <= len(mods) <= 12
        assert any(p > n for n in mods for p in mods[n]["requires"])
        level = set(mods)
        for _ in range(3):
            level = {p for n in level for p in mods[n]["requires"]}
        assert level
        expected = _migration_reference(data)
        assert all(data[k] == v for k, v in expected.items())
        assert len(expected["rolled_back"]) >= 3

        def phase_value(answer):
            return sum(mods[n]["value"] for n in answer["wave1"] + answer["wave2"])

        async with SandboxContext(case.fixtures) as sandbox:
            for bug in ("greedy", "bundle", "rollback", "ignore"):
                wrong = _migration_reference(data, bug)
                if bug == "greedy":
                    assert phase_value(wrong) < phase_value(expected)
                if bug == "ignore":
                    assert (wrong["wave1"], wrong["wave2"]) != (expected["wave1"], expected["wave2"])
                ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, json.dumps(wrong), "")
                # Count exact solutions out of 15. Individual matching fields earn partial credit.
                score, passed, _ = await evaluate_case_validators(case.validators, ctx)
                assert not passed and score < 100, (seed, bug)


@pytest.mark.asyncio
async def test_new_aa_calibrated_cases_n1_to_n5_and_mutants(loader):
    tier_cases = loader._load_tier_cases_map()

    # N1: flagship-seeded-retroactive-window
    prev_n1 = None
    for seed in (0, 7, 42):
        case, data = CaseTemplateEngine.materialize_case(tier_cases["flagship-seeded-retroactive-window"], seed)
        assert "{{" not in case.prompt
        payload = json.dumps({
            "final_watermark": data["final_watermark"],
            "checkpoint_sums": data["checkpoint_sums"],
            "final_window_sums": data["final_window_sums"],
            "dropped_late": data["dropped_late"],
            "retracted_ids": data["retracted_ids"],
        })
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, res = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, res)
            if prev_n1 is not None and payload != prev_n1:
                ctx.agent_message = prev_n1
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            prev_n1 = payload

    # N2: apex-seeded-bitemporal-index (reference + 3 mutants)
    bitemporal_ref = '''
class BitemporalStore:
    def __init__(self):
        self._tx = 0
        self._versions = {}

    def _coalesce(self, segs):
        out = []
        for a, b, v in sorted(segs):
            if a >= b:
                continue
            if out and out[-1][1] == a and out[-1][2] == v:
                out[-1] = (out[-1][0], b, v)
            else:
                out.append((a, b, v))
        return out

    def _latest(self, entity):
        hist = self._versions.get(entity)
        return list(hist[-1][1]) if hist else []

    def _at(self, entity, as_of_tx):
        if as_of_tx is not None and as_of_tx <= 0:
            return []
        hist = self._versions.get(entity, [])
        if not hist:
            return []
        limit = self._tx if as_of_tx is None else as_of_tx
        found = []
        for tx, segs in hist:
            if tx <= limit:
                found = segs
            else:
                break
        return found

    def upsert(self, entity, v_start, v_end, value):
        if v_start >= v_end:
            raise ValueError("invalid range")
        self._tx += 1
        updated = []
        for a, b, v in self._latest(entity):
            if b <= v_start or a >= v_end:
                updated.append((a, b, v))
            else:
                if a < v_start:
                    updated.append((a, v_start, v))
                if b > v_end:
                    updated.append((v_end, b, v))
        updated.append((v_start, v_end, value))
        self._versions.setdefault(entity, []).append((self._tx, self._coalesce(updated)))
        return self._tx

    def delete(self, entity, v_start, v_end):
        if v_start >= v_end:
            raise ValueError("invalid range")
        self._tx += 1
        updated = []
        for a, b, v in self._latest(entity):
            if b <= v_start or a >= v_end:
                updated.append((a, b, v))
            else:
                if a < v_start:
                    updated.append((a, v_start, v))
                if b > v_end:
                    updated.append((v_end, b, v))
        self._versions.setdefault(entity, []).append((self._tx, self._coalesce(updated)))
        return self._tx

    def get(self, entity, valid_at, as_of_tx=None):
        for a, b, v in self._at(entity, as_of_tx):
            if a <= valid_at < b:
                return v
        return None

    def range_query(self, entity, q_start, q_end, as_of_tx=None):
        if q_start >= q_end or (as_of_tx is not None and as_of_tx <= 0):
            return []
        clipped = []
        for a, b, v in self._at(entity, as_of_tx):
            lo, hi = max(a, q_start), min(b, q_end)
            if lo < hi:
                clipped.append((lo, hi, v))
        return self._coalesce(clipped)

    def history(self, entity, valid_at):
        out = []
        last = None
        for tx, segs in self._versions.get(entity, []):
            cur = None
            for a, b, v in segs:
                if a <= valid_at < b:
                    cur = v
                    break
            if cur != last:
                out.append((tx, cur))
                last = cur
        return out
'''
    case_n2, _ = CaseTemplateEngine.materialize_case(tier_cases["apex-seeded-bitemporal-index"], 42)
    async with SandboxContext(case_n2.fixtures) as sandbox:
        (sandbox.sandbox_dir / "bitemporal.py").write_text(bitemporal_ref, encoding="utf-8")
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, "done", "")
        score, passed, res = await evaluate_case_validators(case_n2.validators, ctx)
        assert passed is True and score == 100.0, res
        for mutant in (
            bitemporal_ref.replace("a <= valid_at < b", "a <= valid_at <= b"),
            bitemporal_ref.replace("if cur != last:", "if True:"),
            bitemporal_ref.replace("if out and out[-1][1] == a and out[-1][2] == v:", "if False:"),
            bitemporal_ref.replace("if b > v_end:", "if False:"),
        ):
            (sandbox.sandbox_dir / "bitemporal.py").write_text(mutant, encoding="utf-8")
            _, ok, _ = await evaluate_case_validators(case_n2.validators, ctx)
            assert ok is False

    # N3: apex-two-turn-compensating-workflow (reference + 3 mutants)
    workflow_ref = '''
from copy import deepcopy

class WorkflowError(Exception):
    pass

class WorkflowEngine:
    def __init__(self):
        self._steps = {}
        self._runs = {}

    def register(self, step_id, deps, action, compensate=None, resource=None):
        if step_id in self._steps:
            raise WorkflowError(f"duplicate {step_id}")
        self._steps[step_id] = {
            "deps": list(dict.fromkeys(deps)),
            "action": action,
            "compensate": compensate,
            "resource": resource,
        }

    def _validate_and_order(self):
        for sid, spec in self._steps.items():
            for dep in spec["deps"]:
                if dep not in self._steps:
                    raise WorkflowError(f"missing dep {dep}")
        remaining = set(self._steps)
        order = []
        while remaining:
            ready = sorted(s for s in remaining if all(d not in remaining for d in self._steps[s]["deps"]))
            if not ready:
                raise WorkflowError("cycle detected")
            pick = ready[0]
            order.append(pick)
            remaining.remove(pick)
        ancestors = {}
        for sid in order:
            anc = set()
            for dep in self._steps[sid]["deps"]:
                anc.add(dep)
                anc.update(ancestors[dep])
            ancestors[sid] = anc
        by_res = {}
        for sid, spec in self._steps.items():
            if spec["resource"] is not None:
                by_res.setdefault(spec["resource"], []).append(sid)
        for group in by_res.values():
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    if a not in ancestors[b] and b not in ancestors[a]:
                        raise WorkflowError("unordered shared resource")
        return order

    def _execute(self, run_id, order):
        ctx = {}
        results = {}
        executed = []
        succeeded = []
        for sid in order:
            executed.append(sid)
            try:
                val = self._steps[sid]["action"](ctx)
            except Exception:
                compensated = []
                comp_errors = []
                for done in reversed(succeeded):
                    comp = self._steps[done]["compensate"]
                    if comp is None:
                        continue
                    try:
                        comp(ctx, results[done])
                    except Exception:
                        comp_errors.append(done)
                    else:
                        compensated.append(done)
                outcome = {
                    "status": "failed_compensation" if comp_errors else "compensated",
                    "failed_step": sid,
                    "order": executed,
                    "results": results,
                    "compensated": compensated,
                    "compensation_errors": comp_errors,
                }
                self._runs[run_id] = deepcopy(outcome)
                return deepcopy(outcome)
            results[sid] = val
            succeeded.append(sid)
        outcome = {"status": "succeeded", "order": executed, "results": results, "compensated": []}
        self._runs[run_id] = deepcopy(outcome)
        return deepcopy(outcome)

    def run(self, run_id):
        if run_id in self._runs:
            return deepcopy(self._runs[run_id])
        order = self._validate_and_order()
        return self._execute(run_id, order)

    def retry(self, run_id):
        if run_id not in self._runs:
            raise WorkflowError("unknown run_id")
        prev = self._runs[run_id]
        if prev["status"] == "succeeded":
            return deepcopy(prev)
        if prev["status"] != "compensated":
            raise WorkflowError("cannot retry failed compensation")
        order = self._validate_and_order()
        return self._execute(run_id, order)
'''
    case_n3 = tier_cases["apex-two-turn-compensating-workflow"]
    async with SandboxContext(case_n3.fixtures) as sandbox:
        (sandbox.sandbox_dir / "workflow_engine.py").write_text(workflow_ref, encoding="utf-8")
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, '{"status":"ready"}', "")
        score, passed, res = await evaluate_case_validators(case_n3.validators, ctx)
        assert passed is True and score == 100.0, res
        for mutant in (
            workflow_ref.replace("for done in reversed(succeeded):", "for done in succeeded:"),
            workflow_ref.replace("comp_errors.append(done)", "comp_errors.append(done); break"),
            workflow_ref.replace('raise WorkflowError("unordered shared resource")', "pass"),
        ):
            (sandbox.sandbox_dir / "workflow_engine.py").write_text(mutant, encoding="utf-8")
            _, ok, _ = await evaluate_case_validators(case_n3.validators, ctx)
            assert ok is False

    # N4: sovereign-seeded-constrained-reconfiguration
    prev_n4 = None
    for seed in (0, 5, 19):
        case, data = CaseTemplateEngine.materialize_case(tier_cases["sovereign-seeded-constrained-reconfiguration"], seed)
        assert "{{" not in case.prompt and data["step_count"] >= 5
        payload = json.dumps({"total_cost": data["total_cost"], "step_count": data["step_count"], "moves": data["moves"]})
        async with SandboxContext(case.fixtures) as sandbox:
            ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, payload, "")
            score, passed, res = await evaluate_case_validators(case.validators, ctx)
            assert passed is True and score == 100.0, (seed, res)
            if prev_n4 is not None and payload != prev_n4:
                ctx.agent_message = prev_n4
                assert (await evaluate_case_validators(case.validators, ctx))[1] is False
            prev_n4 = payload

    # N5: sovereign-seeded-branch-merge-replay (reference + 3 mutants)
    branch_ref = '''
class MergeConflictError(Exception):
    pass

_MISSING = object()

class BranchStore:
    def __init__(self, initial=None):
        base = dict(initial) if initial is not None else {}
        self._commits = {"root": {"parents": (), "state": base, "origin": "root"}}
        self._branches = {"main": "root"}

    def _resolve(self, ref):
        if ref in self._branches:
            return self._branches[ref]
        if ref in self._commits:
            return ref
        raise KeyError(ref)

    def _ancestors_with_depth(self, cid):
        depths = {"root": 0}
        # Compute max depth from root iteratively using topological ancestors of cid.
        seen = {cid}
        stack = [cid]
        while stack:
            cur = stack.pop()
            for p in self._commits[cur]["parents"]:
                if p not in seen:
                    seen.add(p)
                    stack.append(p)
        rem = set(seen)
        while rem:
            for node in list(rem):
                ps = self._commits[node]["parents"]
                if all(p in depths for p in ps):
                    depths[node] = 0 if not ps else max(depths[p] for p in ps) + 1
                    rem.remove(node)
        return seen, depths

    def _three_way(self, base, target, source):
        merged = {}
        for k in set(base) | set(target) | set(source):
            bv = base.get(k, _MISSING)
            tv = target.get(k, _MISSING)
            sv = source.get(k, _MISSING)
            if tv == sv:
                chosen = tv
            elif tv == bv:
                chosen = sv
            elif sv == bv:
                chosen = tv
            else:
                raise MergeConflictError(f"conflict on {k}")
            if chosen is not _MISSING:
                merged[k] = chosen
        return merged

    def branch(self, name, from_ref=None):
        if name in self._branches:
            raise ValueError("duplicate branch")
        ref = "main" if from_ref is None else from_ref
        try:
            cid = self._resolve(ref)
        except KeyError as exc:
            raise ValueError("unknown ref") from exc
        self._branches[name] = cid

    def commit(self, branch, commit_id, ops):
        if branch not in self._branches or commit_id in self._commits:
            raise ValueError("invalid branch or commit_id")
        tip = self._branches[branch]
        state = dict(self._commits[tip]["state"])
        for k, v in ops.items():
            if v is None:
                state.pop(k, None)
            else:
                state[k] = v
        self._commits[commit_id] = {"parents": (tip,), "state": state, "origin": commit_id}
        self._branches[branch] = commit_id
        return commit_id

    def revert(self, branch, commit_id, target_commit_id):
        if branch not in self._branches or commit_id in self._commits:
            raise ValueError("invalid branch or commit_id")
        if target_commit_id == "root" or target_commit_id not in self._commits:
            raise ValueError("invalid target")
        tip = self._branches[branch]
        anc, _ = self._ancestors_with_depth(tip)
        if target_commit_id not in anc:
            raise ValueError("not ancestor")
        t_node = self._commits[target_commit_id]
        p_state = self._commits[t_node["parents"][0]]["state"]
        t_state = t_node["state"]
        cur = dict(self._commits[tip]["state"])
        for k in set(p_state) | set(t_state):
            pv = p_state.get(k, _MISSING)
            tv = t_state.get(k, _MISSING)
            if pv == tv:
                continue
            if cur.get(k, _MISSING) != tv:
                raise MergeConflictError(f"revert conflict on {k}")
            if pv is _MISSING:
                cur.pop(k, None)
            else:
                cur[k] = pv
        self._commits[commit_id] = {"parents": (tip,), "state": cur, "origin": commit_id}
        self._branches[branch] = commit_id
        return commit_id

    def merge(self, target_branch, source_branch, commit_id):
        if target_branch not in self._branches or source_branch not in self._branches or commit_id in self._commits:
            raise ValueError("invalid merge")
        t_tip = self._branches[target_branch]
        s_tip = self._branches[source_branch]
        t_anc, depths = self._ancestors_with_depth(t_tip)
        if s_tip in t_anc:
            return t_tip
        s_anc, _ = self._ancestors_with_depth(s_tip)
        common = t_anc & s_anc
        common_parents = set()
        for c in common:
            for p in self._commits[c]["parents"]:
                if p in common:
                    common_parents.add(p)
        lcas = common - common_parents
        lca = min(lcas, key=lambda c: (-depths[c], c))
        merged = self._three_way(
            self._commits[lca]["state"], self._commits[t_tip]["state"], self._commits[s_tip]["state"],
        )
        self._commits[commit_id] = {"parents": (t_tip, s_tip), "state": merged, "origin": commit_id}
        self._branches[target_branch] = commit_id
        return commit_id

    def replay(self, target_branch, commit_ids, prefix):
        if target_branch not in self._branches:
            raise ValueError("unknown branch")
        for cid in commit_ids:
            if cid == "root" or cid not in self._commits:
                raise ValueError(f"invalid commit {cid}")
        orig_tip = self._branches[target_branch]
        created = []
        try:
            anc, _ = self._ancestors_with_depth(orig_tip)
            seen_origins = {self._commits[c]["origin"] for c in anc} | anc
            idx = 0
            for cid in commit_ids:
                origin = self._commits[cid]["origin"]
                if cid in seen_origins or origin in seen_origins:
                    continue
                idx += 1
                new_id = f"{prefix}_{idx}"
                if new_id in self._commits:
                    raise ValueError("duplicate replay id")
                cur_tip = self._branches[target_branch]
                src = self._commits[cid]
                merged = self._three_way(
                    self._commits[src["parents"][0]]["state"],
                    self._commits[cur_tip]["state"],
                    src["state"],
                )
                self._commits[new_id] = {"parents": (cur_tip,), "state": merged, "origin": origin}
                self._branches[target_branch] = new_id
                created.append(new_id)
                seen_origins.add(cid)
                seen_origins.add(origin)
            return created
        except Exception:
            for cid in created:
                self._commits.pop(cid, None)
            self._branches[target_branch] = orig_tip
            raise

    def snapshot(self, ref="main"):
        return dict(self._commits[self._resolve(ref)]["state"])
'''
    case_n5, _ = CaseTemplateEngine.materialize_case(tier_cases["sovereign-seeded-branch-merge-replay"], 42)
    async with SandboxContext(case_n5.fixtures) as sandbox:
        (sandbox.sandbox_dir / "branch_store.py").write_text(branch_ref, encoding="utf-8")
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, "done", "")
        score, passed, res = await evaluate_case_validators(case_n5.validators, ctx)
        assert passed is True and score == 100.0, res
        for mutant in (
            branch_ref.replace('"parents": (t_tip, s_tip)', '"parents": (t_tip,)'),
            branch_ref.replace("if chosen is not _MISSING:", "if chosen is _MISSING and tv is not _MISSING:\n                chosen = tv\n            if chosen is not _MISSING:"),
            branch_ref.replace("self._branches[target_branch] = orig_tip", "pass"),
        ):
            (sandbox.sandbox_dir / "branch_store.py").write_text(mutant, encoding="utf-8")
            _, ok, _ = await evaluate_case_validators(case_n5.validators, ctx)
            assert ok is False
