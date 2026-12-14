from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

_MACOS_PATHS_FILE = Path("/etc/paths")
_MACOS_PATHS_DIR = Path("/etc/paths.d")
_BUNDLE_CLI_DIRS = (
    Path("Contents/Resources/codex-cli/bin"), Path("Contents/Helpers"),
    Path("Contents/Resources/bin"), Path("Contents/Resources/runtime/cli/bin"), Path("Contents/MacOS"),
)


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_windows() -> bool:
    return sys.platform == "win32"


def _macos_system_paths() -> list[Path]:
    try:
        sources = [_MACOS_PATHS_FILE, *sorted(_MACOS_PATHS_DIR.iterdir())]
    except OSError:
        sources = [_MACOS_PATHS_FILE]
    directories = []
    for source in sources:
        try:
            if not source.is_file():
                continue
            for line in source.read_text(encoding="utf-8").splitlines():
                candidate = Path(line.strip())
                if candidate.is_absolute() and candidate.is_dir():
                    directories.append(candidate)
        except (OSError, ValueError):
            continue
    return directories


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
            *_macos_system_paths(),
            Path("/opt/homebrew/bin"), Path("/opt/homebrew/sbin"), Path("/usr/local/bin"),
            *(home / entry for entry in (
                ".local/bin", ".claude/local", ".npm-global/bin", ".volta/bin", ".bun/bin", "Library/pnpm",
                ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin",
                ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm",
                ".pnpm-global/bin", ".yarn/bin", ".cargo/bin", ".asdf/shims", ".mise/shims", ".fnm/current/bin",
            )),
            Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin"),
            Path("/Applications/Codex.app/Contents/Resources/codex-cli/bin"),
            Path("/Applications/Gemini.app/Contents/Helpers"),
            Path("/Applications/Antigravity.app/Contents/Resources/bin"),
            Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin"),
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
            ("USERPROFILE", (".claude", "local")),
            ("LOCALAPPDATA", ("agy", "bin")),
            ("LOCALAPPDATA", ("Programs", "Antigravity", "bin")),
            ("LOCALAPPDATA", ("Programs", "Antigravity")),
            ("LOCALAPPDATA", ("Antigravity", "bin")),
            ("LOCALAPPDATA", ("Programs", "DeepSeek Harness", "resources", "runtime", "cli", "bin")),
            ("LOCALAPPDATA", ("pnpm",)),
            ("APPDATA", ("pnpm",)),
            ("USERPROFILE", (".dsh", "dsh-runtimes", "dsh-primary-runtime", "dependencies", "node")),
            ("USERPROFILE", (".dsh", "dsh-runtimes", "dsh-primary-runtime", "dependencies", "pnpm")),
            ("USERPROFILE", (".bun", "bin")),
            ("USERPROFILE", (".cargo", "bin")),
            ("USERPROFILE", ("scoop", "shims")),
            ("LOCALAPPDATA", ("Microsoft", "WinGet", "Links")),
            ("NVM_SYMLINK", ()),
            ("PROGRAMFILES", ("nodejs",)),
            ("LOCALAPPDATA", ("Programs", "nodejs")),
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


def _cli_names(names: tuple[str, ...], windows: bool) -> tuple[str, ...]:
    if not windows:
        return names
    return tuple(dict.fromkeys(variant for name in names for variant in (
        (name,) if Path(name).suffix else (name, f"{name}.exe", f"{name}.cmd", f"{name}.bat")
    )))


def _which_cli(names: tuple[str, ...], path: str, *, windows: bool = False) -> Path | None:
    if windows and os.pathsep != ";":
        path = os.pathsep.join(entry for entry in path.split(";") if entry)
    for name in names:
        if found := shutil.which(name, path=path):
            return Path(found).absolute()
    return None


def _executable(path: Path, windows: bool) -> bool:
    return path.is_file() and (windows or os.access(path, os.X_OK))


def find_cli_binary(names: tuple[str, ...], override: str | None = None) -> Path | None:
    windows, macos = is_windows(), is_macos()
    names = _cli_names(names, windows)
    entered = (override or "").strip()
    if len(entered) >= 2 and entered[0] in {"'", '"'} and entered[-1] == entered[0]:
        entered = entered[1:-1]
    if not entered:
        return _which_cli(names, build_augmented_env()["PATH"], windows=windows)
    if "\x00" in entered:
        return None

    try:
        candidate = Path(os.path.expandvars(entered)).expanduser()
        if not windows and "\\" in entered and not candidate.exists():
            # Finder/terminal drag-and-drop may escape spaces instead of quoting the path.
            parts = shlex.split(entered)
            if len(parts) == 1:
                candidate = Path(os.path.expandvars(parts[0])).expanduser()
        bundle = None
        if macos:
            bundle = next((parent for parent in candidate.parents if parent.suffix.casefold() == ".app"
                           and candidate.relative_to(parent).parts[:2] == ("Contents", "MacOS")), None)
            if candidate.suffix.casefold() == ".app":
                bundle = candidate
        windows_desktop = windows and candidate.name.casefold() == "antigravity.exe" and "agy" in names
        root = bundle or (candidate.parent if windows_desktop else candidate)
        if bundle is not None or windows_desktop or candidate.is_dir():
            directories = (root, *(root / subdir for subdir in _BUNDLE_CLI_DIRS)) if macos else (
                (root, root / "bin") if windows_desktop else (root,)
            )
            antigravity = windows_desktop or (bundle is not None and bundle.name.casefold() == "antigravity.app")
            search_names = _cli_names(("agy",), windows) if antigravity and "agy" in names else names
            for directory in directories:
                for name in search_names:
                    binary = directory / name
                    if _executable(binary, windows):
                        return binary.resolve()
            if antigravity and "agy" in names:
                locations = [Path.home() / ".local/bin"]
                if macos:
                    locations.append(Path("/Applications/Gemini.app/Contents/Helpers"))
                for directory in locations:
                    for name in search_names:
                        binary = directory / name
                        if _executable(binary, windows):
                            return binary.resolve()
                return _which_cli(search_names, build_augmented_env()["PATH"], windows=windows)
            return None
        if _executable(candidate, windows):
            return candidate.resolve()
        if not any(separator in entered for separator in ("/", "\\")) and str(candidate) == entered:
            return _which_cli(_cli_names((entered,), windows), build_augmented_env()["PATH"], windows=windows)
    except (OSError, RuntimeError, ValueError):
        return None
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
