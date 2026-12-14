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
    deepseek_harness: { name: "DeepSeek Harness", short: "DeepSeek DSH", gateway: "DeepSeek API" },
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
const CAPABILITY_BAND_SHORT = { fast: "轻量", balanced: "均衡", flagship: "旗舰", apex: "顶配" };
const LEGACY_VENDOR_NAMES = {
    codex_suite: "Codex 专属评测", claude_suite: "Claude 专属评测",
    gemini_suite: "Gemini 专属评测", openai_api_suite: "OpenAI API 专属评测",
};
const AGENT_DEFAULT_VENDORS = { codex: "openai", claude_code: "anthropic", gemini_cli: "google", deepseek_harness: "deepseek" };
// Keep the leaf and path patterns in the order used in core/profiles.py.
const MODEL_VENDOR_PATTERNS = [
    ["deepseek", "*deepseek*", "deepseek-ai/*"],
    ["anthropic", "*claude*|*fable*|*mythos*|*opus*|*sonnet*|*haiku*", "anthropic/*"],
    ["google", "*gemini*|*gemma*", "google/*|vertex*gemini*"],
    ["qwen", "*qwen*|*qwq*|*qvq*", "qwen/*|alibaba/*"],
    ["glm", "*glm*|*chatglm*", "zai-org/*|zhipu*/*"],
    ["kimi", "*kimi*|*moonshot*", "moonshotai/*"],
    ["minimax", "*minimax*|*abab*", "minimax/*"],
    ["doubao", "*doubao*|*seed-code*|*seed-1.*|*seed-2.*|*seed-thinking*", "bytedance/*|volcengine/*"],
    ["xai", "*grok*", "x-ai/*|xai/*"],
    ["mistral", "*mistral*|*devstral*|*codestral*|*magistral*|*mixtral*", "mistralai/*"],
    ["meta", "*llama*", "meta-llama/*"],
    ["openai", "gpt-*|chatgpt-*|*codex*|*astra*|*-sol|*-sol-*|*-terra|*-terra-*|*-luna|*-luna-*|o1|o1-*|o3|o3-*|o4|o4-*", "openai/*"],
].map(([id, leaf, path]) => [id, modelVendorPattern(leaf), modelVendorPattern(path)]);
// Match the same aliases and precedence as MODEL_TRACK_SPECS.
const MODEL_TRACK_PATTERNS = [
    ["gpt_6_3_astra", "*6.3-astra*|*6-3-astra*"],
    ["gpt_6_2_astra", "*6.2-astra*|*6-2-astra*"],
    ["gpt_6_2_sol", "*6.2-sol*"],
    ["gpt_6_1_sol", "*6.1-sol*"],
    ["gpt_6_1_terra", "*6.1-terra*"],
    ["gpt_6_1_luna", "*6.1-luna*"],
    ["gpt_5_6_luna", "*5.6-luna*"],
    ["claude_fable_5_2", "*fable*|*mythos*"],
    ["claude_opus_5_5", "*opus*"],
    ["gemini_4_neon", "*gemini*neon*"],
    ["gemini_4_carbon", "*gemini*carbon*"],
    ["gemini_4_hydrogen", "*gemini*hydrogen*"],
    ["deepseek_v4_pro", "*deepseek*v4*pro*|*deepseek-v4-pro*"],
    ["deepseek_v4_1_flash", "*deepseek*v4*flash*|*deepseek-flash*"],
].map(([id, pattern]) => [id, modelVendorPattern(pattern)]);
// Keep these patterns in model-standard family order, including AA-calibrated apex/balanced/fast tracks.
const MODEL_CAPABILITY_PATTERNS = [
    ["apex", "*astra*|*fable*|*mythos*|*gemini*carbon*|*gemini*neon*"],
    ["flagship", "*opus*"],
    ["balanced", "*sonnet*"],
    ["fast", "*haiku*"],
    ["flagship", "*gemini*pro*"],
    ["balanced", "*gemini*hydrogen*"],
    ["fast", "*gemini*flash*"],
    ["balanced", "*deepseek*v4*pro*|*deepseek-v4-pro*"],
    ["fast", "*deepseek*v4*flash*|*deepseek-flash*"],
    ["flagship", "*deepseek*r1*|*deepseek*reasoner*|*deepseek*thinking*|*deepseek*speciale*"],
    ["balanced", "*deepseek*"],
    ["fast", "*qwen*turbo*|*qwen*flash*|*qwen*-7b*|*qwen*-8b*|*qwen*-14b*|*qwen*mini*"],
    ["flagship", "*qwen3*max*|*qwen3*coder*|*qwen*coder*max*|*qwen*thinking*|*qwq*|*qvq*"],
    ["balanced", "*qwen*"],
    ["fast", "*glm*air*|*glm*flash*|*glm*lite*"],
    ["flagship", "*glm-5*|*glm-4.7*|*glm-4.6*|*glm-4.5*|*glm-z1*|*glm*thinking*"],
    ["balanced", "*glm*|*chatglm*"],
    ["flagship", "*kimi-k2*|*kimi*thinking*"],
    ["balanced", "*kimi*|*moonshot*"],
    ["flagship", "*minimax-m2*|*minimax-m1*|*minimax*reasoning*"],
    ["balanced", "*minimax*|*abab*"],
    ["fast", "*doubao*lite*|*doubao*mini*|*doubao*flash*"],
    ["flagship", "*doubao*seed*code*|*doubao*seed-2*|*doubao*seed-1.6*|*doubao*thinking*|*seed-code*|*seed-thinking*"],
    ["balanced", "*doubao*|*seed-1.*|*seed-2.*"],
    ["fast", "*grok*mini*|*grok*fast*"],
    ["flagship", "*grok*|*devstral*|*magistral*|*mistral-large*|*codestral*"],
    ["balanced", "*mistral*|*mixtral*"],
    ["flagship", "*llama-4*|*llama-3.1-405b*|*llama-3.3-70b*"],
    ["balanced", "*llama*"],
    ["fast", "*mini*|*nano*|*luna*|*lite*"],
    ["balanced", "*terra*"],
    ["flagship", "gpt-5.4*|gpt-5.3*|gpt-5.2*|gpt-6*|o3*|o4*|*codex-max*"],
    ["balanced", "gpt-5*|gpt-4.1*|*codex*"],
].map(([band, pattern]) => [band, modelVendorPattern(pattern)]);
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
    deepseek_api: "https://api.deepseek.com/v1",
    openrouter_api: "https://openrouter.ai/api/v1",
    xai_api: "https://api.x.ai/v1",
    siliconflow_api: "https://api.siliconflow.cn/v1",
    dashscope_api: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    moonshot_api: "https://api.moonshot.cn/v1",
    zhipu_api: "https://open.bigmodel.cn/api/paas/v4",
    ollama_api: "http://127.0.0.1:11434/v1",
};
const CLI_JUDGE_PROVIDERS = new Set(["codex_cli", "claude_cli", "agy_cli", "gemini_cli"]);
const JUDGE_MODEL_PLACEHOLDERS = {
    openai_api: "例如 gpt-4o / o3-mini",
    anthropic_api: "例如 claude-sonnet-4-6",
    gemini_api: "例如 gemini-2.5-pro",
    deepseek_api: "例如 deepseek-chat / deepseek-reasoner",
    openrouter_api: "例如 anthropic/claude-sonnet-4",
    xai_api: "例如 grok-4 / grok-3",
    siliconflow_api: "例如 Qwen/Qwen3-Coder-480B-A35B-Instruct",
    dashscope_api: "例如 qwen-max / qwen3-coder-plus",
    moonshot_api: "例如 kimi-k2-0711-preview",
    zhipu_api: "例如 glm-4-plus",
    ollama_api: "例如 qwen2.5-coder:32b",
    codex_cli: "留空使用本机 Codex 默认模型（也可指定模型 ID）",
    claude_cli: "留空使用本机 Claude Code 默认模型（也可指定模型 ID）",
    agy_cli: "留空使用本机 Antigravity (agy) 默认模型（也可指定模型 ID）",
    gemini_cli: "留空使用本机 Gemini CLI 默认模型（也可指定模型 ID）",
};
const COMPARISON_METRICS = [
    ["sanity_score", "满血指数"], ["deterministic_score", "客观确定性分"], ["judge_score", "模型裁判分"],
    ["ip_component", "IP 纯净度"], ["latency_component", "耗时基线"],
];
const SECTIONS = { system: "系统", network: "网络", benchmark: "评测", codex: "执行器", sniffer: "嗅探" };
const RUNNER_LOG_LABELS = { codex: "Codex", claude_code: "Claude", gemini_cli: "Gemini", deepseek_harness: "DSH", openai_api: "API" };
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
    default_agent: "codex", claude_binary: null, gemini_binary: null, dsh_binary: null, agy_binary: null,
    openai_api_base_url: "https://api.openai.com/v1", openai_api_key_env: "OPENAI_API_KEY", openai_api_key_set: false,
    judge_enabled: false, judge_provider: "openai_api", judge_base_url: JUDGE_URLS.openai_api,
    judge_model: null, judge_api_key_env: "SANITYCHECK_JUDGE_API_KEY", judge_api_key_set: false,
    companion_mode: "pet", pet_character: "codex", pet_follow_agent: false, pet_size: "md", companion_on_top: true,
    companion_hide_taskbar: true, companion_surface: "glass",
    pet_edge_cling_enabled: true, pet_edge_cling_delay_sec: 35,
    auto_check_updates: true, launch_at_login: false, launch_at_login_supported: true, launch_at_login_reason: null,
    ignored_update_version: null,
    tokenizer_fingerprint_enabled: true, tokenizer_abort_on_mismatch: true,
};
const SETTINGS_TAB_STORAGE_KEY = "sanitycheck-settings-tab";
const SETTINGS_TABS = [
    { id: "general", label: "通用与外观", icon: "#i-settings" },
    { id: "companion", label: "桌宠与悬浮窗", icon: "#i-sparkles" },
    { id: "agents", label: "评测软件与 API", icon: "#i-cpu" },
    { id: "network", label: "网络与嗅探", icon: "#i-network" },
    { id: "judge", label: "模型裁判", icon: "#i-scale" },
    { id: "maintenance", label: "缓存与维护", icon: "#i-shield" },
];
const COMPANION_MODES = [
    { id: "pet", title: "二次元桌宠", desc: "关闭主页面自动留下桌宠，点击嘴边弹窗体检并播放结果动画" },
    { id: "floating", title: "精简悬浮窗", desc: "关闭桌宠形象，改为液态玻璃悬浮胶囊/卡片窗，功能一致" },
    { id: "off", title: "关闭伴侣", desc: "关闭主页面时直接退出 SanityCheck，不驻留后台" },
];
const PET_PREVIEW_MOODS = [
    { id: "idle", label: "待机" }, { id: "signature", label: "专属待机" },
    { id: "full", label: "满血握拳" }, { id: "pass", label: "合格跳笑" },
    { id: "degraded", label: "降智流口水" },
];
const PET_SIZE_OPTIONS = [{ id: "sm", label: "小巧" }, { id: "md", label: "标准" }, { id: "lg", label: "偏大" }];
const COMPANION_SURFACE_OPTIONS = [
    { id: "glass", label: "毛玻璃" }, { id: "solid", label: "实色" }, { id: "high_contrast", label: "高对比" },
];
const PET_EDGE_DELAY_OPTIONS = [
    { value: 15, label: "15 秒" }, { value: 35, label: "35 秒" },
    { value: 60, label: "1 分钟" }, { value: 120, label: "2 分钟" }, { value: 300, label: "5 分钟" },
];
const PET_PREVIEW_SCORES = { full: 96.8, pass: 82.4, degraded: 46.5 };
const UI_ONLY_CONFIG_KEYS = new Set([
    "theme", "notifications_enabled", "companion_mode", "pet_character", "pet_follow_agent", "pet_size",
    "companion_on_top", "companion_hide_taskbar", "companion_surface", "pet_edge_cling_enabled", "pet_edge_cling_delay_sec",
    "auto_check_updates", "launch_at_login", "ignored_update_version",
    "tokenizer_fingerprint_enabled", "tokenizer_abort_on_mismatch",
]);
const SETTINGS_FIELD_TABS = {
    default_agent: "general", theme: "general", case_timeout_multiplier: "general", notifications_enabled: "general",
    auto_check_updates: "general", launch_at_login: "general", ignored_update_version: "general",
    tokenizer_fingerprint_enabled: "general", tokenizer_abort_on_mismatch: "general",
    companion_mode: "companion", pet_character: "companion", pet_follow_agent: "companion", pet_size: "companion",
    companion_on_top: "companion", companion_hide_taskbar: "companion", companion_surface: "companion",
    pet_edge_cling_enabled: "companion", pet_edge_cling_delay_sec: "companion",
    codex_binary: "agents", codex_model: "agents", claude_binary: "agents", gemini_binary: "agents", dsh_binary: "agents",
    openai_api_base_url: "agents", openai_api_key_env: "agents", openai_api_key: "agents",
    proxy_override: "network", sniffer_upstream_url: "network", sniffer_port: "network",
    judge_enabled: "judge", judge_provider: "judge", judge_base_url: "judge", judge_model: "judge",
    judge_api_key_env: "judge", judge_api_key: "judge", agy_binary: "judge",
};
const HISTORY_SIZE = 30;
const POLL_ACTIVE_MS = 8000;
const POLL_HIDDEN_IDLE_MS = 45000;
const BACKOFF = [1000, 2000, 4000, 10000];
const MANUAL_MODEL = "@manual";
const MODEL_ID = /^[a-zA-Z0-9][a-zA-Z0-9_.:\/-]{0,127}$/;
const COMMON_EFFORTS = ["low", "medium", "high", "xhigh"];
const HIGH_EFFORTS = ["high", "xhigh", "max", "ultra"];
const LOW_EFFORTS = new Set(["low", "minimal", "none"]);
function preferredDefaultEffort(options) {
    if (!options?.length) return "";
    return ["high", "xhigh", "max", "medium"].find(level => options.includes(level)) ?? "";
}
const DIMENSION_STATES = {
    full: ["满血", "good"], pass: ["达标", "info"], degraded: ["疑似降智", "bad"], na: ["不适用", "dim"],
};
const GRADIENT_STATES = {
    healthy: ["梯度正常", "good"], flat_warning: ["疑似假高强度", "bad"],
    inverted: ["高强度倒挂", "bad"], inconclusive: ["触顶待复测", "warn"],
};
const TOKENIZER_STATES = {
    matched: ["家族匹配", "good"], mismatch: ["疑似套壳", "bad"],
    spoofed_usage: ["疑似伪造 usage", "bad"], inconclusive: ["未定论", "warn"], skipped: ["已跳过", "dim"],
};
const TOKENIZER_DIMENSIONS = { digits: "数字", cjk: "中文", whitespace_code: "代码缩进", multilingual: "多语言" };
const TOKENIZER_STREAM_MODES = { single_digit: "逐位数字", grouped_digits: "成组数字", unknown: "分块未定论" };
const STANDARD_SOURCES = { suite: "题库自定义标准", builtin: "内置模型标准", profile: "评判画像标准" };
const TELEMETRY_MODES = { tokens_and_duration: "Token 与耗时", duration_or_density: "耗时或事件密度", none: "不要求遥测" };

function modelVendorPattern(globs) {
    const alternatives = globs.split("|").map(glob => glob.split("*")
        .map(part => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".*"));
    return new RegExp(`^(?:${alternatives.join("|")})(?!.)`, "s");
}

function inferCapabilityBandLocally(model) {
    const leaf = (model ?? "").trim().toLowerCase().replaceAll("_", "-").split("/").pop();
    const base = leaf.replace(/(?::(?:free|thinking))+$/, "");
    const match = MODEL_CAPABILITY_PATTERNS.find(([, pattern]) => pattern.test(leaf) || pattern.test(base));
    if (match) return match[0];
    if (/\b(?:astra|fable|mythos|carbon)\b/.test(leaf)) return "apex";
    if (/\b(?:mini|flash|haiku|nano|lite|luna|hydrogen|turbo|air|7b|8b|14b)\b/.test(leaf)) return "fast";
    if (!/\b(?:terra|sonnet)\b/.test(leaf)
        && /\b(?:o[134]|opus|gpt-6|sol|pro|neon|deepseek-r1|reasoner|qwq|glm-5|glm-4\.7|kimi-k2|minimax-m2|grok-4|devstral|maverick|405b)\b/.test(leaf)) {
        return "flagship";
    }
    return "balanced";
}

function inferVendorLocally(model, agent, modelTracks = []) {
    // Python's casefold has additional mappings that can affect the ASCII vendor patterns.
    const path = (model ?? "").replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu, "")
        .toLowerCase().replace(/[ßŉſǰẖẗẘẙẚﬀﬁﬂﬃﬄﬅﬆ]/g, char => ASCII_CASE_FOLDS[char]).replaceAll("_", "-");
    const leaf = path.slice(path.lastIndexOf("/") + 1);
    const base = leaf.replace(/(?::(?:free|thinking))+$/, "");
    const match = MODEL_VENDOR_PATTERNS.find(([, pattern]) => pattern.test(leaf) || pattern.test(base))
        ?? MODEL_VENDOR_PATTERNS.find(([, , pattern]) => pattern.test(path));
    if (match) {
        const trackId = MODEL_TRACK_PATTERNS.find(([, pattern]) => pattern.test(leaf) || pattern.test(base))?.[0];
        const track = modelTracks.find(item => item.track_id === trackId && item.vendor_id === match[0]);
        return { vendor_id: match[0], matched_by: "model", model_track: track?.track_id, model_track_label: track?.label };
    }
    const defaultVendor = path ? null : AGENT_DEFAULT_VENDORS[agent];
    return defaultVendor ? { vendor_id: defaultVendor, matched_by: "agent_default" }
        : { vendor_id: "generic", matched_by: "fallback" };
}

document.addEventListener?.("DOMContentLoaded", () => {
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

function validSettingsUrl(value) {
    if (!/^https?:\/\/[^/]/i.test(value) || /[\s\\]/.test(value)) return false;
    try {
        const url = new URL(value);
        return Boolean(url.hostname) && !(url.username || url.password || url.search || url.hash);
    } catch {
        return false;
    }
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
    let lastPollAt = 0;
    let onVisibilityChange = null;
    let healthRequest = null;
    let snifferRequest = null;
    let snifferEpoch = 0;
    let historyEpoch = 0;
    let baselineEpoch = 0;
    let modelEpoch = 0;
    let suiteEpoch = 0;
    let vendorEpoch = 0;
    let suiteRequestKey = null;
    let vendorContextReady = false;
    let selectionEpoch = 0;
    let globalCompletionEpoch = 0;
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
    const reducedMotionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
    let onColorSchemeChange = null;
    let onReducedMotionChange = null;
    let onDesktopReady = null;
    let settingsOriginal = null;
    let settingsAnimator = null;
    let renderedPreviewTick = -1;
    let updateCheckTimer = null;
    let disposed = false;

    return {
        health: null, config: { ...DEFAULT_SETTINGS }, settingsDraft: {}, settingsError: "", saving: false,
        settingsTabs: SETTINGS_TABS, companionModes: COMPANION_MODES,
        petPreviewMoods: PET_PREVIEW_MOODS, petSizeOptions: PET_SIZE_OPTIONS, petEdgeDelayOptions: PET_EDGE_DELAY_OPTIONS,
        settingsTab: "general", settingsOpen: false, settingsPetCanvasReady: false, petPreviewMood: "idle", petPreviewTick: 0, desktopMode: false,
        theme: readStoredTheme(), systemDark: Boolean(colorSchemeQuery?.matches),
        isWindows: /win/i.test(globalThis.navigator?.platform || globalThis.navigator?.userAgent || ""),
        reducedMotion: Boolean(reducedMotionQuery?.matches),
        agent: "codex", historyAgent: "", agents: [], agentCatalogs: {}, clearApiKey: false,
        profiles: [], modelProfile: "auto", judgeOverride: null, clearJudgeKey: false, judgeTest: null, testingJudge: false,
        codexModels: [], detectedModel: null, detectedEffort: null, refreshingModels: false,
        selectedModel: "", manualModel: "", reasoningEffort: "high", effortTouched: false,
        standardPreview: null, standardPending: false, standardUnavailable: false,
        effortGradientCheck: false, compareLowEffort: "low", compareHighEffort: "",
        seedInput: "",
        vendors: [], modelTracks: [], vendorOverride: "auto", bandOverride: "auto", detectedVendor: null, selectedTier: "standard",
        suites: [], selectedSuite: "standard", suiteDetails: Object.create(null), suiteError: "", suiteNotice: "",
        importErrors: [], uploading: false, dragging: false, pendingDelete: null,
        activeId: null, liveRecord: null, liveNetwork: null, liveTokenizer: null, liveCases: [], progress: null,
        viewMode: "live", historicalRecord: null, selectedHistory: null, starting: false, cancelling: false,
        probing: false, forceRefresh: false, masked: false,
        wsStatus: "connecting", logs: [], logFilter: "all", autoScroll: true,
        sniffer: { running: false, captured_requests: 0 }, sniffEvents: [], switchingSniffer: false,
        chartReady: Boolean(window.Chart), tab: "history", historyTier: "", historyModel: "", historyOffset: 0,
        knownHistoryModels: [],
        historyTotal: 0, historyRows: [], historyLoading: false, baseline: null,
        compareIds: [], compareMeta: {}, showHiddenCompare: false, comparison: null, comparing: false, comparisonMetrics: COMPARISON_METRICS,
        companionSurfaceOptions: COMPANION_SURFACE_OPTIONS,
        notice: null, clipboardText: "",
        updateState: null, updateChecking: false,
        authCache: null, authReset: null, authError: "", authLoading: false, authResetting: false, authConfirm: null,
        sections: SECTIONS,

        init() {
            this.applyTheme(this.theme);
            this.desktopMode = Boolean(window.pywebview?.api);
            onDesktopReady = () => {
                this.desktopMode = true;
                this.refreshNativeTransparency();
            };
            window.addEventListener("pywebviewready", onDesktopReady);
            window.addEventListener("focus", this.refreshNativeTransparency);
            this.refreshNativeTransparency();
            api("/api/desktop/status").then(status => {
                if (!disposed && status?.desktop_mode) this.desktopMode = true;
            }).catch(() => {});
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
            if (reducedMotionQuery) {
                onReducedMotionChange = event => {
                    this.reducedMotion = Boolean(event.matches);
                    settingsAnimator?.setReducedMotion?.(this.reducedMotion);
                };
                if (reducedMotionQuery.addEventListener) reducedMotionQuery.addEventListener("change", onReducedMotionChange);
                else if (reducedMotionQuery.addListener) reducedMotionQuery.addListener(onReducedMotionChange);
            }
            this.$watch("sessionPoisoning", suspected => {
                if (suspected) this.refreshAuthStatus();
            });
            this.$watch("standardQuery", query => this.queueStandard(query));
            this.$watch("dimensions", () => this.queueRadar());
            this.connectFeed("global");
            lastPollAt = Date.now();
            this.refreshHealth();
            this.refreshSniffer(true);
            api("/api/profiles").then(profiles => this.profiles = profiles)
                .catch(error => this.reportError(error, "加载评判画像失败"));
            const vendors = api("/api/vendors").then(response => {
                this.vendors = response.vendors;
                this.modelTracks = response.model_tracks ?? [];
            })
                .catch(error => this.reportError(error, "加载模型厂商失败"));
            Promise.all([vendors, this.loadConfig()]).then(() => {
                if (disposed) return;
                this.detectedVendor = inferVendorLocally(this.effectiveModel, this.agent, this.modelTracks);
                vendorContextReady = true;
                this.refreshUpdateStatus();
                if (this.config.auto_check_updates !== false) {
                    updateCheckTimer = window.setTimeout(() => {
                        if (!disposed) this.checkForUpdates(false, { silent: true });
                    }, 3500);
                }
                return Promise.all([this.loadSuites(), this.refreshModels(), this.refreshAgents(), this.loadHistory(0)]);
            }).catch(error => {
                this.reportError(error, "加载配置或题库失败");
            });
            if (document.addEventListener) {
                onVisibilityChange = () => {
                    if (!disposed && !document.hidden) this.runPollTick(true);
                };
                document.addEventListener("visibilitychange", onVisibilityChange);
            }
            if (poll !== null) window.clearInterval(poll);
            poll = window.setInterval(() => this.runPollTick(false), POLL_ACTIVE_MS);
            this.queueChart();
        },

        runPollTick(force = false) {
            if (disposed) return;
            const now = Date.now();
            const wsOpen = typeof WebSocket !== "undefined" ? WebSocket.OPEN : 1;
            for (const feed of Object.values(feeds)) {
                if (feed.socket?.readyState === wsOpen && now - feed.seen > 40000) {
                    feed.socket.close();
                }
            }
            const hiddenIdle = Boolean(document.hidden)
                && !this.activeId && !this.starting && !this.cancelling && !this.probing && !this.updateBusy;
            if (!force && hiddenIdle && now - lastPollAt < POLL_HIDDEN_IDLE_MS) return;
            lastPollAt = now;
            this.refreshHealth();
            this.refreshSniffer(this.tab === "sniffer" && feeds.global.socket?.readyState !== wsOpen);
        },

        destroy() {
            disposed = true;
            if (onDesktopReady) window.removeEventListener("pywebviewready", onDesktopReady);
            window.removeEventListener("focus", this.refreshNativeTransparency);
            if (onVisibilityChange && document.removeEventListener) {
                document.removeEventListener("visibilitychange", onVisibilityChange);
                onVisibilityChange = null;
            }
            if (colorSchemeQuery && onColorSchemeChange) {
                if (colorSchemeQuery.removeEventListener) colorSchemeQuery.removeEventListener("change", onColorSchemeChange);
                else if (colorSchemeQuery.removeListener) colorSchemeQuery.removeListener(onColorSchemeChange);
            }
            if (reducedMotionQuery && onReducedMotionChange) {
                if (reducedMotionQuery.removeEventListener) reducedMotionQuery.removeEventListener("change", onReducedMotionChange);
                else if (reducedMotionQuery.removeListener) reducedMotionQuery.removeListener(onReducedMotionChange);
            }
            if (poll !== null) {
                window.clearInterval(poll);
                poll = null;
            }
            window.clearTimeout(updateCheckTimer);
            this.closeFeed("global");
            this.closeFeed("run");
            if (animation !== null) cancelAnimationFrame(animation);
            if (radarAnimation !== null) cancelAnimationFrame(radarAnimation);
            window.clearTimeout(standardTimer);
            standardRequest?.abort();
            chart?.destroy();
            radar?.destroy();
            settingsAnimator?.destroy();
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
        get tokenizerReport() {
            const saved = this.record?.tokenizer_report ?? this.score?.tokenizer_report;
            return this.viewMode === "history" ? saved : this.liveTokenizer ?? saved;
        },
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
            if (this.effectiveModelTrack) return this.effectiveModelTrack.vendor_id;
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
        get detectedCapabilityBand() {
            return this.detectedVendor?.capability_band ?? inferCapabilityBandLocally(this.effectiveModel);
        },
        get effectiveCapabilityBand() {
            if (this.effectiveModelTrack) return this.effectiveModelTrack.capability_band;
            return this.bandOverride === "auto" ? this.detectedCapabilityBand : this.bandOverride;
        },
        get autoModelTrack() {
            return this.vendorOverride === "auto" ? this.detectedVendor?.model_track : undefined;
        },
        get effectiveModelTrack() {
            const id = this.bandOverride.startsWith("track:") ? this.bandOverride.slice(6)
                : this.bandOverride === "auto" ? this.autoModelTrack : undefined;
            return this.modelTracks.find(track => track.track_id === id);
        },
        get detectedBandShortName() { return CAPABILITY_BAND_SHORT[this.detectedCapabilityBand]; },
        get loadedVendorId() { return this.suites.find(suite => suite.is_builtin && suite.vendor_id)?.vendor_id; },
        get loadedCapabilityBand() {
            const suite = this.suites.find(item => item.is_builtin && item.vendor_id);
            return suite ? (suite.capability_band ?? "balanced") : undefined;
        },
        get loadedModelTrack() {
            return this.suites.find(suite => suite.is_builtin && suite.vendor_id)?.model_track ?? "";
        },
        get requestedSuiteKey() {
            return `${this.effectiveVendorId}:${this.effectiveCapabilityBand}:${this.effectiveModelTrack?.track_id ?? ""}`;
        },
        get loadedSuiteKey() {
            return `${this.loadedVendorId}:${this.loadedCapabilityBand}:${this.loadedModelTrack}`;
        },
        get visibleSuites() { return this.suites; },
        get currentSuite() { return this.suites.find(suite => suite.id === this.selectedSuite); },
        get choosingManualModel() { return this.selectedModel === MANUAL_MODEL; },
        get agentOptions() {
            return Object.entries(AGENTS).map(([id, agent]) => ({
                id, name: agent.name, short: agent.short, available: this.agents.find(item => item.agent_id === id)?.available,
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
        get lowEffortSelected() {
            return this.supportsReasoning && LOW_EFFORTS.has(String(this.reasoningEffort || "").toLowerCase());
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
        get updateBusy() {
            return ["downloading", "verifying", "extracting", "installing"].includes(this.updateState?.state);
        },
        get showUpdateBanner() {
            return Boolean(this.updateState && (this.updateBusy || (this.updateState.update_available && !this.updateState.ignored)));
        },
        get updateProgressValue() {
            const state = this.updateState?.state;
            if (state === "installing") return 100;
            if (state === "downloading" && this.updateState?.total_bytes) {
                return Math.max(0, Math.min(100, Math.round(this.updateState.progress_percent || 0)));
            }
            return null;
        },
        get updateProgressText() {
            const status = this.updateState;
            if (!status) return "";
            if (status.state === "downloading") {
                const mb = bytes => `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
                if (status.total_bytes) {
                    return `${Math.round(status.progress_percent || 0)}% (${mb(status.downloaded_bytes)} / ${mb(status.total_bytes)})`;
                }
                return mb(status.downloaded_bytes);
            }
            return "";
        },
        get updateStageText() {
            const labels = {
                checking: "正在检查更新…",
                downloading: "正在下载新版本…",
                verifying: "正在校验 SHA-256…",
                extracting: "正在安全解压并验包…",
                installing: "准备完成，正在重启应用…",
            };
            return labels[this.updateState?.state] || "更新中…";
        },
        get updateBadge() {
            const status = this.updateState;
            if (this.updateChecking || status?.state === "checking") return ["检查中…", "info"];
            if (this.updateBusy) return [this.updateStageText, "info"];
            if (!status || status.state === "idle") return ["未检查", "dim"];
            if (status.state === "error") return ["更新异常", "bad"];
            if (status.update_available) {
                return [status.ignored ? `已忽略 v${status.latest_version}` : `可更新 v${status.latest_version}`, status.ignored ? "dim" : "info"];
            }
            return ["已是最新", "good"];
        },
        applyUpdateState(state) {
            if (!state || typeof state !== "object") return;
            this.updateState = state;
        },
        async refreshUpdateStatus() {
            try {
                const state = await api("/api/update/status");
                if (!disposed) this.applyUpdateState(state);
            } catch {}
        },
        async checkForUpdates(force = true, options = {}) {
            if (this.updateChecking || this.updateBusy) return;
            this.updateChecking = true;
            try {
                const state = await api("/api/update/check", jsonRequest("POST", { force: Boolean(force) }));
                if (disposed) return;
                this.applyUpdateState(state);
                if (!options.silent) {
                    if (state.state === "error") this.notify(`检查更新失败：${state.error || "请检查网络或代理"}`, "bad");
                    else if (state.update_available) this.notify(`发现新版本 v${state.latest_version}`, "info");
                    else this.notify(`当前 v${state.current_version} 已是最新版本`, "good");
                }
            } catch (error) {
                if (!options.silent) this.reportError(error, "检查更新失败");
            } finally {
                this.updateChecking = false;
            }
        },
        async installUpdate() {
            if (this.updateBusy) return;
            if (this.activeId) {
                this.notify("当前有诊断任务运行中，请等待完成或中止后再更新", "warn");
                return;
            }
            try {
                const state = await api("/api/update/install", jsonRequest("POST", {}));
                if (!disposed) this.applyUpdateState(state);
                this.notify(`开始下载 v${state.latest_version || ""}，校验完成后将自动重启`, "info");
            } catch (error) {
                this.reportError(error, "启动自动更新失败");
            }
        },
        async ignoreCurrentUpdate() {
            const version = this.updateState?.latest_version;
            if (!version) return;
            try {
                const state = await api("/api/update/ignore", jsonRequest("POST", { version }));
                if (!disposed) this.applyUpdateState(state);
                this.notify(`已忽略 v${version}，可随时在设置中重新检查`);
            } catch (error) {
                this.reportError(error, "忽略更新失败");
            }
        },
        async clearIgnoredUpdate() {
            try {
                const state = await api("/api/update/ignore", jsonRequest("POST", { version: null }));
                if (!disposed) this.applyUpdateState(state);
            } catch (error) {
                this.reportError(error, "恢复更新提示失败");
            }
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
        tokenizerState(status) { return TOKENIZER_STATES[status] ?? TOKENIZER_STATES.inconclusive; },
        tokenizerDimension(dimension) { return TOKENIZER_DIMENSIONS[dimension] ?? dimension; },
        tokenizerStreamMode(mode) { return TOKENIZER_STREAM_MODES[mode] ?? TOKENIZER_STREAM_MODES.unknown; },
        standardSource(source) { return STANDARD_SOURCES[source] ?? "—"; },
        telemetryLabel(mode) { return TELEMETRY_MODES[mode] ?? mode; },
        time(date, showDate = false) { return shortTime(date, showDate); },
        tierName(tier) { return TIERS[tier]?.[0] ?? (tier === "network" ? "纯网络" : "自定义"); },
        suiteDisplayName(suite) {
            if (suite.is_builtin && suite.vendor_id) return FUSED_TIER_LABELS[suite.tier] ?? suite.name;
            return suite.tier === "vendor" || !suite.is_builtin ? suite.name : this.tierName(suite.tier);
        },
        suiteTargetLabel(suite) {
            const names = {codex: "Codex", claude_code: "Claude", gemini_cli: "Gemini", deepseek_harness: "DSH", openai_api: "API"};
            return (suite.target_agents ?? []).map(id => `${names[id] ?? id} 专属`).join(" / ");
        },
        suiteDrawerLabel(suite) {
            if (!suite.is_builtin) return "自定义";
            if (suite.model_track) return this.modelTrackTierLabel(suite.model_track, suite.tier);
            if (suite.vendor_id) {
                const vendor = this.vendors.find(item => item.vendor_id === suite.vendor_id);
                const band = suite.capability_band;
                const bandLabel = band === "fast" || band === "flagship" || band === "apex" ? ` ${CAPABILITY_BAND_SHORT[band]}` : "";
                return `${vendor?.short_name ?? suite.vendor_id}${bandLabel} · ${FUSED_TIER_LABELS[suite.tier] ?? suite.tier}`;
            }
            return suite.tier === "vendor" ? this.suiteTargetLabel(suite) : `内置 · ${this.tierName(suite.tier)}`;
        },
        historyTierLabel(row) {
            const suiteId = row.suite_id ?? "";
            const trackMatch = /^model_(.+)_(lite|standard|deep|ultra)$/.exec(suiteId);
            if (trackMatch && this.modelTracks.some(track => track.track_id === trackMatch[1])) {
                return this.modelTrackTierLabel(trackMatch[1], trackMatch[2]);
            }
            const match = /^(.+?)(?:_(fast|flagship|apex))?_(lite|standard|deep|ultra)$/.exec(suiteId);
            if (match) {
                const [, vendorId, band, tier] = match;
                const vendor = this.vendors.find(item => item.vendor_id === vendorId);
                const bandLabel = band ? ` ${CAPABILITY_BAND_SHORT[band]}` : "";
                if (vendor) return `${vendor.short_name}${bandLabel} · ${FUSED_TIER_LABELS[tier]}`;
            }
            if (row.tier === "vendor" && Object.hasOwn(LEGACY_VENDOR_NAMES, suiteId)) return LEGACY_VENDOR_NAMES[suiteId];
            return this.tierName(row.tier);
        },
        modelTrackTierLabel(trackId, tier) {
            const track = this.modelTracks.find(item => item.track_id === trackId);
            return `${track?.label ?? trackId} 专属 · ${FUSED_TIER_LABELS[tier] ?? tier}`;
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
            try {
                this.agents = await api("/api/agents");
                this.syncDefaultEffort();
            } catch (error) {
                this.reportError(error, "加载软件状态失败");
            }
        },
        syncDefaultEffort() {
            if (!this.supportsReasoning) {
                this.reasoningEffort = "";
                return;
            }
            if ((!this.effortTouched && !this.reasoningEffort)
                    || (this.reasoningEffort && !this.effortOptions.includes(this.reasoningEffort))) {
                this.reasoningEffort = preferredDefaultEffort(this.effortOptions);
            }
        },
        switchAgent(id) {
            if (id === this.agent || !AGENTS[id]) return;
            modelSelections.set(this.agent, {
                selectedModel: this.selectedModel, manualModel: this.manualModel,
                reasoningEffort: this.reasoningEffort, effortTouched: this.effortTouched,
            });
            this.agent = id;
            if (this.viewMode === "history") this.returnLive();
            Object.assign(this, modelSelections.get(id) ?? {
                selectedModel: id === "codex" ? this.config.codex_model ?? "" : "", manualModel: "",
                reasoningEffort: "high", effortTouched: false,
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
            this.syncDefaultEffort();
            this.detectedVendor = inferVendorLocally(this.effectiveModel, this.agent, this.modelTracks);
            if (vendorContextReady) this.refreshVendorSuites();
        },
        vendorOverrideChanged() {
            if (this.bandOverride.startsWith("track:")) this.bandOverride = "auto";
            if (vendorContextReady) this.refreshVendorSuites(true);
        },
        bandOverrideChanged() {
            if (vendorContextReady) this.refreshVendorSuites(true);
        },
        get petCharactersList() {
            return Object.entries(window.SanityPetArt?.PET_CHARACTERS ?? {}).map(([id, pet]) => ({ ...pet, id }));
        },
        get companionButtonLabel() {
            return this.config.companion_mode === "floating" ? "切到悬浮窗" : "切到桌宠";
        },
        get companionBadgeText() {
            if (this.config.companion_mode === "floating") return "悬浮窗";
            const art = window.SanityPetArt;
            return art?.PET_CHARACTERS[art.resolvePetCharacter(this.config, this.agent)]?.name ?? "";
        },
        petCardAvatarHtml(id) {
            return window.SanityPetArt?.renderPetSvg(id, "idle", { idPrefix: "settings-card-" + id }) ?? "";
        },
        get settingsHeading() {
            const pane = SETTINGS_TABS.find(item => item.id === this.settingsTab);
            return pane ? `设置 · ${pane.label}` : "设置";
        },
        async refreshNativeTransparency() {
            try {
                const reduced = await window.pywebview?.api?.get_reduce_transparency?.();
                if (!disposed && typeof reduced === "boolean") {
                    document.documentElement.toggleAttribute("data-reduce-transparency", reduced);
                }
            } catch {}
        },
        resolvePreviewPose(characterId, pose, tick = 0) {
            if (pose !== "signature") return pose;
            const actions = window.SanityPetArt?.PET_CHARACTERS[characterId || "codex"]?.signatureActions;
            return actions?.length ? actions[Math.abs(tick) % actions.length] : "idle";
        },
        syncSettingsPetPreview(tab, mode, characterId, pose, tick, open) {
            const visible = open && tab === "companion" && mode === "pet";
            settingsAnimator?.setActive(visible);
            if (!visible) return;
            const resolvedPose = this.resolvePreviewPose(characterId, pose, tick);
            const canvas = this.$refs.settingsPetCanvas;
            const Animator = window.SanityPetAnimator?.PetCanvasAnimator;
            if (!settingsAnimator && Animator && canvas) {
                const candidate = new Animator(canvas, { characterId, mood: resolvedPose });
                if (candidate.ctx) {
                    settingsAnimator = candidate;
                    this.settingsPetCanvasReady = true;
                } else candidate.destroy();
            }
            if (settingsAnimator) {
                settingsAnimator.setState({ characterId, pose: resolvedPose, restart: renderedPreviewTick !== tick && renderedPreviewTick >= 0 });
                renderedPreviewTick = tick;
            }
        },
        setSettingsTab(tab) {
            if (!SETTINGS_TABS.some(item => item.id === tab)) tab = "general";
            this.settingsTab = tab;
            try { window.localStorage.setItem(SETTINGS_TAB_STORAGE_KEY, tab); } catch {}
        },
        settingsShortcut(event) {
            if (event.key !== "," || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return;
            event.preventDefault();
            if (!event.repeat) this.openSettings();
        },
        get settingsPetPreviewHtml() {
            const id = this.settingsDraft.pet_character || "codex";
            const pose = this.resolvePreviewPose(id, this.petPreviewMood, this.petPreviewTick);
            return window.SanityPetArt?.renderPetSvg(id, pose, {
                idPrefix: "settings-preview-" + this.petPreviewTick,
            }) ?? "";
        },
        get settingsPetPreviewLine() {
            const id = this.settingsDraft.pet_character || "codex";
            if (this.petPreviewMood === "signature") {
                const pose = this.resolvePreviewPose(id, "signature", this.petPreviewTick);
                return window.SanityPetArt?.PET_SIGNATURE_ACTIONS[pose]?.label ?? "";
            }
            const mood = this.petPreviewMood === "idle" ? "greeting" : this.petPreviewMood;
            return window.SanityPetArt?.buildSpeechLine(id, mood, {
                score: PET_PREVIEW_SCORES[mood],
            }) ?? "";
        },
        selectSettingsPet(id) {
            this.settingsDraft.pet_character = id;
            this.petPreviewTick++;
        },
        setPetPreviewMood(mood) {
            this.petPreviewMood = mood;
            this.petPreviewTick++;
        },
        moveSettingsTab(event) {
            const index = SETTINGS_TABS.findIndex(tab => tab.id === this.settingsTab);
            const last = SETTINGS_TABS.length - 1;
            const positions = {
                Home: 0, End: last,
                ArrowLeft: index - 1, ArrowUp: index - 1, ArrowRight: index + 1, ArrowDown: index + 1,
            };
            if (!Object.hasOwn(positions, event.key)) return;
            event.preventDefault();
            const next = (positions[event.key] + SETTINGS_TABS.length) % SETTINGS_TABS.length;
            this.setSettingsTab(SETTINGS_TABS[next].id);
            event.currentTarget.querySelectorAll('[role="tab"]')[next]?.focus();
        },
        async openSettings(tab) {
            const dialog = this.$refs.settingsDialog;
            if (tab === undefined && dialog.open) return;
            if (tab === undefined) {
                try { tab = window.localStorage.getItem(SETTINGS_TAB_STORAGE_KEY); } catch {}
            }
            this.setSettingsTab(tab ?? this.settingsTab);
            if (dialog.open) return;
            this.setPetPreviewMood("idle");
            settingsOriginal = { ...DEFAULT_SETTINGS, ...this.config };
            this.settingsDraft = { ...settingsOriginal };
            this.settingsDraft.openai_api_key = "";
            this.settingsDraft.judge_api_key = "";
            this.clearApiKey = false;
            this.clearJudgeKey = false;
            this.judgeTest = null;
            this.settingsError = "";
            this.clipboardText = "";
            this.authConfirm = null;
            dialog.showModal();
            this.settingsOpen = true;
            this.refreshAuthStatus();
        },
        async summonCompanion() {
            if (this.config.companion_mode === "off") {
                this.openSettings("companion");
                this.notify("请先选择桌宠或悬浮窗模式");
                return;
            }
            try {
                let result;
                if (window.pywebview?.api?.show_companion) {
                    result = await window.pywebview.api.show_companion();
                } else if (this.desktopMode) {
                    result = await api("/api/desktop/companion", { method: "POST" });
                } else {
                    window.open("/companion", "_blank", "noopener");
                    this.notify("已在新标签页打开伴侣预览（桌面 App 关闭主窗口自动驻留）");
                }
                if (result?.ok === false) throw new Error(result.reason || "桌面伴侣暂不可用");
                if (this.isWindows && this.config.companion_mode === "pet" && this.reducedMotion) {
                    this.notify("已切到桌宠：检测到 Windows 系统「动画效果」已关闭，桌宠暂为静态模式；可在 设置 → 辅助功能 → 视觉效果 开启以恢复动效", "warn");
                }
            } catch (error) {
                this.reportError(error, "无法切换桌面伴侣");
            }
        },
        isCliJudgeProvider(provider) {
            return CLI_JUDGE_PROVIDERS.has(provider);
        },
        get judgeModelPlaceholder() {
            return JUDGE_MODEL_PLACEHOLDERS[this.settingsDraft.judge_provider] || "输入独立的裁判模型 ID";
        },
        setJudgeProvider(provider) {
            const nextUrl = JUDGE_URLS[provider];
            if (nextUrl && (!this.settingsDraft.judge_base_url
                    || Object.values(JUDGE_URLS).includes(this.settingsDraft.judge_base_url))) {
                this.settingsDraft.judge_base_url = nextUrl;
            }
            this.settingsDraft.judge_provider = provider;
            this.judgeTest = null;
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
        async saveSettings(options = {}) {
            if (this.saving) return;
            this.saving = true;
            this.settingsError = "";
            try {
                const draft = { ...this.settingsDraft };
                for (const name of ["proxy_override", "codex_binary", "codex_model", "claude_binary", "gemini_binary", "dsh_binary", "agy_binary"]) {
                    draft[name] = String(draft[name] ?? "").trim() || null;
                }
                draft.sniffer_upstream_url = String(draft.sniffer_upstream_url ?? "").trim();
                draft.sniffer_port = Number(draft.sniffer_port);
                draft.case_timeout_multiplier = Number(draft.case_timeout_multiplier);
                draft.theme = normalizeTheme(draft.theme ?? this.theme);
                draft.openai_api_base_url = String(draft.openai_api_base_url ?? "").trim();
                draft.openai_api_key_env = String(draft.openai_api_key_env ?? "").trim();
                draft.openai_api_key = this.clearApiKey ? "" : String(draft.openai_api_key ?? "").trim() || null;
                draft.judge_base_url = String(draft.judge_base_url ?? "").trim();
                draft.judge_api_key_env = String(draft.judge_api_key_env ?? "").trim();
                draft.judge_model = String(draft.judge_model ?? "").trim() || null;
                draft.judge_api_key = this.clearJudgeKey ? "" : String(draft.judge_api_key ?? "").trim() || null;
                draft.pet_follow_agent = Boolean(draft.pet_follow_agent);
                draft.companion_on_top = Boolean(draft.companion_on_top);
                draft.companion_hide_taskbar = Boolean(draft.companion_hide_taskbar);
                draft.pet_edge_cling_enabled = Boolean(draft.pet_edge_cling_enabled);
                draft.pet_edge_cling_delay_sec = Number(draft.pet_edge_cling_delay_sec);
                draft.auto_check_updates = Boolean(draft.auto_check_updates);
                draft.launch_at_login = Boolean(draft.launch_at_login);
                delete draft.openai_api_key_set;
                delete draft.judge_api_key_set;
                delete draft.launch_at_login_supported;
                delete draft.launch_at_login_reason;

                const cliJudge = this.isCliJudgeProvider(draft.judge_provider);
                const envName = /^[A-Za-z_][A-Za-z0-9_]*$/;
                const checks = [
                    ["openai_api_base_url", validSettingsUrl(draft.openai_api_base_url),
                        "请输入有效的 OpenAI 兼容 HTTP(S) Base URL，不能含凭据、查询参数或片段。"],
                    ["openai_api_key_env", envName.test(draft.openai_api_key_env),
                        "API Key 环境变量名须以字母或下划线开头，且仅含字母、数字或下划线。"],
                    ["judge_base_url", cliJudge || validSettingsUrl(draft.judge_base_url),
                        "请输入有效的裁判 HTTP(S) Base URL，不能含凭据、查询参数或片段。"],
                    ["judge_api_key_env", cliJudge || envName.test(draft.judge_api_key_env),
                        "裁判 API Key 环境变量名须以字母或下划线开头，且仅含字母、数字或下划线。"],
                    ["sniffer_upstream_url", validSettingsUrl(draft.sniffer_upstream_url),
                        "请输入有效的嗅探代理 HTTP(S) 上游地址，不能含凭据、查询参数或片段。"],
                    ["sniffer_port", Number.isInteger(draft.sniffer_port) && draft.sniffer_port >= 1 && draft.sniffer_port <= 65535,
                        "嗅探代理监听端口须为 1–65535 的整数。"],
                    ["case_timeout_multiplier", draft.case_timeout_multiplier >= 0.5 && draft.case_timeout_multiplier <= 4,
                        "单题超时倍率须在 0.5–4.0 之间。"],
                    ["pet_edge_cling_delay_sec", Number.isInteger(draft.pet_edge_cling_delay_sec)
                        && draft.pet_edge_cling_delay_sec >= 10 && draft.pet_edge_cling_delay_sec <= 600,
                        "走墙趴边等待时长须为 10–600 秒的整数。"],
                ];
                const invalid = checks.find(([, valid]) => !valid);
                if (invalid) {
                    const [field, , message] = invalid;
                    this.setSettingsTab(SETTINGS_FIELD_TABS[field]);
                    this.settingsError = message;
                    return;
                }

                const previous = this.config;
                // Preserve companion updates received while the user was editing other settings.
                const original = settingsOriginal ?? previous;
                const patch = Object.fromEntries(Object.entries(draft).filter(([key, value]) =>
                    key === "openai_api_key" || key === "judge_api_key"
                        ? value !== null
                        : value !== original[key] && value !== previous[key]));
                const refreshDiagnostics = Object.keys(patch).some(key => !UI_ONLY_CONFIG_KEYS.has(key));
                this.config = await api("/api/config", jsonRequest("PUT", patch));
                themeTouched = true;
                const previousTheme = this.theme;
                this.applyTheme(this.config.theme ?? "light");
                if (this.theme !== previousTheme) {
                    this.queueChart();
                    this.queueRadar();
                }
                this.settingsDraft.openai_api_key = "";
                this.settingsDraft.judge_api_key = "";
                if (this.agent === "codex" && this.config.codex_model !== previous.codex_model) {
                    this.selectedModel = this.config.codex_model ?? "";
                    this.modelChanged();
                }
                this.$refs.settingsDialog.close();
                if (this.isWindows && this.config.companion_mode === "pet" && previous.companion_mode !== "pet"
                        && this.reducedMotion && !options.summon) {
                    this.notify("设置已保存：检测到 Windows 系统「动画效果」已关闭，桌宠将降级为静态模式；可在 设置 → 辅助功能 → 视觉效果 开启", "warn");
                } else {
                    this.notify("设置已保存");
                }
                if (options.summon && this.config.companion_mode !== "off") await this.summonCompanion();
                if (refreshDiagnostics) await Promise.all([this.refreshHealth(), this.refreshModels(), this.refreshAgents()]);
            } catch (error) {
                if (error.status === 422) {
                    const field = error.fields?.[0]?.loc?.find(name => Object.hasOwn(SETTINGS_FIELD_TABS, name));
                    if (field) this.setSettingsTab(SETTINGS_FIELD_TABS[field]);
                }
                this.settingsError = error.fields?.map(item => `${item.loc?.join(" / ") ?? ""} ${item.msg}`).join("；") || error.message;
            } finally {
                this.saving = false;
            }
        },

        refreshVendorSuites(force = false) {
            const key = this.requestedSuiteKey;
            if (!force && suiteRequestKey === key) return;
            if (force || suiteRequestKey !== null || this.loadedSuiteKey !== key) {
                return this.loadSuites().catch(error => this.reportError(error, "加载题库失败"));
            }
            this.loadBaseline();
        },
        async loadSuites() {
            const epoch = ++suiteEpoch;
            suiteRequestKey = this.requestedSuiteKey;
            const params = new URLSearchParams();
            if (this.bandOverride.startsWith("track:")) {
                params.set("model_track", this.bandOverride.slice(6));
            } else {
                params.set("vendor_id", this.vendorOverride);
                params.set("capability_band", this.bandOverride);
                if (this.vendorOverride === "auto" || this.bandOverride === "auto") {
                    params.set("agent_id", this.agent);
                    if (this.effectiveModel) params.set("model", this.effectiveModel);
                }
            }
            if (this.loadedVendorId && this.loadedSuiteKey !== suiteRequestKey) {
                this.suites = this.suites.filter(suite => !suite.is_builtin);
                this.loadBaseline();
            }
            try {
                const suites = await api(`/api/suites?${params}`);
                if (epoch !== suiteEpoch || disposed) return;
                this.suites = suites;
                if (!this.currentSuite) {
                    const vendorSuites = suites.filter(suite => suite.is_builtin && suite.vendor_id);
                    this.selectedSuite = vendorSuites.find(suite => suite.tier === this.selectedTier)?.id
                        ?? vendorSuites.find(suite => suite.tier === "standard")?.id ?? suites[0]?.id ?? "";
                }
                this.loadBaseline();
            } catch (error) {
                if (epoch === suiteEpoch && !disposed) throw error;
            } finally {
                if (epoch === suiteEpoch) suiteRequestKey = null;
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
                            if (this.loadedSuiteKey !== this.requestedSuiteKey) {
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
            this.liveTokenizer = null;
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
                    run_tokenizer_check: this.config.tokenizer_fingerprint_enabled !== false,
                    abort_on_tokenizer_mismatch: this.config.tokenizer_abort_on_mismatch !== false,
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
            this.liveTokenizer = null;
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
            this.wsStatus = main.socket && main.socket.readyState === WebSocket.OPEN ? "connected" : "connecting";
        },

        connectFeed(name) {
            this.closeFeed(name);
            if (disposed || typeof WebSocket === "undefined" || (name === "run" && !this.activeId)) return;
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
                if (!this.activeId && event === "run.completed") {
                    this.refreshHealth();
                    const selection = selectionEpoch;
                    const completion = ++globalCompletionEpoch;
                    this.loadHistory().then(() => {
                        if (!disposed && !this.activeId && selection === selectionEpoch && completion === globalCompletionEpoch) {
                            return this.openHistory(runId);
                        }
                    }).catch(() => {});
                }
                return;
            }
            if (feed === "run" && runId !== this.activeId) return;
            switch (event) {
                case "config.updated": {
                    const previousTheme = this.theme;
                    this.config = { ...this.config, ...payload };
                    this.applyTheme(this.config.theme ?? "light");
                    if (this.theme !== previousTheme) {
                        this.queueChart();
                        this.queueRadar();
                    }
                    if (!this.$refs.settingsDialog?.open) {
                        for (const key of UI_ONLY_CONFIG_KEYS) this.settingsDraft[key] = this.config[key];
                    }
                    break;
                }
                case "update.status":
                    this.applyUpdateState(payload);
                    break;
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
                case "tokenizer.started":
                    this.addLog("benchmark", "正在验证词表指纹…", timestamp);
                    break;
                case "tokenizer.completed": {
                    this.liveTokenizer = payload;
                    const [label, tone] = this.tokenizerState(payload.status);
                    this.addLog("benchmark", `词表指纹 · ${label}`, timestamp, tone === "bad" ? "warn" : "info");
                    break;
                }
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
                for (const row of this.historyRows) {
                    if (this.compareIds.includes(row.run_id)) this.rememberCompareRow(row);
                }
                if (!this.hiddenCompareIds.length) this.showHiddenCompare = false;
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
        get hasHistoryFilter() {
            return Boolean(this.historyAgent || this.historyTier || this.historyModel);
        },
        get visibleCompareIds() {
            const visible = new Set(this.historyRows.map(row => row.run_id));
            return this.compareIds.filter(id => visible.has(id));
        },
        get hiddenCompareIds() {
            const visible = new Set(this.historyRows.map(row => row.run_id));
            return this.compareIds.filter(id => !visible.has(id));
        },
        get hiddenCompareItems() {
            return this.hiddenCompareIds.map(runId => {
                const meta = this.compareMeta[runId];
                if (!meta) return { run_id: runId, label: runId.slice(0, 12), detail: runId };
                const target = meta.codex_model || this.agentName(meta.agent_id);
                const status = meta.status && meta.status !== "completed" ? ` · ${this.statusLabel(meta.status)}` : "";
                const label = `${this.agentName(meta.agent_id)} · ${target}${status}`;
                const detail = [
                    this.agentName(meta.agent_id), meta.codex_model || "默认模型",
                    this.historyTierLabel(meta), this.statusLabel(meta.status),
                    this.time(meta.completed_at ?? meta.started_at, true),
                ].filter(Boolean).join(" · ");
                return { run_id: runId, label, detail };
            });
        },
        rememberCompareRow(row) {
            if (!row?.run_id) return;
            this.compareMeta = {
                ...this.compareMeta,
                [row.run_id]: {
                    run_id: row.run_id, agent_id: row.agent_id, codex_model: row.codex_model,
                    tier: row.tier, suite_id: row.suite_id, status: row.status,
                    started_at: row.started_at, completed_at: row.completed_at,
                    sanity_score: row.sanity_score,
                },
            };
        },
        toggleCompare(rowOrId) {
            const runId = typeof rowOrId === "string" ? rowOrId : rowOrId?.run_id;
            if (!runId) return;
            if (this.compareIds.includes(runId)) {
                this.removeCompareId(runId);
            } else if (this.compareIds.length < 4) {
                const row = typeof rowOrId === "object" ? rowOrId : this.historyRows.find(item => item.run_id === runId);
                if (row) this.rememberCompareRow(row);
                this.compareIds = [...this.compareIds, runId];
            }
        },
        removeCompareId(runId) {
            this.compareIds = this.compareIds.filter(id => id !== runId);
            const nextMeta = { ...this.compareMeta };
            delete nextMeta[runId];
            this.compareMeta = nextMeta;
            if (!this.hiddenCompareIds.length) this.showHiddenCompare = false;
        },
        removeHiddenCompareIds() {
            const hidden = new Set(this.hiddenCompareIds);
            this.compareIds = this.compareIds.filter(id => !hidden.has(id));
            const nextMeta = { ...this.compareMeta };
            for (const id of hidden) delete nextMeta[id];
            this.compareMeta = nextMeta;
            this.showHiddenCompare = false;
        },
        clearCompareIds() {
            this.compareIds = [];
            this.compareMeta = {};
            this.showHiddenCompare = false;
        },
        compareMetric(value, kind = "score") {
            if (!Number.isFinite(value)) return "未测";
            if (kind === "ms") return this.ms(value);
            if (kind === "count") return this.count(value);
            return this.fmt(value, 1);
        },
        compareAttribution(run) {
            if (run?.attribution_title) return run.attribution_title;
            if (run?.status === "failed") return "运行失败";
            if (run?.status === "cancelled") return "已中止";
            return "—";
        },
        compareCaseCell(row, runId) {
            const score = row?.scores?.[runId];
            if (Number.isFinite(score)) return this.fmt(score, 1);
            const status = row?.statuses?.[runId];
            if (status === "error") return "报错 · 未测";
            if (status === "cancelled") return "已中止";
            return "未测";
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
            const accent = dark ? "#4CA3FF" : "#006CE6";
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
                            backgroundColor: dark ? "rgba(76, 163, 255, 0.22)" : "rgba(0, 108, 230, 0.14)", fill: true,
                            pointBackgroundColor: dimensions.map(dimension => unmeasured(dimension) ? (dark ? "#54565F" : "#C7C7CC") : accent),
                            pointBorderColor: dark ? "#1C1D22" : "#FFFFFF", pointRadius: 3, borderWidth: 2,
                        },
                        {
                            label: "当前模型×强度达标线", data: dimensions.map(dimension => dimension.pass_target),
                            borderColor: dark ? "#A1A1A8" : "#5F5F64", borderDash: [5, 4], pointRadius: 0, borderWidth: 1.5, fill: false,
                        },
                    ],
                },
                options: {
                    responsive: true, maintainAspectRatio: false, animation: false,
                    interaction: { mode: "index", intersect: false },
                    scales: {
                        r: {
                            min: 0, max: 100, ticks: { display: false, stepSize: 25 },
                            grid: { color: dark ? "rgba(255, 255, 255, 0.12)" : "rgba(0, 0, 0, 0.08)" },
                            angleLines: { color: dark ? "rgba(255, 255, 255, 0.10)" : "rgba(0, 0, 0, 0.07)" },
                            pointLabels: { color: context => unmeasured(dimensions[context.index])
                                ? (dark ? "#8E8E95" : "#6E6E73") : (dark ? "#E5E5EA" : "#1D1D1F"),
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
            const tickColor = dark ? "#A1A1A8" : "#5F5F64";
            const gridColor = dark ? "rgba(255, 255, 255, 0.08)" : "rgba(0, 0, 0, 0.06)";
            if (this.tab === "compare") {
                if (!this.comparison?.runs.length) return;
                const colors = dark
                    ? ["#4CA3FF", "#32D75B", "#BF5AF2", "#FFAB24"]
                    : ["#006CE6", "#188047", "#8944AB", "#AD4F00"];
                chart = new Chart(this.$refs.trendCanvas, {
                    type: "bar",
                    data: {
                        labels: this.comparisonMetrics.map(([, label]) => label),
                        datasets: this.comparison.runs.map((run, index) => {
                            const statusSuffix = run.status && run.status !== "completed"
                                ? `（${this.statusLabel(run.status)}）` : "";
                            return {
                                label: `${index + 1}. ${run.codex_model ?? this.agentName(run.agent_id)}${statusSuffix}`,
                                data: this.comparisonMetrics.map(([key]) => Number.isFinite(run[key]) ? run[key] : null),
                                backgroundColor: colors[index % colors.length], borderRadius: 5,
                            };
                        }),
                    },
                    options: {
                        responsive: true, maintainAspectRatio: false, animation: false,
                        plugins: {
                            legend: { labels: { color: dark ? "#C7C7CC" : "#48484C" } },
                            tooltip: {
                                callbacks: {
                                    label: context => context.raw == null
                                        ? `${context.dataset.label}：未测`
                                        : `${context.dataset.label}：${this.fmt(context.raw, 1)}`,
                                },
                            },
                        },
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
            const primarySeries = dark ? "#4CA3FF" : "#006CE6";
            const puritySeries = dark ? "#32D75B" : "#188047";
            const thinkingSeries = dark ? "#BF5AF2" : "#8944AB";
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
