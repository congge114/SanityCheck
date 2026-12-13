from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from time import perf_counter
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from core.models import (
    LlmJudgeValidatorSpec, apply_required_cap, weighted_validator_score,
    AstValidatorSpec, FormatValidatorSpec, SandboxStateValidatorSpec,
    UnitTestValidatorSpec, ValidatorResult, ValidatorSpec, VisionCaptchaValidatorSpec,
)
from core.paths import get_data_dir
from core.platform import build_augmented_env, get_subprocess_creation_kwargs, is_macos, is_windows
from probe.codex_runner import (
    child_job, file_sha256, finish_child, safe_resolve_under_sandbox, sandbox_path_parts, snapshot_hashes,
)
from probe.llm_judge import JudgeUnavailable, LLMJudgeEvaluator

_UNIT_REPORT = "SANITYCHECK_TEST_REPORT:"
_FENCED_PYTHON = re.compile(r"\s*```(?:python|py)?[ \t]*\r?\n(.*?)\r?\n```[ \t]*\s*", re.DOTALL | re.IGNORECASE)
_UNIT_RUNTIME_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC")
_WINDOWS_RUNTIME_KEYS = _UNIT_RUNTIME_KEYS + (
    "OS", "PATHEXT", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
)
_WINDOWS_LAUNCHER_KEYS = _WINDOWS_RUNTIME_KEYS + (
    "PROGRAMDATA", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
)
_WINDOWS_RUNTIME_LOCK = Lock()


class _WindowsRuntimeCacheError(OSError):
    """An unsafe or unpublished runtime must not trigger an unsandboxed retry."""


@dataclass(slots=True)
class ValidationContext:
    sandbox_dir: Path
    initial_hashes: dict[str, str]
    agent_message: str
    raw_stdout: str
    dynamic_secrets: dict[str, str] = field(default_factory=dict, repr=False)
    judge_evaluator: LLMJudgeEvaluator | None = None
    judge_deadline: float | None = None


def _regular_file(ctx: ValidationContext, target: str) -> Path:
    path = safe_resolve_under_sandbox(ctx.sandbox_dir, target)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Expected a regular sandbox file: {target!r}")
    return path


def _read_file(ctx: ValidationContext, target: str) -> str:
    return _regular_file(ctx, target).read_text(encoding="utf-8")


def _json_load(text: str) -> Any:
    def invalid_constant(value: str) -> None:
        raise ValueError(f"Invalid JSON constant: {value}")

    return json.loads(text, parse_constant=invalid_constant)


class BaseValidator:
    def __init__(self, spec: ValidatorSpec) -> None:
        self.spec = spec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        raise NotImplementedError

    def result(
        self, passed: bool, summary: str, *, score: float | None = None, **details: Any
    ) -> ValidatorResult:
        return ValidatorResult(
            validator_id=self.spec.id, validator_type=self.spec.type, required=self.spec.required,
            weight=self.spec.weight, passed=passed, score=(100.0 if passed else 0.0) if score is None else score,
            summary=summary, details=details,
        )

    def checks_result(self, violations: list[dict[str, Any]], success: str) -> ValidatorResult:
        return self.result(
            not violations, violations[0]["message"] if violations else success, violations=violations,
        )


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _imported_names(
    node: ast.Import | ast.ImportFrom,
) -> list[tuple[str, str, str]]:
    if isinstance(node, ast.Import):
        return [
            (alias.name, alias.asname or alias.name.split(".")[0],
             alias.name if alias.asname else alias.name.split(".")[0])
            for alias in node.names
        ]
    return [
        ((f"{node.module}.{alias.name}" if node.module else alias.name),
         alias.asname or alias.name, f"{node.module}.{alias.name}" if node.module else alias.name)
        for alias in node.names
    ]


def _matches_name(name: str, rule: str) -> bool:
    return name == rule or name.startswith(f"{rule}.")


class _RecursionFinder(ast.NodeVisitor):
    def __init__(self) -> None:
        self.functions: list[str] = []
        self.calls: list[ast.Call] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.functions.append(node.name)
        try:
            for part in node.body:
                self.visit(part)
        finally:
            self.functions.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        if self.functions and isinstance(node.func, ast.Name) and node.func.id == self.functions[-1]:
            self.calls.append(node)
        self.generic_visit(node)


class AstCheckValidator(BaseValidator):
    spec: AstValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        return self.evaluate_source(ctx, allow_fence=True)

    def evaluate_source(self, ctx: ValidationContext, *, allow_fence: bool) -> ValidatorResult:
        config = self.spec.config
        source = ctx.agent_message if config.target_file == "__stdout__" else _read_file(ctx, config.target_file)
        if config.target_file == "__stdout__" and allow_fence:
            if fenced := _FENCED_PYTHON.fullmatch(source):
                source = fenced.group(1)
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError) as exc:
            return self.checks_result([
                {"rule": "syntax_error", "line": getattr(exc, "lineno", None), "message": str(exc)}
            ], "")

        violations: list[dict[str, Any]] = []

        def add(rule: str, node: ast.AST, message: str) -> None:
            violations.append({"rule": rule, "line": getattr(node, "lineno", None), "message": message})

        nodes = list(ast.walk(tree))
        imports: dict[str, str] = {}
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for full, binding, qualified in _imported_names(node):
                    imports[binding] = qualified
                    for rule in config.forbidden_imports:
                        if _matches_name(full, rule):
                            add("forbidden_import", node, f"Forbidden import: {full}")
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        syntax_rules = set(config.forbidden_syntax)
        for node in nodes:
            name = type(node).__name__
            if name in syntax_rules:
                add("forbidden_syntax", node, f"Forbidden syntax: {name}")
            if "BareExcept" in syntax_rules and isinstance(node, ast.ExceptHandler) and node.type is None:
                add("forbidden_syntax", node, "Forbidden syntax: BareExcept")

            call = node.func if isinstance(node, ast.Call) else None
            candidates = [call] if call is not None else []
            if isinstance(node, (*functions, ast.ClassDef)):
                candidates.extend(d for d in node.decorator_list if not isinstance(d, ast.Call))
            for candidate in candidates:
                spelled = _dotted_name(candidate)
                if not spelled:
                    continue
                base, separator, tail = spelled.partition(".")
                resolved = imports.get(base, base) + separator + tail
                names = {spelled, resolved}
                for rule in config.forbidden_calls:
                    if any(value == rule or ('.' not in rule and value.rsplit(".", 1)[-1] == rule)
                           for value in names):
                        add("forbidden_call", candidate, f"Forbidden call or decorator: {rule}")
                if "EvalExec" in syntax_rules and names.intersection(
                    {"eval", "exec", "builtins.eval", "builtins.exec"}
                ):
                    add("forbidden_syntax", candidate, "Forbidden syntax: EvalExec")

            if isinstance(node, functions) and config.max_function_lines is not None:
                lines = (node.end_lineno or node.lineno) - node.lineno + 1
                if lines > config.max_function_lines:
                    add("max_function_lines", node, f"{node.name} spans {lines} lines")

        if "Recursion" in syntax_rules:
            recursion = _RecursionFinder()
            recursion.visit(tree)
            for node in recursion.calls:
                add("forbidden_syntax", node, "Forbidden syntax: Recursion")

        symbols = {node.name for node in tree.body if isinstance(node, (*functions, ast.ClassDef))}
        symbols.update(f"{node.name}.{method.name}" for node in tree.body if isinstance(node, ast.ClassDef)
                       for method in node.body if isinstance(method, functions))
        for symbol in config.required_symbols:
            if symbol not in symbols:
                add("required_symbol", tree, f"Missing symbol: {symbol}")
        if config.max_ast_nodes is not None and len(nodes) > config.max_ast_nodes:
            add("max_ast_nodes", tree, f"AST has {len(nodes)} nodes")
        return self.checks_result(violations, "AST checks passed")


_UNIT_RUNNER = r"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import io
import json
import os
import runpy
import sys
from pathlib import Path
from time import perf_counter


if os.name == "nt":
    # Python 3.12+ attaches a protected DACL without the AppContainer SID when os.mkdir receives
    # mode=0o700 (CVE-2024-4030), failing with WinError 5 inside AppContainer and making
    # tempfile.mkdtemp() spin TMP_MAX (~2^31) times because os.access() only checks read-only.
    # Inheriting the sandbox root's already-protected DACL preserves isolation and host cleanup rights.
    _orig_mkdir = os.mkdir

    def _compat_mkdir(path, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            return _orig_mkdir(path, mode, dir_fd=dir_fd)
        try:
            return _orig_mkdir(path, mode)
        except PermissionError as exc:
            if mode == 0o700 and getattr(exc, "winerror", None) == 5 and not os.path.lexists(path):
                return _orig_mkdir(path, 0o777)
            raise

    os.mkdir = _compat_mkdir

started = perf_counter()
root = Path.cwd()
sys.path.insert(0, str(root))  # -I ignores PYTHONPATH; add exactly the case directory.
results = []
load_error = None
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    try:
        if sys.argv[1] == "-":
            namespace = {"__name__": "__sanitycheck_tests__", "__file__": globals().get("__file__", str(root / "_sanitycheck_test_runner.py"))}
            exec(compile(sys.stdin.buffer.read().decode("utf-8"), "<unit_test>", "exec"), namespace)
        else:
            namespace = runpy.run_path(sys.argv[1], run_name="__sanitycheck_tests__")
        for name, test in sorted(namespace.items()):
            if not name.startswith("test_") or not inspect.isfunction(test):
                continue
            try:
                value = test()
                if inspect.isawaitable(value):
                    asyncio.run(value)
                results.append({"name": name, "status": "PASS"})
            except BaseException as exc:
                results.append({"name": name, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}"[:1000]})
    except BaseException as exc:
        load_error = f"{type(exc).__name__}: {exc}"[:1000]
print("SANITYCHECK_TEST_REPORT:" + json.dumps({
    "tests": results, "load_error": load_error, "duration_ms": (perf_counter() - started) * 1000,
}))
"""


@lru_cache(maxsize=128)
def _probe_python_version(candidate: Path) -> tuple[int, int] | None:
    try:
        result = subprocess.run(
            [str(candidate), "-I", "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"],
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE,
            timeout=1.5, check=True, encoding="utf-8", **get_subprocess_creation_kwargs(),
        )
        major, minor = map(int, result.stdout.split())
        return major, minor
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _macos_python_directories() -> list[Path]:
    framework = Path("/Library/Frameworks/Python.framework/Versions")
    try:
        versions = sorted(
            (path for path in framework.iterdir() if re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", path.name)),
            key=lambda path: tuple(map(int, path.name.split("."))), reverse=True,
        ) if framework.is_dir() else []
    except OSError:
        versions = []
    home = Path.home()
    return [
        *(path / "bin" for path in versions), Path("/opt/homebrew/bin"),
        Path("/opt/miniconda3/bin"), Path("/opt/anaconda3/bin"),
        *(home / path for path in ("miniconda3/bin", "anaconda3/bin", "miniforge3/bin", ".pyenv/shims")),
        Path("/usr/local/bin"),
    ]


def _is_windows_app_alias(path: Path) -> bool:
    if not is_windows():
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    app_exec_link = getattr(stat, "IO_REPARSE_TAG_APPEXECLINK", 0x8000001B)
    is_reparse = bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return info.st_size == 0 and (
        getattr(info, "st_reparse_tag", 0) == app_exec_link
        or (is_reparse and path.parent.name.casefold() == "windowsapps")
    )


def _resolve_windows_app_alias(alias: Path) -> Path | None:
    try:
        probe = subprocess.run(
            [str(alias), "-I", "-c", "import sys; print(sys.base_executable)"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5,
            **get_subprocess_creation_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if probe.returncode != 0:
        return None
    target = probe.stdout.strip()
    if target:
        resolved = Path(target)
        if resolved.is_file():
            return resolved
    return alias


def _resolve_unit_python() -> Path:
    executable = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        return executable
    delimiter = ";" if is_windows() else os.pathsep
    directories = [entry.strip('"') for entry in build_augmented_env()["PATH"].split(delimiter)]
    if is_macos():
        directories.extend(str(path) for path in _macos_python_directories() if path.is_dir())
    seen = {executable.resolve()}
    fallback: Path | None = None
    alias_fallbacks: list[Path] = []
    for directory in dict.fromkeys(filter(None, directories)):
        for name in ("python3", "python"):
            if located := shutil.which(name, path=directory):
                candidate = Path(located)
                resolved = candidate.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                if _is_windows_app_alias(candidate):
                    alias_fallbacks.append(candidate)
                    continue
                fallback = fallback or candidate
                if (_probe_python_version(candidate) or (0, 0)) >= (3, 10):
                    return candidate
    for alias in alias_fallbacks:
        if (resolved_alias := _resolve_windows_app_alias(alias)) is not None:
            if fallback is None or (_probe_python_version(resolved_alias) or (0, 0)) >= (3, 10):
                return resolved_alias
    if fallback is not None:
        return fallback
    raise FileNotFoundError("No external Python interpreter found on PATH for unit tests")


def _unit_command(
    python_exe: Path, root: Path, script: Path, test_target: str, appcontainer: tuple[str, Path] | None,
) -> list[str]:
    if appcontainer is not None:
        profile_name, python = appcontainer
        command = [str(python), "-I", "-B", str(script), test_target]
        return [str(python_exe), "-I", "-c", _WINDOWS_LAUNCHER, profile_name, *command]
    command = [str(python_exe), "-I", str(script), test_target]
    if is_windows():
        return command
    macos = is_macos()
    if macos:
        sandbox = Path("/usr/bin/sandbox-exec")
        if sandbox.is_file():
            # The only writable filesystem root is the case. Disable network and
            # creation of descendants so Python cannot leave an isolated session behind.
            profile = ("(version 1) (allow default) (deny file-write*) (deny network*) "
                       f"(allow file-write* (subpath {json.dumps(str(root), ensure_ascii=False)}))")
            profile += " (deny process-fork) (deny file-link)"
            return [str(sandbox), "-p", profile, *command]
    if bwrap := shutil.which("bwrap"):
        return [bwrap, "--die-with-parent", "--unshare-all", "--ro-bind", "/", "/",
                "--bind", str(root), str(root), "--dev", "/dev", "--proc", "/proc", *command]
    if macos:
        raise OSError("No supported OS sandbox is available for isolated unit tests")
    return command


class UnitTestValidator(BaseValidator):
    spec: UnitTestValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        config = self.spec.config
        if (config.test_code is None) == (config.test_file is None):
            return self.result(False, "Specify exactly one of test_code or test_file")
        if config.timeout_sec <= 0 or not 0 <= config.pass_threshold <= 1:
            return self.result(False, "Invalid unit test timeout or pass threshold")

        root = ctx.sandbox_dir.resolve(strict=True)
        target = str(_regular_file(ctx, config.test_file)) if config.test_file is not None else "-"
        python_exe = await asyncio.to_thread(_resolve_unit_python)
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=root,
                                    prefix="_sanitycheck_test_runner_", suffix=".py", delete=False)
        script = Path(stream.name)
        try:
            with stream:
                stream.write(_UNIT_RUNNER)
            with ExitStack() as stack:
                appcontainer = None
                if is_windows():
                    setup = asyncio.create_task(asyncio.to_thread(
                        stack.enter_context, _windows_test_profile(root, python_exe),
                    ))
                    try:
                        appcontainer = await asyncio.shield(setup)
                    except asyncio.CancelledError:
                        # The worker may still be publishing the runtime or registering
                        # profile cleanup. Do not unwind ExitStack until it has stopped.
                        await asyncio.gather(setup, return_exceptions=True)
                        raise
                    except _WindowsRuntimeCacheError:
                        raise
                    except OSError:
                        pass
                command = _unit_command(python_exe, root, script, target, appcontainer)
                output = await self._run(ctx, command, use_appcontainer=appcontainer is not None)
        finally:
            script.unlink(missing_ok=True)

        if output is None:
            return self.result(False, "Unit tests timed out")
        tests, duration, error = output["tests"], output["duration_ms"], output.get("load_error")
        if error or not tests:
            return self.result(False, error or "No test_* functions were found", tests=tests, duration_ms=duration)
        passed_count = sum(test["status"] == "PASS" for test in tests)
        pass_rate = passed_count / len(tests)
        duration_limit = config.execution_time_limit_ms
        if duration_limit is not None and duration > duration_limit:
            return self.result(False, "Unit test runtime exceeded limit (complexity degradation)",
                               tests=tests, duration_ms=duration, pass_rate=pass_rate,
                               execution_time_limit_ms=duration_limit)
        passed = pass_rate >= config.pass_threshold
        return self.result(passed, f"{passed_count}/{len(tests)} unit tests passed",
                           score=round(pass_rate * 100, 1), tests=tests, duration_ms=duration, pass_rate=pass_rate)

    async def _run(
        self, ctx: ValidationContext, command: list[str], *, use_appcontainer: bool,
    ) -> dict[str, Any] | None:
        config = self.spec.config
        root = str(ctx.sandbox_dir.resolve(strict=True))
        runtime = build_augmented_env()
        if use_appcontainer:
            # Windows initializes the AppContainer from the launcher's host profile.
            env = {key.upper(): value for key, value in runtime.items() if key.upper() in _WINDOWS_LAUNCHER_KEYS}
        else:
            env = {key: value for key, value in runtime.items() if key.upper() in _UNIT_RUNTIME_KEYS}
            env.update(PYTHONPATH=root, PYTHONUTF8="1", HOME=root, USERPROFILE=root,
                       TMPDIR=root, TEMP=root, TMP=root)
            if is_windows():
                env.update(LOCALAPPDATA=root, APPDATA=root)
        proc = await asyncio.create_subprocess_exec(
            *command, cwd=ctx.sandbox_dir, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            **get_subprocess_creation_kwargs(),
        )
        close_job = lambda: None
        completed = False
        io: asyncio.Task[tuple[bytes, bytes]] | None = None
        try:
            close_job = child_job(proc)
            stdin = (config.test_code or "").encode("utf-8")
            if use_appcontainer:
                stdin = b"\x01" + stdin
            io = asyncio.create_task(proc.communicate(stdin))
            try:
                stdout, stderr = await asyncio.wait_for(asyncio.shield(io), timeout=config.timeout_sec)
                completed = True
            except TimeoutError:
                return None
        finally:
            try:
                await finish_child(proc, close_job, stop=not completed)
            finally:
                if io is not None:
                    io.cancel()
                    await asyncio.gather(io, return_exceptions=True)

        if proc.returncode != 0:
            stdout_text = stdout.decode("utf-8", errors="replace").strip()
            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            detail = "\n".join(part for part in (stderr_text, stdout_text) if part)
            code = proc.returncode
            code_label = f"{code} (0x{code & 0xffffffff:08x})" if code is not None and (code < 0 or code >= 0x80000000) else str(code)
            message = f"Unit test process exited with code {code_label}"
            return {
                "tests": [], "duration_ms": 0,
                "load_error": f"{message}: {detail}"[-1000:] if detail else message,
            }
        for line in reversed(stdout.decode("utf-8", errors="replace").splitlines()):
            if line.startswith(_UNIT_REPORT):
                return _json_load(line.removeprefix(_UNIT_REPORT))
        return {"tests": [], "duration_ms": 0, "load_error": "Unit test report is missing"}


class FormatCheckValidator(BaseValidator):
    spec: FormatValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        config = self.spec.config
        text = ctx.agent_message if config.target == "agent_message" else _read_file(ctx, config.target)
        violations: list[dict[str, Any]] = []
        obj = None
        if config.forbid_markdown_fences and re.search(r"```|^[ \t]*~{3,}", text, re.MULTILINE):
            return self.checks_result([{"rule": "markdown_fences", "message": "Markdown fences are forbidden"}], "")
        if config.exact_json or config.json_schema is not None:
            try:
                obj = _json_load(text.strip())
            except ValueError as exc:
                return self.checks_result([{"rule": "exact_json", "message": f"Invalid JSON: {exc}"}], "")
            if config.json_schema is not None:
                Draft202012Validator.check_schema(config.json_schema)
                validator = Draft202012Validator(config.json_schema, registry=Registry())
                for error in sorted(validator.iter_errors(obj), key=lambda error: error.json_path):
                    violations.append({
                        "rule": "json_schema", "path": error.json_path,
                        "message": f"{error.json_path}: {error.message}",
                    })
        violations.extend(_regex_violations(text, config.must_match_regex, config.must_not_match_regex))
        for name, count, limit in (("max_chars", len(text), config.max_chars),
                                   ("max_lines", len(text.splitlines()), config.max_lines)):
            if limit is not None and count > limit:
                violations.append({"rule": name, "message": f"{name}: {count} exceeds {limit}"})
        if (violations and all(item["rule"] == "json_schema" for item in violations)
                and isinstance(obj, dict) and config.json_schema and config.json_schema.get("type") == "object"):
            matches = list(_json_const_matches(config.json_schema, obj))
            if len(matches) >= 2 and (matched := sum(matches)):
                denominator = len(matches) + len(violations) if matched == len(matches) else len(matches)
                summary = (
                    f"JSON matches {matched}/{len(matches)} expected fields ({violations[0]['message']})"
                    if matched == len(matches) else f"JSON matches {matched}/{len(matches)} expected fields"
                )
                return self.result(False, summary,
                                   score=round(100.0 * matched / denominator, 1), violations=violations)
        return self.checks_result(violations, "Format checks passed")


def _strict_json_equal(actual: Any, expected: Any) -> bool:
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _strict_json_equal(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _strict_json_equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def _json_const_matches(schema: dict[str, Any], obj: Any) -> Iterator[bool]:
    properties = schema.get("properties", {})
    for name, leaf in properties.items():
        if not isinstance(leaf, dict):
            continue
        value = obj.get(name, _MISSING_JSON_FIELD) if isinstance(obj, dict) else _MISSING_JSON_FIELD
        if leaf.get("properties"):
            yield from _json_const_matches(leaf, value)
        elif "const" in leaf:
            yield _strict_json_equal(value, leaf["const"])


_MISSING_JSON_FIELD = object()


class VisionCaptchaValidator(BaseValidator):
    spec: VisionCaptchaValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        expected = ctx.dynamic_secrets.get(self.spec.id)
        actual = ctx.agent_message.strip()
        if fence := re.fullmatch(r"(\x60{3,}|~{3,})[^\r\n]*\r?\n(.*?)\r?\n\1", actual, re.DOTALL):
            actual = fence[2]
        start, end = 0, len(actual)
        while start < end and self._is_wrapper(actual[start]):
            start += 1
        while end > start and self._is_wrapper(actual[end - 1]):
            end -= 1
        actual = actual[start:end]
        if not expected:
            return self.result(False, "Captcha answer unavailable", expected=None, actual=actual, matched=False)
        matched = actual == expected if self.spec.config.case_sensitive else actual.casefold() == expected.casefold()
        return self.result(
            matched, "Captcha matched" if matched else "Captcha did not match",
            expected=expected, actual=actual, matched=matched,
        )

    @staticmethod
    def _is_wrapper(char: str) -> bool:
        return char.isspace() or char == "\x60" or unicodedata.category(char).startswith("P")


def _regex_violations(text: str, required: list[str], forbidden: list[str]) -> list[dict[str, str]]:
    return [
        {"rule": "regex", "message": f"Regular expression must {action}: {pattern}"}
        for patterns, should_match, action in ((required, True, "match"), (forbidden, False, "not match"))
        for pattern in patterns if bool(re.search(pattern, text)) != should_match
    ]


def _json_field(value: Any, dotted_path: str) -> Any:
    for key in dotted_path.split("."):
        if isinstance(value, list) and key.isdecimal():
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError(key)
    return value


class SandboxStateValidator(BaseValidator):
    spec: SandboxStateValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        config = self.spec.config
        violations: list[dict[str, Any]] = []

        def add(rule: str, path: str, message: str) -> None:
            violations.append({"rule": rule, "path": path, "message": message})

        for target in config.files_must_exist:
            if not safe_resolve_under_sandbox(ctx.sandbox_dir, target).is_file():
                add("files_must_exist", target, f"File missing: {target}")
        for target in config.files_must_not_exist:
            if safe_resolve_under_sandbox(ctx.sandbox_dir, target).exists():
                add("files_must_not_exist", target, f"Path must not exist: {target}")
        for target in config.files_must_be_unchanged:
            try:
                current = file_sha256(_regular_file(ctx, target))
            except FileNotFoundError:
                current = None
            original = ctx.initial_hashes.get("/".join(sandbox_path_parts(target)))
            if original is None or current != original:
                add("files_must_be_unchanged", target, f"File was changed or missing: {target}")
        if config.max_modified_files is not None:
            current_hashes = snapshot_hashes(ctx.sandbox_dir, exclude_internal=True)
            initial = {path: digest for path, digest in ctx.initial_hashes.items()
                       if not any(part in {".git", "__pycache__"} or part.startswith("_sanitycheck_")
                                  for part in path.split("/"))}
            changed = sorted(
                path for path in initial.keys() | current_hashes.keys()
                if initial.get(path) != current_hashes.get(path)
            )
            if len(changed) > config.max_modified_files:
                add("max_modified_files", "", f"{len(changed)} files changed: {', '.join(changed)}")

        for assertion in config.file_content_assertions:
            target = assertion.path
            try:
                text = _read_file(ctx, target)
            except FileNotFoundError:
                add("file_content_assertions", target, f"File missing: {target}")
                continue
            for value in assertion.contains:
                if value not in text:
                    add("contains", target, f"{target}: missing {value!r}")
            for value in assertion.not_contains:
                if value in text:
                    add("not_contains", target, f"{target}: unexpected {value!r}")
            for issue in _regex_violations(text, assertion.regex_match, []):
                add(issue["rule"], target, issue["message"])
            if assertion.json_path_equals:
                parsed = _json_load(text)
                for path, expected in assertion.json_path_equals.items():
                    try:
                        actual = _json_field(parsed, path)
                    except (KeyError, IndexError, ValueError):
                        add("json_path_equals", target, f"{target}: JSON path {path!r} missing")
                        continue
                    if actual != expected or isinstance(actual, bool) != isinstance(expected, bool):
                        add("json_path_equals", target, f"{target}: JSON path {path!r} does not match")
        return self.checks_result(violations, "Sandbox state checks passed")


class LlmJudgeValidator(BaseValidator):
    spec: LlmJudgeValidatorSpec

    async def evaluate(self, ctx: ValidationContext) -> ValidatorResult:
        try:
            remaining = ctx.judge_deadline - perf_counter() - 0.1 if ctx.judge_deadline is not None else None
            if remaining is not None and remaining <= 0:
                raise JudgeUnavailable("本题剩余时间不足，已跳过裁判")
            assert ctx.judge_evaluator is not None
            answer = await ctx.judge_evaluator.evaluate(
                self.spec.config, ctx.sandbox_dir, "" if ctx.dynamic_secrets else ctx.agent_message,
                timeout_sec=remaining,
            )
            score = answer["score"]
            summary = "模型裁判提示疑似绕过测试，请复核证据" if answer["cheating_suspected"] else "模型裁判已按 Rubric 评估"
            return self.result(score >= 50.0 and not answer["cheating_suspected"], summary, score=score,
                               items=answer["items"], cheating_suspected=answer["cheating_suspected"])
        except JudgeUnavailable as exc:
            return self.result(False, str(exc), skipped=True, error=str(exc))


VALIDATOR_REGISTRY: dict[str, type[BaseValidator]] = {
    "ast_check": AstCheckValidator,
    "unit_test": UnitTestValidator,
    "format_check": FormatCheckValidator,
    "sandbox_state": SandboxStateValidator,
    "vision_captcha": VisionCaptchaValidator,
    "llm_judge": LlmJudgeValidator,
}


async def evaluate_case_validators(
    specs: list[ValidatorSpec], ctx: ValidationContext,
) -> tuple[float, bool, list[ValidatorResult]]:
    results = []
    allow_fence = not any(
        isinstance(spec, FormatValidatorSpec) and spec.config.target == "agent_message"
        and spec.config.forbid_markdown_fences for spec in specs
    )
    # Complete local checks before spending any remaining case budget on reviews.
    local_specs = [spec for spec in specs if spec.type != "llm_judge"]
    judge_specs = [spec for spec in specs if spec.type == "llm_judge"] if ctx.judge_evaluator is not None else []
    for spec in [*local_specs, *judge_specs]:
        validator = VALIDATOR_REGISTRY[spec.type](spec)
        try:
            if isinstance(validator, AstCheckValidator):
                result = validator.evaluate_source(ctx, allow_fence=allow_fence)
            else:
                result = await validator.evaluate(ctx)
        except (OSError, ValueError, SchemaError, Unresolvable, re.error, RecursionError) as exc:
            result = validator.result(False, str(exc), error=type(exc).__name__)
        results.append(result)
    deterministic = [result for result in results if result.validator_type != "llm_judge"]
    effective = [result for result in results if not result.details.get("skipped")]
    score = weighted_validator_score(effective)
    required_failed = any(result.required and not result.passed for result in effective)
    floor_failed = (weighted_validator_score(deterministic) < 40.0
                    or any(result.required and not result.passed for result in deterministic))
    passed = not (required_failed or floor_failed) and any(result.passed for result in deterministic)
    return apply_required_cap(score, deterministic, effective), passed, results


# Embedded alongside the launcher so the isolated interpreter needs no package imports.
_WINDOWS_CHILD_ENVIRONMENT = f"\n_WINDOWS_RUNTIME_KEYS = {_WINDOWS_RUNTIME_KEYS!r}\n" + r"""

def _build_windows_env_block(mapping, cwd, local_appdata):
    env = {key.upper(): value for key, value in mapping.items() if key.upper() in _WINDOWS_RUNTIME_KEYS}
    env.update(PYTHONPATH=cwd, PYTHONUTF8="1", HOME=cwd, USERPROFILE=cwd,
               TMPDIR=cwd, TEMP=cwd, TMP=cwd, APPDATA=cwd, LOCALAPPDATA=local_appdata or cwd)
    block = "\0".join(f"{key}={value}" for key, value in sorted(env.items())) + "\0\0"
    return block.encode("utf-16-le", errors="surrogatepass")


def _appcontainer_local_appdata(sid_text):
    lookup = getattr(userenv, "GetAppContainerFolderPath", None)
    if lookup is None:
        return None
    lookup.argtypes, lookup.restype = [w.LPCWSTR, c.POINTER(w.LPWSTR)], c.c_long
    try:
        free = c.WinDLL("ole32").CoTaskMemFree
    except (AttributeError, OSError):
        return None
    free.argtypes, free.restype = [ptr], None
    folder = w.LPWSTR()
    try:
        if lookup(sid_text, c.byref(folder)) >= 0:
            return folder.value
        return None
    except OSError:
        return None
    finally:
        if folder:
            free(c.cast(folder, ptr))


def _create_appcontainer_process(command, cwd, local_appdata, startup, process):
    command_line = c.create_unicode_buffer(subprocess.list2cmdline(command))
    block = _build_windows_env_block(os.environ, cwd, local_appdata)
    environment = c.create_string_buffer(block, len(block))
    # Use DETACHED_PROCESS instead of CREATE_NO_WINDOW: stdio uses redirected pipes, and
    # CREATE_NO_WINDOW spawns conhost.exe which fails with 0xC0000142 under child-process restriction.
    DETACHED_PROCESS = 0x00000008
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    checked(kernel.CreateProcessW(
        command[0], command_line, None, None, True,
        DETACHED_PROCESS | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
        c.cast(environment, ptr), cwd, c.byref(startup), c.byref(process),
    ))
"""


_WINDOWS_LAUNCHER = r"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
import subprocess
import sys

# The parent assigns a kill-on-close job before allowing this launch.
if os.read(0, 1) != b"\x01":
    sys.exit(1)

class StartupInfo(c.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("x", w.DWORD), ("y", w.DWORD), ("xsize", w.DWORD), ("ysize", w.DWORD),
        ("xchars", w.DWORD), ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
        ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", c.c_void_p),
        ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
    ]

class StartupInfoEx(c.Structure):
    _fields_ = [("info", StartupInfo), ("attributes", c.c_void_p)]

class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

class Capabilities(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("capabilities", c.c_void_p), ("count", w.DWORD),
                ("reserved", w.DWORD)]

kernel = c.WinDLL("kernel32", use_last_error=True)
userenv = c.WinDLL("userenv", use_last_error=True)
security = c.WinDLL("advapi32", use_last_error=True)
ptr = c.c_void_p
kernel.InitializeProcThreadAttributeList.argtypes = [ptr, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)]
kernel.UpdateProcThreadAttribute.argtypes = [ptr, w.DWORD, c.c_size_t, ptr, c.c_size_t, ptr, ptr]
kernel.DeleteProcThreadAttributeList.argtypes = [ptr]
kernel.CreateProcessW.argtypes = [
    w.LPCWSTR, w.LPWSTR, ptr, ptr, w.BOOL, w.DWORD, ptr, w.LPCWSTR,
    c.POINTER(StartupInfoEx), c.POINTER(ProcessInfo),
]
kernel.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ptr], ptr
security.FreeSid.argtypes, security.FreeSid.restype = [ptr], ptr
security.ConvertSidToStringSidW.argtypes = [ptr, c.POINTER(w.LPWSTR)]
userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [w.LPCWSTR, c.POINTER(ptr)]

def checked(success):
    if not success:
        raise c.WinError(c.get_last_error())
""" + _WINDOWS_CHILD_ENVIRONMENT + r"""

profile, *command = sys.argv[1:]
sid = ptr()
if userenv.DeriveAppContainerSidFromAppContainerName(profile, c.byref(sid)) < 0:
    raise OSError("Could not derive the unit-test AppContainer SID")
try:
    sid_text = w.LPWSTR()
    checked(security.ConvertSidToStringSidW(sid, c.byref(sid_text)))
    try:
        acl = "*" + sid_text.value + ":(OI)(CI)M"
        local_appdata = _appcontainer_local_appdata(sid_text)
    finally:
        kernel.LocalFree(c.cast(sid_text, ptr))
    icacls = os.path.join(os.environ["SYSTEMROOT"], "System32", "icacls.exe")
    for args in (["/grant", acl], ["/setintegritylevel", "(OI)(CI)L"]):
        subprocess.run(
            [icacls, os.getcwd(), *args, "/T", "/L", "/Q"], check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        )

    size = c.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 3, 0, c.byref(size))
    attributes = c.create_string_buffer(size.value)
    checked(kernel.InitializeProcThreadAttributeList(attributes, 3, 0, c.byref(size)))
    try:
        handles = (w.HANDLE * 3)(*(msvcrt.get_osfhandle(fd) for fd in (0, 1, 2)))
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        capabilities = Capabilities(sid, None, 0, 0)  # No network capabilities.
        child_policy = w.DWORD(1)  # PROCESS_CREATION_CHILD_PROCESS_RESTRICTED
        for attribute, value in ((0x20002, handles), (0x20009, capabilities), (0x2000e, child_policy)):
            checked(kernel.UpdateProcThreadAttribute(
                attributes, 0, attribute, c.byref(value), c.sizeof(value), None, None,
            ))
        startup = StartupInfoEx()
        startup.info.cb = c.sizeof(startup)
        startup.info.flags = 0x100  # STARTF_USESTDHANDLES
        startup.info.stdin, startup.info.stdout, startup.info.stderr = handles
        startup.attributes = c.cast(attributes, ptr)
        process = ProcessInfo()
        _create_appcontainer_process(command, os.getcwd(), local_appdata, startup, process)
        kernel.CloseHandle(process.thread)
        try:
            if kernel.WaitForSingleObject(process.process, 0xffffffff) != 0:
                raise c.WinError(c.get_last_error())
            code = w.DWORD()
            checked(kernel.GetExitCodeProcess(process.process, c.byref(code)))
            # Convert unsigned DWORD to signed 32-bit int so NTSTATUS codes (>= 0x80000000)
            # do not overflow CPython's C long conversion on Windows and turn into -1.
            sys.exit(c.c_long(code.value).value)
        finally:
            kernel.CloseHandle(process.process)
    finally:
        kernel.DeleteProcThreadAttributeList(attributes)
finally:
    security.FreeSid(sid)
"""


def _runtime_path_is_safe(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _grant_windows_runtime_access(runtime: Path) -> None:
    icacls = Path(os.environ.get("SystemRoot") or os.environ["WINDIR"]) / "System32" / "icacls.exe"
    all_packages = "*S-1-15-2-1"
    # Explicitly deny changes even if a user-selected data directory grants inherited write access.
    for action, rights in (
        ("/grant:r", f"{all_packages}:(OI)(CI)(RX)"),
        ("/deny", f"{all_packages}:(OI)(CI)(WD,AD,WEA,WA,DE,DC,WDAC,WO)"),
        ("/setintegritylevel", "(OI)(CI)L"),
    ):
        subprocess.run(
            [str(icacls), str(runtime), action, rights, "/T", "/L", "/Q"], check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            **get_subprocess_creation_kwargs(),
        )


def _stage_windows_python(destination: Path, python_exe: Path) -> Path:
    """Publish a read-only base interpreter in the shared unit runtime cache."""
    if getattr(sys, "frozen", False):
        executable = python_exe.resolve(strict=True)
        base = executable.parent
    else:
        executable = Path(getattr(sys, "_base_executable", str(python_exe))).resolve(strict=True)
        base = Path(sys.base_prefix)
    if not (base / "Lib").is_dir():
        raise FileNotFoundError("Python Lib directory is unavailable for the unit-test AppContainer")

    destination = destination.absolute()
    info = executable.stat()
    identity = (os.path.normcase(str(executable)), info.st_size, info.st_mtime_ns, tuple(sys.version_info))
    fingerprint = sha256(repr(identity).encode("utf-8")).hexdigest()[:24]
    runtime = destination / fingerprint
    python = runtime / executable.name

    def ready() -> bool:
        return (
            _runtime_path_is_safe(runtime, directory=True)
            and _runtime_path_is_safe(runtime / ".ready", directory=False)
            and _runtime_path_is_safe(python, directory=False)
            and _runtime_path_is_safe(runtime / "Lib", directory=True)
        )

    try:
        with _WINDOWS_RUNTIME_LOCK:
            destination.mkdir(parents=True, exist_ok=True)
            if not _runtime_path_is_safe(destination, directory=True):
                raise _WindowsRuntimeCacheError("Windows unit runtime cache is not a plain directory")
            if ready():
                return python
            if runtime.exists() or runtime.is_symlink():
                if ready():
                    return python
                raise _WindowsRuntimeCacheError("Windows unit runtime cache entry is incomplete or unsafe")
            with TemporaryDirectory(prefix=".staging-", dir=destination) as temporary:
                staging = Path(temporary) / "runtime"
                staging.mkdir()
                shutil.copyfile(executable, staging / executable.name)
                for pattern in ("*.dll", "python*.zip"):
                    for runtime_file in base.glob(pattern):
                        shutil.copyfile(runtime_file, staging / runtime_file.name)
                for folder in ("Lib", "DLLs"):
                    if (base / folder).is_dir():
                        shutil.copytree(
                            base / folder, staging / folder,
                            ignore=shutil.ignore_patterns("site-packages", "__pycache__"),
                        )
                _grant_windows_runtime_access(staging)
                with (staging / ".ready").open("x", encoding="utf-8") as marker:
                    marker.write(fingerprint + "\n")
                    marker.flush()
                    os.fsync(marker.fileno())
                try:
                    os.replace(staging, runtime)
                except OSError:
                    # Another application process may have won the publication race.
                    if not ready():
                        raise
        return python
    except (OSError, KeyError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, _WindowsRuntimeCacheError):
            raise
        raise _WindowsRuntimeCacheError("Preparing the read-only Windows unit runtime cache failed") from exc


@contextmanager
def _windows_test_profile(root: Path, python_exe: Path) -> Iterator[tuple[str, Path]]:
    import ctypes as c
    from ctypes import wintypes as w
    from uuid import uuid4

    snapshot_hashes(root, exclude_internal=False)
    try:
        cache_dir = get_data_dir() / "windows_unit_runtime"
    except OSError as exc:
        raise _WindowsRuntimeCacheError("Could not open the Windows unit runtime cache directory") from exc
    python = _stage_windows_python(cache_dir, python_exe)
    profile = f"SanityCheck.{uuid4().hex}"
    userenv = c.WinDLL("userenv", use_last_error=True)
    security = c.WinDLL("advapi32", use_last_error=True)
    userenv.CreateAppContainerProfile.argtypes = [
        w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD, c.POINTER(c.c_void_p),
    ]
    userenv.DeleteAppContainerProfile.argtypes = [w.LPCWSTR]
    security.FreeSid.argtypes, security.FreeSid.restype = [c.c_void_p], c.c_void_p
    sid = c.c_void_p()
    result = userenv.CreateAppContainerProfile(profile, profile, "SanityCheck temporary unit test", None, 0, c.byref(sid))
    if result < 0:
        raise OSError(f"Creating the unit-test AppContainer failed (HRESULT 0x{result & 0xffffffff:08x})")
    security.FreeSid(sid)
    try:
        yield profile, python
    finally:
        result = userenv.DeleteAppContainerProfile(profile)
        if result < 0:
            raise OSError(f"Deleting the unit-test AppContainer failed (HRESULT 0x{result & 0xffffffff:08x})")
