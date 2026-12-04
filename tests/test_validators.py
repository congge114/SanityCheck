from __future__ import annotations

import struct
import sys
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from pydantic import TypeAdapter

from core.models import FixtureFile, ValidatorSpec
from probe import validators
from probe.captcha_gen import ALPHABET, generate_captcha_png, write_captcha_png
from probe.codex_runner import SandboxContext, safe_resolve_under_sandbox
from probe.validators import ValidationContext, evaluate_case_validators

pytestmark = pytest.mark.asyncio
_spec = TypeAdapter(ValidatorSpec)


def spec(kind: str, *, required: bool = True, weight: float = 1, **config: Any) -> ValidatorSpec:
    return _spec.validate_python({
        "type": kind, "id": kind, "required": required, "weight": weight, "config": config,
    })


def context(sandbox: SandboxContext, message: str = "") -> ValidationContext:
    return ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, "")


@pytest.mark.parametrize(("length", "noise"), [(4, 3), (5, 0), (8, 8)])
async def test_captcha_png_format_and_size(tmp_path: Path, length: int, noise: int) -> None:
    answer, png = generate_captcha_png(length, noise)
    assert len(answer) == length and set(answer) <= set(ALPHABET)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) < 3000
    assert struct.unpack_from(">IIBBBBB", png, 16) == (160, 64, 8, 2, 0, 0, 0)
    offset = 8
    chunks = {}
    while offset < len(png):
        size, name = struct.unpack_from(">I4s", png, offset)
        contents = png[offset + 8:offset + 8 + size]
        checksum, = struct.unpack_from(">I", png, offset + 8 + size)
        assert checksum == zlib.crc32(name + contents)
        chunks[name] = contents
        offset += 12 + size
    assert list(chunks) == [b"IHDR", b"IDAT", b"IEND"]
    assert len(zlib.decompress(chunks[b"IDAT"])) == 64 * (1 + 3 * 160)
    path = tmp_path / "captcha.png"
    assert len(write_captcha_png(path, length, noise)) == length
    assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize(("message", "expected", "sensitive", "actual", "matched"), [
    ("AB27", "AB27", True, "AB27", True),
    ("\n\x60\x60\x60text\n「ab27。」\n\x60\x60\x60\n", "AB27", False, "ab27", True),
    ("ab27", "AB27", True, "ab27", False),
    ("AB-27", "AB27", False, "AB-27", False),
    ("Code: AB27", "AB27", False, "Code: AB27", False),
    ("AB27", None, False, "AB27", False),
])
async def test_vision_captcha_local_comparison(
    message: str, expected: str | None, sensitive: bool, actual: str, matched: bool,
) -> None:
    async with SandboxContext() as sandbox:
        ctx = context(sandbox, message)
        if expected is not None:
            ctx.dynamic_secrets["vision_captcha"] = expected
        score, passed, (validation,) = await evaluate_case_validators(
            [spec("vision_captcha", case_sensitive=sensitive)], ctx,
        )
    assert passed is matched and score == (100.0 if matched else 0.0)
    assert validation.details == {"expected": expected, "actual": actual, "matched": matched}


async def test_frozen_unit_python_uses_augmented_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled_app = tmp_path / "SanityCheck"
    external_python = tmp_path / "bin" / "python"
    path = str(external_python.parent)
    lookups = []

    def which(name: str, *, path: str) -> str:
        lookups.append((name, path))
        return str(bundled_app if name == "python3" else external_python)

    monkeypatch.setattr(sys, "executable", str(bundled_app))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(validators, "build_augmented_env", lambda: {"PATH": path})
    monkeypatch.setattr(validators.shutil, "which", which)
    assert validators._resolve_unit_python() == external_python
    assert lookups == [("python3", path), ("python", path)]


async def test_frozen_windows_profile_rejects_interpreter_without_lib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    python = tmp_path / "python.exe"
    python.touch()
    with pytest.raises(FileNotFoundError, match="Python Lib directory"):
        validators._stage_windows_python(tmp_path / "runtime", python)


@pytest.mark.parametrize("windows", [False, True], ids=["linux-no-bwrap", "windows-profile-denied"])
async def test_unit_without_os_sandbox_runs_directly(
    monkeypatch: pytest.MonkeyPatch, windows: bool,
) -> None:
    profile_attempts = []

    @contextmanager
    def denied_profile(root: Path, python_exe: Path) -> Iterator[tuple[str, Path]]:
        profile_attempts.append((root, python_exe))
        raise PermissionError("AppContainer not available")
        yield

    monkeypatch.setattr(validators, "is_macos", lambda: False)
    monkeypatch.setattr(validators, "is_windows", lambda: windows)
    monkeypatch.setattr(validators.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.setattr(validators, "_windows_test_profile", denied_profile)
    monkeypatch.setenv("SANITYCHECK_PARENT_ONLY", "sentinel")
    async with SandboxContext() as sandbox:
        code = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "def test_direct():\n"
            "    assert sys.flags.isolated == 1\n"
            "    assert 'SANITYCHECK_PARENT_ONLY' not in os.environ\n"
            f"    assert Path.cwd() == Path({str(sandbox.sandbox_dir)!r})\n"
        )
        score, passed, results = await evaluate_case_validators(
            [spec("unit_test", test_code=code, timeout_sec=3)], context(sandbox),
        )
        assert (score, passed) == (100, True), results
        assert profile_attempts == ([(sandbox.sandbox_dir, Path(sys.executable))] if windows else [])
        assert not (sandbox.sandbox_dir / "_sanitycheck_test_runner.py").exists()


async def test_ast_accepts_fenced_python_and_top_level_symbols() -> None:
    code = "```python\nclass Cache:\n    def get(self):\n        return 1\n```"
    async with SandboxContext() as sandbox:
        score, passed, _ = await evaluate_case_validators(
            [spec("ast_check", required_symbols=["Cache", "Cache.get"], max_function_lines=2)],
            context(sandbox, code),
        )
        assert score == 100 and passed
        score, passed, results = await evaluate_case_validators(
            [spec("ast_check"), spec("format_check", forbid_markdown_fences=True)], context(sandbox, code),
        )
        assert score == 0 and not passed
        assert results[0].details["violations"][0]["rule"] == "syntax_error"


async def test_ast_reports_import_calls_decorators_and_syntax_lines() -> None:
    code = """import a.b
from functools import lru_cache as memo
import collections as co
@memo
def outer():
    global value
    def nested():
        nonlocal local
    local = 2
    try:
        with local:
            co.OrderedDict()
    except:
        return outer()
    return [eval(str(x)) for x in ({x: 2 for x in range(5)})]
async def work():
    pass
"""
    async with SandboxContext([FixtureFile(path="solution.py", content=code)]) as sandbox:
        _, _, [result] = await evaluate_case_validators([spec(
            "ast_check", target_file="solution.py", forbidden_imports=["a", "a.b", "functools.lru_cache"],
            forbidden_calls=["collections.OrderedDict", "functools.lru_cache", "eval"],
            forbidden_syntax=["Global", "Nonlocal", "BareExcept", "ListComp", "DictComp", "With",
                              "AsyncFunctionDef", "Recursion", "EvalExec"],
            required_symbols=["missing", "outer"], max_function_lines=2, max_ast_nodes=5,
        )], context(sandbox))
    violations = result.details["violations"]
    messages = {violation["message"]: violation["line"] for violation in violations}
    assert not result.passed and result.score == 0
    assert messages["Forbidden import: a.b"] == 1
    assert messages["Forbidden call or decorator: functools.lru_cache"] == 4
    assert messages["Forbidden call or decorator: collections.OrderedDict"] == 12
    assert messages["Forbidden syntax: Recursion"] == 14
    for rule in ("Global", "Nonlocal", "BareExcept", "ListComp", "DictComp", "With", "AsyncFunctionDef", "EvalExec"):
        assert messages[f"Forbidden syntax: {rule}"] >= 1
    assert {"required_symbol", "max_function_lines", "max_ast_nodes"} <= {
        violation["rule"] for violation in violations
    }


async def test_unit_reports_partial_credit_and_accepts_tests_from_file() -> None:
    fixtures = [FixtureFile(path="answer.py", content="value = 42\n"),
                FixtureFile(path="checks.py", content=(
                    "from answer import value\n"
                    "def test_pass():\n    assert value == 42\n"
                    "def test_fail():\n    raise AssertionError('expected failure')\n"
                ))]
    async with SandboxContext(fixtures) as sandbox:
        score, passed, [result] = await evaluate_case_validators(
            [spec("unit_test", test_file="checks.py", pass_threshold=0.5)], context(sandbox),
        )
        assert (score, passed) == (50, True)
        assert [(test["name"], test["status"]) for test in result.details["tests"]] == [
            ("test_fail", "FAIL"), ("test_pass", "PASS"),
        ]
        assert "expected failure" in result.details["tests"][0]["error"]
        assert not (sandbox.sandbox_dir / "_sanitycheck_test_runner.py").exists()


async def test_unit_timeout_strict_threshold_and_execution_limit() -> None:
    async with SandboxContext() as sandbox:
        started = perf_counter()
        score, passed, [result] = await evaluate_case_validators(
            [spec("unit_test", test_code="def test_hang():\n    while True: pass\n", timeout_sec=1)],
            context(sandbox),
        )
        assert perf_counter() - started < 4
        assert (score, passed, result.summary) == (0, False, "Unit tests timed out")
        assert not (sandbox.sandbox_dir / "_sanitycheck_test_runner.py").exists()

        score, passed, [result] = await evaluate_case_validators(
            [spec("unit_test", test_code="def test_slow():\n    import time\n    time.sleep(.04)\n",
                  execution_time_limit_ms=5)], context(sandbox),
        )
        assert (score, passed) == (0, False)
        assert "complexity" in result.summary

        score, passed, [result] = await evaluate_case_validators([spec(
            "unit_test", test_code="def test_a(): pass\ndef test_b(): assert False\n",
        )], context(sandbox))
        assert (score, passed, result.score) == (40, False, 50)


async def test_unit_os_sandbox_blocks_external_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if validators.is_windows():
        unit_command = validators._unit_command

        def require_appcontainer(
            python_exe: Path, root: Path, script: Path, test_target: str,
            appcontainer: tuple[str, Path] | None,
        ) -> list[str]:
            if appcontainer is None:
                pytest.skip("AppContainer is unavailable on this host")
            return unit_command(python_exe, root, script, test_target, appcontainer)

        monkeypatch.setattr(validators, "_unit_command", require_appcontainer)
    elif not validators.is_macos() and not validators.shutil.which("bwrap"):
        pytest.skip("bwrap is unavailable on this host")
    protected = tmp_path / "outside.txt"
    protected.write_text("preserve me", encoding="utf-8")
    nonexistent = tmp_path / "outside-new.txt"
    async with SandboxContext() as sandbox:
        code = (
            "import os\n"
            "from pathlib import Path\n"
            "def test_isolation():\n"
            f"    for target in ({str(protected)!r}, {str(nonexistent)!r}):\n"
            "        try:\n"
            "            Path(target).write_text('changed', encoding='utf-8')\n"
            "        except PermissionError:\n"
            "            continue\n"
            "        raise AssertionError('outside write succeeded')\n"
            "    try:\n"
            f"        os.link({str(protected)!r}, 'inside-link.txt')\n"
            "    except PermissionError:\n"
            "        pass\n"
            "    else:\n"
            "        raise AssertionError('outside file was hard linked')\n"
            "    Path('inside.txt').write_text('ok', encoding='utf-8')\n"
        )
        score, passed, results = await evaluate_case_validators([spec("unit_test", test_code=code)], context(sandbox))
        assert (score, passed) == (100, True), results
        assert (sandbox.sandbox_dir / "inside.txt").read_text(encoding="utf-8") == "ok"
    assert protected.read_text(encoding="utf-8") == "preserve me"
    assert not nonexistent.exists()


async def test_format_exact_json_regex_and_schema_errors() -> None:
    schema = {
        "type": "object", "required": ["count"], "additionalProperties": False,
        "properties": {"count": {"type": "integer", "minimum": 1}},
    }
    validator = spec(
        "format_check", exact_json=True, forbid_markdown_fences=True, json_schema=schema,
        must_match_regex=['"count"'], must_not_match_regex=["danger"], max_lines=1, max_chars=20,
    )
    async with SandboxContext() as sandbox:
        for text in ('{"count":1}', '{"count":99}'):
            assert (await evaluate_case_validators([validator], context(sandbox, text)))[:2] == (100, True)
        for text in ('explanation {"count":1}', '```json\n{"count":1}\n```', '{"count":NaN}'):
            assert (await evaluate_case_validators([validator], context(sandbox, text)))[:2] == (0, False)
        _, _, [result] = await evaluate_case_validators([validator], context(sandbox, '{"count":0}'))
        assert result.details["violations"][0]["path"] == "$.count"
        _, _, [result] = await evaluate_case_validators(
            [validator], context(sandbox, '{\n   "count": 123456789, "msg":"danger" }'),
        )
        assert {"regex", "max_chars", "max_lines"} <= {
            issue["rule"] for issue in result.details["violations"]
        }


async def test_sandbox_hashes_counts_and_content_assertions() -> None:
    fixtures = [FixtureFile(path="locked.txt", content="original"),
                FixtureFile(path="delete.txt", content="remove")]
    async with SandboxContext(fixtures) as sandbox:
        root = sandbox.sandbox_dir
        (root / "report.json").write_text('{"summary":{"status":"ok"},"items":[1]}', encoding="utf-8")
        (root / "delete.txt").unlink()
        (root / "_sanitycheck_generated").write_text("ignored", encoding="utf-8")
        (root / "__pycache__").mkdir()
        (root / "__pycache__/ignored").write_text("ignored", encoding="utf-8")
        config = {
            "files_must_exist": ["report.json"], "files_must_not_exist": ["delete.txt"],
            "files_must_be_unchanged": ["locked.txt"], "max_modified_files": 2,
            "file_content_assertions": [{
                "path": "report.json", "contains": ["items"], "not_contains": ["failure"],
                "regex_match": ['"status"'], "json_path_equals": {"summary.status": "ok", "items.0": 1},
            }],
        }
        assert (await evaluate_case_validators([spec("sandbox_state", **config)], context(sandbox)))[:2] == (100, True)
        (root / "locked.txt").write_text("changed", encoding="utf-8")
        config["file_content_assertions"][0]["json_path_equals"]["summary.status"] = "failed"
        _, _, [result] = await evaluate_case_validators([spec("sandbox_state", **config)], context(sandbox))
        assert {v["rule"] for v in result.details["violations"]} == {
            "files_must_be_unchanged", "max_modified_files", "json_path_equals",
        }


@pytest.mark.parametrize("path", ["../escape.py", "/etc/hosts", r"C:\temp\evil.py", "C:evil.py",
                                  r"nested\..\escape.py", r"\\host\share\a", "evil.py:stream", "NUL.txt"])
async def test_path_traversal_rejected(path: str) -> None:
    async with SandboxContext() as sandbox:
        with pytest.raises(ValueError, match="Unsafe sandbox path"):
            safe_resolve_under_sandbox(sandbox.sandbox_dir, path)
        _, passed, [result] = await evaluate_case_validators(
            [spec("format_check", target=path)], context(sandbox),
        )
        assert not passed and "Unsafe sandbox path" in result.summary


async def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    victim = tmp_path / "victim.py"
    victim.write_text("outside", encoding="utf-8")
    async with SandboxContext() as sandbox:
        path = sandbox.sandbox_dir / "linked.py"
        try:
            path.symlink_to(victim)
        except OSError as exc:
            pytest.skip(f"Symbolic link creation is unavailable: {exc}")
        with pytest.raises(ValueError, match="links are forbidden"):
            safe_resolve_under_sandbox(sandbox.sandbox_dir, path.name)


async def test_required_failure_caps_case_score() -> None:
    async with SandboxContext() as sandbox:
        always_pass = spec("format_check", required=False, weight=9, must_match_regex=["good"])
        fails = spec("format_check", must_match_regex=["missing"])
        assert (await evaluate_case_validators([always_pass, fails], context(sandbox, "good")))[:2] == (40, False)
        optional = fails.model_copy(update={"required": False})
        assert (await evaluate_case_validators([always_pass, optional], context(sandbox, "good")))[:2] == (90, True)
