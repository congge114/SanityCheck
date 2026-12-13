(() => {
    "use strict";

    const root = typeof window === "undefined" ? globalThis : window;
    const art = root.SanityPetArt ?? (typeof module !== "undefined" ? require("./pet-art.js") : null);
    const SIZE = 384;
    const FRAME_MS = 1000 / 60;
    const IDLE_FRAME_MS = 1000 / 28;
    const CALM_POSES = new Set(["idle", "edge_left", "edge_right", "edge_top", "edge_bottom"]);
    const CALM_POS_EPS = 0.004;
    const CALM_VEL_EPS = 0.03;
    const TRANSITION_SECONDS = .34;
    const BLINK_MIN_SECONDS = 4.0;
    const BLINK_MAX_SECONDS = 8.0;
    const BLINK_DURATION_SECONDS = 0.20;
    const CLICK_FEEDBACK_SECONDS = 0.26;
    const DROP_REBOUND_SECONDS = 0.21;
    const TAIL_LAG_SECONDS = 0.125;
    const JUMP_SECONDS = 2.6;
    const DROP_INTERVAL = .62;
    const PRISM_COLORS = ["#D680FF", "#6AD6FF", "#FFE078", "#FF92C2"];
    const cache = new Map();
    const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
    const lerp = (from, to, t) => from + (to - from) * t;
    const smooth = (t) => {
        t = clamp(t, 0, 1);
        return t * t * (3 - 2 * t);
    };
    const normalize = (value) => clamp(Number(value) || 0, -1, 1);
    const channelDefaults = {
        scaleX: 1, scaleY: 1, offsetX: 0, offsetY: 0, tilt: 0, flipX: 1,
        headLag: 0, tailLag: 0, pointerX: 0, pointerY: 0, auraAlpha: 0, shadowScale: 1, edgeReveal: 0.54, edgeSlide: 0.16,
    };

    // Integrate the damped oscillator analytically. The result remains stable after a skipped frame.
    function springStep(state, target, stiffness, damping, dt) {
        dt = clamp(dt, 0, .05);
        const displacement = state.value - target;
        const halfDamping = damping * .5;
        const discriminant = halfDamping ** 2 - stiffness;
        const frequency = Math.sqrt(Math.abs(discriminant));
        let cosine = 1;
        let sine = dt;
        if (discriminant < -1e-6) {
            cosine = Math.cos(frequency * dt);
            sine = Math.sin(frequency * dt) / frequency;
        } else if (discriminant > 1e-6) {
            cosine = Math.cosh(frequency * dt);
            sine = Math.sinh(frequency * dt) / frequency;
        }
        const decay = Math.exp(-halfDamping * dt);
        return {
            value: target + decay * (displacement * cosine + (state.velocity + halfDamping * displacement) * sine),
            velocity: decay * (state.velocity * cosine - (halfDamping * state.velocity + stiffness * displacement) * sine),
        };
    }

    function computeTransitionBlend(elapsed, duration = TRANSITION_SECONDS, reducedMotion = false) {
        if (reducedMotion) return 1;
        if (elapsed <= 0) return 0;
        if (elapsed >= duration) return 1;
        return smooth((elapsed / duration - .30) / .45);
    }

    const HOPS = [
        { start: .15, end: .90, rise: .14 },
        { start: 1.08, end: 2.05, rise: .18 },
    ];

    function computeDoubleJumpArc(elapsed, height = 1) {
        for (const { start, end, rise } of HOPS) {
            if (elapsed > start && elapsed < end) {
                const t = (elapsed - start) / (end - start);
                return -4 * t * (1 - t) * rise * height;
            }
        }
        return 0;
    }

    function stepDroolPhysics(state, dt, { x, y, floor, gravity = 420 }) {
        dt = clamp(dt, 0, .05);
        const drops = [];
        const ripples = state.ripples.map((ripple) => ({ ...ripple, age: ripple.age + dt }))
            .filter((ripple) => ripple.age < .72);
        for (const drop of state.drops) {
            const vy = drop.vy + gravity * dt;
            const nextY = drop.y + (drop.vy + vy) * .5 * dt;
            if (nextY >= floor) ripples.push({ x: drop.x, y: floor, age: 0 });
            else drops.push({ x: drop.x, y: nextY, vy });
        }
        let spawnIn = state.spawnIn - dt;
        if (spawnIn <= 1e-9) {
            drops.push({ x, y, vy: 12 });
            spawnIn += DROP_INTERVAL;
        }
        return { drops, ripples, spawnIn };
    }

    function loadImage(url) {
        if (cache.has(url)) return cache.get(url);
        const entry = { image: null, ready: null };
        cache.set(url, entry);
        entry.ready = new Promise((resolve) => {
            if (typeof root.Image !== "function") return resolve(null);
            const image = new root.Image();
            const finish = (bitmap) => {
                image.onload = image.onerror = null;
                entry.image = bitmap;
                resolve(bitmap);
            };
            image.onload = () => {
                if (image.decode) image.decode().then(() => finish(image), () => finish(image));
                else finish(image);
            };
            image.onerror = () => finish(null);
            image.src = url;
        });
        return entry;
    }

    function preloadCharacter(id) {
        return Promise.all(art.getCharacterPreloadUrls(id).map((url) => loadImage(url).ready));
    }

    const CHAT_VARIANTS = {
        codex: ["chat", "hum", "thinking", "pat"],
        gemini: ["full", "thinking", "hum", "pat"],
        claude: ["thinking", "hum", "pat", "chat"],
    };

    function spriteFor(characterId, pose, chatVariant = 0) {
        // Keep wall/edge peek on a single silhouette for continuous spring sliding,
        // vary expressive style-matched sprites when opening the chat bubble, and
        // avoid Gemini's off-proportion dragging/chat outlier sprites.
        let resolved;
        if (pose === "chat") {
            const list = CHAT_VARIANTS[characterId] ?? CHAT_VARIANTS.codex;
            const idx = Math.abs(Math.trunc((chatVariant || 1) - 1)) % list.length;
            resolved = list[idx];
        } else if (pose === "edge_left") resolved = "edge_left_peek";
        else if (pose === "edge_right") resolved = "edge_right_peek";
        else resolved = art.resolveSpritePose ? art.resolveSpritePose(pose) : (pose === "walk" ? "idle" : pose);
        return loadImage(`/static/pets/${characterId}/${resolved}.webp`);
    }

    function spriteLayout({
        size, scaleX = 1, scaleY = 1, time = 0, pointerX = 0, pointerY = 0,
        headLag = 0, wave = 1, edgeSide = "right", edgeWeight = 0, lean = 0,
    }) {
        const breath = Math.sin(time * 2.1);
        const width = size * scaleX * (1 + .008 * breath * wave + lean * .65);
        const height = size * scaleY;
        const shift = (3.0 * pointerX + headLag * 12) * (1 - edgeWeight);
        const lift = (pointerY * 1.4 + breath * wave * 1.1) * (1 - edgeWeight);
        const left = lerp((size - width) * .5 + shift, edgeSide === "left" ? 0 : size - width, edgeWeight);
        const skewX = clamp(-(pointerX * .022 + headLag * .12) * (1 - edgeWeight), -.075, .075);
        return { left, top: lift, width, height, skewX };
    }

    // Draw the full sprite in a single continuous affine pass (no horizontal strip slicing),
    // eliminating WebKit HiDPI seams and horizontal striping while keeping wall edges flush.
    function drawDeformedSprite(ctx, img, params) {
        const { left, top, width, height, skewX } = spriteLayout(params);
        if (Math.abs(skewX) > 1e-5) {
            const anchorX = left + width * .5;
            const anchorY = top + height;
            ctx.save();
            ctx.translate(anchorX, anchorY);
            ctx.transform(1, 0, skewX, 1, 0, 0);
            ctx.translate(-anchorX, -anchorY);
            ctx.drawImage(img, 0, 0, SIZE, SIZE, left, top, width, height);
            ctx.restore();
        } else {
            ctx.drawImage(img, 0, 0, SIZE, SIZE, left, top, width, height);
        }
    }

    function ellipse(ctx, x, y, rx, ry, fill) {
        ctx.beginPath();
        ctx.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
        if (fill) {
            ctx.fillStyle = fill;
            ctx.fill();
        }
    }

    function star(ctx, x, y, radius, color) {
        ctx.beginPath();
        for (let i = 0; i < 8; i++) {
            const angle = (i - 2) * Math.PI / 4;
            const r = i % 2 ? radius * .28 : radius;
            if (i === 0) ctx.moveTo(x + Math.cos(angle) * r, y + Math.sin(angle) * r);
            else ctx.lineTo(x + Math.cos(angle) * r, y + Math.sin(angle) * r);
        }
        ctx.closePath();
        ctx.fillStyle = color;
        ctx.fill();
    }

    function drawFist(ctx, x, y, size, time) {
        ctx.save();
        ctx.translate(x, y);
        const pulse = size * (1 + Math.sin(time * 5) * .07);
        ctx.scale(pulse, pulse);
        ctx.lineCap = "round";
        ctx.strokeStyle = "#EDAD37";
        ctx.lineWidth = .075;
        for (let i = 0; i < 8; i++) {
            const angle = i * Math.PI / 4;
            ctx.beginPath();
            ctx.moveTo(Math.cos(angle) * .83, Math.sin(angle) * .83);
            ctx.lineTo(Math.cos(angle) * 1.07, Math.sin(angle) * 1.07);
            ctx.stroke();
        }
        ellipse(ctx, 0, 0, .72, .72, "#F9C952");
        const gloss = ctx.createLinearGradient(0, -.65, .35, .64);
        gloss.addColorStop(0, "#FFFAE0");
        gloss.addColorStop(.55, "#FFDE8A");
        gloss.addColorStop(1, "#ECA043");
        ctx.beginPath();
        ctx.moveTo(-.36, .45);
        ctx.bezierCurveTo(-.47, .35, -.54, -.02, -.43, -.11);
        ctx.quadraticCurveTo(-.46, -.40, -.26, -.37);
        ctx.quadraticCurveTo(-.21, -.53, -.04, -.44);
        ctx.quadraticCurveTo(.10, -.59, .22, -.43);
        ctx.quadraticCurveTo(.44, -.50, .45, -.27);
        ctx.bezierCurveTo(.48, -.02, .39, .23, .26, .42);
        ctx.quadraticCurveTo(.04, .55, -.36, .45);
        ctx.fillStyle = gloss;
        ctx.fill();
        ctx.strokeStyle = "#B66B2B";
        ctx.lineWidth = .055;
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(-.42, -.10);
        ctx.bezierCurveTo(-.27, -.24, -.01, -.04, .04, .09);
        ctx.quadraticCurveTo(.02, .20, -.15, .15);
        ctx.moveTo(-.25, -.36);
        ctx.lineTo(-.23, -.20);
        ctx.moveTo(-.04, -.43);
        ctx.lineTo(-.02, -.22);
        ctx.moveTo(.22, -.41);
        ctx.lineTo(.24, -.18);
        ctx.stroke();
        ctx.restore();
    }

    function drawGhost(ctx, x, y, size) {
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(size, size);
        ctx.beginPath();
        ctx.moveTo(-.8, .83);
        ctx.bezierCurveTo(-.40, .24, -.84, -.01, -.60, -.40);
        ctx.bezierCurveTo(-.22, -1.06, .75, -.8, .75, -.04);
        ctx.bezierCurveTo(.75, .35, .52, .60, .14, .48);
        ctx.quadraticCurveTo(-.13, .38, -.8, .83);
        ctx.fillStyle = "#EAF8FFD9";
        ctx.fill();
        ctx.lineWidth = .07;
        ctx.strokeStyle = "#97AED6";
        ctx.stroke();
        ellipse(ctx, -.17, -.2, .075, .12, "#7382AB");
        ellipse(ctx, .32, -.2, .075, .12, "#7382AB");
        ellipse(ctx, .09, .08, .10, .073, "#7382AB");
        ctx.restore();
    }

    function drawClawdMascot(ctx, x, y, size, time, reducedMotion) {
        const hop = reducedMotion ? 0 : Math.abs(Math.sin(time * 3.4)) * size * .055;
        const wiggle = reducedMotion ? 0 : Math.sin(time * 5.2) * .12;
        ctx.save();
        ctx.translate(x, y - hop);
        ctx.rotate(wiggle * .35);
        const s = size * .145;
        // Copper-orange chibi pixel-style Clawd mascot
        ctx.fillStyle = "#DE7B42";
        ctx.strokeStyle = "#8C421A";
        ctx.lineWidth = Math.max(1, s * .07);
        // Body
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(-s * .78, -s * .52, s * 1.56, s * 1.02, s * .24);
        else ctx.rect(-s * .78, -s * .52, s * 1.56, s * 1.02);
        ctx.fill();
        ctx.stroke();
        // Little arms & legs
        ctx.fillStyle = "#DE7B42";
        ctx.fillRect(-s * 1.02, -s * .16, s * .26, s * .34);
        ctx.fillRect(s * .76, -s * .16, s * .26, s * .34);
        ctx.fillRect(-s * .54, s * .46, s * .24, s * .28);
        ctx.fillRect(-s * .18, s * .46, s * .22, s * .28);
        ctx.fillRect(s * .14, s * .46, s * .22, s * .28);
        ctx.fillRect(s * .44, s * .46, s * .22, s * .28);
        // Cute eyes & blush
        ellipse(ctx, -s * .30, -s * .06, s * .11, s * .14, "#2B1910");
        ellipse(ctx, s * .30, -s * .06, s * .11, s * .14, "#2B1910");
        ellipse(ctx, -s * .46, s * .14, s * .12, s * .07, "#F7B18E");
        ellipse(ctx, s * .46, s * .14, s * .12, s * .07, "#F7B18E");
        ctx.restore();
    }

    function drawBananaBrush(ctx, x, y, size, time, reducedMotion) {
        const swish = reducedMotion ? 0 : Math.sin(time * 4.2) * .32;
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(-.45 + swish);
        const s = size * .15;
        // Curved pastel magic trail
        if (!reducedMotion) {
            const trail = ctx.createLinearGradient(-s * 1.6, s * .8, s * .9, -s * 1.1);
            trail.addColorStop(0, "rgba(182, 128, 255, 0)");
            trail.addColorStop(.5, "rgba(114, 212, 255, .78)");
            trail.addColorStop(1, "rgba(255, 224, 114, .92)");
            ctx.beginPath();
            ctx.moveTo(-s * 1.4, s * .9);
            ctx.quadraticCurveTo(-s * .2, -s * .8, s * .9, -s * .6);
            ctx.strokeStyle = trail;
            ctx.lineWidth = Math.max(2, s * .2);
            ctx.lineCap = "round";
            ctx.stroke();
        }
        // Glossy Nano Banana paintbrush
        ctx.beginPath();
        ctx.moveTo(-s * .75, s * .42);
        ctx.quadraticCurveTo(-s * .1, -s * .78, s * .88, -s * .36);
        ctx.quadraticCurveTo(s * .14, -s * .08, -s * .52, s * .62);
        ctx.closePath();
        const yellow = ctx.createLinearGradient(-s * .6, s * .5, s * .8, -s * .4);
        yellow.addColorStop(0, "#F7C531");
        yellow.addColorStop(.55, "#FFE875");
        yellow.addColorStop(1, "#F5B82E");
        ctx.fillStyle = yellow;
        ctx.fill();
        ctx.strokeStyle = "#A87416";
        ctx.lineWidth = Math.max(1, s * .08);
        ctx.stroke();
        // Glowing paint tip
        ellipse(ctx, s * .88, -s * .36, s * .17, s * .13, "#B884FF");
        ctx.restore();
    }

    function drawFloatingBadge(ctx, x, y, text, fill, stroke, ink, fontSize) {
        ctx.save();
        ctx.font = `600 ${Math.round(fontSize)}px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif`;
        const measured = ctx.measureText?.(text)?.width;
        const w = (Number.isFinite(measured) ? measured : text.length * fontSize * .72) + fontSize * 1.1;
        const h = fontSize * 1.65;
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(x - w * .5, y - h * .5, w, h, h * .5);
        else ctx.rect(x - w * .5, y - h * .5, w, h);
        ctx.fillStyle = fill;
        ctx.fill();
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = ink;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(text, x, y + .5);
        ctx.restore();
    }

    function drawCup(ctx, x, y, size, time, tea, reducedMotion) {
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(size, size);
        ellipse(ctx, 0, .064, .091, .018, tea ? "#F4C6AF" : "#CBDDE4");
        ellipse(ctx, .065, .015, .026, .027);
        ctx.strokeStyle = tea ? "#AC634B" : "#637E88";
        ctx.lineWidth = .012;
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(-.064, -.014);
        ctx.quadraticCurveTo(-.064, .061, -.028, .064);
        ctx.lineTo(.026, .064);
        ctx.quadraticCurveTo(.062, .062, .064, -.014);
        ctx.closePath();
        ctx.fillStyle = tea ? "#FFF1E6" : "#ECF6FA";
        ctx.fill();
        ctx.stroke();
        ellipse(ctx, 0, -.015, .064, .019, tea ? "#B86738" : "#936042");
        ellipse(ctx, 0, -.015, .025, .008, tea ? "#DA995F" : "#EAD1AA");
        for (let i = 0; i < 2; i++) {
            const wave = reducedMotion ? 0 : Math.sin(time * 2.8 + i * 2);
            const sx = -.023 + i * .046;
            ctx.beginPath();
            ctx.moveTo(sx, -.036);
            ctx.quadraticCurveTo(sx + wave * .025 - .015, -.066, sx + .006, -.098 - i * .013);
            ctx.strokeStyle = tea ? "#F3C9AA" : "#BDD8E2";
            ctx.lineWidth = .008;
            ctx.lineCap = "round";
            ctx.stroke();
        }
        ctx.restore();
    }

    function drawSlide(ctx, x, y, size) {
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(size, size);
        ctx.shadowColor = "#7DC9F7";
        ctx.shadowBlur = size * .065;
        ctx.fillStyle = "#E4F4FF";
        ctx.strokeStyle = "#6E9BD1";
        ctx.lineWidth = .009;
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(-.12, -.081, .24, .162, .019);
        else ctx.rect(-.12, -.081, .24, .162);
        ctx.fill();
        ctx.shadowBlur = 0;
        ctx.stroke();
        ctx.fillStyle = "#516EB5";
        ctx.fillRect(-.09, -.055, .135, .013);
        for (let i = 0; i < 3; i++) {
            const row = -.018 + i * .029;
            ellipse(ctx, -.082, row, .008, .008, "#7789D6");
            ctx.fillStyle = "#96ABD5";
            ctx.fillRect(-.061, row - .004, .13 - i * .015, .008);
        }
        ctx.restore();
    }

    function droolTip(mouth, size, time) {
        return { x: mouth.x + Math.sin(time * 4.4) * size * .009, y: mouth.y + size * (.076 + Math.sin(time * 3.6) * .011) };
    }

    function drawDrool(ctx, mouth, tip, floor, physics, size) {
        const w = Math.max(1.1, size * .0095);
        const bulb = Math.max(1.7, size * .0155);
        const water = ctx.createLinearGradient(0, mouth.y, 0, tip.y + bulb);
        water.addColorStop(0, "rgba(222, 248, 255, .68)");
        water.addColorStop(.52, "rgba(186, 238, 255, .82)");
        water.addColorStop(1, "rgba(128, 206, 242, .86)");
        // Tiny dainty open-mouth dot
        ellipse(ctx, mouth.x, mouth.y, size * .0095, size * .006, "rgba(148, 96, 114, .58)");
        // Slender translucent crystal drool thread + dainty glistening tip
        ctx.beginPath();
        ctx.moveTo(mouth.x - w * .65, mouth.y + .5);
        ctx.bezierCurveTo(
            mouth.x - w * .15, mouth.y + (tip.y - mouth.y) * .45,
            tip.x - bulb, tip.y - bulb * .45,
            tip.x - bulb * .72, tip.y + bulb * .25,
        );
        ctx.bezierCurveTo(
            tip.x - bulb * .15, tip.y + bulb * 1.15,
            tip.x + bulb * .85, tip.y + bulb * .95,
            tip.x + bulb * .78, tip.y + bulb * .1,
        );
        ctx.bezierCurveTo(
            tip.x + bulb * .65, tip.y - bulb * .55,
            mouth.x + w * .5, mouth.y + (tip.y - mouth.y) * .42,
            mouth.x + w * .72, mouth.y + .3,
        );
        ctx.closePath();
        ctx.fillStyle = water;
        ctx.fill();
        ctx.strokeStyle = "rgba(156, 224, 248, .55)";
        ctx.lineWidth = Math.max(.6, size * .004);
        ctx.stroke();
        // Crisp tiny specular shimmer on drool tip
        ellipse(ctx, tip.x - bulb * .22, tip.y - bulb * .05, Math.max(.55, bulb * .24), Math.max(.9, bulb * .42), "rgba(255, 255, 255, .88)");

        const puddle = ctx.createLinearGradient(0, floor - 3, 0, floor + 3);
        puddle.addColorStop(0, "rgba(225, 250, 255, .62)");
        puddle.addColorStop(1, "rgba(128, 204, 238, .48)");
        ellipse(ctx, mouth.x, floor + 1, size * .056, size * .014, puddle);

        for (const drop of physics.drops) {
            ellipse(ctx, drop.x, drop.y, size * .0065, size * .0125, "rgba(156, 224, 248, .85)");
            ellipse(ctx, drop.x - .3, drop.y - .4, .45, .75, "rgba(255, 255, 255, .9)");
        }
        for (const ripple of physics.ripples) {
            ctx.lineWidth = .85;
            for (let ring = 0; ring < 2; ring++) {
                const t = ripple.age / .72 - ring * .18;
                if (t < 0) continue;
                ellipse(ctx, ripple.x, ripple.y, 1.5 + t * size * .068, .8 + t * size * .017);
                ctx.strokeStyle = `rgba(219, 248, 255, ${Math.max(0, .75 * (1 - t))})`;
                ctx.stroke();
            }
        }
    }

    class PetCanvasAnimator {
        constructor(canvas, options = {}) {
            this.canvas = canvas;
            try {
                this.ctx = canvas?.getContext?.("2d");
            } catch {
                this.ctx = null;
            }
            if (!this.ctx) return;
            this.active = options.active !== false;
            this.paused = false;
            this.frame = null;
            this.lastFrame = null;
            this.nextFrame = null;
            this.lastFrameMs = null;
            this.lastTargets = null;
            this.getPointer = options.getPointer;
            this.pointer = { x: 0, y: 0 };
            this.dragVelocity = { x: 0, y: 0 };
            this.rig = Object.fromEntries(Object.entries(channelDefaults).map(([key, value]) => [key, { value, velocity: 0 }]));
            this.time = 0;
            this.poseTime = 0;
            this.blinkAt = Infinity;
            this.blinkDouble = false;
            this.transition = null;
            this.clickFeedback = null;
            this.dropRebound = null;
            this.requested = {};
            this.latestToken = 0;
            this.dust = [];
            this.sparks = [];
            this.hovering = false;
            this.resetDrool();
            this.motionPreference = root.matchMedia?.("(prefers-reduced-motion: reduce)");
            this.reducedMotion = options.reducedMotion ?? Boolean(this.motionPreference?.matches);
            this.onMotionPreference = (event) => this.setReducedMotion(event.matches);
            if (options.reducedMotion === undefined) this.motionPreference?.addEventListener?.("change", this.onMotionPreference);
            this.onResize = () => this.invalidate();
            if (typeof root.ResizeObserver === "function") {
                this.resizeObserver = new root.ResizeObserver(this.onResize);
                this.resizeObserver.observe(canvas);
            }
            root.addEventListener?.("resize", this.onResize);
            this.onVisibility = () => {
                if (!canvas.ownerDocument.hidden) {
                    this.invalidate();
                    return;
                }
                if (this.frame != null) root.cancelAnimationFrame(this.frame);
                this.frame = this.lastFrame = this.nextFrame = this.lastFrameMs = null;
            };
            canvas.ownerDocument?.addEventListener?.("visibilitychange", this.onVisibility);
            this.onFrame = (now) => {
                this.frame = null;
                if (!this.active) return;
                // rAF follows the display. Cap active animation at 60 fps and throttle calm steady-state idle to ~28 fps.
                const frameMs = this.targetFrameMs();
                const dueAt = this.nextFrame != null && this.lastFrame != null
                    ? Math.min(this.nextFrame, this.lastFrame + frameMs)
                    : this.nextFrame;
                if (dueAt == null || now >= dueAt - 1) {
                    const elapsed = this.lastFrame == null ? frameMs : Math.max(0, now - this.lastFrame);
                    this.lastFrame = now;
                    this.advance(elapsed / 1000);
                    this.draw();
                    const nextFrameMs = this.targetFrameMs();
                    const deadline = this.nextFrame != null && this.lastFrameMs === nextFrameMs ? this.nextFrame : now;
                    this.lastFrameMs = nextFrameMs;
                    this.nextFrame = deadline + nextFrameMs * Math.max(1, Math.floor((now + 1 - deadline) / nextFrameMs) + 1);
                }
                if (!this.reducedMotion || this.transition) this.invalidate();
                else this.lastFrame = this.nextFrame = this.lastFrameMs = null;
            };

            this.setState({ characterId: options.characterId, pose: options.mood ?? "idle" });
            for (const id of Object.keys(art.PET_CHARACTERS)) preloadCharacter(id);
        }

        isCalmState() {
            if (!this.state || this.reducedMotion || this.paused) return false;
            if (this.transition || this.clickFeedback || this.dropRebound || this.hovering) return false;
            if (this.dust.length || this.sparks.length || this.drool.drops.length || this.drool.ripples.length) return false;
            if (Math.abs(this.dragVelocity.x) > 1 || Math.abs(this.dragVelocity.y) > 1) return false;
            const { pose, motion, speaking, runPhase } = this.state;
            if (speaking || (runPhase && runPhase !== "idle")) return false;
            if (!CALM_POSES.has(pose)) return false;
            if (pose === "idle" && motion !== "bob") return false;
            if (pose.startsWith("edge_") && motion !== "edge") return false;
            if (!this.lastTargets) return false;
            const sampled = this.getPointer?.();
            const pointerX = normalize(sampled?.x ?? this.pointer.x);
            const pointerY = normalize(sampled?.y ?? this.pointer.y);
            if (Math.abs(pointerX - this.rig.pointerX.value) > CALM_POS_EPS
                || Math.abs(pointerY - this.rig.pointerY.value) > CALM_POS_EPS) return false;
            for (const key of Object.keys(channelDefaults)) {
                const channel = this.rig[key];
                const target = this.lastTargets[key];
                if (!channel || !Number.isFinite(target)) return false;
                if (Math.abs(channel.value - target) > CALM_POS_EPS || Math.abs(channel.velocity) > CALM_VEL_EPS) {
                    return false;
                }
            }
            return true;
        }

        targetFrameMs() {
            return this.isCalmState() ? IDLE_FRAME_MS : FRAME_MS;
        }

        wakeFrameCadence() {
            if (this.lastFrameMs === FRAME_MS) return;
            this.nextFrame = null;
            this.lastFrameMs = null;
        }

        resetDrool() {
            this.drool = { drops: [], ripples: [], spawnIn: DROP_INTERVAL };
        }

        invalidate() {
            if (!this.active || !this.ctx || this.frame != null || this.canvas.ownerDocument?.hidden) return;
            if (this.reducedMotion) this.draw();
            else this.frame = root.requestAnimationFrame(this.onFrame);
        }

        setActive(active) {
            if (Boolean(active) === this.active) return;
            if (active) this.resume();
            else this.pause();
        }

        pause() {
            if (!this.ctx) return;
            if (this.frame != null) root.cancelAnimationFrame(this.frame);
            this.frame = null;
            this.lastFrame = this.nextFrame = this.lastFrameMs = null;
            this.lastTargets = null;
            this.active = false;
            this.paused = true;
            this.transition = this.clickFeedback = this.dropRebound = null;
            this.dust.length = this.sparks.length = 0;
            this.dragVelocity = { x: 0, y: 0 };
            this.setPointer(0, 0);
            this.setHover(false);
            this.resetDrool();
            for (const [key, value] of Object.entries(channelDefaults)) {
                this.rig[key] = { value, velocity: 0 };
            }
        }

        resume() {
            if (!this.ctx) return;
            this.active = true;
            this.paused = false;
            this.poseTime = 0;
            this.wakeFrameCadence();
            this.scheduleNextBlink();
            this.invalidate();
        }

        setReducedMotion(alwaysStatic) {
            if (!this.ctx) return;
            this.reducedMotion = Boolean(alwaysStatic);
            this.resetDrool();
            this.dust.length = 0;
            this.sparks.length = 0;
            if (this.reducedMotion) {
                if (this.frame != null) root.cancelAnimationFrame(this.frame);
                this.frame = null;
                this.lastFrame = this.nextFrame = this.lastFrameMs = null;
                this.transition = this.clickFeedback = this.dropRebound = null;
            } else {
                this.wakeFrameCadence();
                this.scheduleNextBlink();
            }
            this.invalidate();
        }

        triggerClickFeedback() {
            if (this.reducedMotion || !this.state || this.paused || this.state.pose === "dragging") {
                this.clickFeedback = null;
                return;
            }
            this.clickFeedback = {
                elapsed: 0, duration: CLICK_FEEDBACK_SECONDS,
                pose: art.PET_CHARACTERS[this.state.characterId].clickPose ?? "chat",
            };
            this.wakeFrameCadence();
            this.invalidate();
        }

        getDiagnostics() {
            const { pose = null, characterId = null } = this.state ?? {};
            const character = art.PET_CHARACTERS[characterId];
            return {
                active: Boolean(this.active), reducedMotion: Boolean(this.reducedMotion), pose, characterId,
                blinkPose: character?.blinkPose ?? null, clickPose: character?.clickPose ?? null,
                nextBlinkInSec: character?.hasBlink && character?.blinkPose && Number.isFinite(this.blinkAt)
                    ? Math.max(0, this.blinkAt - this.time) : null,
                clickFeedbackActive: Boolean(this.clickFeedback), dropReboundActive: Boolean(this.dropRebound),
                frameRunning: this.frame != null,
                calmIdle: this.isCalmState(),
                targetFps: this.active && !this.reducedMotion ? Math.round(1000 / this.targetFrameMs()) : 0,
            };
        }

        setPointer(x, y) {
            const nextX = normalize(x);
            const nextY = normalize(y);
            if (nextX !== this.pointer.x || nextY !== this.pointer.y) this.wakeFrameCadence();
            this.pointer = { x: nextX, y: nextY };
        }

        setHover(active) {
            const next = Boolean(active);
            if (next !== this.hovering && next) this.wakeFrameCadence();
            this.hovering = next;
        }

        setDragVelocity(vx, vy) {
            const nextX = clamp(vx || 0, -1800, 1800);
            const nextY = clamp(vy || 0, -1800, 1800);
            if (Math.abs(nextX) > 1 || Math.abs(nextY) > 1) this.wakeFrameCadence();
            this.dragVelocity = { x: nextX, y: nextY };
        }

        setState(update) {
            if (!this.ctx) return;
            const next = { ...this.requested, ...update };
            if (!Object.hasOwn(art.PET_CHARACTERS, next.characterId)) next.characterId = "codex";
            const isKnownPose = Object.hasOwn(art.PET_MOTIONS, next.pose);
            if (!isKnownPose) next.pose = "idle";
            next.motion = update.motion ?? (update.pose && update.pose !== this.requested.pose
                ? art.getPoseMotion(next.pose) : next.motion ?? art.getPoseMotion(next.pose));
            this.requested = next;
            if (Number.isFinite(update.dragVelX) || Number.isFinite(update.dragVelY)) {
                this.setDragVelocity(update.dragVelX ?? this.dragVelocity.x, update.dragVelY ?? this.dragVelocity.y);
            }
            const token = ++this.latestToken;
            const sprite = spriteFor(next.characterId, next.pose, next.chatVariant);
            if (sprite.image) this.commitState(next, sprite.image, update.restart);
            else sprite.ready.then((image) => {
                if (token === this.latestToken && image) this.commitState(next, image, update.restart);
            });
        }

        commitState(next, image, restart) {
            const previous = this.state;
            if (next.pose === "dragging" || previous?.characterId !== next.characterId) {
                this.clickFeedback = this.dropRebound = null;
            }
            const changed = !previous || previous.pose !== next.pose || previous.characterId !== next.characterId ||
                previous.motion !== next.motion || (next.pose === "chat" && previous.chatVariant !== next.chatVariant) || restart;
            const sameEdgePeek = Boolean(
                previous && previous.characterId === next.characterId
                && previous.edgeSide && previous.edgeSide === next.edgeSide && !restart,
            );
            if (changed && !sameEdgePeek) {
                this.dust.length = 0;
                if (previous && !this.reducedMotion && !this.paused) {
                    const from = this.transition ? this.captureSprite() : this.image;
                    const fromAnchor = this.edgeAnchor();
                    const fromVAnchor = this.verticalEdgeAnchor();
                    this.transition = {
                        from, fromState: previous, fromAnchor, fromVAnchor, elapsed: 0,
                        fromPose: previous.pose, fromMotion: previous.motion, toPose: next.pose, toMotion: next.motion,
                    };
                    if (previous.pose === "dragging" && next.pose !== "dragging") {
                        this.dropRebound = { elapsed: 0, duration: DROP_REBOUND_SECONDS };
                        this.spawnDust(.38);
                        this.spawnDust(.62);
                    } else if (next.pose === "degraded") this.spawnDust(.5);
                    else if (next.pose === "full") this.spawnSparks(["#FFD76F", "#FFF0A3"], 8, .13);
                    else if (next.motion === "magic") this.spawnSparks(PRISM_COLORS, 8, .08);
                    else if (next.runPhase && next.runPhase !== "idle") this.spawnSparks(["#9BE5FF", "#CCC5FF"], 4);
                    else if (next.pose === "chat") this.spawnSparks(["#EDD8FF", "#FFF0A3"], 4);
                    else this.spawnSparks([art.PET_CHARACTERS[next.characterId].accent], 3);
                }
            }
            this.state = next;
            this.image = image;
            if (changed && !sameEdgePeek) {
                this.poseTime = 0;
                this.scheduleNextBlink();
                this.resetDrool();
            }
            if (changed || !this.isCalmState()) this.wakeFrameCadence();
            this.invalidate();
        }

        mixSprites(from, to, blend) {
            if (from === to || blend === 1) return to;
            if (blend === 0) return from;
            const buffer = from === this.blendCanvas ? "feedbackCanvas" : "blendCanvas";
            if (!this[buffer]) {
                this[buffer] = this.canvas.ownerDocument.createElement("canvas");
                this[buffer].width = this[buffer].height = SIZE;
            }
            // Blend premultiplied colors once before deformation. Two source-over draws
            // would thin opaque areas at the midpoint and reveal the desktop through them.
            const ctx = this[buffer].getContext("2d");
            ctx.clearRect(0, 0, SIZE, SIZE);
            ctx.globalAlpha = 1 - blend;
            ctx.drawImage(from, 0, 0);
            ctx.globalCompositeOperation = "lighter";
            ctx.globalAlpha = blend;
            ctx.drawImage(to, 0, 0);
            ctx.globalAlpha = 1;
            ctx.globalCompositeOperation = "source-over";
            return this[buffer];
        }

        currentSprite() {
            if (!this.transition) return this.image;
            return this.mixSprites(this.transition.from, this.image,
                computeTransitionBlend(this.transition.elapsed, TRANSITION_SECONDS, this.reducedMotion));
        }

        captureSprite() {
            const current = this.currentSprite();
            if (current !== this.blendCanvas) return current;
            const snapshot = this.canvas.ownerDocument.createElement("canvas");
            snapshot.width = snapshot.height = SIZE;
            snapshot.getContext("2d").drawImage(current, 0, 0);
            return snapshot;
        }

        edgeAnchor() {
            const target = this.state?.edgeSide === "left" ? -1 : this.state?.edgeSide === "right" ? 1 : 0;
            if (!this.transition) return target;
            return lerp(this.transition.fromAnchor, target, smooth(this.transition.elapsed / TRANSITION_SECONDS));
        }

        verticalEdgeAnchor() {
            const target = this.state?.edgeSide === "top" ? -1 : this.state?.edgeSide === "bottom" ? 1 : 0;
            if (!this.transition) return target;
            return lerp(this.transition.fromVAnchor, target, smooth(this.transition.elapsed / TRANSITION_SECONDS));
        }

        advance(dt) {
            if (this.paused) return;
            dt = clamp(dt, 0, .05);
            this.effectDt = dt;
            this.time += dt;
            const before = this.poseTime;
            this.poseTime += dt;
            const dragRelease = this.transition?.fromPose === "dragging" && this.transition.toPose !== "dragging";
            if (this.transition) {
                this.transition.elapsed += dt;
                if (this.transition.elapsed >= TRANSITION_SECONDS) this.transition = null;
            }
            if (!this.state || this.reducedMotion) return;

            const { motion, pose, walkFacing, speaking, edgeSide } = this.state;
            const t = this.poseTime;
            let squashWidth = 0;
            const sampled = this.getPointer?.();
            const targets = {
                ...channelDefaults,
                pointerX: normalize(sampled?.x ?? this.pointer.x),
                pointerY: normalize(sampled?.y ?? this.pointer.y),
                auraAlpha: pose === "full" ? .85 : ["running", "thinking"].includes(pose) ? .4 : .08,
            };
            if (edgeSide === "top" || edgeSide === "bottom") {
                targets.edgeReveal = motion === "peek" ? .78 : .54;
            }
            if (edgeSide === "left" || edgeSide === "right") {
                targets.edgeSlide = motion === "peek" ? 0 : .16;
            } else {
                targets.edgeSlide = .16;
            }
            this.dragVelocity.x *= Math.exp(-8 * dt);
            this.dragVelocity.y *= Math.exp(-8 * dt);
            targets.tilt = -clamp(this.dragVelocity.x * .025, -16, 16) * Math.PI / 180;
            targets.flipX = motion === "walk" && walkFacing === "left" ? -1 : 1;
            if (motion === "walk") {
                const step = t * 3.4;
                targets.offsetY = -.08 * Math.sin(Math.PI * (step % 1));
                targets.tilt += .079 * Math.sin(Math.PI * step);
                if (Math.floor(step) > Math.floor(before * 3.4)) this.spawnDust(Math.floor(step) % 2 ? .39 : .61);
            } else if (motion === "jump-twice" && t < JUMP_SECONDS) {
                targets.offsetY = computeDoubleJumpArc(t);
                targets.scaleY += .10 * smooth(-targets.offsetY / .16);
                for (const { end } of HOPS) {
                    if (before < end && t >= end) this.spawnDust(.5);
                    targets.scaleY -= .085 * Math.max(0, 1 - Math.abs(t - end) / .12);
                }
            } else if (motion === "listen") {
                const sideDir = this.state.bubbleSide === "left" ? -1 : 1;
                targets.tilt += sideDir * .042 + Math.sin(t * 2.2) * .018;
                targets.offsetY = -.016 + Math.sin(t * 2.2) * .007 - (speaking ? .014 * Math.abs(Math.sin(t * 9.5)) : 0);
            } else if (motion === "float") {
                targets.offsetY = -.045 + clamp(this.dragVelocity.y / 12500, -.06, .06);
                targets.offsetX = -this.dragVelocity.x / 24000;
            } else if (motion === "levitate") {
                targets.offsetY = -.115 + Math.sin(t * 2.2) * .026;
                targets.tilt += Math.sin(t * 1.5) * .055;
            } else if (motion === "banana") {
                targets.tilt += Math.sin(t * 4.4) * .055;
                targets.offsetY = -.024 * Math.abs(Math.sin(t * 2.2));
            } else if (motion === "vision") {
                targets.tilt += -.075 + Math.sin(t * 2.4) * .03;
            } else if (motion === "outline") {
                targets.offsetY = -.028 * Math.pow(Math.max(0, Math.sin(t * 3.8)), 2);
                targets.tilt += Math.sin(t * 1.9) * .038;
            } else if (motion === "slack") {
                targets.scaleY -= .02;
                targets.tilt += .042 + Math.sin(t * 1.5) * .03;
            } else if (motion === "praise") {
                targets.offsetY = -.046 * Math.abs(Math.sin(t * 4.6));
                targets.scaleY += .028 * Math.sin(t * 4.6);
            } else if (motion === "clawd") {
                targets.tilt += Math.sin(t * 2.1) * .032;
                targets.offsetY = -.012 * Math.sin(t * 2.1);
            } else if (motion === "bow") {
                const dip = Math.max(0, Math.sin(t * 2.3));
                targets.offsetY = .02 * dip;
                targets.tilt -= .048 * dip;
            } else if (motion === "read") {
                targets.tilt += Math.sin(t * 1.8) * .024;
            } else if (motion === "coffee") {
                const sip = Math.max(0, Math.sin(t * 2.5));
                targets.tilt += .065 * sip;
                targets.offsetY = -.017 * sip;
            } else if (motion === "ppt") {
                targets.tilt -= .06 * Math.max(0, Math.sin(t * 4.8));
                targets.offsetX = .018 * Math.sin(t * 2.4);
            } else if (motion === "magic") {
                const hop = Math.abs(Math.sin(t * 5.2));
                targets.offsetY = -.09 * hop;
                targets.tilt += .06 * Math.sin(t * 2.6);
                if (Math.floor(t / 1.2) > Math.floor(before / 1.2)) this.spawnSparks(PRISM_COLORS, 6);
            } else if (motion === "spin") {
                targets.offsetY = -.15 + .026 * Math.sin(t * 3.5);
                targets.tilt += .09 * Math.sin(t * 4.1);
                targets.offsetX = .045 * Math.sin(t * 2.1);
            } else if (motion === "tea") {
                targets.tilt += .028 * Math.sin(t * 2.2);
                targets.offsetY = -.009 * Math.sin(t * 2.2);
            } else if (motion === "clawd_cheer") {
                targets.offsetY = -.074 * Math.abs(Math.sin(t * 4.8));
                targets.tilt -= .04 * Math.sin(t * 4.8);
            } else if (motion === "shake") {
                targets.tilt += .07 * Math.sin(42 * t) * Math.exp(-1.7 * (t % 2.4));
            } else if (motion === "derp") {
                targets.scaleY -= .026;
                targets.offsetY = .016;
            } else if (motion === "sway" || motion === "rock") {
                targets.tilt += .035 * Math.sin(t * 4);
            } else if (motion === "squish" || motion === "slow") {
                targets.scaleY += .05 * Math.sin(t * 2.3);
            }

            if (this.transition && !dragRelease) {
                const { elapsed, fromMotion, toPose, toMotion } = this.transition;
                const progress = elapsed / TRANSITION_SECONDS;
                const crouch = Math.sin(Math.PI * smooth(progress / .53));
                const rebound = Math.sin(Math.PI * smooth((progress - .23) / .77));
                if (toPose === "degraded") {
                    targets.scaleY -= .14 * rebound;
                    squashWidth = .12 * rebound;
                    targets.offsetY += .045 * rebound;
                    targets.tilt += .13 * Math.sin(progress * 3 * Math.PI) * (1 - progress);
                } else if (fromMotion === "listen" && toPose === "idle") {
                    targets.scaleY -= .038 * rebound;
                    targets.offsetY += .024 * rebound;
                } else {
                    const proud = toPose === "full";
                    const working = ["running", "thinking"].includes(toPose) ||
                        (this.state.runPhase && this.state.runPhase !== "idle");
                    const bounce = toMotion === "jump-twice" ? 0 : proud ? .15 : working ? .055 : .038;
                    targets.scaleY -= (proud ? .16 : working ? .09 : .06) * crouch;
                    squashWidth = (proud ? .13 : .06) * crouch;
                    targets.offsetY -= bounce * rebound;
                    if (toPose === "chat") targets.tilt += (this.state.bubbleSide === "left" ? -1 : 1) * .068 * rebound;
                }
                const previousEdge = this.transition.fromState.edgeSide;
                if (previousEdge && !edgeSide) {
                    if (previousEdge === "top" || previousEdge === "bottom") {
                        targets.offsetY += (previousEdge === "top" ? 1 : -1) * .11 * rebound;
                    } else {
                        targets.offsetX += (previousEdge === "left" ? 1 : -1) * .11 * rebound;
                        targets.offsetY -= .07 * rebound;
                    }
                } else if (edgeSide && !previousEdge) {
                    const approach = .08 * (1 - smooth(progress));
                    if (edgeSide === "top" || edgeSide === "bottom") {
                        targets.offsetY += (edgeSide === "top" ? 1 : -1) * approach;
                    } else {
                        targets.offsetX += (edgeSide === "left" ? 1 : -1) * approach;
                    }
                }
            }

            if (this.dropRebound) {
                const drop = this.dropRebound;
                drop.elapsed += dt;
                if (drop.elapsed >= drop.duration) this.dropRebound = null;
                else {
                    const progress = drop.elapsed / drop.duration;
                    const crouch = Math.sin(Math.PI * smooth(progress / .53));
                    const rebound = Math.sin(Math.PI * smooth((progress - .23) / .77));
                    targets.scaleY -= .11 * crouch;
                    squashWidth = Math.max(squashWidth, .09 * crouch);
                    targets.offsetY += .026 * crouch - .034 * rebound;
                }
            }
            if (this.clickFeedback) {
                const feedback = this.clickFeedback;
                feedback.elapsed += dt;
                if (feedback.elapsed >= feedback.duration) this.clickFeedback = null;
                else {
                    const pulse = Math.sin(Math.PI * smooth(feedback.elapsed / feedback.duration));
                    const sideDir = this.state.bubbleSide === "left" ? -1 : 1;
                    targets.offsetY -= .024 * pulse;
                    targets.scaleY += .032 * pulse;
                    targets.tilt += sideDir * .045 * pulse;
                }
            }
            if (speaking) targets.scaleY += .016 * Math.sin(t * 15);
            else if (pose !== "idle" || edgeSide) targets.scaleY += .006 * Math.sin(this.time * 2.1);
            targets.scaleX = 1 / Math.sqrt(targets.scaleY);
            if (squashWidth > 0) targets.scaleX = Math.max(1 + squashWidth, targets.scaleX);
            if (this.hovering && !this.state.edgeSide && pose !== "dragging") {
                targets.scaleY += .016;
                targets.tilt += .028 * targets.pointerX;
            }
            targets.headLag = this.rig.tilt.value * -.85;
            const hasTail = art.PET_CHARACTERS[this.state.characterId].tailSprite;
            if (hasTail) targets.tailLag = this.rig.tilt.value;
            targets.shadowScale = clamp(1 + 2.3 * targets.offsetY, .48, 1.15);
            this.lastTargets = targets;
            for (const key of Object.keys(channelDefaults)) {
                if (key === "tailLag") {
                    if (hasTail) {
                        this.rig.tailLag = springStep(this.rig.tailLag, targets.tailLag,
                            1 / TAIL_LAG_SECONDS ** 2, 2 / TAIL_LAG_SECONDS, dt);
                    }
                    continue;
                }
                const lag = ["headLag", "tilt", "pointerX", "pointerY"].includes(key);
                const peekSpring = key === "edgeReveal" || key === "edgeSlide";
                const stiffness = key === "offsetY" && motion === "jump-twice" ? 1700 : peekSpring ? 240 : lag ? 175 : 760;
                const dampingFactor = peekSpring ? 1.52 : lag ? 1.55 : 2;
                this.rig[key] = springStep(this.rig[key], targets[key], stiffness, Math.sqrt(stiffness) * dampingFactor, dt);
            }
            for (const puff of this.dust) puff.age += dt;
            this.dust = this.dust.filter(({ age }) => age < .42);
            for (const spark of this.sparks) spark.age += dt;
            this.sparks = this.sparks.filter(({ age, life }) => age < life);
        }

        spawnSparks(colors, count, delay = 0) {
            this.wakeFrameCadence();
            for (let i = 0; i < count; i++) {
                const angle = i * Math.PI * 2 / count;
                this.sparks.push({
                    color: colors[i % colors.length], age: -delay, life: .48 + (i % 3) * .10,
                    vx: Math.cos(angle) * (.24 + (i % 2) * .14), vy: Math.sin(angle) * .28 - .30,
                    radius: .018 + (i % 3) * .007,
                });
            }
            if (this.sparks.length > 12) this.sparks.splice(0, this.sparks.length - 12);
        }

        spawnDust(x) {
            this.wakeFrameCadence();
            for (let i = -1; i <= 1; i++) this.dust.push({ x: x + i * .025, vx: i * .12, age: 0 });
        }

        scheduleNextBlink() {
            const character = art.PET_CHARACTERS[this.state?.characterId];
            if (!character?.hasBlink || !character?.blinkPose) {
                this.blinkAt = Infinity;
                this.blinkDouble = false;
                return;
            }
            this.blinkAt = this.time + BLINK_MIN_SECONDS + Math.random() * (BLINK_MAX_SECONDS - BLINK_MIN_SECONDS);
            this.blinkDouble = Math.random() < 0.16;
        }

        blinkAlpha() {
            const character = art.PET_CHARACTERS[this.state?.characterId];
            if (!character?.hasBlink || !character?.blinkPose) return 0;
            if (this.paused || this.reducedMotion || this.transition || this.clickFeedback || this.dropRebound
                || !["idle", "edge_bottom", "edge_bottom_peek", "edge_top", "edge_top_peek"].includes(this.state?.pose)
                || this.time < this.blinkAt) return 0;
            let phase = this.time - this.blinkAt;
            const repeatAt = BLINK_DURATION_SECONDS + .05;
            if (this.blinkDouble && phase >= repeatAt) phase -= repeatAt;
            if (phase >= BLINK_DURATION_SECONDS) {
                if (!this.blinkDouble || this.time - this.blinkAt >= repeatAt + BLINK_DURATION_SECONDS) this.scheduleNextBlink();
                return 0;
            }
            if (phase < .04) return smooth(phase / .04);
            return phase < .15 ? 1 : 1 - smooth((phase - .15) / .05);
        }

        draw() {
            const { canvas, ctx } = this;
            const w = canvas.clientWidth, h = canvas.clientHeight;
            if (!w || !h) return;
            const dpr = Math.min(root.devicePixelRatio || 1, 2.5);
            const pixelWidth = Math.round(w * dpr), pixelHeight = Math.round(h * dpr);
            if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
            if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
            ctx.setTransform(pixelWidth / w, 0, 0, pixelHeight / h, 0, 0);
            ctx.clearRect(0, 0, w, h);
            if (!this.image) return;
            const { characterId, pose } = this.state;
            const character = art.PET_CHARACTERS[characterId];

            const anchor = this.edgeAnchor();
            const edgeSide = anchor < 0 ? "left" : "right";
            const edgeWeight = Math.abs(anchor);
            const vAnchor = this.verticalEdgeAnchor();
            const vWeight = Math.abs(vAnchor);
            const anyEdgeWeight = Math.max(edgeWeight, vWeight);
            const size = Math.min(w, h * lerp(.81, .93, edgeWeight));
            const time = this.reducedMotion ? 0 : this.time;
            const channel = (key) => this.reducedMotion ? channelDefaults[key] : this.rig[key].value;
            const scaleX = channel("scaleX"), scaleY = channel("scaleY");
            const floor = h * .94;
            const slideFrac = this.reducedMotion ? (this.state.motion === "peek" ? 0 : .16) : channel("edgeSlide");
            const edgeShiftX = edgeWeight * slideFrac * size * (edgeSide === "left" ? -1 : 1);
            const edgeCenter = (edgeSide === "left" ? size * .5 : w - size * .5) + edgeShiftX;
            const center = lerp(w * .5 + channel("offsetX") * w, edgeCenter, edgeWeight);
            const base = floor + channel("offsetY") * h;
            const standY = size * scaleY * (372 / SIZE);
            const tilt = channel("tilt") * (1 - edgeWeight);
            const flip = lerp(channel("flipX"), 1, edgeWeight);
            const params = {
                size, scaleX, scaleY, time, pointerX: channel("pointerX"), pointerY: channel("pointerY"),
                headLag: channel("headLag"), edgeSide, edgeWeight,
                wave: this.reducedMotion || (pose === "idle" && !this.state.edgeSide) ? 0 : 1,
                lean: 0,
                flying: ["float", "jump-twice", "levitate", "spin", "magic"].includes(this.state.motion),
            };

            const aura = channel("auraAlpha");
            if (anyEdgeWeight < 1 && aura > .01) {
                const halo = ctx.createRadialGradient(center, base - size * .52, 4, center, base - size * .52, size * .55);
                halo.addColorStop(0, this.state.pose === "full" ? "#FFD76FBA" : "#ABAEF47A");
                halo.addColorStop(1, "#D6D8F700");
                ctx.globalAlpha = aura * (1 - anyEdgeWeight);
                ctx.fillStyle = halo;
                ctx.fillRect(0, 0, w, h);
                ctx.globalAlpha = 1;
            }
            ctx.globalAlpha = 1 - anyEdgeWeight;
            ellipse(ctx, center, floor, size * .27 * channel("shadowScale"), size * .027, "#14162336");
            ctx.globalAlpha = 1;

            let pivotX = center, pivotY = base, rotation = tilt, localY = -standY, spriteFlip = flip;
            if (vWeight > .001) {
                const top = vAnchor < 0;
                const peek = this.state.motion === "peek";
                const vSize = Math.min(w, h * .92);
                const reveal = vSize * (this.reducedMotion ? (peek ? .78 : .54) : channel("edgeReveal"));
                const bob = Math.sin(time * (top ? 2.5 : 2.1)) * vSize * (top ? .012 : .018);
                const cursorTilt = this.hovering ? params.pointerX * .045 : 0;
                const sway = Math.sin(time * 1.85) * .045 - cursorTilt;
                const peekTilt = cursorTilt + (peek && !this.reducedMotion ? .035 * Math.sin(time * 2.3) : 0);
                pivotX = lerp(center, w * .5, vWeight);
                pivotY = lerp(base, top ? 0 : h, vWeight);
                rotation = lerp(tilt, top ? Math.PI + sway : peekTilt, vWeight);
                localY = lerp(-standY, -(reveal + bob), vWeight);
                spriteFlip = lerp(flip, 1, vWeight);
                params.size = lerp(size, vSize, vWeight);
                params.edgeWeight = 0;
                if (top) {
                    params.pointerX *= 1 - 2 * vWeight;
                    params.pointerY *= 1 - 2 * vWeight;
                }
                const shadow = ctx.createLinearGradient(0, top ? 0 : h, 0, top ? 7 : h - 7);
                shadow.addColorStop(0, "rgba(18,22,36,0.16)");
                shadow.addColorStop(1, "rgba(18,22,36,0)");
                ctx.globalAlpha = vWeight;
                ctx.fillStyle = shadow;
                ctx.fillRect(w * .2, top ? 0 : h - 7, w * .6, 7);
                ctx.globalAlpha = 1;
            }

            ctx.save();
            ctx.translate(pivotX, pivotY);
            ctx.rotate(rotation);
            ctx.scale(spriteFlip, 1);
            ctx.translate(-params.size * .5, localY);
            const tail = character.tailSprite && loadImage(character.tailSprite).image;
            if (tail) {
                ctx.save();
                ctx.translate(params.size * .5, -localY);
                ctx.rotate(channel("tailLag"));
                ctx.translate(-params.size * .5, localY);
                drawDeformedSprite(ctx, tail, params);
                ctx.restore();
            }
            let sprite = this.currentSprite();
            const feedback = this.clickFeedback;
            if (feedback && !this.reducedMotion) {
                const feedbackImage = loadImage(`/static/pets/${characterId}/${feedback.pose}.webp`).image;
                if (feedbackImage && sprite !== feedbackImage) {
                    sprite = this.mixSprites(sprite, feedbackImage, Math.sin(Math.PI * smooth(feedback.elapsed / feedback.duration)));
                }
            }
            const blink = this.blinkAlpha();
            if (blink > 0 && character.hasBlink && character.blinkPose) {
                const blinkImage = spriteFor(characterId, character.blinkPose).image;
                if (blinkImage && sprite !== blinkImage) {
                    sprite = this.mixSprites(sprite, blinkImage, blink);
                }
            }
            drawDeformedSprite(ctx, sprite, params);
            ctx.restore();

            const layout = spriteLayout(params);
            const projectPoint = (px, py) => {
                const rawX = layout.left + layout.width * px / 100;
                const rawY = layout.top + layout.height * py / 100;
                const skewedX = rawX + layout.skewX * (rawY - (layout.top + layout.height));
                const lx = (skewedX - params.size * .5) * spriteFlip;
                const ly = rawY + localY;
                return {
                    x: pivotX + Math.cos(rotation) * lx - Math.sin(rotation) * ly,
                    y: pivotY + Math.sin(rotation) * lx + Math.cos(rotation) * ly,
                    angle: rotation,
                };
            };
            const mouthSpec = this.state.pose === "degraded" && character.degradedMouth ? character.degradedMouth : character.mouth;
            const mouth = projectPoint(mouthSpec.x, mouthSpec.y);
            this.drawEffects({ w, size, center, base, floor, time, mouth, character, projectPoint });
        }

        drawEffects({ w, size, center, base, floor, time, mouth, character, projectPoint }) {
            const { ctx } = this;
            const { pose, motion, runPhase } = this.state;
            const fade = this.transition
                ? computeTransitionBlend(this.transition.elapsed, TRANSITION_SECONDS, this.reducedMotion) : 1;
            const t = this.reducedMotion ? 0 : this.poseTime;
            const starY = base - size * (pose === "degraded" && character.degradedMouth ? .58 : .68);
            ctx.save();
            ctx.globalAlpha = fade;
            if (pose === "full") {
                drawFist(ctx, Math.min(w - size * .12, center + size * .33), starY + size * .18, size * .102, time);
                if (!this.reducedMotion) this.orbitStars(center, starY, size, time, "#FFF0A3", fade);
            } else if (pose === "degraded") {
                const tip = droolTip(mouth, size, time);
                if (!this.reducedMotion) this.drool = stepDroolPhysics(this.drool, this.effectDt ?? 0, { ...tip, floor, gravity: size * 2.9 });
                drawDrool(ctx, mouth, tip, floor, this.drool, size);
                if (!this.reducedMotion) {
                    const drift = (t % 3.6) / 3.6;
                    ctx.globalAlpha = fade * Math.sin(Math.PI * drift) * .82;
                    drawGhost(ctx, center + size * (.28 + .04 * Math.sin(3 * time)),
                        starY - size * (.12 + .14 * drift), size * .115);
                    this.orbitStars(mouth.x, starY - size * .10, size * .63, time, "#FFD872", fade);
                }
            } else if (pose === "codex_outline") {
                const nums = ["①", "②", "③"];
                for (let i = 0; i < 3; i++) {
                    const p = this.reducedMotion ? .5 : (t * .55 + i * .33) % 1;
                    ctx.globalAlpha = fade * Math.sin(Math.PI * p);
                    drawFloatingBadge(ctx, Math.min(w - 18, center + size * (.28 + (i % 2) * .08)),
                        starY + size * (.22 - p * .36), nums[i], "rgba(255,255,255,.88)", "#7A8FA8", "#1D2B44", size * .085);
                }
            } else if (pose === "codex_slacking") {
                const bob = this.reducedMotion ? 0 : Math.sin(time * 2.2) * size * .025;
                drawFloatingBadge(ctx, Math.min(w - size * .28, Math.max(size * .28, center + size * .14)),
                    starY - size * .16 + bob, "// 其余自行补充", "rgba(255,255,255,.90)", "#8FA3BD", "#31425B", size * .062);
            } else if (pose === "codex_praise") {
                if (!this.reducedMotion) this.orbitStars(center, starY, size, time, "#FFE892", fade);
                this.drawSymbols("codex_praise", center, starY, size, t, fade);
            } else if (pose === "gemini_levitate") {
                const palette = PRISM_COLORS;
                for (let i = 0; i < 4; i++) {
                    const angle = i * Math.PI / 2 + (this.reducedMotion ? 0 : time * 1.6);
                    const pulse = .82 + .18 * Math.sin(angle * 2 + time * 2);
                    ctx.globalAlpha = fade * pulse;
                    star(ctx, center + Math.cos(angle) * size * .44, starY + Math.sin(angle) * size * .26, size * .045 * pulse, palette[i]);
                }
            } else if (pose === "gemini_banana") {
                drawBananaBrush(ctx, Math.min(w - size * .14, center + size * .31), starY + size * .12, size, time, this.reducedMotion);
                if (!this.reducedMotion) this.orbitStars(center, starY - size * .04, size * .86, time, "#FFE47A", fade);
            } else if (pose === "gemini_vision") {
                const bx = Math.min(w - size * .14, center + size * .26);
                const by = starY + size * .06;
                const r = size * .11;
                ctx.strokeStyle = "#6AD6FF";
                ctx.lineWidth = Math.max(1.5, size * .011);
                ctx.lineCap = "round";
                for (const [sx, sy] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
                    ctx.beginPath();
                    ctx.moveTo(bx + sx * r, by + sy * r * .45);
                    ctx.lineTo(bx + sx * r, by + sy * r);
                    ctx.lineTo(bx + sx * r * .45, by + sy * r);
                    ctx.stroke();
                }
                star(ctx, bx, by, size * .038, "#FFE078");
            } else if (pose === "claude_clawd") {
                drawClawdMascot(ctx, Math.min(w - size * .16, center + size * .33), floor - size * .13, size, time, this.reducedMotion);
                this.drawSymbols("pat", center, starY, size, t, fade);
            } else if (pose === "claude_right") {
                const bob = this.reducedMotion ? 0 : Math.sin(time * 2.8) * size * .025;
                drawFloatingBadge(ctx, Math.min(w - size * .24, center + size * .22), starY - size * .08 + bob,
                    "✓ Right!", "rgba(255,250,242,.92)", "#E88B3D", "#8A4614", size * .068);
            } else if (pose === "claude_read") {
                this.drawSymbols("claude_read", center, starY, size, t, fade);
            } else if (motion === "coffee" || motion === "tea") {
                const tea = motion === "tea";
                const sip = Math.max(0, Math.sin(t * (tea ? 2.2 : 2.5)));
                const cupX = Math.min(w - size * .13, mouth.x + size * .23);
                const cupY = mouth.y + size * (.20 - .09 * sip);
                drawCup(ctx, cupX, cupY, size, t, tea, this.reducedMotion);
                if (tea) {
                    for (let i = 0; i < 3; i++) {
                        const phase = (t * .48 + i / 3) % 1;
                        ctx.globalAlpha = fade * Math.sin(Math.PI * phase);
                        ellipse(ctx, cupX + size * (.04 + .03 * Math.sin(phase * 7)),
                            cupY - size * (.20 - phase * .29), size * .012, size * .018, "#E9A7AE");
                    }
                } else {
                    drawFloatingBadge(ctx, cupX - size * .045, cupY + size * .15, "☕ 续命中",
                        "#F0F9F8", "#7D9EA8", "#34515B", size * .064);
                }
            } else if (motion === "ppt") {
                const x = Math.min(w - size * .19, center + size * .32);
                const y = starY + size * (.12 + .018 * Math.sin(t * 4.8));
                drawSlide(ctx, x, y, size);
                drawFloatingBadge(ctx, x, y + size * .143, "核心要点",
                    "#E7F2FF", "#738BCD", "#263865", size * .064);
            } else if (motion === "magic" || motion === "spin") {
                for (let i = 0; i < PRISM_COLORS.length; i++) {
                    const angle = i * Math.PI / 2 + t * (motion === "spin" ? 4.2 : 1.8);
                    const pulse = .75 + .25 * Math.cos(t * 5 + i);
                    ctx.globalAlpha = fade * pulse;
                    star(ctx, center + size * .40 * Math.cos(angle), starY + size * .24 * Math.sin(angle),
                        size * .043 * pulse, PRISM_COLORS[i]);
                }
            } else if (motion === "clawd_cheer") {
                drawClawdMascot(ctx, Math.min(w - size * .16, center + size * .32), starY + size * .025,
                    size, t * 1.6, this.reducedMotion);
                this.drawSymbols("pat", center, starY, size, t, fade);
            } else if (pose === "running" || pose === "thinking") {
                if (this.reducedMotion) star(ctx, center + size * .37, starY, size * .04, "#D3CBFF");
                else if (runPhase === "network") {
                    ctx.strokeStyle = "#77D7EB";
                    ctx.lineWidth = Math.max(1, size * .008);
                    for (let i = 0; i < 3; i++) {
                        const pulse = (t * .65 + i / 3) % 1;
                        const radius = size * (.19 + .31 * pulse);
                        ctx.globalAlpha = fade * .7 * Math.sin(Math.PI * pulse);
                        ctx.beginPath();
                        ctx.ellipse(center, starY + size * .09, radius, radius * .56, 0, -2.85 + t, -.29 + t);
                        ctx.stroke();
                    }
                } else {
                    this.orbitStars(center, starY, size, time, "#D3CBFF", fade);
                    if (runPhase === "case") {
                        const pulse = (1 + Math.sin(t * 4.2)) / 2;
                        ctx.globalAlpha = fade * (.22 + .45 * pulse);
                        star(ctx, center + size * .34, starY - size * .16, size * (.04 + .026 * pulse), "#B2EAFF");
                    }
                }
            } else if (pose === "yawn") {
                const pulse = .84 + .16 * Math.sin(time * 2.8);
                ellipse(ctx, mouth.x + size * .11, mouth.y - size * .08, size * .05 * pulse, size * .042 * pulse, "#E9E9FF9C");
                ctx.strokeStyle = "#BDB6E7";
                ctx.stroke();
            } else if (["pass", "hum", "pat", "error"].includes(pose)) {
                this.drawSymbols(pose, center, starY, size, t, fade);
                if (pose === "pat" && this.state.patCombo > 1 && !this.reducedMotion) {
                    this.drawSymbols("pat", center, starY - size * .13, size * .87, t + .6, fade);
                }
            }

            for (const { color, age, life, vx, vy, radius } of this.sparks) {
                if (age < 0) continue;
                const opacity = (1 - age / life) ** 2 * smooth(age / .075);
                ctx.globalAlpha = opacity;
                star(ctx, center + vx * age * size, starY + size * (.05 + vy * age + .18 * age ** 2),
                    size * radius * (1 + age / life), color);
            }
            for (const { x, vx, age } of this.dust) {
                ctx.globalAlpha = 1 - age / .42;
                ellipse(ctx, w * (x + vx * age), floor - age * 9, 2 + age * 13, 1.4 + age * 5, "#CCE0E5A8");
            }
            ctx.restore();
            this.effectDt = 0;
        }

        orbitStars(x, y, size, time, color, fade) {
            for (let i = 0; i < 4; i++) {
                const angle = i * Math.PI / 2 + time * 1.35;
                const pulse = .78 + .22 * Math.sin(angle * 2 + time * 2);
                this.ctx.globalAlpha = fade * pulse;
                star(this.ctx, x + Math.cos(angle) * size * .43, y + Math.sin(angle) * size * .23, size * .037 * pulse, color);
            }
        }

        drawSymbols(pose, x, y, size, time, fade) {
            const { ctx } = this;
            const symbols = {
                pass: ["♪", "♫"], hum: ["♫", "♪"], pat: ["♥", "✦"], error: ["!", "?"],
                codex_praise: ["✨", "🚀"], claude_read: ["✦", "♪"],
            };
            const colors = {
                pass: ["#427EBD", "#7660C4"], hum: ["#9174C7", "#5896B6"], pat: ["#D67E9F", "#C5904E"],
                error: ["#C94F65", "#9965BC"], codex_praise: ["#D69924", "#3E78C9"], claude_read: ["#D98838", "#C5945A"],
            };
            ctx.textAlign = "center";
            ctx.font = `600 ${Math.round(size * .12)}px system-ui`;
            for (let i = 0; i < (this.reducedMotion ? 1 : 2); i++) {
                const phase = this.reducedMotion ? .28 + .14 * i : (time * .56 + i * .34) % 1;
                ctx.globalAlpha = fade * Math.sin(Math.PI * phase);
                ctx.fillStyle = colors[pose][i];
                ctx.fillText(symbols[pose][i], x + size * (i ? .35 : -.34) + Math.sin(phase * 6) * size * .035,
                    y + size * (.14 - (pose === "error" ? Math.sin(phase * Math.PI) * .20 : phase * .34)));
            }
        }

        destroy() {
            this.latestToken++;
            this.setActive(false);
            this.canvas?.ownerDocument?.removeEventListener?.("visibilitychange", this.onVisibility);
            this.resizeObserver?.disconnect();
            this.motionPreference?.removeEventListener?.("change", this.onMotionPreference);
            root.removeEventListener?.("resize", this.onResize);
        }
    }

    const api = {
        PetCanvasAnimator, preloadCharacter, drawDeformedSprite, springStep, computeTransitionBlend, stepDroolPhysics, computeDoubleJumpArc,
        FRAME_MS, IDLE_FRAME_MS,
        BLINK_MIN_SECONDS, BLINK_MAX_SECONDS, BLINK_DURATION_SECONDS, CLICK_FEEDBACK_SECONDS, DROP_REBOUND_SECONDS, TAIL_LAG_SECONDS,
    };
    if (typeof window !== "undefined") window.SanityPetAnimator = api;
    if (typeof module !== "undefined") module.exports = api;
})();
