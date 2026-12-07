from __future__ import annotations

import asyncio
import hashlib
import os
import stat
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.routes import AppServices, router
from core import updater
from core.config import AppSettings, ConfigManager
from core.updater import AppUpdater, InstallTarget
from core.version import is_newer_version, normalize_version, parse_version

ASSET_NAME = "SanityCheck-Windows-x64.zip"
ASSET_URL = f"https://github.com/congge114/SanityCheck/releases/download/v9.9.0/{ASSET_NAME}"
SUM_URL = "https://github.com/congge114/SanityCheck/releases/download/v9.9.0/SHA256SUMS.txt"
DIGEST = "a" * 64


def test_semver():
    assert normalize_version(" V3.5.0-rc.1+package.1 ") == "3.5.0-rc.1"
    assert parse_version("v3.5.0-rc.10") == (3, 5, 0, 0, ((1, "rc"), (0, 10)))
    assert is_newer_version("3.5.0", "3.5.0-rc.10")
    assert is_newer_version("3.5.0-rc.10", "3.5.0-rc.9")
    assert is_newer_version("3.5.0-rc.alpha", "3.5.0-rc.10")
    assert not is_newer_version("3.4.2+new-build")
    for value in ("", "3.4", "03.4.0", "3.4.0-01", "3.4.0+", "3.4.0-rc..2"):
        assert parse_version(value) is None
        assert not is_newer_version(value)


@pytest.mark.parametrize(("url", "allowed"), [
    (ASSET_URL, True),
    ("https://api.github.com/releases", True),
    ("https://objects.githubusercontent.com/download", True),
    ("https://release-assets.githubusercontent.com/download", True),
    ("https://github-releases.githubusercontent.com/download", True),
    ("https://cdn.githubusercontent.com/download", True),
    ("https://github.com.example.org/download", False),
    ("https://githubusercontent.com/download", False),
    ("http://github.com/download", False),
    ("https://user@github.com/download", False),
    ("https://github.com /download", False),
    ("https://github.com:abc/download", False),
])
def test_update_url_allowlist(url, allowed):
    assert updater._is_allowed_update_url(url) is allowed


@pytest.mark.parametrize(("system", "machine", "asset"), [
    ("Darwin", "arm64", "SanityCheck-macOS-arm64.zip"),
    ("darwin", "aarch64", "SanityCheck-macOS-arm64.zip"),
    ("Darwin", "x86_64", None),
    ("Windows", "AMD64", ASSET_NAME),
    ("win32", "x86_64", ASSET_NAME),
    ("win32", "x64", ASSET_NAME),
    ("Windows", "arm64", None),
    ("Linux", "x86_64", None),
])
def test_asset_name(system, machine, asset):
    assert updater.expected_asset_name(system, machine) == asset


def test_install_targets(tmp_path, monkeypatch):
    app = tmp_path / "SanityCheck.app"
    binary = app / "Contents" / "MacOS" / "SanityCheck"
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert updater.detect_install_target(binary, False, "Darwin").kind == "source"
    target = updater.detect_install_target(binary, True, "Darwin")
    assert target == InstallTarget(True, "macos_app", app, binary, True, None)

    translocated = tmp_path / "AppTranslocation" / binary.relative_to(tmp_path)
    translocated.parent.mkdir(parents=True)
    translocated.touch()
    assert "应用程序" in updater.detect_install_target(translocated, True, "Darwin").reason

    exe = tmp_path / "SanityCheck.exe"
    assert not updater.detect_install_target(exe, True, "Windows").supported
    exe.touch()
    assert updater.detect_install_target(exe, True, "Windows") == InstallTarget(
        True, "windows_dir", tmp_path, exe, True, None,
    )

    def denied(**_kwargs):
        raise PermissionError("read only")

    monkeypatch.setattr(updater.tempfile, "NamedTemporaryFile", denied)
    assert not updater.detect_install_target(binary, True, "Darwin").writable
    assert not updater.detect_install_target(exe, True, "Windows").supported


def test_ignored_setting_validation():
    assert AppSettings(ignored_update_version="  v3.5.0  ").ignored_update_version == "v3.5.0"
    assert AppSettings(ignored_update_version="   ").ignored_update_version is None
    for invalid in ("3. 5.0", "x" * 65, "\0"):
        with pytest.raises(ValidationError):
            AppSettings(ignored_update_version=invalid)


class RecordedEvents:
    def __init__(self):
        self.items = []

    async def publish(self, topic, payload):
        self.items.append((topic, payload))


@pytest.fixture
def supported_install(tmp_path, monkeypatch):
    target = InstallTarget(True, "windows_dir", tmp_path, tmp_path / "SanityCheck.exe", True, None)
    monkeypatch.setattr(updater, "detect_install_target", lambda: target)
    monkeypatch.setattr(updater, "expected_asset_name", lambda: ASSET_NAME)
    monkeypatch.setattr(updater.ProxyDetector, "detect", lambda *_args: SimpleNamespace(proxy_url=None))
    return target


def release(digest=f"sha256:{DIGEST}", **fields):
    asset = {"name": ASSET_NAME, "browser_download_url": ASSET_URL, "size": 512 * 1024}
    if digest is not None:
        asset["digest"] = digest
    return {"tag_name": "v9.9.0", "name": "SanityCheck 9.9", "assets": [asset], **fields}


def client_factory(handler, options=None):
    def make(**kwargs):
        if options is not None:
            options.update(kwargs)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return make


def test_release_digest_cache_and_ignore(tmp_path, supported_install):
    async def run():
        requests = []
        events = RecordedEvents()

        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(200, json=release(digest="sha256:" + DIGEST.upper()))

        config = ConfigManager(tmp_path / "settings.json")
        app = AppUpdater(tmp_path, config, events, client_factory=client_factory(handler))
        status = await app.check_for_updates()
        assert status.state == "available" and status.update_available and status.can_self_update
        assert status.asset_sha256 == DIGEST
        assert status.latest_version == "9.9.0"
        assert status.checked_at
        assert await app.check_for_updates() == status
        assert len(requests) == 1
        assert (await app.set_ignored_version(" v9.9.0 ")).ignored
        assert config.load().ignored_update_version == "v9.9.0"
        assert (await app.check_for_updates(force=True)).ignored
        assert len(requests) == 2
        assert [event["state"] for name, event in events.items if name == "update.status"] == [
            "checking", "available", "available", "checking", "available",
        ]
        assert any(name == "config.updated" for name, _ in events.items)

    asyncio.run(run())


@pytest.mark.parametrize("with_checksums", [True, False])
def test_checksum_fallback(tmp_path, supported_install, with_checksums):
    data = release(digest=None)
    if with_checksums:
        data["assets"].append({"name": "SHA256SUMS.txt", "browser_download_url": SUM_URL})

    def handler(request):
        if str(request.url) == SUM_URL:
            return httpx.Response(200, text=f"{DIGEST.upper()} *{ASSET_NAME}\n")
        return httpx.Response(200, json=data)

    app = AppUpdater(tmp_path, ConfigManager(tmp_path / "settings.json"), client_factory=client_factory(handler))
    status = asyncio.run(app.check_for_updates())
    assert status.update_available
    assert status.can_self_update is with_checksums
    assert status.asset_sha256 == (DIGEST if with_checksums else None)
    assert bool(status.self_update_reason) is not with_checksums


@pytest.mark.parametrize(("api_code", "with_sums", "redirect"), [
    (403, True, "https://github.com/congge114/SanityCheck/releases/tag/v9.9.0"),
    (429, False, "https://github.com/congge114/SanityCheck/releases/tag/v9.9.0"),
    (403, True, "https://outside.example/releases/tag/v9.9.0"),
])
def test_rate_limit_falls_back_to_web_release_and_checksums(
    tmp_path, supported_install, api_code, with_sums, redirect,
):
    def handler(request):
        url = str(request.url)
        if url == updater.GITHUB_RELEASES_API:
            return httpx.Response(api_code, json={"message": "API rate limit exceeded"})
        if url == updater.GITHUB_RELEASES_WEB:
            return httpx.Response(302, headers={"location": redirect})
        if url == SUM_URL:
            if with_sums:
                return httpx.Response(200, text=f"{DIGEST.upper()}  {ASSET_NAME}\n")
            return httpx.Response(404)
        raise AssertionError(f"Unexpected request: {url}")

    app = AppUpdater(tmp_path, ConfigManager(tmp_path / "settings.json"), client_factory=client_factory(handler))
    status = asyncio.run(app.check_for_updates())
    if "outside.example" in redirect:
        assert status.state == "error" and "allowlist" in (status.error or "")
        return
    assert status.state == "available" and status.update_available
    assert status.latest_version == "9.9.0"
    assert status.asset_url == ASSET_URL
    assert status.asset_sha256 == (DIGEST if with_sums else None)
    assert status.can_self_update is with_sums


@pytest.mark.parametrize("flag", ["draft", "prerelease"])
def test_nonstable_release_is_ignored(tmp_path, supported_install, flag):
    factory = client_factory(lambda _: httpx.Response(200, json=release(**{flag: True})))
    app = AppUpdater(tmp_path, ConfigManager(tmp_path / "settings.json"), client_factory=factory)
    status = asyncio.run(app.check_for_updates())
    assert status.state == "up_to_date"
    assert not status.update_available


def test_redirect_is_validated_before_request(tmp_path, supported_install):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "https://objects.githubusercontent.com/release"})
        return httpx.Response(302, headers={"location": "https://outside.example/release"})

    app = AppUpdater(tmp_path, ConfigManager(tmp_path / "settings.json"), client_factory=client_factory(handler))
    status = asyncio.run(app.check_for_updates())
    assert status.state == "error"
    assert "allowlist" in status.error
    assert seen == [updater.GITHUB_RELEASES_API, "https://objects.githubusercontent.com/release"]


def test_proxy_is_reused_and_errors_are_redacted(tmp_path, supported_install, monkeypatch):
    proxy = "http://proxy-user:proxy-password@localhost:8080"
    settings = ConfigManager(tmp_path / "settings.json")
    settings.update({"proxy_override": proxy, "judge_api_key": "example-judge-key"})
    options = {}

    def detect(_self, override):
        assert override == proxy
        return SimpleNamespace(proxy_url=override)

    def handler(request):
        raise httpx.ConnectError(f"{proxy} proxy-user proxy-password example-judge-key", request=request)

    monkeypatch.setattr(updater.ProxyDetector, "detect", detect)
    app = AppUpdater(tmp_path, settings, client_factory=client_factory(handler, options))
    status = asyncio.run(app.check_for_updates())
    assert status.state == "error"
    assert options["proxy"] == proxy
    assert options["trust_env"] is False and options["follow_redirects"] is False
    for secret in ("proxy-user", "proxy-password", "example-judge-key"):
        assert secret not in status.error


class FixtureStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(8):
            yield b"x" * (64 * 1024)


def test_stream_progress_and_checksum_mismatch(tmp_path, supported_install, monkeypatch):
    def handler(request):
        if str(request.url) == ASSET_URL:
            return httpx.Response(200, headers={"content-length": str(512 * 1024)}, stream=FixtureStream())
        return httpx.Response(200, json=release())

    def unexpected(*_args, **_kwargs):
        pytest.fail("A mismatched archive reached extraction")

    monkeypatch.setattr(updater, "extract_verified_archive", unexpected)
    monkeypatch.setattr(updater, "launch_update_helper", unexpected)

    async def run():
        events = RecordedEvents()
        app = AppUpdater(
            tmp_path, ConfigManager(tmp_path / "settings.json"), events, client_factory=client_factory(handler),
        )
        await app.check_for_updates()
        assert (await app.start_install()).state == "downloading"
        assert (await app.start_install()).state == "downloading"
        assert (await app.check_for_updates(force=True)).state == "downloading"
        await app._install_task
        assert app.get_status().state == "error"
        assert "SHA-256" in app.get_status().error
        progress = [item["downloaded_bytes"] for _, item in events.items if item["state"] == "downloading"]
        assert progress == [0, 256 * 1024, 512 * 1024]
        assert not list((tmp_path / "updates").glob("staging-*"))

    asyncio.run(run())


def test_zip_path_bounds(tmp_path):
    path = tmp_path / "test.zip"
    for name in ("../outside", "/absolute"):
        with ZipFile(path, "w") as archive:
            archive.writestr(name, b"")
        with pytest.raises(ValueError, match="ZIP member path"):
            updater.validate_zip_archive(path, allow_symlinks=False)


def test_zip_symlink_bounds(tmp_path):
    path = tmp_path / "test.zip"
    link = ZipInfo("SanityCheck.app/link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(path, "w") as archive:
        archive.writestr(link, "Contents/MacOS")
    updater.validate_zip_archive(path, allow_symlinks=True)
    with pytest.raises(ValueError, match="symlink"):
        updater.validate_zip_archive(path, allow_symlinks=False)
    with ZipFile(path, "w") as archive:
        archive.writestr(link, "../../outside")
    with pytest.raises(ValueError, match="escapes"):
        updater.validate_zip_archive(path, allow_symlinks=True)


def test_zip_expanded_size_limit(tmp_path, monkeypatch):
    path = tmp_path / "test.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("item", b"")
    read_entries = ZipFile.infolist

    def oversized(archive):
        entries = read_entries(archive)
        entries[0].file_size = 1024**3 + 1
        return entries

    monkeypatch.setattr(ZipFile, "infolist", oversized)
    with pytest.raises(ValueError, match="1 GiB"):
        updater.validate_zip_archive(path, allow_symlinks=False)


@pytest.mark.parametrize("prefix", ["", "SanityCheck/"])
def test_extract_windows_package(tmp_path, prefix):
    path = tmp_path / "test.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr(prefix + "SanityCheck.exe", b"app")
        archive.writestr(prefix + "_internal/python.dll", b"library")
    result = updater.extract_verified_archive(path, tmp_path / "extract", target_kind="windows_dir")
    assert result == tmp_path / "extract" / prefix
    assert (result / "SanityCheck.exe").read_bytes() == b"app"


def test_platform_helpers(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    prepared = staging / "ready"
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    for flag, value in (
        ("CREATE_NEW_PROCESS_GROUP", 0x200), ("DETACHED_PROCESS", 0x8), ("CREATE_NO_WINDOW", 0x08000000),
    ):
        monkeypatch.setattr(updater.subprocess, flag, value, raising=False)
    windows = InstallTarget(True, "windows_dir", tmp_path / "User's App", None, True, None)
    ps1 = updater.launch_update_helper(windows, prepared, staging)
    assert ps1.read_bytes().startswith(b"\xef\xbb\xbf")
    powershell = ps1.read_text(encoding="utf-8-sig")
    assert "User''s App" in powershell
    assert "Wait-Process" in powershell and "Start-Sleep -Milliseconds 800" in powershell
    assert "robocopy.exe" in powershell and "$LASTEXITCODE -ge 8" in powershell
    assert "Write-Step" in powershell and "for ($attempt = 1; $attempt -le 5; $attempt++)" in powershell
    assert 'Move-Item -LiteralPath $backup -Destination $target' in powershell
    assert calls[-1][0][:3] == ["powershell.exe", "-NoProfile", "-NonInteractive"]
    assert calls[-1][1]["creationflags"] == (0x200 | 0x08000000)
    assert not (calls[-1][1]["creationflags"] & 0x8)

    macos = InstallTarget(True, "macos_app", tmp_path / "User's App.app", None, True, None)
    sh = updater.launch_update_helper(macos, prepared, staging)
    script = sh.read_text()
    if os.name != "nt":
        assert sh.stat().st_mode & 0o777 == 0o700
    assert "User'\"'\"'s App.app" in script
    assert 'mv -- "$BACKUP" "$TARGET_APP"' in script
    assert "/usr/bin/ditto" in script and "/usr/bin/xattr" in script
    assert calls[-1][0] == ["/bin/sh", str(sh)]
    assert calls[-1][1]["start_new_session"] is True
    assert (tmp_path / "updater.log").is_file()


def test_update_rest_flow(tmp_path, supported_install, monkeypatch):
    payload = b"x" * (512 * 1024)
    digest = hashlib.sha256(payload).hexdigest()
    launched, restarted = Event(), Event()

    def handler(request):
        if str(request.url) == ASSET_URL:
            return httpx.Response(200, stream=FixtureStream())
        return httpx.Response(200, json=release(digest=f"sha256:{digest}"))

    def extract(archive: Path, extract_dir: Path, *, target_kind: str):
        assert target_kind == "windows_dir"
        assert archive.read_bytes() == payload
        return extract_dir

    def launch(target, extracted, staging):
        assert target == supported_install
        assert extracted == staging / "extracted"
        launched.set()

    monkeypatch.setattr(updater, "extract_verified_archive", extract)
    monkeypatch.setattr(updater, "launch_update_helper", launch)
    services = AppServices(tmp_path, None, None)
    services.updater = AppUpdater(
        tmp_path, services.config, services.event_bus, client_factory=client_factory(handler),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.services = services
    app.state.desktop_shell = SimpleNamespace(quit_app=restarted.set)

    with TestClient(app) as client:
        status = client.get("/api/update/status")
        assert status.json()["state"] == "idle"
        assert status.headers["cache-control"] == "no-store"
        for endpoint in ("check", "install", "ignore"):
            denied = client.post(f"/api/update/{endpoint}", headers={"Origin": "https://outside.example"}, json={})
            assert denied.status_code == 403
        assert client.post("/api/update/install").status_code == 400
        assert client.post("/api/update/check").json()["latest_version"] == "9.9.0"
        assert client.post("/api/update/check", json={"force": True}).json()["can_self_update"]
        assert client.post("/api/update/ignore", json={"version": "v9.9.0"}).json()["ignored"]
        assert ConfigManager(services.config.path).load().ignored_update_version == "v9.9.0"
        assert not client.post("/api/update/ignore", json={}).json()["ignored"]
        assert client.post("/api/update/ignore", json={"version": "invalid version"}).status_code == 422
        services._active = SimpleNamespace(record=SimpleNamespace(status="running"))
        assert client.post("/api/update/install").status_code == 409
        services._active = None
        assert client.post("/api/update/install").json()["state"] == "downloading"
        assert launched.wait(3)
        assert restarted.wait(3)
        assert client.get("/api/update/status").json()["state"] == "installing"


def test_macos_helper_script_shell_syntax_and_dashboard_update_ui(tmp_path) -> None:
    import shutil
    import subprocess

    script = updater.build_macos_updater_script(
        tmp_path / "User's App.app", tmp_path / "staging" / "extracted" / "SanityCheck.app",
        tmp_path / "staging", 999999,
    )
    if shutil.which("sh"):
        path = tmp_path / "check.sh"
        path.write_text(script, encoding="utf-8")
        subprocess.run(["sh", "-n", str(path)], check=True, timeout=10)

    root = Path(__file__).resolve().parent.parent
    html = (root / "static" / "index.html").read_text(encoding="utf-8")
    assert 'class="update-bar" x-show="showUpdateBanner"' in html
    assert 'class="update-progress"' in html
    assert 'x-model="settingsDraft.auto_check_updates"' in html
    assert '@click="checkForUpdates(true)"' in html
    assert '@click="installUpdate()"' in html

    if shutil.which("node"):
        node_test = r"""
const assert = require('node:assert/strict');
global.document = { addEventListener() {}, documentElement: { dataset: {} } };
global.window = {
    localStorage: { getItem: () => null, setItem() {} },
    SanityPetArt: require('./static/pet-art.js'),
};
require('./static/app.js');
(async () => {
    const app = window.sanityDashboard();
    assert.equal(app.showUpdateBanner, false);
    assert.deepEqual(app.updateBadge, ['未检查', 'dim']);
    const calls = [];
    global.fetch = async (url, options = {}) => {
        calls.push([url, options.method || 'GET', options.body ? JSON.parse(options.body) : null]);
        if (url === '/api/update/check') {
            return { ok: true, json: async () => ({
                current_version: '3.4.0', state: 'available', update_available: true,
                can_self_update: true, latest_version: '3.5.0', ignored: false,
                release_url: 'https://github.com/congge114/SanityCheck/releases/tag/v3.5.0',
                release_notes: 'Bug fixes',
            })};
        }
        if (url === '/api/update/ignore') {
            const body = JSON.parse(options.body);
            return { ok: true, json: async () => ({ ...app.updateState, ignored: Boolean(body.version) }) };
        }
        if (url === '/api/update/install') {
            return { ok: true, json: async () => ({
                ...app.updateState, state: 'downloading', downloaded_bytes: 0, total_bytes: 1024, progress_percent: 0,
            })};
        }
        throw new Error('Unexpected url: ' + url);
    };
    await app.checkForUpdates(true);
    assert.equal(app.showUpdateBanner, true);
    assert.deepEqual(app.updateBadge, ['可更新 v3.5.0', 'info']);
    await app.ignoreCurrentUpdate();
    assert.equal(app.showUpdateBanner, false);
    await app.clearIgnoredUpdate();
    assert.equal(app.showUpdateBanner, true);
    app.activeId = 'run-1';
    await app.installUpdate();
    assert.equal(calls.some(([url]) => url === '/api/update/install'), false);
    app.activeId = null;
    await app.installUpdate();
    assert.equal(app.updateBusy, true);
    assert.equal(app.updateProgressValue, 0);
    app.handleEvent('global', { event: 'update.status', payload: {
        ...app.updateState, state: 'downloading', downloaded_bytes: 512, total_bytes: 1024, progress_percent: 50,
    }});
    assert.equal(app.updateProgressValue, 50);
    app.handleEvent('global', { event: 'update.status', payload: {
        ...app.updateState, state: 'installing', progress_percent: 100,
    }});
    assert.equal(app.updateProgressValue, 100);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run(["node", "-e", node_test], cwd=root, check=True, timeout=15)
