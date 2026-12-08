from __future__ import annotations

import re
import shutil
import struct
import subprocess
import sys
import threading
import warnings
from enum import Flag, auto
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from app import create_app
from core import desktop_shell
from core.config import ConfigManager
from core.desktop_shell import DesktopShellController, companion_dimensions, companion_pet_box

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "companion_mode": "pet",
    "pet_character": "codex",
    "pet_follow_agent": False,
    "pet_size": "md",
    "companion_on_top": True,
    "companion_hide_taskbar": True,
    "pet_edge_cling_enabled": True,
    "pet_edge_cling_delay_sec": 35,
    "launch_at_login": False,
}
WEB_STATUS = {
    "desktop_mode": False, "main_visible": True, "companion_visible": False, "expanded_mode": "collapsed",
}
DESKTOP_STATUS = WEB_STATUS | {
    "desktop_mode": True,
    "platform": "windows" if desktop_shell.is_windows() else ("macos" if desktop_shell.is_macos() else "other"),
}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        yield client


def test_companion_config_websocket_and_health_contract(client) -> None:
    services = client.app.state.services
    invalidate = AsyncMock()
    services.invalidate_health_cache = invalidate
    shell = Mock()
    client.app.state.desktop_shell = shell
    defaults = client.get("/api/config").json()
    assert {key: defaults[key] for key in DEFAULTS} == DEFAULTS
    health = client.get("/api/health").json()
    assert health.keys() == {
        "status", "version", "os", "arch", "codex_found", "codex_path", "codex_version", "routing_mode",
        "current_model", "current_reasoning_effort", "model_provider", "active_run_id", "sniffer_running",
    }

    visual = {
        "companion_mode": "floating", "pet_character": "gemini", "pet_follow_agent": True,
        "pet_size": "lg", "companion_on_top": False, "companion_hide_taskbar": False,
        "pet_edge_cling_enabled": False,
        "pet_edge_cling_delay_sec": 120, "theme": "dark", "notifications_enabled": False,
    }
    with client.websocket_connect("/ws/events") as ws:
        response = client.put("/api/config", json=visual)
        assert response.status_code == 200
        assert visual.items() <= response.json().items()
        invalidate.assert_not_awaited()
        settings = shell.on_config_updated.call_args.args[0]
        assert visual.items() <= settings.model_dump().items()
        event = ws.receive_json()
        assert event["event"] == "config.updated" and event["run_id"] is None
        assert event["payload"] == response.json()

        keys = {"openai_api_key": "test-only-key-1", "judge_api_key": "test-only-key-2"}
        response = client.put("/api/config", json=keys)
        assert response.status_code == 200
        invalidate.assert_awaited_once()
        event = ws.receive_json()
        assert event["event"] == "config.updated"
        assert event["payload"] == response.json()
        assert keys.keys().isdisjoint(event["payload"])
        assert not any(key in str(event) for key in keys.values())
        assert event["payload"]["openai_api_key_set"] and event["payload"]["judge_api_key_set"]
    assert client.get("/api/health").json() == health


@pytest.mark.parametrize(("key", "value"), [
    ("companion_mode", "unsupported"), ("pet_character", "unknown"), ("pet_size", "xl"),
    ("pet_follow_agent", "invalid"), ("companion_on_top", "invalid"),
    ("companion_hide_taskbar", "invalid"), ("launch_at_login", "invalid"),
    ("pet_edge_cling_enabled", "invalid"), ("pet_edge_cling_delay_sec", 5), ("pet_edge_cling_delay_sec", 999),
])
def test_invalid_companion_config(client, key, value) -> None:
    assert client.put("/api/config", json={key: value}).status_code == 422
    assert client.get("/api/config").json()[key] == DEFAULTS[key]


def test_config_save_survives_shell_failure(client) -> None:
    shell = Mock()
    shell.on_config_updated.side_effect = RuntimeError("GUI unavailable")
    client.app.state.desktop_shell = shell
    assert client.put("/api/config", json={"companion_mode": "off"}).json()["companion_mode"] == "off"
    assert client.get("/api/config").json()["companion_mode"] == "off"


def test_companion_page_is_offline_and_color_key_safe(client) -> None:
    response = client.get("/companion")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert not re.search(r'(?:https?:)?//', response.text)
    assert re.search(
        r'src="/static/vendor/alpine\.min\.js"\s+integrity="sha384-9Ax3MmS9AClxJyd5/zafcXXjxmwFhZCdsT6HJoJjarvCaAkJlk5QDzjLJm\+Wdx5F"',
        response.text,
    )
    for asset in ("pet-art.css", "companion.css", "pet-art.js", "pet-animator.js", "companion.js"):
        assert f"/static/{asset}" in response.text
        assert client.get(f"/static/{asset}").status_code == 200
    for asset in ("pet-art.js", "pet-animator.js", "pet-art.css", "companion.css"):
        content = (ROOT / "static" / asset).read_text(encoding="utf-8")
        if asset == "pet-animator.js":
            assert not re.search(r'(?:https?:)?//[^ /]', content)
        assert not re.search(r'#(?:ff0000|f00)\b|rgba?\(\s*255[\s,]+0[\s,]+0\b', content, re.IGNORECASE)


def test_dashboard_settings_ui() -> None:
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert html.index('href="/static/pet-art.css"') < html.index('href="/static/styles.css"')
    assert (html.index('src="/static/pet-art.js"') < html.index('src="/static/pet-animator.js"')
            < html.index('src="/static/app.js"'))
    assert '<h2 id="settings-heading" x-text="settingsHeading">设置</h2>' in html
    assert '@keydown.window="settingsShortcut($event)"' in html
    assert 'class="settings-pet-canvas" x-ref="settingsPetCanvas"' in html
    for filename in ("companion.css", "styles.css"):
        css = (ROOT / "static" / filename).read_text(encoding="utf-8")
        assert "prefers-reduced-transparency: reduce" in css and "prefers-contrast: more" in css
    assert 'novalidate class="settings-shell"' in html
    assert 'role="tablist"' in html and 'x-for="tab in settingsTabs"' in html
    for tab in ("general", "companion", "agents", "network", "judge", "maintenance"):
        assert f'x-show="settingsTab === \'{tab}\'"' in html
        assert f'id: "{tab}"' in js
    assert "theme-row" not in html
    assert '@click="openSettings(\'judge\')"' in html and '@click="summonCompanion()"' in html
    assert 'x-model="settingsDraft.launch_at_login"' in html
    assert 'x-model="settingsDraft.companion_hide_taskbar"' in html
    assert 'x-for="mode in companionModes"' in html and 'x-model="settingsDraft.companion_mode"' in html
    for mode in ("pet", "floating", "off"):
        assert f'id: "{mode}"' in js
    assert 'x-for="pet in petCharactersList"' in html and 'x-html="petCardAvatarHtml(pet.id)"' in html
    assert 'class="pet-preview-stage"' in html and 'x-html="settingsPetPreviewHtml"' in html
    assert '@click="setPetPreviewMood(mood.id)"' in html
    assert html.count("桌宠角色形象衍生自 CrossPet（CC BY-NC-SA 4.0，非商业用途，详见 static/pets/LICENSE.md）。") == 1
    for mood in ("idle", "full", "pass", "degraded"):
        assert f'id: "{mood}"' in js
    assert 'case "config.updated":' in js and 'event === "run.completed"' in js


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_dashboard_settings_validation_and_companion_sync() -> None:
    script = r"""
const assert = require('node:assert/strict');
global.document = { addEventListener() {}, documentElement: { dataset: {} } };
const opened = [];
const storage = new Map();
global.window = {
    localStorage: { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    SanityPetArt: require('./static/pet-art.js'),
    open: (...args) => opened.push(args),
};
require('./static/app.js');

(async () => {
    const dashboard = window.sanityDashboard();
    const dialog = {
        open: false,
        showModal() { this.open = true; },
        close() { this.open = false; },
    };
    dashboard.$refs = { settingsDialog: dialog };
    dashboard.refreshAuthStatus = () => {};
    let redraws = 0;
    dashboard.queueChart = dashboard.queueRadar = () => redraws++;
    let refreshes = 0;
    dashboard.refreshHealth = dashboard.refreshModels = dashboard.refreshAgents = () => refreshes++;

    let saved = { ...dashboard.config };
    let failure = null;
    const patches = [];
    const desktopCalls = [];
    global.fetch = async (url, options) => {
        if (url === '/api/desktop/companion') {
            desktopCalls.push(options.method);
            return { ok: true, json: async () => ({ ok: true }) };
        }
        assert.equal(url, '/api/config');
        assert.equal(options.method, 'PUT');
        const patch = JSON.parse(options.body);
        patches.push(patch);
        if (failure) return { ok: false, status: 422, json: async () => ({ detail: [failure] }) };
        saved = { ...saved, ...patch };
        return { ok: true, json: async () => saved };
    };
    const sync = (changes) => {
        saved = { ...saved, ...changes };
        dashboard.handleEvent('global', { event: 'config.updated', payload: saved });
    };
    sync({ theme: 'dark', companion_mode: 'floating', pet_character: 'gemini' });
    assert.equal(document.documentElement.dataset.theme, 'dark');
    assert.equal(redraws, 2);
    assert.equal(dashboard.companionButtonLabel, '切到悬浮窗');
    assert.equal(dashboard.companionBadgeText, '悬浮窗');
    assert.equal(dashboard.settingsDraft.pet_character, 'gemini');

    const signatureLabels = [];
    for (let i = 0; i < 6; i++) {
        dashboard.setPetPreviewMood('signature');
        signatureLabels.push(dashboard.settingsPetPreviewLine);
    }
    assert.equal(new Set(signatureLabels.slice(0, 5)).size, 5);
    assert.equal(signatureLabels[5], signatureLabels[0]);

    await dashboard.openSettings('judge');
    assert.equal(dashboard.settingsTab, 'judge');
    assert.equal(dashboard.settingsHeading, '设置 · 模型裁判');
    dialog.close();
    let shortcuts = 0;
    dashboard.settingsShortcut({ key: ',', metaKey: true, preventDefault: () => shortcuts++ });
    assert.equal(shortcuts, 1);
    assert.equal(dialog.open, true);
    assert.equal(dashboard.settingsTab, 'judge');
    dashboard.setSettingsTab('network');
    assert.equal(dashboard.settingsHeading, '设置 · 网络与嗅探');
    dialog.close();
    dashboard.settingsShortcut({ key: ',', ctrlKey: true, preventDefault: () => shortcuts++ });
    assert.equal(shortcuts, 2);
    assert.equal(dashboard.settingsTab, 'network');
    const invalidCases = [
        ['openai_api_base_url', 'bad-url', 'agents'],
        ['openai_api_key_env', '1OPENAI', 'agents'],
        ['judge_base_url', 'https://example.test/?key=1', 'judge'],
        ['judge_api_key_env', 'JUDGE-KEY', 'judge'],
        ['sniffer_upstream_url', 'ftp://example.test', 'network'],
        ['sniffer_port', 65536, 'network'],
        ['case_timeout_multiplier', 0.4, 'general'],
    ];
    for (const [field, invalid, tab] of invalidCases) {
        const original = dashboard.settingsDraft[field];
        dashboard.settingsTab = 'companion';
        dashboard.settingsDraft[field] = invalid;
        await dashboard.saveSettings();
        assert.equal(dashboard.settingsTab, tab);
        assert.ok(dashboard.settingsError);
        assert.ok(dialog.open);
        dashboard.settingsDraft[field] = original;
    }
    assert.equal(patches.length, 0);
    failure = { loc: ['body', 'pet_size'], msg: 'Invalid size' };
    await dashboard.saveSettings();
    assert.equal(dashboard.settingsTab, 'companion');
    assert.match(dashboard.settingsError, /Invalid size/);
    failure = null;

    const characters = dashboard.petCharactersList.map(pet => pet.id);
    assert.deepEqual(characters, ['codex', 'gemini', 'claude']);
    dashboard.selectSettingsPet('claude');
    assert.match(dashboard.petCardAvatarHtml('claude'), /settings-card-claude/);
    for (const [mood, score] of [['idle', '你好'], ['full', '96.8'], ['pass', '82.4'], ['degraded', '46.5']]) {
        dashboard.setPetPreviewMood(mood);
        const svg = dashboard.settingsPetPreviewHtml;
        assert.ok(svg.includes('data-pet="claude" data-mood="' + mood + '"'));
        assert.ok(dashboard.settingsPetPreviewLine.includes(score));
        dashboard.setPetPreviewMood(mood);
        assert.notEqual(dashboard.settingsPetPreviewHtml, svg);
    }
    const animated = [];
    window.SanityPetAnimator = { PetCanvasAnimator: class {
        ctx = {};
        setActive(value) { animated.push(value); }
        setState(value) { animated.push(value); }
    }};
    dashboard.$refs.settingsPetCanvas = {};
    dashboard.syncSettingsPetPreview('companion', 'pet', 'claude', 'pass', 1, true);
    assert.equal(dashboard.settingsPetCanvasReady, true);
    assert.deepEqual(animated.at(-1), {characterId: 'claude', pose: 'pass', restart: false});
    dashboard.syncSettingsPetPreview('companion', 'pet', 'claude', 'pass', 2, true);
    assert.equal(animated.at(-1).restart, true);
    dashboard.syncSettingsPetPreview('general', 'pet', 'claude', 'pass', 2, true);
    assert.equal(animated.at(-1), false);
    sync({ companion_mode: 'pet', pet_size: 'lg' });
    assert.equal(dashboard.settingsDraft.companion_mode, 'floating');
    assert.equal(dashboard.settingsDraft.pet_character, 'claude');
    assert.equal(dashboard.settingsDraft.pet_size, 'md');
    assert.equal(dashboard.companionBadgeText, 'Gemini 酱');
    await dashboard.saveSettings({ summon: true });
    assert.deepEqual(patches.at(-1), { pet_character: 'claude' });
    assert.equal(dashboard.config.pet_size, 'lg');
    assert.equal(dashboard.companionBadgeText, 'Claude 酱');
    assert.equal(refreshes, 0);
    assert.equal(redraws, 2);
    assert.equal(dialog.open, false);
    assert.deepEqual(opened, [['/companion', '_blank', 'noopener']]);

    dashboard.desktopMode = true;
    await dashboard.summonCompanion();
    assert.deepEqual(desktopCalls, ['POST']);
    window.pywebview = { api: { show_companion: async () => desktopCalls.push('native') } };
    await dashboard.summonCompanion();
    assert.deepEqual(desktopCalls, ['POST', 'native']);

    await dashboard.openSettings();
    dashboard.settingsDraft.codex_binary = '/custom/bin/codex';
    await dashboard.saveSettings();
    assert.deepEqual(patches.at(-1), { codex_binary: '/custom/bin/codex' });
    assert.equal(refreshes, 3);

    const reports = [];
    dashboard.loadHistory = async () => {};
    dashboard.openHistory = async (id) => reports.push(id);
    dashboard.handleEvent('global', { event: 'run.completed', run_id: 'earlier-run' });
    dashboard.handleEvent('global', { event: 'run.completed', run_id: 'pet-run' });
    await Promise.resolve();
    dashboard.activeId = 'main-run';
    dashboard.handleEvent('global', { event: 'run.completed', run_id: 'main-run' });
    await Promise.resolve();
    assert.deepEqual(reports, ['pet-run']);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=15)


def test_desktop_api_bridge_and_origin_guard(client) -> None:
    assert client.get("/api/desktop/status").json() == WEB_STATUS
    paths = {"companion": ("show_companion", (True,)), "main": ("open_main_window", (True,)), "quit": ("quit_app", ())}
    for name in paths:
        response = client.post(f"/api/desktop/{name}")
        assert response.status_code == 501
        assert response.json()["detail"] == "Desktop companion requires desktop mode"
    shell = Mock()
    shell.status.return_value = DESKTOP_STATUS
    client.app.state.desktop_shell = shell
    assert client.get("/api/desktop/status").json() == DESKTOP_STATUS
    for name, (method, args) in paths.items():
        control = getattr(shell, method)
        control.return_value = {"ok": True}
        url = f"/api/desktop/{name}"
        assert client.post(url, headers={"origin": "https://elsewhere.test"}).status_code == 403
        assert client.post(url, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        control.assert_not_called()
        assert client.post(url, headers={"origin": "http://testserver"}).json() == {"ok": True}
        control.assert_called_once_with(*args)


class FixPoint(Flag):
    EAST = auto()
    SOUTH = auto()
    WEST = auto()


class FakeWindow:
    def __init__(self, **options) -> None:
        self.x = options.get("x", 0)
        self.y = options.get("y", 0)
        self.width = options["width"]
        self.height = options["height"]
        self.on_top = options.get("on_top", False)
        self.hidden = options.get("hidden", False)
        self.hide = Mock(side_effect=lambda: setattr(self, "hidden", True))
        self.show = Mock(side_effect=lambda: setattr(self, "hidden", False))
        self.destroy = Mock()
        self.restore = Mock()
        self.evaluate_js = Mock()
        self.moves = []
        self.resizes = []

    def resize(self, w, h, *, fix_point=None) -> None:
        self.resizes.append((w, h, fix_point))
        if fix_point and fix_point & FixPoint.EAST:
            self.x += self.width - w
        if fix_point and fix_point & FixPoint.SOUTH:
            self.y += self.height - h
        self.width, self.height = w, h

    def move(self, x, y) -> None:
        self.moves.append((x, y))
        self.x, self.y = x, y


def make_shell(tmp_path, mode="pet"):
    webview = SimpleNamespace(
        screens=[SimpleNamespace(width=1000, height=800)],
        window=SimpleNamespace(FixPoint=FixPoint),
        create_window=Mock(side_effect=lambda title, url, **options: FakeWindow(**options)),
    )
    config = ConfigManager(tmp_path / "settings.json")
    config.update({"companion_mode": mode})
    shell = DesktopShellController(webview, config)
    main, companion = shell.create_windows("http://127.0.0.1:1234")
    return shell, config, main, companion


@pytest.mark.parametrize("mode", ["pet", "floating"])
def test_close_main_then_restore(tmp_path, mode) -> None:
    shell, _, main, companion = make_shell(tmp_path, mode)
    assert shell.status() == DESKTOP_STATUS and companion.hidden
    assert shell.on_main_closing() is False
    assert main.hidden and not companion.hidden
    assert (companion.width, companion.height) == companion_dimensions(mode)
    assert shell.status() == DESKTOP_STATUS | {"main_visible": False, "companion_visible": True}
    companion.evaluate_js.assert_called_once()
    shell.set_companion_expanded("chat")
    assert shell.open_main_window() == {"ok": True, **DESKTOP_STATUS}
    assert not main.hidden and companion.hidden
    main.restore.assert_called_once()


def test_close_off_or_when_main_hidden_quits(tmp_path) -> None:
    shell, _, _, companion = make_shell(tmp_path, "off")
    assert shell.show_companion() == {"ok": False, "reason": "companion_disabled", **DESKTOP_STATUS}
    assert shell.on_main_closing() is True
    companion.destroy.assert_called_once()

    shell, _, main, companion = make_shell(tmp_path)
    assert shell.on_main_closing() is False and main.hidden
    assert shell.on_main_closing() is True
    companion.destroy.assert_called_once()


def test_cmd_q_and_non_macos_guard(tmp_path, monkeypatch) -> None:
    appkit = SimpleNamespace(NSEventTypeKeyDown=10, NSApp=Mock())
    appkit.NSApp.currentEvent.return_value = SimpleNamespace(
        type=lambda: 10, modifierFlags=lambda: 1 << 20, charactersIgnoringModifiers=lambda: "Q",
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: False)
    assert not desktop_shell._is_macos_cmd_q()
    appkit.NSApp.currentEvent.assert_not_called()
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: True)
    shell, _, _, companion = make_shell(tmp_path)
    assert shell.on_main_closing() is True
    companion.destroy.assert_called_once()
    appkit.NSApp.currentEvent.side_effect = RuntimeError
    assert not desktop_shell._is_macos_cmd_q()


def test_macos_global_click_dispatches_outside_hit_rects(tmp_path, monkeypatch) -> None:
    shell, _, _, companion = make_shell(tmp_path)
    shell._companion_visible = True
    shell.set_companion_expanded("chat")
    shell.set_hit_rects([[20, 30, 100, 70]])
    frame = SimpleNamespace(origin=SimpleNamespace(x=200, y=100), size=SimpleNamespace(height=400))
    shell._click_window = SimpleNamespace(frame=lambda: frame)
    mouse_location = Mock()
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSEvent=SimpleNamespace(mouseLocation=mouse_location)))
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: True)

    # Five pixels beyond the right edge is still inside the click tolerance.
    mouse_location.return_value = SimpleNamespace(x=325, y=450)
    shell._on_macos_global_click()
    companion.evaluate_js.assert_not_called()

    mouse_location.return_value = SimpleNamespace(x=327, y=450)
    shell._on_macos_global_click()
    companion.evaluate_js.assert_called_once_with('window.dispatchEvent(new CustomEvent("sanity:outside-click"))')

    shell.set_companion_expanded("collapsed")
    shell._on_macos_global_click()
    companion.evaluate_js.assert_called_once()


def test_macos_dock_hides_in_companion_and_restores_on_main(tmp_path, monkeypatch) -> None:
    shell, config, main, companion = make_shell(tmp_path)
    shell._webview.guilib = SimpleNamespace(renderer="wkwebview")
    policies: list[int] = []
    activated: list[bool] = []
    current_policy = [0]
    app_mock = SimpleNamespace(
        activationPolicy=lambda: current_policy[0],
        setActivationPolicy_=lambda policy: (policies.append(policy), current_policy.__setitem__(0, policy)),
        activateIgnoringOtherApps_=lambda flag: activated.append(flag),
    )
    main_ns = SimpleNamespace(makeKeyAndOrderFront_=Mock())
    comp_ns = SimpleNamespace(setHidesOnDeactivate_=Mock(), orderFrontRegardless=Mock())
    main.native = main_ns
    companion.native = comp_ns
    appkit = SimpleNamespace(
        NSApplication=SimpleNamespace(sharedApplication=lambda: app_mock),
        NSApplicationActivationPolicyRegular=0,
        NSApplicationActivationPolicyAccessory=1,
    )
    cocoa_mod = SimpleNamespace(BrowserView=SimpleNamespace(instances={}))
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: True)
    monkeypatch.setattr(desktop_shell, "is_windows", lambda: False)
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "PyObjCTools", SimpleNamespace(AppHelper=SimpleNamespace(callAfter=lambda fn, *a: fn(*a))))
    monkeypatch.setitem(sys.modules, "webview.platforms.cocoa", cocoa_mod)
    monkeypatch.setattr(shell, "_start_macos_click_through", lambda: None)
    monkeypatch.setattr(shell, "_stop_macos_click_through", lambda: None)

    # Showing companion while main stays visible keeps Dock icon visible.
    shell.show_companion(hide_main=False)
    assert current_policy[0] == 0

    # Hiding main window switches Dock policy to Accessory and keeps companion frontmost.
    shell.show_companion(hide_main=True)
    assert policies == [1]
    assert current_policy[0] == 1
    comp_ns.setHidesOnDeactivate_.assert_called_with(False)
    comp_ns.orderFrontRegardless.assert_called()

    # Toggling companion_hide_taskbar off immediately restores Regular Dock policy.
    updated = config.update({"companion_hide_taskbar": False})
    shell.on_config_updated(updated)
    assert current_policy[0] == 0

    # Toggling companion_hide_taskbar back on hides Dock again.
    updated = config.update({"companion_hide_taskbar": True})
    shell.on_config_updated(updated)
    assert current_policy[0] == 1

    # Opening main window restores Dock icon and activates the app.
    shell.open_main_window(hide_companion=True)
    assert current_policy[0] == 0
    assert activated == [True]
    main_ns.makeKeyAndOrderFront_.assert_called_once_with(None)


@pytest.mark.parametrize(("mode", "size", "canvas", "footprint"), [
    ("pet", "sm", (457, 503), (150, 168)),
    ("pet", "md", (476, 524), (176, 198)),
    ("pet", "lg", (520, 560), (208, 234)),
    ("floating", "lg", (364, 428), (208, 234)),
    ("off", "unknown", (476, 524), (176, 198)),
])
def test_companion_geometry(mode, size, canvas, footprint) -> None:
    for view in ("collapsed", "chat", "result"):
        assert companion_dimensions(mode, size, view) == canvas
    assert companion_pet_box(size) == footprint


def test_resize_anchor_clamp_and_legacy_signature(tmp_path) -> None:
    shell, _, _, companion = make_shell(tmp_path)
    assert (companion.width, companion.height) == (476, 524)
    original = {"ok": True, "width": 476, "height": 524, "x": 496, "y": 200}
    for mode in ("chat", "result", "collapsed"):
        assert shell.set_companion_expanded(mode) == original | {"mode": mode}
    assert companion.resizes == []
    assert companion.moves == []

    companion.move(-10, -10)
    assert shell.set_companion_expanded("result")["y"] == 0
    assert companion.moves[-1] == (0, 0)
    assert companion.resizes == []
    companion.move(15, 15)

    legacy_resize = Mock()
    companion.resize = lambda w, h: legacy_resize(w, h)
    result = shell.set_companion_expanded("invalid", width=5000, height=10)
    assert result["mode"] == "collapsed" and (result["width"], result["height"]) == (520, 64)
    legacy_resize.assert_called_once_with(520, 64)
    assert companion.moves[-1] == (8, 475)


def test_drag_clamp_and_live_config(tmp_path) -> None:
    shell, config, main, companion = make_shell(tmp_path)
    shell.show_companion()
    assert shell.drag_to_offset(20, 20) == {"ok": False}
    assert shell.begin_drag() == {"ok": True, "x": 496, "y": 200, "native_drag": False}
    # Collapsed pet (right, bottom): pet box (176x198) reaches screen (0, 0) and (824, 602).
    assert shell.drag_to_offset(-900, -900) == {"ok": True, "x": -300, "y": -326}
    assert shell.drag_to_offset(900, 900) == {"ok": True, "x": 524, "y": 276}
    assert shell.drag_to_offset(float("nan"), 10) == {"ok": False}
    assert shell.end_drag()["ok"]

    # Collapsed pet (left, top) also drags freely across all four screen edges.
    assert shell.begin_drag("left", "top")["ok"]
    assert shell.drag_to_offset(-900, -900) == {"ok": True, "x": 0, "y": 0}
    assert shell.drag_to_offset(900, 900) == {"ok": True, "x": 824, "y": 602}
    assert shell.end_drag()["ok"]

    # Expanded bubble keeps the full window inside screen bounds.
    shell.set_companion_expanded("result", anchor_side="right", anchor_vertical="bottom")
    assert shell.begin_drag()["ok"]
    assert shell.drag_to_offset(-900, -900) == {"ok": True, "x": 8, "y": 8}
    assert shell.drag_to_offset(900, 900) == {"ok": True, "x": 516, "y": 268}
    assert shell.end_drag()["ok"]

    settings = config.update({"companion_mode": "floating", "companion_on_top": False})
    shell.on_config_updated(settings)
    assert not companion.on_top
    assert (companion.width, companion.height) == (364, 428)
    shell.on_config_updated(config.update({"companion_mode": "off"}))
    assert companion.hidden and not main.hidden
    assert shell.companion_api.set_companion_expanded("chat")["reason"] == "companion_hidden"
    assert shell.companion_api.begin_drag() == {"ok": False}


@pytest.fixture
def windows_companion(tmp_path, monkeypatch):
    shell, _, _, companion = make_shell(tmp_path)
    shell.show_companion()
    companion.evaluate_js.reset_mock()
    companion.native = SimpleNamespace(
        Handle=SimpleNamespace(ToInt64=lambda: 0x100000001),
        InvokeRequired=True,
        BeginInvoke=Mock(side_effect=lambda action: action()),
        scale_factor=1.25,
    )
    companion.x, companion.y, companion.width, companion.height = 620, 250, 595, 655
    metrics = {0: 1250, 1: 1000, 23: 0, 76: -3200, 77: 0, 78: 4450, 79: 1000}
    user32 = SimpleNamespace(
        SetWindowPos=Mock(),
        GetCursorPos=Mock(),
        GetAsyncKeyState=Mock(return_value=0),
        GetSystemMetrics=Mock(side_effect=metrics.__getitem__),
        SetWindowRgn=Mock(return_value=1),
        MonitorFromPoint=Mock(return_value=0),
        GetMonitorInfoW=Mock(return_value=0),
    )
    gdi32 = SimpleNamespace(
        CreateRectRgn=Mock(side_effect=range(100, 200)),
        CombineRgn=Mock(return_value=1),
        DeleteObject=Mock(return_value=1),
    )
    dwmapi = SimpleNamespace(
        DwmSetWindowAttribute=Mock(return_value=0),
        DwmExtendFrameIntoClientArea=Mock(return_value=0),
    )
    monkeypatch.setattr(desktop_shell, "is_windows", lambda: True)
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: False)
    monkeypatch.setattr(desktop_shell, "_win32_user32", lambda: user32)
    monkeypatch.setattr(desktop_shell, "_win32_gdi32", lambda: gdi32)
    monkeypatch.setattr(desktop_shell, "_win32_dwmapi", lambda: dwmapi)
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda action: action))
    return shell, companion, user32, metrics


def test_windows_move_uses_ui_thread_without_activation(windows_companion) -> None:
    shell, companion, user32, _ = windows_companion
    shell._move_companion_window(-100, 48)
    companion.native.BeginInvoke.assert_called_once()
    hwnd, insert_after, x, y, w, h, flags = user32.SetWindowPos.call_args.args
    assert hwnd.value == 0x100000001
    assert insert_after.value is None
    assert (x, y, w, h) == (-125, 60, 0, 0)
    assert flags == 0x15 and not flags & 0x40
    assert companion.moves == []


def test_windows_native_drag_threshold_and_virtual_desktop(windows_companion) -> None:
    shell, companion, user32, _ = windows_companion
    positions = iter([(100, 200), (106, 200), (107, 200), (-3400, 200), (-4000, 200), (-4000, 200)])

    def get_cursor(point):
        point._obj.x, point._obj.y = next(positions)
        return 1

    user32.GetCursorPos.side_effect = get_cursor
    user32.GetAsyncKeyState.side_effect = [0x8000] * 5 + [0]
    ended = threading.Event()

    def on_event(script):
        if "sanity:native-drag-end" in script:
            ended.set()

    companion.evaluate_js.side_effect = on_event
    assert shell.companion_api.begin_drag("left", "top", defer_threshold=True) == {
        "ok": True, "x": 496, "y": 200, "native_drag": True,
    }
    assert ended.wait(2)
    assert [call.args[2:4] for call in user32.SetWindowPos.call_args_list] == [
        (628, 250), (-2880, 250), (-3200, 250),
    ]
    start, end = (call.args[0] for call in companion.evaluate_js.call_args_list)
    assert "sanity:native-drag-start" in start
    assert "sanity:native-drag-end" in end and '"dragged": true' in end and '"x": -2560' in end
    assert "maxDistance" in end and "peakSpeed" in end
    assert shell.drag_to_offset(0, 0) == {"ok": False}
    assert shell.get_companion_bounds()["desktop_min_x"] == -2560
    assert shell.get_companion_bounds()["screen_width"] == 1000


def test_windows_primary_button_respects_swapped_buttons(windows_companion) -> None:
    _, _, user32, metrics = windows_companion
    metrics[23] = 1
    user32.GetAsyncKeyState.return_value = 0x8000
    assert desktop_shell._win32_primary_button_down()
    user32.GetAsyncKeyState.assert_called_once_with(0x02)


def test_windows_drag_without_physical_button_uses_offsets(windows_companion) -> None:
    shell, companion, user32, _ = windows_companion
    assert shell.status()["platform"] == "windows"
    assert shell.begin_drag("left", "top", defer_threshold=True) == {
        "ok": True, "x": 496, "y": 200, "native_drag": False,
    }
    user32.GetCursorPos.assert_not_called()
    assert shell.drag_to_offset(-600, 0) == {"ok": True, "x": -104, "y": 200}
    assert user32.SetWindowPos.call_args.args[2:4] == (-130, 250)
    companion.evaluate_js.assert_not_called()


def test_windows_dwm_frame_hit_region_and_monitor_clamp(windows_companion, monkeypatch) -> None:
    shell, companion, user32, _ = windows_companion
    gdi32 = desktop_shell._win32_gdi32()
    dwmapi = desktop_shell._win32_dwmapi()

    shell._prepare_win32_companion()
    attrs = [call.args[1] for call in dwmapi.DwmSetWindowAttribute.call_args_list]
    assert attrs == [33, 34]
    dwmapi.DwmExtendFrameIntoClientArea.assert_called_once()

    # Windows taskbar visibility follows companion_hide_taskbar and re-applies DWM if handle changes.
    handle_value = [0x100000001]
    show_in_taskbar = [True]

    class _TrackedNative:
        InvokeRequired = True
        scale_factor = 1.25

        def __init__(self) -> None:
            self.Handle = SimpleNamespace(ToInt64=lambda: handle_value[0])
            self.BeginInvoke = Mock(side_effect=lambda action: action())

        @property
        def ShowInTaskbar(self) -> bool:
            return show_in_taskbar[0]

        @ShowInTaskbar.setter
        def ShowInTaskbar(self, value: bool) -> None:
            show_in_taskbar[0] = value
            handle_value[0] += 1  # Simulate WinForms RecreateHandle() on ShowInTaskbar toggle.

    companion.native = _TrackedNative()
    shell._before_show_win32_companion()
    assert companion.native.ShowInTaskbar is False
    dwmapi.DwmExtendFrameIntoClientArea.reset_mock()
    shell.on_config_updated(shell._config.update({"companion_hide_taskbar": False}))
    assert companion.native.ShowInTaskbar is True
    assert dwmapi.DwmExtendFrameIntoClientArea.call_args.args[0].value == handle_value[0]
    shell.on_config_updated(shell._config.update({"companion_hide_taskbar": True}))
    assert companion.native.ShowInTaskbar is False
    assert dwmapi.DwmExtendFrameIntoClientArea.call_args.args[0].value == handle_value[0]

    res = shell.set_hit_rects([[10, 20, 100, 120], [200, 40, 80, 60]])
    assert res == {"ok": True, "count": 2}
    assert gdi32.CreateRectRgn.call_count == 2
    gdi32.CombineRgn.assert_called_once()
    assert user32.SetWindowRgn.call_args.args[1] == 100

    shell._sync_win32_hit_region(clear=True)
    assert user32.SetWindowRgn.call_args.args[1].value is None

    # Per-monitor vertical clamp keeps pet inside current monitor's Y range even if another monitor has y < 0.
    monkeypatch.setattr(desktop_shell, "_win32_monitor_rect_for_point", lambda px, py, scale: (0, 0, 1000, 800))
    clamped = shell._drag_clamp_position(200, -500, 476, 524, (-2560, -269, 1000, 800))
    assert clamped[1] == -(524 - 198)


def test_companion_flush_edge_movement_and_left_anchor(tmp_path) -> None:
    shell, config, _, companion = make_shell(tmp_path)
    shell.show_companion()
    companion.move(320, 475)
    api = shell.companion_api
    screen = {"ok": True, "screen_width": 1000, "screen_height": 800, "work_top": 0}
    desktop = screen | {"desktop_min_x": 0, "desktop_min_y": 0, "desktop_max_x": 1000, "desktop_max_y": 800}
    assert api.get_companion_bounds() == desktop | {"x": 320, "y": 475, "width": 476, "height": 524}
    assert api.move_companion_to(0, 0) == screen | {"x": 0, "y": 0, "edge": "left"}
    assert api.move_companion_to(1000, 800) == screen | {"x": 524, "y": 276, "edge": "right"}
    assert api.move_companion_to(300, 0) == screen | {"x": 300, "y": 0, "edge": "top"}
    assert api.move_companion_to(300, 800) == screen | {"x": 300, "y": 276, "edge": "bottom"}
    assert api.move_companion_to(500, 100) == screen | {"x": 500, "y": 100, "edge": None}
    assert api.move_companion_to(1000, 100, False) == screen | {"x": 516, "y": 100, "edge": None}
    assert api.move_companion_to(-100, 500, False) == screen | {"x": 8, "y": 268, "edge": None}
    assert api.move_companion_to(float("inf"), 0) == {"ok": False}
    assert api.move_companion_to(0, float("nan")) == {"ok": False}

    api.move_companion_to(28, 500)
    assert api.set_companion_expanded("chat", anchor_side="left") == {
        "ok": True, "mode": "chat", "width": 476, "height": 524, "x": 28, "y": 276,
    }
    assert companion.resizes == []
    assert api.set_companion_expanded("collapsed", anchor_side="left")["x"] == 28
    assert (companion.x, companion.y) == (28, 276)

    api.move_companion_to(0, 500)
    shell.on_config_updated(config.update({"pet_size": "lg"}))
    assert api.get_companion_bounds() == desktop | {"x": 0, "y": 240, "width": 520, "height": 560}

    api.move_companion_to(200, 0, True, "left", "top")
    shell.on_config_updated(config.update({"pet_size": "md"}))
    assert api.get_companion_bounds() == desktop | {"x": 200, "y": 0, "width": 476, "height": 524}
    shell.quit_app()
    assert api.move_companion_to(500, 100) == {"ok": False}


def test_hit_rect_validation_and_cocoa_timer_lifecycle(tmp_path, monkeypatch) -> None:
    shell, _, _, window = make_shell(tmp_path)
    api = shell.companion_api
    rects = [[10, 20, 40, 30], [-3, -4, 5, 6], [3, 0, 0, 2], [0, 0, 2, -1],
             [0, float("nan"), 4, 1], [0, 0, float("inf"), 1], [True, 0, 3, 3],
             ["0", 0, 3, 3], [0, 0, 3], None, [10**500, 0, 2, 2]]
    assert api.set_hit_rects(rects) == {"ok": True, "count": 2}
    assert shell._hit_rects == [(10., 20., 40., 30.), (-3., -4., 5., 6.)]

    mouse = SimpleNamespace(x=15, y=300)
    event = SimpleNamespace(mouseLocation=lambda: mouse, pressedMouseButtons=Mock(return_value=0))
    point = SimpleNamespace(x=0, y=0)
    size = SimpleNamespace(width=452, height=446)
    native = Mock()
    native.frame.return_value = SimpleNamespace(origin=point, size=size)
    native.ignoresMouseEvents.return_value = False
    native.setIgnoresMouseEvents_.side_effect = lambda value: setattr(native.ignoresMouseEvents, "return_value", value)
    window.native, window.uid = native, "companion"
    browser = SimpleNamespace(window=native, webview=Mock())
    run_loop, timer = Mock(), Mock()
    foundation = SimpleNamespace(
        NSTimer=SimpleNamespace(timerWithTimeInterval_repeats_block_=Mock(return_value=timer)),
        NSRunLoop=SimpleNamespace(mainRunLoop=lambda: run_loop),
        NSRunLoopCommonModes="common",
    )
    appkit = SimpleNamespace(NSEvent=event, NSColor=SimpleNamespace(clearColor=lambda: "clear"))
    native.windowNumber.return_value = 10
    appkit.NSWindow = SimpleNamespace(
        windowNumberAtPoint_belowWindowWithWindowNumber_=Mock(return_value=10),
        windowNumbersWithOptions_=Mock(return_value=[10, 20]),
    )
    appkit.NSWorkspace = SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(
        accessibilityDisplayShouldReduceTransparency=lambda: True,
    ))
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: False)
    assert not api.get_reduce_transparency()
    monkeypatch.setattr(desktop_shell, "is_macos", lambda: True)
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setitem(sys.modules, "PyObjCTools", SimpleNamespace(AppHelper=SimpleNamespace(callAfter=lambda action, *args: action(*args))))
    monkeypatch.setitem(sys.modules, "webview.platforms.cocoa",
                        SimpleNamespace(BrowserView=SimpleNamespace(instances={window.uid: browser})))
    shell._webview.guilib = SimpleNamespace(renderer="wkwebview")
    assert api.get_reduce_transparency()

    shell.show_companion()
    native.setStyleMask_.assert_called_once_with(0)
    native.setAnimationBehavior_.assert_called_once_with(2)
    native.setOpaque_.assert_called_once_with(False)
    native.setHasShadow_.assert_called_once_with(False)
    native.setAcceptsMouseMovedEvents_.assert_called_once_with(True)
    native.setBackgroundColor_.assert_called_once_with("clear")
    assert [call.args for call in browser.webview.setValue_forKey_.call_args_list] == [
        (False, "drawsBackground"), (True, "drawsTransparentBackground"),
    ]
    interval, repeating, callback = foundation.NSTimer.timerWithTimeInterval_repeats_block_.call_args.args
    assert interval == pytest.approx(1 / 30) and repeating
    run_loop.addTimer_forMode_.assert_called_once_with(timer, "common")
    native.setIgnoresMouseEvents_.assert_called_once_with(True)

    mouse.x, mouse.y = 5, 446 - 25  # Inside the 6px hover padding.
    callback(timer)
    native.setIgnoresMouseEvents_.assert_called_with(False)
    evaluate = browser.webview.evaluateJavaScript_completionHandler_
    assert 'sanity:native-hover",{detail:{active:true,x:5.0,y:25.0}' in evaluate.call_args.args[0]
    assert evaluate.call_args.args[1] is None
    hover_calls = evaluate.call_count
    mouse.x = 5.5
    callback(timer)
    assert evaluate.call_count == hover_calls
    mouse.x = 5.75
    callback(timer)
    assert evaluate.call_count == hover_calls + 1
    assert "active:true,x:5.8,y:25.0" in evaluate.call_args.args[0]
    changes = native.setIgnoresMouseEvents_.call_count
    event.pressedMouseButtons.return_value = 1
    mouse.x = 450
    callback(timer)
    assert native.setIgnoresMouseEvents_.call_count == changes
    event.pressedMouseButtons.return_value = 0
    assert api.set_hit_rects([[430, 15, 20, 25]]) == {"ok": True, "count": 1}
    assert native.setIgnoresMouseEvents_.call_count == changes
    assert api.set_hit_rects(None) == {"ok": True, "count": 0}
    native.setIgnoresMouseEvents_.assert_called_with(True)
    assert "active:false" in evaluate.call_args.args[0]
    hover_calls = evaluate.call_count
    appkit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_.return_value = 20
    appkit.NSWindow.windowNumbersWithOptions_.return_value = [20, 10]
    assert api.set_hit_rects([[430, 15, 20, 25]]) == {"ok": True, "count": 1}
    assert evaluate.call_count == hover_calls
    appkit.NSWindow.windowNumbersWithOptions_.return_value = [10, 20]
    callback(timer)
    assert "active:true" in evaluate.call_args.args[0]
    shell.open_main_window()
    assert "active:false" in evaluate.call_args.args[0]
    assert shell._hover_state is None and shell._click_webview is None
    timer.invalidate.assert_called_once()
    shell.show_companion()
    shell.quit_app()
    assert timer.invalidate.call_count == 2


def test_qt_defers_topmost_change_until_show(tmp_path) -> None:
    shell, config, _, companion = make_shell(tmp_path)
    shell._webview.guilib = SimpleNamespace(renderer="qtwebengine")
    settings = config.update({"companion_on_top": False})
    shell.on_config_updated(settings)
    assert companion.hidden and companion.on_top
    assert shell.show_companion()["ok"]
    assert not companion.hidden and not companion.on_top


def test_companion_close_and_idempotent_quit(tmp_path, monkeypatch) -> None:
    shell, _, main, companion = make_shell(tmp_path)
    assert shell.on_companion_closing() is True
    main.destroy.assert_called_once()
    assert shell.on_main_closing() is True
    companion.destroy.assert_not_called()

    shell, _, main, companion = make_shell(tmp_path)
    assert shell.quit_app() == {"ok": True, "quitting": True}
    shell.quit_app()
    main.destroy.assert_called_once()
    companion.destroy.assert_called_once()

    # Under a live native guilib, quit_app hides immediately and defers destroy so any in-flight
    # pywebview js_bridge_call evaluate_js finishes before WKWebView tears down.
    shell, _, main, companion = make_shell(tmp_path)
    shell._webview.guilib = SimpleNamespace(renderer="wkwebview")
    monkeypatch.setattr(shell, "_start_macos_click_through", Mock())
    shell.show_companion()
    scheduled: list[tuple[float, object]] = []
    original_timer = desktop_shell.threading.Timer

    class FakeTimer:
        def __init__(self, delay, fn) -> None:
            self.delay = delay
            self.fn = fn
            self.daemon = False

        def start(self) -> None:
            scheduled.append((self.delay, self.fn))

    desktop_shell.threading.Timer = FakeTimer
    try:
        assert shell.quit_app() == {"ok": True, "quitting": True}
        assert companion.hidden and main.hidden
        companion.destroy.assert_not_called()
        main.destroy.assert_not_called()
        assert len(scheduled) == 1 and scheduled[0][0] == pytest.approx(0.15)
        scheduled[0][1]()
        companion.destroy.assert_called_once()
        main.destroy.assert_called_once()
    finally:
        desktop_shell.threading.Timer = original_timer


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_pet_svg_poses_references_and_verdicts() -> None:
    script = r"""
const assert = require('node:assert/strict');
global.window = {};
const pet = require('./static/pet-art.js');
assert.equal(window.SanityPetArt, pet);
const characters = {codex: [46, 43.5, true], gemini: [45.8, 51.0, true], claude: [45.5, 40.5, true]};
const motions = {
    idle: 'bob', chat: 'listen', running: 'rock', thinking: 'bob', dragging: 'float',
    full: 'proud', pass: 'jump-twice', degraded: 'derp', error: 'shake',
    stretch: 'squish', yawn: 'slow', hum: 'sway', pat: 'pat',
    edge_left: 'edge', edge_left_peek: 'peek', edge_right: 'edge', edge_right_peek: 'peek',
};
assert.deepEqual(pet.PET_SPRITE_POSES, Object.keys(motions));
assert.equal(pet.getPoseMotion('walk'), 'walk');
assert.equal(pet.getPoseMotion('constructor'), 'bob');
const seen = new Set();
for (const [id, [mx, my, hasBlink]] of Object.entries(characters)) {
    assert.deepEqual(pet.PET_CHARACTERS[id].mouth, {x: mx, y: my});
    assert.equal(pet.PET_CHARACTERS[id].hasBlink, hasBlink);
    const paths = Object.keys(motions).map((pose) => `/static/pets/${id}/${pose}.webp`);
    if (hasBlink) paths.push(`/static/pets/${id}/blink.webp`);
    assert.deepEqual(pet.getCharacterPreloadUrls(id), paths);
    for (const [mood, motion] of Object.entries(motions)) {
        const prefix = `test-${id}-${mood}`;
        assert.equal(pet.getPoseMotion(mood), motion);
        const html = pet.renderPetSvg(id, mood, { idPrefix: prefix });
        const fx = pet.renderPetFxSvg(id, mood, { idPrefix: prefix });
        assert.match(fx, /^<svg class="pet-fx-svg"[\s\S]*<\/svg>$/);
        assert.doesNotMatch(fx, /<(?:img|div)\b/);
        assert.ok(html.includes(fx));
        if (mood.startsWith('edge_')) assert.doesNotMatch(fx, /<g\b|<path\b|<text\b/);
        if (mood === 'hum') assert.match(fx, /♪/);
        if (mood === 'pat') assert.match(fx, /pet-pat-fx/);
        if (mood === 'yawn') assert.match(fx, /pet-yawn-fx/);
        if (mood === 'thinking') assert.match(fx, /pet-thinking-fx/);
        assert.ok(html.startsWith(
            `<div class="pet-sprite" data-pet="${id}" data-mood="${mood}" data-motion="${motion}" data-render-id="${prefix}"`
        ));
        assert.match(html, /<svg class="pet-fx-svg" viewBox="0 0 100 100" aria-hidden="true">/);
        assert.ok(html.includes(`<img class="pet-img pet-img-main" src="/static/pets/${id}/${mood}.webp"`));
        const blinkPath = `<img class="pet-img pet-img-blink" src="/static/pets/${id}/blink.webp"`;
        assert.equal(html.includes(blinkPath), mood === 'idle' && hasBlink);
        assert.doesNotMatch(html, /(?:https?:)?\/\//);
        const defs = [...html.matchAll(/<(?:linearGradient|radialGradient) id="([^"]+)"/g)].map(([, defId]) => defId);
        assert.ok(defs.length > 0);
        for (const defId of defs) {
            assert.ok(defId.startsWith(prefix + '-'));
            assert.ok(!seen.has(defId));
            seen.add(defId);
        }
        for (const [, definition] of html.matchAll(/url\(#([^)]+)\)/g)) assert.ok(defs.includes(definition));
        if (mood === 'full') assert.match(html, /pet-fist-group/);
        if (mood === 'pass') {
            for (const part of ['pet-pass-fx', 'pet-dust-left', 'pet-dust-right', 'pet-note-1', 'pet-note-2']) {
                assert.ok(html.includes(part));
            }
        }
        if (mood === 'degraded') {
            const {x: dmx, y: dmy} = pet.PET_CHARACTERS[id].degradedMouth || pet.PET_CHARACTERS[id].mouth;
            assert.ok(!html.includes('class="pet-derp-eyes"'));
            assert.ok(html.includes(`class="pet-mouth-drool" cx="${dmx}" cy="${dmy}"`));
            assert.ok(html.includes(`transform="translate(${dmx} ${dmy + 12})" style="--pet-drop-distance:${93 - (dmy + 12)}px"`));
            assert.ok(html.includes(`transform="translate(${dmx} 95)"`));
            for (const part of ['pet-drool-strand', 'pet-drool-drop-1', 'pet-drool-drop-2', 'pet-drool-puddle', 'pet-soul',
                'pet-dizzy-stars']) {
                assert.ok(html.includes(part));
            }
        }
    }
}
const alternate = pet.renderPetSvg('codex', 'idle', {idPrefix: 'alternate'});
assert.match(alternate, /data-render-id="alternate"/);
assert.match(alternate, /<linearGradient id="alternate-codex-fx"/);
assert.equal(
    pet.renderPetSvg('constructor', 'constructor', {idPrefix: 'fallback'}),
    pet.renderPetSvg('codex', 'idle', {idPrefix: 'fallback'}),
);
assert.notEqual(pet.renderPetSvg('codex'), pet.renderPetSvg('codex'));
assert.equal(pet.resolvePetCharacter({pet_follow_agent: true}, 'gemini_cli'), 'gemini');
assert.equal(pet.resolvePetCharacter({pet_follow_agent: true}, 'claude_code'), 'claude');
assert.equal(pet.resolvePetCharacter({pet_follow_agent: true, pet_character: 'claude'}, 'openai_api'), 'claude');
assert.equal(pet.resolvePetCharacter({pet_character: 'constructor'}, 'unknown'), 'codex');

const verdict = (sanity_score, weighted_score, attribution_code = 'HEALTHY', applied_standard) =>
    pet.classifyRunVerdict({
        status: 'completed',
        sanity_result: {sanity_score, grade: 'A', attribution_code, applied_standard},
        benchmark_report: { weighted_score },
        network_report: { ip_composite_score: 91 },
    });
assert.equal(verdict(96.4, 92).mood, 'full');
assert.equal(verdict(94.2, 100, 'HEALTHY_FULL_POWER').mood, 'full');
assert.equal(verdict(85, 88, 'HEALTHY', {correctness_full: 88}).mood, 'full');
assert.equal(verdict(82, 75).mood, 'pass');
assert.equal(verdict(74, 72, 'HEALTHY', {correctness_pass: 72}).mood, 'pass');
assert.equal(verdict(48.2, 49).mood, 'degraded');
assert.equal(verdict(97, 99, 'SESSION_POISONING_SUSPECTED').mood, 'degraded');
assert.equal(verdict(96, 93, 'GATEWAY_THROTTLED_OR_BLOCKED').mood, 'error');
assert.equal(pet.classifyRunVerdict({status: 'cancelled'}).mood, 'error');
for (const [score, mood] of [[85, 'full'], [84.99, 'pass'], [65, 'pass'], [64.99, 'degraded']]) {
    const record = pet.classifyRunVerdict({ip_composite_score: score});
    assert.equal(record.mood, mood);
    assert.equal(record.score, score);
    assert.equal(record.ipScore, score);
}
assert.match(pet.buildSpeechLine('codex', 'full', verdict(96.4, 92)), /96\.4/);
assert.doesNotMatch(pet.buildSpeechLine('claude', 'degraded', {score: null}), /\{score\}|NaN| 分/);
assert.notEqual(pet.buildSpeechLine('codex', 'greeting', null, 0), pet.buildSpeechLine('codex', 'greeting', null, 1));
assert.notEqual(pet.buildSpeechLine('gemini', 'chatter', null, 0), pet.buildSpeechLine('gemini', 'chatter', null, 1));
assert.notEqual(pet.buildSpeechLine('claude', 'interact', null, 0), pet.buildSpeechLine('claude', 'interact', null, 1));
for (const id of Object.keys(pet.PET_CHARACTERS)) {
    const line = pet.buildSpeechLine(id, 'running_case', null, 0, {index: 2, total: 4, title: '查询'});
    assert.match(line, /2\/4.*查询/);
    assert.doesNotMatch(pet.buildSpeechLine(id, 'running_case', null), /[{}]/);
}
assert.equal(pet.PET_CHARACTERS.gemini.derpEyes.left.iris, '#D24491');
assert.equal(pet.PET_CHARACTERS.gemini.derpEyes.right.iris, '#E09628');
assert.notEqual(pet.PET_CHARACTERS.gemini.derpEyes.left.iris, pet.PET_CHARACTERS.gemini.derpEyes.right.iris);
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=15)


def test_pet_webp_assets_are_served_and_transparency_key_safe(client, tmp_path) -> None:
    root = ROOT / "static" / "pets"
    ids = ("codex", "gemini", "claude")
    poses = (
        "idle", "chat", "running", "thinking", "dragging", "full", "pass", "degraded", "error",
        "stretch", "yawn", "hum", "pat", "edge_left", "edge_left_peek", "edge_right", "edge_right_peek",
    )
    expected = {root / pet / f"{pose}.webp" for pet in ids for pose in poses}
    expected.update(root / pet / "blink.webp" for pet in ("codex", "gemini", "claude"))
    assert len(expected) == 54
    assert {path for pet in ids for path in (root / pet).glob("*.webp")} == expected

    license_file = root / "LICENSE.md"
    license_response = client.get("/static/pets/LICENSE.md")
    assert license_file.is_file()
    assert license_response.status_code == 200
    assert license_response.content == license_file.read_bytes()

    try:
        from PIL import Image
    except ModuleNotFoundError:
        # macOS ImageIO can decode WebP when Pillow is unavailable (including Python 3.15).
        Image = None
        sips = shutil.which("sips")
        assert sips, "Install Pillow with WebP support to check sprite pixels on this platform"

    for path in sorted(expected):
        response = client.get(f"/static/pets/{path.relative_to(root).as_posix()}")
        assert response.status_code == 200, path
        assert response.headers["content-type"] == "image/webp", path
        assert response.content == path.read_bytes(), path
        if Image is not None:
            with Image.open(BytesIO(response.content)) as sprite:
                assert sprite.format == "WEBP" and sprite.mode == "RGBA", path
                assert sprite.size == (384, 384), path
                pixels = sprite.tobytes()
            key = (255, 0, 0)
        else:
            bmp = tmp_path / "sprite.bmp"
            subprocess.run([sips, "-s", "format", "bmp", str(path), "--out", str(bmp)],
                           check=True, capture_output=True, timeout=10)
            data = bmp.read_bytes()
            assert data[:2] == b"BM", path
            offset, header_size, width, height, planes, depth, compression = struct.unpack_from("<IIiiHHI", data, 10)
            masks = struct.unpack_from("<4I", data, 54)
            assert (width, abs(height), planes, depth) == (384, 384, 1, 32), path
            assert header_size >= 56 and compression == 3, path
            assert masks == (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000), path
            pixels = data[offset:offset + width * abs(height) * 4]
            assert len(pixels) == width * abs(height) * 4, path
            key = (0, 0, 255)  # BMP stores BGRA in this layout.
        assert 0 in pixels[3::4] and 255 in pixels[3::4], path
        assert not any(a and (c1, c2, c3) == key for c1, c2, c3, a in struct.iter_unpack("4B", pixels)), path
        if path.stem.startswith("edge_"):
            column = 0 if path.stem.startswith("edge_left") else 383
            assert 255 in pixels[4 * column + 3::384 * 4], path


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_canvas_animator_physics_and_pose_continuity() -> None:
    script = r"""
const assert = require('node:assert/strict');
const loaded = new Set();
global.devicePixelRatio = 4;
global.Image = class {
    set src(url) { this.url = url; loaded.add(url); queueMicrotask(() => this.onload()); }
    async decode() {}
};
let requests = 0;
global.requestAnimationFrame = () => ++requests;
global.cancelAnimationFrame = () => {};
const api = require('./static/pet-animator.js');

(async () => {
    const { springStep, computeTransitionBlend, stepDroolPhysics, computeDoubleJumpArc, drawDeformedSprite } = api;
    const initial = {value: 0, velocity: 0};
    assert.deepEqual(springStep(initial, 1, 100, 20, 10), springStep(initial, 1, 100, 20, .05));
    let spring = initial;
    for (let i = 0; i < 60; i++) {
        const next = springStep(spring, 1, 100, 20, 1 / 60);
        assert.ok(next.value >= spring.value && next.value <= 1);
        spring = next;
    }
    assert.ok(spring.value > .999);
    assert.equal(computeTransitionBlend(-.01), 0);
    assert.equal(computeTransitionBlend(0), 0);
    assert.ok(Math.abs(computeTransitionBlend(.34 * .525) - .5) < .001);
    assert.equal(computeTransitionBlend(.34), 1);
    assert.equal(computeTransitionBlend(0, .34, true), 1);
    for (let i = 1; i <= 34; i++) {
        assert.ok(computeTransitionBlend(i / 100) >= computeTransitionBlend((i - 1) / 100));
    }
    assert.ok(Math.abs(computeDoubleJumpArc(.525, 100) + 14) < 1e-9);
    assert.ok(Math.abs(computeDoubleJumpArc(1.565, 100) + 18) < 1e-9);
    for (const t of [0, .90, 1.00, 2.05, 2.60]) assert.equal(computeDoubleJumpArc(t), 0);

    let water = {drops: [], ripples: [], spawnIn: .62};
    const geometry = {x: 32, y: 46, floor: 94, gravity: 400};
    for (let i = 0; i < 36; i++) water = stepDroolPhysics(water, 1 / 60, geometry);
    assert.equal(water.drops.length, 0);
    for (let i = 0; i < 2; i++) water = stepDroolPhysics(water, 1 / 60, geometry);
    assert.equal(water.drops.length, 1);
    assert.equal(water.drops[0].vy, 12);
    water = stepDroolPhysics(water, 1 / 60, geometry);
    assert.ok(water.drops[0].vy > 12);
    for (let i = 0; i < 35; i++) water = stepDroolPhysics(water, 1 / 60, geometry);
    assert.equal(water.ripples.length, 1);
    assert.equal(water.ripples[0].x, 32);
    assert.equal(water.ripples[0].y, 94);
    for (let i = 0; i < 45; i++) water = stepDroolPhysics(water, 1 / 60, {...geometry, x: 40});
    assert.ok(water.ripples.every(({x}) => x !== 32));

    const calls = [];
    const ctx = new Proxy({
        drawImage(...args) { calls.push(args); },
        createLinearGradient: () => ({addColorStop() {}}),
        createRadialGradient: () => ({addColorStop() {}}),
    }, { get: (target, name) => target[name] ?? (() => {}) });
    const mesh = {
        size: 100, scaleX: 1.08, scaleY: 1.1, time: 1, pointerX: .3, pointerY: .1, headLag: .05, wave: 1,
        edgeSide: 'right', edgeWeight: 1, lean: .05, flying: false,
    };
    drawDeformedSprite(ctx, {}, mesh);
    assert.equal(calls.length, 1);
    const [, sx, sy, sourceWidth, sourceHeight, x, , width] = calls[0];
    assert.deepEqual([sx, sy, sourceWidth, sourceHeight], [0, 0, 384, 384]);
    assert.ok(Math.abs(x + width - 100) < 1e-9);

    const offscreen = () => ({getContext: () => ctx});
    const canvas = {clientWidth: 176, clientHeight: 178, ownerDocument: {createElement: offscreen}, getContext: () => ctx};
    const animator = new api.PetCanvasAnimator(canvas, {active: false, characterId: 'codex'});
    await Promise.all(['codex', 'claude', 'gemini'].map(api.preloadCharacter));
    assert.equal(loaded.size, 54);
    animator.draw();
    assert.equal(canvas.width, 440);
    assert.equal(canvas.height, 445);
    assert.match(animator.currentSprite().url, /idle\.webp$/);

    const before = animator.rig.scaleY;
    animator.setState({pose: 'full'});
    assert.equal(animator.rig.scaleY, before);
    animator.advance(.05);
    assert.match(animator.currentSprite().url, /idle\.webp$/);
    assert.ok(animator.rig.scaleY.value < 1);
    animator.advance(.05);
    animator.advance(.02);
    assert.equal(animator.currentSprite(), animator.blendCanvas);
    const interrupted = animator.rig.scaleY.value;
    animator.setState({pose: 'pass'});
    assert.equal(animator.rig.scaleY.value, interrupted);
    assert.notEqual(animator.currentSprite(), animator.image);
    for (let i = 0; i < 50; i++) animator.advance(1 / 60);
    assert.match(animator.currentSprite().url, /pass\.webp$/);
    assert.ok(animator.rig.offsetY.value < 0);
    for (let i = 0; i < 25; i++) animator.advance(1 / 60);
    assert.ok(animator.rig.offsetY.value < 0);

    animator.setState({pose: 'walk', walkFacing: 'left'});
    animator.advance(1 / 60);
    assert.ok(animator.rig.flipX.value > 0 && animator.rig.flipX.value < 1);
    for (let i = 0; i < 20; i++) animator.advance(1 / 60);
    assert.ok(animator.rig.flipX.value < -.95);
    animator.setState({pose: 'edge_left', edgeSide: 'left'});
    animator.advance(.05);
    const anchor = animator.edgeAnchor();
    assert.ok(anchor < 0 && anchor > -1);
    const tuckedSlide = animator.rig.edgeSlide.value;
    animator.setState({pose: 'edge_left_peek'});
    assert.equal(animator.edgeAnchor(), anchor);
    assert.match(animator.image.url, /edge_left_peek\.webp$/);
    for (let i = 0; i < 30; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /edge_left_peek\.webp$/);
    assert.ok(animator.rig.edgeSlide.value < tuckedSlide - 0.10);
    animator.setState({pose: 'edge_top', edgeSide: 'top'});
    for (let i = 0; i < 30; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.equal(animator.verticalEdgeAnchor(), -1);
    assert.match(animator.currentSprite().url, /idle\.webp$/);
    const restTopReveal = animator.rig.edgeReveal.value;
    animator.setState({pose: 'edge_top_peek', edgeSide: 'top'});
    for (let i = 0; i < 35; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /idle\.webp$/);
    assert.ok(animator.rig.edgeReveal.value > restTopReveal + 0.14);
    animator.setState({pose: 'edge_bottom', edgeSide: 'bottom'});
    for (let i = 0; i < 35; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.equal(animator.verticalEdgeAnchor(), 1);
    assert.match(animator.currentSprite().url, /idle\.webp$/);
    const restBottomReveal = animator.rig.edgeReveal.value;
    animator.setState({pose: 'edge_bottom_peek', edgeSide: 'bottom'});
    for (let i = 0; i < 35; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /idle\.webp$/);
    assert.ok(animator.rig.edgeReveal.value > restBottomReveal + 0.14);
    animator.setState({characterId: 'gemini', pose: 'chat', edgeSide: null, bubbleSide: 'right', speaking: true, chatVariant: 1});
    for (let i = 0; i < 25; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /full\.webp$/);
    assert.ok(animator.rig.tilt.value > 0.01);
    animator.setState({characterId: 'gemini', pose: 'chat', edgeSide: null, bubbleSide: 'right', speaking: true, chatVariant: 2});
    for (let i = 0; i < 25; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /thinking\.webp$/);
    animator.setState({characterId: 'gemini', pose: 'dragging', edgeSide: null});
    for (let i = 0; i < 25; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.match(animator.currentSprite().url, /dragging\.webp$/);
    animator.setState({characterId: 'codex', pose: 'dragging', edgeSide: null, dragVelX: 1400, dragVelY: -200});
    for (let i = 0; i < 5; i++) animator.advance(1 / 60);
    assert.ok(animator.rig.tilt.value < 0 && animator.rig.tilt.value > -.28);

    animator.setState({pose: 'degraded'});
    assert.equal(animator.transition.fromPose, 'dragging');
    assert.equal(animator.transition.toPose, 'degraded');
    assert.ok(animator.dust.some(({x}) => x < .5) && animator.dust.some(({x}) => x > .5));
    for (let i = 0; i < 65; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.ok(animator.drool.drops.length || animator.drool.ripples.length);
    animator.setState({characterId: 'gemini', pose: 'gemini_levitate'});
    for (let i = 0; i < 35; i++) { animator.advance(1 / 60); animator.draw(); }
    assert.ok(animator.rig.offsetY.value < -0.05);
    assert.ok(animator.rig.shadowScale.value < 0.9);
    const art = require('./static/pet-art.js');
    const actions = Object.values(art.PET_CHARACTERS).flatMap(({id, signatureActions}) =>
        signatureActions.map(pose => [id, pose]));
    assert.equal(actions.length, 15);
    assert.equal(Object.keys(art.PET_SIGNATURE_ACTIONS).length, 15);
    for (const [charId, pose] of actions) {
        const action = art.PET_SIGNATURE_ACTIONS[pose];
        assert.equal(art.resolveSpritePose(pose), action.sprite);
        assert.equal(art.getPoseMotion(pose), action.motion);
        animator.setState({characterId: charId, pose});
        assert.equal(animator.transition.toMotion, action.motion);
        assert.ok(animator.sparks.length > 0 && animator.sparks.length <= 12);
        for (let i = 0; i < 30; i++) {
            animator.advance(1 / 60);
            animator.draw();
        }
    }
    animator.setState({pose: 'running', runPhase: 'network'});
    animator.advance(.05);
    animator.draw();
    animator.setState({pose: 'thinking', runPhase: 'case'});
    animator.setHover(true);
    animator.advance(.05);
    animator.draw();
    assert.equal(animator.hovering, true);
    animator.setHover(false);
    for (let i = 0; i < 60; i++) animator.advance(1 / 60);
    assert.equal(animator.sparks.length, 0);
    animator.setReducedMotion(true);
    animator.advance(.05);
    animator.draw();
    assert.deepEqual(animator.drool.drops, []);
    animator.setActive(true);
    for (let i = 0; i < 16; i++) animator.onFrame(1000 + i * 17);
    assert.equal(animator.frame, null);
    animator.destroy();

    const pet = new api.PetCanvasAnimator(canvas);
    const step = (count, dt = .01) => {
        for (let i = 0; i < count; i++) pet.advance(dt);
    };
    for (const [characterId, blinkPose, clickPose, peak] of [
        ['codex', 'blink', 'chat', 1], ['gemini', 'blink', 'full', 1], ['claude', 'blink', 'chat', 1],
    ]) {
        pet.setState({characterId, pose: 'idle'});
        const nextBlinkInSec = pet.getDiagnostics().nextBlinkInSec;
        if (blinkPose) {
            assert.ok(nextBlinkInSec >= 4 && nextBlinkInSec <= 8);
        } else {
            assert.equal(nextBlinkInSec, null);
            assert.equal(pet.blinkAt, Infinity);
            assert.equal(pet.blinkDouble, false);
        }
        step(300);
        const idleDraw = () => {
            calls.length = 0;
            pet.draw();
            return calls.find(([image]) => image.url?.endsWith('/idle.webp')).slice(5);
        };
        const initialGeometry = idleDraw();
        step(100);
        assert.ok(idleDraw().every((value, index) => Math.abs(value - initialGeometry[index]) < 1e-9));
        assert.ok(Math.abs(pet.rig.offsetY.value) < 1e-9);
        assert.ok(Math.abs(pet.rig.scaleY.value - 1) < 1e-9);
        assert.deepEqual([pet.getDiagnostics().blinkPose, pet.getDiagnostics().clickPose], [blinkPose, clickPose]);

        if (blinkPose) {
            const deformedSprite = () => {
                calls.length = 0;
                pet.draw();
                const deformedDraws = calls.filter((args) => args.length === 9);
                assert.equal(deformedDraws.length, 1);
                return deformedDraws[0][0];
            };
            const assertBlinkDraws = () => {
                pet.time = pet.blinkAt + .02;
                assert.ok(Math.abs(pet.blinkAlpha() - peak / 2) < 1e-9);
                assert.equal(deformedSprite(), pet.blendCanvas);
                pet.time = pet.blinkAt + .10;
                assert.equal(pet.blinkAlpha(), peak);
                assert.ok(deformedSprite().url?.endsWith('/' + blinkPose + '.webp'));
            };
            const random = Math.random;
            try {
                Math.random = () => 0;
                pet.scheduleNextBlink();
                assert.ok(Math.abs(pet.getDiagnostics().nextBlinkInSec - api.BLINK_MIN_SECONDS) < 1e-9);
                assert.equal(pet.blinkDouble, true);
                Math.random = () => .99;
                pet.scheduleNextBlink();
                assert.ok(Math.abs(pet.getDiagnostics().nextBlinkInSec - 7.96) < 1e-9);
                assertBlinkDraws();
                pet.time = pet.blinkAt + .175;
                assert.ok(Math.abs(pet.blinkAlpha() - peak / 2) < 1e-9);
                pet.time = pet.blinkAt + api.BLINK_DURATION_SECONDS + .001;
                assert.equal(pet.blinkAlpha(), 0);
                assert.ok(pet.getDiagnostics().nextBlinkInSec >= 4);
                for (const pose of ['edge_top', 'edge_bottom']) {
                    pet.setState({pose});
                    step(60);
                    assertBlinkDraws();
                }
            } finally {
                Math.random = random;
            }
        } else {
            const assertNoBlink = () => {
                assert.equal(pet.blinkAlpha(), 0);
                calls.length = 0;
                pet.draw();
                assert.ok(calls.every(([image]) => !image.url?.endsWith('/pat.webp')));
            };
            for (const pose of ['idle', 'edge_top', 'edge_top_peek', 'edge_bottom', 'edge_bottom_peek']) {
                pet.setState({pose});
                step(60);
                assertNoBlink();
                step(1000);
                assertNoBlink();
            }
        }

        pet.setState({pose: 'idle'});
        step(60);
        pet.triggerClickFeedback();
        const feedback = pet.clickFeedback;
        assert.equal(feedback.duration, .26);
        step(6);
        calls.length = 0;
        pet.draw();
        assert.ok(calls.some(([image]) => image === pet.blendCanvas));
        step(7);
        calls.length = 0;
        pet.draw();
        assert.ok(calls.some(([image]) => image.url?.endsWith('/' + clickPose + '.webp')));
        assert.ok(pet.rig.offsetY.value < 0);
        pet.triggerClickFeedback();
        assert.notEqual(pet.clickFeedback, feedback);
        assert.equal(pet.clickFeedback.elapsed, 0);
        step(25);
        assert.equal(pet.getDiagnostics().clickFeedbackActive, true);
        step(2);
        assert.equal(pet.getDiagnostics().clickFeedbackActive, false);

        pet.triggerClickFeedback();
        pet.setState({pose: 'dragging', dragVelX: 100});
        assert.equal(pet.getDiagnostics().clickFeedbackActive, false);
        assert.equal(pet.blinkAlpha(), 0);
        pet.triggerClickFeedback();
        assert.equal(pet.getDiagnostics().clickFeedbackActive, false);
        pet.setState({pose: 'idle'});
        assert.equal(pet.dropRebound.duration, .21);
        step(8);
        assert.ok(pet.rig.scaleY.value < 1);
        assert.ok(pet.rig.scaleX.value > 1);
        step(12);
        assert.equal(pet.getDiagnostics().dropReboundActive, true);
        step(2);
        assert.equal(pet.getDiagnostics().dropReboundActive, false);
        assert.ok(pet.transition);
    }

    pet.triggerClickFeedback();
    pet.pause();
    assert.equal(pet.getDiagnostics().active, false);
    assert.equal(pet.getDiagnostics().frameRunning, false);
    assert.equal(pet.getDiagnostics().clickFeedbackActive, false);
    assert.deepEqual(pet.dragVelocity, {x: 0, y: 0});
    assert.deepEqual(pet.rig.scaleY, {value: 1, velocity: 0});
    assert.deepEqual(pet.dust, []);
    const pausedTime = pet.time;
    step(1000);
    pet.resume();
    assert.equal(pet.time, pausedTime);
    assert.equal(pet.poseTime, 0);
    assert.equal(pet.getDiagnostics().pose, 'idle');
    assert.ok(pet.getDiagnostics().nextBlinkInSec >= 4 && pet.getDiagnostics().nextBlinkInSec <= 8);
    assert.equal(pet.getDiagnostics().frameRunning, true);
    pet.setState({pose: 'dragging'});
    pet.setState({pose: 'idle'});
    pet.triggerClickFeedback();
    pet.setReducedMotion(true);
    assert.equal(pet.getDiagnostics().frameRunning, false);
    assert.equal(pet.getDiagnostics().dropReboundActive, false);
    assert.equal(pet.getDiagnostics().clickFeedbackActive, false);
    pet.triggerClickFeedback();
    pet.setState({pose: 'dragging'});
    pet.setState({pose: 'idle'});
    assert.equal(pet.getDiagnostics().clickFeedbackActive, false);
    assert.equal(pet.getDiagnostics().dropReboundActive, false);
    assert.equal(pet.getDiagnostics().frameRunning, false);
    assert.equal(pet.blinkAlpha(), 0);
    assert.equal(loaded.size, 54);
    pet.destroy();
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=15)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_companion_interaction_and_sprite_lifecycle() -> None:
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');

let tick = 0, nextId = 0;
const timers = new Map();
const addTimer = (callback, delay, repeat = 0) => {
    const id = ++nextId;
    timers.set(id, {callback, at: tick + delay, repeat});
    return id;
};
global.setTimeout = addTimer;
global.setInterval = (fn, delay) => addTimer(fn, delay, delay);
global.clearTimeout = global.clearInterval = (id) => timers.delete(id);
global.requestAnimationFrame = (fn) => addTimer(() => fn(tick), 16);
global.cancelAnimationFrame = global.clearTimeout;
const origin = Date.now();
Date.now = () => origin + tick;
Math.random = () => .5;
Object.defineProperty(global, 'performance', {value: {now: () => tick}});
const motion = Object.assign(new EventTarget(), {matches: false});
global.matchMedia = (query) => query.includes('reduced-motion') ? motion : Object.assign(new EventTarget(), {matches: false});
let focused = true, component, factory;
let verified = false;
process.once('beforeExit', () => {
    if (!process.exitCode) assert.equal(verified, true, 'smoke test reached its final assertion');
});
const watchers = [];
const settle = async () => {
    for (;;) {
        await new Promise(setImmediate);
        let notified = false;
        for (const watcher of watchers) {
            const value = component[watcher.key];
            if (value === watcher.value) continue;
            const prior = watcher.value;
            watcher.value = value;
            watcher.fn(value, prior);
            notified = true;
        }
        if (!notified) return;
    }
};
const advance = async (ms) => {
    const end = tick + ms;
    for (;;) {
        const next = [...timers.entries()].sort((a, b) => a[1].at - b[1].at)[0];
        if (!next || next[1].at > end) break;
        const [id, timer] = next;
        tick = timer.at;
        if (timer.repeat) timer.at += timer.repeat;
        else timers.delete(id);
        timer.callback();
        await settle();
    }
    tick = end;
    await settle();
};

const bounds = {ok: true, x: 97, y: 250, width: 452, height: 446, screen_width: 1000, screen_height: 800};
const moves = [];
const expanded = [];
const hitRects = [];
let mainOpened = 0, dragOrigin;
let animationState, animatorStopped, animationActive, animationReduced, velocity, clickFeedbacks = 0;
const rectangles = {
    '.pet-stage': {x: 0, y: 248, width: 176, height: 198},
    '.pet-figure': {x: 0, left: 0, y: 248, top: 248, width: 176, height: 198},
    '.floating-pill': {x: 88, y: 364, width: 268, height: 56},
    '.panel': {x: 106, y: 15, width: 338, height: 326},
    '.disabled-mode': {x: 255, y: 380, width: 180, height: 42},
};
global.window = Object.assign(new EventTarget(), {pywebview: {api: {
    get_desktop_status: async () => ({companion_visible: true, platform: 'macos'}),
    get_companion_bounds: async () => ({...bounds}),
    move_companion_to: async (x, y, flush) => {
        moves.push({x, y, flush});
        bounds.x = x;
        bounds.y = y;
        return {ok: true, x, y};
    },
    set_companion_expanded: (...args) => { expanded.push(args); },
    set_hit_rects: async (rects) => { hitRects.push(rects); },
    open_main_window: async () => { mainOpened++; },
    begin_drag: async (anchorSide, anchorVertical) => (dragOrigin = {
        ...bounds,
        anchorSide: anchorSide ?? component.bubbleSide,
        anchorVertical: anchorVertical ?? component.bubbleVSide,
    }),
    drag_to_offset: async (dx, dy) => {
        const ox = dragOrigin.anchorSide === 'left' ? 0 : 276;
        const oy = dragOrigin.anchorVertical === 'top' ? 0 : 248;
        bounds.x = Math.max(-ox, Math.min(bounds.screen_width - ox - 176, dragOrigin.x + dx));
        bounds.y = Math.max(-oy, Math.min(bounds.screen_height - oy - 198, dragOrigin.y + dy));
        return {ok: true, x: bounds.x, y: bounds.y};
    },
    end_drag: async () => ({ok: true}),
}}});
global.document = Object.assign(new EventTarget(), {
    hasFocus: () => focused,
    activeElement: null,
    documentElement: {dataset: {}},
    body: {classList: {toggle() {}}, style: {setProperty() {}}},
});
let hover, hoverPointer;
window.SanityPetAnimator = { PetCanvasAnimator: class {
    setActive(value) { animationActive = value; }
    setReducedMotion(value) { animationReduced = value; }
    pause() { animationActive = false; }
    triggerClickFeedback() { if (!animationReduced) clickFeedbacks++; }
    getDiagnostics() { return {active: animationActive, pose: animationState.pose}; }
    setState(state) { animationState = state; }
    setHover(value) { hover = value; }
    setPointer(x, y) { hoverPointer = [x, y]; }
    setDragVelocity(x, y) { velocity = [x, y]; }
    destroy() { animatorStopped = true; }
}};
global.Alpine = {data: (name, register) => {
    assert.equal(name, 'sanityCompanion');
    factory = register;
}};
require('./static/pet-art.js');
require('./static/companion.js');
document.dispatchEvent(new Event('alpine:init'));
component = factory();
component.$watch = (key, fn) => watchers.push({key, fn, value: component[key]});
component.$nextTick = (fn) => queueMicrotask(fn);
component.$refs = {petCanvas: {}};
component.$root = {querySelector: (name) => ({
    getBoundingClientRect: () => component.bubbleSide === 'right' && ['.pet-stage', '.pet-figure'].includes(name)
        ? {...rectangles[name], x: 276, left: 276} : rectangles[name],
})};
component.loadInitialState = () => {};
const panel = {closest: () => true};
const backdrop = {closest: () => null};
const loseFocus = () => {
    focused = false;
    window.dispatchEvent(new Event('blur'));
};

(async () => {
    const html = fs.readFileSync('static/companion.html', 'utf8');
    assert.match(html, /<canvas class="pet-canvas"/);
    assert.doesNotMatch(html, /@dblclick|pet-a"|pet-b"/);
    component.init();
    await settle();
    assert.equal(animationState.pose, 'idle');
    assert.deepEqual(hitRects.at(-1), [[0, 248, 176, 198]]);

    const target = {
        setPointerCapture() {}, hasPointerCapture: () => true, releasePointerCapture() {},
        getBoundingClientRect: () => ({left: 0, top: 0, width: 176, height: 198}),
    };
    const pointerEvent = {button: 0, isPrimary: true, pointerType: 'mouse', currentTarget: target,
        pointerId: 1, screenX: 500, screenY: 450, clientX: 40, clientY: 30, timeStamp: tick};
    const click = () => {
        component.pointerDown(pointerEvent);
        component.pointerUp(pointerEvent);
    };
    click();
    assert.equal(component.view, 'chat');
    assert.equal(clickFeedbacks, 1);
    await settle();
    assert.equal(animationState.pose, 'chat');
    assert.deepEqual(hitRects.at(-1), [[0, 248, 176, 198], [106, 15, 338, 326]]);
    click();
    await settle();
    assert.equal(mainOpened, 1);
    await component.refreshDesktop();

    component.setView('chat');
    component.backdropPointerDown({target: panel});
    assert.equal(component.view, 'chat');
    component.backdropPointerDown({target: backdrop});
    assert.equal(component.view, 'collapsed');
    await settle();
    assert.equal(animationState.pose, 'idle');
    assert.deepEqual(hitRects.at(-1), [[0, 248, 176, 198]]);

    component.setView('chat');
    document.activeElement = {tagName: 'SELECT'};
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'chat');
    document.activeElement = null;
    const down = new Event('mousedown');
    Object.defineProperty(down, 'target', {value: panel});
    document.dispatchEvent(down);
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'chat');
    await advance(700);
    component.pending = 'run';
    await settle();
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'collapsed');
    assert.equal(component.panelClosing, true);
    assert.equal(component.busy, true);
    assert.equal(component.panelView, 'chat');
    assert.equal(hitRects.at(-1).length, 1);
    component.setView('chat');
    assert.equal(component.panelClosing, false);
    await advance(200);
    assert.equal(component.panelView, 'chat');
    assert.equal(component.panelClosing, false);
    window.dispatchEvent(new Event('sanity:outside-click'));
    assert.equal(component.view, 'collapsed');
    assert.equal(component.panelClosing, true);
    assert.equal(component.busy, true);
    await advance(4450);
    assert.equal(component.panelClosing, false);
    assert.equal(component.runPoseAlt, true);
    assert.equal(animationState.pose, 'thinking');
    component.activeRunId = 'pace';
    component.handleEvent({event: 'network.progress', run_id: 'pace', payload: {stage: 'compare_exits'}});
    assert.equal(component.runPhase, 'network');
    component.handleEvent({event: 'benchmark.case_started', run_id: 'pace', payload: {
        index: 2, total: 4, title: '多轮查询',
    }});
    assert.equal(component.runPhase, 'case');
    assert.match(component.chatterLine, /2\/4/);
    assert.match(component.speechLine, /多轮查询|2\/4/);
    await advance(4800);
    assert.equal(animationState.pose, 'codex_outline');
    await advance(11200);
    assert.ok(component.character.linePools.running_wait.includes(component.chatterLine));
    component.triggerSignatureInteract();
    assert.equal(component.mood, 'codex_praise');
    assert.ok(component.character.linePools.running_wait.includes(component.chatterLine));
    assert.equal(component.busy, true);
    component.activeRunId = null;
    component.pending = '';
    component.setView('chat');
    loseFocus();
    focused = true;
    await advance(150);
    assert.equal(component.view, 'chat');
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'collapsed');

    focused = true;
    component.showVerdict({ip_composite_score: 92}, 'codex', null);
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'result');
    window.dispatchEvent(new Event('sanity:outside-click'));
    assert.equal(component.view, 'result');
    await advance(350);
    window.dispatchEvent(new Event('sanity:outside-click'));
    assert.equal(component.view, 'collapsed');
    component.showVerdict({ip_composite_score: 92}, 'codex', null);
    await advance(4000);
    loseFocus();
    await advance(150);
    assert.equal(component.view, 'collapsed');
    await advance(35000);
    assert.equal(component.edgeState, 'none');
    await advance(9999);
    assert.equal(component.edgeState, 'none');
    await advance(1);
    assert.equal(component.edgeState, 'walking');
    await component.leaveEdgeCling();

    focused = true;
    component.setView('chat');
    await advance(17000);
    component.panelActivity();
    await advance(17999);
    assert.equal(component.view, 'chat');
    await advance(1);
    assert.equal(component.view, 'collapsed');
    component.lastVerdict = null;
    await settle();
    await advance(4046);
    component.petPointerEnter(pointerEvent);
    await advance(420);
    assert.equal(component.patting, true);
    await advance(16);
    assert.equal(animationState.pose, 'pat');
    await advance(1600);
    assert.equal(component.patting, false);
    component.petPointerLeave();
    await advance(13500 - 4046 - 420 - 16 - 1600);
    assert.equal(component.idleAction, 'yawn');
    await advance(3700);
    assert.equal(component.idleAction, null);

    const untilEdge = component.lastActiveAt - Date.now() + 35000;
    await advance(untilEdge);
    assert.equal(component.edgeState, 'walking');
    assert.equal(component.walkFacing, 'left');
    await advance(1100);
    assert.equal(component.edgeState, 'clinging');
    assert.equal(animationState.pose, 'edge_left');
    assert.equal(bounds.x, 0);
    assert.ok(moves.length > 10);
    assert.ok(moves.every(({flush}) => flush));
    component.petPointerEnter(pointerEvent);
    await settle();
    await advance(160);
    assert.equal(animationState.pose, 'edge_left_peek');
    component.petPointerLeave();
    await settle();
    await advance(12000);
    assert.equal(component.edgePeeking, true);
    await advance(2600);
    assert.equal(component.edgePeeking, false);
    const opened = component.toggleBubble();
    assert.equal(component.view, 'chat');
    await settle();
    await advance(240);
    await opened;
    assert.equal(component.edgeState, 'none');
    assert.equal(bounds.x, 28);
    assert.equal(component.view, 'chat');
    assert.deepEqual(expanded.at(-1), ['chat', null, null, 'left']);

    component.collapse();
    bounds.x = 780;
    component.pointerDown({...pointerEvent, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 550, timeStamp: tick + 40});
    assert.deepEqual(velocity, [1250, 0]);
    component.pointerUp(pointerEvent);
    await settle();
    await advance(160);
    assert.equal(component.edgeSide, 'right');
    assert.equal(component.edgeState, 'clinging');
    assert.equal(bounds.x, 548);

    // Drag all the way from right wall to left edge without invisible window margin blocking.
    component.pointerDown({...pointerEvent, screenX: 900, screenY: 500, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 20, screenY: 500, timeStamp: tick + 40});
    component.pointerUp({...pointerEvent, screenX: 20, screenY: 500, timeStamp: tick + 50});
    await settle();
    await advance(260);
    assert.equal(component.edgeSide, 'left');
    assert.equal(component.edgeState, 'clinging');
    assert.equal(component.bubbleSide, 'left');
    assert.equal(bounds.x, 0);

    // Drag up to the top edge -> snaps to top hanging mode, hover peeks, click hops down with top bubble anchor.
    component.pointerDown({...pointerEvent, screenX: 80, screenY: 500, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 460, screenY: -200, timeStamp: tick + 40});
    component.pointerUp({...pointerEvent, screenX: 460, screenY: -200, timeStamp: tick + 50});
    await settle();
    await advance(260);
    assert.equal(component.edgeSide, 'top');
    assert.equal(component.edgeState, 'clinging');
    assert.equal(component.bubbleVSide, 'top');
    assert.equal(animationState.pose, 'edge_top');
    assert.equal(bounds.y, 0);
    component.petPointerEnter(pointerEvent);
    await settle();
    assert.equal(animationState.pose, 'edge_top_peek');
    component.petPointerLeave();
    const openedTop = component.toggleBubble();
    assert.equal(component.view, 'chat');
    await settle();
    await advance(240);
    await openedTop;
    assert.equal(component.edgeState, 'none');
    assert.equal(bounds.y, 28);
    assert.equal(expanded.at(-1)[4], 'top');

    // Drag down to bottom edge -> snaps to bottom peeking mode, hover peeks, click hops up.
    component.collapse();
    component.pointerDown({...pointerEvent, screenX: 460, screenY: 80, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 460, screenY: 800, timeStamp: tick + 40});
    component.pointerUp({...pointerEvent, screenX: 460, screenY: 800, timeStamp: tick + 50});
    await settle();
    await advance(260);
    assert.equal(component.edgeSide, 'bottom');
    assert.equal(component.edgeState, 'clinging');
    assert.equal(component.bubbleVSide, 'bottom');
    assert.equal(animationState.pose, 'edge_bottom');
    assert.equal(bounds.y, 354);
    component.petPointerEnter(pointerEvent);
    await settle();
    assert.equal(animationState.pose, 'edge_bottom_peek');
    component.petPointerLeave();
    const leftBottom = component.leaveEdgeCling();
    await settle();
    await advance(240);
    await leftBottom;
    assert.equal(bounds.y, 326);

    // Idle auto-walk moves vertically to top when nearest to top edge.
    bounds.x = 360;
    bounds.y = 40;
    component.bubbleSide = 'left';
    component.bubbleVSide = 'top';
    await component.startEdgeWalk();
    await advance(500);
    assert.equal(component.edgeSide, 'top');
    assert.equal(component.edgeState, 'clinging');
    assert.equal(bounds.y, 0);
    const leftTop = component.leaveEdgeCling();
    await settle();
    await advance(240);
    await leftTop;

    // Return to right wall before checking run wake-up.
    component.bubbleVSide = 'bottom';
    bounds.y = 250;
    await component.enterEdgeCling('right', bounds.y);
    await advance(160);
    assert.equal(component.edgeSide, 'right');
    assert.equal(bounds.x, 548);

    component.trackRun('r1', undefined, {agent_id: 'codex', codex_model: 'test'});
    await settle();
    await advance(240);
    assert.equal(component.edgeState, 'none');
    assert.equal(bounds.x, 520);
    assert.equal(animationState.pose, 'running');

    component.activeRunId = null;
    await settle();
    await component.enterEdgeCling('right', bounds.y);
    await advance(160);
    component.showVerdict({ip_composite_score: 93}, 'codex', null);
    assert.equal(component.view, 'collapsed');
    await settle();
    await advance(240);
    assert.equal(bounds.x, 520);
    assert.equal(component.view, 'result');
    assert.equal(animationState.pose, 'full');
    assert.deepEqual(expanded.at(-1), ['result', null, null, 'right']);

    component.applyConfig({pet_character: 'gemini'});
    await settle();
    await advance(160);
    assert.equal(animationState.characterId, 'gemini');
    component.collapse();
    component.lastVerdict = null;
    component.applyConfig({pet_edge_cling_enabled: false, pet_edge_cling_delay_sec: 15});
    await settle();
    await advance(25000);
    assert.equal(component.edgeState, 'none');
    component.triggerSignatureInteract();
    await settle();
    assert.ok(component.interactPose && component.chatterLine);
    const firstInteraction = component.interactPose;
    component.triggerSignatureInteract();
    const secondInteraction = component.interactPose;
    component.triggerSignatureInteract();
    assert.equal(new Set([firstInteraction, secondInteraction, component.interactPose]).size, 3);
    assert.equal(component.interactAction.id, firstInteraction);
    await advance(4300);
    assert.equal(component.interactPose, null);
    assert.equal(component.chatterLine, '');

    focused = false;
    const nativeHover = (detail) => window.dispatchEvent(Object.assign(new Event('sanity:native-hover'), {detail}));
    const hoverX = (component.bubbleSide === 'right' ? 276 : 0) + 44;
    const head = {active: true, x: hoverX, y: 297.5};
    nativeHover(head);
    assert.equal(component.lastActiveAt, Date.now());
    assert.equal(hover, true);
    assert.deepEqual(hoverPointer, [-0.5, -0.5]);
    await advance(420);
    assert.equal(component.patCombo, 1);
    nativeHover({...head, y: 247});
    assert.equal(hover, false);
    assert.deepEqual(hoverPointer, [0, 0]);
    await advance(1600);
    nativeHover(head);
    await advance(420);
    assert.equal(component.patCombo, 2);
    assert.ok(component.character.linePools.pat_combo.includes(component.chatterLine));
    nativeHover({active: false});
    await advance(12000);
    assert.equal(component.patCombo, 0);

    component.edgeState = 'clinging';
    nativeHover(head);
    assert.equal(component.edgePeeking, true);
    nativeHover({active: false});
    assert.equal(component.edgePeeking, false);
    component.edgeState = 'none';

    bounds.x = 200;
    component.triggerSignatureInteract();
    component.idleAction = 'yawn';
    component.patting = true;
    component.pointerDown({...pointerEvent, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 600, timeStamp: tick + 300});
    assert.equal(component.dragging, true);
    assert.equal(component.idleAction, null);
    assert.equal(component.patting, false);
    assert.equal(component.interactPose, null);
    assert.equal(component.interactSpeech, '');
    assert.equal(component.chatterLine, '');
    nativeHover(head);
    assert.equal(hover, false);
    component.pointerUp(pointerEvent);
    await settle();
    assert.equal(component.dragging, false);
    assert.ok(component.character.linePools.drag_drop.includes(component.chatterLine));
    const landedAt = {...bounds};
    const landedHitRects = hitRects.length;
    await advance(250);
    assert.deepEqual(bounds, landedAt);
    assert.equal(hitRects.length, landedHitRects);
    assert.equal(component.view, 'collapsed');
    component.setView('result');
    await settle();
    // Every verdict mood (degraded, full, pass, error) recovers back to normal pose & status
    // 1 minute after the user clicks the popup or pet.
    const verdictCases = [
        { record: { ip_composite_score: 40 }, agent: 'gemini_cli', mood: 'degraded', status: '降智 40.0', trigger: () => component.onPanelPointerDown() },
        { record: { status: 'completed', sanity_result: { sanity_score: 96.5, grade: 'S', attribution_code: 'HEALTHY_FULL_POWER', attribution_title: '满血状态', summary: 'ok' } }, agent: 'codex', mood: 'full', status: '满血 96.5', trigger: () => component.onPanelPointerDown() },
        { record: { status: 'completed', sanity_result: { sanity_score: 84.0, benchmark_component: 84.0, grade: 'B', attribution_code: 'HEALTHY_PASS', attribution_title: '表现合格', summary: 'ok' } }, agent: 'claude_code', mood: 'pass', status: '合格 84.0', trigger: () => component.toggleBubble() },
        { record: { status: 'failed', error_message: 'timeout' }, agent: 'codex', mood: 'error', status: '执行异常', trigger: () => component.backdropPointerDown({ target: backdrop }) },
    ];
    for (const item of verdictCases) {
        component.showVerdict(item.record, item.agent, null);
        await settle();
        assert.equal(component.view, 'result');
        assert.equal(component.mood, item.mood);
        assert.equal(component.statusState, item.mood);
        assert.equal(component.statusText, item.status);
        await advance(65000);
        assert.equal(component.mood, item.mood);
        assert.equal(component.statusText, item.status);
        item.trigger();
        await settle();
        await advance(59999);
        assert.equal(component.mood, item.mood);
        assert.equal(component.statusState, item.mood);
        assert.equal(component.statusText, item.status);
        await advance(1);
        assert.equal(component.lastVerdict, null);
        assert.equal(component.mood, 'idle');
        assert.equal(component.statusState, 'idle');
        assert.equal(component.statusText, `${component.character.name} · 就绪`);
        assert.equal(component.view, 'collapsed');
    }
    component.triggerSignatureInteract();
    assert.ok(component.interactPose);
    window.dispatchEvent(new Event('sanity:companion-hidden'));
    await settle();
    assert.equal(window.__sanityPetDiagnostics().active, false);
    assert.equal(component.interactPose, null);
    assert.equal(component.chatterLine, '');
    assert.equal(component.speaking, false);
    await advance(60000);
    assert.equal(component.idleAction, null);
    window.dispatchEvent(new Event('sanity:companion-shown'));
    await settle();
    assert.deepEqual(window.__sanityPetDiagnostics(), {active: true, pose: 'idle'});
    document.hidden = true;
    document.dispatchEvent(new Event('visibilitychange'));
    assert.equal(window.__sanityPetDiagnostics().active, false);
    document.hidden = false;
    document.dispatchEvent(new Event('visibilitychange'));
    assert.deepEqual(window.__sanityPetDiagnostics(), {active: true, pose: 'idle'});

    const clicksBeforeToggle = clickFeedbacks;
    component.toggleBubble();
    assert.equal(component.view, 'chat');
    component.toggleBubble();
    assert.equal(component.view, 'collapsed');
    assert.equal(clickFeedbacks, clicksBeforeToggle + 2);
    motion.matches = true;
    motion.dispatchEvent(new Event('change'));
    component.applyConfig({pet_edge_cling_enabled: true});
    await advance(40000);
    assert.equal(component.idleAction, null);
    assert.equal(component.edgeState, 'none');
    component.toggleBubble();
    assert.equal(component.view, 'chat');
    component.toggleBubble();
    assert.equal(component.view, 'collapsed');
    assert.equal(clickFeedbacks, clicksBeforeToggle + 2);
    component.applyConfig({pet_edge_cling_enabled: false});
    component.pointerDown({...pointerEvent, timeStamp: tick});
    component.pointerMove({...pointerEvent, screenX: 530, timeStamp: tick + 40});
    assert.equal(component.dragging, true);
    component.pointerUp(pointerEvent);
    await settle();
    assert.equal(component.dragging, false);
    assert.equal(component.view, 'collapsed');
    motion.matches = false;
    motion.dispatchEvent(new Event('change'));

    component.setView('result');
    await settle();
    component.applyConfig({companion_mode: 'floating'});
    await settle();
    assert.equal(window.__sanityPetDiagnostics().active, false);
    assert.deepEqual(hitRects.at(-1), [[88, 364, 268, 56], [106, 15, 338, 326]]);
    component.applyConfig({companion_mode: 'off'});
    await settle();
    assert.deepEqual(hitRects.at(-1), [[255, 380, 180, 42]]);

    component.destroy();
    await settle();
    assert.equal(timers.size, 0);
    assert.equal(animatorStopped, true);
    assert.equal(window.__sanityPetDiagnostics, undefined);
    verified = true;
})().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=15)


def test_windows_rounded_hit_region_resize_position_notify_and_tray(windows_companion, monkeypatch) -> None:
    shell, companion, user32, _ = windows_companion
    gdi32 = desktop_shell._win32_gdi32()
    dwmapi = desktop_shell._win32_dwmapi()
    gdi32.CreateRoundRectRgn = Mock(side_effect=range(200, 260))

    controller = SimpleNamespace(NotifyParentWindowPositionChanged=Mock(), DefaultBackgroundColor=None)
    webview = SimpleNamespace(
        DefaultBackgroundColor=None,
        CoreWebView2=SimpleNamespace(Controller=controller),
        Invalidate=Mock(),
    )
    companion.native.browser = SimpleNamespace(webview=webview)
    companion.native.Invalidate = Mock()

    # Moving notifies WebView2 on the same UI-thread dispatch.
    companion.native.BeginInvoke.reset_mock()
    shell._move_companion_window(120, 80)
    companion.native.BeginInvoke.assert_called_once()
    controller.NotifyParentWindowPositionChanged.assert_called_once()

    # Rounded hit regions in floating mode use CreateRoundRectRgn with exact 0px exterior margin.
    res = shell.set_hit_rects([[88, 364, 268, 56, 20, 0], [8, 74, 348, 280, 20, 0]])
    assert res == {"ok": True, "count": 2}
    assert shell._hit_rects == [(88.0, 364.0, 268.0, 56.0), (8.0, 74.0, 348.0, 280.0)]
    assert gdi32.CreateRoundRectRgn.call_count == 2
    assert gdi32.CreateRoundRectRgn.call_args_list[0].args == (110, 455, 445, 525, 50, 50)
    assert user32.SetWindowRgn.call_args.args[1] == 200

    # Switching pet -> floating shrinks via UI-thread SetWindowPos, clears region, re-applies DWM & notifies controller.
    user32.SetWindowPos.reset_mock()
    user32.SetWindowRgn.reset_mock()
    dwmapi.DwmExtendFrameIntoClientArea.reset_mock()
    controller.NotifyParentWindowPositionChanged.reset_mock()
    shell.on_config_updated(shell._config.update({"companion_mode": "floating"}))
    assert user32.SetWindowPos.call_count >= 1
    assert user32.SetWindowPos.call_args.args[4:6] == (455, 535)
    assert user32.SetWindowPos.call_args.args[6] == (0x0004 | 0x0010 | 0x0020)
    assert user32.SetWindowRgn.call_args_list[0].args[1].value is None
    assert dwmapi.DwmExtendFrameIntoClientArea.call_count >= 1
    assert controller.NotifyParentWindowPositionChanged.call_count >= 1
    assert companion.native.Invalidate.call_count >= 1
    assert webview.Invalidate.call_count >= 1


def test_companion_hide_tray_and_surface_config(client, tmp_path) -> None:
    # Surface config validates without busting health cache.
    assert client.get("/api/config").json()["companion_surface"] == "glass"
    for surface in ("solid", "high_contrast", "glass"):
        res = client.put("/api/config", json={"companion_surface": surface})
        assert res.status_code == 200 and res.json()["companion_surface"] == surface
    assert client.put("/api/config", json={"companion_surface": "neon"}).status_code == 422

    # /api/desktop/companion/hide route + same-origin guard.
    shell, _, main, companion = make_shell(tmp_path)
    client.app.state.desktop_shell = shell
    shell.show_companion(hide_main=True)
    assert client.post("/api/desktop/companion/hide", headers={"Origin": "https://evil.example"}).status_code == 403

    # Without a native tray icon, hide_companion safely falls back to restoring main window so app is never stranded.
    hidden = client.post("/api/desktop/companion/hide")
    assert hidden.status_code == 200
    payload = hidden.json()
    assert payload["ok"] is True and payload["fallback_main"] is True
    assert payload["companion_visible"] is False and payload["main_visible"] is True

    # With an active tray icon, hide_companion keeps main hidden and tray can restore the companion.
    shell.show_companion(hide_main=True)
    shell._tray_icon = object()
    hidden_with_tray = shell.hide_companion()
    assert hidden_with_tray["ok"] is True and hidden_with_tray["tray_available"] is True
    assert hidden_with_tray["companion_visible"] is False and hidden_with_tray["main_visible"] is False
    assert companion.hidden and main.hidden
    shell._tray_toggle_companion()
    assert shell.status()["companion_visible"] is True and not companion.hidden


def test_companion_panel_dropdowns_no_miscollapse_and_ux_controls() -> None:
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');

const html = fs.readFileSync('static/companion.html', 'utf8');
const css = fs.readFileSync('static/companion.css', 'utf8');
assert.doesNotMatch(html + css, /#ff0000/i);
assert.match(html, /role="combobox"/);
assert.match(html, /隐藏桌宠/);
assert.match(html, /切换桌宠：/);
assert.match(css, /:root\[data-surface="solid"\]/);
assert.match(css, /:root\[data-surface="high_contrast"\]/);

let now = 1000;
Date.now = () => now;
const timers = new Map();
let nextTimer = 1;
global.setTimeout = (fn, delay = 0) => {
    const id = nextTimer++;
    timers.set(id, {fn, at: now + Math.max(0, delay)});
    return id;
};
global.clearTimeout = (id) => { timers.delete(id); };
global.setInterval = () => 9999;
global.clearInterval = () => {};
global.requestAnimationFrame = () => 1;
global.cancelAnimationFrame = () => {};
global.matchMedia = () => ({matches: false, addEventListener() {}, removeEventListener() {}});
global.WebSocket = class { addEventListener() {} close() {} };
global.location = {href: 'http://127.0.0.1:18920/companion', protocol: 'http:'};
const savedPatches = [];
global.fetch = async (path, options) => {
    if (path === '/api/config' && options?.method === 'PUT') {
        const patch = JSON.parse(options.body);
        savedPatches.push(patch);
        return {ok: true, json: async () => patch};
    }
    return {ok: true, json: async () => ({})};
};
const settle = async () => { for (let i = 0; i < 6; i++) await Promise.resolve(); };
const advance = async (ms) => {
    const target = now + ms;
    while (true) {
        let next;
        for (const [id, entry] of timers) {
            if (entry.at <= target && (!next || entry.at < next.entry.at)) next = {id, entry};
        }
        if (!next) break;
        timers.delete(next.id);
        now = next.entry.at;
        next.entry.fn();
        await settle();
    }
    now = target;
    await settle();
};

let focused = true;
const hitRects = [];
const loggedEvents = [];
let hideCalls = 0;
global.window = Object.assign(new EventTarget(), {
    pywebview: {api: {
        get_desktop_status: async () => ({companion_visible: true, platform: 'windows'}),
        get_companion_bounds: async () => ({ok: true, x: 500, y: 200, width: 476, height: 524, screen_width: 1440, screen_height: 900}),
        set_companion_expanded: async () => ({ok: true}),
        set_hit_rects: async (rects) => { hitRects.push(rects); },
        hide_companion: async () => { hideCalls++; return {ok: true, tray_available: true}; },
        log_companion_event: async (event, detail) => { loggedEvents.push({event, detail}); },
    }},
});
global.document = Object.assign(new EventTarget(), {
    hasFocus: () => focused,
    activeElement: null,
    documentElement: {dataset: {}, toggleAttribute() {}},
    body: {classList: {toggle() {}}, style: {setProperty() {}}},
});
let factory;
global.Alpine = {data: (_name, fn) => { factory = fn; }};
require('./static/pet-art.js');
require('./static/companion.js');
document.dispatchEvent(new Event('alpine:init'));
const component = factory();
const watchers = [];
component.$watch = (key, fn) => watchers.push({key, fn, value: component[key]});
const flushWatch = () => {
    for (const w of watchers) {
        const next = component[w.key];
        if (next !== w.value) { w.value = next; w.fn(next); }
    }
};
component.$nextTick = (fn) => queueMicrotask(fn);
component.$refs = {petCanvas: {}};
const rectMap = {
    '.pet-stage': {x: 300, y: 326, width: 176, height: 198},
    '.floating-pill': {x: 88, y: 364, width: 268, height: 56},
    '.panel': {x: 8, y: 60, width: 348, height: 290, offsetLeft: 8, offsetTop: 60, offsetWidth: 348, offsetHeight: 290, classList: {contains: (c) => c === 'panel'}},
    '#companion-effort-options': {x: 240, y: 180, width: 96, height: 110},
};
component.$root = {
    querySelector: (sel) => {
        const r = rectMap[sel];
        if (!r) return null;
        return {...r, focus() {}, scrollIntoView() {}, getBoundingClientRect: () => r};
    },
};
component.loadInitialState = () => {};

(async () => {
    component.init();
    component.models = [{slug: 'gpt-6.2-sol', display_name: 'GPT-6.2 Sol', supported_reasoning_levels: ['low', 'medium', 'high', 'xhigh']}];
    await settle();
    flushWatch();
    await settle();

    let runStarts = 0;
    component.startRun = () => { runStarts++; };

    // Bug 1: open panel, open effort dropdown, transient blur must NOT collapse, selecting option works without triggering startRun.
    component.setView('chat');
    flushWatch();
    await settle();
    component.onPanelPointerDown({target: {closest: (sel) => sel.includes('dropdown-field')}});
    component.toggleMenu('effort');
    assert.equal(component.openMenu, 'effort');
    focused = false;
    window.dispatchEvent(new Event('blur'));
    await advance(250);
    assert.equal(component.view, 'chat');
    assert.equal(component.openMenu, 'effort');
    component.selectMenuOption('effort', 'xhigh');
    assert.equal(component.effort, 'xhigh');
    assert.equal(component.effortTouched, true);
    assert.equal(component.openMenu, null);
    assert.equal(component.view, 'chat');

    // Bug 1: tier click inside panel updates tier and survives transient blur.
    component.onPanelPointerDown({target: {closest: (sel) => sel === '.panel'}});
    component.selectTier('deep');
    focused = false;
    window.dispatchEvent(new Event('blur'));
    await advance(250);
    assert.equal(component.tier, 'deep');
    assert.equal(component.view, 'chat');

    // Escape closes open menu first, second Escape collapses panel.
    component.toggleMenu('model');
    assert.equal(component.openMenu, 'model');
    component.onEscape({preventDefault() {}});
    assert.equal(component.openMenu, null);
    assert.equal(component.view, 'chat');
    assert.equal(runStarts, 0);

    // Panel hover prevents idle auto-collapse; clicking outside collapses & logs structured reason.
    component.panelHovered = true;
    component.panelActivity();
    await advance(25000);
    assert.equal(component.view, 'chat');
    component.backdropPointerDown({target: {closest: () => null}});
    await settle();
    assert.equal(component.view, 'collapsed');
    assert.equal(window.__sanityCompanionEvents.at(-1).reason, 'backdrop');
    assert.equal(loggedEvents.at(-1).detail.reason, 'backdrop');

    // Bug 2: Windows floating mode sends exact rounded hit rects (radius=20, pad=0) for pill & card, and only pill when collapsed.
    component.applyConfig({companion_mode: 'floating'});
    component.setView('chat');
    flushWatch();
    await settle();
    assert.deepEqual(hitRects.at(-1), [[88, 364, 268, 56, 20, 0], [8, 60, 348, 290, 20, 0]]);
    component.collapse(false, 'manual');
    flushWatch();
    await advance(220);
    assert.deepEqual(hitRects.at(-1), [[88, 364, 268, 56, 20, 0]]);

    // UX 2: surface cycles glass -> solid -> high_contrast -> glass & reflects dataset.surface.
    await component.cycleSurface();
    assert.equal(component.companionSurface, 'solid');
    assert.equal(document.documentElement.dataset.surface, 'solid');
    await component.cycleSurface();
    assert.equal(component.companionSurface, 'high_contrast');
    assert.equal(document.documentElement.dataset.surface, 'high_contrast');
    assert.equal(component.characterLabel('codex'), 'Codex');
    assert.equal(component.characterLabel('gemini'), 'Gemini');
    assert.equal(component.characterLabel('claude'), 'Claude');

    // UX 1: hideCompanion calls native hide_companion cleanly.
    await component.hideCompanion();
    assert.equal(hideCalls, 1);
    assert.equal(component.companionVisible, false);

    component.destroy();
})().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=15)


def test_windows_pet_animation_effect_hints():
    readme_zh = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (ROOT / "README_EN.md").read_text(encoding="utf-8")
    index_html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    companion_html = (ROOT / "static" / "companion.html").read_text(encoding="utf-8")
    companion_js = (ROOT / "static" / "companion.js").read_text(encoding="utf-8")
    companion_css = (ROOT / "static" / "companion.css").read_text(encoding="utf-8")

    assert "Windows 设置 → 辅助功能 → 视觉效果" in readme_zh
    assert "prefers-reduced-motion: reduce" in readme_zh
    assert "Settings → Accessibility → Visual effects → Animation effects" in readme_en
    assert "prefers-reduced-motion: reduce" in readme_en

    assert "companion-motion-note" in index_html
    assert "isWindows && settingsDraft.companion_mode === 'pet'" in index_html
    assert "Windows 设置 → 辅助功能 → 视觉效果" in index_html
    assert "reducedMotionQuery" in app_js
    assert "检测到 Windows 系统「动画效果」已关闭" in app_js

    assert "platform === 'windows' && mode === 'pet' && reducedMotionActive" in companion_html
    assert "reducedMotionActive: reducedMotion.matches" in companion_js
    assert "this.reducedMotionActive = reducedMotion.matches;" in companion_js
    assert ".motion-hint" in companion_css
    assert "#ff0000" not in companion_css.lower()


def test_winforms_show_companion_does_not_deadlock_with_ui_thread(tmp_path: Path, monkeypatch) -> None:
    import threading
    import core.desktop_shell as shell_mod

    monkeypatch.setattr(shell_mod, "is_windows", lambda: True)
    monkeypatch.setattr(shell_mod, "is_macos", lambda: False)
    fake_user32 = SimpleNamespace(
        SetWindowRgn=lambda hwnd, rgn, redraw: 1,
        GetDpiForWindow=lambda hwnd: 96,
    )
    fake_gdi32 = SimpleNamespace(
        CreateRectRgn=lambda *args: 301,
        CombineRgn=lambda *args: 1,
        DeleteObject=lambda *args: 1,
    )
    fake_dwmapi = SimpleNamespace(
        DwmSetWindowAttribute=lambda *args: 0,
        DwmExtendFrameIntoClientArea=lambda *args: 0,
    )
    monkeypatch.setattr(shell_mod, "_win32_user32", lambda: fake_user32)
    monkeypatch.setattr(shell_mod, "_win32_gdi32", lambda: fake_gdi32)
    monkeypatch.setattr(shell_mod, "_win32_dwmapi", lambda: fake_dwmapi)

    controller, _, main_win, companion_win = make_shell(tmp_path)
    companion_win.native = SimpleNamespace(
        Handle=9001, InvokeRequired=False, scale_factor=1.0, ShowInTaskbar=True,
        ClientSize=SimpleNamespace(Width=476, Height=524),
    )

    ui_done = threading.Event()
    ui_error: list[BaseException] = []
    original_show = companion_win.show

    def blocking_show() -> None:
        def ui_thread() -> None:
            try:
                controller._prepare_win32_companion_on_ui(companion_win.native, False)
                assert controller.status()["companion_visible"] is True
            except BaseException as exc:
                ui_error.append(exc)
            finally:
                ui_done.set()

        thread = threading.Thread(target=ui_thread, daemon=True)
        thread.start()
        assert ui_done.wait(timeout=2.0), "AB-BA deadlock detected between show_companion() and WinForms UI thread!"
        thread.join(timeout=1.0)
        original_show()

    companion_win.show = blocking_show
    result = controller.show_companion(hide_main=True)
    assert result["ok"] is True
    assert ui_error == []
    assert main_win.hidden is True


def test_macos_hide_companion_keeps_dock_hidden_when_tray_active(tmp_path: Path, monkeypatch) -> None:
    import core.desktop_shell as shell_mod

    monkeypatch.setattr(shell_mod, "is_macos", lambda: True)
    monkeypatch.setattr(shell_mod, "is_windows", lambda: False)
    controller, _, _, _ = make_shell(tmp_path)
    dock_calls: list[bool] = []
    monkeypatch.setattr(
        controller, "_sync_macos_dock_visibility",
        lambda *, hide_dock, activate_main=False: dock_calls.append(hide_dock),
    )
    monkeypatch.setattr(controller, "_refresh_tray", lambda settings=None: None)
    controller._tray_icon = object()
    controller.show_companion(hide_main=True)
    dock_calls.clear()

    hidden = controller.hide_companion()
    assert hidden["ok"] is True
    assert hidden["companion_visible"] is False
    assert dock_calls[-1] is True


def test_space_switch_preserves_edge_cling_and_unified_bubble_markup() -> None:
    import json
    import shutil
    import subprocess

    companion_html = (ROOT / "static" / "companion.html").read_text(encoding="utf-8")
    companion_css = (ROOT / "static" / "companion.css").read_text(encoding="utf-8")
    assert "bubble-surface" in companion_html
    assert "bubble-frame" in companion_html
    assert "has-unified-shape" in companion_html
    assert "speech-tail" not in companion_html
    assert "speech-tail" not in companion_css
    assert "#ff0000" not in companion_css.casefold()

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    script = f"""
const fs = require("fs");
const vm = require("vm");
let registered = null;
const doc = {{ hidden: false, listeners: {{}}, addEventListener(e, fn) {{ this.listeners[e] = fn; }}, removeEventListener() {{}}, body: {{ classList: {{ toggle() {{}} }}, style: {{ setProperty() {{}} }} }}, documentElement: {{ dataset: {{}}, toggleAttribute() {{}} }} }};
const win = {{
  innerWidth: 1200, innerHeight: 800,
  addEventListener() {{}}, removeEventListener() {{}},
  matchMedia: () => ({{ matches: false, addEventListener() {{}}, removeEventListener() {{}} }}),
  SanityPetArt: {{
    PET_CHARACTERS: {{ codex: {{ id: "codex", name: "Codex", accent: "#5b8def", interactActions: [{{ id: "pat", icon: "x", label: "x" }}] }} }},
    petId: (id) => id || "codex",
    getPoseMotion: () => "idle",
  }},
}};
const ctx = vm.createContext({{
  window: win, globalThis: win, document: doc, location: {{ href: "http://127.0.0.1/", protocol: "http:" }},
  matchMedia: win.matchMedia,
  Alpine: {{ data(name, factory) {{ if (name === "sanityCompanion") registered = factory; }} }},
  setTimeout, clearTimeout, setInterval, clearInterval,
  requestAnimationFrame: () => 1, cancelAnimationFrame() {{}},
  URL, CustomEvent: class {{}}, console,
}});
vm.runInContext(fs.readFileSync({json.dumps(str(ROOT / "static" / "companion.js"))}, "utf8"), ctx);
doc.listeners["alpine:init"]?.();
const vmObj = registered();
vmObj.config = {{ companion_mode: "pet", pet_character: "codex", pet_edge_cling_enabled: true }};
vmObj.desktopMode = true;
vmObj.companionVisible = true;
vmObj.edgeState = "clinging";
vmObj.edgeSide = "right";
doc.hidden = true;
vmObj.syncAnimationVisibility();
const duringHidden = {{ edgeState: vmObj.edgeState, edgeSide: vmObj.edgeSide }};
doc.hidden = false;
vmObj.syncAnimationVisibility();
const afterReturn = {{ edgeState: vmObj.edgeState, edgeSide: vmObj.edgeSide }};
vmObj.companionVisible = false;
vmObj.syncAnimationVisibility();
const afterTrayHide = {{ edgeState: vmObj.edgeState, edgeSide: vmObj.edgeSide }};
console.log(JSON.stringify({{ duringHidden, afterReturn, afterTrayHide }}));
"""
    proc = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
    result = json.loads(proc.stdout.strip())
    assert result["duringHidden"] == {"edgeState": "clinging", "edgeSide": "right"}
    assert result["afterReturn"] == {"edgeState": "clinging", "edgeSide": "right"}
    assert result["afterTrayHide"] == {"edgeState": "none", "edgeSide": None}
