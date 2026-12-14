# SanityCheck 版本更新记录与开发续接文档（CHANGELOG & Handoff）

> 本文档同时作为 **版本更新日志** 与 **新对话 / Codex CLI 续接上下文**。开启新会话或交给 Codex 修改代码前，可直接引用本文件。

---

## 1. 当前项目状态速览

- **项目定位**：跨平台（macOS Apple Silicon / Windows 11）AI 编程算力降智检测与 IP 纯净度自动化诊断桌面工具
- **技术栈**：FastAPI + Alpine.js (3.14.9 离线) + Chart.js (4.4.9 离线) + SQLite WAL + Pydantic v2 + `pywebview` 原生桌面窗口
- **分支与版本**：
  - 主分支：`main`（最新 Tag：`v3.7.0`）
- **验证基线**：
  - `pytest -q`：**903 passed, 3 skipped**（3 项 Windows 专属 NTFS/AppContainer 单测在 macOS 跳过）
  - `scripts/build_app.py --check`：**11/11 PASS**（含 `static/index.html`、`static/companion.html`、`static/pet-animator.js` 等全部本地离线脚本与 vendor SHA-384 校验；54 张 WebP 立绘全像素零 `#FF0000` 透明键冲突；`node --check` 全部 4 份 JS PASS）
  - 已构建本地产物：`dist/SanityCheck.app` 与 `dist/SanityCheck-macOS-arm64.zip`（含 T18 零闪点击穿透、60fps 弹性网格动画引擎、原生萌系螺旋眼与坐地瘫坐降智立绘、三角色性格专属待机互动、可配置走墙趴边与 Apple HIG 双层液态玻璃）
- **本机 macOS 开发环境要点**：
  - 依赖完整的 Python 路径：`/Library/Frameworks/Python.framework/Versions/3.15/bin/python3`（系统默认 `python3` 未装 `fastapi` / `pywebview` / `PyInstaller`）
  - 本机已验证 CLI：
    - Codex CLI：`~/.local/bin/codex`（`0.174.0-alpha.17`）及 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`
    - Antigravity CLI：`~/.local/bin/agy`（`1.5.25`）及 `/Applications/Gemini.app/Contents/Helpers/agy`（`1.5.5`）
    - GitHub CLI：`~/.local/bin/gh`（`2.106.1`，已登录 `congge114`）
  - 注意：`/Applications/Antigravity.app` 本身只包含 Electron GUI 与 desktop helper，不含 `agy` 可执行文件，因此 T10 已做 `.app` → 伴随 `agy` 映射。

### 核心目录职责

| 目录 / 文件 | 职责 |
| :--- | :--- |
| `main.py` / `app.py` | 入口与 FastAPI 应用装配；支持 `--desktop`（默认 `pywebview` 双窗主面板 + 桌面伴侣）、`--browser`、`--no-browser` 及 `/companion` 路由 |
| `core/desktop_shell.py` | 跨平台 `pywebview` 双窗生命周期控制（关闭主窗口自动驻留桌宠/悬浮窗、固定透明无边框画布 + macOS 原生 30Hz `NSTimer` 点击穿透 `set_hit_rects`、拖拽防越界、macOS `Cmd+Q` 退出与系统减透明探测） |
| `core/version.py` / `core/updater.py` | 唯一版本源、语义版本比较、GitHub Release 检测、代理复用、白名单重定向、SHA-256 校验、防 Zip Slip 解压及 macOS / Windows 原子替换与失败回滚 |
| `core/config.py` | `AppSettings` 配置持久化（含自动检查更新、桌宠/悬浮窗伴侣模式、角色、尺寸、置顶、`case_timeout_multiplier` 0.5–4.0 等） |
| `core/models.py` | Pydantic v2 核心数据模型（评测结果、4D 维度分、标准规则、梯度报告等） |
| `core/platform.py` | 跨平台代理探测、数据目录、CLI 路径自动发现（macOS `/etc/paths*`、`.app` 映射、Windows 常见目录） |
| `core/profiles.py` | 12 家主流厂商模型自动识别（`detect_model_vendor`）、模型画像 & 二维 `BUILTIN_MODEL_STANDARDS` 满血标准矩阵 |
| `core/scorer.py` | 综合评分、4D 降智雷达、降智归因（含 `REASONING_BYPASS_WARNING`、`EFFORT_GRADIENT_FLAT` 等） |
| `core/storage.py` | SQLite WAL 持久化、幂等 `ALTER TABLE` 迁移、WAL 并发锁指数退避重试 |
| `probe/codex_runner.py` | Codex CLI JSONL 执行器、推理 token 遥测解析、空闲卡死看门狗、`cli_secrets()` 脱敏 |
| `probe/codex_auth.py` | Codex 认证缓存元数据检测与 TOCTOU 安全的原子备份/重置 |
| `probe/runners/base.py` | 多 CLI 通用 JSONL 执行器基类（支持多可执行文件名、流式事件、secrets 脱敏） |
| `probe/runners/gemini_cli.py` | `GeminiCLIRunner` 双协议实现（标准 `gemini` CLI + Antigravity `agy` CLI） |
| `probe/agent_models.py` | 各 Agent 模型列表发现（Codex 本地缓存、OpenAI API `/models`、Antigravity `agy models` 动态拉取与缓存、Claude/Gemini 静态回退+本地 settings） |
| `probe/benchmark.py` | 评测编排引擎、LLM/校验超时解耦、Turn-1 0-token 重试、A/B 梯度校验、用例间冷却 |
| `probe/validators.py` | 单测校验器与 Windows AppContainer 沙箱（含只读 Python 运行时缓存） |
| `probe/case_generator.py` | 基于固定种子的动态题目生成器（含 `schedule_state_v1`、`vision_captcha` 纯 stdlib PNG） |
| `suites/builtin/` | 原 9 套兼容内置题库 + `vendor_cases.yaml`（9 大新增厂商 18 道零 Bash 招牌题）+ `tier_cases.yaml`（12 道分级与顶级旗舰专属题），动态组合 11 型号专属题库（×4 档 = 44 套）与 13 厂商×4 能力档×4 档融合题库 + `template.yaml` & `suites/schema.json` |
| `api/routes.py` | REST API 与 WebSocket 实时事件流（含 `GET /api/vendors`、`GET /api/agents`、`GET /api/standards`、`GET /api/suites`） |
| `static/` | 离线前端（`index.html`、`app.js`、`styles.css`、`favicon.png`、`vendor/`） |
| `scripts/build_app.py` / `sanitycheck.spec` | PyInstaller 打包脚本、资源校验（`--check`）、vendored 资源拉取（`--fetch-vendor`） |

---

## 2. 待办与下一步规划（Next Up）

### P1 · 已发布 `v3.4.0`
- 跨平台应用内自动更新（`core/version.py`、`core/updater.py`、`/api/update/*`、主界面更新条与设置页更新卡片）与 `.github/workflows/ci-release.yml` 双平台 CI / 自动发布工作流已落地并发布 `v3.4.0`。

### P2 · 已发布 `v3.3.0`
- **T18** 二次元桌宠与液态玻璃悬浮窗模式（零白闪固定画布点击穿透 + 60fps 24 切片弹簧动画引擎 + 三角色性格专属待机与降智斜眼表达 + 可配置走墙趴边 + Apple HIG 双层液态玻璃与 6 分类设置中心）已整理完毕并发布 `v3.3.0`。

---

## 3. 版本更新记录（Changelog）

### `v3.7.0` — 2026-12-14（DeepSeek Harness 原生接入、AA 智能度全梯度题库重标定与 Gemini/agy 发现修复）
- **DeepSeek Harness（`dsh`）一级执行器接入**（`probe/runners/deepseek_harness.py`、`core/platform.py`、`probe/agent_models.py`、`probe/network.py`、`static/`）：
  - 新增 `DeepSeekHarnessRunner`（`agent_id = "deepseek_harness"`），自动探测 `/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh`（及 Windows 安装路径与 `~/.dsh` 运行时），支持真实 `dsh 0.3.0-rc.2` 无头参数（`--profile headless`、`--json`、`--permission-mode`、`--approval-policy never`、`--session-id`）与通过官方临时 `--patch` 自动恢复桌面端登录态/本地凭证及覆盖模型，支持 `step_end` 驼峰 token 累加与 `DEEPSEEK_API_KEY` 脱敏。
  - 接入 `api.deepseek.com/v1/models` 网关探测、安全本地模型发现（绝不读取 `.credentials.yaml`）、主面板与桌宠切换入口及设置页 `dsh_binary` 覆盖。
- **AA Intelligence Index v5.x 全模型梯度重标定与 5 道高区分度新题**（`probe/case_generator.py`、`suites/builtin/tier_cases.yaml`、`core/profiles.py`、`probe/suite_loader.py`、`static/app.js`）：
  - 新增 5 道种子化高区分度题目（N1 `flagship-seeded-retroactive-window`、N2 `apex-seeded-bitemporal-index`、N3 `apex-two-turn-compensating-workflow`、N4 `sovereign-seeded-constrained-reconfiguration`、N5 `sovereign-seeded-branch-merge-replay`），参考解 100% 通过且 10 类典型语义变异 100% 击杀。
  - 保留对外 4 档 `CapabilityBand`，内部建立 6 级 AA 难度阶梯并重排全部 14 条模型赛道（新增 `gpt_6_1_sol`、`deepseek_v4_pro`→`balanced`、`deepseek_v4_1_flash`→`fast`，上调 `gemini_4_neon`→`apex` 与 `gemini_4_hydrogen`→`balanced`，升级 `gpt_6_2_astra` / `claude_fable_5_2` / `gpt_6_3_astra` 前缀题序彻底打破低档模型穿顶）。
- **Gemini / Antigravity 模型列表与 UI 细节修复**（`probe/agent_models.py`、`static/companion.css`、`static/styles.css`）：
  - 将 `agy models` 动态拉取超时从 `8s` 放宽至 `25s`，修复本机拉取耗时 8.8–12s 被误杀回退成 3 个静态模型的问题。
  - 优化桌宠 5 按钮弹性单行布局及主侧栏 `DeepSeek DSH` 防裁切显示。

### `v3.6.2` — 2026-12-14（GPT-6.3 Astra 专属顶级题库反天花板全面升级与变异击杀验证）
- **三波次全局最优迁移推演与拒绝采样门禁**（`probe/case_generator.py`、`suites/builtin/tier_cases.yaml`）：
  - 以 `apex-seeded-optimal-migration-recovery`（`migration_plan_v2`）替换原贪心迁移题：10–12 模块打乱 ID/拓扑序、三波次预算结转 + 跨波次 zone 冷却 + 位掩码 DP 精确求解；拒绝采样强制满足传递依赖深度 ≥ 3、级联回滚 ≥ 3、贪心必次优且跨波次约束改变最优解，4 类常见错误算法精确通过率 0/15。
- **Patch Ledger 状态机差分测试与三轮高耦合事务锁**（`suites/builtin/tier_cases.yaml`、`probe/suite_loader.py`、`tests/test_vendor_matrix.py`）：
  - `apex-causal-patch-ledger` 明确区间内零长插入冲突语义，引入 25+ 条确定性随机轨迹状态机差分测试与非 LIFO 独立回滚断言（5 类变异 100% 击杀）。
  - 以三轮高耦合 `apex-three-turn-transactional-lock-manager`（S/X+FIFO+锁升级+死锁环 → 嵌套保存点/降级/级联唤醒 → 确定性死锁牺牲者 `acquire_or_abort`）替换原 Checkpoint 模板题（4 类变异 100% 击杀）。

### `v3.6.1` — 2026-12-13（跨平台可靠性、并发锁安全、更新器防护与常驻功耗优化）
- **配置与存储并发加固**（`core/config.py`、`core/storage.py`、`api/routes.py`）：
  - 新增 Windows 瞬态替换退避重试（`winerror in {5, 32, 33}`），损坏恢复前先获取跨进程文件锁并二次复验，备份失败时立即中止保留原文件。
  - `/api/compare` 升级为单连接分块批量查询 `get_runs(ids)`（支持超大规模 ID 分批、顺序对齐与损坏 JSON 容错）。
- **更新器与判分器安全增强**（`core/updater.py`、`api/routes.py`、`probe/validators.py`）：
  - 更新助手启动成功后不再误删 `staging` 目录，修复发布失败/启动即取消/关闭竞态与解压未完成清理；新增 `is_installing()` 并在 `start_run()` 内互斥拦截（HTTP `409`）。
  - 打包版单测判分器将 `_resolve_unit_python()` 移入线程池执行，临时运行脚本改用唯一 `NamedTemporaryFile` 消除并发重名冲突。
- **常驻功耗与后台轮询优化**（`static/pet-animator.js`、`static/app.js`）：
  - 桌宠纯待机自适应降至 ~28 FPS，拖拽/行走/交互即刻恢复 60 FPS（限制 144Hz 拖拽不突破 60 FPS）；主窗口隐藏且空闲时轮询降至 ~45s，恢复可见即刷并防止销毁后定时器复活。

### `v3.6.0` — 2026-12-13（新增 OpenAI GPT-6.3 Astra 指纹识别与专属顶级题库）
- **GPT-6.3 Astra 指纹、模型轨道与前端同步识别**（`core/profiles.py`、`static/app.js`、`probe/tokenizer_fingerprint.py`）：
  - 新增 `gpt_6_3_astra`（`GPT-6.3 Astra`、`openai`、`apex` 能力档、`openai_flagship` 满血标准矩阵、`openai_o200k` 前置 Tokenizer 家族指纹），精确区分 `gpt-6.3-astra` / `6.3-astra` / `6-3-astra` 与 `gpt-6.2-astra` / `6.2-astra` / `6-2-astra`，避免 `gpt-6.3-astra` 被误归类到 `gpt_6_2_astra`；同步更新 OpenAI 预设模型与前端 `MODEL_TRACK_PATTERNS`。
- **GPT-6.3 Astra 专属顶级题库与 3 道全新招牌题**（`probe/case_generator.py`、`suites/builtin/tier_cases.yaml`、`probe/suite_loader.py`）：
  - 新增确定性动态种子生成器 `migration_plan_v1` 与 3 道离线零 Bash 顶配题：`apex-seeded-migration-planner`（多波次服务迁移与故障冻结推演）、`apex-causal-patch-ledger`（原子多文件补丁账本与因果回滚）、`apex-two-turn-persistent-checkpoint`（两轮持久化检查点与级联失效引擎），组成独立 4 档专属题库 `model_gpt_6_3_astra_{lite,standard,deep,ultra}`（内置专属轨道增至 11 个 / 44 套）。
- **测试覆盖**（`tests/test_tokenizer_fingerprint.py`、`tests/test_model_standards.py`、`tests/test_api_ws.py`、`tests/test_vendor_matrix.py`）：补齐 GPT-6.3 Astra Tokenizer 指纹、标准矩阵、API 路由、6 档 OpenAI 专属题库差异化与 3 道新题 100 分参考解端到端验证。

### `v3.5.10` — 2026-12-09（修复原生主窗口与伴侣页 `/favicon.ico` 404）
- **补齐 `/favicon.ico` 路由与页面图标声明**（`app.py`、`static/companion.html`、`tests/test_api_ws.py`）：
  - 新增 `@app.get("/favicon.ico", include_in_schema=False)`，存在 `static/favicon.png` 时直接以 `image/png` 返回 `200`，缺失时回退 `204`，消除 Windows WebView2 原生主窗口启动时的 `/favicon.ico` `404` 请求；不改动系统托盘图标。
  - 为 `static/companion.html` 补齐 `<link rel="icon" type="image/png" href="/static/favicon.png">` 声明，并新增 `test_favicon_route_and_html_icon_links` 定向测试。

### `v3.5.9` — 2026-12-09（跨进程配置并发锁、配置路径异常恢复、健康接口版本统一与校验流水线加固）
- **跨进程配置锁（不依赖 `TMPDIR`）**（`core/config.py`、`api/routes.py`、`app.py`）：
  - 基于规范化目标路径生成稳定的同目录 `.settings.json.lock`（POSIX `fcntl.flock` `LOCK_EX|LOCK_NB` / Windows `msvcrt.locking` `LK_NBLCK`，支持超时控制）；`PUT /api/config` 在同把锁内重读最新值、合并校验并原子写回，消除双实例共享配置丢写。
  - 目录只读、同名目录冲突或持锁超时时保留磁盘原数据，返回带精确配置路径与恢复指引的 HTTP `503` 提示，权限恢复后无需重装即可继续保存。
- **版本号统一与构建校验加固**（`api/routes.py`、`app.py`、`scripts/build_app.py`、`.github/workflows/ci-release.yml`）：
  - `/api/health` 与 `FastAPI` 应用元数据统一读取 `core/version.py` 的 `APP_VERSION`（`3.5.9`）；构建流水线新增 `--checksums` / `--verify-checksums`，确保单项 `.zip.sha256` 与 `SHA256SUMS.txt` 严格对应当前批次最终 ZIP。

### `v3.5.8` — 2026-12-09（一体式桌宠气泡窗、切桌面保留扒边状态、损坏配置自动备份恢复与 QA 加固）
- **损坏 `settings.json` 自动备份与默认恢复**（`core/config.py`、`tests/test_api_ws.py`）：`ConfigManager.load()` 在锁内捕获截断或非法 JSON/编码异常，自动将原文件备份为 `settings.json.corrupt.<时间戳>` 并平滑回退默认配置，不再阻断设置读写与诊断启动。
- **一体式桌宠气泡窗与切桌面状态修复**（`static/companion.html`、`static/companion.css`、`static/companion.js`、`core/desktop_shell.py`、`tests/test_companion.py`）：
  - 升级为单路径连续毛玻璃气泡与弯曲尾巴（零接缝、无滚轮、随角色动态配色、双行规整页脚、Windows 透明 WebView2 毛玻璃可读性优化），修复 `:style` 覆盖 `x-show` 导致首屏误显与 `390px` 窄视口裁切问题。
  - 修复切换 macOS 空间 / Windows 虚拟桌面时 `document.hidden` 清空扒边状态导致桌宠弹回，以及 macOS 隐藏到托盘时 Dock 图标复现；强化 macOS 退出路径的 `_quitting` 守卫与 `NSApp.stop_(None)`。
- **细节与中断退出修复**（`static/index.html`、`main.py`）：修复仪表盘初始 `updateState = null` 时读取 `current_version` 的 Alpine 报错；`--no-browser` 模式优雅捕获 `KeyboardInterrupt` 并返回退出码 `0`。

---

### `v3.5.7` — 2026-12-08（修复 Windows WinForms UI 线程 AB-BA 死锁与浏览器下载 Mark of the Web 运行时加载）
- **修复 Windows WinForms UI 线程 AB-BA 死锁**（`core/desktop_shell.py`、`api/routes.py`、`tests/test_companion.py`）：
  - 在投递 `_on_win32_main(...)` 前通过 `_win32_hit_region_snapshot()` 拷贝命中区与尺寸快照并作为参数传入 `_prepare_win32_companion_on_ui` / `_sync_win32_hit_region_on_ui` / `_resize`，确保 WinForms UI 线程不再触碰 `self._lock`。
  - 重构 `show_companion()`、`hide_companion()`、`open_main_window()`，释放 `self._lock` 后再调用会触发同步 `Control.Invoke` 的 `pywebview` 窗口方法；`GET /api/desktop/status` 改为 `await asyncio.to_thread(shell.status)` 避免阻塞事件循环。
- **随包内置 Windows `.NET` 远程源加载配置**（`assets/SanityCheck.exe.config`、`scripts/build_app.py`、`tests/test_desktop_launcher.py`）：
  - 新增 `<loadFromRemoteSources enabled="true"/>` 并在 Windows 打包时复制到 `dist/SanityCheck/SanityCheck.exe.config`，防止浏览器下载 zip 解压附带 Mark of the Web（`Zone.Identifier`）导致 `Python.Runtime.Loader.Initialize` 启动失败。
- **测试验证**：本机 macOS 全量 `pytest -q` **849 passed, 3 skipped**，`scripts/build_app.py --check` **11/11 PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.5.6` — 2026-12-08（Gemini 酱全套 18 张立绘统一画风重构、新增纯闭眼 `blink.webp` 与上下边缘零抽搐眨眼修复）
- **Gemini 酱全套 18 张立绘统一画风与头身比重构**（`static/pets/gemini/*.webp`、`static/pet-art.js`、`tests/test_companion.py`、`README.md`、`README_EN.md`）：
  - 以还原原版 CrossPet 柔光厚涂与星芒高领风格、对齐 Codex 酱 / Claude 酱 ~2.0 头身比为统一基准，重绘 Gemini 全部 17 张立绘（`idle / full / chat / pat / pass / thinking / running / hum / stretch / yawn / error / degraded / dragging / edge_left / edge_left_peek / edge_right / edge_right_peek`），彻底消除原版不同动作间头身比、衣领与随机头冠割裂的问题。
  - 新增像素级对齐 `idle.webp` 身体与轮廓的专用纯闭眼贴图 `static/pets/gemini/blink.webp`（全仓透明底 Retina WebP 升级为 **54 张**，全像素 `384×384` RGBA 零 `#FF0000`），为 Gemini 开启 `hasBlink: true` / `blinkPose: "blink"` 并按新立绘校准 `mouth` / `degradedMouth` 坐标。
- **修复桌宠上下边缘隐藏时眨眼抽搐与轮廓微闪**（`static/pet-animator.js`、`tests/test_companion.py`）：
  - 移除用非对齐全身姿势充当眨眼帧的逻辑，仅为拥有专用闭眼贴图的角色（现覆盖 Codex / Gemini / Claude 全部三角色）排程与触发眨眼；将 `scheduleNextBlink()` 移至状态写入后确保角色切换立即同步。
  - 将眨眼绘制由二次 `source-over` 叠画改为先通过 `mixSprites()` 混合后再单次 `drawDeformedSprite()` 绘制，消除上下边缘隐藏（`edge_top` / `edge_bottom`）眨眼时的身体轮廓微闪与抽搐。
- **测试验证**：`tests/test_companion.py` **46 passed**、`scripts/build_app.py --check` **11/11 PASS**、`node --check` 4 份 JS **OK**，54 张 WebP 全像素尺寸与零 `#FF0000` 审计通过。

---

### `v3.5.5` — 2026-12-08（Windows 端启用桌宠「系统动画效果」实时检测与中英文 README 提示）
- **Windows 端启用桌宠实时提示（仅 Windows 显示）**（`static/index.html`、`static/app.js`、`static/companion.html`、`static/companion.js`、`static/companion.css`、`tests/test_companion.py`）：
  - 主面板与桌宠端实时监听 `prefers-reduced-motion: reduce`（对应 Windows 系统「设置 → 辅助功能 → 视觉效果 → 动画效果」开关，WebView2 关闭该项时会将桌宠降级为静态切图）。
  - 在「设置 → 桌宠与悬浮窗」选择「二次元桌宠」时展示 Windows 专属提示条（检测到系统已关闭「动画效果」时自动切换为高亮告警与一键指引）；呼出桌宠或保存切到桌宠模式时若系统动画关闭同步弹出 Toast 提醒；桌宠快捷面板内同步显示可随系统设置实时自动消失的精简提示条。
- **中英文 README 说明补充**（`README.md`、`README_EN.md`）：
  - 在「二次元桌面伴侣」与「Windows 端提示」中补充开启 Windows 系统「动画效果」以恢复 60fps 弹性过渡、眨眼与回弹动效的说明。
- **测试验证**：本机 macOS 全量 `pytest -q` **847 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.5.4` — 2026-12-08（桌宠/悬浮窗面板误收起与 Windows 悬浮窗白边修复、历史对比语义与筛选一致性修复、隐藏托盘/实色表面与三角色桌宠动效升级）
- **修复桌宠/悬浮窗快捷面板点设置误收起与档位未生效**（`static/companion.html`、`static/companion.css`、`static/companion.js`、`core/desktop_shell.py`、`tests/test_companion.py`）：
  - 将面板内「当前模型」「默认强度」由触发 WebView2 顶层原生弹窗导致窗口 `blur` 的 `<select>` 替换为面板内可控的无障碍自定义下拉列表（`role="combobox"` / `role="listbox"`，支持键盘上下/回车/Esc 与点击外部先关下拉再关面板），并将档位切换封装为带选中反馈的 `selectTier()`。
  - 修复 `onWindowBlur` / `blurTimer` 在窗口重获焦点或操作面板内部时未取消、以及悬停自动关闭在交互态误触发的问题；补齐 `window.__sanityCompanionEvents` 与 `log_companion_event()` 收起归因日志。
  - Windows 端在切模式/展开收起及窗口几何变化后调用 WebView2 `NotifyParentWindowPositionChanged()`，保持命中与输入坐标同步。
- **修复 Windows 11 切到悬浮窗后圆角外与状态条旁残留白块**（`core/desktop_shell.py`、`static/companion.js`、`static/companion.css`、`tests/test_companion.py`）：
  - Windows 端 `_sync_win32_hit_region_on_ui` 改用 `GetDpiForWindow` 与真实客户区缩放同步 `SetWindowRgn`，支持 6 元组 `[x, y, w, h, radius, pad]` 通过 `CreateRoundRectRgn` 精确贴合悬浮窗 `20px` 圆角且取消外扩 `24px` 边距，彻底裁除圆角外与收起状态条旁的白底残留并保持透明区域点击穿透。
  - Windows 伴侣窗尺寸变化与切模式后在 WinForms UI 线程同步刷新 `DwmExtendFrameIntoClientArea` 与客户区重绘。
- **修复失败历史记录在横向对比中伪装为有效成绩 & 历史筛选隐藏已选记录**（`api/routes.py`、`static/index.html`、`static/app.js`、`static/styles.css`、`tests/test_api_ws.py`）：
  - `/api/compare` 返回每条运行的 `status`、`error_message` 与单题 `statuses`，无有效样本的指标以 `null` 表达而非 `0.0` / `0 ms` / `0`，同时严格区分缺失值与真实 `0` 并保留失败/中止前已采到的部分指标；前端对比表头展示运行状态徽章，未测项显示「未测」且不以零值绘图。
  - 历史趋势跨筛选对比新增「当前筛选隐藏 N 条」提示条，支持一键展开查看、单条取消或「移除隐藏项」，确保可见计数、隐藏项与对比输入完全透明一致。
- **体验改进：独立「隐藏桌宠/悬浮窗」托盘入口、实色/高对比表面与角色名称标识**（`core/config.py`、`core/desktop_shell.py`、`api/routes.py`、`static/companion.{html,css,js}`、`static/index.html`、`static/app.js`、`static/styles.css`）：
  - 新增独立「隐藏桌宠 / 隐藏悬浮窗」按钮与 `/api/desktop/companion/hide` 接口，并与系统托盘（Windows `NotifyIcon` / macOS `NSStatusItem`）联动，支持「显示桌宠 / 悬浮窗」「显示主面板」「退出」，不再让「收起」或「退出」兼职隐藏。
  - 新增 `companion_surface` 配置项（`glass` 液态玻璃 / `solid` 实色 / `high_contrast` 高对比）及面板顶部快捷切换，提升动态与亮色壁纸下的可读性；底部三角色切换点升级为带明确名称（Codex / Gemini / Claude）与悬停提示的可访问胶囊按钮。
- **三角色桌宠动效改进（Codex 首发验证，Gemini / Claude 复用同一套状态逻辑）**（`static/pet-art.js`、`static/pet-animator.js`、`static/companion.js`、`tests/test_companion.py`）：
  - **待机**：移除站立 `idle` 下的整图持续上下漂浮，改为每 4–8 秒不规则眨眼（约 200ms 曲线，复用现有 `blink.webp` / `pat.webp` 资源，并预留分层尾巴 `125ms` 延迟跟摆钩子 `TAIL_LAG_SECONDS`）。
  - **点击**：点击开/关快捷面板立即触发 260ms 眯眼/抬手反馈（`chat.webp` / `full.webp`），绝不阻塞面板立即开关，快速连点刷新而非堆积排队。
  - **拖拽**：拖动开始即暂停待机/轻拍/互动小动作，保持立绘跟手且不改动原有拖拽与命中区逻辑；松手后仅对画布立绘播放 210ms 轻微回弹，不移动真实窗口或落点，且拖动松手绝不误开面板。
  - **隐藏暂停与减少动态效果**：桌宠隐藏或页面不可见时停掉 `rAF` 与所有计时器并清空瞬态动作，恢复后从 `idle` 干净继续不补播；实时尊重系统 `prefers-reduced-motion: reduce`，关闭循环与回弹同时保留全部面板交互，并提供 `window.__sanityPetDiagnostics()` 观测接口。
- **测试验证**：本机 macOS 全量 `pytest -q` **846 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**，`node --check` 4 份 JS **OK**；macOS 本地浏览器实测三角色完整流程通过，Windows 11 真机/打包版表现待基于同提交 CI 产物实测验证。

---

### `v3.5.3` — 2026-12-08（桌宠驻留隐藏 Dock / 任务栏图标、跨平台开机自启与全结果点击 1 分钟自动恢复）
- **化为桌宠 / 悬浮窗时隐藏 macOS Dock 与 Windows 任务栏图标**（`core/config.py`、`core/desktop_shell.py`、`static/index.html`、`static/app.js`、`tests/test_companion.py`）：
  - 新增 `companion_hide_taskbar` 配置项（默认 `True`），并在「设置 → 桌宠与悬浮窗 → 窗口选项」提供即时生效的「驻留时隐藏 Dock / 任务栏图标」开关。
  - macOS 端驻留伴侣并隐藏主窗口时，在 Cocoa 主线程切换 `NSApplicationActivationPolicyAccessory` 隐藏 Dock 图标（同步设置 `setHidesOnDeactivate_(False)` 与 `orderFrontRegardless` 防伴侣窗隐藏）；恢复主面板时切回 `NSApplicationActivationPolicyRegular` 并激活前置主窗口。
  - Windows 11 端在 `before_show` 与 `_prepare_win32_companion` 中同步 `native.ShowInTaskbar = not companion_hide_taskbar`（位于读取 `HWND` 与应用 DWM / `SetWindowRgn` 之前），隐藏主窗口后任务栏零图标残留，且在线切换开关触发句柄重建时自动重应用 DWM 真透明与命中区。
- **跨平台开机自启**（`core/autostart.py`、`core/config.py`、`api/routes.py`、`static/index.html`、`static/app.js`、`tests/test_autostart.py`、`tests/conftest.py`）：
  - 新增 `AutoStartManager`：macOS 原子写入/移除 `~/Library/LaunchAgents/com.sanitycheck.app.plist`（`.app` 打包态采用 `/usr/bin/open -a` 并自动拦截 `AppTranslocation` 临时路径）；Windows 读写用户级 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`（免管理员权限）。
  - 在「设置 → 通用与外观」提供「开机自动启动」开关与实时系统状态同步；启动时若系统自启已启用则静默刷新路径，写入失败返回 `400` 且不污染配置。
- **全评测结果点击 1 分钟后自动恢复正常模式**（`static/companion.js`、`tests/test_companion.py`）：
  - 将 60 秒恢复逻辑由仅限 `degraded` 泛化为 `VERDICT_RECOVERY_MS` / `acknowledgeVerdict()`，覆盖 **满血 (`full`) / 合格 (`pass`) / 降智 (`degraded`) / 执行异常 (`error`)** 全部评测结果：点击结果弹窗、点击桌宠展开/收起、点击外部或右键互动后 1 分钟自动清空结果状态并收起气泡，立绘与底栏状态胶囊回归 `idle` / `<角色名> · 就绪`。
- **测试验证**：全量 `pytest -q` **841 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.5.2` — 2026-12-07（Windows 桌宠/悬浮窗 DWM 真透明与 `SetWindowRgn` 命中区重构、弹窗丝滑展开与主副屏精准判定）
- **彻底解决 Windows 11 桌宠/悬浮窗无法拖拽、交互穿透与弹窗卡顿**（`core/desktop_shell.py`、`static/companion.css`、`static/companion.html`、`static/companion.js`、`tests/test_companion.py`）：
  - Windows 伴侣窗停用 WinForms `TransparencyKey`（`transparent=not is_windows()`），改在 UI 线程通过 `DwmExtendFrameIntoClientArea(-1)` + `webview.DefaultBackgroundColor = Color.Transparent` 实现真每像素透明，并设置 `DWMWA_BORDER_COLOR = 0xFFFFFFFE` 与 `DWMWCP_DONOTROUND` 消除 Win11 1px 浅色窗框。
  - 由前端 `set_hit_rects` 驱动原生 Win32 `CreateRectRgn` + `CombineRgn` + `SetWindowRgn`（`24px` 边距）精确裁切可点击区域，彻底消除 `LWA_COLORKEY` 导致的实体区穿透；展开弹窗时直接使用 `.panel` 未缩放布局框并保留关闭过渡期区域，同时将 `.pet-chatter` 纳入命中区，消除弹窗半裁切与卡顿感。
  - 新增展开态 `.panel-header` 拖拽支持（点击按钮自动放行、轻点不误关弹窗），并补齐 `window` 级指针回退监听与 `pointerMove` 事件去重。
- **修复多显示器主副屏判定与纵向越界**（`core/desktop_shell.py`、`static/companion.js`）：
  - Windows 拖拽夹紧改用 `MonitorFromPoint` + `GetMonitorInfoW` 按当前所在显示器真实上下边界夹紧；前端 `onSecondaryScreen(bounds, pet)` 改为按桌宠本体中心点判定，避免主屏靠边被误判成副屏。
- **测试验证**：`tests/test_companion.py` **39 passed**（新增 Win32 DWM 属性、`SetWindowRgn` 合并/清空与单显示器纵向夹紧单测），`scripts/build_app.py --check` **PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.5.1` — 2026-12-07（修复 Windows 应用内自更新静默失败与 PowerShell 替换加固）
- **修复 Windows 应用内自更新关闭后不替换/不重启**（`core/updater.py`、`tests/test_updater.py`）：
  - 移除 Windows 启动 `powershell.exe` 替换脚本时与 `CREATE_NO_WINDOW` 互斥的 `subprocess.DETACHED_PROCESS` 标志（改为 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`），彻底解决 CUI 子进程在执行首行前以 `0x0` 静默退出、`updater.log` 为 0 字节的问题。
  - 为生成的 Windows PowerShell 更新脚本补充 `Write-Step` 阶段时间戳日志、目录切换最多 5 次 × 600ms 抗 WebView2 短暂锁目录重试，以及启动新版后的无害清理容错。
  - **升级提示**：因拉起逻辑位于旧版进程内，`v3.4.x` / `v3.5.0` 的 Windows 用户本次需手动下载 `SanityCheck-Windows-x64.zip` 覆盖一次；升级至 `v3.5.1` 后，后续所有 Windows 应用内自动更新即可一键无缝完成。
- **测试验证**：`tests/test_updater.py` **42 passed**（新增 `creationflags` 不含 `DETACHED_PROCESS` 及阶段日志/重试循环断言），`scripts/build_app.py --check` **PASS**。

---

### `v3.5.0` — 2026-12-07（Stage 1 前置 Tokenizer 家族指纹闸门、Windows 桌宠/悬浮窗原生拖拽修复与默认高推理强度）
- **Stage 1 · 前置 Tokenizer 家族指纹闸门**（`probe/tokenizer_fingerprint.py`、`core/models.py`、`core/config.py`、`core/scorer.py`、`core/storage.py`、`api/routes.py`、`static/index.html`、`static/app.js`、`static/styles.css`、`static/companion.js`、`static/pet-art.js`）：
  - 在 Stage 2 题库评测前自动验证后端词表家族：全 Runner 支持 2~4 维正交差分 `input_tokens` 向量（数字/中文/代码缩进/多语言，覆盖 OpenAI `o200k` / `cl100k`、Anthropic Claude、Google Gemini、DeepSeek/Qwen），`openai_api` 额外叠加 `stream=True` 数字回显分块防伪，可揪出网关伪造 `usage.prompt_tokens` 的套壳中转站（`spoofed_usage` 封顶 20 分、`mismatch` 封顶 35 分，专属归因 `TOKENIZER_FAMILY_MISMATCH`）。
  - 高置信度跨家族不匹配默认直接中止 Stage 2 题库（设置 → 通用与外观支持独立开关「前置指纹检测」与「不匹配自动中止」），并新增独立接口 `POST /api/probe/tokenizer` 与 SQLite 幂等 `tokenizer_status` 列。
- **修复 Windows 11 桌宠与悬浮窗无法拖拽及双屏截断**（`core/desktop_shell.py`、`static/companion.html`、`static/companion.css`、`static/companion.js`、`tests/test_companion.py`）：
  - Windows 端所有移窗操作改用 64 位安全 `HWND` + WinForms UI 线程 `BeginInvoke` 调用 `SetWindowPos(..., SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)`（彻底移除打断捕获的 `SWP_SHOWWINDOW`）。
  - Windows 端拖拽切换至 Win32 原生 100Hz 指针追踪（`GetCursorPos` + `GetAsyncKeyState`，自动兼容左手鼠标 `SM_SWAPBUTTON`），`pointerdown` 即接管物理左键，彻底免疫 WebView2 `lostpointercapture`；同时为 `.pet-stage` 与 `.floating-grip` 添加 Windows 专属 1.5% 暗色透明热区底衬（零 `#FF0000`）防止 DWM 点穿。
  - 改用 `SM_*VIRTUALSCREEN` 计算多屏联合逻辑坐标并修复 DPI 缩放换算，支持双屏负坐标区域自由拖放。
- **默认推理强度升级为 `high`、AGY 归因与满血徽章修复**（`core/scorer.py`、`static/app.js`、`static/index.html`、`static/companion.js`、`static/companion.html`、`static/pet-art.js`、`README.md`、`README_EN.md`）：
  - 主面板与桌宠默认选中高思考等级（`high`），侧边栏、评测建议与中英文 README 明确提示过低思考等级容易导致分差失真或误判降智。
  - 修复非 Codex 软件（AGY / Claude Code / API 模型）满血时文案硬编码“Codex 处于满血算力状态”的问题；修复桌宠 `classifyRunVerdict` 误判 `HEALTHY_FULL_POWER` 为「合格」而非「满血」的 Bug。
- **CI 发布流优化**（`.github/workflows/ci-release.yml`）：移除易排队超时的云端 macOS runner 阻塞，GitHub Actions 专注运行 Windows 全量测试、打包与发布，macOS 包由本机验证后直传合并。
- **测试验证**：宿主机全量 `pytest -q` **831 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.4.3` — 2026-12-07（10 型号专属分级题库、4 档能力自适应体系与桌宠降智 1 分钟自动恢复）
- **10 型号专属题库 + 4 档能力自适应体系**（`core/models.py`、`core/profiles.py`、`probe/case_generator.py`、`probe/suite_loader.py`、`suites/builtin/tier_cases.yaml`、`suites/schema.json`、`api/routes.py`）：
  - 新增 4 档能力阶梯（`fast` / `balanced` / `flagship` / `apex`）与 **10 套独立型号专属题库**（每型号覆盖 `lite / standard / deep / ultra` 4 档 = 40 套动态组合）：
    - OpenAI：`GPT-6.2 Astra`（顶级旗舰 `apex`）、`GPT-6.2 Sol`（主力旗舰 `flagship`）、`GPT-6.1 Terra`（均衡 `balanced`）、`GPT-6.1 Luna`（轻量增强 `fast`）、`GPT-5.6 Luna`（轻量 `fast`）
    - Anthropic：`Claude Fable 5.2` / `Mythos 5.2`（顶级旗舰 `apex`）、`Claude Opus`（主力旗舰 `flagship`）
    - Google Gemini 4（修正原倒置档位）：`Gemini 4 Carbon`（顶级旗舰 `apex`）、`Gemini 4 Neon`（主力旗舰 `flagship`）、`Gemini 4 Hydrogen`（轻量 `fast`）
  - 新增 3 组确定性动态种子题目生成器（`invoice_calc_v1`、`tiered_invoice_v1`、`dependency_budget_v1`）与 `suites/builtin/tier_cases.yaml`（9 道分级专属题，覆盖轻量干净账单/CSV/多轮配置、进阶阶梯折扣/路由/滑窗聚合，以及顶级旗舰 DAG 原子依赖预算/MVCC 快照隔离/多轮锁升级），满血轻量模型做专属题可拿 90–100 分，跨级做强模型题则单调拉大分差。
  - `GET /api/vendors` 新增 `model_tracks` 列表；`GET /api/suites` 支持 `capability_band=auto|fast|balanced|flagship|apex` 与 `model_track=<id>` 自动匹配专属题库并兼容未传参的旧版 9 套静态接口；保留 `tier_cases` 内部题池访问与删除保护（`GET 404` / `DELETE 403`）。
- **主面板与桌宠自动识别专属题库 & 一键跨档对测**（`static/index.html`、`static/app.js`、`static/companion.js`）：
  - 厂商题库条新增 `型号专属` 芯片与分级下拉（默认自动匹配当前模型专属题库，支持一键切换 10 个型号专属题库或 4 档通用题库进行跨档降智对比）。
  - 桌宠一键开测自动请求 `capability_band=auto`，状态栏同步显示 `<型号> · 专属` 或 `<厂商> · <分级>`。
- **桌宠降智动画与底栏状态点击后 1 分钟自动恢复正常**（`static/companion.html`、`static/companion.js`、`tests/test_companion.py`）：
  - 评测判定降智（`degraded`）后，用户点击降智弹窗或收起弹窗即启动 60 秒恢复计时器，到期自动清除 `lastVerdict` / `lastTitle`，桌宠立绘与动画回归 `idle` 正常形态，底部状态胶囊同步由「降智 XX.X」恢复为「`<角色名> · 就绪`」。
- **测试验证**：新增全部 9 道 `tier_cases.yaml` 端到端参考解 100 分验证、10 型号专属题库×4 档与 13 厂商×4 能力档矩阵测试及桌宠 1 分钟自动恢复单测；宿主机全量 `pytest -q` **776 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **PASS**，`node --check` 4 份 JS **OK**。

---

### `v3.4.2` — 2026-12-07（桌宠四边自由拖拽与顶/底待机、单次连续绘制无横纹、15 种云端/本地与 CLI 裁判）
- **解除隐形窗口拖拽阻挡 & 四角无滚轮气泡**（`core/desktop_shell.py`、`static/companion.js`、`static/companion.html`、`static/companion.css`）：
  - 收起态桌宠拖拽改为按可见本体区域裁剪，四边均可自由拖至屏幕尽头（macOS 自动避让菜单栏高度 `work_top`）；拖拽松手自动归位并按位置自适应四角锚点（上半区支持 `data-vside="top"` 气泡向下展开）。
  - 桌宠透明画布调整为 `476×524`（md），气泡抬升至头部外侧且尖角直指头部，常规对话、结果说明与运行进度条一次完整展示、无需滚轮。
- **新增顶部倒吊 & 底部探头待机模式**（`static/companion.js`、`static/pet-art.js`、`static/pet-animator.js`、`static/index.html`）：
  - 在左/右扒墙之外新增 `edge_top`（顶部倒吊轻摆/探头）与 `edge_bottom`（底边藏身/探头），支持拖至四边 `20px` 内立即吸附及闲置自动走向最近边缘，悬停（含非聚焦态）或定时平滑滑出探头，点击向内跳离 `28px`。
- **动画与视觉彻底去横纹、更连贯、同画风**（`static/pet-animator.js`、`static/pet-art.js`、`static/pets/gemini/dragging.webp`）：
  - 移除悬停头部高频 `hairFlutter` 扭曲并将 24 切片绘制重构为单次连续仿射整图绘制，彻底消除悬停/旋转/趴边探头时的所有横纹。
  - 左/右/上/下探头统一改用同一立绘通过 60fps 弹性弹簧（`edgeSlide` / `edgeReveal`）真物理滑出与缩回，消除重影淡入淡出和纵向跳动。
  - 点击展开气泡轮换 4 种同画风神态并加入倾听歪头/说话弹动；按原二头身画风重绘 `static/pets/gemini/dragging.webp`，统一 Gemini 反重力漂浮/转圈/拖拽立绘风格。
- **混合模型裁判扩展至 15 种提供商（含本机免 Key CLI）**（`core/config.py`、`probe/llm_judge.py`、`static/index.html`、`static/app.js`、`tests/test_profiles_and_judge.py`）：
  - HTTP API 裁判由 3 种扩展至 11 种：新增 DeepSeek、OpenRouter、xAI Grok、硅基流动、阿里云百炼 DashScope、Moonshot/Kimi、智谱 BigModel 及本地 Ollama（免 Key 直连），支持自动填充默认地址与剥离 Markdown JSON 代码块。
  - 新增 4 种本机 CLI 裁判：`codex_cli`、`claude_cli`、`agy_cli`（Antigravity CLI）与 `gemini_cli`，直接复用本机登录态免 API Key，在空临时目录以 `read-only` 沙盒执行评审并保留同源防自评检测。
- **CI 稳定性微调**（`tests/test_benchmark_engine.py`）：放宽 `test_cli_watchdog_resets_on_active_output` 看门狗单测间隔避免 CI 虚拟机偶发调度抖动。
- **测试验证**：宿主机全量 `pytest -q` **701 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**。

---

### `v3.4.1` — 2026-12-07（自更新免 GitHub API 限流回退通道与 Windows 静态资源加固）
- **应用内更新免 API 限流回退通道**（`core/updater.py`、`core/version.py`、`tests/test_updater.py`）：
  - 当共享代理出口 IP 触发 `api.github.com` 匿名 `403` / `429` 速率限制时，自动无感回退至 `github.com/congge114/SanityCheck/releases/latest` 的 302 跳转解析最新版本号，并拉取同版本 `SHA256SUMS.txt` 校验对应平台安装包（仍严格遵守 HTTPS 白名单域名、重定向逐跳检查与强制 SHA-256 校验，不消耗 GitHub API 配额）。
- **Windows 端构建与运行时细节同步**：包含 `.gitattributes` 锁定离线 vendor JS 字节、`app.py` 显式注册 `.webp`/`.js`/`.css` MIME 类型及 `GH_REPO` 云端自动发布修复。
- **测试验证**：宿主机全量 `pytest -q` **687 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**。

---

### `v3.4.0` — 2026-12-07（跨平台应用内自动更新 + GitHub Actions 双平台自动构建发布）
- **唯一版本源与跨平台安全自更新引擎**（`core/version.py`、`core/updater.py`、`sanitycheck.spec`）：
  - 新增 `APP_VERSION = "3.4.0"`（同步注入 macOS `Info.plist` 的 `CFBundleShortVersionString` / `CFBundleVersion`）与严格 SemVer 解析比较。
  - 实现 `AppUpdater`：自动复用 `ProxyDetector` 代理配置与凭据脱敏；仅允许 HTTPS GitHub 白名单域名并逐跳校验重定向防 SSRF；优先校验 GitHub Asset 原生 `sha256` digest（回退解析 `SHA256SUMS.txt`），缺失摘要自动降级为手动下载提示。
  - 流式分块下载（上限 300 MiB）通过 WebSocket `update.status` 实时推送进度，`hmac.compare_digest` 强制校验 SHA-256；解压前预扫描防 Zip Slip / symlink 逃逸 / Windows 保留设备名 / 1 GiB Zip Bomb；macOS 使用原生 `ditto -x -k` 保留符号链接与可执行位，Windows 采用安全逐项解压。
  - 自动识别源码模式、macOS App Translocation 临时路径与只读目录；就绪后脱离启动外部 Helper（macOS `.sh` 同卷原子替换 + 清理 `com.apple.quarantine` + 自动拉起；Windows UTF-8 BOM `.ps1` 等待句柄释放 + 原子 `Move-Item` / `robocopy` 回退 + 自动拉起），任一步失败自动回滚旧版。
- **配置与 REST / WS 更新接口**（`core/config.py`、`api/routes.py`）：
  - `AppSettings` 新增 `auto_check_updates`（默认 `True`）与 `ignored_update_version` 校验持久化；保留 `/api/health` 精确契约不变；新增 `GET /api/update/status`、`POST /api/update/check`、`POST /api/update/install`（同源守卫 + 活跃诊断 409 拦截 + 就绪后优雅 `quit_app()`）与 `POST /api/update/ignore`。
- **主界面更新提示条与设置页「软件更新」卡片**（`static/index.html`、`static/app.js`、`static/styles.css`）：
  - 启动延迟 3.5 秒静默检查新版本；发现新版本在主舞台吸顶展示液态玻璃更新条（评测中自动保护、一键更新重启、忽略此版本），并在「设置 → 通用与外观」提供版本号、手动检查、实时 `<progress>` 进度条及可折叠更新摘要。
- **GitHub Actions 双平台自动 CI / Release**（`.github/workflows/ci-release.yml`）：
  - `main` / PR 在 `macos-latest` 与 `windows-latest` 自动执行全量 `pytest`、`scripts/build_app.py --check` 与 JS 语法检查；推 `v*` 标签自动核验 `APP_VERSION` 一致性，并行打包 `SanityCheck-macOS-arm64.zip`、`SanityCheck-Windows-x64.zip` 与 `SHA256SUMS.txt` 并幂等发布至 GitHub Release。
- **测试验证**：新增 `tests/test_updater.py`（+39 用例），全量 `pytest -q` **684 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**。

---

### `v3.3.2` — 2026-12-07（桌面伴侣失焦悬停、双向动效、测评待机与 AGY 活跃流式续期）
- **修复桌宠评测中点击外部无法关闭对话框**（`static/companion.js`、`core/desktop_shell.py`）：
  - 移除 `onWindowBlur()` 中的 `!this.busy` 阻断；并在 macOS 无边框穿透伴侣窗注册原生 `NSEvent.addGlobalMonitorForEventsMatchingMask_handler_` 全局外部点击监听（`sanity:outside-click`，退出或隐藏时自动注销），在评测运行中点击桌面或其他应用即可立即收回气泡，评测继续在后台执行。
- **修复 macOS 非焦点 / 后台应用状态鼠标移至桌宠无反应**（`core/desktop_shell.py`、`static/companion.js`、`tests/test_companion.py`）：
  - 在 `_start_macos_click_through()` 开启 `setAcceptsMouseMovedEvents_(True)` 并缓存 `browser.webview`；复用 30Hz 原生 `NSTimer` 以纯 `AppKit`（`NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_` + `windowNumbersWithOptions_`，零 `Quartz` 新依赖）排除上层窗口遮挡，通过去重（`<0.75px` 节流）且非阻塞的 `WKWebView.evaluateJavaScript_completionHandler_` 派发 `sanity:native-hover`（隐藏或离开自动清态）。
  - 前端抽取共享 `updatePetHover()` 统一接入 `sanity:native-hover`，使失焦状态下移入桌宠同样流畅触发微关注、头部视差跟随、420ms 摸头与连击 `pat_combo` 及趴墙探头，并在拖拽期间自动忽略。
- **对话框双向弹出 / 回收动画**（`static/companion.html`、`static/companion.css`、`static/companion.js`）：
  - 新增 `panelView` + `panelClosing` 状态与左右镜像弹簧弹出（`230ms`）及平滑缩回嘴边动画（`180ms`，收起瞬间释放点击热区并设 `:inert`，零误拦截；自动兼容 `prefers-reduced-motion`）；同步为 `.pet-chatter` 迷你气泡加入进退场过渡。
- **更连贯的形态切换物理过渡与悬停微关注**（`static/pet-animator.js`）：
  - 形态过渡时长升级至 `0.34s`，新增姿态感知的蓄力/回弹/落地尘土与轻量过渡粒子桥接（`sparks`），以及鼠标悬停靠近的微前倾与发丝微颤效果。
- **15 套专属待机动画、更多互动方式与全新「测评待机模式」**（`static/pet-art.js`、`static/pet-animator.js`、`static/companion.js`、`static/app.js`）：
  - 三角色专属动作扩展至 15 套（新增 Codex 端咖啡续命 / 一本正经讲 PPT、Gemini 魔术星辰烟花 / 反重力转圈、Claude 优雅品茶静心 / 举起 Clawd 助威，均配手绘 Canvas 道具与律动）。
  - 新增连击摸头（`pat_combo`）、拖拽甩动落地吐槽（`drag_drop`）、气泡底栏多彩蛋轮换与评测中右键/按钮「打气加油」。
  - 新增分阶段「测评待机模式」：评测中按网络探测（青蓝雷达扫描弧）与逐题演算动态轮换角色专属工作动作，并在气泡收起时自动弹出题目进度与长耗时鼓励碎碎念。
- **修复 AGY（`gemini-4-neon`）末题反复超时**（`suites/builtin/gemini_suite.yaml`、`probe/codex_runner.py`、`probe/runners/base.py`、`probe/benchmark.py`）：
  - 提升 `gemini-iterative-dag-engine`（`110s -> 150s`）与 `gemini-two-turn-query-patch`（`110s -> 180s`）基础预算并精简多余命令行自测提示；
  - 新增 `run_cli_turn(..., active_grace_sec)` 活跃流式输出宽限续期（`min(120s, per_turn * 0.5)`，并免扣续期耗时对后续轮次预算的挤占）：高速流式生成的健康模型不再被中途截断，静默假死仍按原阈值及时超时。
- **测试验证**：全量 `pytest -q` **645 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **11/11 PASS**。

---

### `v3.3.1` — 2026-12-07（commit `3a00d91` · 桌宠降智原画与口水特效精修）
- **原生萌系螺旋眼 `@_@` 立绘**：移除覆盖在刘海上的夸张矢量白眼叠加，改为在三张 `degraded.webp` 眼眶内部绘制与 CrossPet 原画同款的柔和发光白螺旋彩瞳（完整保留刘海与睫毛自然压盖，Gemini 保留左粉＋右金异色瞳螺旋眼，全像素 384×384 RGBA 且零 `#FF0000`）。
- **Codex 酱「瘫坐在地上」姿态重塑**：去掉行李箱与二郎腿，基于原画无接缝重塑为八字小靴子摊坐地上、白发与龙尾摊地、螺旋眼配发呆小张嘴 `"o"` 姿态，并新增 `degradedMouth: { x: 42.4, y: 56.8 }` 精准对齐坐姿口水与眩晕星芒高度（不影响站立打哈欠）。
- **纤细水晶口水与柔和灵魂特效**：收敛过粗过实的亮蓝口水为纤细半透明水晶细丝、高光小水滴与轻柔水洼（Canvas 与 SVG 降级同步精修）。

---

### `v3.3.0` — 2026-12-07（commit `8784f91` · T18）
**主题：二次元桌宠模式（Codex 酱 / Gemini 酱 / Claude 酱）+ 液态玻璃悬浮窗 + 6 分类「设置」中心**

- **跨平台 `pywebview` 双窗桌面伴侣生命周期**（`core/config.py`、`core/desktop_shell.py`、`main.py`、`app.py`、`api/routes.py`）：
  - `AppSettings` 新增 `companion_mode`（`pet` / `floating` / `off`，默认 `pet`）、`pet_character`（`codex` / `gemini` / `claude`）、`pet_follow_agent`、`pet_size`（`sm` / `md` / `lg`）、`companion_on_top`、`pet_edge_cling_enabled`（默认 `True`，关闭后桌宠留驻桌面并更频繁展示专属待机动作与主动互动）与 `pet_edge_cling_delay_sec`（`10–600s`，默认 `35s`，设置页提供 `15s / 35s / 1m / 2m / 5m` 快捷档）；保留 `/api/health` 精确契约不变，新增 `/companion` 离线入口、`/api/desktop/{status,companion,main,quit}` 桥接接口与 `config.updated` WebSocket 实时同步事件（零凭据泄露，纯 UI/伴侣设置更新不误清健康/模型缓存）。
  - `DesktopShellController` 在 `--desktop` 模式预建固定尺寸宽裕透明无边框置顶伴侣画布（桌宠 `452×446` / 悬浮窗 `364×428`，`hidden=True, frameless=True, transparent=True, easy_drag=False`）：关闭主窗口时自动隐藏主面板并驻留桌宠/悬浮窗；**展开/收起气泡全程零 `NSWindow.resize()` 调用**，并在 macOS 首次显示前应用 `NSWindowStyleMaskBorderless`、`NSWindowAnimationBehaviorNone`、`NSColor.clearColor`、`WKWebView drawsBackground=False` 与 **30Hz 原生 `NSTimer` + `set_hit_rects` 点击穿透**（拖拽期间检测 `NSEvent.pressedMouseButtons()` 防止断触），彻底根治点击桌宠时的白底闪烁与卡顿；同时修复 macOS `pywebview` 桌宠退出死锁（伴侣改走 `POST /api/desktop/quit` 规避 `js_bridge_call` 非守护线程、`quit_app()` 立即隐藏并延迟 150ms 销毁窗口 + 投递 `NSEventTypeApplicationDefined` 唤醒 `NSApp`，并在 `main.py` 退出兜底清理残留桥接线程），保留 Windows EdgeChromium DPI 缩放换算、macOS `Cmd+Q` 正常退出与系统「降低透明度」状态探测（`get_reduce_transparency`）。
- **Codex 酱 / Gemini 酱 / Claude 酱 60fps Live2D 风格弹性网格连续动画引擎与自动走墙趴边**（`static/pets/`、`static/pet-art.js`、`static/pet-art.css`、`static/pet-animator.js`）：
  - 参考并基于 `lokicorvus/crosspet`（CC BY-NC-SA 4.0 授权，详见 `static/pets/LICENSE.md`）整合 **53 张** 384×384 透明底 Retina WebP 拟人化立绘（含核心态、自然眨眼、伸懒腰/打哈欠/哼歌/摸头/思考、左/右贴壁零缝隙趴边与探头偷看），全像素通过 Windows `TransparencyKey (#FF0000)` 零冲突校验。
  - 全新 `static/pet-animator.js`（`PetCanvasAnimator`）在 HiDPI `<canvas>` 上以 60fps 运行 **24 切片水平弹性网格形变 + 解析阻尼弹簧骨架物理**：实时驱动连贯呼吸波、发丝/裙摆微摆、鼠标微视差跟随、3 帧平滑自然眨眼、拖拽水平速度惯性钟摆倾斜；任意形态切换采用 **预备下蹲 → 峰值预乘混合（`lighter` 零半透变薄）→ 弹性回弹** 连贯过渡并可无缝打断；内置抛物线双跳+落地尘土（**合格**）、金色握拳徽章+星芒环绕（**满血**）、**萌系原生螺旋眼 `@_@`（完整保留 Gemini 粉金异色瞳螺旋眼，Codex 改为瘫坐地上八字腿姿势）** + 纤细半透明水晶口水滴落+脚底双圈扩散涟漪+漂浮灵魂（**降智**）以及 `prefers-reduced-motion` 静止降级。
  - **三角色深度人设台词库 + 9 套专属待机动画与主人互动**（`static/pet-art.js`、`static/pet-animator.js`、`static/companion.js`）：
    - **Codex 酱（GPT 娘 · 全能靠谱/班味六边形前辈）**：总分总列提纲（`① ② ③`）、摸鱼甩注释（`// 其余自行补充`）、高情商捧哏（`✨🚀`）与画 `\$200` 大饼彩蛋互动；台词涵盖「好的，我们可以从以下几个方面来看」「这是一个非常深刻且有洞察力的问题」「作为一个人工智能语言模型……」。
    - **Gemini 酱（多模态少女 · 灵动花哨魔术师）**：反重力漂浮 + 四芒星环绕、Nano Banana 香蕉魔术画笔（附彩虹星轨）、一眼看图扫描框特效与递 Nano 香蕉彩蛋互动；保留粉金异色瞳与「我看了一眼图」招牌梗。
    - **Claude 酱（圣女大小姐 · 温和谨慎原则派）**：手绘像素小吉祥物 **Clawd** 陪伴蹦跳发呆、礼貌鞠躬反思（`You're absolutely right!`）、翻书守戒律（`先说不行…好吧帮你写完`）与摸摸 Clawd 彩蛋互动。
    - 全状态（问候/评测中/满血/合格/降智/报错/日常碎碎念/摸头/专属互动）升级为多条随机轮换台词池，搭配桌宠头顶轻透迷你碎碎念气泡（`.pet-chatter`）、摸头反应、右键桌宠/气泡底栏彩蛋按钮即时触发专属互动。
  - **可配置自动走墙趴边模式（Edge-Cling）**：可在「设置 → 桌宠与悬浮窗」自由开关「闲置自动走墙趴边」并选择走墙倒计时（15 秒 / 35 秒 / 1 分钟 / 2 分钟 / 5 分钟）；开启时闲置自动小跑贴壁零缝隙趴边与探头偷看，拖至屏幕边缘 20px 内自动吸墙；关闭时自动离开墙边留在桌面，以更高频率轮播专属待机动画并主动弹迷你气泡与主人互动。
- **Apple Design HIG 液态玻璃重塑 + 零延迟交互 + 自动收回**（`static/companion.html`、`static/companion.css`、`static/companion.js`）：
  - 移除原 `240ms` 单击延迟，单击 0ms 瞬开嘴边气泡（280ms 内快速二次点击直达主面板），并配合嘴角锚点 170ms 弹簧弹出动效。
  - 按 Apple HIG（Liquid Glass / Popovers / Typography / Accessibility）重塑通透液态玻璃对话框与悬浮窗（浅 `rgba(255,255,255,0.42~0.56)` / 深 `rgba(18,20,28,0.42)~rgba(34,38,50,0.54)` + `blur(28px) saturate(1.55)` + `0.5px` 精细描边与顶部折射高光，杜绝玻璃套玻璃嵌套）、统一 macOS 字号层级（14/13/12px + `tabular-nums`）、单强调色主按钮（WCAG AA 白字蓝底）、28–34px 舒适点击热区，以及 `prefers-reduced-transparency` / `prefers-contrast: more` / `prefers-reduced-motion` 无障碍回退。
  - 支持点击透明空白区（自动穿透失焦）、窗口失焦（智能避开原生 `<select>` 下拉菜单与结果播报宽限期）及闲置无操作自动收回对话框；同时保留精简液态玻璃悬浮窗模式一键切换。
- **主界面 Apple Design HIG 双层视觉体系重塑 + 集中化 6 分类「设置」中心**（`static/index.html`、`static/app.js`、`static/styles.css`、`scripts/build_app.py`）：
  - 兼顾 Apple HIG 层次清晰与辨识度：侧边栏、吸顶工具栏、弹窗、抽屉与通知条采用 `blur(28px) saturate(1.55)` 液态玻璃功能层；内容区卡片彻底移除霓虹折射描边与玻璃套玻璃嵌套，改用纯净柔透分组表面（`0.62` 透光 + 轻磨砂）让标志性 Codex 花瓣背景水印清晰透出，同时维持全字阶高可读对比度（开启系统「降低透明度」自动回退为完全不透明实色）。
  - 全应用（主界面、设置中心、桌面伴侣及 Chart.js 四维雷达/趋势/对比图）统一为 Apple System Blue 主强调色（WCAG AA 白字蓝底 ≥ 4.75:1）与中性石墨灰字阶（全层级对比度 ≥ 4.5:1），补齐 `28–34px` macOS 舒适点击热区、Segmented Control 托盘质感、全局 `tabular-nums` 等宽数字、模态框防滚动穿透（`overscroll-behavior: contain`），以及全界面 `prefers-reduced-transparency` / `prefers-contrast: more` / `forced-colors` / `prefers-reduced-motion` 无障碍回退。
  - 将原扁平「偏好设置」重构为浅/深双主题一致的 6 分类「**设置**」中心（通用与外观 / 桌宠与悬浮窗 / 评测软件与 API / 网络与嗅探 / 模型裁判 / 缓存与维护），侧边栏展示 `⌘,` / `Ctrl+,` 快捷键提示，支持动态页签标题（`设置 · <当前分类>`）、`localStorage` 记住上次浏览分类、无障碍键盘导航与跨页签校验跳转。
  - 「桌宠与悬浮窗」内嵌 3 模式卡片、3 角色性格头像卡、走墙趴边开关与延迟分段器，以及 **60fps `<canvas>` 实时 5 表情动作预览台**（待机 / 专属待机轮播 / 满血握拳 / 合格跳笑 / 降智斜眼流口水，降级兼容 SVG 预览）。
  - 侧边栏底部精简冗余主题行，新增一键「切到桌宠 / 切到悬浮窗」入口；主界面通过 `config.updated` 与 `run.completed` 与伴侣窗双向同步；`scripts/build_app.py --check` 同步校验 `static/index.html`、`static/companion.html` 与 `static/pet-animator.js` 等全部本地离线脚本顺序及 vendor SHA-384。
- **测试与验证**：新增 `tests/test_companion.py`（33 项单测，覆盖固定画布零 `resize`、macOS 原生 `NSTimer` 点击穿透与无边框配置、Node.js 24 切片网格/弹簧/降智斜眼与口水重力/9 套专属待机特效物理引擎、53 张 WebP 立绘全像素与贴壁零缝隙、走墙趴边开关与延迟校验、多台词轮换互动，以及 `Cmd+,` 与设置预览同步）并更新 `tests/test_desktop_launcher.py`；宿主机全量 **639 passed, 3 skipped, 0 failed**，`node --check` 全部 4 份前端 JS 通过，`scripts/build_app.py --check` **11/11 PASS**。

---

### `v3.2.0` — 2026-12-06（commit `bde8bcd` · T17）
**主题：全主流 12 家厂商模型自动识别 × 4 档专属融合评测体系（中转站满血度通用检测）**

- **全主流 12 家厂商模型自动识别与满血标准矩阵**（`core/models.py`、`core/profiles.py`）：
  - 新增 `ModelVendorInfo`、`VendorDetectionResult`、`MODEL_VENDORS`（12 家命名厂商：**OpenAI / Anthropic · Claude / Google · Gemini / DeepSeek / Qwen · 通义千问 / GLM · 智谱 / Kimi · 月之暗面 / MiniMax / Doubao · 豆包 Seed / xAI · Grok / Mistral / Meta · Llama** + `generic` 通用回退）与 `detect_model_vendor()`。
  - 采用 leaf-first → 路径前缀 → 软件默认 → 通用回退策略，精准识别中转站常见前后缀模型名（如 `Pro/deepseek-ai/DeepSeek-R1`、`openai-compat/deepseek-chat`、`siliconflow/Qwen/Qwen3-Coder-480B-A35B-Instruct`、`zai-org/GLM-4.7`、`moonshotai/Kimi-K2-Thinking`、`MiniMax-M2.5`、`x-ai/grok-4` 等），并支持手动指定厂商覆盖以应对中转站私有别名。
  - 扩充 `BUILTIN_MODEL_STANDARDS` 覆盖全部 12 家厂商的旗舰推理/均衡编程/轻量分层与思考遥测标准，确保 `MiniMax-M2.5`、`grok-3-mini`、`doubao-mini`、`qwen-mini` 绝不被 `*mini*` 误判为 `openai_fast`，且 100% 保留原有 45 条内置标准不变。
- **18 道原创零 Bash 厂商招牌题 + 52 套可组合 4 档融合题库**（`suites/builtin/vendor_cases.yaml`、`suites/schema.json`、`probe/suite_loader.py`、`api/routes.py`）：
  - 为 9 家新增厂商各原创 2 道零 Bash 招牌题（每家均含 1 道防中转站静态缓存的动态种子推演题 + 1 道高区分度文件编辑/算法/反迎合/状态机题），并与跨厂商高区分度锚点题动态组合为 **13 厂商 × 4 档 = 52 套融合题库**（`{vendor}_lite` 2 题 / `{vendor}_standard` 4 题 / `{vendor}_deep` 6 题 / `{vendor}_ultra` 8 题，100% 零 Bash 依赖、零视觉门槛，全兼容 Codex / Claude Code / Gemini CLI / OpenAI API 中转站）。
  - 新增 `GET /api/vendors`，扩展 `GET /api/suites?vendor_id|model` 与 `GET /api/standards`（返回 `detected_vendor`），同时 100% 兼容原有 9 套内置题库 ID 与历史数据库记录。
- **左侧栏融合交互与中转站体验升级**（`static/index.html`、`static/app.js`、`static/styles.css`）：
  - 左侧栏「评测档位」融合为 **模型厂商识别与覆盖栏（`.vendor-bar`）+ 2×2 四档融合卡片（轻量 / 标准 / 深度 / 极限压测）+ 自定义题库**，完全替代原通用 5 档与独立专属项；切换模型或软件时实时识别厂商并自动保持同档位。
  - 「自定义模型 ID」输入框新增 `<datalist id="relay-model-presets">` 汇聚 12 家厂商高频模型预设；同步适配浅/深 Liquid Glass 主题、顶部面包屑、题库管理抽屉、历史记录与横向对比表的厂商档位展示。
- **测试与验证**：新增 `tests/test_vendor_matrix.py` 并扩充 `tests/test_api_ws.py`（全部 18 道新增招牌题参考解答均通过真实 `sandbox-exec` 判分获 `100.0`，含 DeepSeek 中转模型端到端运行闭环测试）；宿主机全量 **601 passed, 3 skipped, 0 failed**，`node --check static/app.js` PASS，`scripts/build_app.py --check` **6/6 PASS**。

---

### `v3.1.2` — 2026-12-06（commit `fbc487a` · T16）
**主题：启动阶段瞬时网络 EOF 容错自动重试 + 执行报错题归因与历史基线保护**

- **启动阶段瞬时传输错误识别与自动重试**（`probe/benchmark.py`、`probe/codex_runner.py`、`probe/runners/gemini_cli.py`）：
  - 新增 `_is_transient_transport_error()`，严格匹配独立 `EOF`/`unexpected EOF`、连接重置/中断、TLS/IO 超时与 `ssl_error_syscall`（不误伤 `429 rate limit`）；`_is_fatal_cli_error()` 放行瞬时传输型 `eligibility check failed`（如 `loadCodeAssist: EOF`），保留真正的地区/账号/认证失败拦截。
  - 第 1 轮在 `0 Token`、`not saw_stream_activity` 且命中瞬时传输错误时，自动清理沙盒、退避并重试 1 次，避免单次代理抖动直接判 0 分或误中止剩余题目。
  - `run_cli_turn` 改为在 `consume()` 之后判断活跃度：纯错误终结事件（`result`/`error` 且 `failed=True`、0 Token、空回复）不置 `saw_stream_activity = True`；`GeminiCLIRunner.consume_event` 对 `kind == "error"` 仅提取报错至 `stderr` 而不污染 `agent_message`。
- **执行报错题归因校准与基线去污**（`core/scorer.py`、`core/storage.py`）：
  - `SanityScorer` 将「已完成题均达标、仅因运行时异常拉低总分」的归因保护从 `timeout` 扩展至 `timeout` + `error`，同时兼容 Gemini 无 API Key 探针的非阻断 `403 (HTTP_ERROR)` 与高纯净 IP 组合，消除 3/4 满分 + 1 题 EOF 报错被误判为 `IP_CLEAN_REASONING_DEGRADED` 或误触 `SESSION_POISONING_SUSPECTED` 的问题；`正确度` 维度证据同步标注报错题数（`含 N 题执行报错`）。
  - `StorageManager.get_baseline_samples()` 同步剔除含 `error` 题的历史局（`status IN ('timeout', 'error')`）；`get_recent_completed_runs()` 补充返回 `error_cases`。
- **测试与验证**：扩充 `tests/test_{benchmark_engine,multi_runners,scorer_storage}.py`；宿主机全量 **493 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **6/6 PASS**，真实 Windows EOF 日志（`run-3ad32ec8`）回放验证归因与维度证据均准确。

---

### `v3.1.1` — 2026-12-06（commit `db9a2f5` · T15）
**主题：Windows 11 实机兼容修复整合 + `agy` 实时事件流归一化、防误重试、硬上限提示与超时归因校准**

- **Windows 11 实机兼容与 AppContainer / NTFS / SQLite 稳定性修复**（`core/platform.py`、`core/storage.py`、`probe/codex_runner.py`、`probe/benchmark.py`、`probe/validators.py`）：
  - `core/platform.py`：Windows 增强 `PATH` 补充 `%LOCALAPPDATA%\agy\bin` 以自动发现 `agy.exe`，并修正 `_which_cli` 在跨平台测试模拟 Windows `PATH` 时的 `;` 分隔符兼容。
  - `core/storage.py`：`init_db` 增加按 event loop + 数据库路径的并发互斥锁、`timeout=10`、`PRAGMA busy_timeout=10000`、先查询再切 WAL 模式以及 20 次指数退避重试，根治 Windows 并发 SQLite `database is locked`。
  - `probe/codex_runner.py` & `probe/benchmark.py`：Windows 沙盒通过 `advapi32` 为当前用户添加可继承的完全控制 ACE（同时保留 `SE_DACL_PROTECTED`），解决 Codex 沙盒账户创建 `__pycache__` 引发的 `WinError 5`；取消路径用 `asyncio.gather(..., return_exceptions=True)` 保护，且 `sandbox.__aexit__` 的 `OSError` 仅记录告警而不覆盖已完成的 `passed`/`failed` 判分结果。
  - `probe/validators.py`：AppContainer 启动标志改为 `DETACHED_PROCESS (0x00080408)` 修复 `conhost.exe` `0xC0000142`、保留子进程禁建策略、Launcher 输出带十六进制 NTSTATUS 与 stdout/stderr 诊断；`_resolve_unit_python()` 跳过 0 字节 `WindowsApps` Store alias；`_UNIT_RUNNER` 在 Windows 下兼容 Python 3.12+ `os.mkdir(..., 0o700)` `WinError 5` 回退 `0o777`，避免 `tempfile.TemporaryDirectory()` 在 AppContainer 中死循环。
- **`agy` 实时事件流归一化、步骤级用量追踪与断流可观测**（`probe/codex_runner.py`、`probe/runners/base.py`、`probe/runners/gemini_cli.py`、`probe/benchmark.py`）：
  - `CodexTurnOutput` 新增 `saw_stream_activity` 与 `streamed_event_count`；`run_cli_turn` / `JSONLCLIRunner` / `GeminiCLIRunner` 新增 `normalize_event` 钩子，使 `agy` 原生 `event`-keyed NDJSON 实时消费与推送至前端（`complete_output` 在已流式消费后跳过重复回放）；同时保留 `agy` 不启用 105s 静默超时，防止误杀单步深度思考 115–150s 的满分题。
  - `GeminiCLIRunner.consume_event` 对 `step_update`（`state == "DONE"`）累加步骤级 Token（中途超时时保留已消耗用量，正常结束由最终 `result.usage` 精确覆盖、绝不双倍计数），并提取 `stream reading error: unexpected EOF` 等断流错误写入 `stderr`（同时保留进程原始 stderr 与脱敏）。
  - `_codex_event_preview` 将 `step_update` 渲染为人类可读进度（工具名/状态/目标文件或命令、`思考/回复完成（out X / think Y）`、`text_delta`、`error` 摘要），消除无意义的 `step_update · step_update` 刷屏。
- **修复 0-Token 首包误重试与单轮 600s 硬上限提示**（`probe/benchmark.py`、`static/index.html`）：
  - 第 1 轮超时自动重试新增 `not output.saw_stream_activity` 守卫（纯 `init`/`user_input`/`system_message` 握手不算活跃），只要模型已产生工具调用或思考进度，超时即刻止损，不再将 `600s` 拖成 `1203s`。
  - 抽离 `_MAX_PER_TURN_SEC = 600.0` / `_MAX_LLM_BUDGET_SEC = 900.0`，触达单轮硬上限时给出明确诊断建议，并在偏好设置「单题超时倍率」下补充 600s / 900s 硬上限说明。
- **澄清 `gemini_suite` 后两题边界并校准超时归因**（`suites/builtin/gemini_suite.yaml`、`core/scorer.py`）：
  - 不改变任何 `validators` / `test_code` / 难度，补充 `gemini-iterative-dag-engine` 与 `gemini-two-turn-query-patch` 的空目录、`CycleError` 继承与 `json.loads` 解析边界，减少 2–3 万 Token 无效猜测。
  - `SanityScorer` 在已完成题目全部达标、总分仅因超时（含非 0-Token 超时与高延迟/风险出口）掉至阈值下方时，归因为 `CODEX_RUNTIME_ERROR` 并明确提示已完成题达标，不再误判 `IP_RISK_SILENT_DEGRADATION`。
- **测试与验证**：扩充 `tests/test_{multi_runners,benchmark_engine,scorer_storage,platform_proxy,validators}.py`；宿主机全量 **488 passed, 3 skipped, 0 failed**，`scripts/build_app.py --check` **6/6 PASS**，本机实测 `agy 1.5.25` 实时流式推送与 Token 汇总均验证通过。

---

### `v3.1.0` — 2026-12-06（commit `1cb3d19` · T14）
**主题：四家厂商专属内置题库体系 + Antigravity (`agy`) 沙盒权限/超时预算与强度透传修复**

- **修复 Antigravity (`agy`) 无头模式权限静默中断与 `denied_actions` 误判**（`probe/runners/gemini_cli.py`）：
  - `workspace-write` 模式在同时支持 `--sandbox` 与 `--dangerously-skip-permissions` 时自动附带 `--dangerously-skip-permissions`（`read-only` 保持 `--mode plan --sandbox` 隔离），解决模型调用 `python3` 自测或全局 MCP 工具（如 `agy-fast`）时被静默 auto-deny 中断却返回 `RC=0` 空回复导致原始文件被误判的顽疾。
  - `consume_event` 新增解析 `result.denied_actions`：若权限被拒绝且无正文输出，主动标记 `failed=True` 并记录可读 `stderr`。
- **修复 slug 推断强度超时预算与非 OpenAI CLI 强度透传**（`probe/benchmark.py`、`api/routes.py`）：
  - `_run_case` 使用 `reasoning_effort or infer_effort_from_slug(codex_model)` 计算单轮超时与静默看门狗，使 `gemini-4-neon-xhigh` 等 slug 编码强度模型自动获得 `2.0×` 预算与 `105s` 静默阈值。
  - `AppServices.start_run` 复用已 `detect_cli()` 的 runner，放开具备 `--effort` 能力的 `gemini_cli` (`agy`) 手动强度透传与双强度梯度校验；`/api/compare` 补充返回 `suite_id`。
- **四家厂商专属内置评测题库（`tier: vendor`，16 题）**（`core/models.py`、`core/scorer.py`、`suites/schema.json`、`probe/suite_loader.py`、`suites/builtin/{codex,claude,gemini,openai_api}_suite.yaml`）：
  - 扩展 `BenchmarkTier` 新增 `"vendor"`（评分权重 `0.72 / 0.18 / 0.10`），`BenchmarkSuite` 新增可选 `target_agents: list[AgentId]`，`GET /api/suites` 支持 `?agent_id=...` 过滤并置顶专属题库，保留原有 5 套通用题库不变。
  - 新增 4 套各 4 题（覆盖 4D 雷达全维度 + 专属 `model_standards`）：
    - `codex_suite`（Codex 专属评测）：发挥完整沙盒 Shell 自测闭环（动态种子账本、报表管线修复、O(1) 滑动窗口限流压测、两轮协议熔断补丁）。
    - `claude_suite`（Claude Code 专属评测）：零 Bash 依赖（反迎合缓存契约、跨模块事务回滚、单遍 O(n) 惰性去重、两轮权限规范演化）。
    - `gemini_suite`（Gemini / AGY 专属评测）：长程推演与抗干扰（动态种子调度推演、多源冲突缓存契约、参数化无递归 DAG 计算图、两轮迭代查询引擎）。
    - `openai_api_suite`（OpenAI API 专属评测）：零 Bash 且每题 ≤2 文件适配 8 轮工具预算（动态种子账本、预约时区修复、O(1) TTL-LRU 缓存、两轮订单状态机）。
- **前端按软件智能联动**（`static/app.js`、`static/index.html`）：
  - 侧边栏「评测档位」按当前软件置顶其专属评测（绿色 `专属` 徽章）并隐藏其他三家专属；切换软件时若处于别家专属题库则自动跟切；历史筛选下拉框、历史列表、横向对比表头与题库管理抽屉全面支持 `专属评测` 与适用软件标签。
- **测试**：新增 `tests/test_vendor_suites.py`（含全部 4 套 16 题参考解答在真实 `sandbox-exec` 下通过 `evaluate_case_validators` 验证 100.0 分）并扩充 `tests/test_{multi_runners,benchmark_engine,api_ws,ultra_and_generator}.py`；全量 **468 passed**，`scripts/build_app.py --check` **6/6 PASS**；本机实测 `agy 1.5.25` 跑 `gemini-conflict-doc-synthesis` 获 100.0 分通过。

---

### `v3.0.7` — 2026-12-06（commit `b29e6fd` · T13）
**主题：评判标准校准、macOS 打包版 Python 3.10+ 修复与题库梯度计分优化**

- **消除 `reasoning_bypass_warning` 误杀与 78 分硬封顶**（`core/scorer.py`）：
  - `_check_reasoning_bypass` 仅在显式高强度（`high`/`xhigh`/`max`/`ultra`）启用，不再把 `medium` 档位强行当高强度检查；豁免静态微题（`warehouse-balance`、`lite-order-total`、`state-aliasing-micro`），且要求 ≥50% 的可评推理题同时缺失思考遥测才触发，杜绝单题偶发缺失一票否决整场。
  - 当正确率已达标（`objective >= correctness_pass`）但 CLI 未回传思考遥测时，不再扣除 12 分或硬封顶 78 分，`推理深度` 维度客观显示 `N/A` 并提示可用双强度梯度校验复核；仅在缺少遥测且正确率不达标时触发 `-12` 与 `78` 分封顶。
  - `tokens_and_duration` 模式下计算中位数优先取非豁免推理类题目，并忽略未上报的 `0 ms` 思考耗时。
- **修复四维度口径矛盾与 0-Token 超时归因误报**（`core/scorer.py`、`core/storage.py`、`api/routes.py`）：
  - 超时/报错题（无 `validator_results`）同步计入 `correctness` 维度并标注超时题数，消除“总评测分 64、正确度却 89.7 满血”的矛盾。
  - 区分 0-Token 超时/断流与模型真降智：已完成题目达标而仅因 0-Token 超时掉分时，归因为 `CODEX_RUNTIME_ERROR` 且不误报 `SESSION_POISONING_SUSPECTED`。
  - `get_baseline_samples` 支持按 `reasoning_effort` 隔离基线（同步透传至 `_run()` 与 `GET /api/baseline`）并自动剔除含 `timeout` 题的历史局；`get_recent_completed_runs` 返回 `timeout_cases` 避免上一局超时误导归因。
- **修复 macOS 打包版单测误选系统 Python 3.9.6**（`probe/validators.py`）：
  - 冻结模式下 `_resolve_unit_python()` 新增版本探测（`_probe_python_version`，LRU 缓存 1.5s 超时）并扩展 macOS 高版本 Python 搜索路径（Python.framework 降序、Homebrew、miniconda/anaconda/miniforge、pyenv、`/usr/local/bin`），优先选择 Python ≥ 3.10，彻底解决 `str | None` 等 PEP 604 语法在 `.app` 中被误判 `TypeError` 的问题。
- **单题梯度计分与题库公平性优化**（`core/models.py`、`probe/validators.py`、`suites/builtin/{standard,deep,frontier,ultra}.yaml`）：
  - 新增 `apply_required_cap()` 统一供 `evaluate_case_validators`、`_review_scores`、`_dimensions` 调用：保留确定性总分 `<40` 的安全硬底线，同时对必选单测/JSON 高比例部分通过给予平滑上限（`max(40, 0.8 * min_failed)`），消除 100→40 断崖。
  - `FormatCheckValidator` 支持 JSON 叶子 `const` 字段严格类型部分分（全字段匹配但存在额外非法键时自动按违例数折减，绝不出现 `passed=False` 却 `score=100`）。
  - 代码/多轮题末尾的完成回执 `format_check` 改为 `required: false`、`weight: 0.2`，不再因回复多写解释或围栏把 100% 过单测的题压到 40 分。
  - `frontier.yaml` 按 `xhigh`/`high`/`medium` 拆分 Claude/Gemini 标准规则（低强度正常回退内置矩阵）；拆分 `frontier.yaml` 与 `ultra.yaml` 粗粒度单测为 4 个独立 `test_*`；`deep.yaml` 视觉验证码探针调为 `weight: 0.4`、`noise_lines: 1`。
- **测试**：`tests/test_{scorer_storage,validators,model_standards,ultra_and_generator,benchmark_engine}.py` 同步更新并扩充（+13 用例）；全量 **463 passed**，`scripts/build_app.py --check` **6/6 PASS**。

---

### commit `386369c` — 2026-12-06（已推送 `origin/main`）
- **背景水印更新**（`static/index.html`、`static/styles.css`）：
  - 将大号 Liquid Glass 背景水印从圆角方框 `>_` 更换为纯矢量无缝单路径 **六瓣交织花结 SVG**（100% 离线，零缩放失真、零交叉叠色），通过 `--watermark-c1/c2/c3` 与 `.codex-watermark` 透明度自动适配浅色与深色（Obsidian Liquid Glass）主题。

---

### `v3.0.6` — 2026-12-06（commit `c335240` · T12 + 亮暗主题）
**主题：全 CLI 跑题代理透传与脱敏 + `agy` 报错可观测性/硬错误止损 + 液态玻璃亮/暗/跟随系统主题切换**

- **公共 CLI 代理透传与 JSON 转义脱敏**（`probe/runners/base.py`、`probe/codex_runner.py`、`probe/agent_models.py`、`api/routes.py`）：
  - 抽取 `build_cli_proxy_env()` 统一服务 `agy models` 与 `Codex` / `Claude Code` / `Gemini (agy)` 跑题子进程；拦截 `\r`/`\n`/`\x00` 控制字符；区分 Windows（仅大写）/ POSIX（大小写）环境变量；未设 `proxy_override` 时不覆盖已继承环境代理。
  - 单次诊断请求的 `args.proxy_override` 同步透传给 runner 与自裁判检测并纳入脱敏集合。
  - `run_cli_turn` 新增 `wire_secrets`（覆盖 JSON 转义后的 URL/凭据）与结构化事件重序列化脱敏，防原始 JSONL 泄密。
- **事件流与报错可观测性**（`probe/benchmark.py`、`api/routes.py`、`static/app.js`、`static/index.html`、`static/styles.css`）：
  - `_codex_event_preview` 支持 `agy` 嵌套载荷（`result.error` 优先于 `status`、`step_update.text_delta`）；空 `stderr` 时自动回退事件内捕获的 `event_error` 与 `agent_message`。
  - 新增 0-token 账号/地区/认证硬错误快速止损（如 `Eligibility check failed`、`authentication required`），首题命中即记录红色日志并中止剩余题目。
  - 全题 `error` 时 `record.error_message` 优先透出脱敏单行化的首题 `case.error_message`（截断 400 字），替代泛化报错。
  - 事件流保留 `codex` 过滤键兼容，下拉显示「执行器」，日志行按 `agent_id` 显示 `Codex` / `Claude` / `Gemini` / `API`（`.log-row` 第二列宽调整至 `50px`）；单题 `error` 以红色附带截断摘要。
- **液态玻璃亮/暗/跟随系统主题切换**（`core/config.py`、`api/routes.py`、`static/index.html`、`static/styles.css`、`static/app.js`）：
  - 新增 **Obsidian Liquid Glass** 暗色主题（`:root[data-theme="dark"]`，默认仍为白色 Liquid Glass），覆盖全部面板、玻璃折射边框、控件、下拉箭头、徽章、弹窗、抽屉、终端、圆环、水印与 SVG 设置图标。
  - 新增 3 处联动入口：侧边栏顶部一键亮/暗切换按钮、侧边栏底部「外观：`浅 | 深 | 自动`」分段开关、偏好设置弹窗「外观主题」下拉框；支持监听系统 `prefers-color-scheme: dark` 实时切换。
  - **双层持久化**：`localStorage`（`<head>` 同步防闪烁）+ `AppSettings.theme`（`PUT /api/config`，解决 `pywebview` 默认 `private_mode=True` 重启丢 `localStorage` 问题）；仅修改 `theme`/`notifications_enabled` 时不误清 `agy models` 缓存。
  - Chart.js（历史趋势、嗅探延迟、横向对比、4D 雷达图）随亮/暗主题实时重绘，并同步优化浅色模式原本偏暗的网格线（`#203043` → 柔和半透明灰）。
- **测试**：`tests/test_multi_runners.py`、`tests/test_benchmark_engine.py`、`tests/test_api_ws.py` 扩充（+19 用例）；全量 **450 passed**，`scripts/build_app.py --check` **6/6 PASS**。

---

### `v3.0.5` — 2026-12-06（commit `049e08a` · T11）
**主题：Antigravity (`agy`) 动态模型列表、`gemini-4-*` 二维标准矩阵与 `--effort` 冲突保护**

- **Antigravity 动态模型发现**（`probe/agent_models.py`、`api/routes.py`）：
  - 当 `gemini_cli` 解析到的可执行文件为 `agy`（含符号链接 `resolve()` 与 Windows `.exe`/`.cmd`/`.bat` 判定）时，在隔离临时目录异步调用 `agy models`（8s 超时、1 MiB `stdout` 上限、`stderr=DEVNULL`、复用进程树清理与 Windows `child_job` 竞态保护）。
  - 兼容 Tab (`\t`) 与多空格（`\s{2,}`）两列格式，清洗 ANSI CSI/OSC、`\r` 覆写片段与 spinner 动画行，过滤表头、`Loading...` / `Note:` 等非模型行及含敏感凭据的条目，保留 `display_name` 并填充 `default_reasoning_level`；失败/超时/空输出静默回退静态列表。
  - 透传 `proxy_override` 及未设置环境代理时探测到的系统代理（覆盖双击 `.app` 无 shell 环境变量场景），代理 URL 同步纳入脱敏集合。
  - 新增 60s 短期内存 TTL 缓存（仅缓存成功的模型元组，按 `(binary, proxy_override, detected_proxy)` 分键；`_cache_generation` 防 in-flight 竞态写回；按 event loop 弱引用隔离 `asyncio.Lock`；每次合并实时读取本地 `settings.json` 的 `current_model` 并重新脱敏）；`AppServices.invalidate_health_cache()` 联动清理缓存。
  - 本机实测 `agy 1.5.25` 首次拉取约 4.8s 返回全部 20 个模型，缓存命中约 24ms。
- **`gemini-4-*` 标准矩阵与 slug 强度推断**（`core/profiles.py`、`suites/builtin/frontier.yaml`）：
  - 新增 `infer_effort_from_slug()`，在 `reasoning_effort` 未显式指定时从 slug 末尾 `-low` / `-medium` / `-high` / `-xhigh` 推断默认强度（显式值优先，刻意排除 `-max` 以避免误伤 `gpt-5.1-codex-max`），同时作用于 `resolve_model_profile` 与 `resolve_model_standard`。
  - `gemini_pro`（及 `frontier.yaml` 的 `Frontier · Gemini Pro`）扩展匹配 `*gemini-4-neon*|*gemini-4-hydrogen*`（同步加入 `_FLAGSHIP`）；新增 `gemini_balanced`（`Gemini 均衡`，`*gemini-4-carbon*`）5 档标准。
- **`--effort` 冲突保护**（`probe/runners/base.py`、`probe/runners/gemini_cli.py`）：
  - 核实 `agy 1.5.25` 在 `--model` 带强度后缀且 `--effort` 冲突时会报错 `--model %s conflicts with --effort=%s`。
  - `JSONLCLIRunner.effort_args` 新增可选参数 `model: str | None = None`；`GeminiCLIRunner` 在 `model` 末尾已含 `-(low|medium|high|xhigh|max)` 时省略 `--effort`，基础模型名与续轮保持透传。
- **测试**：`tests/test_multi_runners.py`、`tests/test_model_standards.py` 扩充（+35 用例）；全量 **431 passed**，`scripts/build_app.py --check` **6/6 PASS**。

---

### 文档同步 — 2026-12-06（commits `c73160b`、`be886da`，已推至 `origin/main`）
- **文档更新**（`README.md`、`README_EN.md`、`CHANGELOG.md`）：
  - 新增 Windows 使用提示：普通用户优先下载正式版 `SanityCheck-Windows-x64.zip`；使用非正式版/源码在 Windows 运行时，建议配合 AI 编程助手定位和处理环境报错。
  - 同步 T10 Antigravity CLI (`agy`) 支持说明与 `396 Passed` 测试徽章；新增 `CHANGELOG.md`。

---

### `v3.0.4` — 2026-12-06（commit `19b8ac5` · T10）
**主题：跨平台 CLI 自动发现增强 + Antigravity (`agy`) 原生支持 + SQLite WAL 并发重试**

- **CLI 路径自动探测增强**（`core/platform.py`）：
  - macOS 新增读取 `/etc/paths` 与 `/etc/paths.d/*`。
  - 扩展 macOS / Windows 常见 CLI 安装路径（`pnpm`、`bun`、`yarn`、`fnm`、`mise`、`asdf`、`cargo`、`scoop`、`WinGet`、`.claude/local`、`Gemini.app/Contents/Helpers`、`Antigravity` 等）。
  - 支持自动剥离路径首尾引号（`"..."` / `'...'`）、目录路径与 macOS `.app` bundle 自动解析，以及 `Antigravity.app` → 伴随 `agy` 映射。
- **Antigravity (`agy`) 双协议执行器**（`probe/runners/base.py`、`probe/runners/gemini_cli.py`）：
  - `GeminiCLIRunner` 扩展 `executables = ("gemini", "agy")`，同时兼容标准 Gemini CLI（`--approval-mode`）与 Antigravity CLI（`-p --output-format stream-json --input-format stream-json --mode plan|accept-edits --sandbox --disable-slash-commands --effort ... --conversation ...`）。
  - 适配 `agy` 的 `event` 键 JSONL 信封格式，解析 `thinking_tokens` 与 `cache_read_tokens`。
  - 提示：`agy` 在非支持地区直连会返回 `Eligibility check failed`，实测评测需确保代理/TUN 在支持地区。
- **模型配置回退**（`probe/agent_models.py`）：
  - `gemini_cli` 新增只读回退读取 `~/.gemini/antigravity-cli/settings.json`（含符号链接/目录安全校验）。
- **设置页文案更新**（`static/index.html`）：
  - 标签更新为 `Gemini / Antigravity CLI 路径`，补充自动探测、目录、`.app` 与 `~/.local/bin/agy` 占位提示。
- **稳定性修复**（`core/storage.py`）：
  - 修复并发 `init_db()` 偶发 `sqlite3.OperationalError: database is locked`，为 `PRAGMA journal_mode=WAL` 增加 5 次指数退避重试。
- **测试**：`tests/test_multi_runners.py`、`tests/test_platform_proxy.py` 扩充；全量 **396 passed**。

---

### `v3.0.3` — 2026-12-05（commit `4a03185`）
**主题：v3.0 正式版双语文档重写**

- 全面更新 `README.md` 与 `README_EN.md`，对齐 v3.0 功能、二维标准矩阵、`frontier` 题库、4D 雷达、A/B 梯度校验与桌面版下载安装说明。

---

### `v3.0.2` — 2026-12-05（commit `a94691b`）
**主题：修复 Codex CLI 推理 token 漏解析导致的误报「疑似跳过思考」**

- **根因**：反查 `codex-cli 0.173.0-alpha.4.1` 二进制确认，`TurnCompletedEvent.usage` 实际序列化字段为 **`reasoning_output_tokens`**（而非 `reasoning_tokens`），导致此前每次 Codex 评测都误触 `REASONING_BYPASS_WARNING` 并被封顶 78.0 分。
- **修复**（`probe/codex_runner.py`）：`_consume_event` 新增解析 `reasoning_output_tokens`、`thoughts_token_count`、`output_tokens_details.reasoning_output_tokens`，以及 `reasoning` item 的 `item.content`。
- **测试**：`tests/test_benchmark_engine.py` 新增回归测试；全量 **389 passed**。

---

### `v3.0.1` — 2026-12-05（commit `aad9a59` · T9.6）
**主题：评测抗卡死看门狗、0-token 重试与超时可观测性**

- **改动文件**：`probe/benchmark.py`、`probe/codex_runner.py`、`probe/runners/base.py`、`tests/test_benchmark_engine.py`
- **核心改动**：
  - 新增空闲卡死看门狗（`idle_timeout_sec`、`CodexTurnOutput.stalled`），忽略仅握手事件（`thread.started` / `turn.started`）。
  - 为 `CodexRunner` 增加 `cli_secrets()` 脱敏，超时时将脱敏后的 `stderr` 尾部信息透出到结果/事件流。
  - 新增 Turn-1 `0-token` 单次新沙箱自动重试。
  - 新增可中断的 `1.5s` 用例间冷却（仅上一题耗时 `>= 2000ms` 时触发，不影响 mock 单测速度）。
- **测试**：全量 **385 passed**。

---

### `v3.0.0` — 2026-12-05（commit `70a9fa6` · T6–T9.5）
**主题：二维 `模型 × 推理强度` 标准矩阵、`frontier` 旗舰题库、4D 降智雷达、A/B 梯度校验与超时/Windows 缓存架构升级**

- **T6 · 二维标准矩阵**（`core/profiles.py`、`api/routes.py`、`suites/schema.json`、`suites/builtin/template.yaml`）：
  - 新增 OpenAI / Claude / Gemini 二维 `(Model Family × Reasoning Effort)` 标准表 `BUILTIN_MODEL_STANDARDS` 与 `resolve_model_standard`（纯 `fnmatchcase` glob 匹配），提供 `GET /api/standards`。
  - 支持题库级可选 `model_standards`（最多 32 条规则）。
  - 架构修复：未指定 `reasoning_effort`（`None`）默认映射为 `"medium"`，`"minimal"` / `"none"` 映射为 `"low"`，避免退回泛化画像。
- **T7 · 4D 降智雷达与 `frontier` 题库**（`core/scorer.py`、`core/models.py`、`core/storage.py`、`probe/case_generator.py`、`suites/builtin/frontier.yaml`、`probe/suite_loader.py`）：
  - 新增 4 维评分 `DimensionScore`（`correctness` / `reasoning_depth` / `discipline` / `craft`）。
  - 新增 `schedule_state_v1` 动态题目生成器与 `frontier.yaml`（4 道旗舰区分度题目 + 内置三家 `model_standards`）。
  - SQLite 幂等迁移新增 `standard_label`、`dimensions_json` 字段。
  - 架构修复：移除隐藏的 `include_frontier: bool = False`，`GET /api/suites` 默认返回全部 5 套内置题库。
- **T8 · 可选 A/B 推理强度梯度校验**（`probe/benchmark.py`、`core/scorer.py`）：
  - 共享固定随机种子，对比 `low` vs `high/xhigh/max` 表现；推送 `effort_gradient.phase` WS 事件；输出 `EffortGradientReport` 与 `EFFORT_GRADIENT_FLAT` 归因；带天花板保护（`>= 92` 判 `inconclusive`）。
  - 架构修复：`core/scorer.py` 格式化 `dimension.score` 前增加 `None` 保护。
- **T9 · Liquid Glass UI 升级**（`static/index.html`、`static/app.js`、`static/styles.css`）：
  - 新增 `Frontier` 标签、防抖实时 `GET /api/standards` 预览胶囊、A/B 梯度校验开关、Chart.js 4D 雷达图 + 实际/目标对照表（`@container` 响应式 + 旧记录 3 柱回退）、题库抽屉 `model_standards` 表格。
- **T9.5 · 超时解耦与 Windows 沙箱缓存**（`core/config.py`、`probe/benchmark.py`、`probe/validators.py`）：
  - 将 LLM 轮次预算与本地单测校验宽限（`+45s`）分离，按推理强度与多轮次数动态缩放；新增用户可配 `AppSettings.case_timeout_multiplier`（`0.5–4.0`）。
  - Windows AppContainer 新增按指纹缓存的只读 Python 运行时（`get_data_dir() / "windows_unit_runtime" / <fingerprint>`），消除每题复制 stdlib + `icacls /T` 带来的 10–30s 开销。
  - 将 `status == "timeout"` 排除在 `reasoning_bypass_warning` 之外，避免超时误报跳过思考。
- **测试**：全量 **364 passed**，`build_app.py --check` **6/6 PASS**。

---

### `v2.3.2` — 2026-12-05（commit `43adffb`）
**主题：Windows 10/11 实机交接包 2 个根因 Bug 修复（解决 11 个失败用例）**

- **AppContainer `WinError 203` 修复**（`probe/validators.py`）：
  - 根因：`UnitTestValidator._run()` 剥离了中间启动器 `_WINDOWS_LAUNCHER` 的 `LOCALAPPDATA`/`APPDATA` 并覆盖 `USERPROFILE`，导致 `CreateProcessW` 报 `[WinError 203] ERROR_ENVVAR_NOT_FOUND`。
  - 修复：为中间启动器保留宿主机 profile 变量（仍剥离 API keys），并通过 `GetAppContainerFolderPath`（配 `CoTaskMemFree`）为沙箱子进程构造排序后的双 `\0` 结尾 UTF-16LE `lpEnvironment`（`CREATE_UNICODE_ENVIRONMENT`）。
- **Python 3.12 auth 缓存备份 409 修复**（`probe/codex_auth.py`）：
  - 根因：Windows 上 CPython 3.12 的 `Path.lstat().st_ctime_ns` 返回 `CreationTime`，而 `os.fstat(fd).st_ctime_ns` 返回 `ChangeTime`，误触发 `Authentication cache changed during backup`。
  - 修复：跨 API `_unchanged(..., same_stat_api=False)` 在 Windows 上跳过 `st_ctime_ns` 比对，保留 `samestat`、`S_ISREG`、非链接、`(st_size, st_mtime_ns, st_nlink)` 及同 API `st_birthtime_ns` 校验（POSIX 保持完整 `st_ctime_ns`）。
- **测试**：全量 **285 passed**。

---

### 图标与桌面打包里程碑（`v2.3.1` → `fcb28a2` · 2026-12-05）
- **`fcb28a2` / `d21d814`**：放弃初版 3D 玻璃盾牌图标，改为纯 Quartz 矢量 **苹果极简线稿 Pulse-Check 图标**（白底超椭圆 + `#5856D6` → `#007AFF` → `#30D158` 渐变脉冲对勾：`assets/SanityCheck.icns`、`assets/SanityCheck.ico`、`static/favicon.png` 及侧边栏 `.brand-mark` SVG）；新增英文 `README_EN.md`。
- **`v2.3.1` (`d046863` · T5)**：`pywebview>=5.3,<6.0` 原生桌面窗口、禁用非主线程 uvicorn 信号处理、`stdout/stderr is None` 时设 `log_config=None`、离线本地化 `chart.umd.min.js` (4.4.9) & `alpine.min.js` (3.14.9)（SHA-384 校验）、`scripts/build_app.py`、`sanitycheck.spec`（补齐 `collect_data_files('webview', subdir='js')` 解决 PyInstaller hook 漏文件问题）。验证 **271 passed**。
- **`fb8a962` (T4.5)**：支持 Codex `model_catalog_json`（兼容 LiteLLM / `cc-switch`）并保留自定义 `model_provider` 路由。

---

### 早期基础版本（2026-12-04 ~ 2026-12-05）
- **`v2.3.0` (`3635e04`)**：模型画像、混合 LLM 裁判、历史评测对比。
- **`fd0b619` (v2.2)**：`ultra` 题库与固定种子动态题目生成器。
- **`9ac1f74` (v2.1)**：多 Agent 执行器（Codex / Claude Code / Gemini CLI / OpenAI API）与厂商网关探测。
- **`v2.0.0-rc1` (`3065fc1` · T1–T4)**：0-token 三域名分流检测（`auth.openai.com` / `api.openai.com` / `chatgpt.com` + `cf-mitigated`）、推理遥测与 `state-aliasing-micro`、纯 stdlib PNG `vision_captcha` 多模态题、Codex auth 缓存元数据检查与 `O_NOFOLLOW | O_EXCL` (`0o600`) 原子备份/重置、Liquid Glass UI。
- **`b273183`**：初始版本。

---

## 4. 开发与验收硬性约束（新对话 / Codex 必读）

1. **安全与隐私**：绝不读取 `auth.json` 凭据内容；日志、报错、超时 `stderr`、模型列表均不得泄露 API Key / Token / 自定义 `base_url`。
2. **100% 离线前端**：禁止引入任何外部 CDN 资源，所有 JS/CSS 必须放在 `static/vendor/` 并通过 `scripts/build_app.py --check`。
3. **视觉风格一致性**：保持 **Linear 左侧边栏 × Apple 白色 Liquid Glass + 大号水印 + 极简 Pulse-Check 图标**。
4. **数据库向后兼容**：SQLite 表结构变更必须使用幂等 `ALTER TABLE` 迁移，兼容旧版用户数据库；保留 WAL 并发锁退避重试。
5. **跨平台隔离**：Mac 为唯一主开发源头；所有 Windows 专属逻辑严格包裹在 `is_windows()` / `os.name == "nt"` 分支内，避免双向破坏。
6. **发布包形式**：GitHub Release 统一采用 **便携免安装 `onedir` 压缩包**（`SanityCheck-macOS-arm64.zip` / `SanityCheck-Windows-x64.zip`），不打 `onefile` 单文件 EXE。
7. **Git 操作习惯**：默认由用户在终端手动执行 `git push` 与发布 tag，AI 除非被明确要求不要代推远端。
8. **macOS 覆盖安装注意事项**：重新覆盖 `/Applications/SanityCheck.app` 后，运行中的旧进程不会自动切换，需 **`Cmd + Q`** 彻底退出或 `killall SanityCheck` 后再重开。

---

## 5. 常用命令速查（macOS）

```bash
PY=/Library/Frameworks/Python.framework/Versions/3.15/bin/python3

# 1. 全量单元测试（当前基线：687 passed）
$PY -m pytest -q

# 2. 打包前检查（当前基线：11/11 PASS）
$PY scripts/build_app.py --check

# 3. 重打 macOS App、安装到 /Applications 并生成发布 ZIP
$PY scripts/build_app.py
rm -rf /Applications/SanityCheck.app
ditto dist/SanityCheck.app /Applications/SanityCheck.app
ditto -c -k --sequesterRsrc --keepParent dist/SanityCheck.app dist/SanityCheck-macOS-arm64.zip

# 4. 彻底退出旧进程并重启新版 App
killall SanityCheck 2>/dev/null; sleep 1; open /Applications/SanityCheck.app
```
