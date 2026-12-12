# SanityCheck

<p align="center">
  <strong>AI 编程算力与 IP 纯净度自动化诊断仪</strong><br/>
  模型 × 推理强度多维标准 · 四维降智雷达 · 旗舰分水岭题库 · IPPure 与多域名分流体检
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README_EN.md">English</a>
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

## 为什么需要 SanityCheck？

在使用本地 **Codex CLI / Claude Code / Gemini CLI / OpenAI 兼容 API** 进行高强度编程时，很难单凭体感或简单对错判断模型是否被静默降级：

- 明明挂着旗舰模型与高推理强度（`high` / `xhigh` / `max`），却开始顺着错误引导写代码、遗漏隐蔽契约、思考 Token 异常偏低或出现假高强度；
- 究竟是共享机房 / 广播 IP 风险分过高触发降智、登录域与 API 域分流不一致、本地认证会话被污染，还是第三方中转偷偷降档？

**SanityCheck v3.0** 将 **IPPure 节点纯净度探测**、**双通道防泄漏校验**、**多域名分流一致性与边缘风控遥测**、**OpenAI / Claude / Gemini 二维「模型 × 推理强度」标准矩阵**、**四维降智雷达**、**旗舰分水岭与动态种子题库**、**自选双强度梯度校验（`low` vs `high`）** 及 **本地认证缓存体检** 整合进一个轻量原生桌面应用中，输出客观可复现的 `0–100` 满血指数与精准根因归因。

---

## 核心特性

### 0. Stage 1 · 前置 Tokenizer 家族指纹闸门（先验家族，再进题库）
- **两段式精准防套壳**：评测启动后先运行前置 Tokenizer 词表指纹校验（全 Runner 差分 `input_tokens` 正交向量 + `openai_api` 流式 SSE 数字分块防伪），第一时间揪出跨家族换芯或伪造 `usage.prompt_tokens` 的劣质中转站（高置信度不匹配默认中止后续题库并触发 `TOKENIZER_FAMILY_MISMATCH` 封顶告警），确认家族后再进入 Stage 2 型号专属题库排查同家族降智。

### 1. 11 型号专属分级题库 + 4 档能力自适应矩阵
- **按具体型号与推理强度动态定标**：内置 4 档能力阶梯（`apex / flagship / balanced / fast`）与 **11 套独立型号专属题库**（覆盖 **GPT-6.3 Astra / GPT-6.2 Astra / GPT-6.2 Sol / GPT-6.1 Terra / GPT-6.1 Luna / GPT-5.6 Luna**、**Claude Fable 5.2 (Mythos 5.2) / Claude Opus**、**Gemini 4 Carbon / Neon / Hydrogen**，每型号含 `lite / standard / deep / ultra` 4 档），自动识别当前模型匹配对应难度题库，并支持一键跨型号对测（满血轻量模型做专属题可拿高分，跨级做强模型题则明显拉开分差）。
- **题库级多模型标准（`model_standards`）**：任何内置或自定义导入的题库都可声明最多 32 条 `model_standards`（采用安全 glob 匹配，支持 `|` 组合与精确强度匹配），优先级为：**题库自定义标准 > 内置模型矩阵 > 通用评判画像**。
- 左侧边栏实时预览当前「软件 + 模型 + 强度 + 题库」命中的标准与达标/满血目标；题库管理抽屉支持预览所有标准规则并导出自带三家模型标准示例的 YAML / JSON 模板。

> **推理强度（思考等级）建议**：SanityCheck 默认选中 **高（`high`）** 思考等级。推理强度设得过低（如 `low` / `minimal` / `none`）会显著压缩模型思考链路，容易导致高难分水岭题表现失真或误判降智；日常排查建议始终保持 `high` 及以上（双强度梯度对比场景除外）。

### 2. 四维降智雷达与 0–100 满血指数（Sanity Score）
不再只靠单一总分判断，结果卡直接以 **Chart.js 四维雷达图（实测 vs 当前模型×强度达标线）** 与分项对照表呈现四个独立维度：
- **正确度（Correctness）**：核心单测、多模态视觉验证与严格答案校验；
- **推理深度（Reasoning Depth）**：准确解析 Codex CLI `reasoning_output_tokens`、`reasoning_tokens`、`thoughts_token_count`、思考耗时与事件密度，并与当前模型×强度标准及历史基线比对；
- **工程纪律（Discipline）**：沙盒契约防篡改、最小修改文件数、AST 负向约束、严格无围栏格式与反阿谀奉承纠错率；
- **代码质量（Craft）**：算法复杂度时限余量、AST 精简度约束与可选模型裁判 Rubric 分。

综合网络与算力输出 `S / A / B / C / D` 评级及 10 类明确归因：`HEALTHY_FULL_POWER`、`IP_RISK_SILENT_DEGRADATION`、`IP_CLEAN_REASONING_DEGRADED`、`IP_RISK_LATENT_WARNING`、`PROXY_MISCONFIGURED`、`GATEWAY_THROTTLED_OR_BLOCKED`、`SPLIT_ROUTING_HIGH_RISK`、`REASONING_BYPASS_WARNING`、`SESSION_POISONING_SUSPECTED`、`EFFORT_GRADIENT_FLAT`。

### 3. 五档内置题库（含旗舰分水岭 `Frontier`）与可插拔自定义题库
默认由本地五大确定性判分器完成评测；开启混合模型裁判后，确定性必过规则与 40 分封顶底线仍严格生效。

| 档位 | 题量 | 考察覆盖范围 | 预估 Token | 预估耗时 | 检出置信度 |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Lite**（极速轻量） | 3 题 | 严格 JSON、负向约束算法与状态追踪微探针（`state-aliasing-micro`） | ~3,200 | ~35 s | **78%** |
| **Standard**（标准推荐） | 5 题 | 严格 JSON、O(1) TTL LRU、跨文件修复、沙盒工具链与状态追踪微探针 | ~11,000 | ~110 s | **91%** |
| **Deep**（深度高压） | 9 题 | Standard 核心题、多模块状态机、Unicode Fuzz、多轮解析器与多模态视觉路由探针 | ~29,000 | ~300 s | **97%** |
| **Frontier**（旗舰分水岭） | 4 题 | 反阿谀奉承缓存契约纠错、多契约外科手术重构、动态种子调度推演、长上下文多轮冲突审计（自带三家旗舰 `model_standards`） | ~24,000 | ~240 s | **98%** |
| **Ultra**（极限高压） | 5 题 | 动态账本、并发取消、增量 DAG、跨模块审计与三轮查询演化 | ~48,000 | ~480 s | **99%** |

> `Frontier` 与 `Ultra` 的动态参数化题默认使用随机种子；填写固定种子可在不同模型或代理节点间 100% 复现题面与断言，结果页支持一键复用种子。

- **五大本地确定性判分器**：`ast_check`（静态 AST 禁用规则与精简上限）、`unit_test`（macOS `sandbox-exec` / Windows AppContainer 隔离运行，Windows 内置只读 Python 运行时缓存提速）、`format_check`（严格 JSON / Draft 2020-12 Schema / 正则）、`sandbox_state`（SHA-256 防篡改与修改数审计）、`vision_captcha`（纯 Python 标准库动态生成 PNG，零 Pillow 依赖，探测真实多模态视觉链路）。
- **抗超时与防假死机制**：LLM 轮次预算与本地判分宽限期解耦，按推理强度与多轮数自动缩放，支持在偏好设置中调节 `case_timeout_multiplier`（`0.5x–4.0x`）；内置无事件空闲看门狗、首轮 0-Token 假死自动干净沙盒重试 1 次、超时透出脱敏 `stderr` 摘要与题间防限流微冷却。

### 4. 自选「双强度梯度校验」（`low` vs `high / xhigh / max`）
- 左侧边栏自选开关（默认关闭，不增加常规消耗）。
- 开启后锁定同一个随机种子依次跑低强度和高强度两轮，自动对比得分差、思考 Token 倍率与思考耗时倍率：
  - 若高强度在未触顶情况下无明显思考或得分增益甚至倒挂，触发 `EFFORT_GRADIENT_FLAT` 预警，精准抓出“假高强度 / 推理强度被吞”。

### 5. IPPure 纯净度、双通道防泄漏与多域名分流探针
- **IPPure 优先 + 合规三级降级**：获取纯净度百分比、`Fraud Score`、原生/广播、住宅 ISP/机房 IDC、ASN 与归属地；遇到 Cloudflare 校验**绝不绕过验证码**，立即切换多源公开情报（`ipapi.is` → `ip-api.com` + `ipinfo.io` → Cloudflare Trace）。
- **双通道防泄漏 + 三域名分流一致性**：对比直连与代理出口，同时零 Token 并发探测 `auth.openai.com`、`api.openai.com`、`chatgpt.com` 的出口 IP、ASN、`cf-ray` 边缘机房与 `cf-mitigated` 信号，发现分流漂移立即触发 `SPLIT_ROUTING_HIGH_RISK`。

### 6. 多软件适配、第三方自定义模型目录与本地认证缓存体检
- 支持 **Codex CLI**、**Claude Code**、**Gemini / Antigravity CLI（原生兼容 `gemini` 与 `agy` 双协议，含多轮与 `--effort`）** 与 **OpenAI 兼容 API**；内置跨平台增强路径自动探测，设置栏支持直接粘贴带引号路径、目录或 macOS `.app`（如 `ChatGPT.app`、`Antigravity.app`、`Gemini.app`）。
- 只读解析 `$CODEX_HOME/config.toml`、`models_cache.json` 与自定义 `model_catalog_json`（兼容 LiteLLM、`cc-switch` 接入的 Claude Opus / Sonnet / DeepSeek 等），评测时保留用户 `model_provider` 配置，严格阻断读取 `auth.json` 或任何密钥。
- **本地认证缓存体检与原子备份重置**：仅读取认证文件元数据（绝不读取 Token 内容），连续同模型低分自动提示 `SESSION_POISONING_SUSPECTED`，支持 `O_NOFOLLOW | O_EXCL` + `0o600` + `fsync` 一键安全备份并清理。
- **可选混合模型裁判 & 横向对比 & 本地嗅探代理**：支持 11 种云端/本地 API（OpenAI / Anthropic / Gemini / DeepSeek / OpenRouter / xAI / 硅基流动 / 阿里云百炼 / Moonshot / 智谱 / Ollama）及 4 种免 Key 本机 CLI（Codex / Claude Code / Antigravity `agy` / Gemini CLI）裁判、勾选 2–4 次历史记录横向矩阵对比，以及可选的 `127.0.0.1` 无根证书本地 SSE 延迟嗅探代理（默认关闭）。

### 7. 二次元桌面伴侣（Codex 酱 / Gemini 酱 / Claude 酱）与 Apple HIG 液态玻璃界面
- **原生双窗桌面伴侣模式**：关闭主窗口后自动驻留桌面桌宠或精简液态玻璃悬浮窗，单击 0ms 瞬开嘴边气泡快捷开测（支持切换软件 / 模型 / 档位与直达主面板），采用零白闪固定透明无边框画布与 macOS 原生 30Hz 点击穿透。
- **60fps 弹性网格动画 × 三角色性格专属互动**：内置 54 张透明底 Retina WebP 立绘（CC BY-NC-SA 4.0，详见 `static/pets/LICENSE.md`）与 24 切片弹性形变引擎；支持满血握拳星芒、合格抛物线双跳、降智萌系螺旋眼 `@_@`（Codex 瘫坐地上 / Gemini 粉金异色螺旋瞳）与纤细水晶口水、9 套专属待机动画（总分总提纲 / 摸鱼注释 / 反重力漂浮 / Nano 香蕉画笔 / 一眼看图 / 抱 Clawd 发呆等）、多台词轮换气泡、右键互动彩蛋及可开关/调时的「闲置自动走墙趴边」。
- **Apple Design HIG 双层视觉与 6 分类设置中心**：统一 Apple System Blue 主强调色与 WCAG AA 对比度层级，保留柔透 Codex 花瓣背景水印与全应用无障碍降级；支持 `⌘,` / `Ctrl+,` 呼出 6 分类设置中心与 60fps 实时动作预览台。
- **Windows 桌宠动画提示**：桌宠动效遵循系统无障碍设置；若在 Windows 11 启用桌宠后发现动作静止、无 60fps 弹性过渡或眨眼回弹，通常是系统关闭了「动画效果」导致 WebView2 触发了 `prefers-reduced-motion: reduce`。前往 **Windows 设置 → 辅助功能 → 视觉效果 → 开启「动画效果」** 即可立即恢复完整动效。
- Chart.js 4.4.9 与 Alpine.js 3.14.9 本地内置于 `static/vendor/` 并锁定 SHA-384，**零外部 CDN、完全离线可用**；基于 `pywebview`（macOS WKWebView / Windows Edge WebView2）封装，无黑框、安装包仅 ~27 MB。

---

## 快速开始

### 方式一：直接下载桌面发行版（推荐）
前往本仓库的 **Releases** 页面下载对应平台压缩包：
- **macOS (Apple Silicon)**：解压 `SanityCheck-macOS-arm64.zip`，将 `SanityCheck.app` 拖入「应用程序」双击即可使用。
- **Windows 11**：解压后双击 `SanityCheck\SanityCheck.exe`（无终端黑框）。

> 提示：运行本地 CLI 题库评测需本机已安装对应 CLI（如 `codex` / `claude` / `gemini`），运行编程类 `unit_test` 需系统 `PATH` 中可用的 Python 3.11+。

### 方式二：源码运行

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

> **Windows 端提示**：日常使用建议优先下载 **Releases** 中的正式版免安装包 `SanityCheck-Windows-x64.zip`。若启用桌宠后发现立绘静止无过渡动画，请在 **Windows 设置 → 辅助功能 → 视觉效果** 中开启 **「动画效果」**（关闭该项会使 WebView2 触发 `prefers-reduced-motion: reduce` 并将桌宠降级为静态模式）。由于主要开发与验收环境为 macOS，**在 Windows 端运行非正式版（预发布版或 `main` 分支源码）时，如遇到环境依赖、路径、沙盒或系统版本差异导致的报错，建议直接使用 AI 编程助手（如 Codex CLI、Antigravity、Claude Code 等）结合报错信息协助定位与处理**。

默认绑定 `http://127.0.0.1:18920`（占用自动顺延）并打开原生桌面窗口（若未安装 `pywebview` 则自动降级到默认浏览器），关闭窗口时优雅退出不留僵尸进程。

**常用启动参数**：
- `--desktop`（默认）/ `--browser` / `--no-browser`
- `--host 127.0.0.1` / `--port 18930`
- 环境变量 `SANITYCHECK_DATA_DIR`：自定义 SQLite 历史库、设置、认证备份与自定义题库目录

---

## 使用指南

1. **换节点先测网**：点击 **「仅测网络」**（零 Token、不碰账号），确认 IPPure 风险分低且三域名分流一致后再跑题库。
2. **旗舰深度体检**：选择目标软件、模型与推理强度，在左侧实时查看命中的 **模型 × 强度标准**，推荐用 `Standard` 日常抽检或 `Frontier` 区分满血旗舰与降档模型。
3. **怀疑“假 high / 假 xhigh”**：勾选左侧 **「双强度梯度校验」**，自动用同一种子对比 `low` 与 `high/xhigh`，查看思考倍率与得分增益。
4. **导入自带多模型标准的自定义题库**：点击 **「题库管理」** 下载新版 YAML / JSON 模板（已内置 OpenAI / Claude / Gemini 的 `model_standards` 示例），修改后拖入上传即可，展开卡片可直接预览每条模型标准。
5. **较慢中转或超高强度推理**：在 **「偏好设置 → 单题超时倍率」** 调整为 `1.5` 或 `2.0`。

---

## 自行打包桌面客户端

项目内置跨平台自检与打包脚本 [scripts/build_app.py](scripts/build_app.py)：

```bash
# macOS Apple Silicon → dist/SanityCheck.app
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_app.py --check
.venv/bin/python scripts/build_app.py
```

```powershell
# Windows 11 PowerShell → dist\SanityCheck\SanityCheck.exe
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/build_app.py --check
.\.venv\Scripts\python.exe scripts/build_app.py
```

---

## 项目结构

```text
SanityCheck/
├── main.py                     # CLI 入口、端口预绑定、pywebview 原生桌面窗口与优雅退出管理
├── app.py                      # FastAPI 应用工厂、生命周期管理与静态资源托管
├── sanitycheck.spec            # PyInstaller 跨平台无黑框打包配置（macOS .app / Windows onedir）
├── assets/                     # 苹果简笔风专属应用图标（SanityCheck.icns / SanityCheck.ico）
├── scripts/
│   └── build_app.py            # 离线资源 SHA-384 自检、vendor 拉取与一键桌面打包脚本
├── api/
│   ├── routes.py               # REST API（健康检查、标准解析 /api/standards、多软件模型、认证重置、题库、诊断、对比、嗅探）
│   └── ws.py                   # WebSocket 实时事件推送（/ws/events，含心跳与断线 last_seq 补传）
├── core/
│   ├── config.py               # 设置读写、超时倍率配置与密钥脱敏辅助
│   ├── paths.py                # 跨平台路径抽象（PyInstaller _MEIPASS vs 用户数据目录）
│   ├── platform.py             # 跨平台 CLI 发现与进程树清理（POSIX killpg / Windows taskkill）
│   ├── proxy_detect.py         # 系统代理读取（macOS scutil / Windows winreg / env / TUN）
│   ├── notifier.py             # 跨平台非阻塞系统通知（osascript / WinRT Toast）
│   ├── profiles.py             # OpenAI / Claude / Gemini 二维模型×强度标准矩阵与解析器
│   ├── models.py               # 全链路 Pydantic v2 数据模型（含四维评分、多模型标准与梯度报告）
│   ├── events.py               # 异步 EventBus + 环形回放缓冲
│   ├── storage.py              # aiosqlite WAL 持久化、幂等表结构迁移与基线查询
│   └── scorer.py               # 0–100 满血指数、四维降智雷达与双强度梯度归因引擎
├── probe/
│   ├── network.py              # IPPure 纯净度探测、三级降级、双通道对比与多域名分流/网关探针
│   ├── codex_models.py         # Codex 配置、models_cache 与自定义 model_catalog_json 安全探测器
│   ├── codex_auth.py           # 本地 Codex 认证缓存元数据体检与原子备份重置器
│   ├── codex_runner.py         # 隔离沙盒、空闲假死看门狗、reasoning_output_tokens 解析与 CLI 执行器
│   ├── agent_models.py         # 多软件（Claude Code / Gemini CLI / OpenAI 兼容）模型发现
│   ├── runners/                # 多软件 CLI / API 执行适配器
│   ├── captcha_gen.py          # 纯标准库动态 PNG 验证码生成器（零 Pillow 依赖）
│   ├── case_generator.py       # Frontier / Ultra 种子化动态题面与断言生成器
│   ├── validators.py           # 五大确定性判分器 + Windows AppContainer 只读运行时缓存
│   ├── llm_judge.py            # 可选混合模型裁判（Rubric 评分与同源评审检测）
│   ├── suite_loader.py         # 题库加载、JSON Schema 校验、model_standards 校验与路径穿越防护
│   ├── benchmark.py            # 多轮自适应预算、首轮 0-Token 自动重试、题间冷却与评测编排
│   └── proxy_sniffer.py        # 可选轻量级本地异步转发嗅探代理（SSE TTFT / 思考耗时）
├── suites/
│   ├── schema.json             # 题库 Draft 2020-12 JSON Schema（含 model_standards）
│   └── builtin/                # lite / standard / deep / frontier / ultra / template 内置题库
├── static/
│   ├── index.html              # Linear × Apple 液态玻璃离线单页入口
│   ├── app.js                  # Alpine.js 状态管理、WebSocket 实时流与 Chart.js 雷达/趋势可视化
│   ├── styles.css              # 液态玻璃视觉样式系统
│   ├── favicon.png             # 浏览器标签页图标
│   └── vendor/                 # 本地化离线依赖（chart.umd.min.js / alpine.min.js，SHA-384 锁定）
└── tests/                      # 396 项离线自动化测试（零真实 API 消耗）
```

---

## 开发与测试

所有测试均基于 `respx`、跨平台 Mock CLI 桩脚本与无头窗口 Stub，**无需真实 API Key、零额度消耗即可运行全量回归**：

```bash
python3 -m pip install -r requirements-dev.txt
pytest -q
python3 scripts/build_app.py --check
```

---

## 安全与隐私说明

- **非破坏性隔离沙盒**：每道评测题独立创建系统临时目录并限定写入边界，评测完毕立即销毁，绝不改动或污染你的真实代码仓库与 Codex 对话列表。
- **非反代、严守凭据边界**：默认模式直接调用本机官方 CLI，零云端中转与 MITM 证书；模型发现严格禁止读取 `auth.json`（含符号链接与 Windows NTFS ADS 防护）；认证缓存体检仅读元数据；备份文件强制 `0o600` 与 `O_NOFOLLOW | O_EXCL`；CLI `stderr` 与嗅探日志自动脱敏所有 API Key；动态视觉验证码答案仅驻留内存并在事件与报告中脱敏。
- **合规探测**：遇到 Cloudflare 校验立即切换公开降级源，绝不绕过任何验证码或反爬保护。
- **自定义题库提醒**：自定义题库中的 `unit_test` 会执行题目自带的 Python 测试代码，请仅导入可信来源的题库文件。
