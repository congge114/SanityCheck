(() => {
    "use strict";

    const art = window.SanityPetArt;
    const agents = [
        { id: "codex", label: "Codex" }, { id: "claude_code", label: "Claude" },
        { id: "gemini_cli", label: "Gemini" }, { id: "deepseek_harness", label: "DeepSeek" },
        { id: "openai_api", label: "API" },
    ];
    const tiers = [
        { id: "lite", label: "轻量", count: 2 }, { id: "standard", label: "标准", count: 4 },
        { id: "deep", label: "深度", count: 6 }, { id: "ultra", label: "极限", count: 8 },
    ];
    const BAND_LABELS = { fast: "轻量", balanced: "均衡", flagship: "旗舰", apex: "顶配" };
    const IDLE_TO_EDGE_MS = 35000;
    const VERDICT_RECOVERY_MS = 60000;
    const WALK_SPEED_PX_PER_SEC = 210;
    const randomDelay = (min, max) => min + Math.random() * (max - min);
    const nearestSide = ({ x, width, screen_width }) => x + width / 2 < screen_width / 2 ? "left" : "right";
    const onSecondaryScreen = (bounds, pet = null) => {
        if (pet) {
            const cx = pet.x + pet.width / 2;
            const cy = pet.y + pet.height / 2;
            return cx < 0 || cx > bounds.screen_width || cy < (bounds.work_top ?? 0) || cy > bounds.screen_height;
        }
        return (
            (bounds.x < 0 && (bounds.desktop_min_x ?? -Infinity) < 0) ||
            (bounds.x + bounds.width > bounds.screen_width && (bounds.desktop_max_x ?? Infinity) > bounds.screen_width) ||
            (bounds.y < 0 && bounds.desktop_min_y < 0) ||
            (bounds.y + bounds.height > bounds.screen_height && bounds.desktop_max_y > bounds.screen_height)
        );
    };
    const wallX = (side, { screen_width, width }) => side === "left" ? 0 : Math.max(0, screen_width - width);
    const wallY = (side, { screen_height, height, work_top = 0 }) =>
        side === "top" ? work_top : Math.max(work_top, screen_height - height);
    const isHorizontalEdge = (side) => side === "left" || side === "right";
    const clampPosition = (value, min, max) => Math.max(min, Math.min(value, max));

    function petDimensions(scale) {
        return { width: Math.round(176 * scale), height: Math.round(198 * scale) };
    }

    function petOffset(side, vSide, bounds, scale) {
        const pet = petDimensions(scale);
        return {
            x: side === "left" ? 0 : Math.max(0, bounds.width - pet.width),
            y: vSide === "top" ? 0 : Math.max(0, bounds.height - pet.height),
        };
    }

    function petScreenRect(bounds, side, vSide, scale) {
        const offset = petOffset(side, vSide, bounds, scale);
        return { x: bounds.x + offset.x, y: bounds.y + offset.y, ...petDimensions(scale) };
    }

    function desiredVSide(petY, { screen_height, work_top = 0 }, scale) {
        return petY + petDimensions(scale).height / 2 < (work_top + screen_height) / 2 ? "top" : "bottom";
    }

    function edgeDistances(bounds, side, vSide, scale) {
        const pet = petScreenRect(bounds, side, vSide, scale);
        return {
            left: pet.x,
            right: bounds.screen_width - pet.x - pet.width,
            top: pet.y - (bounds.work_top ?? 0),
            bottom: bounds.screen_height - pet.y - pet.height,
        };
    }

    function nearestEdge(bounds, side, vSide, scale) {
        const distances = edgeDistances(bounds, side, vSide, scale);
        return Object.keys(distances).reduce((nearest, edge) => distances[edge] < distances[nearest] ? edge : nearest);
    }

    function buildSpeechBubblePath(width, height, side, vside, inset = 0) {
        if (width < 80 || height < 60) return "";
        const tailHeight = 13;
        const bottom = height - tailHeight - inset;
        const radius = Math.min(20, Math.floor((width - 2 * inset) / 4), Math.floor((bottom - inset) / 2));
        const left = inset;
        const top = inset;
        const right = width - inset;
        const rx = Math.max(inset + radius + 30, right - radius - 2);
        const lx = Math.max(inset + radius + 6, rx - 28);
        const tipX = Math.min(right - 7, rx + 11);
        const tipY = height - inset;
        const flipX = side === "left";
        const flipY = vside === "top";
        const point = (x, y) => [+(flipX ? width - x : x).toFixed(2), +(flipY ? height - y : y).toFixed(2)].join(" ");
        const arc = (x, y) => `A ${radius} ${radius} 0 0 ${flipX === flipY ? 1 : 0} ${point(x, y)}`;
        return [
            `M ${point(left + radius, top)}`,
            `L ${point(right - radius, top)}`,
            arc(right, top + radius),
            `L ${point(right, bottom - radius)}`,
            arc(right - radius, bottom),
            `L ${point(rx, bottom)}`,
            `C ${point(rx + 1.5, bottom + 5)} ${point(tipX - 3, tipY - 3.5)} ${point(tipX, tipY - 1.5)}`,
            `Q ${point(tipX + 1, tipY + .1)} ${point(tipX - 2.2, tipY - .4)}`,
            `C ${point(lx + 18, tipY - 1.2)} ${point(lx + 9, bottom + .5)} ${point(lx, bottom)}`,
            `L ${point(left + radius, bottom)}`,
            arc(left, bottom - radius),
            `L ${point(left, top + radius)}`,
            arc(left + radius, top),
            "Z",
        ].join(" ");
    }
    const petScales = { sm: .85, md: 1, lg: 1.18 };
    const cheerPoses = { codex: "codex_praise", gemini: "gemini_magic", claude: "claude_clawd_cheer" };
    const commonEfforts = ["low", "medium", "high", "xhigh"];
    const stages = {
        detect_routing: "正在检测网络路由…", probe_ip_and_gateways: "正在探测 IP 和网关…",
        compare_exits: "正在比对网络出口…",
    };

    async function request(path, method = "GET", body) {
        const options = { method, cache: "no-store" };
        if (body !== undefined) {
            options.headers = { "Content-Type": "application/json" };
            options.body = JSON.stringify(body);
        }
        const response = await fetch(path, options);
        const data = await response.json().catch(() => null);
        if (response.ok) return data;
        const detail = typeof data?.detail === "string" ? data.detail : data?.detail?.[0]?.msg;
        throw new Error(detail || `请求失败（${response.status}）`);
    }

    function nativeCall(name, ...args) {
        return window.pywebview?.api?.[name]?.(...args);
    }

    function previewDimensions(mode, scale) {
        if (mode === "floating") return [364, 428];
        const canvasScale = Math.max(scale, .96);
        return [Math.min(520, Math.round(476 * canvasScale)), Math.min(560, Math.round(524 * canvasScale))];
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("sanityCompanion", () => {
            let socket, reconnectTimer, clock, speakTimer, quitTimer, dragFrame;
            let idleActionTimer, runPoseTimer, patHoverTimer, patTimer, chatterTimer, interactTimer;
            let panelCloseTimer, runChatterTimer, patComboTimer, verdictResetTimer;
            let edgeTimer, peekTimer, peekEndTimer, autoCollapseTimer, blurTimer, walkFrame, wakeFrame, resolveWakeFrame;
            let walkEpoch = 0, lastClickAt = -Infinity, lastIdlePick = null;
            let animator, hitObserver, hitRoot, lastHitRects;
            let hitQueued = false, hitSending = false, pendingHitRects, hitRevision = 0;
            let patReadyAt = 0, headHover = false, peekHeld = false, petHovered = false;
            let selectGuardUntil = 0, panelInteractGuardUntil = 0, verdictGraceUntil = 0, verdictOpenedAt = -Infinity;
            let previewPosition, previewSize = previewDimensions("pet", 1);
            let previewScreen = [window.innerWidth, window.innerHeight];
            let pointer = null;
            let modelEpoch = 0, vendorEpoch = 0, lastSequence = 0, resizeEpoch = 0;
            let resizeQueue = Promise.resolve();
            let dragRelease = Promise.resolve();
            let edgeMotion = Promise.resolve();
            let stopped = false, quitting = false, handledRunEvent = false, completedRunId = null, displayedProbe = null;
            let animationsPaused = false;
            const systemTheme = matchMedia("(prefers-color-scheme: dark)");
            const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

            const preferredDefaultEffort = (options) => (
                options?.length ? (["high", "xhigh", "max", "medium"].find((level) => options.includes(level)) ?? "") : ""
            );

            return {
                agents, tiers, characters: art.PET_CHARACTERS,
                config: {}, view: "collapsed", panelView: "collapsed", panelClosing: false, desktopMode: false, companionVisible: false,
                openMenu: null, menuIndex: 0, panelHovered: false,
                platform: /win/i.test(globalThis.navigator?.platform || globalThis.navigator?.userAgent) ? "windows" : "other",
                reducedMotionActive: reducedMotion.matches,
                agent: "codex", modelChoice: "", manualModel: "", currentModel: "", models: [],
                vendors: [], detectedVendor: null, agentCapabilities: {}, loadingModels: true,
                tier: "standard", effort: "high", effortTouched: false,
                tokenizerCheckEnabled: true, tokenizerAbortOnMismatch: true,
                activeRunId: null, activeAgent: null, activeModel: null,
                pending: "", cancelling: false, runStartedAt: 0, now: Date.now(),
                progressLabel: "", caseIndex: 0, caseTotal: 0, caseDone: 0,
                lastVerdict: null, lastTitle: "", reaction: 0, actionError: "",
                speaking: false, dragging: false, confirmQuit: false,
                idleAction: null, runPoseAlt: false, runPhase: "idle", runPoseStep: 0, runCaseContext: null,
                patting: false, patCombo: 0, lastPatAt: -Infinity, interactIndex: 0,
                interactPose: null, interactSpeech: "", chatterLine: "", outgoingChatterLine: "", speechSeed: 0,
                edgeState: "none", edgeSide: null, edgePeeking: false, walkFacing: null,
                bubbleSide: "right", bubbleVSide: "bottom", lastActiveAt: Date.now(), waking: false,
                bubbleBoxW: 0, bubbleBoxH: 0, bubblePathD: "", bubbleStrokeD: "", bubbleInnerD: "", bubbleClipPath: "",

                init() {
                    // These callbacks must use Alpine's reactive proxy.
                    systemTheme.addEventListener("change", this._themeListener = () => this.applyTheme());
                    reducedMotion.addEventListener("change", this._motionListener = () => {
                        this.reducedMotionActive = reducedMotion.matches;
                        animator?.setReducedMotion?.(reducedMotion.matches);
                        this.scheduleIdleAction();
                        this.touchActivity();
                        if (reducedMotion.matches && this.edgeState !== "none") this.leaveEdgeCling({ hop: false });
                    });
                    document.addEventListener("visibilitychange", this._visibilityListener = () => this.syncAnimationVisibility());
                    window.__sanityPetDiagnostics = () => animator?.getDiagnostics?.() ?? null;
                    window.addEventListener("pywebviewready", this._desktopListener = () => this.refreshDesktop());
                    window.addEventListener("sanity:companion-shown", this._desktopListener);
                    window.addEventListener("sanity:companion-hidden", this._hiddenListener = () => {
                        this.companionVisible = false;
                        this.pauseAnimations();
                        this.collapse(false, "hide");
                        this.touchActivity();
                    });
                    window.addEventListener("pagehide", this._pageListener = (event) => {
                        if (!event.persisted) this.destroy();
                    });
                    window.addEventListener("resize", this._resizeListener = () => {
                        lastHitRects = null;
                        hitRevision++;
                        this.queueHitRects();
                        if (this.desktopMode) return;
                        previewScreen = [window.innerWidth, window.innerHeight];
                        this.syncWindowSize();
                    });
                    window.addEventListener("blur", this._blurListener = () => this.onWindowBlur());
                    window.addEventListener("sanity:outside-click", this._outsideClickListener = () => this.onOutsideClick());
                    window.addEventListener("sanity:native-hover", this._nativeHoverListener = (event) => this.onNativeHover(event?.detail));
                    window.addEventListener("sanity:native-drag-start", this._nativeDragStartListener = () => this.onNativeDragStart());
                    window.addEventListener("sanity:native-drag-end", this._nativeDragEndListener = (event) => this.onNativeDragEnd(event.detail));
                    window.addEventListener("focus", this._focusListener = () => this.refreshNativeTransparency());
                    this._selectListener = ({ target }) => {
                        if (target?.closest?.(".panel select")) selectGuardUntil = Date.now() + 700;
                        if (target?.closest?.(".panel")) panelInteractGuardUntil = Date.now() + 500;
                    };
                    document.addEventListener("focusin", this._selectListener, true);
                    document.addEventListener("mousedown", this._selectListener, true);
                    this.$watch("animationKey", () => this.syncAnimator());
                    this.$watch("hitLayoutKey", () => this.queueHitRects());
                    this.$watch("chatterLine", () => { if (this.platform === "windows") this.queueHitRects(); });
                    this.$watch("idleActionEligible", () => this.scheduleIdleAction());
                    this.$watch("canPlayIdle", (eligible) => {
                        if (eligible) return;
                        this.clearPat();
                    });
                    this.$watch("characterId", () => { this.interactIndex = 0; });
                    this.$watch("bubbleSide", () => this.queueHitRects());
                    this.$watch("bubbleVSide", () => this.queueHitRects());
                    this.$watch("mode", () => this.queueHitRects());
                    this.$watch("panelView", () => this.queueHitRects());
                    this.$watch("busy", (busy) => {
                        if (!busy) this.setRunPhase("idle");
                        this.interactPose = null;
                        this.interactSpeech = "";
                        this.scheduleRunPose();
                        this.panelActivity();
                    });
                    document.body.classList.toggle("browser-preview", !window.pywebview);
                    this.applyTheme();
                    this.$nextTick(() => {
                        if (stopped) return;
                        const Animator = window.SanityPetAnimator?.PetCanvasAnimator;
                        if (Animator && this.$refs.petCanvas) {
                            animator = new Animator(this.$refs.petCanvas, {
                                active: false, characterId: this.characterId, mood: this.mood, reducedMotion: reducedMotion.matches,
                            });
                            if (animationsPaused) animator.pause?.();
                            this.syncAnimator();
                        }
                        if (window.ResizeObserver) {
                            hitObserver = new window.ResizeObserver(() => {
                                this.syncBubbleGeometry();
                                this.syncHitRects();
                            });
                        }
                        this.syncBubbleGeometry();
                        this.syncHitRects();
                    });
                    this.syncWindowSize();
                    this.refreshDesktop();
                    this.loadInitialState();
                    this.scheduleIdleAction();
                    this.touchActivity();
                    clock = setInterval(() => { if (this.busy) this.now = Date.now(); }, 1000);
                },

                async loadInitialState() {
                    try {
                        const config = await request("/api/config");
                        if (!stopped) this.applyConfig(config, true);
                    } catch (error) {
                        if (stopped) return;
                        this.reportError("无法加载伴侣设置", error);
                        this.loadModels();
                    }
                    if (stopped) return;
                    this.connectEvents();
                    request("/api/agents").then((items) => {
                        if (!stopped) {
                            this.agentCapabilities = Object.fromEntries(items.map((item) => [item.agent_id, item.supports_reasoning_effort]));
                            this.syncDefaultEffort();
                        }
                    }).catch(() => {});
                    request("/api/health").then(({ active_run_id }) => {
                        if (!stopped && active_run_id && !handledRunEvent) this.trackRun(active_run_id);
                    }).catch(() => {});
                },

                destroy() {
                    if (stopped) return;
                    stopped = true;
                    for (const timer of [reconnectTimer, speakTimer, quitTimer, idleActionTimer,
                        patHoverTimer, patTimer, chatterTimer, interactTimer, edgeTimer, peekTimer, peekEndTimer,
                        autoCollapseTimer, blurTimer, panelCloseTimer, runChatterTimer, patComboTimer,
                        verdictResetTimer]) clearTimeout(timer);
                    clearInterval(clock);
                    clearInterval(runPoseTimer);
                    for (const frame of [dragFrame, walkFrame, wakeFrame]) cancelAnimationFrame(frame);
                    resolveWakeFrame?.();
                    animator?.destroy();
                    hitObserver?.disconnect();
                    socket?.close();
                    systemTheme.removeEventListener("change", this._themeListener);
                    reducedMotion.removeEventListener("change", this._motionListener);
                    document.removeEventListener("visibilitychange", this._visibilityListener);
                    delete window.__sanityPetDiagnostics;
                    window.removeEventListener("pywebviewready", this._desktopListener);
                    window.removeEventListener("sanity:companion-shown", this._desktopListener);
                    window.removeEventListener("sanity:companion-hidden", this._hiddenListener);
                    window.removeEventListener("pagehide", this._pageListener);
                    window.removeEventListener("resize", this._resizeListener);
                    window.removeEventListener("blur", this._blurListener);
                    window.removeEventListener("sanity:outside-click", this._outsideClickListener);
                    window.removeEventListener("sanity:native-hover", this._nativeHoverListener);
                    window.removeEventListener("sanity:native-drag-start", this._nativeDragStartListener);
                    window.removeEventListener("sanity:native-drag-end", this._nativeDragEndListener);
                    window.removeEventListener("focus", this._focusListener);
                    document.removeEventListener("focusin", this._selectListener, true);
                    document.removeEventListener("mousedown", this._selectListener, true);
                },

                get mode() { return this.config.companion_mode ?? "pet"; },
                get companionSurface() { return this.config.companion_surface ?? "glass"; },
                get surfaceLabel() {
                    return { glass: "毛玻璃", solid: "实色", high_contrast: "高对比" }[this.companionSurface];
                },
                get petScale() { return petScales[this.config.pet_size] ?? 1; },
                get edgeClingEnabled() { return this.config.pet_edge_cling_enabled !== false; },
                get edgeClingDelayMs() {
                    const sec = Number(this.config.pet_edge_cling_delay_sec);
                    return (Number.isFinite(sec) ? Math.max(10, Math.min(600, sec)) : 35) * 1000;
                },
                get characterId() {
                    return art.resolvePetCharacter(this.config, (!this.busy && this.view === "chat" ? null : this.activeAgent) || this.agent);
                },
                get character() { return this.characters[this.characterId]; },
                get interactAction() { return this.character.interactActions[this.interactIndex]; },
                get busy() { return Boolean(this.activeRunId || this.pending); },
                get mood() {
                    if (this.dragging) return "dragging";
                    if (this.busy) {
                        if (this.interactPose) return this.interactPose;
                        if (this.runPhase === "network") return this.runPoseAlt ? "thinking" : "running";
                        const actions = this.character.runActions;
                        return actions[this.runPoseStep % actions.length];
                    }
                    if (this.edgeState === "clinging") return `edge_${this.edgeSide}${this.edgePeeking ? "_peek" : ""}`;
                    if (this.edgeState === "walking") return "walk";
                    if (this.interactPose) return this.interactPose;
                    if (this.view === "chat") return "chat";
                    if (this.patting) return "pat";
                    return this.idleAction ?? this.lastVerdict?.mood ?? "idle";
                },
                get animationKey() {
                    return [this.characterId, this.mood, this.edgeSide, this.walkFacing, this.speaking,
                        this.mode, this.desktopMode, this.companionVisible, this.bubbleSide, this.bubbleVSide,
                        this.runPhase, this.patCombo, this.mood === "chat" ? this.speechSeed : 0].join(":");
                },
                get hitLayoutKey() {
                    return [this.platform, this.mode, this.view, this.openMenu, this.edgeState,
                        this.bubbleSide, this.bubbleVSide, this.petScale].join(":");
                },
                get canPlayIdle() {
                    return !animationsPaused && this.mode === "pet" && this.view === "collapsed" && !this.busy && !this.dragging &&
                        !this.waking && this.edgeState === "none" && (!this.desktopMode || this.companionVisible);
                },
                get idleActionEligible() { return this.canPlayIdle && !this.lastVerdict; },
                get speechLine() {
                    if (this.interactSpeech) return this.interactSpeech;
                    const runningMood = { network: "running_network", case: "running_case" }[this.runPhase] ?? "running";
                    const mood = this.busy ? runningMood : this.panelView === "result" ? this.lastVerdict?.mood : "greeting";
                    return art.buildSpeechLine(this.characterId, mood, this.lastVerdict, this.speechSeed, this.runCaseContext);
                },
                get statusState() { return this.busy ? "running" : this.lastVerdict?.mood ?? "idle"; },
                get statusText() {
                    if (this.busy) {
                        if (this.pending === "network") return "网络探测中";
                        return this.caseTotal ? `评测中 ${this.caseIndex}/${this.caseTotal}` : "评测中";
                    }
                    const verdict = this.lastVerdict;
                    if (!verdict) return this.mode === "pet" ? `${this.character.name} · 就绪` : "就绪";
                    const label = verdict.mood === "degraded" ? "降智" : verdict.label;
                    return verdict.score == null ? label : `${label} ${this.formatScore(verdict.score)}`;
                },
                get elapsed() { return Math.max(0, Math.floor((this.now - this.runStartedAt) / 1000)); },
                get effectiveModel() {
                    return this.modelChoice === "@manual" ? this.manualModel.trim() : this.modelChoice || this.currentModel;
                },
                get agentModelLabel() {
                    const name = agents.find(({ id }) => id === (this.activeAgent || this.agent))?.label ?? "API";
                    const model = this.activeAgent ? this.activeModel : this.effectiveModel;
                    return `${name} · ${model || "默认模型"}`;
                },
                get modelExamples() { return [...new Set(this.vendors.flatMap((vendor) => vendor.example_models))]; },
                get vendorLabel() {
                    if (this.detectedVendor?.model_track_label) return `${this.detectedVendor.model_track_label} · 专属`;
                    const vendor = this.vendors.find((item) => item.vendor_id === this.detectedVendor?.vendor_id);
                    const shortName = vendor?.short_name || this.detectedVendor?.short_name || "";
                    const band = BAND_LABELS[this.detectedVendor?.capability_band];
                    return shortName && band ? `${shortName} · ${band}` : shortName;
                },
                get supportsEffort() {
                    return this.agentCapabilities[this.agent] ?? ["codex", "openai_api"].includes(this.agent);
                },
                get effortOptions() {
                    const supported = this.models.find((model) => model.slug === this.effectiveModel)?.supported_reasoning_levels;
                    return supported?.length ? commonEfforts.filter((level) => supported.includes(level)) : commonEfforts;
                },
                get modelOptions() {
                    return [
                        { value: "", label: this.currentModel ? "当前 · " + this.currentModel : "默认模型" },
                        ...this.models.map((model) => ({ value: model.slug, label: model.display_name || model.slug })),
                        { value: "@manual", label: "手动输入模型" },
                    ];
                },
                menuOptionId(menu, index) { return `companion-${menu}-option-${index}`; },
                toggleMenu(menu) {
                    this.openMenu = this.openMenu === menu ? null : menu;
                    if (this.openMenu) {
                        const index = menu === "model"
                            ? this.modelOptions.findIndex((option) => option.value === this.modelChoice)
                            : this.effortOptions.indexOf(this.effort) + 1;
                        this.menuIndex = Math.max(0, index);
                        this.scrollMenuOption(menu);
                    }
                    this.panelActivity();
                },
                scrollMenuOption(menu) {
                    this.$nextTick(() => {
                        if (this.openMenu === menu) {
                            this.$root.querySelector("#" + this.menuOptionId(menu, this.menuIndex))
                                ?.scrollIntoView?.({ block: "nearest" });
                        }
                    });
                },
                onMenuKeyDown(event, menu) {
                    const { key } = event;
                    if (key === "Tab" && this.openMenu === menu) {
                        this.openMenu = null;
                        this.panelActivity();
                        return;
                    }
                    const direction = key === "ArrowDown" ? 1 : key === "ArrowUp" ? -1 : 0;
                    const edge = key === "Home" || key === "End";
                    const select = key === "Enter" || key === " ";
                    if (!direction && !edge && !select) return;
                    if (edge && this.openMenu !== menu) return;
                    event.preventDefault();
                    if (this.openMenu !== menu) {
                        this.toggleMenu(menu);
                        return;
                    }
                    const options = menu === "model" ? this.modelOptions.map(({ value }) => value) : ["", ...this.effortOptions];
                    const last = options.length - 1;
                    if (select) {
                        this.selectMenuOption(menu, options[Math.min(this.menuIndex, last)]);
                        return;
                    }
                    this.menuIndex = edge ? (key === "Home" ? 0 : last)
                        : Math.max(0, Math.min(last, this.menuIndex + direction));
                    this.scrollMenuOption(menu);
                },
                selectMenuOption(menu, value) {
                    this.openMenu = null;
                    if (menu === "model") {
                        this.modelChoice = value;
                        this.modelChanged();
                    } else {
                        this.effort = value;
                        this.effortTouched = true;
                    }
                    this.$root.querySelector("#companion-" + menu)?.focus();
                    this.panelActivity();
                },
                selectTier(id) {
                    this.tier = id;
                    this.panelActivity();
                },

                syncAnimator() {
                    if (stopped || !animator) return;
                    animator.setState({
                        characterId: this.characterId, pose: this.mood, motion: art.getPoseMotion(this.mood),
                        edgeSide: this.edgeState === "clinging" ? this.edgeSide : null,
                        walkFacing: this.walkFacing, speaking: this.speaking, runPhase: this.runPhase,
                        bubbleSide: this.bubbleSide, patCombo: this.patCombo, chatVariant: this.speechSeed,
                    });
                    animator.setActive(!animationsPaused);
                },
                syncAnimationVisibility() {
                    if (stopped) return;
                    const shouldResetEdge = this.mode !== "pet" || (this.desktopMode && !this.companionVisible);
                    if (shouldResetEdge || document.hidden) {
                        this.pauseAnimations({ resetEdge: shouldResetEdge });
                    } else this.resumeAnimations();
                },
                pauseIdleForDrag() {
                    for (const timer of [idleActionTimer, interactTimer, chatterTimer, speakTimer]) clearTimeout(timer);
                    this.idleAction = this.interactPose = null;
                    this.interactSpeech = this.chatterLine = this.outgoingChatterLine = "";
                    this.speaking = false;
                    this.clearPat();
                },
                pauseAnimations({ resetEdge = true } = {}) {
                    const keepEdgeCling = !resetEdge && this.edgeState === "clinging" && Boolean(this.edgeSide);
                    if (animationsPaused) {
                        if (resetEdge && this.edgeState !== "none") {
                            this.edgeState = "none";
                            this.edgeSide = this.walkFacing = null;
                            this.edgePeeking = this.waking = false;
                        }
                        return;
                    }
                    animationsPaused = true;
                    this.pauseIdleForDrag();
                    for (const timer of [patComboTimer, edgeTimer, peekTimer, peekEndTimer, runChatterTimer]) clearTimeout(timer);
                    clearInterval(runPoseTimer);
                    this.patCombo = 0;
                    this.lastPatAt = -Infinity;
                    patReadyAt = 0;
                    petHovered = peekHeld = false;
                    ++walkEpoch;
                    cancelAnimationFrame(walkFrame);
                    cancelAnimationFrame(wakeFrame);
                    resolveWakeFrame?.();
                    if (keepEdgeCling) {
                        this.walkFacing = null;
                        this.edgePeeking = this.waking = false;
                    } else {
                        this.edgeState = "none";
                        this.edgeSide = this.walkFacing = null;
                        this.edgePeeking = this.waking = false;
                    }
                    animator?.pause?.();
                },
                resumeAnimations() {
                    if (!animationsPaused) return;
                    animationsPaused = false;
                    this.syncAnimator();
                    this.scheduleRunPose();
                    if (this.busy && this.runCaseContext) this.scheduleRunChatter();
                    if (this.edgeState === "clinging" && this.edgeSide) {
                        this.schedulePeek();
                    } else {
                        this.scheduleIdleAction();
                        this.touchActivity();
                    }
                },
                queueHitRects() {
                    if (stopped || hitQueued) return;
                    hitQueued = true;
                    this.$nextTick(() => {
                        hitQueued = false;
                        this.syncBubbleGeometry();
                        this.syncHitRects();
                    });
                },
                syncBubbleGeometry() {
                    if (stopped || this.mode !== "pet" || !this.$root) return;
                    const panel = this.$root.querySelector?.(".panel");
                    const width = panel?.offsetWidth || 0;
                    const height = panel?.offsetHeight || 0;
                    if (!width || !height) return;
                    const { bubbleSide, bubbleVSide } = this;
                    this.bubbleBoxW = width;
                    this.bubbleBoxH = height;
                    this.bubblePathD = buildSpeechBubblePath(width, height, bubbleSide, bubbleVSide);
                    this.bubbleStrokeD = buildSpeechBubblePath(width, height, bubbleSide, bubbleVSide, .625);
                    this.bubbleInnerD = buildSpeechBubblePath(width, height, bubbleSide, bubbleVSide, 1.5);
                    this.bubbleClipPath = this.bubblePathD ? `path("${this.bubblePathD}")` : "";
                },
                async syncHitRects() {
                    if (stopped || quitting || !this.$root) return;
                    const root = this.$root;
                    const rounded = this.platform === "windows" && this.mode === "floating";
                    const selector = { pet: ".pet-stage", floating: ".floating-pill", off: ".disabled-mode" }[this.mode];
                    const elements = [root.querySelector(selector)];
                    const menu = rounded && this.openMenu ? root.querySelector(`#companion-${this.openMenu}-options`) : null;
                    if ((this.view !== "collapsed" || (this.platform === "windows" && this.panelClosing)) && this.mode !== "off") {
                        elements.push(root.querySelector(".panel"));
                    }
                    if (this.platform === "windows" && this.mode === "pet" && this.view === "collapsed") {
                        elements.push(root.querySelector(".pet-chatter"));
                    }
                    if (menu) elements.push(menu);

                    // x-if can replace the floating pill. Observe the new element as well as the stable canvas root.
                    if (hitObserver && hitRoot !== elements[0]) {
                        hitObserver.disconnect();
                        hitObserver.observe(root);
                        const panel = root.querySelector(".panel");
                        if (panel) hitObserver.observe(panel);
                        hitRoot = elements[0];
                        if (hitRoot) hitObserver.observe(hitRoot);
                    }
                    if (!window.pywebview?.api?.set_hit_rects) return;
                    pendingHitRects = elements.filter(Boolean).map(element => {
                        let bounds;
                        if (this.platform === "windows" && element.classList?.contains?.("panel")
                            && Number.isFinite(element.offsetWidth) && element.offsetWidth > 0 && element.offsetHeight > 0) {
                            bounds = [element.offsetLeft, element.offsetTop, element.offsetWidth, element.offsetHeight];
                        } else {
                            const rect = element.getBoundingClientRect?.();
                            bounds = rect ? [rect.x, rect.y, rect.width, rect.height] : [0, 0, 0, 0];
                        }
                        return rounded ? [...bounds, element === menu ? 10 : 20, 0] : bounds;
                    }).filter(([, , width, height]) => width > 0 && height > 0);
                    if (hitSending) return;
                    hitSending = true;
                    try {
                        while (!stopped && pendingHitRects) {
                            const rects = pendingHitRects;
                            pendingHitRects = null;
                            const signature = JSON.stringify(rects);
                            if (signature !== lastHitRects) {
                                const revision = hitRevision;
                                await nativeCall("set_hit_rects", rects);
                                if (revision === hitRevision) lastHitRects = signature;
                            }
                        }
                    } catch {
                        lastHitRects = null;
                    } finally {
                        hitSending = false;
                    }
                },
                showChatter(kind = "chatter", durationMs = 4200, context = null, seed = null) {
                    if (stopped || animationsPaused || this.mode !== "pet" || this.view !== "collapsed" || this.edgeState === "clinging") return;
                    this.chatterLine = art.buildSpeechLine(this.characterId, kind, this.lastVerdict, seed ?? ++this.speechSeed, context);
                    clearTimeout(chatterTimer);
                    chatterTimer = setTimeout(() => this.clearChatter(), durationMs);
                },
                clearChatter() {
                    clearTimeout(chatterTimer);
                    if (this.chatterLine) this.outgoingChatterLine = this.chatterLine;
                    this.chatterLine = "";
                },
                triggerSignatureInteract() {
                    if (stopped || animationsPaused || this.dragging || this.mode !== "pet") return;
                    if (this.lastVerdict && !this.busy) this.acknowledgeVerdict();
                    if (this.edgeState !== "none") this.leaveEdgeCling();
                    this.touchActivity();
                    const kind = this.busy ? "running_wait" : "interact";
                    const seed = this.busy ? ++this.speechSeed : this.interactIndex;
                    if (this.busy) {
                        this.interactPose = cheerPoses[this.characterId];
                    } else {
                        this.interactPose = this.interactAction.id;
                        this.interactIndex = (this.interactIndex + 1) % this.character.interactActions.length;
                    }
                    this.speak();
                    if (this.view === "collapsed") this.showChatter(kind, 4200, null, seed);
                    else {
                        this.interactSpeech = art.buildSpeechLine(this.characterId, kind, this.lastVerdict, seed);
                        this.panelActivity();
                    }
                    clearTimeout(interactTimer);
                    interactTimer = setTimeout(() => {
                        this.interactPose = null;
                        this.interactSpeech = "";
                    }, 3600);
                },
                scheduleIdleAction() {
                    clearTimeout(idleActionTimer);
                    if (stopped || animationsPaused || reducedMotion.matches || !this.idleActionEligible) {
                        this.idleAction = null;
                        return;
                    }
                    const waitMs = this.edgeClingEnabled ? randomDelay(10000, 17000) : randomDelay(6500, 12000);
                    idleActionTimer = setTimeout(() => {
                        if (!this.idleActionEligible) return;
                        if (this.patting || this.interactPose) {
                            this.scheduleIdleAction();
                            return;
                        }
                        const poses = this.character.idleActions?.length ? this.character.idleActions : ["stretch", "yawn", "hum"];
                        let pick = poses[Math.floor(Math.random() * poses.length)];
                        if (poses.length > 1 && pick === lastIdlePick) {
                            pick = poses[(poses.indexOf(pick) + 1) % poses.length];
                        }
                        lastIdlePick = pick;
                        this.idleAction = pick;
                        const isSignature = Boolean(art.PET_SIGNATURE_ACTIONS && Object.hasOwn(art.PET_SIGNATURE_ACTIONS, pick));
                        if (!this.edgeClingEnabled || isSignature) {
                            this.showChatter("chatter", 4200);
                        }
                        idleActionTimer = setTimeout(() => {
                            this.idleAction = null;
                            this.scheduleIdleAction();
                        }, randomDelay(3200, 4200));
                    }, waitMs);
                },
                scheduleRunPose() {
                    clearInterval(runPoseTimer);
                    this.runPoseAlt = false;
                    this.runPoseStep = 0;
                    if (this.busy && !stopped && !animationsPaused) {
                        runPoseTimer = setInterval(() => {
                            this.runPoseStep++;
                            this.runPoseAlt = !this.runPoseAlt;
                        }, 4800);
                    }
                },
                setRunPhase(phase) {
                    clearTimeout(runChatterTimer);
                    this.runPhase = phase;
                    this.runCaseContext = null;
                },
                scheduleRunChatter(delay = 16000) {
                    clearTimeout(runChatterTimer);
                    if (stopped || animationsPaused) return;
                    runChatterTimer = setTimeout(() => {
                        if (stopped || !this.busy || !this.runCaseContext) return;
                        if (!this.dragging) this.showChatter("running_wait");
                        this.scheduleRunChatter(randomDelay(18000, 24000));
                    }, delay);
                },
                petPointerEnter(event) {
                    if (event.pointerType !== "mouse" || pointer) return;
                    if (!petHovered) {
                        petHovered = true;
                        this.touchActivity();
                    }
                    this.petHoverMove(event);
                },
                petHoverMove(event) {
                    if (event.pointerType !== "mouse" || pointer) return;
                    const bounds = event.currentTarget.getBoundingClientRect();
                    if (!(bounds.width > 0 && bounds.height > 0)) return;
                    petHovered = true;
                    this.updatePetHover(event.clientX, event.clientY, bounds);
                },
                onNativeHover(detail) {
                    if (stopped) return;
                    if (!detail?.active || this.mode !== "pet") {
                        if (petHovered) this.petPointerLeave();
                        return;
                    }
                    if (pointer) return;
                    const bounds = this.$root?.querySelector?.(".pet-figure")?.getBoundingClientRect?.();
                    const { x, y } = detail;
                    const left = bounds?.left ?? bounds?.x ?? 0;
                    const top = bounds?.top ?? bounds?.y ?? 0;
                    const right = bounds?.right ?? left + bounds?.width;
                    const bottom = bounds?.bottom ?? top + bounds?.height;
                    if (!(bounds?.width > 0 && bounds?.height > 0 && Number.isFinite(x) && Number.isFinite(y)
                        && x >= left && x <= right && y >= top && y <= bottom)) {
                        if (petHovered) this.petPointerLeave();
                        return;
                    }
                    if (!petHovered) {
                        petHovered = true;
                        this.touchActivity();
                    }
                    this.updatePetHover(x, y, bounds);
                },
                updatePetHover(clientX, clientY, bounds) {
                    const left = bounds.left ?? bounds.x ?? 0;
                    const top = bounds.top ?? bounds.y ?? 0;
                    const x = Math.min(1, Math.max(0, (clientX - left) / bounds.width));
                    const y = Math.min(1, Math.max(0, (clientY - top) / bounds.height));
                    animator?.setHover?.(true);
                    animator?.setPointer(x * 2 - 1, y * 2 - 1);
                    if (this.edgeState === "clinging") {
                        if (!peekHeld) {
                            peekHeld = true;
                            clearTimeout(peekTimer);
                            clearTimeout(peekEndTimer);
                            this.edgePeeking = true;
                        }
                        return;
                    }
                    if (!this.canPlayIdle) return;
                    if (Date.now() - this.lastActiveAt >= 300) this.touchActivity();
                    const overHead = y <= .45;
                    if (overHead === headHover) return;
                    headHover = overHead;
                    clearTimeout(patHoverTimer);
                    if (!overHead || Date.now() < patReadyAt) return;
                    patHoverTimer = setTimeout(() => {
                        if (!headHover || pointer || !this.canPlayIdle) return;
                        this.patting = true;
                        const now = Date.now();
                        this.patCombo = now - this.lastPatAt < 12000 ? this.patCombo + 1 : 1;
                        this.lastPatAt = now;
                        clearTimeout(patComboTimer);
                        patComboTimer = setTimeout(() => { this.patCombo = 0; }, 12000);
                        this.showChatter(this.patCombo > 1 ? "pat_combo" : "pat", 2800);
                        patReadyAt = now + 1600;
                        clearTimeout(patTimer);
                        patTimer = setTimeout(() => { this.patting = false; }, 1600);
                    }, 420);
                },
                petPointerLeave() {
                    petHovered = false;
                    animator?.setHover?.(false);
                    animator?.setPointer(0, 0);
                    headHover = false;
                    clearTimeout(patHoverTimer);
                    if (!peekHeld) return;
                    peekHeld = false;
                    this.edgePeeking = false;
                    this.schedulePeek();
                },
                clearPat() {
                    headHover = false;
                    clearTimeout(patHoverTimer);
                    clearTimeout(patTimer);
                    this.patting = false;
                },
                clearVerdictResetTimer() {
                    clearTimeout(verdictResetTimer);
                    verdictResetTimer = null;
                },
                acknowledgeVerdict() {
                    if (stopped || verdictResetTimer != null || !this.lastVerdict || this.busy) return;
                    const reaction = this.reaction;
                    verdictResetTimer = setTimeout(() => {
                        verdictResetTimer = null;
                        if (stopped || this.reaction !== reaction || this.busy || !this.lastVerdict) return;
                        this.lastVerdict = null;
                        this.lastTitle = "";
                        if (this.view === "result") this.collapse(false, "verdict_timeout");
                    }, VERDICT_RECOVERY_MS);
                },
                onPanelPointerDown(event) {
                    clearTimeout(blurTimer);
                    panelInteractGuardUntil = Date.now() + 500;
                    const target = event?.target;
                    if (!(target?.closest ? target : target?.parentElement)?.closest(".dropdown-field")) this.openMenu = null;
                    if (this.view === "result" || (this.lastVerdict && !this.busy)) this.acknowledgeVerdict();
                    this.panelActivity();
                },
                backdropPointerDown(event) {
                    const target = event?.target;
                    const element = target?.closest ? target : target?.parentElement;
                    if (this.view !== "collapsed" && element?.closest &&
                        !element.closest(".panel, .pet-stage, .floating-pill, .dropdown-menu")) {
                        if (this.view === "result") this.acknowledgeVerdict();
                        this.collapse(false, "backdrop");
                    }
                },
                onWindowBlur() {
                    clearTimeout(blurTimer);
                    blurTimer = setTimeout(() => {
                        const now = Date.now();
                        if (!document.hasFocus() && this.view !== "collapsed" && !this.dragging && !this.openMenu &&
                            now >= selectGuardUntil && now >= panelInteractGuardUntil && now >= verdictGraceUntil &&
                            !["SELECT", "INPUT"].includes(document.activeElement?.tagName)) {
                            this.collapse(false, "blur");
                        }
                    }, 150);
                },
                onOutsideClick() {
                    const now = Date.now();
                    if (this.view !== "collapsed" && !this.dragging &&
                        now >= selectGuardUntil && now >= panelInteractGuardUntil && now - verdictOpenedAt >= 500) {
                        if (this.view === "result") this.acknowledgeVerdict();
                        this.collapse(false, "outside_click");
                    }
                },
                panelActivity() {
                    this.touchActivity();
                    clearTimeout(autoCollapseTimer);
                    if (stopped || this.view !== "chat" || this.busy || this.panelHovered || this.openMenu) return;
                    autoCollapseTimer = setTimeout(() => {
                        if (this.view === "chat" && !this.busy && !this.panelHovered && !this.openMenu) {
                            this.collapse(false, "idle_timeout");
                        }
                    }, 18000);
                },

                formatScore(score) { return Number.isFinite(score) ? score.toFixed(1) : "—"; },
                reportError(label, error) { this.actionError = `${label} · ${error.message}`; },
                applyTheme() {
                    const theme = this.config.theme ?? "light";
                    document.documentElement.dataset.theme = theme === "system" ? (systemTheme.matches ? "dark" : "light") : theme;
                    document.documentElement.dataset.surface = this.companionSurface;
                },
                applyConfig(settings, firstLoad = false) {
                    if (stopped) return;
                    const previous = this.config;
                    const previousMode = this.mode;
                    if (settings.companion_mode && settings.companion_mode !== "pet") {
                        this.leaveEdgeCling();
                        this.bubbleVSide = "bottom";
                    }
                    if (settings.pet_edge_cling_enabled === false && this.edgeState !== "none") this.leaveEdgeCling();
                    this.config = { ...previous, ...settings };
                    if (this.mode !== previousMode) {
                        this.syncAnimationVisibility();
                        this.openMenu = null;
                        lastHitRects = null;
                        hitRevision++;
                        this.queueHitRects();
                    }
                    this.tokenizerCheckEnabled = this.config.tokenizer_fingerprint_enabled !== false;
                    this.tokenizerAbortOnMismatch = this.config.tokenizer_abort_on_mismatch !== false;
                    this.applyTheme();
                    if (this.config.pet_character !== previous.pet_character) {
                        lastIdlePick = null;
                        this.interactIndex = 0;
                        this.interactPose = null;
                        this.interactSpeech = "";
                        this.clearChatter();
                    }
                    if (firstLoad || (this.config.default_agent !== previous.default_agent && this.config.default_agent)) {
                        this.selectAgent(this.config.default_agent ?? "codex", true);
                    } else if (this.config.codex_model !== previous.codex_model && this.agent === "codex") {
                        this.loadModels();
                    }
                    if (this.mode === "off") {
                        this.companionVisible = false;
                        this.setView("collapsed");
                    }
                    if (firstLoad || this.mode !== previous.companion_mode || this.config.pet_size !== previous.pet_size) {
                        this.syncWindowSize();
                        this.touchActivity();
                    }
                    if (this.config.pet_edge_cling_enabled !== previous.pet_edge_cling_enabled
                        || this.config.pet_edge_cling_delay_sec !== previous.pet_edge_cling_delay_sec) {
                        this.scheduleIdleEdge();
                        this.scheduleIdleAction();
                    }
                },
                async saveConfig(patch) {
                    this.actionError = "";
                    try {
                        this.applyConfig(await request("/api/config", "PUT", patch));
                    } catch (error) {
                        this.reportError("保存设置失败", error);
                    }
                },
                async switchMode() {
                    const companion_mode = this.mode === "pet" ? "floating" : "pet";
                    if (companion_mode === "floating") await this.leaveEdgeCling();
                    return this.saveConfig({ companion_mode });
                },
                choosePet(id) { return this.saveConfig({ pet_character: id, pet_follow_agent: false }); },
                characterLabel(id) {
                    return agents.find((agent) => agent.id === id || agent.id.startsWith(id + "_"))?.label
                        ?? this.characters[id].name;
                },
                cycleSurface() {
                    const surfaces = ["glass", "solid", "high_contrast"];
                    const next = (surfaces.indexOf(this.companionSurface) + 1) % surfaces.length;
                    return this.saveConfig({ companion_surface: surfaces[next] });
                },

                async refreshNativeTransparency() {
                    try {
                        const reduced = await nativeCall("get_reduce_transparency");
                        if (!stopped && typeof reduced === "boolean") {
                            document.documentElement.toggleAttribute("data-reduce-transparency", reduced);
                        }
                    } catch {}
                },
                async refreshDesktop() {
                    const native = Boolean(window.pywebview?.api);
                    document.body.classList.toggle("browser-preview", !native);
                    this.desktopMode = native;
                    this.syncAnimationVisibility();
                    this.queueHitRects();
                    this.touchActivity();
                    if (!native) return;
                    this.refreshNativeTransparency();
                    try {
                        const status = await nativeCall("get_desktop_status");
                        if (stopped) return;
                        if (status?.platform) this.platform = status.platform;
                        this.companionVisible = Boolean(status?.companion_visible);
                        this.syncAnimationVisibility();
                        if (this.companionVisible) {
                            const bounds = await this.getCompanionBounds();
                            const petRect = this.mode === "pet" ? petScreenRect(bounds, this.bubbleSide, this.bubbleVSide, this.petScale) : null;
                            if (bounds?.ok && this.view === "collapsed" && this.edgeState === "none" && !pointer &&
                                    !(this.platform === "windows" && onSecondaryScreen(bounds, petRect))) {
                                const workTop = bounds.work_top ?? 0;
                                const outOfBounds = bounds.x < 0 || bounds.y < workTop
                                    || bounds.x + bounds.width > bounds.screen_width
                                    || bounds.y + bounds.height > bounds.screen_height;
                                if (this.mode === "pet" && !this.dragging && outOfBounds) {
                                    await this.normalizePetAnchor(bounds);
                                } else {
                                    this.bubbleSide = nearestSide(bounds);
                                }
                            }
                        }
                        this.syncWindowSize();
                        this.touchActivity();
                    } catch (error) {
                        this.reportError("无法读取桌面窗口状态", error);
                    }
                },
                syncWindowSize() {
                    const [width, height] = previewDimensions(this.mode, this.petScale);
                    if (!this.desktopMode && previewPosition) {
                        const old = this.previewBounds();
                        previewSize = [width, height];
                        const next = this.previewBounds();
                        const x = this.bubbleSide === "left" ? old.x : old.x + old.width - next.width;
                        const y = this.bubbleVSide === "top" ? old.y : old.y + old.height - next.height;
                        const clinging = this.edgeState === "clinging";
                        this.setPreviewPosition(
                            clinging && isHorizontalEdge(this.edgeSide) ? wallX(this.edgeSide, next) : x,
                            clinging && !isHorizontalEdge(this.edgeSide) ? wallY(this.edgeSide, next) : y,
                            this.mode === "pet",
                        );
                    } else {
                        previewSize = [width, height];
                    }
                    document.body.style.setProperty("--preview-width", `${width}px`);
                    document.body.style.setProperty("--preview-height", `${height}px`);
                    const epoch = ++resizeEpoch;
                    if (!this.companionVisible || this.mode === "off") return;
                    const transition = edgeMotion;
                    resizeQueue = resizeQueue.then(async () => {
                        await transition.catch(() => {});
                        if (!stopped && epoch === resizeEpoch && this.companionVisible) {
                            if (this.bubbleVSide === "top") {
                                return nativeCall("set_companion_expanded", this.view, null, null, this.bubbleSide, "top");
                            }
                            return nativeCall("set_companion_expanded", this.view, null, null, this.bubbleSide);
                        }
                    }).catch((error) => this.reportError("无法调整伴侣窗口", error));
                },
                speak() {
                    if (animationsPaused) return;
                    this.speaking = true;
                    clearTimeout(speakTimer);
                    speakTimer = setTimeout(() => { this.speaking = false; }, 1800);
                },
                setView(view) {
                    if (stopped) return;
                    const opening = view !== "collapsed" && this.view !== view;
                    const closing = view === "collapsed" && this.view !== "collapsed";
                    this.view = view;
                    if (opening || closing) this.openMenu = null;
                    if (closing) this.panelHovered = false;
                    if (view !== "collapsed" || closing || this.mode === "off") {
                        clearTimeout(panelCloseTimer);
                        this.panelClosing = closing && !reducedMotion.matches && this.mode !== "off";
                        if (this.panelClosing) {
                            panelCloseTimer = setTimeout(() => {
                                this.panelClosing = false;
                                this.panelView = "collapsed";
                                if (this.platform === "windows") this.queueHitRects();
                            }, 190);
                        } else this.panelView = view;
                    }
                    this.confirmQuit = false;
                    clearTimeout(quitTimer);
                    if (opening) {
                        this.speechSeed++;
                        this.interactSpeech = "";
                        this.clearChatter();
                    }
                    if (view !== "collapsed") this.speak();
                    else {
                        this.interactSpeech = "";
                    }
                    this.panelActivity();
                    this.queueHitRects();
                    this.syncWindowSize();
                },
                collapse(restoreFocus = false, reason = "manual") {
                    if (this.view === "collapsed") return;
                    if (reason !== "manual") {
                        const detail = { reason, mode: this.mode, view: this.view, time: Date.now() };
                        const events = window.__sanityCompanionEvents ??= [];
                        events.push({ event: "collapse", ...detail });
                        if (events.length > 50) events.splice(0, events.length - 50);
                        console.debug("Companion collapse", detail);
                        Promise.resolve().then(() => nativeCall("log_companion_event", "collapse", detail)).catch(() => {});
                    }
                    this.actionError = "";
                    this.setView("collapsed");
                    if (restoreFocus) {
                        this.$root?.querySelector(this.mode === "pet" ? ".pet-stage" : ".floating-grip")?.focus();
                    }
                },
                onEscape(event) {
                    if (!this.openMenu && this.view === "collapsed") return;
                    event?.preventDefault();
                    if (this.openMenu) {
                        this.openMenu = null;
                        this.panelActivity();
                    } else {
                        this.collapse(true);
                    }
                },
                toggleBubble() {
                    if (this.mode === "pet") animator?.triggerClickFeedback?.();
                    if (this.edgeState !== "none" || this.waking) return this.leaveEdgeCling({ openBubble: true });
                    if (this.view !== "collapsed") {
                        if (this.view === "result" || (this.lastVerdict && !this.busy)) this.acknowledgeVerdict();
                        this.collapse();
                    } else if (this.lastVerdict && !this.busy) {
                        this.acknowledgeVerdict();
                        this.setView("result");
                    } else this.setView("chat");
                },
                async openMainWindow() {
                    lastClickAt = -Infinity;
                    await this.leaveEdgeCling();
                    if (!this.desktopMode) {
                        this.pauseAnimations();
                        location.assign("/");
                        return;
                    }
                    try {
                        this.companionVisible = false;
                        this.pauseAnimations();
                        this.collapse();
                        await nativeCall("open_main_window");
                    } catch (error) {
                        await this.refreshDesktop();
                        this.setView("chat");
                        this.reportError("无法恢复主面板", error);
                    }
                },
                async hideCompanion() {
                    try {
                        await this.leaveEdgeCling();
                        const result = window.pywebview?.api?.hide_companion
                            ? await nativeCall("hide_companion")
                            : await request("/api/desktop/companion/hide", "POST");
                        if (result?.ok === false) throw new Error("窗口不可用");
                        this.companionVisible = false;
                        this.pauseAnimations();
                        this.collapse(false, "hide");
                        this.touchActivity();
                    } catch (error) {
                        this.reportError("无法隐藏窗口", error);
                    }
                },
                async quitApp() {
                    if (!this.confirmQuit) {
                        this.confirmQuit = true;
                        quitTimer = setTimeout(() => { this.confirmQuit = false; }, 4000);
                        return;
                    }
                    clearTimeout(quitTimer);
                    quitting = true;
                    pendingHitRects = null;
                    try {
                        try {
                            await request("/api/desktop/quit", "POST");
                        } catch (httpError) {
                            if (window.pywebview?.api?.quit_app) await nativeCall("quit_app");
                            else throw httpError;
                        }
                        this.destroy();
                    } catch (error) {
                        quitting = false;
                        this.confirmQuit = false;
                        this.reportError("无法退出", error);
                    }
                },

                previewBounds() {
                    const [screen_width, screen_height] = previewScreen;
                    const width = Math.min(previewSize[0], screen_width);
                    const height = Math.min(previewSize[1], screen_height);
                    const { x, y } = previewPosition ?? { x: (screen_width - width) / 2, y: (screen_height - height) / 2 };
                    return { ok: true, x, y, width, height, screen_width, screen_height, work_top: 0 };
                },
                setPreviewPosition(x, y, allowFlushEdge, freeDrag = false) {
                    const bounds = this.previewBounds();
                    const { width, height, screen_width, screen_height, work_top } = bounds;
                    const margin = allowFlushEdge ? 0 : 8;
                    let minX = margin, maxX = screen_width - width - margin;
                    let minY = work_top + margin, maxY = screen_height - height - margin;
                    if (freeDrag && this.mode === "pet" && this.view === "collapsed") {
                        const offset = petOffset(this.bubbleSide, this.bubbleVSide, bounds, this.petScale);
                        const pet = petDimensions(this.petScale);
                        minX = -offset.x;
                        maxX = screen_width - offset.x - pet.width;
                        minY = work_top - offset.y;
                        maxY = screen_height - offset.y - pet.height;
                    }
                    const nx = Math.round(clampPosition(x, minX, maxX));
                    const ny = Math.round(clampPosition(y, minY, maxY));
                    previewPosition = { x: nx, y: ny };
                    document.body.style.setProperty("--preview-x", `${nx}px`);
                    document.body.style.setProperty("--preview-y", `${ny}px`);
                    let edge = null;
                    if (allowFlushEdge) {
                        if (nx <= 2) edge = "left";
                        else if (nx >= screen_width - width - 2) edge = "right";
                        else if (ny <= work_top + 2) edge = "top";
                        else if (ny >= screen_height - height - 2) edge = "bottom";
                    }
                    return { ok: true, x: nx, y: ny, edge, screen_width, screen_height, work_top };
                },
                getCompanionBounds() {
                    return this.desktopMode ? nativeCall("get_companion_bounds") : this.previewBounds();
                },
                async moveCompanion(x, y, allowFlushEdge, anchorSide, anchorVertical) {
                    if (!this.desktopMode) return this.setPreviewPosition(x, y, allowFlushEdge);
                    const args = [x, y, allowFlushEdge];
                    if (anchorSide !== undefined || anchorVertical !== undefined) args.push(anchorSide ?? null);
                    if (anchorVertical !== undefined) args.push(anchorVertical);
                    return nativeCall("move_companion_to", ...args);
                },
                async normalizePetAnchor(bounds) {
                    const pet = petScreenRect(bounds, this.bubbleSide, this.bubbleVSide, this.petScale);
                    const nextSide = nearestSide({ ...bounds, ...pet });
                    const nextVSide = desiredVSide(pet.y, bounds, this.petScale);
                    const offset = petOffset(nextSide, nextVSide, bounds, this.petScale);
                    const x = clampPosition(pet.x - offset.x, 0, wallX("right", bounds));
                    const y = clampPosition(pet.y - offset.y, wallY("top", bounds), wallY("bottom", bounds));
                    if (this.bubbleSide === nextSide && this.bubbleVSide === nextVSide && bounds.x === x && bounds.y === y) return;
                    this.bubbleSide = nextSide;
                    this.bubbleVSide = nextVSide;
                    const result = await this.moveCompanion(x, y, true, nextSide, nextVSide);
                    if (!result?.ok) throw new Error("无法移动桌宠");
                },
                touchActivity() {
                    this.lastActiveAt = Date.now();
                    this.scheduleIdleEdge();
                },
                scheduleIdleEdge() {
                    clearTimeout(edgeTimer);
                    if (stopped || animationsPaused || reducedMotion.matches || !this.edgeClingEnabled || !this.canPlayIdle || pointer) return;
                    const delay = this.edgeClingDelayMs + (this.lastVerdict ? 10000 : 0);
                    edgeTimer = setTimeout(() => {
                        if (!stopped && !reducedMotion.matches && this.edgeClingEnabled && this.canPlayIdle && !pointer) {
                            this.startEdgeWalk();
                        }
                    }, Math.max(0, this.lastActiveAt + delay - Date.now()));
                },
                async startEdgeWalk(preferredEdge = null) {
                    if (stopped || !this.canPlayIdle || pointer) return;
                    const epoch = ++walkEpoch;
                    const valid = () => !stopped && epoch === walkEpoch;
                    try {
                        await resizeQueue;
                        const bounds = await this.getCompanionBounds();
                        if (!valid() || !this.canPlayIdle || pointer) return;
                        if (!bounds?.ok) throw new Error("无法读取窗口位置");
                        const pet = petScreenRect(bounds, this.bubbleSide, this.bubbleVSide, this.petScale);
                        if (this.platform === "windows" && onSecondaryScreen(bounds, pet)) return;
                        const side = preferredEdge ?? nearestEdge(bounds, this.bubbleSide, this.bubbleVSide, this.petScale);
                        const horizontal = isHorizontalEdge(side);
                        this.edgeState = "walking";
                        this.edgeSide = side;
                        this.walkFacing = horizontal ? side : null;
                        this.bubbleSide = horizontal ? side : nearestSide({ ...bounds, ...pet });
                        this.bubbleVSide = horizontal ? desiredVSide(pet.y, bounds, this.petScale) : side;
                        const offset = petOffset(this.bubbleSide, this.bubbleVSide, bounds, this.petScale);
                        edgeMotion = this.moveCompanion(pet.x - offset.x, pet.y - offset.y, true,
                            this.bubbleSide, this.bubbleVSide);
                        const origin = await edgeMotion;
                        if (!valid()) return;
                        if (!origin?.ok) throw new Error("无法移动桌宠");
                        const target = horizontal ? wallX(side, bounds) : wallY(side, bounds);
                        let position = horizontal ? origin.x : origin.y;
                        let sent = Math.round(position);
                        let previousTime = performance.now();
                        const step = async (time) => {
                            if (!valid()) return;
                            const remaining = Math.abs(target - position);
                            if (remaining <= 1) {
                                await this.enterEdgeCling(side, horizontal ? origin.y : origin.x);
                                return;
                            }
                            const speed = WALK_SPEED_PX_PER_SEC * Math.max(.28, Math.min(1, remaining / 42));
                            const elapsed = Math.max(0, Math.min(time - previousTime, 64));
                            const distance = Math.min(remaining, speed * elapsed / 1000);
                            previousTime = time;
                            position += Math.sign(target - position) * distance;
                            const next = Math.round(position);
                            if (next !== sent) {
                                sent = next;
                                try {
                                    edgeMotion = this.moveCompanion(horizontal ? next : origin.x, horizontal ? origin.y : next,
                                        true, this.bubbleSide, this.bubbleVSide);
                                    if (!(await edgeMotion)?.ok) throw new Error("无法移动桌宠");
                                } catch (error) {
                                    if (valid()) this.edgeMoveFailed(error);
                                    return;
                                }
                            }
                            if (valid()) walkFrame = requestAnimationFrame(step);
                        };
                        walkFrame = requestAnimationFrame(step);
                    } catch (error) {
                        if (valid()) this.edgeMoveFailed(error);
                    }
                },
                async enterEdgeCling(side, coord) {
                    const epoch = ++walkEpoch;
                    const valid = () => !stopped && epoch === walkEpoch;
                    cancelAnimationFrame(walkFrame);
                    clearTimeout(edgeTimer);
                    this.edgeState = "walking";
                    this.edgeSide = side;
                    const horizontal = isHorizontalEdge(side);
                    if (horizontal) this.bubbleSide = side;
                    else this.bubbleVSide = side;
                    try {
                        const bounds = await this.getCompanionBounds();
                        if (!valid()) return;
                        if (!bounds?.ok) throw new Error("无法读取窗口位置");
                        const x = horizontal ? wallX(side, bounds) : coord;
                        const y = horizontal ? coord : wallY(side, bounds);
                        edgeMotion = this.moveCompanion(x, y, true, this.bubbleSide, this.bubbleVSide);
                        const result = await edgeMotion;
                        if (!valid()) return;
                        if (!result?.ok) throw new Error("无法贴到屏幕边缘");
                        this.edgeState = "clinging";
                        this.walkFacing = null;
                        this.edgePeeking = peekHeld = false;
                        this.schedulePeek();
                    } catch (error) {
                        if (valid()) this.edgeMoveFailed(error);
                    }
                },
                edgeMoveFailed(error) {
                    this.edgeState = "none";
                    this.edgeSide = this.walkFacing = null;
                    this.touchActivity();
                    this.reportError("无法移动桌宠", error);
                },
                schedulePeek() {
                    clearTimeout(peekTimer);
                    clearTimeout(peekEndTimer);
                    if (stopped || animationsPaused || reducedMotion.matches || this.edgeState !== "clinging" || peekHeld) return;
                    peekTimer = setTimeout(() => {
                        if (this.edgeState !== "clinging" || peekHeld) return;
                        this.edgePeeking = true;
                        peekEndTimer = setTimeout(() => {
                            this.edgePeeking = false;
                            this.schedulePeek();
                        }, 2600);
                    }, randomDelay(9000, 15000));
                },
                async hopFromWall(side, bounds) {
                    const epoch = walkEpoch;
                    const { x, y } = bounds;
                    const horizontal = isHorizontalEdge(side);
                    const wall = horizontal ? wallX(side, bounds) : wallY(side, bounds);
                    const origin = horizontal ? x : y;
                    const target = wall + (side === "left" || side === "top" ? 28 : -28);
                    const start = performance.now();
                    const duration = reducedMotion.matches ? 0 : 180;
                    let last = origin;
                    let progress = 0;
                    do {
                        const time = duration === 0 ? start : await new Promise((resolve) => {
                            resolveWakeFrame = resolve;
                            wakeFrame = requestAnimationFrame(resolve);
                        });
                        resolveWakeFrame = null;
                        if (stopped || animationsPaused || epoch !== walkEpoch) return;
                        progress = duration === 0 ? 1 : Math.max(0, Math.min(1, (time - start) / duration));
                        const next = Math.round(origin + (target - origin) * (1 - (1 - progress) ** 3));
                        if (next !== last) {
                            last = next;
                            const result = await this.moveCompanion(horizontal ? next : x, horizontal ? y : next,
                                true, this.bubbleSide, this.bubbleVSide);
                            if (!result?.ok) throw new Error("无法离开屏幕边缘");
                        }
                    } while (progress < 1);
                },
                async leaveEdgeCling({ openBubble = false, hop = true } = {}) {
                    ++walkEpoch;
                    cancelAnimationFrame(walkFrame);
                    clearTimeout(peekTimer);
                    clearTimeout(peekEndTimer);
                    const side = this.edgeSide;
                    const wasClinging = this.edgeState === "clinging";
                    this.edgeState = "none";
                    this.edgeSide = this.walkFacing = null;
                    this.edgePeeking = peekHeld = false;
                    if (side && hop) {
                        const epoch = walkEpoch;
                        this.waking = wasClinging;
                        const pending = edgeMotion;
                        edgeMotion = (async () => {
                            try {
                                await pending.catch(() => {});
                                if (stopped || animationsPaused || epoch !== walkEpoch) return;
                                const bounds = await this.getCompanionBounds();
                                if (!bounds?.ok || stopped || animationsPaused || epoch !== walkEpoch) return;
                                const atWall = isHorizontalEdge(side) ? Math.abs(bounds.x - wallX(side, bounds)) <= 2
                                    : Math.abs(bounds.y - wallY(side, bounds)) <= 2;
                                if (wasClinging || atWall) {
                                    this.waking = true;
                                    await this.hopFromWall(side, bounds);
                                }
                            } catch (error) {
                                if (!stopped) this.reportError("无法移动桌宠", error);
                            } finally {
                                if (!stopped) {
                                    this.waking = false;
                                    this.touchActivity();
                                }
                            }
                        })();
                    }
                    if (openBubble && !stopped && this.view === "collapsed") this.setView("chat");
                    await edgeMotion.catch(() => {});
                },

                pointerDown(event, options = {}) {
                    if (event.button !== 0 || !event.isPrimary || pointer) return;
                    try { event.currentTarget?.setPointerCapture?.(event.pointerId); } catch {}
                    const drag = pointer = {
                        id: event.pointerId, x: event.screenX, y: event.screenY, dx: 0, dy: 0,
                        target: event.currentTarget, noClick: Boolean(options?.noClick),
                        lastX: event.screenX, lastY: event.screenY, lastTime: event.timeStamp,
                        ready: null, motion: null, framePending: false, version: 0,
                        maxDistance: 0, peakSpeed: 0, cleanup: null,
                    };
                    if (typeof window?.addEventListener === "function") {
                        const onWinMove = (e) => { if (pointer === drag && e.currentTarget !== drag.target) this.pointerMove(e); };
                        const onWinUp = (e) => { if (pointer === drag) this.pointerUp(e); };
                        const onWinCancel = (e) => { if (pointer === drag) this.pointerCancel(e); };
                        window.addEventListener("pointermove", onWinMove, true);
                        window.addEventListener("pointerup", onWinUp, true);
                        window.addEventListener("pointercancel", onWinCancel, true);
                        drag.cleanup = () => {
                            window.removeEventListener("pointermove", onWinMove, true);
                            window.removeEventListener("pointerup", onWinUp, true);
                            window.removeEventListener("pointercancel", onWinCancel, true);
                        };
                    }
                    const windows = this.desktopMode && this.platform === "windows";
                    if (this.edgeState === "walking") this.leaveEdgeCling({ hop: !windows });
                    if (windows) {
                        drag.winPending = true;
                        drag.winPromise = dragRelease.then(() => resizeQueue)
                            .then(() => nativeCall("begin_drag", this.bubbleSide, this.bubbleVSide, true))
                            .catch(() => null).then((origin) => {
                                drag.winPending = false;
                                if (origin?.native_drag) drag.nativeDrag = true;
                                if (pointer === drag && !drag.nativeDrag) {
                                    if (drag.cancelled) this.finishPointer({ pointerId: drag.id }, false);
                                    else this.updatePointerDrag(drag);
                                }
                                return origin;
                            });
                    }
                    this.clearPat();
                    this.touchActivity();
                },
                pointerMove(event) {
                    const drag = pointer;
                    if (!drag || drag.id !== event.pointerId || event === drag.lastEvent) return;
                    drag.lastEvent = event;
                    drag.dx = event.screenX - drag.x;
                    drag.dy = event.screenY - drag.y;
                    const dt = Math.max(8, event.timeStamp - drag.lastTime) / 1000;
                    const vx = (event.screenX - drag.lastX) / dt;
                    const vy = (event.screenY - drag.lastY) / dt;
                    drag.maxDistance = Math.max(drag.maxDistance, Math.hypot(drag.dx, drag.dy));
                    drag.peakSpeed = Math.max(drag.peakSpeed, Math.hypot(vx, vy));
                    drag.lastX = event.screenX;
                    drag.lastY = event.screenY;
                    drag.lastTime = event.timeStamp;
                    if (drag.nativeDrag || drag.winPending) {
                        if (this.dragging || Math.hypot(drag.dx, drag.dy) >= 5) animator?.setDragVelocity(vx, vy);
                        return;
                    }
                    this.updatePointerDrag(drag, vx, vy);
                },
                updatePointerDrag(drag, vx = 0, vy = 0) {
                    if (!drag.ready) {
                        if (Math.hypot(drag.dx, drag.dy) < 5) return;
                        lastClickAt = -Infinity;
                        this.dragging = true;
                        this.pauseIdleForDrag();
                        const wake = this.leaveEdgeCling();
                        drag.ready = dragRelease.then(() => wake).then(() => resizeQueue).then(() => {
                            if (drag.winPromise) return drag.winPromise;
                            return this.desktopMode
                                ? nativeCall("begin_drag", this.bubbleSide, this.bubbleVSide) : this.previewBounds();
                        }).catch(() => {});
                    }
                    animator?.setDragVelocity(vx, vy);
                    drag.version++;
                    this.queueDrag(drag);
                },
                async moveDrag(drag, origin) {
                    if (stopped || !origin?.ok) return;
                    if (this.desktopMode) await nativeCall("drag_to_offset", drag.dx, drag.dy);
                    else this.setPreviewPosition(origin.x + drag.dx, origin.y + drag.dy, false, true);
                },
                queueDrag(drag) {
                    if (drag.framePending || drag.motion) return;
                    drag.framePending = true;
                    dragFrame = requestAnimationFrame(async () => {
                        drag.framePending = false;
                        const version = drag.version;
                        drag.motion = drag.ready.then((origin) => {
                            if (pointer === drag) return this.moveDrag(drag, origin);
                        }).catch(() => {});
                        await drag.motion;
                        drag.motion = null;
                        if (pointer === drag && version !== drag.version) this.queueDrag(drag);
                    });
                },
                finishPointer(event, clicked) {
                    const drag = pointer;
                    if (!drag || drag.id !== event.pointerId) return;
                    if (drag.nativeDrag || drag.winPending) {
                        const releaseDistance = Math.hypot(event.screenX - drag.x, event.screenY - drag.y);
                        if (this.dragging || drag.maxDistance >= 5 || releaseDistance >= 5) {
                            if (drag.winPending) {
                                drag.winPromise.then(() => {
                                    if (!drag.nativeDrag) this.finishPointer({ pointerId: drag.id }, clicked);
                                });
                            }
                            return;
                        }
                    }
                    this.clearPointer(drag);
                    if (!drag.ready) {
                        if (drag.winPromise) {
                            dragRelease = drag.winPromise.then(() => nativeCall("end_drag")).catch(() => {});
                        }
                        this.finishPointerClick(clicked, drag);
                        return;
                    }
                    const snapEpoch = walkEpoch;
                    dragRelease = drag.ready.then(async (origin) => {
                        await drag.motion;
                        try {
                            await this.moveDrag(drag, origin);
                        } finally {
                            if (this.desktopMode) await nativeCall("end_drag");
                        }
                    }).catch(() => {}).then(() => this.finishDragDrop(drag, clicked, snapEpoch))
                        .catch((error) => { if (!stopped) this.edgeMoveFailed(error); });
                },
                clearPointer(drag) {
                    pointer = null;
                    cancelAnimationFrame(dragFrame);
                    try { drag.cleanup?.(); } catch {}
                    drag.cleanup = null;
                    try {
                        if (drag.target?.hasPointerCapture?.(drag.id)) drag.target.releasePointerCapture(drag.id);
                    } catch {}
                },
                finishPointerClick(clicked, drag = null) {
                    if (clicked && !drag?.noClick) {
                        const now = Date.now();
                        if (now - lastClickAt < 280) this.openMainWindow();
                        else {
                            lastClickAt = now;
                            this.toggleBubble();
                        }
                    }
                    this.touchActivity();
                },
                async finishDragDrop(drag, clicked, snapEpoch, position = null) {
                    if (stopped || pointer?.ready || pointer?.nativeDrag) return;
                    this.dragging = false;
                    this.touchActivity();
                    if (pointer || snapEpoch !== walkEpoch) return;
                    if (this.mode === "pet" && this.view === "collapsed") {
                        let bounds = await this.getCompanionBounds();
                        if (stopped || pointer || snapEpoch !== walkEpoch) return;
                        if (bounds?.ok && this.mode === "pet" && this.view === "collapsed") {
                            if (position) bounds = { ...bounds, x: position.x, y: position.y };
                            const scale = this.petScale;
                            const pet = petScreenRect(bounds, this.bubbleSide, this.bubbleVSide, scale);
                            if (!(this.platform === "windows" && onSecondaryScreen(bounds, pet))) {
                                const distances = edgeDistances(bounds, this.bubbleSide, this.bubbleVSide, scale);
                                const edge = nearestEdge(bounds, this.bubbleSide, this.bubbleVSide, scale);
                                if (this.edgeClingEnabled && this.canPlayIdle && distances[edge] <= 20) {
                                    const horizontal = isHorizontalEdge(edge);
                                    if (horizontal) this.bubbleVSide = desiredVSide(pet.y, bounds, scale);
                                    else this.bubbleSide = nearestSide({ ...bounds, ...pet });
                                    const offset = petOffset(this.bubbleSide, this.bubbleVSide, bounds, scale);
                                    return this.enterEdgeCling(edge, horizontal ? pet.y - offset.y : pet.x - offset.x);
                                }
                                await this.normalizePetAnchor(bounds);
                            }
                        }
                    }
                    if (clicked && (drag.maxDistance >= 90 || drag.peakSpeed >= 650)) this.showChatter("drag_drop");
                },
                onNativeDragStart() {
                    if (!pointer || !(pointer.winPending || pointer.nativeDrag)) return;
                    pointer.nativeDrag = true;
                    this.dragging = true;
                    this.pauseIdleForDrag();
                    lastClickAt = -Infinity;
                    this.leaveEdgeCling({ hop: false });
                },
                onNativeDragEnd(detail) {
                    const drag = pointer;
                    if (!drag || !(drag.winPending || drag.nativeDrag)) return;
                    this.clearPointer(drag);
                    this.dragging = false;
                    if (detail?.dragged) {
                        dragRelease = this.finishDragDrop(detail, true, walkEpoch, detail)
                            .catch((error) => { if (!stopped) this.edgeMoveFailed(error); });
                    } else {
                        this.finishPointerClick(true, drag);
                    }
                },
                pointerUp(event) { this.finishPointer(event, true); },
                pointerCancel(event) {
                    if (event?.type === "lostpointercapture" && this.platform === "windows" && pointer?.id === event.pointerId) {
                        return;
                    }
                    if (pointer?.id === event.pointerId && (pointer.nativeDrag || pointer.winPending)) {
                        pointer.cancelled = true;
                        return;
                    }
                    this.finishPointer(event, false);
                },

                syncDefaultEffort() {
                    if (!this.supportsEffort) {
                        this.effort = "";
                        return;
                    }
                    if ((!this.effortTouched && !this.effort)
                            || (this.effort && !this.effortOptions.includes(this.effort))) {
                        this.effort = preferredDefaultEffort(this.effortOptions);
                    }
                },
                selectAgent(id, force = false) {
                    if (!agents.some((option) => option.id === id) || (!force && id === this.agent)) return;
                    this.agent = id;
                    if (!this.busy) this.activeAgent = this.activeModel = null;
                    this.modelChoice = "";
                    this.manualModel = "";
                    this.effort = "high";
                    this.effortTouched = false;
                    this.models = [];
                    this.currentModel = "";
                    this.detectedVendor = null;
                    this.loadModels();
                },
                async loadModels() {
                    const epoch = ++modelEpoch;
                    this.loadingModels = true;
                    this.modelChanged();
                    try {
                        const catalog = await request(`/api/agents/${this.agent}/models`);
                        if (epoch !== modelEpoch) return;
                        this.models = catalog.models;
                        this.currentModel = catalog.configured_model ?? catalog.current_model
                            ?? (this.agent === "openai_api" ? catalog.models[0]?.slug : null) ?? "";
                        this.modelChanged();
                    } catch (error) {
                        if (epoch === modelEpoch) this.reportError("加载模型失败", error);
                    } finally {
                        if (epoch === modelEpoch) this.loadingModels = false;
                    }
                },
                modelQuery() { return new URLSearchParams({ agent_id: this.agent, model: this.effectiveModel }); },
                async modelChanged() {
                    this.syncDefaultEffort();
                    const epoch = ++vendorEpoch;
                    const query = this.modelQuery().toString();
                    if (this.detectedVendor) this.detectedVendor = null;
                    try {
                        const data = await request(`/api/vendors?${query}`);
                        if (epoch !== vendorEpoch || query !== this.modelQuery().toString()) return;
                        this.vendors = data.vendors;
                        this.detectedVendor = data.detected;
                    } catch (error) {
                        if (epoch === vendorEpoch) this.reportError("识别模型厂商失败", error);
                    }
                },

                beginProgress(label, timestamp) {
                    this.now = Date.now();
                    this.runStartedAt = Date.parse(timestamp) || this.now;
                    this.progressLabel = label;
                    this.caseIndex = this.caseTotal = this.caseDone = 0;
                },
                async startRun() {
                    if (this.busy || this.loadingModels) return;
                    this.actionError = "";
                    if (this.modelChoice === "@manual" && !this.effectiveModel) {
                        this.actionError = "请输入评测模型。";
                        return;
                    }
                    this.pending = "run";
                    this.clearVerdictResetTimer();
                    this.setRunPhase("network");
                    this.leaveEdgeCling();
                    this.activeAgent = this.agent;
                    this.activeModel = this.effectiveModel;
                    this.beginProgress("正在准备评测…");
                    const args = {
                        agent_id: this.agent, codex_model: this.effectiveModel || null,
                        reasoning_effort: this.supportsEffort ? this.effort || null : null,
                        run_tokenizer_check: this.tokenizerCheckEnabled,
                        abort_on_tokenizer_mismatch: this.tokenizerAbortOnMismatch,
                    };
                    try {
                        const params = this.modelQuery();
                        params.set("capability_band", "auto");
                        const suites = await request(`/api/suites?${params}`);
                        const suite = suites.find((item) => item.is_builtin && item.vendor_id && item.tier === this.tier);
                        if (!suite) throw new Error("当前厂商没有所选档位的题库。");
                        const record = await request("/api/diagnostics/run", "POST", { ...args, suite_id: suite.id });
                        if (record.run_id !== completedRunId) {
                            this.trackRun(record.run_id, record.started_at, record);
                        }
                    } catch (error) {
                        this.reportError("无法开始诊断", error);
                    } finally {
                        this.pending = "";
                    }
                },
                async cancelRun() {
                    if (!this.activeRunId || this.cancelling) return;
                    this.cancelling = true;
                    try {
                        await request(`/api/diagnostics/${encodeURIComponent(this.activeRunId)}/cancel`, "POST");
                    } catch (error) {
                        if (this.activeRunId) this.reportError("中止诊断失败", error);
                        this.cancelling = false;
                    }
                },
                async probeNetwork() {
                    if (this.busy) return;
                    this.pending = "network";
                    this.clearVerdictResetTimer();
                    this.setRunPhase("network");
                    this.leaveEdgeCling();
                    this.activeAgent = this.agent;
                    this.activeModel = null;
                    this.actionError = "";
                    this.beginProgress("探测网络…");
                    const agent = this.agent;
                    try {
                        const report = await request("/api/probe/network", "POST", { agent_id: agent });
                        if (!this.activeRunId) this.showNetworkVerdict(report);
                    } catch (error) {
                        this.reportError("网络探测失败", error);
                    } finally {
                        this.pending = "";
                    }
                },

                connectEvents() {
                    if (stopped) return;
                    const url = new URL("/ws/events", location.href);
                    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
                    if (lastSequence) url.searchParams.set("last_seq", lastSequence);
                    socket = new WebSocket(url);
                    socket.addEventListener("message", (message) => {
                        let frame;
                        try { frame = JSON.parse(message.data); } catch { return; }
                        if (frame.event === "heartbeat" || frame.seq <= lastSequence) return;
                        lastSequence = frame.seq;
                        this.handleEvent(frame);
                    });
                    socket.addEventListener("close", () => {
                        if (!stopped) reconnectTimer = setTimeout(() => this.connectEvents(), 1350);
                    });
                    socket.addEventListener("error", () => socket.close());
                },
                handleEvent({ event, run_id: runId, timestamp, payload }) {
                    if (stopped) return;
                    if (event === "config.updated") {
                        this.applyConfig(payload);
                        return;
                    }
                    if (event === "run.started") {
                        handledRunEvent = true;
                        this.trackRun(runId, timestamp);
                    } else if (event === "run.completed") {
                        handledRunEvent = true;
                        this.completeRun(runId, payload);
                    } else if (event === "network.completed" && !runId && !this.activeRunId) {
                        this.showNetworkVerdict(payload);
                    } else if (event === "network.progress" && (runId === this.activeRunId || (!runId && this.pending === "network"))) {
                        if (this.runPhase !== "network") this.setRunPhase("network");
                        this.progressLabel = stages[payload.stage] || "探测网络…";
                    } else if (event === "network.completed" && runId && runId === this.activeRunId) {
                        this.progressLabel = "网络探测完成，正在准备题目…";
                    } else if (runId && runId === this.activeRunId) {
                        if (event === "tokenizer.started") {
                            this.progressLabel = "验证词表指纹…";
                        } else if (event === "tokenizer.completed") {
                            if (payload.aborted_benchmark) this.progressLabel = "词表指纹不匹配，已中止后续题库";
                            else if (payload.status === "spoofed_usage") this.progressLabel = "疑似伪造 Token 用量";
                            else if (payload.status === "mismatch") this.progressLabel = "词表指纹不匹配";
                            else this.progressLabel = "词表指纹检测完成，正在准备题目…";
                        } else if (event === "benchmark.case_started") {
                            this.setRunPhase("case");
                            this.runCaseContext = { index: payload.index, total: payload.total, title: payload.title };
                            this.showChatter("running_case", 4200, this.runCaseContext);
                            this.scheduleRunChatter();
                            this.caseIndex = payload.index;
                            this.caseTotal = payload.total;
                            this.caseDone = Math.max(0, payload.index - 1);
                            this.progressLabel = `第 ${payload.index}/${payload.total} 题 · ${payload.title}`;
                        } else if (event === "benchmark.case_completed") {
                            clearTimeout(runChatterTimer);
                            this.caseDone = this.caseIndex;
                            this.progressLabel = `已完成 ${this.caseDone}/${this.caseTotal} 题`;
                        }
                    }
                },
                trackRun(id, timestamp, record) {
                    if (!id || id === completedRunId) return;
                    if (this.activeRunId !== id) {
                        this.clearVerdictResetTimer();
                        this.leaveEdgeCling();
                        this.activeRunId = id;
                        this.activeAgent = this.activeModel = null;
                        this.cancelling = false;
                        this.setRunPhase("network");
                        this.beginProgress("探测网络…", timestamp);
                        if (this.view === "result") this.setView("chat");
                    }
                    const update = (state) => {
                        if (this.activeRunId !== id || id === completedRunId) return;
                        this.activeAgent = state.agent_id;
                        this.activeModel = state.codex_model;
                    };
                    if (record) update(record);
                    else request(`/api/diagnostics/${encodeURIComponent(id)}`).then(update).catch(() => {});
                },
                async completeRun(id, eventRecord) {
                    completedRunId = id;
                    this.leaveEdgeCling();
                    const record = await request(`/api/diagnostics/${encodeURIComponent(id)}`)
                        .then((saved) => saved.status === "running" ? eventRecord : saved)
                        .catch(() => eventRecord);
                    if (id !== completedRunId || (this.activeRunId && this.activeRunId !== id)) return;
                    this.activeRunId = null;
                    this.cancelling = false;
                    this.showVerdict(record, record.agent_id, record.codex_model);
                },
                showNetworkVerdict(report) {
                    const key = `${report.target_agent}:${report.probed_at}`;
                    if (report.probed_at && key === displayedProbe) return;
                    displayedProbe = key;
                    this.showVerdict(report, report.target_agent, null);
                },
                showVerdict(record, agent, model) {
                    this.clearVerdictResetTimer();
                    const returning = this.waking || this.edgeState !== "none";
                    const wake = this.leaveEdgeCling();
                    this.actionError = "";
                    this.activeAgent = agent || null;
                    this.activeModel = model || null;
                    this.lastTitle = record.sanity_result?.attribution_title || (record.probed_at ? "网络探测结果" : "");
                    this.lastVerdict = art.classifyRunVerdict(record);
                    const reaction = ++this.reaction;
                    const open = () => {
                        if (stopped || this.mode === "off" || this.reaction !== reaction || this.activeRunId) return;
                        verdictOpenedAt = Date.now();
                        verdictGraceUntil = verdictOpenedAt + 4000;
                        this.setView("result");
                    };
                    if (returning) wake.then(open);
                    else open();
                },
            };
        });
    });
})();
