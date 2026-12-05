from __future__ import annotations

import json
import stat
from pathlib import Path
from types import SimpleNamespace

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


@pytest.mark.parametrize("location", ["relative", "absolute", "tilde"])
def test_custom_catalog_without_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str) -> None:
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    filename = "cc-switch-model-catalog.json"
    path = (home if location == "relative" else tmp_path) / filename
    setting = {"relative": filename, "absolute": str(path), "tilde": f"~/{filename}"}[location]
    (home / "config.toml").write_text(
        'model = "claude-opus-5-5"\nmodel_provider = "litellm"\n'
        f'model_catalog_json = {json.dumps(setting, ensure_ascii=False)}\n',
        encoding="utf-8",
    )
    entries = [
        {"id": "deepseek-r1", "name": "DeepSeek R1", "priority": 1},
        {"slug": "claude-sonnet-4-6", "display_name": "Sonnet", "priority": 2},
        {"id": "claude-opus-5-5", "name": "Opus", "visibility": "hide", "priority": 3,
         "default_reasoning_level": "high", "supported_reasoning_levels": [{"effort": "low"}, "high", "low"],
         "api_key": "catalog-secret", "base_url": "https://private.example.test", "headers": {"token": "private-token"}},
    ]
    path.write_text(json.dumps(entries if location == "relative" else {"models": entries}), encoding="utf-8")

    result = discover_codex_models()
    assert result.source_available and result.model_provider == "litellm"
    assert [item.slug for item in result.models] == ["claude-opus-5-5", "deepseek-r1", "claude-sonnet-4-6"]
    opus = result.models[0]
    assert opus.is_current and opus.display_name == "Opus"
    assert opus.default_reasoning_level == "high" and opus.supported_reasoning_levels == ["low", "high"]
    body = result.model_dump_json()
    assert all(secret not in body for secret in ("catalog-secret", "private.example.test", "private-token"))


def test_custom_catalog_takes_precedence_over_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('model_catalog_json = "custom.json"', encoding="utf-8")
    (tmp_path / "custom.json").write_text(json.dumps([
        {"id": "shared", "name": "Custom name", "priority": 1},
        {"id": "hidden", "visibility": "hide"},
    ]), encoding="utf-8")
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "shared", "display_name": "Cache name", "priority": 0},
        {"slug": "hidden"}, {"slug": "cache-only", "priority": 1},
    ]}), encoding="utf-8")
    result = discover_codex_models()
    assert result.source_available
    assert [(item.slug, item.display_name) for item in result.models] == [
        ("shared", "Custom name"), ("cache-only", "cache-only"),
    ]


@pytest.mark.parametrize("invalid_source", ["symlink", "hardlink", "oversize", "malformed", "auth.json"])
def test_invalid_custom_catalog_falls_back_to_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid_source: str,
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    catalog = tmp_path / ("auth.json" if invalid_source == "auth.json" else "custom.json")
    (tmp_path / "config.toml").write_text(
        f'model_catalog_json = "{catalog.name}"\nmodel_provider = "https://private.example.test"', encoding="utf-8",
    )
    untrusted = b'[{"id": "private-model"}]'
    if invalid_source in {"symlink", "hardlink"}:
        target = tmp_path / "target.json"
        target.write_bytes(untrusted)
        try:
            if invalid_source == "symlink":
                catalog.symlink_to(target)
            else:
                catalog.hardlink_to(target)
        except (NotImplementedError, OSError):
            pytest.skip(f"{invalid_source} creation unavailable on this filesystem")
    elif invalid_source == "oversize":
        catalog.write_bytes(untrusted.ljust(2 * 1024 * 1024 + 1))
    elif invalid_source == "malformed":
        catalog.write_bytes(b"[{")
    else:
        catalog.write_bytes(untrusted)

    result = discover_codex_models()
    assert not result.source_available and result.models == [] and result.model_provider is None
    (tmp_path / "models_cache.json").write_text('{"models": [{"slug": "cache-only"}]}', encoding="utf-8")
    result = discover_codex_models()
    assert result.source_available and [item.slug for item in result.models] == ["cache-only"]


def test_custom_catalog_rejects_windows_reparse_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    catalog = tmp_path / "custom.json"
    (tmp_path / "config.toml").write_text('model_catalog_json = "custom.json"', encoding="utf-8")
    catalog.write_text('[{"id": "reparse-model"}]', encoding="utf-8")
    original_lstat = Path.lstat

    def lstat(path: Path):
        if path == catalog:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=0x400)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    result = discover_codex_models()
    assert not result.source_available and result.models == []


@pytest.mark.parametrize("thread_id", [None, "test-thread"])
def test_runner_passes_model_and_reasoning_on_exec_and_resume(tmp_path: Path, thread_id: str | None) -> None:
    flags = frozenset({
        "--cd", "--sandbox", "--skip-git-repo-check", "--json", "--model", "--ignore-user-config", "--ignore-rules",
    })
    info = CodexCLIInfo(supported_flags=flags, resume_flags=flags)
    args = CodexRunner()._arguments(
        info, tmp_path, "workspace-write", "provider/codex:model-1", thread_id, "xhigh",
    )
    assert args[-1] == "-"
    assert "--ignore-user-config" not in args and "--ignore-rules" in args
    overrides = {value for flag, value in zip(args, args[1:]) if flag == "-c"}
    assert {
        "approval_policy='never'", "sandbox_workspace_write.writable_roots=[]",
        "sandbox_workspace_write.network_access=false", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
        "sandbox_workspace_write.exclude_slash_tmp=true",
    } <= overrides
    assert args[args.index("--model") + 1] == "provider/codex:model-1"
    assert args[args.index("model_reasoning_effort='xhigh'") - 1] == "-c"
    assert ("resume" in args) is (thread_id is not None)
    if thread_id is not None:
        assert args[args.index("resume") + 1] == thread_id
        assert "sandbox_mode='workspace-write'" in overrides
    else:
        assert args[args.index("--sandbox") + 1] == "workspace-write"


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
