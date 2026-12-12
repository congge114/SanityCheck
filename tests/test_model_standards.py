from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from app import create_app
from core.models import BenchmarkSuite, ModelStandardRule
from core.profiles import BUILTIN_MODEL_STANDARDS, infer_effort_from_slug, resolve_model_profile, resolve_model_standard
from probe.suite_loader import SuiteLoader, SuiteValidationError

_EFFORTS = ("low", "medium", "high", "xhigh", "max")


@pytest.fixture
def loader(tmp_path: Path) -> SuiteLoader:
    return SuiteLoader(custom_dir=tmp_path / "custom_suites")


@pytest.mark.parametrize(("model", "family", "mode"), [
    ("gpt-6.3-astra", "openai_flagship", "tokens_and_duration"),
    ("gpt-6.2-astra", "openai_flagship", "tokens_and_duration"),
    ("gpt-6.2-sol", "openai_flagship", "tokens_and_duration"),
    ("gpt-6.1-terra", "openai_balanced", "tokens_and_duration"),
    ("gpt-6.1-luna", "openai_fast", "tokens_and_duration"),
    ("gpt-5.6-luna", "openai_fast", "tokens_and_duration"),
    ("gpt-5.4", "openai_flagship", "tokens_and_duration"),
    ("o3", "openai_flagship", "tokens_and_duration"),
    ("gpt-5-mini", "openai_fast", "tokens_and_duration"),
    ("gpt-5.4-mini", "openai_fast", "tokens_and_duration"),
    ("gpt-5", "openai_balanced", "tokens_and_duration"),
    ("claude-fable-5-2", "claude_opus", "duration_or_density"),
    ("claude-mythos-5-2", "claude_opus", "duration_or_density"),
    ("anthropic/CLAUDE_OPUS-5-5", "claude_opus", "duration_or_density"),
    ("claude-sonnet-4-5", "claude_sonnet", "duration_or_density"),
    ("claude-haiku", "claude_haiku", "none"),
    ("gemini-2.5-pro", "gemini_pro", "tokens_and_duration"),
    ("gemini-4-carbon", "gemini_pro", "tokens_and_duration"),
    ("gemini-4-neon", "gemini_balanced", "tokens_and_duration"),
    ("gemini-4-hydrogen", "gemini_flash", "tokens_and_duration"),
    ("gemini-2.5-flash", "gemini_flash", "tokens_and_duration"),
])
def test_builtin_matrix(model: str, family: str, mode: str) -> None:
    rows = []
    for effort in _EFFORTS:
        profile, rule = resolve_model_standard("auto", "codex", model, effort.upper())
        assert (rule.source, rule.vendor_family, rule.reasoning_telemetry_mode) == ("builtin", family, mode)
        assert rule.matched_effort == effort
        assert (profile.bench_pass_threshold, profile.fast_downgrade_ratio, profile.slow_ratio_threshold) == (
            rule.correctness_pass, rule.fast_downgrade_ratio, rule.slow_ratio_threshold,
        )
        rows.append((rule.correctness_pass, rule.min_reasoning_tokens, rule.min_reasoning_duration_ms))
    for column in zip(*rows):
        assert list(column) == sorted(column)
    if family in {"openai_flagship", "openai_balanced", "gemini_pro", "gemini_balanced", "gemini_flash"}:
        assert rows[-1][1] > rows[0][1] and rows[-1][2] > rows[0][2]
    if family in {"claude_opus", "claude_sonnet"}:
        assert rows[-1][2] > rows[0][2] and all(row[1] == 0 for row in rows)
    if family in {"openai_fast", "claude_haiku"}:
        assert all(row[1] == 0 for row in rows)
    _, default_rule = resolve_model_standard("auto", "codex", model, None)
    assert (default_rule.source, default_rule.vendor_family, default_rule.matched_effort) == (
        "builtin", family, "medium",
    )


def _rule(pattern: str, effort: str, label: str) -> ModelStandardRule:
    return ModelStandardRule(model_pattern=pattern, effort=effort, label=label, correctness_pass=70)


def test_suite_specificity_and_manual_override(loader: SuiteLoader) -> None:
    suite = loader.get_suite("standard")
    suite.model_standards = [
        _rule("*", "*", "global"),
        _rule("*", "high", "effort only"),
        _rule("gpt-5.4*|o3*", "*", "model only"),
        _rule("gpt-5.4*|o3*", "high", "model and effort"),
        _rule("gpt-5.4", "high", "literal"),
        _rule("gpt-5.4", "high", "later literal"),
    ]

    def resolve(model: str, effort: str, profile_id="auto"):
        return resolve_model_standard(profile_id, "codex", model, effort, suite)

    assert resolve("OPENAI/GPT_5.4", "HIGH")[1].label == "literal"
    assert resolve("openai/gpt-5.4-preview", "high")[1].label == "model and effort"
    assert resolve("o3", "low")[1].label == "model only"
    assert resolve("gemini-2.5-pro", "high")[1].label == "effort only"
    assert resolve("o3", "high")[1].source == "suite"
    assert resolve("unknown", "medium")[1].label == "global"
    assert resolve("gpt-5.4", "high", "balanced_coding")[1].label == "literal"
    profile, standard = resolve("o3", "high", "balanced_coding")
    assert standard.source == "profile"
    assert profile == resolve_model_profile("balanced_coding", "codex", "o3", "high")

    del suite.model_standards[:2]
    assert resolve("gemini-2.5-pro", "high")[1].source == "builtin"
    assert resolve("unknown", "medium")[1].source == "profile"
    assert resolve("gpt-5.4", "minimal")[1].label == "model only"


def test_globs_do_not_execute_regular_expressions(loader: SuiteLoader) -> None:
    suite = loader.get_suite("standard")
    suite.model_standards = [_rule("(o3)+", "*", "regex-looking literal")]
    assert resolve_model_standard("auto", "codex", "o3", "high", suite)[1].source == "builtin"
    assert resolve_model_standard("auto", "codex", "(o3)+", "high", suite)[1].source == "suite"


def test_yaml_and_json_templates_and_legacy_import(loader: SuiteLoader) -> None:
    _, _, yaml_template = loader.export_template("yaml")
    from_yaml = loader.import_suite_bytes("example.yaml", yaml_template)
    _, _, json_template = loader.export_template("json")
    data = json.loads(json_template)
    data["id"] = "json-example"
    from_json = loader.import_suite_bytes("example.json", json.dumps(data).encode())
    assert from_yaml.model_standards == from_json.model_standards
    assert len(from_yaml.model_standards) == 4
    assert loader.get_suite(from_yaml.id).model_standards == from_yaml.model_standards

    data["id"] = "legacy-example"
    data.pop("model_standards")
    legacy = loader.import_suite_bytes("legacy.json", json.dumps(data).encode())
    assert isinstance(legacy, BenchmarkSuite) and legacy.model_standards == []


@pytest.mark.parametrize(("patch", "path"), [
    ({"correctness_full": 70}, ["model_standards", 0, "correctness_full"]),
    ({"correctness_pass": 95}, ["model_standards", 0, "correctness_full"]),
    ({"model_pattern": ""}, ["model_standards", 0, "model_pattern"]),
    ({"model_pattern": "gpt-*||o3"}, ["model_standards", 0, "model_pattern"]),
    ({"model_pattern": "gpt-*\u200b"}, ["model_standards", 0, "model_pattern"]),
    ({"model_pattern": "gpt-*\n"}, ["model_standards", 0, "model_pattern"]),
    ({"effort": "nonsense"}, ["model_standards", 0, "effort"]),
    ({"unknown": True}, ["model_standards", 0]),
    (None, ["model_standards"]),
])
def test_invalid_rules_have_field_errors(loader: SuiteLoader, patch: dict | None, path: list) -> None:
    data = json.loads(loader.export_template("json")[2])
    rule = {"model_pattern": "gpt-*", "label": "test"}
    data["model_standards"] = [rule] * 33 if patch is None else [{**rule, **patch}]
    with pytest.raises(SuiteValidationError) as exc:
        loader.import_suite_bytes("invalid.json", json.dumps(data).encode())
    assert exc.value.field_errors[0]["path"] == path
    assert exc.value.field_errors[0]["message"]


def test_import_normalizes_effort(loader: SuiteLoader) -> None:
    data = json.loads(loader.export_template("json")[2])
    data["model_standards"][0]["effort"] = "HiGh"
    suite = loader.import_suite_bytes("mixed.json", json.dumps(data).encode())
    assert suite.model_standards[0].effort == "high"


def test_standards_api(tmp_path: Path, loader: SuiteLoader) -> None:
    data = json.loads(loader.export_template("json")[2])
    data["model_standards"] = [{"model_pattern": "o3*", "effort": "high", "label": "Suite threshold"}]
    with TestClient(create_app(data_dir=tmp_path / "app")) as client:
        listing = client.get("/api/standards")
        assert listing.status_code == 200
        body = listing.json()
        assert body["resolved"] is None
        assert len(body["builtin"]) == len(BUILTIN_MODEL_STANDARDS)
        assert {row["rule"]["effort"] for row in body["builtin"]} == set(_EFFORTS)

        response = client.post("/api/suites/import", files={
            "file": ("example.json", json.dumps(data), "application/json"),
        })
        assert response.status_code == 201
        params = {"model": "openai/o3", "reasoning_effort": "high", "agent_id": "codex"}
        builtin = client.get("/api/standards", params=params).json()["resolved"]
        assert (builtin["source"], builtin["vendor_family"]) == ("builtin", "openai_flagship")
        resolved = client.get("/api/standards", params={**params, "suite_id": data["id"]}).json()["resolved"]
        assert (resolved["source"], resolved["label"]) == ("suite", "Suite threshold")
        manual = client.get("/api/standards", params={**params, "profile_id": "fast_lightweight"}).json()["resolved"]
        assert manual["source"] == "profile" and manual["correctness_pass"] == 65
        assert client.get("/api/standards", params={**params, "suite_id": "missing"}).status_code == 404
        assert client.get("/api/standards", params={"agent_id": "unknown"}).status_code == 422
        assert isinstance(client.get("/api/profiles").json(), list)


@pytest.mark.parametrize(("model", "effort", "profile"), [
    *((f"gemini-4-{family}-{effort}", effort, "fast_lightweight" if effort == "low" else "flagship_reasoning")
      for family in ("carbon", "neon") for effort in _EFFORTS[:-1]),
    ("gemini-4-hydrogen-low", "low", "fast_lightweight"),
    ("gemini-4-hydrogen-medium", "medium", "fast_lightweight"),
    ("gemini-4-hydrogen-high", "high", "flagship_reasoning"),
    ("gpt-6.1-terra-medium", "medium", "balanced_coding"),
    ("claude-opus-5-5-high", "high", "flagship_reasoning"),
    ("claude-sonnet-5-5-low", "low", "fast_lightweight"),
    ("google/GEMINI_4_CARBON_XHIGH", "xhigh", "flagship_reasoning"),
])
def test_reasoning_effort_inferred_from_model(model: str, effort: str, profile: str) -> None:
    assert infer_effort_from_slug(model) == effort
    assert resolve_model_profile("auto", "gemini_cli", model, None).id == profile
    assert resolve_model_profile("auto", "gemini_cli", model, "  ").id == profile
    assert resolve_model_standard("auto", "gemini_cli", model, None)[1].matched_effort == effort


@pytest.mark.parametrize(("explicit", "matched"), [(" medium ", "medium"), ("HIGH", "high"),
                                                   ("minimal", "low"), ("none", "low")])
def test_explicit_effort_overrides_model_slug(explicit: str, matched: str) -> None:
    _, rule = resolve_model_standard("auto", "gemini_cli", "gemini-4-carbon-xhigh", explicit)
    assert rule.matched_effort == matched
    assert resolve_model_profile("auto", "gemini_cli", "gemini-4-carbon-xhigh", " low ").id == "fast_lightweight"
    assert resolve_model_profile("auto", "codex", "gpt-6.1-terra-xhigh", " medium ").id == "balanced_coding"


def test_codex_max_slug_defaults_to_medium() -> None:
    model = "gpt-5.1-codex-max"
    assert infer_effort_from_slug(model) is None
    assert infer_effort_from_slug("-high") is None
    _, rule = resolve_model_standard("auto", "codex", model, None)
    assert (rule.vendor_family, rule.matched_effort) == ("openai_flagship", "medium")


@pytest.mark.parametrize(("model", "effort", "source"), [
    ("gemini-4-carbon-xhigh", "xhigh", "suite"), ("gemini-4-neon-high", "high", "suite"),
    ("gemini-4-carbon-low", "low", "builtin"),
])
def test_frontier_gemini_models_match_suite_rule(loader: SuiteLoader, model: str, effort: str, source: str) -> None:
    _, standard = resolve_model_standard("auto", "gemini_cli", model, None, loader.get_suite("frontier"))
    assert (standard.source, standard.matched_effort) == (source, effort)
    assert standard.label == (f"Frontier · Gemini Pro ({effort})" if source == "suite" else "Gemini Pro (low)")
