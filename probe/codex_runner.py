from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import signal
import stat
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any, Literal

from core.models import FixtureFile
from core.platform import (
    build_augmented_env, build_subprocess_command, find_codex_binary,
    get_subprocess_creation_kwargs, is_windows, terminate_process_tree,
)
from probe.codex_models import MODEL_ID_PATTERN, REASONING_EFFORT_PATTERN
from probe.runners.base import BaseAgentRunner, build_cli_proxy_env, cli_secrets, redact_secrets

SandboxMode = Literal["read-only", "workspace-write"]
EventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"
}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(path_stat: os.stat_result) -> bool:
    return stat.S_ISLNK(path_stat.st_mode) or bool(
        getattr(path_stat, "st_file_attributes", 0) & _REPARSE_POINT
    )


def sandbox_path_parts(rel_path: str) -> tuple[str, ...]:
    path = PureWindowsPath(rel_path)
    parts = tuple(rel_path.replace("\\", "/").split("/"))
    if path.anchor or any(
        part in {"", ".", ".."} or part.endswith((" ", ".")) or
        re.search(r'[<>:"|?*\x00-\x1f]', part) or part.split(".", 1)[0].upper() in _WINDOWS_DEVICES
        for part in parts
    ):
        raise ValueError(f"Unsafe sandbox path: {rel_path!r}")
    return parts


def case_path_parts(rel_path: str) -> tuple[str, ...]:
    parts = sandbox_path_parts(rel_path)
    if any(part.casefold() in {".git", ".codex", ".agents", ".claude", ".gemini"} or
           part.casefold().startswith("_sanitycheck_") for part in parts):
        raise ValueError(f"Reserved sandbox path: {rel_path!r}")
    return parts


def safe_resolve_under_sandbox(sandbox_dir: Path, rel_path: str) -> Path:
    root = sandbox_dir.resolve(strict=True)
    candidate = root
    for part in sandbox_path_parts(rel_path):
        candidate = candidate / part
        try:
            info = candidate.lstat()
            if _is_link(info) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
                raise ValueError(f"Sandbox links are forbidden: {rel_path!r}")
        except FileNotFoundError:
            continue
    if not candidate.resolve().is_relative_to(root):
        raise ValueError(f"Path escapes sandbox: {rel_path!r}")
    return candidate


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot_hashes(sandbox_dir: Path, *, exclude_internal: bool = False) -> dict[str, str]:
    hashes: dict[str, str] = {}

    def on_error(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(sandbox_dir, onerror=on_error):
        parent = Path(directory)
        for name in sorted(dirs + files):
            if exclude_internal and (name in {".git", "__pycache__"} or name.startswith("_sanitycheck_")):
                if name in dirs:
                    dirs.remove(name)
                continue
            path = parent / name
            info = path.lstat()
            if _is_link(info) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
                raise ValueError(f"Sandbox links are forbidden: {path.relative_to(sandbox_dir)}")
            if stat.S_ISREG(info.st_mode):
                hashes[path.relative_to(sandbox_dir).as_posix()] = file_sha256(path)
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"Unsupported sandbox file: {path.relative_to(sandbox_dir)}")
    return hashes


def _grant_windows_current_user_access(path: Path) -> None:
    """Add an inheritable explicit Full Control ACE for the current user on Windows.

    Python 3.12's TemporaryDirectory creates a protected DACL granting access via
    OWNER RIGHTS instead of the caller's explicit SID. If an external sandboxed CLI
    (such as Codex CLI's Windows sandbox user) creates new files or __pycache__
    directories inside the sandbox, those objects are owned by the sandbox account,
    leaving the current user with WinError 5 (Access Denied) during validation and
    cleanup. Keeping SE_DACL_PROTECTED avoids inheriting unrelated parent ACEs.
    """
    if os.name != "nt":
        return
    import ctypes as c
    from ctypes import wintypes as w

    advapi = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    ptr = c.c_void_p

    class SidAndAttributes(c.Structure):
        _fields_ = [("sid", ptr), ("attributes", w.DWORD)]

    class Trustee(c.Structure):
        _fields_ = [
            ("multiple_trustee", ptr),
            ("multiple_trustee_operation", c.c_int),
            ("trustee_form", c.c_int),
            ("trustee_type", c.c_int),
            ("name", ptr),
        ]

    class ExplicitAccess(c.Structure):
        _fields_ = [
            ("permissions", w.DWORD),
            ("mode", c.c_int),
            ("inheritance", w.DWORD),
            ("trustee", Trustee),
        ]

    kernel.GetCurrentProcess.argtypes, kernel.GetCurrentProcess.restype = [], w.HANDLE
    kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = [w.HANDLE], w.BOOL
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ptr], ptr
    advapi.OpenProcessToken.argtypes, advapi.OpenProcessToken.restype = [
        w.HANDLE, w.DWORD, c.POINTER(w.HANDLE),
    ], w.BOOL
    advapi.GetTokenInformation.argtypes, advapi.GetTokenInformation.restype = [
        w.HANDLE, c.c_int, ptr, w.DWORD, c.POINTER(w.DWORD),
    ], w.BOOL
    advapi.GetNamedSecurityInfoW.argtypes, advapi.GetNamedSecurityInfoW.restype = [
        w.LPCWSTR, c.c_int, w.DWORD, c.POINTER(ptr), c.POINTER(ptr),
        c.POINTER(ptr), c.POINTER(ptr), c.POINTER(ptr),
    ], w.DWORD
    advapi.GetSecurityDescriptorControl.argtypes, advapi.GetSecurityDescriptorControl.restype = [
        ptr, c.POINTER(w.WORD), c.POINTER(w.DWORD),
    ], w.BOOL
    advapi.SetEntriesInAclW.argtypes, advapi.SetEntriesInAclW.restype = [
        w.ULONG, c.POINTER(ExplicitAccess), ptr, c.POINTER(ptr),
    ], w.DWORD
    advapi.SetNamedSecurityInfoW.argtypes, advapi.SetNamedSecurityInfoW.restype = [
        w.LPCWSTR, c.c_int, w.DWORD, ptr, ptr, ptr, ptr,
    ], w.DWORD

    token = w.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, c.byref(token)):
        raise c.WinError(c.get_last_error())
    try:
        needed = w.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, c.byref(needed))
        if not needed.value:
            raise c.WinError(c.get_last_error())
        buffer = c.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buffer, needed.value, c.byref(needed)):
            raise c.WinError(c.get_last_error())
        user_sid = c.cast(buffer, c.POINTER(SidAndAttributes)).contents.sid

        old_dacl = ptr()
        descriptor = ptr()
        err = advapi.GetNamedSecurityInfoW(
            str(path), 1, 4, None, None, c.byref(old_dacl), None, c.byref(descriptor),
        )
        if err:
            if err in {1, 50, 87, 120}:  # Non-ACL filesystems (e.g. FAT32/exFAT).
                return
            raise c.WinError(err)
        try:
            if not old_dacl.value:
                return
            control = w.WORD()
            revision = w.DWORD()
            flags = 4  # DACL_SECURITY_INFORMATION
            if advapi.GetSecurityDescriptorControl(descriptor, c.byref(control), c.byref(revision)):
                if control.value & 0x1000:  # SE_DACL_PROTECTED
                    flags |= 0x80000000  # PROTECTED_DACL_SECURITY_INFORMATION
            entry = ExplicitAccess(
                permissions=0x001F01FF,  # FILE_ALL_ACCESS
                mode=1,  # GRANT_ACCESS
                inheritance=0x3,  # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE
                trustee=Trustee(None, 0, 0, 1, user_sid),  # TRUSTEE_IS_SID, TRUSTEE_IS_USER
            )
            new_dacl = ptr()
            err = advapi.SetEntriesInAclW(1, c.byref(entry), old_dacl, c.byref(new_dacl))
            if err:
                raise c.WinError(err)
            try:
                err = advapi.SetNamedSecurityInfoW(str(path), 1, flags, None, None, new_dacl, None)
                if err and err not in {1, 50, 87, 120}:
                    raise c.WinError(err)
            finally:
                kernel.LocalFree(new_dacl)
        finally:
            kernel.LocalFree(descriptor)
    finally:
        kernel.CloseHandle(token)


class SandboxContext:
    def __init__(self, fixtures: list[FixtureFile] | None = None) -> None:
        self.fixtures = fixtures or []
        self.sandbox_dir: Path
        self.initial_hashes: dict[str, str] = {}
        self._temporary: TemporaryDirectory[str] | None = None

    async def __aenter__(self) -> SandboxContext:
        self._temporary = TemporaryDirectory(prefix="sanitycheck_sbx_")
        self.sandbox_dir = Path(self._temporary.name).resolve()
        try:
            if is_windows():
                _grant_windows_current_user_access(self.sandbox_dir)
            for fixture in self.fixtures:
                case_path_parts(fixture.path)
                path = safe_resolve_under_sandbox(self.sandbox_dir, fixture.path)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8", newline="") as stream:
                    stream.write(fixture.content)
            self.initial_hashes = snapshot_hashes(self.sandbox_dir)
        except BaseException:
            await self._cleanup()
            raise
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        cleanup = asyncio.create_task(self._cleanup())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await asyncio.gather(cleanup, return_exceptions=True)
            raise

    async def _cleanup(self) -> None:
        if self._temporary is None:
            return
        for attempt in range(4):
            try:
                self._temporary.cleanup()
                self._temporary = None
                return
            except PermissionError:
                if not is_windows() or attempt == 3:
                    raise
                await asyncio.sleep(0.2)


@dataclass(frozen=True, slots=True)
class CodexCLIInfo:
    binary: Path | None = None
    version: str | None = None
    supported_flags: frozenset[str] = field(default_factory=frozenset)
    resume_flags: frozenset[str] = field(default_factory=frozenset)
    approval_on_root: bool = False
    error: str | None = None
    usable_without_binary: bool = False

    @property
    def available(self) -> bool:
        return (self.binary is not None or self.usable_without_binary) and self.error is None


@dataclass(slots=True)
class CodexTurnOutput:
    exit_code: int | None = None
    timed_out: bool = False
    cancelled: bool = False
    thread_id: str | None = None
    agent_message: str = ""
    raw_stdout: str = ""
    stderr: str = ""
    duration_ms: float = 0.0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_events_count: int = 0
    failed: bool = False
    reasoning_tokens: int = 0
    reasoning_duration_ms: float = 0.0
    reasoning_chars: int = 0
    stalled: bool = False
    saw_stream_activity: bool = False
    streamed_event_count: int = 0


def _error_text(error: Any) -> str:
    value = error.get("message") if isinstance(error, dict) else error
    return value.strip() if isinstance(value, str) else ""


def _step_update_errors(payload: dict[str, Any]) -> Iterator[str]:
    tool_info = payload.get("tool_info")
    for row in (payload, tool_info):
        if isinstance(row, dict):
            for key in ("error", "error_message", "error_details"):
                if error := _error_text(row.get(key)):
                    yield error


def child_job(proc: asyncio.subprocess.Process) -> Callable[[], None]:
    """Tie descendants to the lifetime of the runner on Windows."""
    if not is_windows():
        return lambda: None

    import ctypes as c
    from ctypes import wintypes as w

    class BasicLimits(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", w.DWORD),
            ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
            ("active_process_limit", w.DWORD), ("affinity", c.c_size_t),
            ("priority", w.DWORD), ("scheduling_class", w.DWORD),
        ]

    class ExtendedLimits(c.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", c.c_ulonglong * 6),
            ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
            ("peak_process_memory", c.c_size_t), ("peak_job_memory", c.c_size_t),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [c.c_void_p, w.LPCWSTR], w.HANDLE
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if not kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        process = kernel.OpenProcess(0x101, False, proc.pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise c.WinError(c.get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, process):
                raise c.WinError(c.get_last_error())
        finally:
            kernel.CloseHandle(process)
    except BaseException:
        kernel.CloseHandle(job)
        raise
    return lambda: kernel.CloseHandle(job)


async def finish_child(
    proc: asyncio.subprocess.Process, close_job: Callable[[], None], *, stop: bool
) -> None:
    try:
        if stop and proc.returncode is None:
            await terminate_process_tree(proc, grace_sec=0.2)
    finally:
        close_job()
        # The group can outlive its leader. All POSIX children here start a new session.
        if not is_windows():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                # A terminating group can reject the final signal before asyncio
                # has reaped the leader. Give reaping a bounded chance to finish.
                if proc.returncode is None:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=0.2)
                    except TimeoutError:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
    await proc.wait()


def _flags(help_text: str) -> frozenset[str]:
    return frozenset(re.findall(r"(?<![\w-])(?:--[a-zA-Z][a-zA-Z-]+|-[a-zA-Z])(?![\w-])", help_text))


def _process_command(binary: Path, args: list[str]) -> list[str]:
    command = build_subprocess_command(binary, args)
    if is_windows() and binary.suffix.lower() in {".cmd", ".bat"}:
        # Keep /c's command unquoted at the front so cmd preserves quotes
        # surrounding the batch path and arguments containing spaces.
        if any(re.search(r'[%!"\r\n<>|&^]', argument) for argument in command[4:]):
            raise ValueError("Unsafe argument for a Windows batch entry point")
        command.insert(4, "call")
    return command


async def _inspect_cli(binary: Path, args: list[str], cwd: Path) -> tuple[int | None, str]:
    proc = await asyncio.create_subprocess_exec(
        *_process_command(binary, args), cwd=cwd, env=build_augmented_env(),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, **get_subprocess_creation_kwargs(),
    )
    close_job = lambda: None
    io: asyncio.Task[tuple[bytes, bytes]] | None = None
    try:
        if proc.returncode is None:
            try:
                close_job = child_job(proc)
            except OSError:
                if proc.returncode is None:
                    raise
        io = asyncio.create_task(proc.communicate())
        stdout, _ = await asyncio.wait_for(asyncio.shield(io), timeout=5)
        return proc.returncode, stdout.decode("utf-8", errors="replace")
    finally:
        try:
            await finish_child(proc, close_job, stop=proc.returncode is None)
        finally:
            if io is not None:
                io.cancel()
                await asyncio.gather(io, return_exceptions=True)


class CodexRunner(BaseAgentRunner):
    agent_id = "codex"
    display_name = "Codex CLI"
    supports_reasoning_effort = True

    def __init__(self, override: str | None = None, *, proxy_override: str | None = None) -> None:
        self.override = override
        self.proxy_override = proxy_override
        self.cli_info: CodexCLIInfo | None = None

    async def detect_cli(self, override: str | None = None) -> CodexCLIInfo:
        binary = find_codex_binary(override if override is not None else self.override)
        if binary is None:
            self.cli_info = CodexCLIInfo(error="Codex CLI was not found")
            return self.cli_info
        try:
            async with SandboxContext() as sandbox:
                checks = [["--version"], ["exec", "--help"], ["exec", "resume", "--help"], ["--help"]]
                outputs = await asyncio.gather(*(
                    _inspect_cli(binary, args, sandbox.sandbox_dir) for args in checks
                ), return_exceptions=True)
            if any(isinstance(output, BaseException) for output in outputs):
                raise RuntimeError("Could not inspect Codex CLI")
            (version_rc, version), (exec_rc, exec_help), (resume_rc, resume_help), (_, root_help) = outputs
            if version_rc != 0 or exec_rc != 0:
                raise RuntimeError("Codex CLI version or help failed")
            self.cli_info = CodexCLIInfo(
                binary=binary, version=version.strip(), supported_flags=_flags(exec_help),
                resume_flags=_flags(resume_help) if resume_rc == 0 else frozenset(),
                approval_on_root=bool({"-a", "--ask-for-approval"} & _flags(root_help)),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self.cli_info = CodexCLIInfo(binary=binary, error=str(exc))
        return self.cli_info

    def _arguments(
        self, cli: CodexCLIInfo, sandbox_dir: Path, sandbox_mode: SandboxMode,
        codex_model: str | None, thread_id: str | None,
        reasoning_effort: str | None = None,
        image_paths: list[Path] | None = None,
    ) -> list[str]:
        if codex_model is not None and not MODEL_ID_PATTERN.fullmatch(codex_model):
            raise ValueError("Invalid Codex model ID")
        if reasoning_effort and not REASONING_EFFORT_PATTERN.fullmatch(reasoning_effort):
            raise ValueError("Invalid Codex reasoning effort")
        flags = cli.resume_flags if thread_id else cli.supported_flags
        needed = {"--json"}
        if not thread_id:
            needed |= {"--cd", "--sandbox", "--skip-git-repo-check"}
        if codex_model:
            needed.add("--model")
        if missing := needed - flags:
            raise ValueError(f"Codex CLI lacks required options: {', '.join(sorted(missing))}")
        if sandbox_mode not in {"read-only", "workspace-write"}:
            raise ValueError("Unsupported Codex sandbox mode")
        if thread_id is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", thread_id):
            raise ValueError("Invalid Codex thread ID")

        if thread_id:
            args = ["exec", "resume", thread_id, "--json"]
            if "--skip-git-repo-check" in flags:
                args.append("--skip-git-repo-check")
            elif "--skip-git-repo-check" in cli.supported_flags:
                args.insert(1, "--skip-git-repo-check")
        else:
            args = ["exec", "--json", "--skip-git-repo-check", "--cd", str(sandbox_dir), "--sandbox", sandbox_mode]
        if cli.approval_on_root:
            args[:0] = ["--ask-for-approval", "never"]
        elif not thread_id and flags & {"-a", "--ask-for-approval"}:
            args.extend(["-a" if "-a" in flags else "--ask-for-approval", "never"])
        else:
            args.extend(["-c", "approval_policy='never'"])
        if thread_id:
            args.extend(["-c", f"sandbox_mode='{sandbox_mode}'"])
        args.extend([
            "-c", "sandbox_workspace_write.writable_roots=[]",
            "-c", "sandbox_workspace_write.network_access=false",
            "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
            "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
        ])
        if "--ignore-rules" in flags:
            args.append("--ignore-rules")
        if codex_model:
            args.extend(["--model", codex_model])
        if reasoning_effort:
            args.extend(["-c", f"model_reasoning_effort='{reasoning_effort}'"])
        image_flag = next((flag for flag in ("--image", "-i") if flag in flags), None)
        if image_flag:
            for path in image_paths or ():
                args.extend([image_flag, str(path)])
        return [*args, "-"]

    async def execute_turn(
        self, prompt: str, sandbox_dir: Path, sandbox_mode: SandboxMode = "workspace-write",
        *, codex_model: str | None = None, thread_id: str | None = None, timeout_sec: float = 90,
        cancel_event: asyncio.Event | None = None, on_event: EventCallback | None = None,
        reasoning_effort: str | None = None,
        image_paths: list[Path] | None = None,
        idle_timeout_sec: float | None = None,
        active_grace_sec: float = 0.0,
    ) -> CodexTurnOutput:
        started = perf_counter()
        result = CodexTurnOutput(thread_id=thread_id)
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            return result

        cli = self.cli_info or await self.detect_cli()
        if not cli.available or cli.binary is None:
            result.stderr = cli.error or "Codex CLI unavailable"
            return result
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            return result

        root = sandbox_dir.resolve(strict=True)
        args = self._arguments(cli, root, sandbox_mode, codex_model, thread_id, reasoning_effort, image_paths)
        return await run_cli_turn(
            cli.binary, args, prompt, root, result, started, timeout_sec,
            cancel_event, on_event, _consume_event,
            secrets=cli_secrets(), idle_timeout_sec=idle_timeout_sec, active_grace_sec=active_grace_sec,
            proxy_override=self.proxy_override,
        )


async def run_cli_turn(
    binary: Path, args: list[str], prompt: str, root: Path, result: CodexTurnOutput,
    started: float, timeout_sec: float, cancel_event: asyncio.Event | None,
    on_event: EventCallback | None, consume: Callable[[dict[str, Any], CodexTurnOutput], None],
    *, secrets: tuple[str, ...] = (), idle_timeout_sec: float | None = None,
    active_grace_sec: float = 0.0, proxy_override: str | None = None,
    normalize_event: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
) -> CodexTurnOutput:
    if cancel_event is not None and cancel_event.is_set():
        result.cancelled = True
        return result
    env, _, proxy_secrets = await asyncio.to_thread(build_cli_proxy_env, proxy_override)
    if cancel_event is not None and cancel_event.is_set():
        result.cancelled = True
        return result
    secrets = tuple(sorted({secret for secret in (*secrets, *proxy_secrets) if secret}, key=len, reverse=True))
    # JSON writers may escape characters in a URL before it reaches the raw stream.
    wire_secrets = tuple(sorted({
        *secrets, *(json.dumps(secret, ensure_ascii=ascii_only)[1:-1]
                    for secret in secrets for ascii_only in (True, False)),
    }, key=len, reverse=True))
    turn_started = perf_counter()
    last_activity = turn_started
    idle_interval = idle_timeout_sec if idle_timeout_sec is not None and idle_timeout_sec > 0 else None
    proc = await asyncio.create_subprocess_exec(
        *_process_command(binary, args), cwd=root, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=4 * 1024 * 1024,
        **get_subprocess_creation_kwargs(),
    )
    close_job = lambda: None
    raw, errors, fallback = [], [], []

    async def write_prompt() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    async def read_stdout() -> None:
        nonlocal last_activity
        assert proc.stdout is not None
        previous_event_at = turn_started
        reasoning_started_at: dict[str | None, float] = {}
        async for line in proc.stdout:
            received_at = perf_counter()
            text = line.decode("utf-8", errors="replace")
            safe_text = redact_secrets(text, wire_secrets)
            try:
                event = json.loads(text)
            except (ValueError, RecursionError):
                raw.append(safe_text)
                if text.strip():
                    last_activity = received_at
                    result.saw_stream_activity = True
                fallback.append(safe_text)
                continue
            safe_event = redact_secrets(event, secrets)
            if safe_event != event:
                safe_text = json.dumps(safe_event, ensure_ascii=False) + ("\n" if text.endswith("\n") else "")
            raw.append(safe_text)
            dispatched = None
            if isinstance(safe_event, dict):
                if normalize_event is not None:
                    dispatched = normalize_event(safe_event)
                elif isinstance(safe_event.get("type"), str):
                    dispatched = safe_event
            if dispatched is None or not isinstance(event_type := dispatched.get("type"), str):
                fallback.append(safe_text)
                continue
            result.streamed_event_count += 1
            step = dispatched.get("step_update")
            handshake = event_type in {"thread.started", "turn.started", "init"} or (
                event_type == "step_update" and isinstance(step, dict)
                and step.get("step_type") in ("user_input", "system_message")
                and not any(step.get(key) for key in (
                    "text_delta", "delta", "tool_name", "usage", "error", "error_message", "error_details",
                ))
            )
            item = dispatched.get("item")
            if isinstance(item, dict) and item.get("type") == "reasoning":
                item_id = item.get("id")
                key = item_id if isinstance(item_id, str) else None
                if event_type in {"item.started", "item.updated"}:
                    reasoning_started_at.setdefault(key, received_at)
                elif event_type == "item.completed":
                    began = reasoning_started_at.pop(key, previous_event_at)
                    result.reasoning_duration_ms += (received_at - began) * 1000
            previous_event_at = received_at
            consume(dispatched, result)
            error_only_terminal = (
                event_type in {"result", "error"}
                and result.failed
                and result.input_tokens == 0
                and result.output_tokens == 0
                and not result.agent_message.strip()
            )
            if not handshake and not error_only_terminal:
                last_activity = received_at
                result.saw_stream_activity = True
            if on_event is not None:
                pending = on_event(dispatched)
                if inspect.isawaitable(pending):
                    await pending

    async def read_stderr() -> None:
        assert proc.stderr is not None
        while chunk := await proc.stderr.read(65536):
            errors.append(chunk)

    async def interact() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(write_prompt())
            group.create_task(read_stdout())
            group.create_task(read_stderr())
            await proc.wait()

    task: asyncio.Task[None] | None = None
    cancel: asyncio.Task[bool] | None = None
    completed = False
    try:
        close_job = child_job(proc)
        task = asyncio.create_task(interact())
        if cancel_event is not None:
            cancel = asyncio.create_task(cancel_event.wait())
        watched = {task, cancel} if cancel is not None else {task}
        deadline = base_deadline = started + timeout_sec
        hard_deadline = base_deadline + max(0.0, active_grace_sec)
        while True:
            in_grace = deadline > base_deadline
            idle_deadline = last_activity + idle_interval if (
                idle_interval is not None and proc.returncode is None
            ) else deadline
            wait_until = min(deadline, idle_deadline)
            if in_grace:
                wait_until = min(wait_until, last_activity + 20.0)
            done, _ = await asyncio.wait(
                watched, timeout=max(0, wait_until - perf_counter()), return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                await task
                completed = True
                break
            if cancel_event is not None and cancel_event.is_set():
                result.cancelled = True
                break
            now = perf_counter()
            quiet_for = now - last_activity
            stalled = (
                idle_interval is not None and proc.returncode is None and last_activity + idle_interval <= now
                and (last_activity + idle_interval < deadline or active_grace_sec > 0)
            )
            if not stalled and now >= deadline and active_grace_sec > 0 and (
                result.saw_stream_activity and quiet_for <= 20.0 and now < hard_deadline
            ):
                deadline = min(hard_deadline, last_activity + 25.0)
                continue
            grace_expired = in_grace and quiet_for >= 20.0
            if stalled or now >= deadline or grace_expired:
                result.timed_out = True
                result.stalled = stalled
                break
    finally:
        if cancel is not None:
            cancel.cancel()
        try:
            await finish_child(proc, close_job, stop=not completed)
        finally:
            if task is not None and not task.done():
                task.cancel()
            await asyncio.gather(*(entry for entry in (task, cancel) if entry), return_exceptions=True)

    result.exit_code = proc.returncode
    result.raw_stdout = "".join(raw)
    stderr = redact_secrets(b"".join(errors).decode("utf-8", errors="replace"), wire_secrets)
    if result.stderr:
        stream_stderr = redact_secrets(result.stderr, wire_secrets)
        result.stderr = "\n".join(part for part in (stderr.rstrip(), stream_stderr) if part)
    else:
        result.stderr = stderr
    result.agent_message = redact_secrets(result.agent_message or "".join(fallback), secrets)
    result.duration_ms = (perf_counter() - started) * 1000
    return result


def _reasoning_length(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        parts = (entry.get("text") if isinstance(entry, dict) else entry for entry in value)
        return sum(len(text) for text in parts if isinstance(text, str))
    return 0


def _consume_event(event: dict[str, Any], result: CodexTurnOutput) -> None:
    match event.get("type"):
        case "thread.started":
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str):
                result.thread_id = thread_id
        case "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    result.agent_message = item["text"]
                elif item.get("type") == "reasoning":
                    result.reasoning_events_count += 1
                    result.reasoning_chars += (
                        _reasoning_length(item.get("text"))
                        or _reasoning_length(item.get("summary"))
                        or _reasoning_length(item.get("content"))
                    )
        case "turn.completed":
            usage = event.get("usage")
            if isinstance(usage, dict):
                for token_type in ("input_tokens", "cached_input_tokens", "output_tokens"):
                    value = usage.get(token_type)
                    if type(value) is int and value >= 0:
                        setattr(result, token_type, getattr(result, token_type) + value)
                candidates = [
                    usage.get("reasoning_tokens"),
                    usage.get("reasoning_output_tokens"),
                    usage.get("thoughts_token_count"),
                ]
                for key in ("output_tokens_details", "completion_tokens_details"):
                    details = usage.get(key)
                    if isinstance(details, dict):
                        candidates.append(details.get("reasoning_tokens"))
                        candidates.append(details.get("reasoning_output_tokens"))
                result.reasoning_tokens += next(
                    (value for value in candidates if type(value) is int and value >= 0), 0,
                )
        case "turn.failed":
            result.failed = True
