from __future__ import annotations

import ctypes
import struct
import subprocess
import sys
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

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
    monkeypatch.setattr(validators, "is_macos", lambda: False)
    monkeypatch.setattr(validators.shutil, "which", which)
    assert validators._resolve_unit_python() == external_python
    assert lookups == [("python3", path), ("python", path)]


async def test_frozen_unit_python_skips_windows_app_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled_app = tmp_path / "SanityCheck.exe"
    windows_apps = tmp_path / "WindowsApps"
    real_dir = tmp_path / "Python312"
    windows_apps.mkdir()
    real_dir.mkdir()
    stub_py3 = windows_apps / "python3.exe"
    stub_py = windows_apps / "python.exe"
    real_py = real_dir / "python.exe"
    for item in (stub_py3, stub_py, real_py):
        item.write_bytes(b"")
    real_py.write_bytes(b"real-python")
    aliases = {stub_py3, stub_py}
    search_path = f"{windows_apps};{real_dir}"

    def which(name: str, *, path: str) -> str | None:
        for entry in path.split(";"):
            candidate = Path(entry) / f"{name}.exe"
            if candidate.is_file():
                return str(candidate)
        return None

    monkeypatch.setattr(sys, "executable", str(bundled_app))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(validators, "is_windows", lambda: True)
    monkeypatch.setattr(validators, "is_macos", lambda: False)
    monkeypatch.setattr(validators, "_is_windows_app_alias", lambda p: p in aliases)
    monkeypatch.setattr(validators, "_probe_python_version", lambda p: (3, 12) if p == real_py else None)
    monkeypatch.setattr(validators.shutil, "which", which)
    monkeypatch.setattr(validators, "build_augmented_env", lambda: {"PATH": search_path})
    monkeypatch.setattr(validators, "_resolve_windows_app_alias", lambda _: pytest.fail("should not probe alias"))
    assert validators._resolve_unit_python() == real_py

    monkeypatch.setattr(validators, "build_augmented_env", lambda: {"PATH": str(windows_apps)})
    monkeypatch.setattr(validators, "_resolve_windows_app_alias", lambda _: None)
    with pytest.raises(FileNotFoundError, match="No external Python interpreter"):
        validators._resolve_unit_python()

    monkeypatch.setattr(validators, "_resolve_windows_app_alias", lambda _: real_py)
    assert validators._resolve_unit_python() == real_py


async def test_frozen_windows_profile_rejects_interpreter_without_lib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    python = tmp_path / "python.exe"
    python.touch()
    with pytest.raises(FileNotFoundError, match="Python Lib directory"):
        validators._stage_windows_python(tmp_path / "runtime", python)


async def test_stage_windows_python_caches_runtime_by_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    source = tmp_path / "interpreter"
    source.mkdir()
    python = source / "python.exe"
    python.write_bytes(b"stand-in runtime")
    (source / "Lib").mkdir()
    (source / "Lib" / "module.py").write_text("ready = True", encoding="utf-8")
    (source / "Lib" / "site-packages").mkdir()
    (source / "DLLs").mkdir()
    (source / "DLLs" / "socket.pyd").touch()
    (source / "python312.dll").touch()
    icacls = Mock()
    monkeypatch.setattr(validators.subprocess, "run", icacls)
    cache = tmp_path / "windows_unit_runtime"
    copytree = Mock(wraps=validators.shutil.copytree)
    monkeypatch.setattr(validators.shutil, "copytree", copytree)

    first = validators._stage_windows_python(cache, python)
    assert first.parent.parent == cache
    assert (first.parent / ".ready").is_file()
    assert first.read_bytes() == python.read_bytes()
    assert (first.parent / "Lib" / "module.py").is_file()
    assert (first.parent / "DLLs" / "socket.pyd").is_file()
    assert (first.parent / "python312.dll").is_file()
    assert not (first.parent / "Lib" / "site-packages").exists()
    assert copytree.call_count == 2 and icacls.call_count == 3
    rights = [(command[2], command[3]) for (command,), _ in icacls.call_args_list]
    assert rights == [
        ("/grant:r", "*S-1-15-2-1:(OI)(CI)(RX)"),
        ("/deny", "*S-1-15-2-1:(OI)(CI)(WD,AD,WEA,WA,DE,DC,WDAC,WO)"),
        ("/setintegritylevel", "(OI)(CI)L"),
    ]
    assert validators._stage_windows_python(cache, python) == first
    assert copytree.call_count == 2 and icacls.call_count == 3

    python.write_bytes(b"updated")
    second = validators._stage_windows_python(cache, python)
    assert second != first and second.read_bytes() == b"updated"
    assert copytree.call_count == 4 and icacls.call_count == 6
    assert set(cache.iterdir()) == {first.parent, second.parent}


async def test_failed_windows_runtime_acl_is_not_published_or_run_unisolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    source = tmp_path / "interpreter"
    source.mkdir()
    python = source / "python.exe"
    python.touch()
    (source / "Lib").mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setattr(validators, "_grant_windows_runtime_access", Mock(side_effect=PermissionError))
    with pytest.raises(validators._WindowsRuntimeCacheError):
        validators._stage_windows_python(cache, python)
    assert list(cache.iterdir()) == []

    @contextmanager
    def denied_cache(root: Path, python_exe: Path) -> Iterator[tuple[str, Path]]:
        validators._stage_windows_python(cache, python)
        yield ("unexpected", python)

    monkeypatch.setattr(validators, "is_windows", lambda: True)
    monkeypatch.setattr(validators, "_resolve_unit_python", lambda: python)
    monkeypatch.setattr(validators, "_windows_test_profile", denied_cache)
    run = AsyncMock()
    monkeypatch.setattr(validators.UnitTestValidator, "_run", run)
    async with SandboxContext() as sandbox:
        _, passed, (result,) = await evaluate_case_validators(
            [spec("unit_test", test_code="def test_never_runs(): pass")], context(sandbox),
        )
    assert not passed and "read-only Windows unit runtime cache failed" in result.summary
    run.assert_not_awaited()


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
        assert not list(sandbox.sandbox_dir.glob("_sanitycheck_test_runner*.py"))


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
        assert not list(sandbox.sandbox_dir.glob("_sanitycheck_test_runner*.py"))


async def test_unit_timeout_strict_threshold_and_execution_limit() -> None:
    async with SandboxContext() as sandbox:
        started = perf_counter()
        score, passed, [result] = await evaluate_case_validators(
            [spec("unit_test", test_code="def test_hang():\n    while True: pass\n", timeout_sec=1)],
            context(sandbox),
        )
        assert perf_counter() - started < 4
        assert (score, passed, result.summary) == (0, False, "Unit tests timed out")
        assert not list(sandbox.sandbox_dir.glob("_sanitycheck_test_runner*.py"))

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


@pytest.fixture
def windows_launcher_env() -> dict[str, str]:
    return {
        "Path": r"C:\Windows\System32", "SYSTEMROOT": r"C:\Windows", "WINDIR": r"C:\Windows",
        "SYSTEMDRIVE": "C:", "COMSPEC": r"C:\Windows\System32\cmd.exe", "OS": "Windows_NT",
        "PATHEXT": ".EXE;.CMD", "PROCESSOR_ARCHITECTURE": "AMD64", "NUMBER_OF_PROCESSORS": "8",
        "PROGRAMDATA": r"C:\ProgramData", "USERPROFILE": r"C:\Users\host",
        "LocalAppData": r"C:\Users\host\AppData\Local", "APPDATA": r"C:\Users\host\AppData\Roaming",
        "TEMP": r"C:\Users\host\temp", "TMP": r"C:\Users\host\tmp", "HOME": r"C:\Users\host",
        "OPENAI_API_KEY": "private-openai", "ANTHROPIC_API_KEY": "private-anthropic",
        "GEMINI_API_KEY": "private-gemini", "CODEX_HOME": r"C:\Users\host\.codex",
    }


@pytest.mark.parametrize("appcontainer", [True, False])
async def test_windows_unit_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_launcher_env: dict[str, str], appcontainer: bool,
) -> None:
    process = SimpleNamespace(
        returncode=0, communicate=AsyncMock(return_value=(
            b'SANITYCHECK_TEST_REPORT:{"tests":[],"duration_ms":0}', b"",
        )),
    )
    launch = AsyncMock(return_value=process)
    monkeypatch.setattr(validators, "is_windows", lambda: True)
    monkeypatch.setattr(validators, "build_augmented_env", lambda: windows_launcher_env)
    monkeypatch.setattr(validators.asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(validators, "child_job", Mock())
    monkeypatch.setattr(validators, "finish_child", AsyncMock())
    profile = ("test-profile", Path(sys.executable)) if appcontainer else None
    command = validators._unit_command(Path(sys.executable), tmp_path, tmp_path / "runner.py", "-", profile)
    code = "def test_example(): pass"
    validator = validators.UnitTestValidator(spec("unit_test", test_code=code))
    await validator._run(ValidationContext(tmp_path, {}, "", ""), command, use_appcontainer=appcontainer)

    launch.assert_awaited_once()
    env = launch.call_args.kwargs["env"]
    assert env["SYSTEMROOT"] == windows_launcher_env["SYSTEMROOT"]
    assert not {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "CODEX_HOME"} & env.keys()
    if appcontainer:
        assert validators._WINDOWS_LAUNCHER in launch.call_args.args
        assert env == {key.upper(): value for key, value in windows_launcher_env.items()
                       if key not in {"HOME", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "CODEX_HOME"}}
        process.communicate.assert_awaited_once_with(b"\x01" + code.encode("utf-8"))
    else:
        for key in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "TEMP", "TMP", "TMPDIR", "PYTHONPATH"):
            assert env[key] == str(tmp_path.resolve())
        assert "PROGRAMDATA" not in env and "PATHEXT" not in env
        process.communicate.assert_awaited_once_with(code.encode("utf-8"))


@pytest.mark.parametrize("local_appdata", [None, r"C:\Users\host\AppData\Local\Packages\container"])
async def test_appcontainer_create_process_uses_sandboxed_utf16_environment(
    windows_launcher_env: dict[str, str], local_appdata: str | None,
) -> None:
    cwd = "C:\\沙盒\\测试😀"
    expected = {
        "PATH": windows_launcher_env["Path"],
        **{key: windows_launcher_env[key] for key in (
            "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "PATHEXT",
            "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
        )},
        **dict.fromkeys(("PYTHONPATH", "HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "APPDATA"), cwd),
        "LOCALAPPDATA": local_appdata or cwd,
        "PYTHONUTF8": "1",
    }
    expected_block = ("\0".join(f"{key}={value}" for key, value in sorted(expected.items())) + "\0\0").encode("utf-16-le")

    def create_process(application, command, _, __, inherit, flags, environment, directory, *args):
        assert application == r"C:\sandbox\python.exe" and inherit and directory == cwd
        assert flags == 0x00080408
        assert environment.value is not None
        actual = ctypes.string_at(environment, len(expected_block)).decode("utf-16-le")
        assert actual.endswith("\0\0") and not actual.endswith("\0\0\0")
        pairs = [entry.split("=", 1) for entry in actual[:-2].split("\0")]
        keys = [key for key, _ in pairs]
        assert keys == sorted(keys, key=str.upper)
        assert dict(pairs) == expected
        return True

    create = Mock(side_effect=create_process)
    checked = Mock()
    namespace = {
        "c": ctypes, "ptr": ctypes.c_void_p, "subprocess": subprocess,
        "os": SimpleNamespace(environ=windows_launcher_env), "kernel": SimpleNamespace(CreateProcessW=create),
        "checked": checked,
    }
    assert validators._WINDOWS_CHILD_ENVIRONMENT in validators._WINDOWS_LAUNCHER
    assert "(0x2000e, child_policy)" in validators._WINDOWS_LAUNCHER
    assert "sys.exit(c.c_long(code.value).value)" in validators._WINDOWS_LAUNCHER
    exec(validators._WINDOWS_CHILD_ENVIRONMENT, namespace)
    namespace["_create_appcontainer_process"](
        [r"C:\sandbox\python.exe", "-I"], cwd, local_appdata, ctypes.c_int(), ctypes.c_int(),
    )
    create.assert_called_once()
    checked.assert_called_once_with(True)


@pytest.mark.parametrize("outcome", ["success", "failed", "missing"])
async def test_appcontainer_local_appdata_is_read_and_released(outcome: str) -> None:
    sid = "S-1-15-2-123"
    folder = r"C:\Users\host\AppData\Local\Packages\container"
    path_buffer = ctypes.create_unicode_buffer(folder)

    def lookup(sid_text, output):
        assert sid_text == sid
        path_pointer = ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))
        path_pointer[0] = ctypes.addressof(path_buffer)
        return 0 if outcome == "success" else -1

    release = Mock()
    ole32 = Mock(return_value=SimpleNamespace(CoTaskMemFree=release))
    namespace = {
        "c": SimpleNamespace(WinDLL=ole32, POINTER=ctypes.POINTER, c_long=ctypes.c_long,
                             cast=ctypes.cast, byref=ctypes.byref),
        "w": wintypes, "ptr": ctypes.c_void_p,
        "userenv": SimpleNamespace() if outcome == "missing" else SimpleNamespace(GetAppContainerFolderPath=Mock(side_effect=lookup)),
    }
    exec(validators._WINDOWS_CHILD_ENVIRONMENT, namespace)
    assert namespace["_appcontainer_local_appdata"](sid) == (folder if outcome == "success" else None)
    if outcome == "missing":
        ole32.assert_not_called()
        release.assert_not_called()
    else:
        ole32.assert_called_once_with("ole32")
        release.assert_called_once()
        assert release.call_args.args[0].value == ctypes.addressof(path_buffer)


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


async def test_unit_run_reports_ntstatus_hex_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = SimpleNamespace(
        returncode=0xC0000142,
        communicate=AsyncMock(return_value=(b"out detail\n", b"err detail\n")),
    )
    monkeypatch.setattr(validators.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(validators, "child_job", Mock())
    monkeypatch.setattr(validators, "finish_child", AsyncMock())
    validator = validators.UnitTestValidator(spec("unit_test", test_code="def test_x(): pass"))
    output = await validator._run(ValidationContext(tmp_path, {}, "", ""), [sys.executable], use_appcontainer=False)
    assert output is not None
    assert output["load_error"] == "Unit test process exited with code 3221225794 (0xc0000142): err detail\nout detail"


async def test_unit_windows_appcontainer_blocks_child_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not validators.is_windows():
        pytest.skip("Windows AppContainer check only")
    unit_command = validators._unit_command

    def require_appcontainer(
        python_exe: Path, root: Path, script: Path, test_target: str,
        appcontainer: tuple[str, Path] | None,
    ) -> list[str]:
        if appcontainer is None:
            pytest.skip("AppContainer is unavailable on this host")
        return unit_command(python_exe, root, script, test_target, appcontainer)

    monkeypatch.setattr(validators, "_unit_command", require_appcontainer)
    async with SandboxContext() as sandbox:
        code = (
            "import subprocess, sys\n"
            "def test_no_descendants():\n"
            "    try:\n"
            "        subprocess.run([sys.executable, '-c', 'pass'], check=True)\n"
            "    except OSError as exc:\n"
            "        assert exc.winerror == 367, exc\n"
            "        return\n"
            "    raise AssertionError('child process spawn succeeded inside AppContainer')\n"
        )
        score, passed, results = await evaluate_case_validators([spec("unit_test", test_code=code)], context(sandbox))
        assert (score, passed) == (100, True), results


async def test_unit_windows_appcontainer_supports_temporary_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not validators.is_windows():
        pytest.skip("Windows AppContainer check only")
    unit_command = validators._unit_command

    def require_appcontainer(
        python_exe: Path, root: Path, script: Path, test_target: str,
        appcontainer: tuple[str, Path] | None,
    ) -> list[str]:
        if appcontainer is None:
            pytest.skip("AppContainer is unavailable on this host")
        return unit_command(python_exe, root, script, test_target, appcontainer)

    monkeypatch.setattr(validators, "_unit_command", require_appcontainer)
    async with SandboxContext() as sandbox:
        code = (
            "import os, tempfile\n"
            "from pathlib import Path\n"
            "def test_tempdir_and_named_tempfile():\n"
            "    with tempfile.TemporaryDirectory() as tmp:\n"
            "        nested = Path(tmp) / 'sub' / 'out.txt'\n"
            "        nested.parent.mkdir(parents=True, exist_ok=True)\n"
            "        nested.write_text('ok', encoding='utf-8')\n"
            "        assert nested.read_text(encoding='utf-8') == 'ok'\n"
            "    assert not os.path.exists(tmp)\n"
            "    with tempfile.NamedTemporaryFile('w+', encoding='utf-8', delete=True) as fh:\n"
            "        fh.write('hi')\n"
            "        fh.seek(0)\n"
            "        assert fh.read() == 'hi'\n"
        )
        score, passed, results = await evaluate_case_validators(
            [spec("unit_test", test_code=code, timeout_sec=10)], context(sandbox),
        )
        assert (score, passed) == (100, True), results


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


async def test_frozen_unit_python_skips_macos_python39(tmp_path, monkeypatch) -> None:
    system, framework = tmp_path / "system", tmp_path / "framework"
    system.mkdir()
    framework.mkdir()
    versions = {system / "python3": (3, 9), framework / "python3": (3, 12)}
    monkeypatch.setattr(sys, "executable", str(tmp_path / "SanityCheck"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(validators, "is_macos", lambda: True)
    monkeypatch.setattr(validators, "is_windows", lambda: False)
    monkeypatch.setattr(validators, "build_augmented_env", lambda: {"PATH": str(system)})
    monkeypatch.setattr(validators, "_macos_python_directories", lambda: [framework])
    monkeypatch.setattr(validators.shutil, "which", lambda name, path: (
        str(candidate) if (candidate := Path(path) / name) in versions else None
    ))
    monkeypatch.setattr(validators, "_probe_python_version", versions.get)
    assert validators._resolve_unit_python() == framework / "python3"


async def test_required_json_leaf_partial_credit_is_strict() -> None:
    schema = {"type": "object", "properties": {
        "balances": {"type": "object", "properties": {
            name: {"const": value} for name, value in zip("ABCD", (1, 2, 3, 4))
        }},
        "total_fees": {"const": 1},
    }}
    checker = spec("format_check", exact_json=True, forbid_markdown_fences=True, json_schema=schema)
    async with SandboxContext() as sandbox:
        score, passed, (result,) = await evaluate_case_validators(
            [checker], context(sandbox, '{"balances":{"A":1,"B":2,"C":3,"D":4},"total_fees":true}'),
        )
        assert (score, passed, result.score) == (64.0, False, 80.0)
        _, _, (result,) = await evaluate_case_validators(
            [checker], context(sandbox, '\x60\x60\x60json\n{}\n\x60\x60\x60'),
        )
        assert result.score == 0

        strict_schema = {**schema, "additionalProperties": False}
        strict_checker = spec("format_check", exact_json=True, forbid_markdown_fences=True, json_schema=strict_schema)
        score, passed, (result,) = await evaluate_case_validators(
            [strict_checker], context(sandbox, '{"balances":{"A":1,"B":2,"C":3,"D":4},"total_fees":1,"extra":9}'),
        )
        assert not passed and 0 < result.score < 100 and score < 100


async def test_required_unit_partial_credit_and_optional_completion_receipt() -> None:
    async with SandboxContext() as sandbox:
        unit = spec("unit_test", test_code="\n".join(
            f"def test_{i}(): assert {i} < 4" for i in range(5)
        ))
        score, passed, (result,) = await evaluate_case_validators([unit], context(sandbox))
        assert (score, passed, result.score) == (64.0, False, 80.0)

        unit = spec("unit_test", test_code="def test_pass(): pass")
        ast = spec("ast_check", target_file="solution.py", required_symbols=["answer"])
        (sandbox.sandbox_dir / "solution.py").write_text("def answer(): return 1\n", encoding="utf-8")
        ack = spec("format_check", required=False, weight=0.2, forbid_markdown_fences=True)
        score, passed, results = await evaluate_case_validators(
            [unit, ast, ack], context(sandbox, '\x60\x60\x60json\n{}\n\x60\x60\x60'),
        )
        assert passed and score >= 90 and not results[-1].passed


async def test_unit_test_validator_offloads_resolve_unit_python_to_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading
    import time

    loop_thread_id = threading.get_ident()
    resolver_thread_ids: list[int] = []
    entered = threading.Event()
    release = threading.Event()
    real_python = Path(sys.executable)

    def slow_resolver() -> Path:
        resolver_thread_ids.append(threading.get_ident())
        entered.set()
        release.wait(timeout=5)
        return real_python

    monkeypatch.setattr(validators, "_resolve_unit_python", slow_resolver)

    async with SandboxContext() as sandbox:
        unit = spec("unit_test", test_code="def test_ok(): assert 1 + 1 == 2")
        eval_task = asyncio.create_task(evaluate_case_validators([unit], context(sandbox)))
        # Wait on the event loop while slow_resolver blocks in the worker thread.
        loop_ticks = 0
        deadline = perf_counter() + 5.0
        while not entered.is_set() and perf_counter() < deadline:
            loop_ticks += 1
            await asyncio.sleep(0.01)
        assert entered.is_set()
        # Event loop remains responsive while resolver is blocked.
        await asyncio.sleep(0.01)
        loop_ticks += 1
        release.set()
        score, passed, (result,) = await eval_task
        assert passed and score == 100.0 and result.passed
        assert loop_ticks >= 1
        assert len(resolver_thread_ids) == 1
        assert resolver_thread_ids[0] != loop_thread_id


async def test_adversarial_parallel_unit_resolution(tmp_path, monkeypatch):
    import asyncio
    import threading

    ctx = ValidationContext(tmp_path, {}, "", "")
    unit = validators.UnitTestValidator(spec("unit_test", test_code="def test_ok(): pass"))
    entered = threading.Event()
    release = threading.Event()

    def blocked():
        entered.set()
        release.wait(5)
        return Path(sys.executable)

    monkeypatch.setattr(validators, "_resolve_unit_python", blocked)
    task = asyncio.create_task(unit.evaluate(ctx))
    while not entered.is_set():
        await asyncio.sleep(.001)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(validators, "_resolve_unit_python", Mock(side_effect=FileNotFoundError("missing")))
    with pytest.raises(FileNotFoundError, match="missing"):
        await unit.evaluate(ctx)

    async def run(*args, **kwargs):
        await asyncio.sleep(.03)
        return {"tests": [{"status": "PASS"}], "duration_ms": 1}

    monkeypatch.setattr(unit, "_run", run)
    monkeypatch.setattr(validators, "_resolve_unit_python", lambda: Path(sys.executable))
    monkeypatch.setattr(validators, "is_windows", lambda: False)
    results = await asyncio.gather(*(unit.evaluate(ctx) for _ in range(16)), return_exceptions=True)
    assert all(getattr(result, "passed", False) for result in results), results
    assert not list(tmp_path.iterdir())
