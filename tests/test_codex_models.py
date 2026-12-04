from __future__ import annotations

import json
from pathlib import Path

import pytest

from probe.codex_models import discover_codex_models, read_codex_config
from probe.codex_runner import CodexCLIInfo, CodexRunner


def test_catalog_orders_models_and_preserves_hidden_selections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        'model = "codex-running"\nmodel_reasoning_effort = "high"\nmodel_provider = "custom"\n',
        encoding="utf-8",
    )
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "no-priority", "supported_reasoning_levels": ["medium", "xhigh", "medium"]},
        {"slug": "hidden", "visibility": "hide", "priority": 0},
        {"slug": "first", "display_name": "First model", "priority": 1, "default_reasoning_level": "medium",
         "supported_reasoning_levels": [{"effort": "low", "description": "Low"}, {"effort": "high"},
                                        {"effort": "low"}, {"description": "Missing level"}]},
        {"slug": "codex-running", "visibility": "hide", "priority": 99},
        {"slug": "tie", "priority": 1, "description": "Same priority"},
        {"slug": "configured", "visibility": "hide", "priority": 5},
        {"display_name": "Missing slug"},
        None,
    ]}), encoding="utf-8")

    config = read_codex_config()
    assert config is not None and config.model_provider == "custom"
    result = discover_codex_models("configured")
    assert result.source_available
    assert (result.current_model, result.current_reasoning_effort, result.configured_model) == (
        "codex-running", "high", "configured",
    )
    assert [option.slug for option in result.models] == ["codex-running", "first", "tie", "configured", "no-priority"]
    current, first, _, _, last = result.models
    assert current.is_current and current.display_name == "codex-running"
    assert first.supported_reasoning_levels == ["low", "high"]
    assert first.default_reasoning_level == "medium"
    assert last.supported_reasoning_levels == ["medium", "xhigh"]
    assert not any(option.is_current for option in result.models[1:])


def test_home_fallback_and_model_absent_from_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "config.toml").write_text('model = "local-model"\n', encoding="utf-8")
    (home / "models_cache.json").write_text('{"models":[{"slug":"catalog","priority":1}]}', encoding="utf-8")
    result = discover_codex_models("configured-model")
    assert result.source_available
    assert [model.slug for model in result.models] == ["local-model", "catalog", "configured-model"]
    assert result.models[0].display_name == "local-model" and result.models[0].is_current


@pytest.mark.parametrize(("config", "cache"), [
    (None, None), ("broken = [", '{"models":[{"slug":"ignored"}]}'),
    ('model = "detected"', '{"models":['), ('model = "detected"', '{"wrong_key": []}'),
    ('model = "detected"', None), (None, '{"models":[{"slug":"ignored"}]}'),
])
def test_missing_and_malformed_sources_fail_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str | None, cache: str | None,
) -> None:
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    if config is not None or cache is not None:
        home.mkdir()
    if config is not None:
        (home / "config.toml").write_text(config, encoding="utf-8")
    if cache is not None:
        (home / "models_cache.json").write_text(cache, encoding="utf-8")
    result = discover_codex_models("configured")
    assert not result.source_available and result.models == []
    assert result.configured_model == "configured"
    assert result.current_model == ("detected" if config == 'model = "detected"' else None)


def test_discovery_never_reads_auth_or_returns_provider_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        'model = "detected"\nmodel_provider = "custom"\n'
        '[model_providers.custom]\napi_key = "sk-secret"\n'
        'base_url = "https://secret.example.test"\ntoken = "provider-secret"\n',
        encoding="utf-8",
    )
    (tmp_path / "models_cache.json").write_text('{"models":[{"slug":"detected","api_key":"cache-secret"}]}', encoding="utf-8")
    (tmp_path / "auth.json").write_text('{"access_token":"auth-secret"}', encoding="utf-8")
    original = Path.read_text
    reads = []

    def read_text(path: Path, *args, **kwargs) -> str:
        reads.append(path.name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    body = discover_codex_models().model_dump_json()
    assert reads == ["config.toml", "models_cache.json"]
    assert all(secret not in body for secret in (
        "sk-secret", "secret.example.test", "provider-secret", "cache-secret", "auth-secret", "model_providers",
    ))


@pytest.mark.parametrize("thread_id", [None, "test-thread"])
def test_runner_passes_model_and_reasoning_on_exec_and_resume(tmp_path: Path, thread_id: str | None) -> None:
    flags = frozenset({"--cd", "--sandbox", "--skip-git-repo-check", "--json", "--model"})
    info = CodexCLIInfo(supported_flags=flags, resume_flags=flags)
    args = CodexRunner()._arguments(
        info, tmp_path, "workspace-write", "provider/codex:model-1", thread_id, "xhigh",
    )
    assert args[-1] == "-"
    assert args[args.index("--model") + 1] == "provider/codex:model-1"
    assert args[args.index("model_reasoning_effort='xhigh'") - 1] == "-c"
    assert ("resume" in args) is (thread_id is not None)
    if thread_id is not None:
        assert args[args.index("resume") + 1] == thread_id


@pytest.mark.parametrize(("model", "effort"), [
    ("--dangerously-bypass-approvals-and-sandbox", None),
    ("codex&echo", None),
    ("codex\n", None),
    ("codex", "high'"),
    ("codex", "a" * 33),
])
def test_runner_rejects_unsafe_arguments(tmp_path: Path, model: str, effort: str | None) -> None:
    with pytest.raises(ValueError, match="Invalid Codex"):
        CodexRunner()._arguments(CodexCLIInfo(), tmp_path, "read-only", model, None, effort)
