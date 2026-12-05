# SanityCheck

<p align="center">
  <strong>AI 编程算力与 IP 纯净度自动化诊断仪</strong><br/>
  一站式排查代理节点 IPPure 风险、多域名分流异常、网关风控、静默降智、推理偷工减料与本地认证会话污染
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README_EN.md">English</a>
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"/>
  <img alt="Platform" src="https://img.shields.io/badge/Platform-macOS%20Apple%20Silicon%20%7C%20Windows%2011-0f172a"/>
  <img alt="Backend" src="https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white"/>
  <img alt="Desktop" src="https://img.shields.io/badge/Desktop-pywebview%20Native%20App-6366F1"/>
  <img alt="Offline UI" src="https://img.shields.io/badge/Frontend-100%25%20Offline%20SPA-38BDF8"/>
</p>

---

## 为什么需要 SanityCheck？

在使用本地 **Codex CLI / Claude Code / Gemini CLI / OpenAI 兼容 API** 进行高强度编程时，经常会遇到难以判断的“体感变笨”：

- 明明用的是高阶推理模型，却开始频繁违反负向约束、忽略边界条件、思考 Token 异常偏低或直接秒答；
- 怀疑是共享机房 / 广播 IP 风险分过高触发了静默降级、登录域与 API 域走了不同代理出口（分流漂移），还是边缘网关限流、本地认证会话被风控标记，亦或是模型/推理强度本身不达标？

**SanityCheck** 将 **IPPure 节点纯净度探测**、**双通道防泄漏校验**、**多域名分流一致性与边缘风控遥测**、**推理强度遥测**、**隔离沙盒内的本地确定性代码与多模态视觉题库评测**、**本地认证缓存体检** 与 **历史耗时基线** 结合，计算出 `0–100` 的 **Sanity Score（满血指数）** 并给出明确根因归因，让你用客观数据而不是玄学来判断当前环境是否处于满血状态。

---

## 核心特性

### 1. IPPure 专项纯净度、双通道与多域名分流探针
- **IPPure 官方数据优先 + 合规三级降级**：通过当前系统/环境/手动代理访问 `my.ippure.com/v1/info`，提取纯净度百分比、`Fraud Score`、**原生 IP / 广播 IP**、**住宅 ISP / 商业机房 IDC**、ASN 与归属地。遇到 Cloudflare 校验/拦截时**绝不绕过验证码**，自动短路降级至多源公开情报（`ipapi.is` → `ip-api.com` + `ipinfo.io` → Cloudflare Trace）并明确标注数据来源与置信度。
- **双通道防泄漏校验**：对比直连通道与代理通道出口 IP，精准抓出“开了系统代理但实际没生效/同 IP 泄漏”的配置错误，并支持 macOS `scutil` / Windows 注册表 / TUN 透明代理识别。
- **多域名分流一致性与边缘风控探测**：零 Token 并发探测 `auth.openai.com`、`api.openai.com` 与 `chatgpt.com` 的出口 IP、ASN、`cf-ray` 边缘机房（如 `NRT`/`SJC`/`SIN`）及 `cf-mitigated` 质询信号；当认证域与 API 域分流至不同节点/ASN 时立即触发 `SPLIT_ROUTING_HIGH_RISK` 预警。
- **多厂商网关被动探测**：按所选诊断目标自动切换对应厂商网关，零 Token 检测握手耗时、地区封禁（`GEO_RESTRICTED`）、限流（`429`）与 Cloudflare 拦截。

### 2. 多软件适配、自定义 Provider 与模型目录发现
- 支持 **Codex CLI**、**Claude Code**、**Gemini CLI** 和 **OpenAI 兼容 API**。本地 CLI 自动发现可执行文件，也可在设置中手动指定路径；兼容 API 支持自定义 Base URL 与 API Key，模型列表支持自动发现与手动输入。
- **Codex 自定义模型目录兼容**：只读解析 `$CODEX_HOME/config.toml`、`models_cache.json` 以及第三方中转/聚合配置指定的 `model_catalog_json`（如 LiteLLM、`cc-switch` 接入的 Claude Opus / Sonnet / DeepSeek 等），运行评测时完整保留用户自定义 `model_provider` 路由，同时严格禁止读取 `auth.json` 或任何凭据文件。
- 主面板可直接下拉切换 **自动跟随当前模型** / 本机全部可用模型 / 手动输入任意模型 ID，并动态匹配模型支持的 **推理强度（`low` / `medium` / `high` / `xhigh` 等）**。
- SQLite 历史基线按 **软件、档位与模型** 隔离。

### 3. 四档内置题库、推理遥测与可插拔自定义题库
默认由本地确定性判分器完成评测；开启混合模型裁判后，确定性必过规则与最低分门槛仍生效。

| 档位 | 题量 | 考察覆盖范围 | 预估 Token | 预估耗时 | 检出置信度 |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Lite**（极速轻量） | 3 题 | 严格 JSON、负向约束算法与状态追踪微探针（`state-aliasing-micro`） | ~3,200 | ~35 s | **78%** |
| **Standard**（标准推荐） | 5 题 | 严格 JSON、O(1) TTL LRU、跨文件修复、沙盒工具链与状态追踪微探针 | ~11,000 | ~110 s | **91%** |
| **Deep**（深度高压） | 9 题 | Standard 核心题、多模块状态机、Unicode Fuzz、多轮解析器与多模态视觉路由探针 | ~29,000 | ~300 s | **97%** |
| **Ultra**（极限高压） | 5 题 | 动态账本、并发取消、增量 DAG、跨模块审计与三轮查询演化 | ~48,000 | ~480 s | **99%** |

> Ultra 的参数化动态题默认使用随机种子；填写固定种子可在不同模型或代理节点间精确复现题面与断言，结果页支持一键复用。表中置信度为题库配置值。

- **推理强度遥测与防偷工减料检测**：每题采集 `reasoning_tokens`、`reasoning_duration_ms` 与 `reasoning_chars` 并持久化至 SQLite；当高推理档位出现异常极低思考量且伴随性能波动时触发 `REASONING_BYPASS_WARNING` 扣分与封顶提示。
- **五大本地确定性判分器**：
  - `ast_check`：静态 AST 检查禁用 import / 调用 / 装饰器 / 语法结构（`Global`、`Nonlocal`、`BareExcept`、`Recursion`、`EvalExec` 等）与必需符号；
  - `unit_test`：在独立隔离 Python 子进程（macOS 启用 `sandbox-exec`，Windows 支持 AppContainer 与优雅降级）中运行断言测试与复杂度时限检查；
  - `format_check`：严格纯 JSON 校验、禁止 Markdown 围栏、Draft 2020-12 JSON Schema 与正则断言；
  - `sandbox_state`：基于执行前 SHA-256 快照审计文件存在性、受保护契约文件防篡改与修改文件数上限；
  - `vision_captcha`：纯 Python 标准库实时生成动态多模态验证码 PNG（零 Pillow 依赖），通过 `--image` 探测模型是否真实走多模态视觉链路，答案仅驻留内存并在事件与报告中自动脱敏。
- **自定义题库管理**：前端抽屉支持一键下载 YAML / JSON 标准模板、拖拽上传导入（最大 2 MiB、20 题，内置路径穿越与 YAML 别名炸弹防护）、手风琴展开预览每题 Fixture 与判分规则。

### 4. 评判画像、混合裁判与横向对比
- 支持「自动匹配」或手动指定 **旗舰深度推理**、**均衡编程主力**、**轻量极速** 三档评判画像，分别应用不同的达标线、快答降智与延迟阈值。
- 模型裁判默认关闭。在设置中配置独立的 OpenAI 兼容、Anthropic 或 Gemini 裁判模型与密钥后，可按 Rubric 逐项返回 0–2 分与证据；确定性必过项失败或确定性总分低于 40 时单题仍判负并封顶 40，裁判异常时自动回退至确定性分，报告会提示明显分歧与同源评审。
- 在历史列表勾选 2–4 条记录，点击 **「对比已选」** 查看分组指标对比图与按题目对齐的分数矩阵。

### 5. 本地认证缓存体检与安全备份重置
- 仅读取 `$CODEX_HOME` / `~/.codex` 下认证缓存文件（`auth.json`、`credentials.json` 等）的**元数据**（文件存在性、修改时间与缓存龄期），**绝不读取或回传任何 Token 明文**。
- 当同一模型连续多次出现异常低分且网络纯净时，自动标记 `SESSION_POISONING_SUSPECTED`（疑似会话风控污染）。
- 支持在归因面板或设置中**一键安全备份并清理认证缓存**：备份文件采用 `O_NOFOLLOW | O_EXCL`、`0o600` 权限与 `fsync` 原子落盘至用户数据目录，重置后重新执行 `codex login` 即可换取干净会话。

### 6. 0–100 满血指数（Sanity Score）与根因归因
综合 **算力过测分**、**IP 纯净度与多域名分流分**、**推理遥测与历史耗时基线偏差** 与可选嗅探异常，输出 `S / A / B / C / D` 评级及明确归因：
- `HEALTHY_FULL_POWER`：节点纯净，算力与推理均处于满血状态
- `IP_RISK_SILENT_DEGRADATION`：IPPure 风险过高触发静默降级
- `IP_CLEAN_REASONING_DEGRADED`：IP 纯净但深层推理不达标
- `IP_RISK_LATENT_WARNING`：当前算力达标但 IPPure 风险偏高
- `PROXY_MISCONFIGURED`：代理出口配置异常（未生效 / 同 IP 泄漏）
- `GATEWAY_THROTTLED_OR_BLOCKED`：目标网关受限、风控拦截或不可达
- `SPLIT_ROUTING_HIGH_RISK`：认证域与 API 域多域名分流不一致
- `REASONING_BYPASS_WARNING`：高推理档位疑似跳过思考链或推理预算异常偏低
- `SESSION_POISONING_SUSPECTED`：连续同模型低分，疑似本地认证会话被降权标记

### 7. 可选轻量级本地代理嗅探器
- 仅监听 `127.0.0.1` 回环地址，**无需安装 MITM 根证书**，基于原生 `asyncio` + `httpx` 逐块透传 SSE 流。
- 实时记录真实工作流中的 **TTFT（首字延迟）**、**思考阶段耗时（Thinking Duration）**、`cf-ray` 与异常标记（`MODEL_MISMATCH`、`ZERO_REASONING_ANOMALY`、`HIGH_TTFT_SPIKE`、`RATE_LIMIT_429`）。
- 严格隐私边界：日志、事件流与 SQLite **绝不落盘任何 API Key、Prompt 或模型回复正文**。

### 8. 原生桌面窗口与 100% 离线前端
- 采用 **Linear 侧边栏工作台 × Apple 液态玻璃（Liquid Glass）** 界面，Chart.js 4.4.9 与 Alpine.js 3.14.9 已内置于 `static/vendor/` 并做 SHA-384 完整性锁定，**零外部 CDN 依赖、完全离线可用**。
- 基于 `pywebview` 封装原生桌面窗口（macOS 使用系统 WKWebView，Windows 使用系统 Edge WebView2），双击即可运行，无终端黑框，同时完整保留 `--browser` 与 `--no-browser` 模式。

---

## 快速开始

### 环境准备
- **Python 3.11+**
- 使用本地 CLI 时，安装并登录所选的 Codex、Claude Code 或 Gemini CLI；使用兼容 API 时，在页面「设置」中配置 Base URL 和密钥。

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

启动后默认绑定 `http://127.0.0.1:18920`（端口占用会自动递增换端口），并直接弹出 **SanityCheck 原生桌面窗口**（若环境未安装 `pywebview` 则自动降级并打开系统默认浏览器）。关闭窗口时自动优雅停止本地服务与数据库连接，不残留后台进程。

**常用启动参数**：
- `--desktop`：显式以原生桌面窗口模式启动（默认行为；未安装 `pywebview` 时报错提示安装）
- `--browser`：使用系统默认浏览器打开诊断面板
- `--no-browser`：仅启动本地 HTTP/WebSocket 服务，不打开窗口或浏览器
- `--host 127.0.0.1` / `--port 18930`：指定监听地址与首选端口
- 环境变量 `SANITYCHECK_DATA_DIR`：自定义 SQLite 历史库、设置、认证备份与自定义题库的保存路径（默认存于系统标准用户数据目录）

---

## 使用指南

1. **单独测节点**：点击 **「仅测 IPPure 网络」**；切换代理节点后可勾选 **「强制刷新网络测量」** 跳过 60 秒缓存，同时查看三域名分流一致性和 `cf-mitigated` 状态。
2. **一键全量诊断**：选择目标软件、模型（支持自动读取 `models_cache.json` 与 `model_catalog_json`）与推理强度，选定 `Lite` / `Standard` / `Deep` / `Ultra` 或自定义题库，点击 **「一键全量诊断」**。所有评测均在全新独立对话与 `tempfile` 隔离沙盒内运行，**绝不污染现有对话或代码仓库**。
3. **排查会话污染**：若连续低分提示 `SESSION_POISONING_SUSPECTED`，可在归因卡片或设置面板查看本地认证缓存状态，点击 **「安全备份并重置认证缓存」** 后重新登录。
4. **导入自定义题库**：点击 **「管理题库」** 下载标准模板（参考 [suites/builtin/template.yaml](suites/builtin/template.yaml) 与 [suites/schema.json](suites/schema.json)），修改唯一 `id` 并保持 `tier: custom` 后拖入上传即可。
5. **启用本地代理嗅探器**：打开顶栏 **「本地嗅探代理」** 开关，复制监听命令并在客户端终端中设置：

```bash
# macOS / Linux
export OPENAI_BASE_URL="http://127.0.0.1:18921/v1"
```

```powershell
# Windows PowerShell
$env:OPENAI_BASE_URL = "http://127.0.0.1:18921/v1"
```

随后在趋势监控面板切换到 **「嗅探延迟」** Tab 即可实时查看 TTFT 与思考耗时曲线。

---

## 原生桌面客户端打包（macOS `.app` / Windows `.exe`）

项目内置跨平台打包与自检脚本 [scripts/build_app.py](scripts/build_app.py)，可在 macOS Apple Silicon 与 Windows 11 各自原生环境下构建双击即用的无黑框客户端：

### macOS Apple Silicon（生成 `dist/SanityCheck.app`）

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_app.py --check   # 可选：构建前自检离线资源与依赖
.venv/bin/python scripts/build_app.py           # 生成 dist/SanityCheck.app
open dist/SanityCheck.app
```

### Windows 11 PowerShell（生成 `dist\SanityCheck\SanityCheck.exe`）

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/build_app.py --check
.\.venv\Scripts\python.exe scripts/build_app.py
.\dist\SanityCheck\SanityCheck.exe
```

> - 如需重新拉取并校验前端离线库，可运行 `python scripts/build_app.py --fetch-vendor`。
> - 打包产物已内置全部离线前端资源、题库、`pywebview` 桥接脚本与 Python 运行依赖。运行本地 CLI 代码评测仍需本机安装对应 CLI（如 `codex`），执行编程类 `unit_test` 还需 `PATH` 中可用的 Python 3.11+。

---

## 项目结构

```text
SanityCheck/
├── main.py                     # CLI 入口、端口预绑定、pywebview 原生桌面窗口与优雅退出管理
├── app.py                      # FastAPI 应用工厂、生命周期管理与静态资源托管
├── sanitycheck.spec            # PyInstaller 跨平台无黑框打包配置（macOS .app / Windows onedir）
├── assets/                     # 液态玻璃专属应用图标（SanityCheck.icns / SanityCheck.ico）
├── scripts/
│   └── build_app.py            # 离线资源 SHA-384 自检、vendor 拉取与一键桌面打包脚本
├── api/
│   ├── routes.py               # REST API（健康检查、多软件/模型发现、网络探针、认证重置、题库、诊断、对比、嗅探器）
│   └── ws.py                   # WebSocket 实时事件推送（/ws/events，含心跳与断线 last_seq 补传）
├── core/
│   ├── config.py               # 设置读写与密钥脱敏辅助
│   ├── paths.py                # 跨平台路径抽象（PyInstaller _MEIPASS vs 用户数据目录）
│   ├── platform.py             # 跨平台 CLI 发现与进程树清理（POSIX killpg / Windows taskkill）
│   ├── proxy_detect.py         # 系统代理读取（macOS scutil / Windows winreg / env / TUN）
│   ├── notifier.py             # 跨平台非阻塞系统通知（osascript / WinRT Toast）
│   ├── profiles.py             # 模型评判画像（旗舰/均衡/轻量）与阈值策略
│   ├── models.py               # 全链路 Pydantic v2 数据模型
│   ├── events.py               # 异步 EventBus + 环形回放缓冲
│   ├── storage.py              # aiosqlite WAL 持久化、幂等表结构迁移与基线查询
│   └── scorer.py               # 0–100 满血指数算分与多维根因归因引擎
├── probe/
│   ├── network.py              # IPPure 纯净度探测、三级降级、双通道对比与多域名分流/网关探针
│   ├── codex_models.py         # Codex 配置、models_cache 与自定义 model_catalog_json 安全探测器
│   ├── codex_auth.py           # 本地 Codex 认证缓存元数据体检与原子备份重置器
│   ├── codex_runner.py         # 隔离沙盒管理、多模态图片传入与跨平台 codex exec --json 执行器
│   ├── agent_models.py         # 多软件（Claude Code / Gemini CLI / OpenAI 兼容）模型发现
│   ├── runners/                # 多软件 CLI / API 执行适配器
│   ├── captcha_gen.py          # 纯标准库动态 PNG 验证码生成器（零 Pillow 依赖）
│   ├── case_generator.py       # Ultra 档位种子化动态题面与断言生成器
│   ├── validators.py           # 五大本地确定性判分器（ast/unit_test/format/sandbox_state/vision_captcha）
│   ├── llm_judge.py            # 可选混合模型裁判（Rubric 评分与同源评审检测）
│   ├── suite_loader.py         # 题库加载、JSON Schema 校验与路径穿越防护
│   ├── benchmark.py            # 分档、多轮与推理遥测评测编排引擎
│   └── proxy_sniffer.py        # 轻量级本地异步转发嗅探代理（SSE TTFT / 思考耗时）
├── suites/
│   ├── schema.json             # 自定义题库 Draft 2020-12 JSON Schema
│   └── builtin/                # lite / standard / deep / ultra / template 内置题库
├── static/
│   ├── index.html              # Linear × Apple 液态玻璃离线单页入口
│   ├── app.js                  # Alpine.js 状态管理、WebSocket 实时流与 Chart.js 可视化
│   ├── styles.css              # 液态玻璃视觉样式系统
│   ├── favicon.png             # 浏览器标签页图标
│   └── vendor/                 # 本地化离线依赖（chart.umd.min.js / alpine.min.js，SHA-384 锁定）
└── tests/                      # 271 项离线自动化测试（零真实 API 消耗）
```

---

## 开发与测试

项目所有测试均基于 `respx`、Mock CLI 桩脚本与无头窗口 Stub，**无需真实 API Key、零额度消耗即可运行全量回归**：

```bash
python3 -m pip install -r requirements-dev.txt
pytest -q
python3 scripts/build_app.py --check
```

---

## 安全与隐私说明

- **非破坏性沙盒**：每道评测题独立创建临时目录并限定写入边界，测试完毕立即销毁，绝不改动用户现有工作区。
- **严守凭据隔离边界**：模型发现白名单严格阻止读取 `auth.json`（含符号链接与 Windows NTFS ADS 防护）；认证缓存体检仅读取文件元数据不读内容；备份文件落盘强制 `0o600` 权限与 `O_NOFOLLOW | O_EXCL`；代理 URL 自动剥离 `user:password@`；嗅探器日志与 SQLite 绝不落盘任何 API Key、Prompt 或模型回复正文；动态视觉验证码答案仅驻留内存并在事件与报告中脱敏。
- **合规探测**：访问第三方 IP 情报接口时严格尊重反爬与限流机制，遇到 Cloudflare 校验立即切换公开降级源，不进行任何验证码绕过操作。
- **自定义题库提醒**：自定义题库中的 `unit_test` 会执行题目自带的 Python 测试代码，请仅导入来自可信来源的题库文件。
