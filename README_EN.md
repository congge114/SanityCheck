# SanityCheck

<p align="center">
  <strong>Automated Compute & IP Purity Diagnostic Studio for AI Coding Agents</strong><br/>
  Model × Reasoning-Effort Standards · 4D Degradation Radar · Frontier Discriminator Suite · IPPure & Split-Routing Diagnostics
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">
  <img alt="Release" src="https://img.shields.io/badge/Version-v3.6.0-4F46E5"/>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"/>
  <img alt="Platform" src="https://img.shields.io/badge/Platform-macOS%20Apple%20Silicon%20%7C%20Windows%2011-0f172a"/>
  <img alt="Desktop" src="https://img.shields.io/badge/Desktop-pywebview%20Native%20App-6366F1"/>
  <img alt="Offline UI" src="https://img.shields.io/badge/Frontend-100%25%20Offline%20SPA-38BDF8"/>
  <img alt="Tests" src="https://img.shields.io/badge/Tests-862%20Passed-10B981"/>
</p>

---

## Why SanityCheck?

When engineering with local **Codex CLI / Claude Code / Gemini CLI / OpenAI-compatible APIs**, raw pass/fail accuracy alone misses subtle degradation:

- A flagship model set to `high` / `xhigh` / `max` starts agreeing with flawed assumptions, dropping buried constraints, burning minimal reasoning tokens, or quietly behaving like a lower tier;
- Is it silent degradation from a high-risk datacenter/broadcast IP, split-routing drift between auth and API domains, a poisoned local auth session, or a proxy quietly downgrading your model or reasoning effort?

**SanityCheck v3.0** unifies **IPPure node purity probing**, **dual-channel proxy leak detection**, **multi-domain split-routing & edge telemetry**, an **OpenAI / Claude / Gemini 2D Model × Reasoning-Effort Standard Matrix**, a **4D Degradation Radar**, a **Frontier flagship discriminator suite**, an **optional A/B Effort Gradient Check (`low` vs `high`)**, and **local auth cache inspection** inside a lightweight native desktop app—producing an objective `0–100` Sanity Score with concrete root-cause attribution.

---

## Key Features

### 0. Stage 1 · Tokenizer Family Fingerprint Gate (Verify Family First)
- **Two-Stage Anti-Spoofing**: Before running Stage 2 capability exams, SanityCheck verifies the endpoint's tokenizer family using orthogonal differential `input_tokens` probes across all runners plus SSE stream digit-chunk boundary inspection on `openai_api` (catching both cross-family swaps and relay-spoofed `usage.prompt_tokens`). High-confidence mismatches abort Stage 2 by default and raise `TOKENIZER_FAMILY_MISMATCH`.

### 1. 11 Dedicated Per-Model Benchmark Tracks & 4-Band Adaptive Matrix
- **Model- and Capability-Aware Exams**: Ships a 4-band capability ladder (`apex / flagship / balanced / fast`) and **11 dedicated per-model tracks** (**GPT-6.3 Astra / GPT-6.2 Astra / GPT-6.2 Sol / GPT-6.1 Terra / GPT-6.1 Luna / GPT-5.6 Luna**, **Claude Fable 5.2 (Mythos 5.2) / Claude Opus**, **Gemini 4 Carbon / Neon / Hydrogen** × 4 tiers each), auto-matching the active model while supporting one-click cross-model exam testing.
- **Suite-Level `model_standards`**: Any built-in or imported custom suite can define up to 32 `model_standards` rules using safe glob matching (`|`-delimited patterns, zero user regex / ReDoS risk). Resolution priority: **Suite Custom Standard > Built-In Matrix > Legacy Profile**.
- Live standard preview pill in the sidebar updates as you switch agent, model, effort, profile, or suite; the Suite Manager drawer renders each suite's `model_standards` table and exports YAML/JSON templates pre-filled with OpenAI, Claude, and Gemini standard examples.

> **Reasoning Effort Recommendation**: SanityCheck defaults to **`high`** reasoning effort whenever the selected agent/model supports it. Setting reasoning effort too low (`low` / `minimal` / `none`) truncates chain-of-thought depth and can produce inaccurate scores or false degradation signals—keep it at **`high` or above** for reliable diagnostics (except during explicit low-vs-high gradient checks).

### 2. 4D Degradation Radar & 0–100 Sanity Score
Upgrades single-number scoring into a **Chart.js 4D Radar (Actual vs. Model×Effort Target)** plus an item-by-item breakdown table:
- **Correctness**: Core unit tests, multimodal vision checks, and strict answer verification;
- **Reasoning Depth**: Extracts Codex CLI `reasoning_output_tokens`, `reasoning_tokens`, `thoughts_token_count`, reasoning duration, and reasoning density against the active `(model, effort)` baseline;
- **Discipline**: Sandbox contract immutability, max modified file caps, AST forbidden rules, fence-free strict formatting, and anti-sycophancy verification;
- **Craft**: Algorithm complexity runtime margin against `execution_time_limit_ms`, AST compactness limits, and optional LLM judge rubric scores.

Outputs an `S / A / B / C / D` grade alongside 10 explicit attribution codes: `HEALTHY_FULL_POWER`, `IP_RISK_SILENT_DEGRADATION`, `IP_CLEAN_REASONING_DEGRADED`, `IP_RISK_LATENT_WARNING`, `PROXY_MISCONFIGURED`, `GATEWAY_THROTTLED_OR_BLOCKED`, `SPLIT_ROUTING_HIGH_RISK`, `REASONING_BYPASS_WARNING`, `SESSION_POISONING_SUSPECTED`, and `EFFORT_GRADIENT_FLAT`.

### 3. Five Built-In Benchmark Tiers (Including `Frontier`) & Pluggable Suites
Evaluated locally by five deterministic validators by default; when the optional hybrid LLM judge is enabled, deterministic must-pass rules and the 40-point hard floor still apply.

| Tier | Cases | Coverage | Est. Tokens | Est. Duration | Detection Confidence |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Lite** | 3 | Strict JSON, negative-constraint algorithm & state-aliasing micro-probe | ~3,200 | ~35 s | **78%** |
| **Standard** *(Recommended)* | 5 | Strict JSON, O(1) TTL LRU, cross-file fix, sandbox toolchain & state-aliasing micro-probe | ~11,000 | ~110 s | **91%** |
| **Deep** | 9 | Standard core, multi-module state machine, Unicode fuzzing, multi-turn parser & vision captcha probe | ~29,000 | ~300 s | **97%** |
| **Frontier** *(Flagship)* | 4 | Anti-sycophancy cache contract trap, multi-constraint surgical refactor, seeded scheduling state machine & multi-turn conflicting spec audit (with built-in OpenAI/Claude/Gemini `model_standards`) | ~24,000 | ~240 s | **98%** |
| **Ultra** | 5 | Dynamic ledger, concurrent cancellation, incremental DAG, cross-module audit & 3-turn query evolution | ~48,000 | ~480 s | **99%** |

> Seeded dynamic cases in `Frontier` and `Ultra` use a random seed by default; enter or reuse a fixed seed to reproduce identical prompts and assertions across models or proxy nodes.

- **Five Deterministic Local Validators**: `ast_check`, `unit_test` (macOS `sandbox-exec` / Windows AppContainer with a shared read-only Python runtime cache for fast launches), `format_check`, `sandbox_state`, and `vision_captcha` (pure Python stdlib dynamic PNG generation, zero Pillow dependency).
- **Resilient Timeout & Anti-Stall Engine**: Decouples LLM turn budgets from local validation grace windows, scales automatically with reasoning effort and turn count, supports a user-configurable `case_timeout_multiplier` (`0.5x–4.0x`), includes an idle-stall watchdog, retries Turn-1 0-token stalls once in a fresh sandbox, surfaces redacted `stderr` tails on timeout, and adds an interruptible inter-case cooldown to reduce upstream 429 bursts.

### 4. Optional A/B Effort Gradient Check (`low` vs `high / xhigh / max`)
- Opt-in sidebar toggle (off by default, zero extra spend during normal runs).
- Locks one shared seed and runs the suite at low effort followed by high effort, comparing score gain, reasoning-token ratio, and reasoning-duration ratio—raising `EFFORT_GRADIENT_FLAT` (with ceiling protection when both runs already score `>= 92`) if high effort fails to deliver meaningful reasoning investment or quality gain.

### 5. IPPure Purity, Dual-Channel Leak Check & Multi-Domain Split Routing
- **IPPure-First with Compliant 3-Tier Fallback**: Queries `my.ippure.com/v1/info` for purity percentage, `Fraud Score`, Native vs. Broadcast IP, Residential ISP vs. IDC, ASN, and location; immediately falls back to public sources (`ipapi.is` → `ip-api.com` + `ipinfo.io` → Cloudflare Trace) without ever bypassing CAPTCHAs.
- **Dual-Channel + 3-Domain Split-Routing**: Verifies direct vs. proxied egress and concurrently probes `auth.openai.com`, `api.openai.com`, and `chatgpt.com` at zero token cost for IP, ASN, `cf-ray` PoP, and `cf-mitigated` headers (`SPLIT_ROUTING_HIGH_RISK`).

### 6. Multi-Agent Support, Custom Model Catalogs & Local Auth Cache Inspection
- Supports **Codex CLI**, **Claude Code**, **Gemini / Antigravity CLI (native dual-protocol support for `gemini` and `agy`, including multi-turn and `--effort`)**, and **OpenAI-compatible APIs**, with enhanced cross-platform CLI auto-discovery (accepting quoted paths, directories, and macOS `.app` bundles such as `ChatGPT.app`, `Antigravity.app`, and `Gemini.app`).
- Read-only parsing of `$CODEX_HOME/config.toml`, `models_cache.json`, and custom `model_catalog_json` (compatible with LiteLLM / `cc-switch` catalogs hosting Claude Opus / Sonnet / DeepSeek) while preserving custom `model_provider` routing and strictly blocking reads of `auth.json`.
- **Metadata-Only Auth Cache Inspection & Atomic Reset**: Detects `SESSION_POISONING_SUSPECTED` on repeated same-model low scores and offers one-click `O_NOFOLLOW | O_EXCL` + `0o600` + `fsync` backup and reset without ever reading token contents.
- **Optional Hybrid LLM Judge, Cross-Run Comparison & Local Sniffer**: Compare 2–4 historical runs side by side or optionally enable the loopback-only (`127.0.0.1`) zero-MITM-cert SSE latency sniffer (off by default).

### 7. Desktop Companion (Codex-chan / Gemini-chan / Claude-chan) & Apple HIG Liquid Glass UI
- **Native Dual-Window Companion**: Closing the main window leaves an interactive anime desktop pet or translucent Liquid Glass floating pill on screen for instant one-click checks—built on a zero-flash fixed transparent frameless canvas with native 30Hz macOS click-through.
- **60fps Elastic-Mesh Animator & Persona Idle Interactions**: Powered by 54 Retina WebP sprites (CC BY-NC-SA 4.0, see `static/pets/LICENSE.md`) and a 24-slice elastic deformation rig, featuring full-power fist sparkles, double-jump celebration, kawaii spiral-eyed (`@_@`) drooling degradation (with floor-slumped Codex & pink/gold heterochromia Gemini), 9 character-specific idle animations (including anti-gravity levitation, Nano Banana brush, and pixel Clawd companion), multi-line chatter pools, right-click Easter eggs, and configurable Edge-Cling wall-peeking timer.
- **Apple HIG Visual Hierarchy & 6-Tab Settings Center**: Unified Apple System Blue accent and WCAG AA contrast across dashboard, charts, and companion, with `⌘,` / `Ctrl+,` Settings Center, live 60fps companion preview stage, and full reduced-transparency / high-contrast / reduced-motion fallbacks.
- **Windows Pet Animation Tip**: Pet animations respect OS accessibility preferences. If the desktop pet appears static (no 60fps elastic transitions, blinking, or rebound) on Windows 11, Windows **Animation effects** is likely turned off, causing Edge WebView2 to report `prefers-reduced-motion: reduce`. Enable **Windows Settings → Accessibility → Visual effects → Animation effects** to restore full animations immediately.
- Chart.js 4.4.9 and Alpine.js 3.14.9 are vendored locally under `static/vendor/` with pinned SHA-384 hashes—**zero external CDN dependency**. Wrapped with `pywebview` (macOS WKWebView / Windows Edge WebView2), no console window, ~27 MB packaged bundle.

---

## Quick Start

### Option 1: Download Desktop Release (Recommended)
Download the bundle for your OS from the GitHub **Releases** page:
- **macOS (Apple Silicon)**: Unzip `SanityCheck-macOS-arm64.zip`, drag `SanityCheck.app` into `/Applications`, and double-click to launch.
- **Windows 11**: Unzip and double-click `SanityCheck\SanityCheck.exe` (windowed, no black console box).

> Note: Running local CLI benchmarks requires the target CLI (`codex`, `claude`, or `gemini`) installed locally, and coding `unit_test` validators require Python 3.11+ on `PATH`.

### Option 2: Run From Source

#### macOS (Apple Silicon)
```bash
git clone https://github.com/congge114/SanityCheck.git
cd SanityCheck

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

#### Windows 11 (PowerShell)
```powershell
git clone https://github.com/congge114/SanityCheck.git
cd SanityCheck

py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

> **Windows Note**: For daily use, prefer the official portable release `SanityCheck-Windows-x64.zip` from **Releases**. If the desktop pet appears static without smooth transitions on Windows 11, enable **Windows Settings → Accessibility → Visual effects → Animation effects** (turning it off causes WebView2 to report `prefers-reduced-motion: reduce` and fall back to static frames). Because primary development and verification take place on macOS, **when running non-official builds (pre-releases or `main` branch source) on Windows, we recommend using an AI coding assistant (such as Codex CLI, Antigravity, or Claude Code) to inspect logs and troubleshoot any environment- or OS-specific errors**.

Binds `http://127.0.0.1:18920` (auto-incrementing if busy) and launches the native desktop window (falling back gracefully to your default browser if `pywebview` is absent). Closing the window cleanly shuts down the server and database.

**CLI Flags**:
- `--desktop` (default) / `--browser` / `--no-browser`
- `--host 127.0.0.1` / `--port 18930`
- `SANITYCHECK_DATA_DIR`: Optional directory override for SQLite history, settings, auth backups, and custom suites

---

## Usage Guide

1. **Check Network First**: Click **Network Probe Only** (zero token cost) to confirm clean IPPure risk and consistent 3-domain routing before running compute suites.
2. **Run Targeted Benchmarks**: Pick your agent, model, and effort, verify the live matched **Model × Effort Standard** in the sidebar, and run `Standard` for daily checks or `Frontier` to distinguish full-strength flagships from downgraded models.
3. **Catch Fake High Effort**: Enable **Effort Gradient Check (`low` vs `high`)** in the sidebar to run both efforts on the same seed and verify real reasoning-effort scaling.
4. **Import Suites with Per-Model Standards**: Open **Manage Suites** to download the updated YAML/JSON template (with OpenAI / Claude / Gemini `model_standards` examples), customize, and drag-and-drop to upload.
5. **Slow Proxies / Heavy Reasoning**: Increase **Settings → Case Timeout Multiplier** to `1.5` or `2.0`.

---

## Building Desktop Packages

Use the built-in cross-platform preflight & build script [scripts/build_app.py](scripts/build_app.py):

```bash
# macOS Apple Silicon -> dist/SanityCheck.app
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_app.py --check
.venv/bin/python scripts/build_app.py
```

```powershell
# Windows 11 PowerShell -> dist\SanityCheck\SanityCheck.exe
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/build_app.py --check
.\.venv\Scripts\python.exe scripts/build_app.py
```

---

## Project Structure

```text
SanityCheck/
├── main.py                     # CLI entrypoint, port binding, pywebview desktop window & graceful shutdown
├── app.py                      # FastAPI app factory, lifespan management & static hosting
├── sanitycheck.spec            # Cross-platform PyInstaller spec (windowed macOS .app / Windows onedir)
├── assets/                     # Apple minimalist pulse-check icons (SanityCheck.icns / SanityCheck.ico)
├── scripts/
│   └── build_app.py            # Offline vendor SHA-384 preflight check, fetcher & one-command builder
├── api/
│   ├── routes.py               # REST API (health, /api/standards, agents/models, auth reset, suites, runs, compare, sniffer)
│   └── ws.py                   # WebSocket real-time event stream (/ws/events with heartbeat & last_seq replay)
├── core/
│   ├── config.py               # Settings storage, timeout multiplier & secret redaction helpers
│   ├── paths.py                # Cross-platform paths (PyInstaller _MEIPASS vs. user data dir)
│   ├── platform.py             # Cross-platform CLI discovery & process-tree cleanup (killpg / taskkill)
│   ├── proxy_detect.py         # System proxy inspection (macOS scutil / Windows winreg / env / TUN)
│   ├── notifier.py             # Non-blocking OS notifications (osascript / WinRT Toast)
│   ├── profiles.py             # OpenAI / Claude / Gemini 2D Model x Effort standard matrix & resolver
│   ├── models.py               # End-to-end Pydantic v2 models (4D dimensions, model standards, effort gradient)
│   ├── events.py               # Async EventBus with ring replay buffer
│   ├── storage.py              # aiosqlite WAL persistence, idempotent migrations & baseline queries
│   └── scorer.py               # 0–100 Sanity Score, 4D Degradation Radar & effort-gradient attribution
├── probe/
│   ├── network.py              # IPPure probe, 3-tier fallback, dual-channel & 3-domain split-routing checks
│   ├── codex_models.py         # Safe Codex config, models_cache & custom model_catalog_json discovery
│   ├── codex_auth.py           # Metadata-only local Codex auth inspection & atomic backup/reset
│   ├── codex_runner.py         # Isolated sandbox, idle-stall watchdog, reasoning_output_tokens & CLI runner
│   ├── agent_models.py         # Multi-agent (Claude Code / Gemini CLI / OpenAI-compatible) model discovery
│   ├── runners/                # Multi-agent CLI & API runner adapters
│   ├── captcha_gen.py          # Pure-stdlib dynamic PNG captcha generator (zero Pillow dependency)
│   ├── case_generator.py       # Seeded dynamic prompt & assertion generators for Frontier / Ultra
│   ├── validators.py           # Five deterministic validators + cached read-only Windows AppContainer runtime
│   ├── llm_judge.py            # Optional hybrid LLM judge with rubric scoring & same-vendor detection
│   ├── suite_loader.py         # Suite loader, JSON Schema + model_standards validation & traversal guards
│   ├── benchmark.py            # Adaptive multi-turn budgets, Turn-1 0-token retry, cooldown & orchestration
│   └── proxy_sniffer.py        # Optional loopback-only SSE latency sniffer (off by default)
├── suites/
│   ├── schema.json             # Draft 2020-12 JSON Schema (including model_standards)
│   └── builtin/                # Built-in lite / standard / deep / frontier / ultra / template suites
├── static/
│   ├── index.html              # Offline Linear × Apple Liquid Glass SPA shell
│   ├── app.js                  # Alpine.js state, WebSocket client & Chart.js radar/trend visualizations
│   ├── styles.css              # Liquid Glass design system
│   ├── favicon.png             # Browser tab icon
│   └── vendor/                 # Vendored offline JS (chart.umd.min.js / alpine.min.js, SHA-384 pinned)
└── tests/                      # 396 offline automated tests (zero real API usage)
```

---

## Development & Testing

All 396 tests run offline using `respx`, cross-platform mock CLI stubs, and headless launcher stubs—**zero real API keys or token spend required**:

```bash
python3 -m pip install -r requirements-dev.txt
pytest -q
python3 scripts/build_app.py --check
```

---

## Security & Privacy

- **Non-Destructive Sandboxes**: Every benchmark case executes in a fresh OS temporary directory and is deleted immediately afterward—never touching your repositories or cluttering your Codex chat list.
- **Not a Reverse Proxy & Strict Secret Isolation**: Default mode invokes your local official CLI directly with zero cloud relay or MITM root certificates; model discovery strictly blocks reading `auth.json` (with symlink and Windows NTFS ADS guards); auth inspection reads metadata only; backups use `0o600` + `O_NOFOLLOW | O_EXCL`; CLI `stderr` and sniffer logs automatically redact API keys; dynamic captcha answers stay in memory and are redacted from events and reports.
- **Compliant Probing**: Cloudflare challenges trigger immediate fallback to public IP intelligence sources without ever bypassing CAPTCHAs.
- **Custom Suite Notice**: `unit_test` validators execute the Python test snippets bundled inside a suite file. Only import custom suites from trusted sources.
