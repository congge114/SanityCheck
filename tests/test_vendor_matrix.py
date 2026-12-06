from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.models import UnitTestValidatorSpec
from core.profiles import (
    BUILTIN_MODEL_STANDARDS, MODEL_VENDOR_MAP, MODEL_VENDORS, VALID_VENDOR_IDS,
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
