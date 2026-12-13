from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    proc = subprocess.run(
        [node, "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout.strip())


def test_pet_animator_adaptive_idle_and_active_fps() -> None:
    script = r"""
const assert = require("node:assert/strict");
global.Image = class FakeImage {
    set src(url) {
        this.url = url;
        this.naturalWidth = this.naturalHeight = 384;
        this.onload?.();
    }
};
global.requestAnimationFrame = () => 1;
global.cancelAnimationFrame = () => {};

const art = require("./static/pet-art.js");
const api = require("./static/pet-animator.js");

let drawCount = 0;
const noop = () => {};
const ctx = new Proxy({
    drawImage() {},
    createLinearGradient: () => ({ addColorStop: noop }),
    createRadialGradient: () => ({ addColorStop: noop }),
}, { get: (target, name) => target[name] ?? noop });
const offscreen = () => ({ width: 0, height: 0, getContext: () => ctx });
const listeners = new Set();
const canvas = {
    clientWidth: 176, clientHeight: 198, width: 0, height: 0,
    ownerDocument: {
        createElement: offscreen,
        addEventListener(type, fn) { listeners.add(fn); },
        removeEventListener(type, fn) { listeners.delete(fn); },
    },
    getContext: () => ctx,
};

let pointerSample = { x: 0, y: 0 };
const anim = new api.PetCanvasAnimator(canvas, {
    active: true,
    characterId: "codex",
    mood: "idle",
    reducedMotion: false,
    getPointer: () => pointerSample,
});
const origDraw = anim.draw.bind(anim);
anim.draw = () => { drawCount++; origDraw(); };

let now = 1000;
function drive(durationMs, stepMs) {
    const startDraw = drawCount;
    const startTime = anim.time;
    const steps = Math.round(durationMs / stepMs);
    for (let i = 0; i < steps; i++) {
        now += stepMs;
        anim.onFrame(now);
    }
    return { draws: drawCount - startDraw, elapsedSec: anim.time - startTime };
}

// 1. Settle initial idle aura spring (~0.5s), then measure 1s of calm idle on 60Hz and 120Hz.
drive(600, 1000 / 60);
assert.equal(anim.isCalmState(), true);
const idle60Hz = drive(1000, 1000 / 60);
const idle120Hz = drive(1000, 1000 / 120);

// 2. Calm clinging-idle (edge_right, edge_top) settles to ~28 FPS as well.
anim.setState({ pose: "edge_right", edgeSide: "right" });
assert.equal(anim.isCalmState(), false);
drive(900, 1000 / 60);
assert.equal(anim.isCalmState(), true);
const edgeIdle = drive(1000, 1000 / 60);

// 3. Return to calm idle, wait for a fresh idle draw, then verify zero-lag wakeup on very next 60Hz frame.
anim.setState({ pose: "idle", edgeSide: null });
drive(900, 1000 / 60);
assert.equal(anim.isCalmState(), true);

// Align to a frame that just drew in idle cadence (so nextFrame is ~35.7ms away).
let guard = 0;
const beforeAlign = drawCount;
while (drawCount === beforeAlign && guard++ < 10) {
    now += 1000 / 60;
    anim.onFrame(now);
}
assert.equal(drawCount, beforeAlign + 1);

// Trigger click feedback -> must draw immediately on the very next 60Hz tick (+16.67ms).
anim.triggerClickFeedback();
assert.equal(anim.isCalmState(), false);
now += 1000 / 60;
const beforeClickWake = drawCount;
anim.onFrame(now);
const clickWakeDraws = drawCount - beforeClickWake;

// Let click feedback settle back to calm idle, then test pose change wakeup.
drive(700, 1000 / 60);
assert.equal(anim.isCalmState(), true);
const beforePoseAlign = drawCount;
guard = 0;
while (drawCount === beforePoseAlign && guard++ < 10) {
    now += 1000 / 60;
    anim.onFrame(now);
}
anim.setState({ pose: "dragging" });
assert.equal(anim.isCalmState(), false);
now += 1000 / 60;
const beforeDragWake = drawCount;
anim.onFrame(now);
const dragWakeDraws = drawCount - beforeDragWake;
const dragActive = drive(1000, 1000 / 60);
const beforeFastDrag = drawCount;
for (let i = 0; i < 144; i++) {
    anim.setDragVelocity(100 + i, 0);
    drive(1000 / 144, 1000 / 144);
}
const fastDrag = drawCount - beforeFastDrag;

// 4. Other active states stay at 60 FPS.
anim.setState({ pose: "walk", walkFacing: "left" });
const walkActive = drive(1000, 1000 / 60);

anim.setState({ pose: "idle", speaking: true });
drive(500, 1000 / 60);
const speakingActive = drive(1000, 1000 / 60);

// 5. Pointer movement via getPointer wakes immediately on next frame without setPointer().
anim.setState({ pose: "idle", speaking: false });
drive(900, 1000 / 60);
assert.equal(anim.isCalmState(), true);
const beforePtrAlign = drawCount;
guard = 0;
while (drawCount === beforePtrAlign && guard++ < 10) {
    now += 1000 / 60;
    anim.onFrame(now);
}
pointerSample = { x: 0.6, y: -0.3 };
assert.equal(anim.isCalmState(), false);
now += 1000 / 60;
const beforePtrWake = drawCount;
anim.onFrame(now);
const pointerWakeDraws = drawCount - beforePtrWake;

// 6. Hidden pause and reduced-motion stay intact.
for (let i = 0; i < 100; i++) {
    canvas.ownerDocument.hidden = true;
    for (const fn of listeners) fn();
    anim.invalidate();
    assert.equal(anim.frame, null);
    canvas.ownerDocument.hidden = false;
    for (const fn of listeners) fn();
    assert.notEqual(anim.frame, null);
}
anim.pause();
const pausedFrame = anim.frame;
const pausedActive = anim.active;
anim.resume();
anim.setReducedMotion(true);
const reducedFrame = anim.frame;
anim.destroy();
assert.equal(listeners.size, 0);

console.log(JSON.stringify({
    frameMs: api.FRAME_MS,
    idleFrameMs: api.IDLE_FRAME_MS,
    idle60Hz,
    idle120Hz,
    edgeIdle,
    clickWakeDraws,
    dragWakeDraws,
    pointerWakeDraws,
    dragActive, fastDrag,
    walkActive,
    speakingActive,
    pausedFrame,
    pausedActive,
    reducedFrame,
}));
"""
    res = _run_node(script)
    assert 24 <= res["idle60Hz"]["draws"] <= 30
    assert 24 <= res["idle120Hz"]["draws"] <= 30
    assert 24 <= res["edgeIdle"]["draws"] <= 30
    # Real elapsed dt preserved in calm idle (~1.0s per 1000ms)
    assert abs(res["idle60Hz"]["elapsedSec"] - 1.0) < 0.06
    assert abs(res["idle120Hz"]["elapsedSec"] - 1.0) < 0.06
    # Instant zero-lag wakeup on very next 60Hz frame
    assert res["clickWakeDraws"] == 1
    assert res["dragWakeDraws"] == 1
    assert res["pointerWakeDraws"] == 1
    # Active states stay at 60 FPS
    assert 58 <= res["dragActive"]["draws"] <= 61
    assert 58 <= res["walkActive"]["draws"] <= 61
    assert 58 <= res["speakingActive"]["draws"] <= 61
    assert 58 <= res["fastDrag"] <= 61
    # Pause and reduced-motion intact
    assert res["pausedActive"] is False and res["pausedFrame"] is None
    assert res["reducedFrame"] is None


def test_dashboard_visibility_aware_polling() -> None:
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

let fakeNow = 100000;
const RealDate = Date;
class FakeDate extends RealDate {
    static now() { return fakeNow; }
}

const intervals = new Map();
const timeouts = new Set();
let nextIntervalId = 1;
const docListeners = new Map();
const doc = {
    hidden: false,
    documentElement: { dataset: {} },
    addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, new Set());
        docListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
        docListeners.get(type)?.delete(fn);
    },
    dispatch(type) {
        for (const fn of [...(docListeners.get(type) ?? [])]) fn({ type });
    },
};

const sockets = [];
class FakeWebSocket {
    static OPEN = 1;
    static CLOSED = 3;
    constructor(url) {
        this.url = String(url);
        this.readyState = FakeWebSocket.OPEN;
        this.closed = false;
        sockets.push(this);
        queueMicrotask(() => this.onopen?.());
    }
    close() {
        this.closed = true;
        this.readyState = FakeWebSocket.CLOSED;
    }
}

const win = {
    localStorage: { getItem: () => null, setItem() {} },
    addEventListener() {},
    removeEventListener() {},
    setInterval(fn, ms) {
        const id = nextIntervalId++;
        intervals.set(id, { fn, ms });
        return id;
    },
    clearInterval(id) { intervals.delete(id); },
    setTimeout() { timeouts.add(++nextIntervalId); return nextIntervalId; },
    clearTimeout(id) { timeouts.delete(id); },
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    SanityPetArt: require("./static/pet-art.js"),
};

const ctx = vm.createContext({
    window: win,
    globalThis: win,
    document: doc,
    location: { href: "http://127.0.0.1:8765/", protocol: "http:" },
    Date: FakeDate,
    WebSocket: FakeWebSocket,
    URL,
    URLSearchParams,
    fetch: async () => ({ status: 200, ok: true, json: async () => ({ vendors: [], model_tracks: [] }) }),
    cancelAnimationFrame() {},
    requestAnimationFrame: () => 1,
    console,
    Intl, setImmediate,
});
vm.runInContext(fs.readFileSync("./static/app.js", "utf8"), ctx);

(async () => {
    const dash = win.sanityDashboard();
    dash.$watch = () => {};
    dash.$nextTick = (fn) => fn();
    dash.queueChart = () => {};
    dash.queueRadar = () => {};
    dash.loadConfig = async () => {};
    dash.loadSuites = async () => {};
    dash.refreshModels = async () => {};
    dash.refreshAgents = async () => {};
    dash.loadHistory = async () => {};
    dash.refreshUpdateStatus = async () => {};

    let healthCalls = 0;
    let snifferCalls = 0;
    dash.refreshHealth = () => { healthCalls++; return Promise.resolve(); };
    dash.refreshSniffer = () => { snifferCalls++; return Promise.resolve(); };

    dash.init();
    await Promise.resolve();
    assert.equal(intervals.size, 1);
    const [pollTimer] = [...intervals.values()];
    assert.equal(pollTimer.ms, 8000);
    // Reset counters after init's immediate calls
    healthCalls = 0;
    snifferCalls = 0;

    // 1. Visible & idle: every 8s tick refreshes health & sniffer.
    for (let i = 0; i < 3; i++) {
        fakeNow += 8000;
        pollTimer.fn();
    }
    const visibleHealth = healthCalls;
    const visibleSniffer = snifferCalls;

    // 2. Hidden & idle: throttled to ~45s (5 ticks = 40s -> 0 refreshes; 6th tick = 48s -> 1 refresh).
    healthCalls = 0;
    snifferCalls = 0;
    doc.hidden = true;
    doc.dispatch("visibilitychange");
    const ws = sockets[0];
    assert.equal(ws.closed, false);

    // Advance 40s (5 x 8s): no health/sniffer refresh, WS stays open until > 40000ms since last seen.
    for (let i = 0; i < 5; i++) {
        fakeNow += 8000;
        pollTimer.fn();
    }
    const hidden40sHealth = healthCalls;
    const hidden40sSniffer = snifferCalls;
    const wsClosedAfterStale = ws.closed;

    // 6th tick (+8s => 48s since last poll): 1 throttled refresh happens!
    fakeNow += 8000;
    pollTimer.fn();
    const hidden48sHealth = healthCalls;
    const hidden48sSniffer = snifferCalls;

    // 3. Hidden WITH active diagnostic run: must keep polling every 8s!
    healthCalls = 0;
    snifferCalls = 0;
    dash.activeId = "run-active-1";
    fakeNow += 8000;
    pollTimer.fn();
    fakeNow += 8000;
    pollTimer.fn();
    const hiddenActiveHealth = healthCalls;
    const hiddenActiveSniffer = snifferCalls;
    dash.activeId = null;

    // 4. Returning to visible triggers immediate refresh with zero duplicate timers.
    healthCalls = 0;
    snifferCalls = 0;
    fakeNow += 8000; // lastPollAt was 8s ago
    doc.hidden = false;
    doc.dispatch("visibilitychange");
    const resumeHealth = healthCalls;
    const resumeSniffer = snifferCalls;
    const intervalCountAfterResume = intervals.size;

    for (let i = 0; i < 500; i++) {
        doc.hidden = !doc.hidden;
        doc.dispatch("visibilitychange");
        assert.equal(intervals.size, 1);
    }
    for (const key of ["starting", "probing", "cancelling"]) {
        doc.hidden = true;
        dash[key] = true;
        const before = healthCalls;
        fakeNow += 8000;
        pollTimer.fn();
        assert.equal(healthCalls, before + 1);
        dash[key] = false;
    }
    for (const state of ["downloading", "verifying", "extracting", "installing"]) {
        dash.updateState = {state};
        const before = healthCalls;
        fakeNow += 8000;
        pollTimer.fn();
        assert.equal(healthCalls, before + 1);
    }
    // 5. destroy() clears interval and detaches visibilitychange listener.
    dash.destroy();
    const intervalCountAfterDestroy = intervals.size;
    healthCalls = 0;
    doc.dispatch("visibilitychange");
    doc.hidden = false;
    doc.dispatch("visibilitychange");
    await new Promise(resolve => setImmediate(resolve));
    const lateTimers = timeouts.size;
    const callsAfterDestroy = healthCalls;
    delete ctx.WebSocket;
    delete doc.addEventListener;
    const minimal = vm.createContext({ window: win, document: doc, Intl });
    vm.runInContext(fs.readFileSync("./static/app.js", "utf8"), minimal);
    const bare = win.sanityDashboard();
    bare.connectFeed("global");
    bare.refreshHealth = bare.refreshSniffer = () => {};
    bare.runPollTick(true);
    bare.destroy();
    assert.equal(docListeners.get("visibilitychange").size, 0);

    console.log(JSON.stringify({
        visibleHealth, visibleSniffer,
        hidden40sHealth, hidden40sSniffer, wsClosedAfterStale,
        hidden48sHealth, hidden48sSniffer,
        hiddenActiveHealth, hiddenActiveSniffer,
        resumeHealth, resumeSniffer, intervalCountAfterResume,
        intervalCountAfterDestroy, callsAfterDestroy, lateTimers,
    }));
})();
"""
    res = _run_node(script)
    assert res["visibleHealth"] == 3 and res["visibleSniffer"] == 3
    assert res["hidden40sHealth"] == 0 and res["hidden40sSniffer"] == 0
    assert res["wsClosedAfterStale"] is True
    assert res["hidden48sHealth"] == 1 and res["hidden48sSniffer"] == 1
    assert res["hiddenActiveHealth"] == 2 and res["hiddenActiveSniffer"] == 2
    assert res["resumeHealth"] == 1 and res["resumeSniffer"] == 1
    assert res["intervalCountAfterResume"] == 1
    assert res["intervalCountAfterDestroy"] == 0
    assert res["callsAfterDestroy"] == 0
    assert res["lateTimers"] == 0


def test_frontend_offline_and_color_key_safe() -> None:
    for rel in ("static/pet-animator.js", "static/app.js"):
        content = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"#(?:ff0000|f00)\b|rgba?\(\s*255[\s,]+0[\s,]+0\b", content, re.IGNORECASE)
        assert "cdn.jsdelivr.net" not in content
        assert "unpkg.com" not in content
        assert "cdnjs.cloudflare.com" not in content
