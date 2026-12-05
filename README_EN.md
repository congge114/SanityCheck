# SanityCheck

<p align="center">
  <strong>Automated Compute & IP Purity Diagnostic Studio for AI Coding Agents</strong><br/>
  One-stop diagnostics for proxy IPPure risk, multi-domain split routing, gateway throttling, silent degradation, reasoning bypass, and local auth session poisoning
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"/>
  <img alt="Platform" src="https://img.shields.io/badge/Platform-macOS%20Apple%20Silicon%20%7C%20Windows%2011-0f172a"/>
  <img alt="Backend" src="https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white"/>
  <img alt="Desktop" src="https://img.shields.io/badge/Desktop-pywebview%20Native%20App-6366F1"/>
  <img alt="Offline UI" src="https://img.shields.io/badge/Frontend-100%25%20Offline%20SPA-38BDF8"/>
</p>

---

## Why SanityCheck?

When doing heavy engineering work with local **Codex CLI / Claude Code / Gemini CLI / OpenAI-compatible APIs**, it is notoriously hard to tell whether a model is actually degrading or if it is just placebo:

- A flagship reasoning model suddenly starts ignoring negative constraints, missing edge cases, burning suspiciously few reasoning tokens, or returning instant shallow answers;
- Is it silent degradation triggered by a high-risk datacenter/broadcast IP, split-routing drift between auth and API domains, edge gateway throttling, a poisoned local auth session, or simply the model / reasoning effort itself?

**SanityCheck** combines **IPPure node purity probing**, **dual-channel proxy leak verification**, **multi-domain split-routing & edge challenge telemetry**, **reasoning effort telemetry**, **isolated deterministic code & multimodal vision benchmarks**, **local auth cache inspection**, and **historical latency baselines** into a single `0–100` **Sanity Score** with concrete root-cause attribution—replacing guesswork with objective data.

---

## Key Features

### 1. IPPure Purity, Dual-Channel Leak Check & Multi-Domain Split Routing
- **IPPure-First with Compliant 3-Tier Fallback**: Queries `my.ippure.com/v1/info` through your active system/env/manual proxy to extract purity percentage, `Fraud Score`, **Native vs. Broadcast IP**, **Residential ISP vs. Datacenter IDC**, ASN, and geolocation. If Cloudflare challenges or blocks the request, SanityCheck **never bypasses CAPTCHAs**—it immediately falls back to public intelligence sources (`ipapi.is` → `ip-api.com` + `ipinfo.io` → Cloudflare Trace) and clearly labels source & confidence.
- **Dual-Channel Leak Detection**: Compares direct vs. proxied egress IPs to catch misconfigured proxies ("proxy enabled, traffic still leaking directly"), with macOS `scutil`, Windows Registry, environment variable, and TUN transparent proxy awareness.
- **Multi-Domain Split-Routing & Edge Telemetry**: Concurrently probes `auth.openai.com`, `api.openai.com`, and `chatgpt.com` at zero token cost for egress IP, ASN, `cf-ray` PoP (e.g., `NRT`/`SJC`/`SIN`), and `cf-mitigated` challenge headers. Raises `SPLIT_ROUTING_HIGH_RISK` whenever auth and API domains exit through different IPs/ASNs.
- **Vendor-Aware Passive Gateway Probing**: Automatically switches gateway checks to match the selected agent/vendor, measuring handshake latency, `GEO_RESTRICTED`, rate limits (`429`), and Cloudflare blocks without spending tokens.

### 2. Multi-Agent Support, Custom Providers & Model Catalog Discovery
- Supports **Codex CLI**, **Claude Code**, **Gemini CLI**, and **OpenAI-compatible APIs**. Local CLIs are auto-discovered or configurable in Settings; compatible APIs support custom Base URLs, API keys, auto-discovery, and manual model entry.
- **Third-Party Codex Provider & Model Catalog Support**: Read-only parsing of `$CODEX_HOME/config.toml`, `models_cache.json`, and custom `model_catalog_json` files (such as LiteLLM or `cc-switch` catalogs hosting Claude Opus / Sonnet / DeepSeek). Preserves user `model_provider` routing during benchmarks while strictly blocking reads of `auth.json` or any secret file.
- Switch between **Follow Current Model**, any locally discovered model, or a manual model ID directly from the dashboard, with dynamic **reasoning effort** options (`low` / `medium` / `high` / `xhigh`).
- SQLite historical baselines are isolated by **agent, suite tier, and model**.

### 3. Four Built-In Benchmark Tiers, Reasoning Telemetry & Pluggable Suites
Evaluations are scored locally by deterministic validators by default. When the optional LLM judge is enabled, deterministic must-pass rules and score caps remain strictly enforced.

| Tier | Cases | Coverage | Est. Tokens | Est. Duration | Detection Confidence |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Lite** | 3 | Strict JSON, negative-constraint algorithm & state-aliasing micro-probe (`state-aliasing-micro`) | ~3,200 | ~35 s | **78%** |
| **Standard** *(Recommended)* | 5 | Strict JSON, O(1) TTL LRU, cross-file fix, sandbox toolchain & state-aliasing micro-probe | ~11,000 | ~110 s | **91%** |
| **Deep** | 9 | Standard core, multi-module state machine, Unicode fuzzing, multi-turn parser & multimodal vision routing probe | ~29,000 | ~300 s | **97%** |
| **Ultra** | 5 | Dynamic ledger, concurrent cancellation, incremental DAG, cross-module audit & 3-turn query evolution | ~48,000 | ~480 s | **99%** |

> Ultra's parameterized dynamic cases use a random seed by default; enter a fixed seed to reproduce identical prompts and assertions across different models or proxy nodes (one-click seed reuse in the results view). Confidence values reflect suite configuration targets.

- **Reasoning Effort Telemetry & Bypass Detection**: Records per-case `reasoning_tokens`, `reasoning_duration_ms`, and `reasoning_chars` in SQLite. Flags `REASONING_BYPASS_WARNING` with score penalty/capping when high reasoning effort yields abnormally low reasoning output alongside quality drops.
- **Five Deterministic Local Validators**:
  - `ast_check`: Static AST inspection for forbidden imports, calls, decorators, or syntax constructs (`Global`, `Nonlocal`, `BareExcept`, `Recursion`, `EvalExec`, etc.) and required symbols;
  - `unit_test`: Executes assertions and complexity time limits inside an isolated Python subprocess (macOS `sandbox-exec`, Windows AppContainer with graceful fallback);
  - `format_check`: Strict raw JSON parsing, no Markdown code fences, Draft 2020-12 JSON Schema, and regex checks;
  - `sandbox_state`: Pre-execution SHA-256 snapshot auditing for required files, protected contract immutability, and max modified file limits;
  - `vision_captcha`: Generates a dynamic multimodal PNG captcha using pure Python stdlib (zero Pillow dependency), passes it via `--image` to verify real multimodal vision routing, keeps expected answers in memory only, and redacts them from events and reports.
- **Custom Suite Management**: One-click YAML/JSON template download, drag-and-drop import (up to 2 MiB / 20 cases, protected against path traversal and YAML alias bombs), and expandable case/validator previews.

### 4. Evaluation Profiles, Hybrid LLM Judge & Run Comparison
- Choose **Auto-Match** or manually select **Flagship Deep Reasoning**, **Balanced Coding**, or **Fast Lightweight** profiles with tailored pass lines, fast-answer degradation ratios, and latency thresholds.
- Optional **Hybrid LLM Judge** (off by default): configure an independent OpenAI-compatible, Anthropic, or Gemini judge model in Settings to score 0–2 per rubric criterion with evidence. Deterministic must-pass failures or deterministic scores `< 40` still fail and cap the case at 40; judge outages gracefully fall back to deterministic scores, and reports flag significant score divergence or same-vendor judging.
- Select **2–4 historical runs** to compare grouped metrics and an aligned per-case score matrix side by side.

### 5. Local Auth Cache Inspection & Safe Backup/Reset
- Inspects **metadata only** (existence, mtime, age) for local Codex auth cache files (`auth.json`, `credentials.json`, etc.) under `$CODEX_HOME` / `~/.codex`—**never reads or returns token contents**.
- Automatically flags `SESSION_POISONING_SUSPECTED` when consecutive low scores occur on the same model over a clean network.
- Provides one-click **Safe Backup & Reset** in the attribution card and Settings: atomically backs up files with `O_NOFOLLOW | O_EXCL`, `0o600` permissions, and `fsync` into the user data directory so you can re-authenticate cleanly with `codex login`.

### 6. 0–100 Sanity Score & Root-Cause Attribution
Combines **benchmark score**, **IP purity & split-routing score**, **reasoning telemetry & historical latency deviation**, and optional sniffer anomalies into an `S / A / B / C / D` grade with explicit attribution:
- `HEALTHY_FULL_POWER`: Clean node and full-strength reasoning performance
- `IP_RISK_SILENT_DEGRADATION`: High IPPure risk triggering silent degradation
- `IP_CLEAN_REASONING_DEGRADED`: Clean IP, but deep reasoning falls below baseline
- `IP_RISK_LATENT_WARNING`: Current compute passes, but IPPure risk is elevated
- `PROXY_MISCONFIGURED`: Proxy egress mismatch (inactive or direct IP leak)
- `GATEWAY_THROTTLED_OR_BLOCKED`: Target gateway throttled, challenged, or unreachable
- `SPLIT_ROUTING_HIGH_RISK`: Auth domain and API domain routed through different egress IPs/ASNs
- `REASONING_BYPASS_WARNING`: High reasoning effort shows abnormally low thinking telemetry
- `SESSION_POISONING_SUSPECTED`: Repeated same-model low scores pointing to a flagged local auth session

### 7. Optional Lightweight Local Proxy Sniffer
- Listens strictly on `127.0.0.1` loopback with **no MITM root certificate required**, streaming SSE chunks transparently via native `asyncio` + `httpx`.
- Tracks real-world **TTFT (Time to First Token)**, **Thinking Duration**, `cf-ray`, and anomaly flags (`MODEL_MISMATCH`, `ZERO_REASONING_ANOMALY`, `HIGH_TTFT_SPIKE`, `RATE_LIMIT_429`).
- Strict privacy boundary: logs, WebSocket streams, and SQLite **never persist API keys, prompts, or response bodies**.

### 8. Native Desktop App & 100% Offline Frontend
- Built with a **Linear sidebar workspace × Apple Liquid Glass** interface. Chart.js 4.4.9 and Alpine.js 3.14.9 are vendored locally under `static/vendor/` with pinned SHA-384 integrity—**zero external CDN dependency, 100% offline-ready**.
- Wrapped in a lightweight native desktop window via `pywebview` (macOS WKWebView / Windows Edge WebView2) with custom Liquid Glass icons (`.icns` / `.ico` / favicon) and no console window, while retaining `--browser` and `--no-browser` modes.

---

## Quick Start

### Prerequisites
- **Python 3.11+**
- For local CLI benchmarks: install and sign in to Codex CLI, Claude Code, or Gemini CLI. For OpenAI-compatible APIs, configure Base URL and API Key in **Settings**.

### macOS (Apple Silicon)

```bash
git clone https://github.com/congge114/SanityCheck.git
cd SanityCheck

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

### Windows 11 (PowerShell)

```powershell
git clone https://github.com/congge114/SanityCheck.git
cd SanityCheck

py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

By default, SanityCheck binds `http://127.0.0.1:18920` (auto-incrementing if busy) and launches the **native desktop window** (automatically falling back to your default browser if `pywebview` is not installed). Closing the window gracefully shuts down the local server and database without leaving orphan processes.

**CLI Options**:
- `--desktop`: Explicitly launch in native desktop window mode (default; exits with install instructions if `pywebview` is missing)
- `--browser`: Open the dashboard in your default web browser
- `--no-browser`: Start the local HTTP/WebSocket service only without opening a window or browser
- `--host 127.0.0.1` / `--port 18930`: Override bind address and preferred port
- `SANITYCHECK_DATA_DIR`: Environment variable to customize where SQLite history, settings, auth backups, and custom suites are stored (defaults to the OS user data directory)

---

## Usage Guide

1. **Network-Only Check**: Click **Network Probe Only** (enable **Force Refresh** after switching proxy nodes to bypass the 60 s cache) and review IPPure purity, dual-channel leak status, 3-domain split routing, and `cf-mitigated` signals.
2. **Full Diagnostic Run**: Select your target agent, model (auto-discovered from `models_cache.json` and custom `model_catalog_json`), reasoning effort, and suite tier (`Lite` / `Standard` / `Deep` / `Ultra` / custom), then run diagnostics. Every case executes in a fresh isolated `tempfile` sandbox—**never touching your active sessions or repositories**.
3. **Reset Poisoned Auth Cache**: If `SESSION_POISONING_SUSPECTED` appears, inspect local auth metadata and click **Backup & Reset Auth Cache** from the attribution card or Settings, then sign in again.
4. **Import Custom Suites**: Open **Manage Suites** to download templates ([suites/builtin/template.yaml](suites/builtin/template.yaml), validated against [suites/schema.json](suites/schema.json)), assign a unique `id` with `tier: custom`, and drag-and-drop to upload.
5. **Enable Local Proxy Sniffer**: Toggle **Local Sniffer** in the header and point your client to the local endpoint:

```bash
# macOS / Linux
export OPENAI_BASE_URL="http://127.0.0.1:18921/v1"
```

```powershell
# Windows PowerShell
$env:OPENAI_BASE_URL = "http://127.0.0.1:18921/v1"
```

Switch to the **Sniffer Latency** tab in the trend monitor to observe live TTFT and thinking duration curves.

---

## Native Desktop App Packaging (macOS `.app` / Windows `.exe`)

Use the built-in cross-platform builder [scripts/build_app.py](scripts/build_app.py) on each target OS to build a standalone double-click desktop application with no console window:

### macOS Apple Silicon (`dist/SanityCheck.app`)

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_app.py --check   # Optional: verify offline vendor hashes & deps
.venv/bin/python scripts/build_app.py           # Builds dist/SanityCheck.app
open dist/SanityCheck.app
```

### Windows 11 PowerShell (`dist\SanityCheck\SanityCheck.exe`)

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/build_app.py --check
.\.venv\Scripts\python.exe scripts/build_app.py
.\dist\SanityCheck\SanityCheck.exe
```

> - Run `python scripts/build_app.py --fetch-vendor` to re-download and SHA-384 verify the pinned offline JS libraries.
> - Packaged bundles include the offline UI, built-in suites, custom app icons, `pywebview` bridge scripts, and Python dependencies. Local CLI evaluations still require the target CLI (e.g., `codex`) installed on the machine, and coding `unit_test` cases require Python 3.11+ on `PATH`.

---

## Project Structure

```text
SanityCheck/
├── main.py                     # CLI entrypoint, port binding, pywebview desktop window & graceful shutdown
├── app.py                      # FastAPI app factory, lifespan management & static hosting
├── sanitycheck.spec            # Cross-platform PyInstaller spec (windowed macOS .app / Windows onedir)
├── assets/                     # Custom Liquid Glass app icons (SanityCheck.icns / SanityCheck.ico)
├── scripts/
│   └── build_app.py            # Offline vendor SHA-384 preflight check, fetcher & one-command builder
├── api/
│   ├── routes.py               # REST API (health, agents/models, network, auth reset, suites, runs, compare, sniffer)
│   └── ws.py                   # WebSocket real-time event stream (/ws/events with heartbeat & last_seq replay)
├── core/
│   ├── config.py               # Settings storage & secret redaction helpers
│   ├── paths.py                # Cross-platform paths (PyInstaller _MEIPASS vs. user data dir)
│   ├── platform.py             # Cross-platform CLI discovery & process-tree cleanup (killpg / taskkill)
│   ├── proxy_detect.py         # System proxy inspection (macOS scutil / Windows winreg / env / TUN)
│   ├── notifier.py             # Non-blocking OS notifications (osascript / WinRT Toast)
│   ├── profiles.py             # Evaluation profiles (Flagship / Balanced / Fast) & thresholds
│   ├── models.py               # End-to-end Pydantic v2 data models
│   ├── events.py               # Async EventBus with ring replay buffer
│   ├── storage.py              # aiosqlite WAL persistence, idempotent migrations & baseline queries
│   └── scorer.py               # 0–100 Sanity Score calculation & multi-dimension attribution engine
├── probe/
│   ├── network.py              # IPPure probe, 3-tier fallback, dual-channel & multi-domain split-routing checks
│   ├── codex_models.py         # Safe Codex config, models_cache & custom model_catalog_json discovery
│   ├── codex_auth.py           # Metadata-only local Codex auth inspection & atomic backup/reset
│   ├── codex_runner.py         # Isolated sandbox, multimodal image passing & codex exec --json runner
│   ├── agent_models.py         # Multi-agent (Claude Code / Gemini CLI / OpenAI-compatible) model discovery
│   ├── runners/                # Multi-agent CLI & API runner adapters
│   ├── captcha_gen.py          # Pure-stdlib dynamic PNG captcha generator (zero Pillow dependency)
│   ├── case_generator.py       # Seeded dynamic prompt & assertion generator for Ultra tier
│   ├── validators.py           # Five deterministic validators (ast/unit_test/format/sandbox_state/vision_captcha)
│   ├── llm_judge.py            # Optional hybrid LLM judge with rubric scoring & same-vendor detection
│   ├── suite_loader.py         # Suite loader, JSON Schema validation & path-traversal guards
│   ├── benchmark.py            # Tiered, multi-turn & reasoning-telemetry benchmark orchestrator
│   └── proxy_sniffer.py        # Lightweight local async SSE proxy sniffer (TTFT / thinking duration)
├── suites/
│   ├── schema.json             # Draft 2020-12 JSON Schema for custom suites
│   └── builtin/                # Built-in lite / standard / deep / ultra / template suites
├── static/
│   ├── index.html              # Offline Linear × Apple Liquid Glass SPA shell
│   ├── app.js                  # Alpine.js state, WebSocket client & Chart.js visualizations
│   ├── styles.css              # Liquid Glass design system
│   ├── favicon.png             # Browser tab icon
│   └── vendor/                 # Vendored offline JS (chart.umd.min.js / alpine.min.js, SHA-384 pinned)
└── tests/                      # 271 offline automated tests (zero real API usage)
```

---

## Development & Testing

All tests run offline using `respx`, cross-platform mock CLI stubs, and headless launcher stubs—**zero real API keys or token spend required**:

```bash
python3 -m pip install -r requirements-dev.txt
pytest -q
python3 scripts/build_app.py --check
```

---

## Security & Privacy

- **Non-Destructive Sandboxes**: Every benchmark case runs in a fresh temporary directory with restricted write scope and is cleaned up immediately afterward, never modifying user workspaces.
- **Strict Secret Isolation**: Model discovery strictly blocks reading `auth.json` (including symlink and Windows NTFS ADS bypass protection); auth cache inspection reads file metadata only; backups use `0o600` permissions with `O_NOFOLLOW | O_EXCL`; proxy URLs strip `user:password@` before persisting; sniffer logs and SQLite never store API keys, prompts, or response bodies; dynamic vision captcha answers remain in memory only and are redacted from events and reports.
- **Compliant Probing**: Third-party IP intelligence queries strictly respect rate limits and anti-bot checks—Cloudflare challenges trigger immediate fallback to public sources with zero CAPTCHA bypassing.
- **Custom Suite Notice**: `unit_test` validators execute the Python test snippets bundled inside a suite file. Only import custom suites from trusted sources.
