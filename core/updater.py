from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Literal
from unicodedata import normalize
from urllib.parse import unquote, urljoin, urlsplit
from zipfile import ZipFile

import httpx
from pydantic import BaseModel

from core.config import AppSettings, ConfigManager
from core.events import EventBus
from core.proxy_detect import ProxyDetector
from core.version import APP_VERSION, GITHUB_RELEASES_API, GITHUB_RELEASES_WEB, GITHUB_REPO, is_newer_version, normalize_version
from probe.network import _proxy_for_httpx
from probe.runners.base import redact_secrets

_MAX_DOWNLOAD = 300 * 1024 * 1024
logger = logging.getLogger(__name__)
_MAX_EXTRACTED = 1024 * 1024 * 1024
_MAX_METADATA = 4 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_UPDATE_HOSTS = {
    "github.com", "api.github.com", "objects.githubusercontent.com",
    "release-assets.githubusercontent.com", "github-releases.githubusercontent.com",
}
_REDIRECTS = {301, 302, 303, 307, 308}
_ACTIVE_STATES = {"downloading", "verifying", "extracting", "installing"}
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
}


class UpdateStatus(BaseModel):
    current_version: str = APP_VERSION
    state: Literal[
        "idle", "checking", "available", "up_to_date", "downloading",
        "verifying", "extracting", "installing", "error",
    ] = "idle"
    update_available: bool = False
    can_self_update: bool = False
    self_update_reason: str | None = None
    latest_version: str | None = None
    release_name: str | None = None
    release_url: str | None = None
    release_notes: str | None = None
    published_at: str | None = None
    asset_name: str | None = None
    asset_url: str | None = None
    asset_size: int | None = None
    asset_sha256: str | None = None
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    progress_percent: float | None = None
    checked_at: str | None = None
    error: str | None = None
    ignored: bool = False


@dataclass(frozen=True)
class InstallTarget:
    supported: bool
    kind: str
    target_path: Path | None
    executable_path: Path | None
    writable: bool
    reason: str | None


def _is_allowed_update_url(url: str) -> bool:
    if not isinstance(url, str) or any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https"
            and parsed.username is None
            and parsed.password is None
            and "\\" not in parsed.netloc
            and parsed.port in {None, 443}
            and (host in _UPDATE_HOSTS or (host.endswith(".githubusercontent.com") and not host.startswith(".")))
        )
    except ValueError:
        return False


def expected_asset_name(system: str | None = None, machine: str | None = None) -> str | None:
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    if system == "darwin" and machine in {"arm64", "aarch64"}:
        return "SanityCheck-macOS-arm64.zip"
    if system in {"win32", "windows"} and machine in {"amd64", "x86_64", "x64"}:
        return "SanityCheck-Windows-x64.zip"
    return None


def _is_writable(directory: Path) -> bool:
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".sanitycheck-write-"):
            pass
    except OSError:
        return False
    return True


def detect_install_target(
    executable: str | Path | None = None, frozen: bool | None = None, system: str | None = None,
) -> InstallTarget:
    executable_path = Path(executable or sys.executable).absolute()
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    if not frozen:
        return InstallTarget(False, "source", None, executable_path, False, "源码运行暂不支持应用内更新")
    system = (system or platform.system()).lower()
    if system == "darwin":
        for parent in executable_path.parents:
            macos_dir = parent / "Contents" / "MacOS"
            if parent.suffix.lower() == ".app" and executable_path.is_relative_to(macos_dir) and macos_dir.is_dir():
                if "AppTranslocation" in executable_path.parts:
                    return InstallTarget(False, "macos_app", parent, executable_path, False, "请将应用拖入「应用程序」后重新打开")
                writable = _is_writable(parent.parent)
                return InstallTarget(
                    writable, "macos_app", parent, executable_path, writable,
                    None if writable else "应用所在目录不可写",
                )
        return InstallTarget(False, "macos_app", None, executable_path, False, "未找到应用包")
    if system in {"win32", "windows"}:
        directory = executable_path.parent
        if not (directory / "SanityCheck.exe").is_file():
            return InstallTarget(False, "windows_dir", directory, executable_path, False, "未找到 SanityCheck.exe")
        writable = _is_writable(directory)
        return InstallTarget(
            writable, "windows_dir", directory, executable_path, writable,
            None if writable else "应用目录不可写",
        )
    return InstallTarget(False, "unsupported", None, executable_path, False, "此平台不支持应用内更新")


def _zip_parts(name: str) -> tuple[str, ...]:
    parts = tuple(part for part in name.split("/") if part not in {"", "."})
    if (
        not parts or name.startswith("/") or "\\" in name or "\0" in name
        or any(part == ".." or ":" in part for part in parts)
    ):
        raise ValueError("Unsafe ZIP member path")
    return parts


def _path_key(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(normalize("NFD", part).casefold() for part in parts)


def validate_zip_archive(archive_path: Path, *, allow_symlinks: bool) -> None:
    members: dict[tuple[str, ...], bool] = {}
    symlinks: dict[tuple[str, ...], str] = {}
    with ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if sum(entry.file_size for entry in entries) > _MAX_EXTRACTED:
            raise ValueError("ZIP exceeds the 1 GiB extraction limit")
        for entry in entries:
            parts = _zip_parts(entry.orig_filename)
            if not allow_symlinks and any(
                part.endswith((" ", ".")) or part.split(".", 1)[0].rstrip().upper() in _WINDOWS_DEVICES
                or any(char in '<>"|?*' or ord(char) < 32 for char in part)
                for part in parts
            ):
                raise ValueError("Unsafe Windows ZIP member path")
            key = _path_key(parts)
            if key in members:
                raise ValueError("Duplicate ZIP member path")
            members[key] = entry.is_dir()
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if mode == stat.S_IFLNK:
                if not allow_symlinks or entry.is_dir() or entry.file_size > 4096:
                    raise ValueError("Unsupported ZIP symlink")
                with archive.open(entry) as link:
                    symlinks[key] = link.read(4097).decode("utf-8")
            elif mode not in {0, stat.S_IFREG, stat.S_IFDIR}:
                raise ValueError("Unsupported ZIP member type")
    for key in members:
        if any(members.get(key[:length]) is False for length in range(1, len(key))):
            raise ValueError("ZIP member descends through a file or symlink")
    for key, target in symlinks.items():
        resolved = list(key[:-1])
        pending = target.split("/")
        followed = 0
        while pending:
            part = pending.pop(0)
            if part in {"", "."}:
                continue
            if part == "..":
                if not resolved:
                    raise ValueError("ZIP symlink escapes the extraction directory")
                resolved.pop()
                continue
            resolved.extend(_path_key((part,)))
            if nested := symlinks.get(tuple(resolved)):
                resolved.pop()
                pending = nested.split("/") + pending
                followed += 1
                if followed > 40:
                    raise ValueError("ZIP has a symlink loop")
        if not target or target.startswith("/") or "\\" in target or "\0" in target or ":" in target:
            raise ValueError("Unsafe ZIP symlink target")


def extract_verified_archive(archive_path: Path, extract_dir: Path, *, target_kind: str) -> Path:
    macos = target_kind == "macos_app"
    if not macos and target_kind != "windows_dir":
        raise ValueError("Unsupported update install target")
    validate_zip_archive(archive_path, allow_symlinks=macos)
    extract_dir.mkdir(parents=True, exist_ok=True)
    if any(extract_dir.iterdir()):
        raise ValueError("Update extraction directory must be empty")
    root = extract_dir.resolve()
    if macos:
        subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive_path), str(root)],
            check=True, capture_output=True,
        )
        app = root / "SanityCheck.app"
        executable = app / "Contents" / "MacOS" / "SanityCheck"
        if app.is_symlink() or not executable.is_file() or not executable.resolve().is_relative_to(app):
            raise ValueError("ZIP is missing the macOS application executable")
        return app
    with ZipFile(archive_path) as archive:
        for entry in archive.infolist():
            destination = root.joinpath(*_zip_parts(entry.filename)).resolve()
            if not destination.is_relative_to(root):
                raise ValueError("ZIP member escapes the extraction directory")
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output)
    for directory in (root, root / "SanityCheck"):
        if (directory / "SanityCheck.exe").is_file() and (
            (directory / "_internal").is_dir()
            or any(item.is_file() and item.suffix.lower() in {".dll", ".pyd"} for item in directory.iterdir())
        ):
            return directory
    raise ValueError("ZIP is missing the Windows application or its dependencies")


def build_macos_updater_script(
    target_path: Path, extracted_path: Path, staging_dir: Path, pid: int,
) -> str:
    return f"""#!/bin/sh
set -eu
TARGET_APP={shlex.quote(str(target_path))}
SOURCE_APP={shlex.quote(str(extracted_path))}
STAGING={shlex.quote(str(staging_dir))}
BACKUP="$TARGET_APP.sanitycheck-backup.$$"
PID={int(pid)}
trap 'rm -f -- "$0"' EXIT
count=0
while kill -0 "$PID" 2>/dev/null; do
    [ "$count" -lt 150 ] || exit 1
    sleep 0.2
    count=$((count + 1))
done
[ ! -e "$BACKUP" ] && [ ! -L "$BACKUP" ] || exit 1
PREPARED=$(mktemp -d "$(dirname "$TARGET_APP")/.sanitycheck-update.XXXXXXXX")
trap 'rm -rf -- "$PREPARED"; rm -f -- "$0"' EXIT
/usr/bin/ditto "$SOURCE_APP" "$PREPARED/SanityCheck.app"
mv -- "$TARGET_APP" "$BACKUP"
if ! mv -- "$PREPARED/SanityCheck.app" "$TARGET_APP"; then
    mv -- "$BACKUP" "$TARGET_APP"
    /usr/bin/open "$TARGET_APP"
    exit 1
fi
/usr/bin/xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true
rm -rf -- "$BACKUP" "$STAGING"
/usr/bin/open "$TARGET_APP"
"""


def build_windows_updater_script(
    target_path: Path, extracted_path: Path, staging_dir: Path, pid: int,
) -> str:
    target, source, staging = ("'" + str(path).replace("'", "''") + "'" for path in (
        target_path, extracted_path, staging_dir,
    ))
    return f"""$ErrorActionPreference = 'Stop'
$target = {target}
$source = {source}
$staging = {staging}
$oldPid = {int(pid)}
$backup = "$target.sanitycheck-backup-$PID"
function Write-Step([string]$msg) {{
    Write-Output ("[updater " + (Get-Date -Format 'o') + "] " + $msg)
}}
function Copy-App([string]$from, [string]$to) {{
    & robocopy.exe $from $to /E /XJ /R:1 /W:1 | Out-Host
    if ($LASTEXITCODE -ge 8) {{ throw "robocopy failed: $LASTEXITCODE" }}
}}
try {{
    Write-Step "started pid=$PID waiting oldPid=$oldPid target=$target"
    if (Get-Process -Id $oldPid -ErrorAction SilentlyContinue) {{
        Wait-Process -Id $oldPid -Timeout 30 -ErrorAction SilentlyContinue
        if (Get-Process -Id $oldPid -ErrorAction SilentlyContinue) {{ throw 'Application did not exit' }}
    }}
    Write-Step "oldPid=$oldPid exited"
    Start-Sleep -Milliseconds 800
    Set-Location -LiteralPath $staging
    if (Test-Path -LiteralPath $backup) {{ throw 'An update backup already exists' }}
    $prepared = Join-Path (Split-Path -Parent $target) ('.sanitycheck-update-' + [guid]::NewGuid())
    try {{
        $directoryMoved = $false
        try {{
            Write-Step "copying extracted files to $prepared"
            Copy-App $source $prepared
            for ($attempt = 1; $attempt -le 5; $attempt++) {{
                try {{
                    Move-Item -LiteralPath $target -Destination $backup
                    $directoryMoved = $true
                    Write-Step "moved target to backup on attempt $attempt"
                    break
                }} catch {{
                    if ($attempt -eq 5 -or (Test-Path -LiteralPath $backup)) {{ throw }}
                    Write-Step "target busy on attempt $attempt, retrying..."
                    Start-Sleep -Milliseconds 600
                }}
            }}
        }} catch {{
            Write-Step "directory swap unavailable, falling back to in-place replace: $($_.Exception.Message)"
            if (Test-Path -LiteralPath $backup) {{ throw }}
        }}
        if ($directoryMoved) {{
            try {{
                Move-Item -LiteralPath $prepared -Destination $target
                Write-Step "launching updated SanityCheck.exe"
                Start-Process -FilePath (Join-Path $target 'SanityCheck.exe') -WorkingDirectory $target
            }} catch {{
                Write-Step "swap failed, rolling back backup: $($_.Exception.Message)"
                if (Test-Path -LiteralPath $target) {{
                    Remove-Item -LiteralPath $target -Recurse -Force
                }}
                Move-Item -LiteralPath $backup -Destination $target
                throw
            }}
            Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue
        }} else {{
            $innerBackup = Join-Path $target ('.sanitycheck-backup-' + [guid]::NewGuid())
            New-Item -ItemType Directory -Path $innerBackup | Out-Null
            $oldItems = @(Get-ChildItem -LiteralPath $target -Force | Where-Object {{ $_.FullName -ne $innerBackup }})
            $moved = @()
            $replacing = $false
            try {{
                foreach ($item in $oldItems) {{
                    Move-Item -LiteralPath $item.FullName -Destination $innerBackup
                    $moved += $item
                }}
                $replacing = $true
                Copy-App $source $target
                Write-Step "launching updated SanityCheck.exe (in-place)"
                Start-Process -FilePath (Join-Path $target 'SanityCheck.exe') -WorkingDirectory $target
            }} catch {{
                Write-Step "in-place replace failed, rolling back: $($_.Exception.Message)"
                if ($replacing) {{
                    Get-ChildItem -LiteralPath $target -Force |
                        Where-Object {{ $_.FullName -ne $innerBackup }} |
                        Remove-Item -Recurse -Force
                }}
                foreach ($item in $moved) {{
                    Move-Item -LiteralPath (Join-Path $innerBackup $item.Name) -Destination $target
                }}
                Remove-Item -LiteralPath $innerBackup -Force
                throw
            }}
            Remove-Item -LiteralPath $innerBackup -Recurse -Force -ErrorAction SilentlyContinue
        }}
        Write-Step "update completed"
    }} finally {{
        if (Test-Path -LiteralPath $prepared) {{ Remove-Item -LiteralPath $prepared -Recurse -Force -ErrorAction SilentlyContinue }}
    }}
}} finally {{
    Set-Location -LiteralPath (Split-Path -Parent $staging)
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
}}
"""


def launch_update_helper(target: InstallTarget, extracted_path: Path, staging_dir: Path) -> Path:
    if not target.supported or target.target_path is None:
        raise ValueError("Unsupported update install target")
    options = {"close_fds": True, "cwd": staging_dir.parent, "stdin": subprocess.DEVNULL}
    windows = target.kind == "windows_dir"
    if windows:
        script = staging_dir.parent / f"apply-{staging_dir.name}.ps1"
        content = build_windows_updater_script(target.target_path, extracted_path, staging_dir, os.getpid())
        script.write_text(content, encoding="utf-8-sig")
        command = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", str(script),
        ]
        # Do not combine DETACHED_PROCESS with CREATE_NO_WINDOW: on Windows CUI powershell.exe
        # exits immediately with code 0 before executing line 1 when DETACHED_PROCESS is set.
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    elif target.kind == "macos_app":
        script = staging_dir.parent / f"apply-{staging_dir.name}.sh"
        content = build_macos_updater_script(target.target_path, extracted_path, staging_dir, os.getpid())
        with os.fdopen(os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700), "w", encoding="utf-8") as file:
            file.write(content)
        command = ["/bin/sh", str(script)]
        options["start_new_session"] = True
    else:
        raise ValueError("Unsupported update install target")
    with (staging_dir.parent / "updater.log").open("ab") as log:
        subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **options)
    return script


@asynccontextmanager
async def _update_response(client: httpx.AsyncClient, url: str) -> AsyncIterator[httpx.Response]:
    for hop in range(6):
        if not _is_allowed_update_url(url):
            raise ValueError("Update URL is outside the GitHub allowlist")
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.status_code not in _REDIRECTS:
                response.raise_for_status()
                yield response
                return
            location = response.headers.get("location")
            if not location or any(char.isspace() or ord(char) < 32 for char in location):
                raise ValueError("Invalid update redirect")
            if hop == 5:
                raise ValueError("Too many update redirects")
            url = urljoin(str(response.url), location)


async def _read_metadata(client: httpx.AsyncClient, url: str) -> bytes:
    content = bytearray()
    async with _update_response(client, url) as response:
        async for chunk in response.aiter_bytes(64 * 1024):
            if len(content) + len(chunk) > _MAX_METADATA:
                raise ValueError("Update metadata is too large")
            content.extend(chunk)
    return bytes(content)


def _text(data: dict, key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) else None


def _listed_digest(checksums: bytes, asset_name: str) -> str | None:
    for line in checksums.decode("utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?(.+)", line.strip())
        if match and match[2] == asset_name:
            return match[1].lower()
    return None


def _error_text(exc: Exception, settings: AppSettings | None, secrets: set[str]) -> str:
    known = set(secrets)
    if settings is not None:
        for key in (
            settings.openai_api_key, settings.judge_api_key,
            os.getenv(settings.openai_api_key_env), os.getenv(settings.judge_api_key_env),
        ):
            if key:
                known.add(key)
    message = str(exc) or type(exc).__name__
    # The transport can report a proxy URL before detection returns its details.
    message = re.sub(r"(://)[^/\s@]+@", r"\1[redacted]@", message)
    return redact_secrets(message, sorted(known, key=len, reverse=True))


class AppUpdater:
    def __init__(
        self, data_dir: Path, config: ConfigManager, event_bus: EventBus | None = None, *,
        current_version: str = APP_VERSION, repo: str = GITHUB_REPO,
        client_factory: Callable[..., httpx.AsyncClient] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir).absolute()
        self._config = config
        self._event_bus = event_bus
        self._current_version = current_version
        self._repo = repo
        self._client_factory = client_factory or httpx.AsyncClient
        self._status = UpdateStatus(current_version=current_version)
        self._checked_at: float | None = None
        self._lock = asyncio.Lock()
        self._install_task: asyncio.Task[None] | None = None
        self._closed = False

    def get_status(self) -> UpdateStatus:
        return self._status.model_copy()

    def is_installing(self) -> bool:
        task = self._install_task
        return (task is not None and not task.done()) or self._status.state in _ACTIVE_STATES

    async def _publish(self) -> None:
        if self._event_bus is not None:
            await self._event_bus.publish("update.status", self._status.model_dump(mode="json"))

    async def _change(self, **updates) -> None:
        self._status = self._status.model_copy(update=updates)
        await self._publish()

    async def _client(self, settings: AppSettings, secrets: set[str]) -> httpx.AsyncClient:
        self._remember_proxy(settings.proxy_override, secrets)
        route = await asyncio.to_thread(ProxyDetector().detect, settings.proxy_override)
        self._remember_proxy(route.proxy_url, secrets)
        return self._client_factory(
            proxy=_proxy_for_httpx(route.proxy_url), trust_env=False, follow_redirects=False,
            timeout=30, headers={
                "Accept": "application/vnd.github+json",
                "Accept-Encoding": "identity",
                "User-Agent": f"SanityCheck/{self._current_version}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    @staticmethod
    def _remember_proxy(url: str | None, secrets: set[str]) -> None:
        if url and "@" in url:
            secrets.add(url)
            try:
                parsed = urlsplit(url if "://" in url else "//" + url)
            except ValueError:
                return
            for value in (parsed.username, parsed.password):
                if value:
                    secrets.update((value, unquote(value)))

    async def check_for_updates(self, force: bool = False) -> UpdateStatus:
        if self._status.state in _ACTIVE_STATES:
            return self.get_status()
        async with self._lock:
            if self._closed or self._status.state in _ACTIVE_STATES:
                return self.get_status()
            if not force and self._checked_at is not None and monotonic() - self._checked_at < 300:
                return self.get_status()
            self._checked_at = None
            self._status = UpdateStatus(current_version=self._current_version, state="checking")
            await self._publish()
            settings = None
            secrets: set[str] = set()
            try:
                settings = await asyncio.to_thread(self._config.load)
                async with await self._client(settings, secrets) as client:
                    status = await self._release_status(client, settings, secrets)
                self._status = status
                self._checked_at = monotonic()
            except asyncio.CancelledError:
                self._status = UpdateStatus(current_version=self._current_version)
                raise
            except Exception as exc:
                self._status = UpdateStatus(
                    current_version=self._current_version, state="error",
                    error=_error_text(exc, settings, secrets),
                )
            await self._publish()
            return self.get_status()

    async def _release_status(
        self, client: httpx.AsyncClient, settings: AppSettings, secrets: set[str],
    ) -> UpdateStatus:
        api_url = GITHUB_RELEASES_API if self._repo == GITHUB_REPO else f"https://api.github.com/repos/{self._repo}/releases/latest"
        try:
            release = json.loads(await _read_metadata(client, api_url))
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code in {403, 429}:
                return await self._web_release_status(client, settings, secrets)
            raise
        if not isinstance(release, dict):
            raise ValueError("Invalid GitHub release metadata")
        status = UpdateStatus(
            current_version=self._current_version, state="up_to_date",
            checked_at=datetime.now(timezone.utc).isoformat(),
        )
        if release.get("draft") or release.get("prerelease"):
            return status
        version = normalize_version(release.get("tag_name"))
        if version is None:
            raise ValueError("Invalid GitHub release version")
        status.latest_version = version
        if not is_newer_version(version, self._current_version):
            return status
        status.state = "available"
        status.update_available = True
        status.ignored = version == normalize_version(settings.ignored_update_version)
        status.release_name = _text(release, "name")
        release_url = _text(release, "html_url")
        status.release_url = (
            release_url if _is_allowed_update_url(release_url)
            else (GITHUB_RELEASES_WEB if self._repo == GITHUB_REPO else f"https://github.com/{self._repo}/releases/latest")
        )
        notes = _text(release, "body")
        status.release_notes = notes[:4000] if notes else None
        status.published_at = _text(release, "published_at")
        asset_name = expected_asset_name()
        assets = release.get("assets") or []
        assets = [asset for asset in assets if isinstance(asset, dict)] if isinstance(assets, list) else []
        asset = next((asset for asset in assets if asset.get("name") == asset_name), None) if asset_name else None
        if asset is None:
            status.self_update_reason = "此平台没有可用的更新安装包"
            return status
        status.asset_name = asset_name
        url = _text(asset, "browser_download_url")
        if not _is_allowed_update_url(url):
            status.self_update_reason = "更新下载地址不在 GitHub 白名单内"
            return status
        status.asset_url = url
        size = asset.get("size")
        if type(size) is int and size > 0:
            status.asset_size = size
        digest = _text(asset, "digest") or ""
        if digest.startswith("sha256:") and _SHA256.fullmatch(digest[7:]):
            status.asset_sha256 = digest[7:].lower()
        else:
            checksum_asset = next((asset for asset in assets if asset.get("name") == "SHA256SUMS.txt"), {})
            checksum_url = _text(checksum_asset, "browser_download_url")
            if _is_allowed_update_url(checksum_url):
                try:
                    status.asset_sha256 = _listed_digest(await _read_metadata(client, checksum_url), asset_name)
                except (ValueError, httpx.HTTPError) as exc:
                    status.self_update_reason = _error_text(exc, settings, secrets)
                    return status
        if status.asset_sha256 is None:
            status.self_update_reason = "此安装包缺少有效的 SHA-256 摘要"
            return status
        if status.asset_size is not None and status.asset_size > _MAX_DOWNLOAD:
            status.self_update_reason = "更新安装包超过 300 MiB"
            return status
        target = await asyncio.to_thread(detect_install_target)
        status.can_self_update = target.supported
        status.self_update_reason = target.reason
        return status

    async def _web_release_status(
        self, client: httpx.AsyncClient, settings: AppSettings, secrets: set[str],
    ) -> UpdateStatus:
        web_latest = GITHUB_RELEASES_WEB if self._repo == GITHUB_REPO else f"https://github.com/{self._repo}/releases/latest"
        if not _is_allowed_update_url(web_latest):
            raise ValueError("Update URL is outside the GitHub allowlist")
        response = await client.get(web_latest, follow_redirects=False)
        status = UpdateStatus(
            current_version=self._current_version, state="up_to_date",
            checked_at=datetime.now(timezone.utc).isoformat(),
        )
        if response.status_code not in _REDIRECTS:
            response.raise_for_status()
            return status
        location = response.headers.get("location")
        if not location or any(char.isspace() or ord(char) < 32 for char in location):
            raise ValueError("Invalid update redirect")
        redirected = urljoin(str(response.url), location)
        if not _is_allowed_update_url(redirected):
            raise ValueError("Update URL is outside the GitHub allowlist")
        match = re.search(r"/releases/tag/([^/?#]+)$", urlsplit(redirected).path)
        if match is None:
            return status
        raw_tag = unquote(match[1])
        if any(char in raw_tag for char in ("/", "\\", "\0")) or ".." in raw_tag:
            raise ValueError("Invalid GitHub release version")
        version = normalize_version(raw_tag)
        if version is None:
            raise ValueError("Invalid GitHub release version")
        status.latest_version = version
        if not is_newer_version(version, self._current_version):
            return status
        status.state = "available"
        status.update_available = True
        status.ignored = version == normalize_version(settings.ignored_update_version)
        status.release_name = f"SanityCheck {raw_tag}"
        status.release_url = redirected
        asset_name = expected_asset_name()
        if not asset_name:
            status.self_update_reason = "此平台没有可用的更新安装包"
            return status
        status.asset_name = asset_name
        download_base = f"https://github.com/{self._repo}/releases/download/{raw_tag}"
        asset_url = f"{download_base}/{asset_name}"
        checksum_url = f"{download_base}/SHA256SUMS.txt"
        if not _is_allowed_update_url(asset_url) or not _is_allowed_update_url(checksum_url):
            status.self_update_reason = "更新下载地址不在 GitHub 白名单内"
            return status
        status.asset_url = asset_url
        try:
            checksums = await _read_metadata(client, checksum_url)
            status.asset_sha256 = _listed_digest(checksums, asset_name)
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                status.self_update_reason = "此安装包缺少有效的 SHA-256 摘要"
                return status
            status.self_update_reason = _error_text(exc, settings, secrets)
            return status
        except (ValueError, httpx.HTTPError) as exc:
            status.self_update_reason = _error_text(exc, settings, secrets)
            return status
        if status.asset_sha256 is None:
            status.self_update_reason = "此安装包缺少有效的 SHA-256 摘要"
            return status
        target = await asyncio.to_thread(detect_install_target)
        status.can_self_update = target.supported
        status.self_update_reason = target.reason
        return status

    async def start_install(self, on_ready_to_restart: Callable[[], None] | None = None) -> UpdateStatus:
        async with self._lock:
            status = self.get_status()
            if status.state in _ACTIVE_STATES:
                return status
            if self._closed or not (
                status.update_available and status.can_self_update and status.asset_url and status.asset_sha256
            ):
                raise ValueError("没有可用的应用内更新")
            self._status = status.model_copy(update={
                "state": "downloading", "error": None, "downloaded_bytes": 0,
                "total_bytes": status.asset_size, "progress_percent": 0.0,
            })
            try:
                await self._publish()
                if self._closed:
                    raise ValueError("更新服务已关闭")
                self._install_task = asyncio.create_task(self._install(status, on_ready_to_restart))
            except (Exception, asyncio.CancelledError):
                self._status = status
                raise

            def restore_if_cancelled(task: asyncio.Task) -> None:
                # A task cancelled before its first step never enters _install's cleanup.
                if task is self._install_task and task.cancelled() and self._status.state == "downloading":
                    self._status = status

            self._install_task.add_done_callback(restore_if_cancelled)
            return self.get_status()

    async def _download(
        self, client: httpx.AsyncClient, status: UpdateStatus, archive: Path,
    ) -> str:
        assert status.asset_url is not None
        digest = hashlib.sha256()
        downloaded = reported = 0
        last_report = monotonic()
        async with _update_response(client, status.asset_url) as response:
            content_length = response.headers.get("content-length")
            total = int(content_length) if content_length and content_length.isdecimal() else status.asset_size
            if total is not None and total > _MAX_DOWNLOAD:
                raise ValueError("Update download exceeds 300 MiB")
            with archive.open("xb") as output:
                async for chunk in response.aiter_bytes(64 * 1024):
                    downloaded += len(chunk)
                    if downloaded > _MAX_DOWNLOAD:
                        raise ValueError("Update download exceeds 300 MiB")
                    digest.update(chunk)
                    output.write(chunk)
                    now = monotonic()
                    if downloaded - reported >= 256 * 1024 or now - last_report >= 0.15:
                        await self._change(
                            downloaded_bytes=downloaded, total_bytes=total,
                            progress_percent=min(downloaded / total * 100, 100) if total else None,
                        )
                        reported, last_report = downloaded, now
        await self._change(
            state="verifying", downloaded_bytes=downloaded, total_bytes=total,
            progress_percent=min(downloaded / total * 100, 100) if total else None,
        )
        return digest.hexdigest()

    async def _install(self, status: UpdateStatus, restart: Callable[[], None] | None) -> None:
        staging: Path | None = None
        helper_started = False
        settings = None
        secrets: set[str] = set()
        try:
            target = await asyncio.to_thread(detect_install_target)
            if not target.supported:
                raise ValueError(target.reason or "不支持应用内更新")
            updates = self._data_dir / "updates"
            updates.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix="staging-", dir=updates))
            archive = staging / "update.zip"
            settings = await asyncio.to_thread(self._config.load)
            async with await self._client(settings, secrets) as client:
                digest = await self._download(client, status, archive)
            if not hmac.compare_digest(digest, status.asset_sha256 or ""):
                raise ValueError("Update SHA-256 checksum mismatch")
            await self._change(state="extracting", progress_percent=100.0)
            extraction = asyncio.create_task(asyncio.to_thread(
                extract_verified_archive, archive, staging / "extracted", target_kind=target.kind,
            ))
            try:
                extracted = await asyncio.shield(extraction)
            except asyncio.CancelledError:
                # Repeated cancellation must not detach the worker while it still writes staging.
                finished = asyncio.gather(extraction, return_exceptions=True)
                while not finished.done():
                    try:
                        await asyncio.shield(finished)
                    except asyncio.CancelledError:
                        continue
                raise
            launch_update_helper(target, extracted, staging)
            helper_started = True
        except asyncio.CancelledError:
            if not helper_started:
                await self._change(
                    state="available", downloaded_bytes=0, total_bytes=status.asset_size, progress_percent=None,
                )
            raise
        except Exception as exc:
            await self._change(state="error", error=_error_text(exc, settings, secrets))
            return
        finally:
            if staging is not None and not helper_started:
                await asyncio.to_thread(shutil.rmtree, staging, ignore_errors=True)

        # Helper process is live and owns `staging`; never delete `staging` on post-launch failure.
        try:
            await self._change(state="installing")
            await asyncio.sleep(0.25)
            if restart is not None:
                restart()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error_msg = _error_text(exc, settings, secrets)
            logger.warning("Post-launch update handoff failed while helper is running: %s", error_msg)
            self._status = self._status.model_copy(update={"state": "error", "error": error_msg})
            try:
                await self._publish()
            except Exception:
                logger.debug("Failed to publish post-launch updater error status", exc_info=True)

    async def set_ignored_version(self, version: str | None) -> UpdateStatus:
        async with self._lock:
            settings = await asyncio.to_thread(self._config.update, {"ignored_update_version": version})
            latest = self._status.latest_version
            await self._change(ignored=latest is not None and (
                latest == settings.ignored_update_version
                or latest == normalize_version(settings.ignored_update_version)
            ))
            if self._event_bus is not None:
                await self._event_bus.publish("config.updated", self._config.public_dump(settings))
            return self.get_status()

    async def close(self) -> None:
        self._closed = True
        task = self._install_task
        if task is not None and not task.done() and self._status.state != "installing":
            if not task.cancelling():
                task.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
