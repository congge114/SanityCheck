# SanityCheck

<p align="center">
  <strong>Codex 算力与 IP 纯净度自动化诊断仪</strong><br/>
  一站式排查代理节点 IPPure 风险、OpenAI 网关风控、Codex 静默降智与推理耗时异常
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"/>
  <img alt="Platform" src="https://img.shields.io/badge/Platform-macOS%20Apple%20Silicon%20%7C%20Windows%2011-0f172a"/>
  <img alt="Backend" src="https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white"/>
  <img alt="Frontend" src="https://img.shields.io/badge/Frontend-Zero--Build%20SPA-38BDF8"/>
  <img alt="Tests" src="https://img.shields.io/badge/Tests-146%20Passed-22c55e"/>
</p>

---

## 为什么需要 SanityCheck？

在使用本地 **Codex CLI** 进行高强度编程时，经常会遇到难以判断的“体感变笨”：

- 明明用的是高阶推理模型，却开始频繁违反负向约束、忽略边界条件、输出多余 Markdown 围栏；
- 怀疑是共享机房 / 广播 IP 风险分过高触发了静默降级，还是代理分流泄漏、OpenAI 边缘网关限流，亦或是模型/推理强度本身不达标？

**SanityCheck** 将 **IPPure 节点纯净度探测**、**双通道代理验证**、**OpenAI 网关遥测**、**隔离沙盒内的本地确定性代码题库评测** 与 **历史耗时基线** 结合，计算出 `0–100` 的 **Sanity Score（满血指数）**，并给出明确根因归因，让你用客观数据而不是玄学来判断当前环境是否处于满血状态。

---

## 核心特性

### 1. IPPure 专项纯净度与双通道网络探针
- **IPPure 官方数据优先 + 合规三级降级**：通过当前系统/环境/手动代理访问 `my.ippure.com/v1/info`，提取纯净度百分比、`Fraud Score`、**原生 IP / 广播 IP**、**住宅 ISP / 商业机房 IDC**、ASN 与归属地。遇到 Cloudflare 校验/拦截时**绝不绕过验证码**，自动短路降级至多源公开情报（`ipapi.is` → `ip-api.com` + `ipinfo.io` → Cloudflare Trace）并明确标注数据来源与置信度。
- **双通道防泄漏校验**：对比直连通道与代理通道出口 IP，精准抓出“开了系统代理但实际没生效/同 IP 泄漏”的配置错误，并支持 macOS `scutil` / Windows 注册表 / TUN 透明代理识别。
- **OpenAI 网关被动探测**：零 Token 消耗探测 `api.openai.com` 与 `chatgpt.com` 握手耗时、地区封禁（`GEO_RESTRICTED`）、限流（`429`）、Cloudflare 拦截与 `cf-ray` 边缘机房（如 `NRT`/`SJC`/`SIN`）。

### 2. 自动检测本地 Codex 模型与面板直选
- 自动发现本机 `codex` CLI（支持 macOS Homebrew / NVM / ChatGPT 桌面版内置 CLI 与 Windows `.exe`/`.cmd`）。
- 只读解析 `$CODEX_HOME/config.toml` 与 `models_cache.json`（**白名单机制，绝不读取 `auth.json` 或任何 Provider 密钥**），主面板直接下拉切换：
  - **自动跟随当前模型** / 本机全部可用模型 / 手动输入任意模型 ID；
  - 动态匹配各模型支持的 **推理强度（`low` / `medium` / `high` / `xhigh` 等）**。
- SQLite 历史基线按 **`(档位, 模型名)`** 自动隔离，横向对比多个模型互不污染。

### 3. 三档内置题库 + 可插拔自定义题库（100% 本地确定性判分）
**严禁依赖 LLM 当裁判**，全部题目通过 4 类本地确定性判分器组合验证：

| 档位 | 题量 | 考察覆盖范围 | 预估 Token | 预估耗时 | 检出置信度 |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Lite**（极速轻量） | 2 题 | 严格零冗余 JSON 推理、基础负向约束算法 | ~3,200 | ~35 s | **78%** |
| **Standard**（标准推荐） | 4 题 | 严格 JSON、无 `OrderedDict`/`lru_cache` 的 O(1) TTL LRU、跨文件隐蔽 Bug 修复、沙盒工具链调用 | ~11,000 | ~110 s | **91%** |
| **Deep**（深度高压） | 7 题 | Standard 全部 4 题 + 多模块状态机深层不变量定位 + 500 组固定种子 Unicode Fuzz + 多轮 `codex exec resume` 指令一致性校验 | ~29,000 | ~300 s | **97%** |

- **四大确定性判分器**：
  - `ast_check`：静态 AST 检查禁用 import / 调用 / 装饰器 / 语法结构（`Global`、`Nonlocal`、`BareExcept`、`Recursion`、`EvalExec` 等）与必需符号；
  - `unit_test`：在独立隔离 Python 子进程（macOS 启用 `sandbox-exec`，Windows 支持 AppContainer 与优雅降级）中运行断言测试与复杂度时限检查；
  - `format_check`：严格纯 JSON 校验、禁止 Markdown 围栏、Draft 2020-12 JSON Schema 与正则断言；
  - `sandbox_state`：基于执行前 SHA-256 快照审计文件存在性、受保护契约文件防篡改与修改文件数上限。
- **自定义题库管理**：前端抽屉支持一键下载 YAML / JSON 标准模板、拖拽上传导入（最大 2 MiB、20 题，内置路径穿越与 YAML 别名炸弹防护）、手风琴展开预览每题 Fixture 与判分规则。

### 4. 0–100 满血指数（Sanity Score）与根因归因
综合 **算力过测分**、**IP 纯净度分**、**历史耗时基线偏差**（可识别“耗时骤降 `<0.45x` 且得分下滑”的疑似秒答降智特征）与可选嗅探异常，输出 `S / A / B / C / D` 评级及明确归因：
- `HEALTHY_FULL_POWER`：节点纯净，Codex 处于满血算力状态
- `IP_RISK_SILENT_DEGRADATION`：IPPure 风险过高触发静默降级
- `IP_CLEAN_REASONING_DEGRADED`：IP 纯净但深层推理不达标
- `IP_RISK_LATENT_WARNING`：当前算力达标但 IPPure 风险偏高
- `PROXY_MISCONFIGURED`：代理出口配置异常（未生效/同 IP 泄漏）
- `GATEWAY_THROTTLED_OR_BLOCKED`：OpenAI 网关受限、风控拦截或不可达

### 5. 可选轻量级本地代理嗅探器
- 仅监听 `127.0.0.1` 回环地址，**无需安装 MITM 根证书**，基于原生 `asyncio` + `httpx` 逐块透传 SSE 流。
- 实时记录真实工作流中的 **TTFT（首字延迟）**、**思考阶段耗时（Thinking Duration）**、`cf-ray` 与异常标记（`MODEL_MISMATCH`、`ZERO_REASONING_ANOMALY`、`HIGH_TTFT_SPIKE`、`RATE_LIMIT_429`）。
- 严格隐私边界：日志、事件流与 SQLite **绝不落盘任何 API Key、Prompt 或模型回复正文**。

---

## 快速开始

### 环境准备
- **Python 3.11+**
- 本地已安装并登录 **Codex CLI**（可通过 `codex --version` 检查，或直接在页面「设置」中指定可执行文件路径）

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

启动后默认监听 `http://127.0.0.1:18920`（端口占用会自动递增换端口），就绪后自动唤起系统默认浏览器。

**常用启动参数**：
- `--port 18930`：指定首选监听端口
- `--no-browser`：仅启动服务，不自动打开浏览器
- 环境变量 `SANITYCHECK_DATA_DIR`：自定义 SQLite 历史库、设置与自定义题库的保存路径（默认存于系统标准用户数据目录）

> **说明**：前端为零构建单页应用，采用固定版本并带 `sha384` SRI 完整性校验的 jsDelivr CDN（Tailwind CSS、Alpine.js、Chart.js），浏览器需能正常访问 jsDelivr。

---

## 使用指南

1. **单独测节点**：点击顶部卡片的 **「仅测 IPPure 网络」**；切换代理节点后可勾选 **「强制刷新网络测量」** 跳过 60 秒缓存。
2. **一键全量诊断**：在「评测档位」上方选择模型与推理强度，选定 `Lite` / `Standard` / `Deep` 或自定义题库，点击 **「一键全量诊断」**。所有评测均在全新独立对话与 `tempfile` 隔离沙盒内运行，**绝不污染你的现有对话或代码仓库**。
3. **导入自定义题库**：点击 **「管理题库」** 下载标准模板（参考 [suites/builtin/template.yaml](suites/builtin/template.yaml) 与 [suites/schema.json](suites/schema.json)），修改唯一 `id` 并保持 `tier: custom` 后拖入上传即可。
4. **启用本地代理嗅探器**：打开顶栏 **「本地嗅探代理」** 开关，复制监听命令并在你的客户端终端中设置：

```bash
# macOS / Linux
export OPENAI_BASE_URL="http://127.0.0.1:18921/v1"
```

```powershell
# Windows PowerShell
$env:OPENAI_BASE_URL = "http://127.0.0.1:18921/v1"
```

随后在右下角趋势监控面板切换到 **「嗅探延迟」** Tab 即可实时查看 TTFT 与思考耗时曲线。

---

## 独立打包（PyInstaller）

可在 macOS Apple Silicon 与 Windows 11 各自原生环境下构建独立分发目录（默认 `onedir`）：

```bash
# macOS Apple Silicon
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m PyInstaller --noconfirm sanitycheck.spec
./dist/SanityCheck/SanityCheck
```

```powershell
# Windows 11 PowerShell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm sanitycheck.spec
.\dist\SanityCheck\SanityCheck.exe
```

> 打包产物内置前端、题库与全部 Python 运行依赖。运行代码评测仍需外部 Codex CLI，执行编程类 `unit_test` 还需 `PATH` 中可用的 Python 3.11+。如需单文件版，可按 [sanitycheck.spec](sanitycheck.spec) 内注释调整。

---

## 项目结构

```text
SanityCheck/
├── main.py                     # CLI 入口、端口预绑定、Windows ProactorLoop、自动唤起浏览器
├── app.py                      # FastAPI 应用工厂、生命周期管理与静态资源托管
├── sanitycheck.spec            # PyInstaller 跨平台打包配置
├── api/
│   ├── routes.py               # REST API（健康检查、网络探针、模型发现、题库管理、诊断、嗅探器、历史基线）
│   └── ws.py                   # WebSocket 实时事件推送（/ws/events，含心跳与断线 last_seq 补传）
├── core/
│   ├── paths.py                # 跨平台路径抽象（PyInstaller _MEIPASS vs 用户数据目录）
│   ├── platform.py             # 跨平台 CLI 发现与进程树清理（POSIX killpg / Windows Job & taskkill）
│   ├── proxy_detect.py         # 系统代理读取（macOS scutil / Windows winreg / env / TUN）
│   ├── notifier.py             # 跨平台非阻塞系统通知（osascript / WinRT Toast）
│   ├── models.py               # 全链路 Pydantic v2 数据模型
│   ├── events.py               # 异步 EventBus + 环形回放缓冲
│   ├── storage.py              # aiosqlite WAL 持久化与基线查询
│   └── scorer.py               # 0–100 满血指数算分与 6 态根因归因引擎
├── probe/
│   ├── network.py              # IPPure 纯净度探测、三级降级、双通道对比与 OpenAI 网关探针
│   ├── codex_models.py         # 本地 Codex 配置与可用模型白名单探测器
│   ├── codex_runner.py         # 隔离沙盒管理与跨平台 codex exec --json 执行器
│   ├── validators.py           # 四大本地确定性判分器（ast_check / unit_test / format_check / sandbox_state）
│   ├── suite_loader.py         # 题库加载、JSON Schema 校验与路径穿越防护
│   ├── benchmark.py            # 分档与多轮评测编排引擎
│   └── proxy_sniffer.py        # 轻量级本地异步转发嗅探代理（SSE TTFT / 思考耗时）
├── suites/
│   ├── schema.json             # 自定义题库 Draft 2020-12 JSON Schema
│   └── builtin/                # lite / standard / deep / template 内置题库
├── static/                     # 零构建前端面板（index.html / app.js / styles.css）
└── tests/                      # 146 项离线自动化测试（零真实 API 消耗）
```

---

## 开发与测试

项目所有测试均基于 `respx` 与跨平台 Mock Codex CLI 桩脚本，**无需真实 API Key、零额度消耗即可运行全量回归**：

```bash
python3 -m pip install -r requirements-dev.txt
pytest tests/ -v
```

---

## 安全与隐私说明

- **非破坏性沙盒**：每道评测题独立创建临时目录并限定写入边界，测试完毕立即销毁，绝不改动用户现有工作区。
- **不存储凭据与正文**：本地代理嗅探器仅记录数值遥测与异常标记，绝不将 `Authorization`、API Key、Prompt 或回复正文写入日志或 SQLite；代理 URL 在写入报告前自动剥离 `user:password@`。
- **合规探测**：访问第三方 IP 情报接口时严格尊重反爬与限流机制，遇到 Cloudflare 校验立即切换公开降级源，不进行任何验证码绕过操作。
- **自定义题库提醒**：自定义题库中的 `unit_test` 会执行题目自带的 Python 测试代码，请仅导入来自可信来源的题库文件。
