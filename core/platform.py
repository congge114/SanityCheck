from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_windows() -> bool:
    return sys.platform == "win32"


def build_augmented_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    windows = is_windows()
    if windows:
        env = {key.upper(): value for key, value in env.items()}
        env.update({key.upper(): value for key, value in (extra_env or {}).items()})
    else:
        env.update(extra_env or {})
    env["PYTHONUTF8"] = "1"

    additions: list[Path] = []
    if is_macos():
        home = Path.home()
        additions = [
            Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
            home / ".npm-global" / "bin", home / ".volta" / "bin", home / ".local" / "bin",
            Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin"),
            Path("/Applications/Codex.app/Contents/Resources/codex-cli/bin"),
        ]
        node_bins = [
            path for path in (home / ".nvm" / "versions" / "node").glob("*/bin")
            if path.is_dir()
            and all(part.isdecimal() for part in path.parent.name.removeprefix("v").split("."))
        ]
        additions.extend(sorted(
            node_bins,
            key=lambda path: tuple(map(int, path.parent.name.removeprefix("v").split("."))),
            reverse=True,
        ))
    elif windows:
        for variable, parts in (
            ("APPDATA", ("npm",)),
            ("LOCALAPPDATA", ("Volta", "bin")),
            ("USERPROFILE", (".local", "bin")),
        ):
            if env.get(variable):
                additions.append(Path(env[variable]).joinpath(*parts))

    delimiter = ";" if windows else os.pathsep
    entries = env.get("PATH", "").split(delimiter) if "PATH" in env else []
    entries.extend(map(str, additions))
    unique: dict[str | None, str] = {}
    for entry in entries:
        key = entry.replace("/", "\\").rstrip("\\").casefold() if windows else entry.rstrip("/")
        unique.setdefault(key if entry else None, entry)
    env["PATH"] = delimiter.join(unique.values())
    return env


def find_codex_binary(override: str | None = None) -> Path | None:
    return find_cli_binary(("codex",), override)


def find_cli_binary(names: tuple[str, ...], override: str | None = None) -> Path | None:
    path = build_augmented_env()["PATH"]
    if override:
        candidate = Path(os.path.expandvars(override)).expanduser()
        if candidate.is_file() and (is_windows() or os.access(candidate, os.X_OK)):
            return candidate.resolve()
        if candidate.name == str(candidate):
            found = shutil.which(str(candidate), path=path)
            if found:
                return Path(found).absolute()

    if is_windows():
        names = tuple(dict.fromkeys(variant for name in names for variant in (
            (name,) if Path(name).suffix else (name, f"{name}.exe", f"{name}.cmd", f"{name}.bat")
        )))
    for name in names:
        found = shutil.which(name, path=path)
        if found:
            return Path(found).absolute()
    return None


def build_subprocess_command(binary: Path, args: list[str]) -> list[str]:
    if is_windows() and binary.suffix.lower() in {".cmd", ".bat"}:
        return ["cmd.exe", "/d", "/s", "/c", str(binary), *args]
    return [str(binary), *args]


def get_subprocess_creation_kwargs() -> dict[str, Any]:
    if is_windows():
        return {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        }
    return {"start_new_session": True}


async def terminate_process_tree(
    proc: asyncio.subprocess.Process, grace_sec: float = 2.0
) -> None:
    if proc.returncode is not None:
        return

    if is_windows():
        taskkill: asyncio.subprocess.Process | None = None
        try:
            taskkill = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(proc.pid), "/T", "/F",
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                **get_subprocess_creation_kwargs(),
            )
            if await asyncio.wait_for(taskkill.wait(), timeout=max(grace_sec, 0.1)) == 0:
                return
        except (OSError, TimeoutError):
            if taskkill is not None and taskkill.returncode is None:
                try:
                    taskkill.kill()
                except (ProcessLookupError, PermissionError):
                    pass
        try:
            proc.kill()
        except (ProcessLookupError, PermissionError):
            pass
        return

    try:
        group = os.getpgid(proc.pid)
        if group == os.getpgrp():
            proc.terminate()
        else:
            os.killpg(group, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return

    deadline = asyncio.get_running_loop().time() + max(grace_sec, 0)
    while True:
        try:
            if group == os.getpgrp():
                if proc.returncode is not None:
                    return
            else:
                os.killpg(group, 0)
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                if group == os.getpgrp():
                    proc.kill()
                else:
                    os.killpg(group, signal.SIGKILL)
                return
            await asyncio.sleep(min(0.05, remaining))
        except (ProcessLookupError, PermissionError):
            return
