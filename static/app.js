"use strict";

const ROUTES = {
    manual_proxy: "手动代理", env_proxy: "环境变量代理", system_proxy: "系统代理",
    tun_transparent: "TUN 透明代理", direct: "直连",
};
const IP_TYPES = { residential_isp: "住宅 ISP", datacenter_idc: "商业机房 IDC", mobile: "移动网络", unknown: "未知类型" };
const SOURCES = {
    ippure_api: "IPPure 官方 API", ippure_rendered: "IPPure 官方页面",
    fallback_ipapi_is: "ipapi.is 估算", fallback_ip_api_ipinfo: "ip-api.com / ipinfo.io 估算",
    degraded_minimal: "Cloudflare Trace 最小估算",
};
const GATEWAYS = {
    clean: ["通畅", "good"], high_latency: ["高延迟", "warn"], rate_limited: ["限流", "warn"],
    cf_challenged: ["人机校验", "warn"], geo_restricted: ["地区受限", "bad"], unreachable: ["不可达", "bad"],
    http_error: ["HTTP 异常", "bad"],
};
const DOMAIN_ROUTING = {
    consistent: ["一致", "good"],
    split_routing_high_risk: ["分流分裂高危", "bad"],
    partial_unknown: ["部分未知", "dim"],
};
const AGENTS = {
    codex: { name: "Codex", gateway: "OpenAI API", reasoning: true },
    claude_code: { name: "Claude Code", gateway: "Anthropic API" },
    gemini_cli: { name: "Gemini CLI", gateway: "Gemini API" },
    openai_api: { name: "OpenAI API", gateway: "OpenAI 兼容 API", reasoning: true },
};
const STATES = {
    passed: ["通过", "good"], failed: ["失败", "bad"], timeout: ["超时", "warn"],
    error: ["错误", "bad"], cancelled: ["已中止", "warn"], completed: ["已完成", "good"], running: ["运行中", "info"],
};
const RISKS = { safe: ["Safe", "good"], low: ["Low", "info"], medium: ["Medium", "warn"], high: ["High", "bad"] };
const TIERS = {
    lite: ["Lite", "快速检查输出与基础算法"],
    standard: ["Standard", "评测结构化推理、修复与工具调用"],
    deep: ["Deep", "覆盖不变量、压力测试与多轮约束"],
    frontier: ["Frontier", "旗舰分水岭：约束审计与动态调度"],
    ultra: ["Ultra", "参数化账本、并发、增量图与三轮约束"],
    vendor: ["专属评测", "按所选软件与模型特性定制的高区分度专属题库"],
    custom: ["Custom", "自定义题库"],
};
const FUSED_TIER_LABELS = { lite: "轻量", standard: "标准", deep: "深度", ultra: "极限压测" };
const LEGACY_VENDOR_NAMES = {
    codex_suite: "Codex 专属评测", claude_suite: "Claude 专属评测",
    gemini_suite: "Gemini 专属评测", openai_api_suite: "OpenAI API 专属评测",
};
const AGENT_DEFAULT_VENDORS = { codex: "openai", claude_code: "anthropic", gemini_cli: "google" };
// Keep the leaf and path patterns in the order used in core/profiles.py.
const MODEL_VENDOR_PATTERNS = [
    ["deepseek", "*deepseek*", "deepseek-ai/*"],
    ["anthropic", "*claude*|*opus*|*sonnet*|*haiku*", "anthropic/*"],
    ["google", "*gemini*|*gemma*", "google/*|vertex*gemini*"],
    ["qwen", "*qwen*|*qwq*|*qvq*", "qwen/*|alibaba/*"],
    ["glm", "*glm*|*chatglm*", "zai-org/*|zhipu*/*"],
    ["kimi", "*kimi*|*moonshot*", "moonshotai/*"],
    ["minimax", "*minimax*|*abab*", "minimax/*"],
    ["doubao", "*doubao*|*seed-code*|*seed-1.*|*seed-2.*|*seed-thinking*", "bytedance/*|volcengine/*"],
    ["xai", "*grok*", "x-ai/*|xai/*"],
    ["mistral", "*mistral*|*devstral*|*codestral*|*magistral*|*mixtral*", "mistralai/*"],
    ["meta", "*llama*", "meta-llama/*"],
    ["openai", "gpt-*|chatgpt-*|*codex*|o1|o1-*|o3|o3-*|o4|o4-*", "openai/*"],
].map(([id, leaf, path]) => [id, modelVendorPattern(leaf), modelVendorPattern(path)]);
const ASCII_CASE_FOLDS = {
    "ß": "ss", "ŉ": "ʼn", "ſ": "s", "ǰ": "j\u030c", "ẖ": "h\u0331", "ẗ": "t\u0308",
    "ẘ": "w\u030a", "ẙ": "y\u030a", "ẚ": "aʾ", "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl",
    "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st",
};
const CAPS = {
    BENCHMARK_BELOW_40: "算力低于 40，指数封顶 55",
    BENCHMARK_BELOW_60: "算力低于 60，指数封顶 72",
    API_GATEWAY_BLOCKED: "API 网关受限，指数封顶 45",
    REASONING_BYPASS_WARNING: "疑似跳过思考，指数封顶 78",
    EFFORT_GRADIENT_FLAT: "推理梯度异常，指数封顶 76",
    BENCHMARK_BELOW_35: "算力低于 35，指数封顶 55",
    BENCHMARK_BELOW_55: "算力低于 55，指数封顶 72",
};
const JUDGE_URLS = {
    openai_api: "https://api.openai.com/v1",
    anthropic_api: "https://api.anthropic.com/v1",
    gemini_api: "https://generativelanguage.googleapis.com/v1beta",
};
const COMPARISON_METRICS = [
    ["sanity_score", "满血指数"], ["deterministic_score", "客观确定性分"], ["judge_score", "模型裁判分"],
    ["ip_component", "IP 纯净度"], ["latency_component", "耗时基线"],
];
const SECTIONS = { system: "系统", network: "网络", benchmark: "评测", codex: "执行器", sniffer: "嗅探" };
const RUNNER_LOG_LABELS = { codex: "Codex", claude_code: "Claude", gemini_cli: "Gemini", openai_api: "API" };
const THEME_STORAGE_KEY = "sanitycheck-theme";
const VALID_THEMES = new Set(["light", "dark", "system"]);
const normalizeTheme = value => VALID_THEMES.has(value) ? value : "light";
const readStoredTheme = () => {
    try { return normalizeTheme(window.localStorage.getItem(THEME_STORAGE_KEY)); } catch { return "light"; }
};
const writeStoredTheme = mode => {
    try { window.localStorage.setItem(THEME_STORAGE_KEY, mode); } catch {}
};
const DEFAULT_SETTINGS = {
    proxy_override: null, codex_binary: null, codex_model: null, notifications_enabled: true, theme: "light", case_timeout_multiplier: 1,
    sniffer_upstream_url: "https://api.openai.com/v1", sniffer_port: 18921,
    default_agent: "codex", claude_binary: null, gemini_binary: null,
    openai_api_base_url: "https://api.openai.com/v1", openai_api_key_env: "OPENAI_API_KEY", openai_api_key_set: false,
    judge_enabled: false, judge_provider: "openai_api", judge_base_url: JUDGE_URLS.openai_api,
    judge_model: null, judge_api_key_env: "SANITYCHECK_JUDGE_API_KEY", judge_api_key_set: false,
};
const HISTORY_SIZE = 30;
const BACKOFF = [1000, 2000, 4000, 10000];
const MANUAL_MODEL = "@manual";
const MODEL_ID = /^[a-zA-Z0-9][a-zA-Z0-9_.:\/-]{0,127}$/;
const COMMON_EFFORTS = ["low", "medium", "high", "xhigh"];
const HIGH_EFFORTS = ["high", "xhigh", "max", "ultra"];
const DIMENSION_STATES = {
    full: ["满血", "good"], pass: ["达标", "info"], degraded: ["疑似降智", "bad"], na: ["不适用", "dim"],
};
const GRADIENT_STATES = {
    healthy: ["梯度正常", "good"], flat_warning: ["疑似假高强度", "bad"],
    inverted: ["高强度倒挂", "bad"], inconclusive: ["触顶待复测", "warn"],
};
const STANDARD_SOURCES = { suite: "题库自定义标准", builtin: "内置模型标准", profile: "评判画像标准" };
const TELEMETRY_MODES = { tokens_and_duration: "Token 与耗时", duration_or_density: "耗时或事件密度", none: "不要求遥测" };

function modelVendorPattern(globs) {
    const alternatives = globs.split("|").map(glob => glob.split("*")
        .map(part => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".*"));
    return new RegExp(`^(?:${alternatives.join("|")})(?!.)`, "s");
}

function inferVendorLocally(model, agent) {
    // Python's casefold has additional mappings that can affect the ASCII vendor patterns.
    const path = (model ?? "").replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu, "")
        .toLowerCase().replace(/[ßŉſǰẖẗẘẙẚﬀﬁﬂﬃﬄﬅﬆ]/g, char => ASCII_CASE_FOLDS[char]).replaceAll("_", "-");
    const leaf = path.slice(path.lastIndexOf("/") + 1);
    const base = leaf.replace(/(?::(?:free|thinking))+$/, "");
    const match = MODEL_VENDOR_PATTERNS.find(([, pattern]) => pattern.test(leaf) || pattern.test(base))
        ?? MODEL_VENDOR_PATTERNS.find(([, , pattern]) => pattern.test(path));
    if (match) return { vendor_id: match[0], matched_by: "model" };
    const defaultVendor = path ? null : AGENT_DEFAULT_VENDORS[agent];
    return defaultVendor ? { vendor_id: defaultVendor, matched_by: "agent_default" }
        : { vendor_id: "generic", matched_by: "fallback" };
}

document.addEventListener("DOMContentLoaded", () => {
    if (!window.Alpine) document.getElementById("cdn-error").hidden = false;
});

async function api(path, options = {}) {
    const response = await fetch(path, { cache: "no-store", ...options });
    if (response.status === 204) return null;
    const body = await response.json().catch(() => null);
    if (!response.ok) {
        const detail = body?.detail;
        const error = new Error(typeof detail === "string" ? detail : `请求失败（HTTP ${response.status}）`);
        error.status = response.status;
        error.fields = Array.isArray(detail) ? detail : [];
        throw error;
    }
    return body;
}

function jsonRequest(method, body) {
    return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

function endpoint(collection, id) {
    return `${collection}/${encodeURIComponent(id)}`;
}

function shortTime(date, showDate = false) {
    if (!date) return "—";
    const time = new Date(date);
    if (Number.isNaN(time.getTime())) return "—";
    return new Intl.DateTimeFormat("zh-CN", {
        ...(showDate ? { month: "2-digit", day: "2-digit" } : {}),
        hour: "2-digit", minute: "2-digit", second: showDate ? undefined : "2-digit", hour12: false,
    }).format(time);
}

window.sanityDashboard = function () {
    const feeds = {
        global: { socket: null, timer: null, retry: 0, seq: 0, seen: 0 },
        run: { socket: null, timer: null, retry: 0, seq: 0, seen: 0 },
    };
    const reportCache = new Map();
    const modelSelections = new Map();
    let poll = null;
    let healthRequest = null;
    let snifferRequest = null;
    let snifferEpoch = 0;
    let historyEpoch = 0;
    let baselineEpoch = 0;
    let modelEpoch = 0;
    let suiteEpoch = 0;
    let vendorEpoch = 0;
    let suiteRequestVendorId = null;
    let vendorContextReady = false;
    let selectionEpoch = 0;
    let chart = null;
    let animation = null;
    let radar = null;
    let radarAnimation = null;
    let standardTimer = null;
    let standardRequest = null;
    let logId = 0;
    let themeEpoch = 0;
    let themeTouched = false;
    const colorSchemeQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    let onColorSchemeChange = null;
    let disposed = false;

    return {
        health: null, config: { ...DEFAULT_SETTINGS }, settingsDraft: {}, settingsError: "", saving: false,
        theme: readStoredTheme(), systemDark: Boolean(colorSchemeQuery?.matches),
        agent: "codex", historyAgent: "", agents: [], agentCatalogs: {}, clearApiKey: false,
        profiles: [], modelProfile: "auto", judgeOverride: null, clearJudgeKey: false, judgeTest: null, testingJudge: false,
        codexModels: [], detectedModel: null, detectedEffort: null, refreshingModels: false,
        selectedModel: "", manualModel: "", reasoningEffort: "",
        standardPreview: null, standardPending: false, standardUnavailable: false,
        effortGradientCheck: false, compareLowEffort: "low", compareHighEffort: "",
        seedInput: "",
        vendors: [], vendorOverride: "auto", detectedVendor: null, selectedTier: "standard",
        suites: [], selectedSuite: "standard", suiteDetails: Object.create(null), suiteError: "", suiteNotice: "",
        importErrors: [], uploading: false, dragging: false, pendingDelete: null,
        activeId: null, liveRecord: null, liveNetwork: null, liveCases: [], progress: null,
        viewMode: "live", historicalRecord: null, selectedHistory: null, starting: false, cancelling: false,
        probing: false, forceRefresh: false, masked: false,
        wsStatus: "connecting", logs: [], logFilter: "all", autoScroll: true,
        sniffer: { running: false, captured_requests: 0 }, sniffEvents: [], switchingSniffer: false,
        chartReady: Boolean(window.Chart), tab: "history", historyTier: "", historyModel: "", historyOffset: 0,
        knownHistoryModels: [],
        historyTotal: 0, historyRows: [], historyLoading: false, baseline: null,
        compareIds: [], comparison: null, comparing: false, comparisonMetrics: COMPARISON_METRICS,
        notice: null, clipboardText: "",
        authCache: null, authReset: null, authError: "", authLoading: false, authResetting: false, authConfirm: null,
        sections: SECTIONS,

        init() {
            this.applyTheme(this.theme);
            if (colorSchemeQuery) {
                onColorSchemeChange = event => {
                    this.systemDark = Boolean(event.matches);
                    if (this.theme === "system") {
                        this.applyTheme("system");
                        this.queueChart();
                        this.queueRadar();
                    }
                };
                if (colorSchemeQuery.addEventListener) colorSchemeQuery.addEventListener("change", onColorSchemeChange);
                else if (colorSchemeQuery.addListener) colorSchemeQuery.addListener(onColorSchemeChange);
            }
            this.$watch("sessionPoisoning", suspected => {
                if (suspected) this.refreshAuthStatus();
            });
            this.$watch("standardQuery", query => this.queueStandard(query));
            this.$watch("dimensions", () => this.queueRadar());
            this.connectFeed("global");
            this.refreshHealth();
            this.refreshSniffer(true);
            api("/api/profiles").then(profiles => this.profiles = profiles)
                .catch(error => this.reportError(error, "加载评判画像失败"));
            const vendors = api("/api/vendors").then(response => this.vendors = response.vendors)
                .catch(error => this.reportError(error, "加载模型厂商失败"));
            Promise.all([vendors, this.loadConfig()]).then(() => {
                this.detectedVendor = inferVendorLocally(this.effectiveModel, this.agent);
                vendorContextReady = true;
                return Promise.all([this.loadSuites(), this.refreshModels(), this.refreshAgents(), this.loadHistory(0)]);
            }).catch(error => {
                this.reportError(error, "加载配置或题库失败");
            });
            poll = window.setInterval(() => {
                for (const feed of Object.values(feeds)) {
                    if (feed.socket?.readyState === WebSocket.OPEN && Date.now() - feed.seen > 40000) {
                        feed.socket.close();
                    }
                }
                this.refreshHealth();
                this.refreshSniffer(this.tab === "sniffer" && feeds.global.socket?.readyState !== WebSocket.OPEN);
            }, 8000);
            this.queueChart();
        },

        destroy() {
            disposed = true;
            if (colorSchemeQuery && onColorSchemeChange) {
                if (colorSchemeQuery.removeEventListener) colorSchemeQuery.removeEventListener("change", onColorSchemeChange);
                else if (colorSchemeQuery.removeListener) colorSchemeQuery.removeListener(onColorSchemeChange);
            }
            window.clearInterval(poll);
            this.closeFeed("global");
            this.closeFeed("run");
            if (animation !== null) cancelAnimationFrame(animation);
            if (radarAnimation !== null) cancelAnimationFrame(radarAnimation);
            window.clearTimeout(standardTimer);
            standardRequest?.abort();
            chart?.destroy();
            radar?.destroy();
        },

        get resolvedTheme() {
            return this.theme === "dark" || (this.theme === "system" && this.systemDark) ? "dark" : "light";
        },
        applyTheme(mode) {
            const normalized = normalizeTheme(mode);
            this.theme = normalized;
            const resolved = normalized === "dark" || (normalized === "system" && this.systemDark) ? "dark" : "light";
            document.documentElement.dataset.theme = resolved;
            writeStoredTheme(normalized);
        },
        async setTheme(mode) {
            const normalized = normalizeTheme(mode);
            if (this.theme === normalized && this.config.theme === normalized) return;
            themeTouched = true;
            const epoch = ++themeEpoch;
            this.applyTheme(normalized);
            this.config = { ...this.config, theme: normalized };
            if (this.settingsDraft && "theme" in this.settingsDraft) this.settingsDraft.theme = normalized;
            this.queueChart();
            this.queueRadar();
            try {
                const updated = await api("/api/config", jsonRequest("PUT", { theme: normalized }));
                if (epoch === themeEpoch) this.config = updated;
            } catch {}
        },
        toggleTheme() {
            return this.setTheme(this.resolvedTheme === "dark" ? "light" : "dark");
        },

        get record() { return this.viewMode === "history" ? this.historicalRecord : this.liveRecord; },
        get network() {
            return this.viewMode === "history" ? this.historicalRecord?.network_report : this.liveNetwork;
        },
        get ip() { return this.network?.ippure; },
        get score() { return this.record?.sanity_result; },
        get dimensions() { return this.score?.dimensions ?? []; },
        get appliedStandard() { return this.score?.applied_standard; },
        get effortGradient() { return this.record?.effort_gradient ?? this.score?.effort_gradient; },
        get gradientAvailable() { return Boolean(this.currentSuite && this.supportsReasoning && !this.probing); },
        get gradientEnabled() { return this.gradientAvailable && this.effortGradientCheck; },
        get gradientEffortOptions() {
            return [...new Set([...COMMON_EFFORTS, "max", ...this.effortOptions])];
        },
        get gradientHighDefault() {
            return HIGH_EFFORTS.includes(this.reasoningEffort) && this.reasoningEffort !== this.compareLowEffort
                ? this.reasoningEffort : "high";
        },
        get gradientHigh() { return this.compareHighEffort || this.gradientHighDefault; },
        get gradientValid() { return !this.gradientEnabled || this.compareLowEffort !== this.gradientHigh; },
        get standardQuery() {
            if (!this.currentSuite || !this.modelValid || !this.gradientValid) return null;
            const params = new URLSearchParams({
                agent_id: this.agent, profile_id: this.modelProfile, suite_id: this.currentSuite.id,
            });
            const model = this.effectiveModel;
            const effort = this.supportsReasoning && (this.gradientEnabled ? this.gradientHigh : (
                this.reasoningEffort || (this.agent === "codex" && this.effectiveModel === this.detectedModel
                    ? this.detectedEffort : null)
            ));
            if (model) params.set("model", model);
            if (effort) params.set("reasoning_effort", effort);
            return params.toString();
        },
        get judgeOn() { return this.judgeOverride ?? this.config.judge_enabled; },
        get runSeed() { return this.record?.seed ?? this.record?.benchmark_report?.seed ?? null; },
        get seedValid() {
            return !this.seedInput || (/^\d{1,10}$/.test(this.seedInput) && Number(this.seedInput) <= 2147483647);
        },
        get sessionPoisoning() {
            return Boolean(this.score?.session_poisoning_suspected
                || this.score?.attribution_code === "SESSION_POISONING_SUSPECTED");
        },
        get shownCases() {
            return this.viewMode === "live" && this.activeId
                ? this.liveCases : this.record?.benchmark_report?.case_results ?? [];
        },
        get effectiveVendorId() {
            return this.vendorOverride !== "auto" ? this.vendorOverride
                : (this.detectedVendor?.vendor_id ?? inferVendorLocally(this.effectiveModel, this.agent).vendor_id);
        },
        get activeVendorInfo() {
            const id = this.effectiveVendorId;
            const detected = this.detectedVendor?.vendor_id === id ? this.detectedVendor : null;
            return this.vendors.find(vendor => vendor.vendor_id === id) ?? {
                vendor_id: id, name: detected?.name ?? id, short_name: detected?.short_name ?? id,
            };
        },
        get detectedVendorShortName() {
            const detected = this.detectedVendor ?? inferVendorLocally(this.effectiveModel, this.agent);
            return detected.short_name ?? this.vendors.find(vendor => vendor.vendor_id === detected.vendor_id)?.short_name
                ?? detected.vendor_id;
        },
        get vendorPresetModels() { return [...new Set(this.vendors.flatMap(vendor => vendor.example_models))]; },
        get loadedVendorId() { return this.suites.find(suite => suite.is_builtin && suite.vendor_id)?.vendor_id; },
        get visibleSuites() { return this.suites; },
        get currentSuite() { return this.suites.find(suite => suite.id === this.selectedSuite); },
        get choosingManualModel() { return this.selectedModel === MANUAL_MODEL; },
        get agentOptions() {
            return Object.entries(AGENTS).map(([id, agent]) => ({
                id, name: agent.name, available: this.agents.find(item => item.agent_id === id)?.available,
            }));
        },
        get selectedAgentStatus() {
            if (this.agent === "codex" && this.health) {
                return { available: this.health.codex_found, version: this.health.codex_version, binary_path: this.health.codex_path };
            }
            return this.agents.find(item => item.agent_id === this.agent);
        },
        get agentStatusLabel() {
            const status = this.selectedAgentStatus;
            if (!status) return "软件检测中";
            return status.available ? (status.version || `${this.agentName(this.agent)} 就绪`) : `${this.agentName(this.agent)} 不可用`;
        },
        get supportsReasoning() {
            return this.agents.find(item => item.agent_id === this.agent)?.supports_reasoning_effort ?? Boolean(AGENTS[this.agent]?.reasoning);
        },
        get effectiveModel() {
            if (this.choosingManualModel) return this.manualModel.trim();
            return this.selectedModel || this.detectedModel || (this.agent === "codex" ? this.config.codex_model : null);
        },
        get modelValid() {
            const model = this.effectiveModel;
            return model === null || (this.agent === "openai_api"
                ? /^[^\u0000-\u001f\u007f]{1,256}$/u.test(model) : MODEL_ID.test(model));
        },
        get modelOptions() {
            const options = new Map(this.codexModels.map(model => [model.slug, model]));
            for (const slug of [this.detectedModel, this.agent === "codex" ? this.config.codex_model : null]) {
                if (slug && !options.has(slug)) options.set(slug, { slug, display_name: slug });
            }
            const current = options.get(this.detectedModel);
            if (current) options.delete(this.detectedModel);
            return [...(current ? [current] : []), ...options.values()];
        },
        get detectedModelLabel() {
            if (!this.detectedModel) return "未检测到本地配置";
            const model = this.modelOptions.find(item => item.slug === this.detectedModel);
            return `当前检测：${model?.display_name ?? this.detectedModel}`;
        },
        get automaticModelLabel() {
            if (this.agent === "openai_api") return this.detectedModel ? `API 默认模型（${this.detectedModel}）` : "API 默认模型";
            return this.detectedModel ? `自动跟随当前模型（${this.detectedModel}）` : "CLI 默认模型";
        },
        get effectiveModelOption() { return this.modelOptions.find(model => model.slug === this.effectiveModel); },
        get defaultEffortLabel() {
            const detected = this.effectiveModel === this.detectedModel ? this.detectedEffort : null;
            const effort = detected || this.effectiveModelOption?.default_reasoning_level;
            return effort ? `默认强度（${effort}）` : "默认强度";
        },
        get effortOptions() {
            const levels = this.effectiveModelOption?.supported_reasoning_levels;
            return levels?.length ? levels : COMMON_EFFORTS;
        },
        get historyModelOptions() {
            const models = this.historyAgent === this.agent ? this.modelOptions : this.agentCatalogs[this.historyAgent] ?? [];
            return [...new Set([...models.map(model => model.slug), ...this.knownHistoryModels])]
                .sort((left, right) => left.localeCompare(right));
        },
        get filteredLogs() { return this.logs.filter(row => this.logFilter === "all" || row.module === this.logFilter); },
        get sniffAnomalies() { return this.sniffEvents.filter(event => event.anomaly_flags.length); },
        get snifferCommand() {
            return this.sniffer.listen_url ? `export OPENAI_BASE_URL="${this.sniffer.listen_url}/v1"` : "";
        },
        get region() {
            if (!this.ip) return "—";
            return [...new Set([this.ip.country || this.ip.country_code, this.ip.region, this.ip.city].filter(Boolean))]
                .join(" · ") || "—";
        },
        get gatewayRows() {
            const agent = this.viewMode === "history" || this.activeId
                ? this.record?.agent_id ?? this.agent : this.agent;
            const result = (this.network?.target_agent ?? "codex") === agent ? this.network : null;
            if (agent !== "codex") {
                const rows = [{ id: "vendor", title: AGENTS[agent].gateway, data: result?.vendor_gateway }];
                if (agent === "claude_code") rows.push({ id: "vendor-web", title: "claude.ai", data: result?.vendor_web_gateway });
                return rows;
            }
            return [
                { id: "auth", title: "auth.openai.com", data: result?.auth_gateway },
                { id: "api", title: "OpenAI API", data: result?.vendor_gateway ?? result?.api_gateway },
                { id: "chatgpt", title: "ChatGPT", data: result?.chatgpt_gateway },
            ];
        },
        get showDomainRouting() {
            return Boolean(this.network && this.gatewayRows[0].id === "auth"
                && (this.network.target_agent ?? "codex") === "codex");
        },
        get domainRoutingStatus() {
            return this.network?.domain_routing?.status?.toLowerCase() ?? "partial_unknown";
        },
        get domainRoutingTone() { return DOMAIN_ROUTING[this.domainRoutingStatus] ?? DOMAIN_ROUTING.partial_unknown; },
        get domainRoutingRows() {
            const observations = this.network?.domain_routing?.observations ?? [];
            return [
                ["auth.openai.com", "Auth"], ["api.openai.com", "API"], ["chatgpt.com", "ChatGPT"],
            ].map(([domain, label]) => {
                const row = observations.find(item => item.domain === domain);
                const asn = Number.isFinite(row?.asn) ? `AS${row.asn}` : "—";
                return { domain, label, summary: [row?.country_code ?? "—", asn, row?.edge_pop ?? "—"].join(" · ") };
            });
        },
        get authStatusLabel() {
            if (this.authLoading) return "检测中…";
            if (this.authError && !this.authCache) return "检测失败";
            if (!this.authCache) return "待检测";
            if (!this.authCache.exists) return "认证目录不可用";
            if (!this.authCache.has_auth_cache) return "未发现认证缓存";
            return `${this.authCache.auth_files.length} 个缓存文件 · 最早 ${this.fmt(this.authCache.max_age_hours, 1)} 小时前更新`;
        },
        get components() {
            return [
                { id: "bench", title: "算力评测", value: this.score?.benchmark_component, tone: "cyan" },
                { id: "ip", title: "IP 纯净度", value: this.score?.ip_component, tone: "green" },
                { id: "latency", title: "耗时基线", value: this.score?.latency_component, tone: "violet" },
            ];
        },

        fmt(value, digits = 0) { return Number.isFinite(value) ? Number(value).toFixed(digits) : "—"; },
        pct(value) { return Number.isFinite(value) ? `${Math.round(value * 100)}%` : "—"; },
        ms(value) { return Number.isFinite(value) ? `${Math.round(value)} ms` : "—"; },
        count(value) { return Number.isFinite(value) ? new Intl.NumberFormat("zh-CN").format(value) : "—"; },
        ratio(value) { return Number.isFinite(value) ? `${this.fmt(value, 2)}×` : "—"; },
        signedScore(value) { return Number.isFinite(value) ? `${value > 0 ? "+" : ""}${this.fmt(value, 1)}` : "—"; },
        dimensionState(status) { return DIMENSION_STATES[status] ?? DIMENSION_STATES.na; },
        gradientState(status) { return GRADIENT_STATES[status] ?? GRADIENT_STATES.inconclusive; },
        standardSource(source) { return STANDARD_SOURCES[source] ?? "—"; },
        telemetryLabel(mode) { return TELEMETRY_MODES[mode] ?? mode; },
        time(date, showDate = false) { return shortTime(date, showDate); },
        tierName(tier) { return TIERS[tier]?.[0] ?? (tier === "network" ? "纯网络" : "自定义"); },
        suiteDisplayName(suite) {
            if (suite.is_builtin && suite.vendor_id) return FUSED_TIER_LABELS[suite.tier] ?? suite.name;
            return suite.tier === "vendor" || !suite.is_builtin ? suite.name : this.tierName(suite.tier);
        },
        suiteTargetLabel(suite) {
            const names = {codex: "Codex", claude_code: "Claude", gemini_cli: "Gemini", openai_api: "API"};
            return (suite.target_agents ?? []).map(id => `${names[id] ?? id} 专属`).join(" / ");
        },
        suiteDrawerLabel(suite) {
            if (!suite.is_builtin) return "自定义";
            if (suite.vendor_id) {
                const vendor = this.vendors.find(item => item.vendor_id === suite.vendor_id);
                return `${vendor?.short_name ?? suite.vendor_id} · ${FUSED_TIER_LABELS[suite.tier] ?? suite.tier}`;
            }
            return suite.tier === "vendor" ? this.suiteTargetLabel(suite) : `内置 · ${this.tierName(suite.tier)}`;
        },
        historyTierLabel(row) {
            const suiteId = row.suite_id ?? "";
            const separator = suiteId.lastIndexOf("_");
            if (separator !== -1) {
                const vendor = this.vendors.find(item => item.vendor_id === suiteId.slice(0, separator));
                const tier = suiteId.slice(separator + 1);
                if (vendor && Object.hasOwn(FUSED_TIER_LABELS, tier)) return `${vendor.short_name} · ${FUSED_TIER_LABELS[tier]}`;
            }
            if (row.tier === "vendor" && Object.hasOwn(LEGACY_VENDOR_NAMES, suiteId)) return LEGACY_VENDOR_NAMES[suiteId];
            return this.tierName(row.tier);
        },
        suiteHint(suite) { return suite.vendor_id || suite.tier === "vendor" || !suite.is_builtin ? suite.description : TIERS[suite.tier]?.[1]; },
        routeLabel(mode) { return ROUTES[mode] ?? "待检测"; },
        agentName(agentId) { return AGENTS[agentId ?? "codex"]?.name ?? agentId; },
        statusLabel(status) { return STATES[status]?.[0] ?? "待测量"; },
        statusTone(status) { return STATES[status]?.[1] ?? "dim"; },
        gatewayLabel(status) { return GATEWAYS[status]?.[0] ?? "待探测"; },
        gatewayTone(status) { return GATEWAYS[status]?.[1] ?? "dim"; },
        riskLabel(level) { return RISKS[level]?.[0] ?? "待探测"; },
        riskTone(level) { return RISKS[level]?.[1] ?? "dim"; },
        sourceLabel(ip) { return SOURCES[ip?.data_source] ?? "未测量"; },
        ipTypeLabel(type) { return IP_TYPES[type] ?? "未知类型"; },
        estimated(ip) {
            return Boolean(ip && (ip.is_estimated || ["fallback_ipapi_is", "fallback_ip_api_ipinfo", "degraded_minimal"].includes(ip.data_source)));
        },
        capLabel(code) { return CAPS[code] ?? code; },
        validatorType(type) {
            return { ast_check: "AST", unit_test: "UNIT", format_check: "FMT", sandbox_state: "SBX",
                vision_captcha: "VIS", llm_judge: "JUDGE" }[type] ?? type;
        },
        maskAddress(value) {
            if (!value) return "—";
            if (!this.masked) return value;
            return value.includes(":") ? `${value.split(":").slice(0, 2).join(":")}::**`
                : value.replace(/^(\d+\.\d+)\.\d+\.\d+$/, "$1.*.*");
        },
        proxyLabel(value) {
            if (!value) return "—";
            if (!this.masked) return value;
            try {
                const url = new URL(value);
                const host = url.hostname.replace(/^\[|\]$/g, "");
                return `${url.protocol}//${this.maskAddress(host)}${url.port ? `:${url.port}` : ""}`;
            } catch {
                return "已隐藏";
            }
        },
        details(value) { return value && Object.keys(value).length ? JSON.stringify(value, null, 2) : ""; },
        scoreTone(grade) { return grade === "S" || grade === "A" ? "good" : grade === "B" ? "info" : grade === "C" ? "warn" : "bad"; },

        notify(text, tone = "good") { this.notice = { text, tone }; },
        reportError(error, fallback) {
            this.notify(error?.message && error.message !== "Failed to fetch" ? error.message : fallback, "bad");
        },
        addLog(module, message, timestamp = new Date().toISOString(), level = "info", label = null) {
            this.logs.push({ id: ++logId, module, message: String(message ?? "").slice(0, 450), timestamp, level, label });
            if (this.logs.length > 350) this.logs.splice(0, this.logs.length - 350);
            if (this.autoScroll) this.$nextTick(() => {
                const terminal = this.$refs.logWindow;
                if (terminal) terminal.scrollTop = terminal.scrollHeight;
            });
        },

        async refreshHealth() {
            if (disposed || healthRequest) return healthRequest;
            healthRequest = (async () => {
                try {
                    const health = await api("/api/health");
                    if (disposed) return;
                    this.health = health;
                    if (this.agent === "codex") this.updateDetectedModel(health.current_model, health.current_reasoning_effort);
                    if (health.active_run_id && health.active_run_id !== this.activeId) {
                        this.attachRun(health.active_run_id);
                    } else if (!health.active_run_id && this.activeId) {
                        const runId = this.activeId;
                        const latest = await api(endpoint("/api/diagnostics", runId));
                        if (latest.status !== "running") this.finishRun(latest);
                    }
                    if (health.sniffer_running !== this.sniffer.running) this.refreshSniffer(true);
                } catch (error) {
                    if (!this.health) this.reportError(error, "无法连接本地诊断服务");
                }
            })();
            try { return await healthRequest; } finally { healthRequest = null; }
        },

        async loadConfig() {
            this.config = await api("/api/config");
            if (!themeTouched) {
                this.applyTheme(this.config.theme ?? "light");
                this.queueChart();
                this.queueRadar();
            }
            if (modelSelections.size || this.selectedModel) return;
            const agent = this.config.default_agent ?? "codex";
            if (agent !== this.agent) this.detectedModel = this.detectedEffort = null;
            this.agent = agent;
            this.selectedModel = this.agent === "codex" ? this.config.codex_model ?? "" : "";
        },
        async refreshAgents() {
            try { this.agents = await api("/api/agents"); } catch (error) {
                this.reportError(error, "加载软件状态失败");
            }
        },
        switchAgent(id) {
            if (id === this.agent || !AGENTS[id]) return;
            modelSelections.set(this.agent, {
                selectedModel: this.selectedModel, manualModel: this.manualModel, reasoningEffort: this.reasoningEffort,
            });
            this.agent = id;
            if (this.viewMode === "history") this.returnLive();
            Object.assign(this, modelSelections.get(id) ?? {
                selectedModel: id === "codex" ? this.config.codex_model ?? "" : "", manualModel: "", reasoningEffort: "",
            });
            this.codexModels = this.agentCatalogs[id] ?? [];
            this.detectedModel = this.detectedEffort = null;
            this.modelChanged();
            this.refreshModels();
            this.refreshAgents();
            this.setHistoryAgent(id);
        },
        setHistoryAgent(id) {
            this.historyAgent = id;
            this.historyModel = "";
            this.knownHistoryModels = [];
            this.loadHistory(0);
        },
        updateDetectedModel(model, effort) {
            const previous = this.effectiveModel;
            this.detectedModel = model ?? null;
            this.detectedEffort = effort ?? null;
            if (this.effectiveModel !== previous) this.modelChanged();
        },
        async refreshModels() {
            const epoch = ++modelEpoch;
            const agent = this.agent;
            this.refreshingModels = true;
            try {
                const catalog = await api(`/api/agents/${agent}/models`);
                if (epoch !== modelEpoch) return;
                this.codexModels = catalog.models;
                this.agentCatalogs[agent] = catalog.models;
                this.detectedModel = catalog.current_model ?? (agent === "openai_api" ? catalog.models[0]?.slug : null) ?? null;
                this.detectedEffort = catalog.current_reasoning_effort ?? null;
                if (this.selectedModel && !this.choosingManualModel
                    && !this.modelOptions.some(model => model.slug === this.selectedModel)) {
                    this.manualModel = this.selectedModel;
                    this.selectedModel = MANUAL_MODEL;
                }
                this.modelChanged();
            } catch (error) {
                if (epoch === modelEpoch) this.reportError(error, "加载模型列表失败");
            } finally {
                if (epoch === modelEpoch) this.refreshingModels = false;
            }
        },
        modelChanged() {
            if (this.reasoningEffort && (!this.supportsReasoning || !this.effortOptions.includes(this.reasoningEffort))) this.reasoningEffort = "";
            this.detectedVendor = inferVendorLocally(this.effectiveModel, this.agent);
            if (vendorContextReady) this.refreshVendorSuites();
        },
        vendorOverrideChanged() {
            if (vendorContextReady) this.refreshVendorSuites(true);
        },
        async openSettings() {
            this.settingsDraft = { ...DEFAULT_SETTINGS, ...this.config };
            this.settingsDraft.openai_api_key = "";
            this.settingsDraft.judge_api_key = "";
            this.clearApiKey = false;
            this.clearJudgeKey = false;
            this.judgeTest = null;
            this.settingsError = "";
            this.clipboardText = "";
            this.authConfirm = null;
            this.$refs.settingsDialog.showModal();
            this.refreshAuthStatus();
        },
        setJudgeProvider(provider) {
            if (Object.values(JUDGE_URLS).includes(this.settingsDraft.judge_base_url)) {
                this.settingsDraft.judge_base_url = JUDGE_URLS[provider];
            }
            this.settingsDraft.judge_provider = provider;
        },
        async testJudge() {
            if (this.testingJudge) return;
            this.testingJudge = true;
            this.judgeTest = null;
            try {
                this.judgeTest = await api("/api/judge/test", { method: "POST" });
            } catch (error) {
                this.judgeTest = { ok: false, error: error.message };
            } finally {
                this.testingJudge = false;
            }
        },
        async refreshAuthStatus() {
            if (this.authLoading || this.authResetting) return;
            this.authLoading = true;
            this.authError = "";
            try {
                this.authCache = await api("/api/codex/auth/status");
            } catch (error) {
                this.authCache = null;
                this.authError = error.message;
            } finally {
                this.authLoading = false;
            }
        },
        async resetAuthCache(section) {
            if (this.authConfirm !== section || this.authResetting || this.activeId || !this.authCache?.has_auth_cache) return;
            this.authConfirm = null;
            this.authResetting = true;
            this.authError = "";
            this.authReset = null;
            try {
                const result = await api("/api/codex/auth/reset", { method: "POST" });
                this.authReset = result;
                this.authCache = {
                    ...this.authCache, has_auth_cache: false, auth_files: [],
                    oldest_auth_at: null, newest_auth_at: null, max_age_hours: null,
                };
                this.refreshHealth();
            } catch (error) {
                this.authError = error.message;
            } finally {
                this.authResetting = false;
            }
        },
        async copyReloginCommand() {
            try {
                await navigator.clipboard.writeText(this.authReset.relogin_command);
                this.notify("已复制重新登录命令");
            } catch {
                this.notify("请手动复制面板中的重新登录命令");
            }
        },
        async saveSettings() {
            this.saving = true;
            this.settingsError = "";
            try {
                const draft = { ...this.settingsDraft };
                for (const name of ["proxy_override", "codex_binary", "codex_model", "claude_binary", "gemini_binary"]) {
                    draft[name] = String(draft[name] ?? "").trim() || null;
                }
                draft.sniffer_upstream_url = String(draft.sniffer_upstream_url).trim();
                draft.sniffer_port = Number(draft.sniffer_port);
                draft.case_timeout_multiplier = Number(draft.case_timeout_multiplier);
                draft.theme = normalizeTheme(draft.theme ?? this.theme);
                draft.openai_api_base_url = String(draft.openai_api_base_url).trim();
                draft.openai_api_key_env = String(draft.openai_api_key_env).trim();
                draft.openai_api_key = this.clearApiKey ? "" : String(draft.openai_api_key ?? "").trim() || null;
                draft.judge_base_url = String(draft.judge_base_url).trim();
                draft.judge_api_key_env = String(draft.judge_api_key_env).trim();
                draft.judge_model = String(draft.judge_model ?? "").trim() || null;
                draft.judge_api_key = this.clearJudgeKey ? "" : String(draft.judge_api_key ?? "").trim() || null;
                delete draft.openai_api_key_set;
                delete draft.judge_api_key_set;
                const previous = this.config.codex_model;
                this.config = await api("/api/config", jsonRequest("PUT", draft));
                themeTouched = true;
                this.applyTheme(this.config.theme ?? "light");
                this.queueChart();
                this.queueRadar();
                this.settingsDraft.openai_api_key = "";
                this.settingsDraft.judge_api_key = "";
                if (this.agent === "codex" && this.config.codex_model !== previous) {
                    this.selectedModel = this.config.codex_model ?? "";
                    this.modelChanged();
                }
                this.$refs.settingsDialog.close();
                this.notify("设置已保存");
                await Promise.all([this.refreshHealth(), this.refreshModels(), this.refreshAgents()]);
            } catch (error) {
                this.settingsError = error.fields?.map(item => `${item.loc?.join(" / ") ?? ""} ${item.msg}`).join("；") || error.message;
            } finally {
                this.saving = false;
            }
        },

        refreshVendorSuites(force = false) {
            const vendorId = this.effectiveVendorId;
            if (!force && suiteRequestVendorId === vendorId) return;
            if (force || suiteRequestVendorId !== null || this.loadedVendorId !== vendorId) {
                return this.loadSuites().catch(error => this.reportError(error, "加载题库失败"));
            }
            this.loadBaseline();
        },
        async loadSuites() {
            const epoch = ++suiteEpoch;
            const vendorId = this.effectiveVendorId;
            suiteRequestVendorId = vendorId;
            const params = new URLSearchParams({ vendor_id: this.vendorOverride });
            if (this.vendorOverride === "auto") {
                params.set("agent_id", this.agent);
                if (this.effectiveModel) params.set("model", this.effectiveModel);
            }
            if (this.loadedVendorId && this.loadedVendorId !== vendorId) {
                this.suites = this.suites.filter(suite => !suite.is_builtin);
                this.loadBaseline();
            }
            try {
                const suites = await api(`/api/suites?${params}`);
                if (epoch !== suiteEpoch || disposed) return;
                this.suites = suites;
                if (!this.currentSuite) {
                    const loadedVendor = this.loadedVendorId ?? vendorId;
                    this.selectedSuite = suites.find(suite => suite.id === `${loadedVendor}_${this.selectedTier}`)?.id
                        ?? suites.find(suite => suite.id === `${loadedVendor}_standard`)?.id ?? suites[0]?.id ?? "";
                }
                this.loadBaseline();
            } catch (error) {
                if (epoch === suiteEpoch && !disposed) throw error;
            } finally {
                if (epoch === suiteEpoch) suiteRequestVendorId = null;
            }
        },
        selectSuite(id) {
            this.selectedSuite = id;
            if (this.currentSuite?.vendor_id) this.selectedTier = this.currentSuite.tier;
            this.loadBaseline();
        },
        queueStandard(query) {
            const epoch = ++vendorEpoch;
            window.clearTimeout(standardTimer);
            standardRequest?.abort();
            this.standardPreview = null;
            this.standardUnavailable = false;
            this.standardPending = Boolean(query);
            if (!query) return;
            standardTimer = window.setTimeout(async () => {
                const request = new AbortController();
                standardRequest = request;
                const current = () => epoch === vendorEpoch && !request.signal.aborted && query === this.standardQuery;
                try {
                    const response = await api(`/api/standards?${query}`, { signal: request.signal });
                    if (current()) {
                        this.standardPreview = response.resolved;
                        this.standardUnavailable = !response.resolved;
                        if (response.detected_vendor) {
                            this.detectedVendor = response.detected_vendor;
                            if (this.vendorOverride === "auto" && this.loadedVendorId !== this.effectiveVendorId) {
                                this.refreshVendorSuites();
                            }
                        }
                    }
                } catch {
                    if (current()) this.standardUnavailable = true;
                } finally {
                    if (standardRequest === request) standardRequest = null;
                    if (current()) this.standardPending = false;
                }
            }, 250);
        },
        async loadBaseline() {
            const epoch = ++baselineEpoch;
            const tier = this.currentSuite?.tier;
            this.baseline = null;
            if (!tier || !this.modelValid) return;
            const query = new URLSearchParams({ tier, agent_id: this.agent });
            if (this.effectiveModel) query.set("model", this.effectiveModel);
            try {
                const data = await api(`/api/baseline?${query}`);
                if (epoch === baselineEpoch) this.baseline = data;
            } catch {
                // Baseline data has its own optional display and does not block evaluation.
            }
        },

        openSuites() {
            this.suiteError = "";
            this.suiteNotice = "";
            this.importErrors = [];
            this.pendingDelete = null;
            this.$refs.suiteDrawer.showModal();
        },
        async loadSuiteDetails(suite, opened) {
            if (!opened || !suite || this.suiteDetails[suite.id]) return;
            try {
                this.suiteDetails[suite.id] = await api(endpoint("/api/suites", suite.id));
            } catch (error) {
                this.suiteError = error.message;
            }
        },
        async importSuite(file) {
            if (!file || this.uploading) return;
            this.uploading = true;
            this.importErrors = [];
            this.suiteError = "";
            this.suiteNotice = "";
            try {
                const form = new FormData();
                form.append("file", file, file.name);
                const suite = await api("/api/suites/import", { method: "POST", body: form });
                delete this.suiteDetails[suite.id];
                await this.loadSuites();
                this.selectSuite(suite.id);
                this.suiteNotice = `已导入 ${suite.name}`;
            } catch (error) {
                if (error.fields?.length) this.importErrors = error.fields;
                else this.suiteError = error.message;
            } finally {
                this.uploading = false;
                if (this.$refs.suiteFile) this.$refs.suiteFile.value = "";
            }
        },
        async deleteSuite(suite) {
            this.suiteError = "";
            this.suiteNotice = "";
            try {
                await api(endpoint("/api/suites", suite.id), { method: "DELETE" });
                delete this.suiteDetails[suite.id];
                this.pendingDelete = null;
                await this.loadSuites();
                this.suiteNotice = `已删除 ${suite.name}`;
            } catch (error) {
                this.suiteError = error.message;
            }
        },
        chooseFromDrawer(suite) {
            this.selectSuite(suite.id);
            this.$refs.suiteDrawer.close();
        },

        async probeNetwork() {
            if (this.probing || this.activeId) return;
            this.probing = true;
            this.returnLive();
            this.notice = null;
            this.addLog("network", `正在测量出口与 ${AGENTS[this.agent].gateway} 网关`);
            try {
                this.liveNetwork = await api("/api/probe/network", jsonRequest("POST", {
                    force_refresh: this.forceRefresh, agent_id: this.agent,
                }));
                this.notify("网络测量完成");
            } catch (error) {
                this.reportError(error, "网络测量失败");
                this.addLog("network", error.message, undefined, "error");
            } finally {
                this.probing = false;
            }
        },

        async startRun() {
            if (this.activeId) return this.cancelRun();
            if (this.starting || this.probing || !this.currentSuite || !this.modelValid || !this.seedValid || !this.gradientValid) return;
            this.starting = true;
            this.notice = null;
            try {
                const record = await api("/api/diagnostics/run", jsonRequest("POST", {
                    suite_id: this.selectedSuite, codex_model: this.effectiveModel, agent_id: this.agent,
                    reasoning_effort: this.supportsReasoning ? this.reasoningEffort || null : null,
                    seed: this.seedInput ? Number(this.seedInput) : null,
                    model_profile: this.modelProfile, enable_judge: this.judgeOverride,
                    effort_gradient_check: this.gradientEnabled,
                    ...(this.gradientEnabled && {
                        compare_low_effort: this.compareLowEffort, compare_high_effort: this.gradientHigh,
                    }),
                    run_network: true, force_refresh: this.forceRefresh,
                }));
                if (this.activeId !== record.run_id) this.attachRun(record.run_id, record);
            } catch (error) {
                this.reportError(error, "无法启动诊断");
                if (error.status === 409) this.refreshHealth();
            } finally {
                this.starting = false;
            }
        },
        reuseSeed() {
            if (this.runSeed === null) return;
            this.seedInput = String(this.runSeed);
            this.notify("已将本次种子填入固定种子，供下次诊断使用");
        },

        async cancelRun() {
            const runId = this.activeId;
            if (!runId || this.cancelling) return;
            this.cancelling = true;
            try {
                await api(`${endpoint("/api/diagnostics", runId)}/cancel`, { method: "POST" });
                if (this.activeId === runId) this.addLog("system", "已请求中止诊断", undefined, "warn");
            } catch (error) {
                this.reportError(error, "无法中止诊断");
                if (this.activeId === runId) this.cancelling = false;
                this.refreshHealth();
            }
        },

        attachRun(runId, record = null) {
            if (this.activeId === runId) return;
            this.closeFeed("run");
            feeds.run.seq = 0;
            feeds.run.retry = 0;
            this.activeId = runId;
            this.liveRecord = record;
            this.liveCases = [];
            this.progress = null;
            this.cancelling = false;
            this.returnLive();
            this.connectFeed("run");
            if (!record) {
                api(endpoint("/api/diagnostics", runId)).then(data => {
                    if (this.activeId !== runId) return;
                    if (data.status === "running") this.liveRecord = data;
                    // A terminal snapshot is recovered by replay or the next health poll.
                }).catch(() => {});
            }
        },

        finishRun(record) {
            if (record.run_id !== this.activeId) return;
            if (record.network_report) this.liveNetwork = record.network_report;
            this.liveRecord = record;
            this.liveCases = record.benchmark_report?.case_results ?? this.liveCases;
            this.activeId = null;
            this.cancelling = false;
            this.progress = null;
            this.closeFeed("run");
            this.updateWsStatus();
            this.addLog("system", record.status === "completed"
                ? "诊断完成，报告已写入历史" : record.error_message || this.statusLabel(record.status),
            record.completed_at, record.status === "failed" ? "error" : "info");
            this.cacheReport(record);
            this.loadHistory();
            this.loadBaseline();
        },

        closeFeed(name) {
            const feed = feeds[name];
            window.clearTimeout(feed.timer);
            feed.timer = null;
            const socket = feed.socket;
            feed.socket = null;
            socket?.close();
        },

        updateWsStatus() {
            const main = this.activeId ? feeds.run : feeds.global;
            this.wsStatus = main.socket?.readyState === WebSocket.OPEN ? "connected" : "connecting";
        },

        connectFeed(name) {
            this.closeFeed(name);
            if (disposed || (name === "run" && !this.activeId)) return;
            const feed = feeds[name];
            const runId = name === "run" ? this.activeId : "";
            const url = new URL("/ws/events", location.href);
            url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
            url.search = new URLSearchParams({ run_id: runId, last_seq: String(feed.seq) });
            const socket = new WebSocket(url);
            feed.socket = socket;
            this.updateWsStatus();
            socket.onopen = () => {
                if (feed.socket !== socket) return;
                feed.seen = Date.now();
                this.updateWsStatus();
            };
            socket.onmessage = ({ data }) => {
                if (feed.socket !== socket) return;
                feed.seen = Date.now();
                feed.retry = 0;
                let frame;
                try { frame = JSON.parse(data); } catch { return; }
                if (!frame || frame.event === "heartbeat" || !Number.isInteger(frame.seq) || frame.seq <= feed.seq) return;
                feed.seq = frame.seq;
                this.handleEvent(name, frame);
            };
            socket.onerror = () => socket.close();
            socket.onclose = () => {
                if (feed.socket !== socket || disposed) return;
                feed.socket = null;
                this.updateWsStatus();
                const delay = BACKOFF[Math.min(feed.retry++, BACKOFF.length - 1)];
                feed.timer = window.setTimeout(() => this.connectFeed(name), delay);
            };
        },

        handleEvent(feed, frame) {
            const { event, payload = {}, run_id: runId, timestamp } = frame;
            if (feed === "global" && runId) {
                // The scoped stream has the longer replay buffer for the active run.
                if (!this.activeId && event === "run.started") this.refreshHealth();
                return;
            }
            if (feed === "run" && runId !== this.activeId) return;
            switch (event) {
                case "log.line":
                    this.addLog(Object.hasOwn(SECTIONS, payload.module) ? payload.module : "system",
                        payload.module === "diagnostics" ? `诊断 · ${payload.message}` : payload.message, timestamp, payload.level);
                    break;
                case "run.started":
                    this.addLog("system", `诊断开始 · ${this.tierName(payload.tier)}`, timestamp);
                    break;
                case "network.progress": {
                    const stages = {
                        detect_routing: "检测代理路由", probe_ip_and_gateways: "探测 IPPure 与 OpenAI 网关",
                        compare_exits: "比对直连和代理出口",
                    };
                    this.addLog("network", stages[payload.stage] ?? payload.stage, timestamp);
                    if (payload.fallback_reason) this.addLog("network", payload.fallback_reason, timestamp, "warn");
                    break;
                }
                case "network.completed":
                    if (feed === "run" || !this.activeId) this.liveNetwork = payload;
                    this.addLog("network", `测量完成 · IPPure ${this.fmt(payload.ippure?.purity_score, 1)}%`, timestamp);
                    break;
                case "effort_gradient.phase":
                    this.progress = null;
                    this.liveCases = [];
                    this.addLog("benchmark", `正在执行双强度梯度校验：${payload.phase === "low" ? "第一轮" : "第二轮"} (${payload.effort})`, timestamp);
                    break;
                case "benchmark.case_started":
                    this.progress = payload;
                    this.addLog("benchmark", `第 ${payload.index} / ${payload.total} 题 · ${payload.title}`, timestamp);
                    break;
                case "benchmark.codex_event": {
                    const label = RUNNER_LOG_LABELS[payload.agent_id ?? this.record?.agent_id ?? this.agent];
                    this.addLog("codex", `第 ${payload.turn} 轮 · ${payload.item_type ?? payload.event?.type} · ${payload.preview ?? ""}`,
                        timestamp, "info", label);
                    break;
                }
                case "benchmark.case_completed": {
                    const index = this.liveCases.findIndex(item => item.case_id === payload.case_id);
                    if (index >= 0) this.liveCases.splice(index, 1, payload);
                    else this.liveCases.push(payload);
                    const failed = payload.status === "error";
                    const error = failed ? String(payload.error_message ?? "").replace(/\s+/g, " ").trim().slice(0, 160) : "";
                    const summary = `${payload.title} · ${this.statusLabel(payload.status)} · ${this.fmt(payload.score, 1)} 分`;
                    this.addLog("benchmark", error ? `${summary} · ${error}` : summary, timestamp, failed ? "error" : "info");
                    break;
                }
                case "run.completed":
                    this.finishRun(payload);
                    break;
                case "sniffer.metric":
                    this.mergeSnifferEvents([payload]);
                    this.addLog("sniffer", `${payload.path} · TTFT ${this.ms(payload.ttft_ms)}${payload.anomaly_flags.length ? ` · ${payload.anomaly_flags.join(" / ")}` : ""}`,
                        timestamp, payload.anomaly_flags.length ? "warn" : "info");
                    this.refreshSniffer();
                    break;
            }
        },

        async refreshSniffer(loadEvents = false) {
            if (disposed) return;
            if (!snifferRequest) {
                const epoch = snifferEpoch;
                snifferRequest = api("/api/sniffer/status").then(status => {
                    if (epoch === snifferEpoch && !this.switchingSniffer) this.sniffer = status;
                })
                    .catch(() => {}).finally(() => { snifferRequest = null; });
            }
            await snifferRequest;
            if (loadEvents) {
                try { this.mergeSnifferEvents(await api("/api/sniffer/events?limit=50")); } catch {}
            }
        },
        mergeSnifferEvents(events) {
            this.sniffEvents = [...new Map([...events, ...this.sniffEvents].map(event => [event.event_id, event])).values()]
                .sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp)).slice(0, 50);
            if (this.tab === "sniffer") this.queueChart();
        },
        async toggleSniffer() {
            if (this.switchingSniffer) return;
            this.switchingSniffer = true;
            snifferEpoch++;
            this.clipboardText = "";
            try {
                this.sniffer = this.sniffer.running
                    ? await api("/api/sniffer/stop", { method: "POST" })
                    : await api("/api/sniffer/start", jsonRequest("POST", {
                        mode: "reverse_proxy", port: this.config.sniffer_port, upstream_base_url: this.config.sniffer_upstream_url,
                    }));
                this.notify(this.sniffer.running ? "本地嗅探代理已启用" : "本地嗅探代理已停止");
                await this.refreshSniffer(true);
                this.refreshHealth();
            } catch (error) {
                this.reportError(error, "无法切换嗅探代理");
                this.refreshSniffer();
            } finally {
                this.switchingSniffer = false;
            }
        },
        async copySnifferCommand() {
            if (!this.snifferCommand) return;
            try {
                await navigator.clipboard.writeText(this.snifferCommand);
                this.clipboardText = "";
                this.notify("已复制启动命令");
            } catch {
                this.clipboardText = this.snifferCommand;
                this.$nextTick(() => this.$refs.commandText?.select());
            }
        },

        cacheReport(report) {
            reportCache.set(report.run_id, report);
            if (reportCache.size > 100) reportCache.delete(reportCache.keys().next().value);
        },
        async loadReport(id) {
            if (reportCache.has(id)) return reportCache.get(id);
            const report = await api(endpoint("/api/diagnostics", id));
            if (report.status !== "running") this.cacheReport(report);
            return report;
        },
        async loadHistory(offset = this.historyOffset) {
            const epoch = ++historyEpoch;
            this.historyLoading = true;
            try {
                const query = new URLSearchParams({
                    limit: String(HISTORY_SIZE), offset: String(offset),
                });
                if (this.historyAgent) query.set("agent_id", this.historyAgent);
                if (this.historyTier) query.set("tier", this.historyTier);
                if (this.historyModel) query.set("model", this.historyModel);
                const page = await api(`/api/history?${query}`);
                if (epoch !== historyEpoch) return;
                if (!page.runs.length && offset > 0 && page.total) {
                    return this.loadHistory(Math.max(0, offset - HISTORY_SIZE));
                }
                this.historyOffset = offset;
                this.historyTotal = page.total;
                this.knownHistoryModels = [...new Set([
                    ...this.knownHistoryModels, ...page.runs.map(row => row.codex_model).filter(Boolean),
                ])];
                this.historyRows = page.runs.map(row => ({
                    ...row, purity: reportCache.get(row.run_id)?.network_report?.ippure?.purity_score ?? null,
                }));
                if (this.tab === "history") this.queueChart();
                const completed = page.runs.filter(row => row.status !== "running");
                for (let i = 0; i < completed.length; i += 6) {
                    const results = await Promise.allSettled(completed.slice(i, i + 6).map(row => this.loadReport(row.run_id)));
                    if (epoch !== historyEpoch) return;
                    const reports = new Map(results.filter(item => item.status === "fulfilled")
                        .map(({ value }) => [value.run_id, value]));
                    for (const row of this.historyRows) {
                        if (reports.has(row.run_id)) {
                            row.purity = reports.get(row.run_id).network_report?.ippure?.purity_score ?? null;
                        }
                    }
                }
                if (this.tab === "history") this.queueChart();
            } catch (error) {
                if (epoch === historyEpoch) this.reportError(error, "历史记录加载失败");
            } finally {
                if (epoch === historyEpoch) this.historyLoading = false;
            }
        },
        async openHistory(id) {
            const epoch = ++selectionEpoch;
            try {
                // Fetch the selected snapshot even when a cached copy supplied a chart point.
                const report = await api(endpoint("/api/diagnostics", id));
                if (epoch !== selectionEpoch) return;
                if (report.status !== "running") this.cacheReport(report);
                this.selectedHistory = id;
                this.historicalRecord = report;
                this.viewMode = "history";
                this.$nextTick(() => this.$refs.resultPanel.scrollIntoView({ behavior: "smooth", block: "start" }));
            } catch (error) {
                if (epoch === selectionEpoch) this.reportError(error, "诊断记录加载失败");
            }
        },
        returnLive() {
            selectionEpoch++;
            this.viewMode = "live";
            this.selectedHistory = null;
        },

        changeTab(tab) {
            this.tab = tab;
            if (tab === "sniffer") this.refreshSniffer(true);
            this.queueChart();
        },
        toggleCompare(runId) {
            if (this.compareIds.includes(runId)) this.compareIds = this.compareIds.filter(id => id !== runId);
            else if (this.compareIds.length < 4) this.compareIds = [...this.compareIds, runId];
        },
        async compareSelected() {
            if (this.compareIds.length < 2 || this.comparing) return;
            this.comparing = true;
            try {
                const query = new URLSearchParams({ run_ids: this.compareIds.join(",") });
                this.comparison = await api(`/api/compare?${query}`);
                this.changeTab("compare");
            } catch (error) {
                this.reportError(error, "加载横向对比失败");
            } finally {
                this.comparing = false;
            }
        },
        queueRadar() {
            this.$nextTick(() => {
                if (disposed) return;
                if (radarAnimation !== null) cancelAnimationFrame(radarAnimation);
                radarAnimation = requestAnimationFrame(() => {
                    radarAnimation = null;
                    this.drawRadar();
                });
            });
        },
        drawRadar() {
            radar?.destroy();
            radar = null;
            const canvas = this.$refs.dimensionRadar;
            const dimensions = this.dimensions;
            if (!window.Chart || !canvas || !dimensions.length) return;
            const dark = this.resolvedTheme === "dark";
            const accent = dark ? "#818cf8" : "#4f5bd5";
            const unmeasured = dimension => dimension.status === "na" || dimension.score == null;
            radar = new Chart(canvas, {
                type: "radar",
                data: {
                    labels: dimensions.map(dimension => unmeasured(dimension)
                        ? [dimension.label, dimension.status === "na" ? "不适用" : "未测量"] : dimension.label),
                    datasets: [
                        {
                            label: "本次实测", data: dimensions.map(dimension =>
                                unmeasured(dimension) ? dimension.pass_target : dimension.score),
                            borderColor: accent,
                            backgroundColor: dark ? "rgba(129, 140, 248, 0.24)" : "rgba(79, 91, 213, 0.17)", fill: true,
                            pointBackgroundColor: dimensions.map(dimension => unmeasured(dimension) ? (dark ? "#475569" : "#cbd5e1") : accent),
                            pointBorderColor: dark ? "#0f172a" : "#ffffff", pointRadius: 3, borderWidth: 2,
                        },
                        {
                            label: "当前模型×强度达标线", data: dimensions.map(dimension => dimension.pass_target),
                            borderColor: dark ? "#94a3b8" : "#64748b", borderDash: [5, 4], pointRadius: 0, borderWidth: 1.5, fill: false,
                        },
                    ],
                },
                options: {
                    responsive: true, maintainAspectRatio: false, animation: false,
                    interaction: { mode: "index", intersect: false },
                    scales: {
                        r: {
                            min: 0, max: 100, ticks: { display: false, stepSize: 25 },
                            grid: { color: dark ? "rgba(129, 140, 248, 0.28)" : "rgba(79, 91, 213, 0.18)" },
                            angleLines: { color: dark ? "rgba(148, 163, 184, 0.18)" : "rgba(15, 23, 42, 0.10)" },
                            pointLabels: { color: context => unmeasured(dimensions[context.index])
                                ? (dark ? "#94a3b8" : "#64748b") : (dark ? "#e2e8f0" : "#334155"),
                                font: { size: 11 } },
                        },
                    },
                    plugins: {
                        legend: { display: false },
                        tooltip: { callbacks: { label: context => {
                            const dimension = dimensions[context.dataIndex];
                            return context.datasetIndex === 0 && unmeasured(dimension)
                                ? `本次实测：${dimension.status === "na" ? "不适用" : "未测量"}`
                                : `${context.dataset.label}：${this.fmt(context.raw, 1)}`;
                        } } },
                    },
                },
            });
        },
        queueChart() {
            if (animation !== null) cancelAnimationFrame(animation);
            this.$nextTick(() => {
                if (disposed) return;
                if (animation !== null) cancelAnimationFrame(animation);
                animation = requestAnimationFrame(() => {
                    animation = null;
                    this.drawChart();
                });
            });
        },
        drawChart() {
            if (!window.Chart || !this.$refs.trendCanvas) return;
            chart?.destroy();
            chart = null;
            const dark = this.resolvedTheme === "dark";
            const tickColor = dark ? "#94a3b8" : "#64748b";
            const gridColor = dark ? "rgba(148, 163, 184, 0.14)" : "rgba(15, 23, 42, 0.08)";
            if (this.tab === "compare") {
                if (!this.comparison?.runs.length) return;
                const colors = dark
                    ? ["#818cf8", "#34d399", "#c084fc", "#fbbf24"]
                    : ["#6366f1", "#059669", "#a855f7", "#d97706"];
                chart = new Chart(this.$refs.trendCanvas, {
                    type: "bar",
                    data: {
                        labels: this.comparisonMetrics.map(([, label]) => label),
                        datasets: this.comparison.runs.map((run, index) => ({
                            label: `${index + 1}. ${run.codex_model ?? this.agentName(run.agent_id)}`,
                            data: this.comparisonMetrics.map(([key]) => run[key]),
                            backgroundColor: colors[index % colors.length], borderRadius: 4,
                        })),
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false, animation: false,
                        plugins: { legend: { labels: { color: dark ? "#cbd5e1" : "#334155" } } },
                        scales: {
                            x: { ticks: { color: tickColor }, grid: { color: gridColor } },
                            y: { min: 0, max: 100, ticks: { color: tickColor }, grid: { color: gridColor } },
                        },
                    },
                });
                return;
            }
            const history = this.tab === "history";
            const items = (history ? this.historyRows : this.sniffEvents).slice().reverse();
            const values = keys => items.map(item => item[keys] ?? null);
            const series = (label, color, data, type) => ({
                label, type, data, borderColor: color, backgroundColor: type === "bar" ? `${color}55` : color,
                borderWidth: type === "bar" ? 1 : 2, pointRadius: 3, pointHoverRadius: 5,
                tension: 0.24, borderRadius: 4, maxBarThickness: 16,
            });
            const primarySeries = dark ? "#60a5fa" : "#3b82f6";
            const puritySeries = dark ? "#34d399" : "#10b981";
            const thinkingSeries = dark ? "#a78bfa" : "#8b5cf6";
            chart = new Chart(this.$refs.trendCanvas, {
                type: "line",
                data: {
                    labels: items.map(item => this.time(history ? item.completed_at ?? item.started_at : item.timestamp, history)),
                    datasets: history ? [
                        series("Sanity Score", primarySeries, values("sanity_score"), "line"),
                        series("IPPure 纯净度", puritySeries, values("purity"), "line"),
                    ] : [
                        series("TTFT", primarySeries, values("ttft_ms"), "bar"),
                        series("思考耗时", thinkingSeries, values("thinking_duration_ms"), "line"),
                    ],
                },
                options: {
                    responsive: true, maintainAspectRatio: false, animation: false,
                    interaction: { mode: "index", intersect: false },
                    plugins: { legend: { display: false }, tooltip: { displayColors: true } },
                    scales: {
                        x: { ticks: { color: tickColor, maxTicksLimit: 5 }, grid: { color: gridColor } },
                        y: { min: 0, max: history ? 100 : undefined,
                            suggestedMax: history ? undefined : 1000,
                            ticks: { color: tickColor, maxTicksLimit: 6 }, grid: { color: gridColor } },
                    },
                    onHover: (event, elements) => { event.native.target.style.cursor = history && elements.length ? "pointer" : "default"; },
                    onClick: (_event, elements) => {
                        if (history && elements.length) this.openHistory(items[elements[0].index].run_id);
                    },
                },
            });
        },
    };
};
