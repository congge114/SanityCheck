(() => {
    "use strict";

    const root = typeof window === "undefined" ? globalThis : window;
    const art = root.SanityPetArt ?? (typeof module !== "undefined" ? require("./pet-art.js") : null);
    const SIZE = 384;
    const STRIPS = 24;
    const FRAME_MS = 1000 / 60;
    const TRANSITION_SECONDS = .22;
    const JUMP_SECONDS = 2.6;
    const DROP_INTERVAL = .62;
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
        headLag: 0, pointerX: 0, pointerY: 0, auraAlpha: 0, shadowScale: 1,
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
        const progress = elapsed / duration;
        return reducedMotion ? smooth(progress) : smooth((progress - .30) / .45);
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

    function spriteFor(characterId, pose) {
        const resolved = art.resolveSpritePose ? art.resolveSpritePose(pose) : (pose === "walk" ? "idle" : pose);
        return loadImage(`/static/pets/${characterId}/${resolved}.webp`);
    }

    // Rows share vertical boundaries. Their horizontal transforms vary by region,
    // with the clinging hand/body constrained to the edge for every row.
    function meshRow(v, { size, scaleX, time, pointerX, pointerY, headLag, wave, edgeSide, edgeWeight = 0, lean, flying }) {
        const head = 1 - smooth(v / .54);
        const chest = Math.sin(Math.PI * clamp((v - .40) / .38, 0, 1));
        const hem = smooth((v - .64) / .36);
        const breath = Math.sin(time * 2.1);
        const loose = flying ? hem : hem * (1 - v) * 5;
        const width = size * scaleX * (1 + .012 * breath * wave * chest + lean * head);
        const shift = head * (3.5 * pointerX + headLag * 18) + Math.sin(time * 2.1 - v * 4.2) * loose * wave * 2.8;
        const lift = head * (pointerY * 1.8 + breath * wave * 1.3);
        const left = lerp((size - width) * .5 + shift, edgeSide === "left" ? 0 : size - width, edgeWeight);
        return { left, width, lift };
    }

    function drawDeformedSprite(ctx, img, params) {
        const step = SIZE / STRIPS;
        const height = params.size * params.scaleY;
        let previous = meshRow(0, params);
        for (let i = 0; i < STRIPS; i++) {
            const v = i / STRIPS;
            const next = meshRow((i + 1) / STRIPS, params);
            const y = v * height + previous.lift;
            const sourceHeight = i === STRIPS - 1 ? step : step + .6;
            ctx.drawImage(img, 0, i * step, SIZE, sourceHeight, (previous.left + next.left) * .5,
                y, (previous.width + next.width) * .5, (height / STRIPS + next.lift - previous.lift) * sourceHeight / step);
            previous = next;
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

    function drawDerpEyes(ctx, derpEyes, projectPoint, size, time, reducedMotion) {
        if (!derpEyes) return;
        const paintEye = (spec, baseDx, baseDy, phase) => {
            const center = projectPoint(spec.x, spec.y);
            const rx = size * spec.rx / 100;
            const ry = size * spec.ry / 100;
            const wobbleX = reducedMotion ? 0 : Math.sin(time * 2.1 + phase) * rx * .085;
            const wobbleY = reducedMotion ? 0 : Math.cos(time * 1.7 + phase * 1.4) * ry * .085;
            const px = rx * baseDx + wobbleX;
            const py = ry * baseDy + wobbleY;
            const irisR = Math.min(rx, ry) * .41;

            ctx.save();
            ctx.translate(center.x, center.y);
            ctx.rotate(center.angle + spec.tilt * Math.PI / 180);

            // Subtle skin-matched rim to cleanly cover underlying normal iris edges
            ellipse(ctx, 0, 0, rx * 1.07, ry * 1.07, derpEyes.skin || "#FDF3EE");

            // Soft shaded anime sclera mask
            ctx.beginPath();
            ctx.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
            ctx.save();
            ctx.clip();
            const sclera = ctx.createLinearGradient(0, -ry, 0, ry);
            sclera.addColorStop(0, "#E4DFF0");
            sclera.addColorStop(.32, "#FBFBFF");
            sclera.addColorStop(1, "#FFFFFF");
            ctx.fillStyle = sclera;
            ctx.fillRect(-rx - 2, -ry - 2, rx * 2 + 4, ry * 2 + 4);

            // Shrunken off-center unfocused iris (left up-left, right down-right)
            ellipse(ctx, px, py, irisR, irisR, spec.iris);
            ctx.lineWidth = Math.max(.9, size * .006);
            ctx.strokeStyle = spec.ring;
            ctx.stroke();
            ellipse(ctx, px, py, irisR * .44, irisR * .44, "#252233");
            // Blank tiny dead-fish specular speck
            ellipse(ctx, px - irisR * .28, py - irisR * .28, irisR * .21, irisR * .21, "#FFFFFF");
            ctx.restore();

            // Subtle lower rim & crisp upper anime eyelash curve
            ctx.beginPath();
            ctx.ellipse(0, 0, rx, ry, 0, .18 * Math.PI, .82 * Math.PI);
            ctx.strokeStyle = derpEyes.lash;
            ctx.globalAlpha = .38;
            ctx.lineWidth = Math.max(.7, size * .005);
            ctx.stroke();
            ctx.globalAlpha = 1;

            ctx.beginPath();
            ctx.moveTo(-rx * 1.05, -ry * .18);
            ctx.quadraticCurveTo(0, -ry * 1.24, rx * 1.05, -ry * .18);
            ctx.strokeStyle = derpEyes.lash;
            ctx.lineCap = "round";
            ctx.lineWidth = Math.max(1.5, size * .011);
            ctx.stroke();
            ctx.restore();
        };

        paintEye(derpEyes.left, -.46, -.45, 0);
        paintEye(derpEyes.right, .48, .45, 2.2);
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

    function droolTip(mouth, size, time) {
        return { x: mouth.x + Math.sin(time * 5) * size * .018, y: mouth.y + size * (.115 + Math.sin(time * 4) * .018) };
    }

    function drawDrool(ctx, mouth, tip, floor, physics, size) {
        const water = ctx.createLinearGradient(0, mouth.y, 0, tip.y);
        water.addColorStop(0, "#A7EDFC");
        water.addColorStop(.55, "#EEF9FF");
        water.addColorStop(1, "#5EBDDE");
        ellipse(ctx, mouth.x, mouth.y, size * .014, size * .008, "#765163B3");
        ctx.beginPath();
        ctx.moveTo(mouth.x - 1, mouth.y + 1);
        ctx.bezierCurveTo(mouth.x + 1, mouth.y + size * .05, tip.x - 4, tip.y - 3, tip.x - 1.5, tip.y + 1);
        ctx.bezierCurveTo(tip.x + 2, tip.y + 4, tip.x + 4, tip.y - 1, tip.x + 2, tip.y - 3);
        ctx.quadraticCurveTo(mouth.x + 1, tip.y - 7, mouth.x + 1.6, mouth.y);
        ctx.fillStyle = water;
        ctx.fill();
        const puddle = ctx.createLinearGradient(0, floor - 4, 0, floor + 4);
        puddle.addColorStop(0, "#E1FAFBE0");
        puddle.addColorStop(1, "#55ADDDAC");
        ellipse(ctx, mouth.x, floor + 1, size * .081, size * .021, puddle);

        for (const drop of physics.drops) {
            ellipse(ctx, drop.x, drop.y, size * .009, size * .017, "#7CD0F0");
            ellipse(ctx, drop.x - .4, drop.y - .6, .6, 1, "#EAF9FF");
        }
        for (const ripple of physics.ripples) {
            ctx.lineWidth = 1;
            for (let ring = 0; ring < 2; ring++) {
                const t = ripple.age / .72 - ring * .18;
                if (t < 0) continue;
                ellipse(ctx, ripple.x, ripple.y, 2 + t * size * .09, 1 + t * size * .022);
                ctx.strokeStyle = `rgba(219, 248, 255, ${Math.max(0, .9 * (1 - t))})`;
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
            this.getPointer = options.getPointer;
            this.pointer = { x: 0, y: 0 };
            this.dragVelocity = { x: 0, y: 0 };
            this.rig = Object.fromEntries(Object.entries(channelDefaults).map(([key, value]) => [key, { value, velocity: 0 }]));
            this.time = 0;
            this.poseTime = 0;
            this.blinkAt = Infinity;
            this.blinkDouble = false;
            this.transition = null;
            this.requested = {};
            this.latestToken = 0;
            this.dust = [];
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
            this.onFrame = (now) => {
                this.frame = null;
                // rAF follows the display. Cap production work at 60 fps on high-refresh panels.
                if (this.nextFrame == null || now >= this.nextFrame - 1) {
                    const elapsed = this.lastFrame == null ? FRAME_MS : now - this.lastFrame;
                    this.lastFrame = now;
                    const deadline = this.nextFrame ?? now;
                    this.nextFrame = deadline + FRAME_MS * Math.max(1, Math.floor((now + 1 - deadline) / FRAME_MS) + 1);
                    this.advance(elapsed / 1000);
                    this.draw();
                }
                if (!this.reducedMotion || this.transition) this.invalidate();
                else this.lastFrame = this.nextFrame = null;
            };

            this.setState({ characterId: options.characterId, pose: options.mood ?? "idle" });
            for (const id of Object.keys(art.PET_CHARACTERS)) preloadCharacter(id);
        }

        resetDrool() {
            this.drool = { drops: [], ripples: [], spawnIn: DROP_INTERVAL };
        }

        invalidate() {
            if (!this.active || !this.ctx || this.frame != null) return;
            this.frame = root.requestAnimationFrame(this.onFrame);
        }

        setActive(active) {
            if (Boolean(active) === this.active) return;
            this.active = Boolean(active);
            this.lastFrame = this.nextFrame = null;
            if (this.active) this.invalidate();
            else {
                if (this.frame != null) root.cancelAnimationFrame(this.frame);
                this.frame = null;
            }
        }

        setReducedMotion(alwaysStatic) {
            this.reducedMotion = Boolean(alwaysStatic);
            this.resetDrool();
            this.dust.length = 0;
            this.invalidate();
        }

        setPointer(x, y) { this.pointer = { x: normalize(x), y: normalize(y) }; }

        setDragVelocity(vx, vy) {
            this.dragVelocity = { x: clamp(vx || 0, -1800, 1800), y: clamp(vy || 0, -1800, 1800) };
        }

        setState(update) {
            if (!this.ctx) return;
            const next = { ...this.requested, ...update };
            if (!Object.hasOwn(art.PET_CHARACTERS, next.characterId)) next.characterId = "codex";
            const isKnownPose = next.pose === "walk" || art.PET_SPRITE_POSES.includes(next.pose)
                || Boolean(art.PET_SIGNATURE_ACTIONS && Object.hasOwn(art.PET_SIGNATURE_ACTIONS, next.pose));
            if (!isKnownPose) next.pose = "idle";
            next.motion = update.motion ?? (update.pose && update.pose !== this.requested.pose
                ? art.getPoseMotion(next.pose) : next.motion ?? art.getPoseMotion(next.pose));
            this.requested = next;
            if (Number.isFinite(update.dragVelX) || Number.isFinite(update.dragVelY)) {
                this.setDragVelocity(update.dragVelX ?? this.dragVelocity.x, update.dragVelY ?? this.dragVelocity.y);
            }
            const token = ++this.latestToken;
            const sprite = spriteFor(next.characterId, next.pose);
            if (sprite.image) this.commitState(next, sprite.image, update.restart);
            else sprite.ready.then((image) => {
                if (token === this.latestToken && image) this.commitState(next, image, update.restart);
            });
        }

        commitState(next, image, restart) {
            const previous = this.state;
            const changed = !previous || previous.pose !== next.pose || previous.characterId !== next.characterId ||
                previous.motion !== next.motion || restart;
            if (changed) {
                if (previous) {
                    const from = this.transition ? this.captureSprite() : this.image;
                    const fromAnchor = this.edgeAnchor();
                    this.transition = { from, fromState: previous, fromAnchor, elapsed: 0 };
                }
                this.poseTime = 0;
                this.blinkAt = this.time + 2.6 + Math.random() * 2.6;
                this.blinkDouble = Math.random() < .18;
                this.resetDrool();
                this.dust.length = 0;
            }
            this.state = next;
            this.image = image;
            this.invalidate();
        }

        mixSprites(from, to, blend) {
            if (from === to || blend === 1) return to;
            if (blend === 0) return from;
            if (!this.blendCanvas) {
                this.blendCanvas = this.canvas.ownerDocument.createElement("canvas");
                this.blendCanvas.width = this.blendCanvas.height = SIZE;
                this.blendCtx = this.blendCanvas.getContext("2d");
            }
            // Blend premultiplied colors once before deformation. Two source-over draws
            // would thin opaque areas at the midpoint and reveal the desktop through them.
            const ctx = this.blendCtx;
            ctx.clearRect(0, 0, SIZE, SIZE);
            ctx.globalAlpha = 1 - blend;
            ctx.drawImage(from, 0, 0);
            ctx.globalCompositeOperation = "lighter";
            ctx.globalAlpha = blend;
            ctx.drawImage(to, 0, 0);
            ctx.globalAlpha = 1;
            ctx.globalCompositeOperation = "source-over";
            return this.blendCanvas;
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

        advance(dt) {
            dt = clamp(dt, 0, .05);
            this.effectDt = dt;
            this.time += dt;
            const before = this.poseTime;
            this.poseTime += dt;
            if (this.transition) {
                this.transition.elapsed += dt;
                if (this.transition.elapsed >= TRANSITION_SECONDS) this.transition = null;
            }
            if (!this.state || this.reducedMotion) return;

            const { motion, pose, walkFacing, speaking } = this.state;
            const t = this.poseTime;
            let squashWidth = 0;
            const sampled = this.getPointer?.();
            const targets = {
                ...channelDefaults,
                pointerX: normalize(sampled?.x ?? this.pointer.x),
                pointerY: normalize(sampled?.y ?? this.pointer.y),
                auraAlpha: pose === "full" ? .85 : ["running", "thinking"].includes(pose) ? .4 : .08,
            };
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

            if (this.transition) {
                const progress = this.transition.elapsed / TRANSITION_SECONDS;
                const crouch = Math.sin(Math.PI * smooth(progress / .53));
                const rebound = Math.sin(Math.PI * smooth((progress - .23) / .77));
                if (pose === "full" || pose === "chat" || pose === "pat") {
                    const proud = pose === "full";
                    targets.scaleY -= (proud ? .12 : .08) * crouch;
                    squashWidth = (proud ? .10 : .08) * crouch;
                    targets.offsetY -= (proud ? .08 : .038) * rebound;
                } else if (pose === "degraded") {
                    targets.scaleY -= .14 * rebound;
                    squashWidth = .12 * rebound;
                    targets.offsetY += .045 * rebound;
                }
                const previousEdge = this.transition.fromState.edgeSide;
                if (previousEdge && !this.state.edgeSide) {
                    targets.offsetX += (previousEdge === "left" ? 1 : -1) * .11 * rebound;
                    targets.offsetY -= .07 * rebound;
                } else if (this.state.edgeSide && !previousEdge) {
                    targets.offsetX += (this.state.edgeSide === "left" ? 1 : -1) * .08 * (1 - smooth(progress));
                }
            }

            targets.scaleY += speaking ? .016 * Math.sin(t * 15) : .006 * Math.sin(this.time * 2.1);
            targets.scaleX = 1 / Math.sqrt(targets.scaleY);
            if (squashWidth > 0) targets.scaleX = Math.max(1 + squashWidth, targets.scaleX);
            targets.headLag = this.rig.tilt.value * -.85;
            targets.shadowScale = clamp(1 + 2.3 * targets.offsetY, .48, 1.15);
            for (const key of Object.keys(channelDefaults)) {
                const lag = ["headLag", "tilt", "pointerX", "pointerY"].includes(key);
                const stiffness = key === "offsetY" && motion === "jump-twice" ? 1700 : lag ? 175 : 760;
                this.rig[key] = springStep(this.rig[key], targets[key], stiffness, Math.sqrt(stiffness) * (lag ? 1.55 : 2), dt);
            }
            for (const puff of this.dust) puff.age += dt;
            this.dust = this.dust.filter(({ age }) => age < .42);
        }

        spawnDust(x) {
            for (let i = -1; i <= 1; i++) this.dust.push({ x: x + i * .025, vx: i * .12, age: 0 });
        }

        blinkAlpha() {
            if (this.reducedMotion || this.transition || this.state.pose !== "idle" || this.time < this.blinkAt ||
                !art.PET_CHARACTERS[this.state.characterId].hasBlink) return 0;
            let phase = this.time - this.blinkAt;
            if (this.blinkDouble && phase >= .25) phase -= .25;
            if (phase >= .145) {
                if (!this.blinkDouble || this.time - this.blinkAt >= .395) {
                    this.blinkAt = this.time + 2.6 + Math.random() * 2.6;
                    this.blinkDouble = Math.random() < .18;
                }
                return 0;
            }
            if (phase < .035) return smooth(phase / .035);
            return phase < .100 ? 1 : 1 - smooth((phase - .100) / .045);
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

            const anchor = this.edgeAnchor();
            const edgeSide = anchor < 0 ? "left" : "right";
            const edgeWeight = Math.abs(anchor);
            const size = Math.min(w, h * lerp(.81, .93, edgeWeight));
            const time = this.reducedMotion ? 0 : this.time;
            const channel = (key) => this.reducedMotion ? channelDefaults[key] : this.rig[key].value;
            const scaleX = channel("scaleX"), scaleY = channel("scaleY");
            const floor = h * .94;
            const edgeCenter = edgeSide === "left" ? size * .5 : w - size * .5;
            const center = lerp(w * .5 + channel("offsetX") * w, edgeCenter, edgeWeight);
            const base = floor + channel("offsetY") * h;
            const standY = size * scaleY * (372 / SIZE);
            const tilt = channel("tilt") * (1 - edgeWeight);
            const flip = lerp(channel("flipX"), 1, edgeWeight);
            const params = {
                size, scaleX, scaleY, time, pointerX: channel("pointerX"), pointerY: channel("pointerY"),
                headLag: channel("headLag"), edgeSide, edgeWeight, wave: this.reducedMotion ? 0 : 1,
                lean: !this.reducedMotion && this.state.motion === "peek" ? .05 + Math.sin(time * 2.3) * .025 : 0,
                flying: ["float", "jump-twice", "levitate"].includes(this.state.motion),
            };

            const aura = channel("auraAlpha");
            if (edgeWeight < 1 && aura > .01) {
                const halo = ctx.createRadialGradient(center, base - size * .52, 4, center, base - size * .52, size * .55);
                halo.addColorStop(0, this.state.pose === "full" ? "#FFD76FBA" : "#ABAEF47A");
                halo.addColorStop(1, "#D6D8F700");
                ctx.globalAlpha = aura * (1 - edgeWeight);
                ctx.fillStyle = halo;
                ctx.fillRect(0, 0, w, h);
                ctx.globalAlpha = 1;
            }
            ctx.globalAlpha = 1 - edgeWeight;
            ellipse(ctx, center, floor, size * .27 * channel("shadowScale"), size * .027, "#14162336");
            ctx.globalAlpha = 1;

            // Keep edge poses pinned even while the rest of the rig is still settling.
            ctx.save();
            ctx.translate(center, base);
            ctx.rotate(tilt);
            ctx.scale(flip, 1);
            ctx.translate(-size * .5, -standY);
            drawDeformedSprite(ctx, this.currentSprite(), params);
            const blink = this.blinkAlpha();
            const blinkImage = blink && spriteFor(this.state.characterId, "blink").image;
            if (blinkImage) {
                ctx.globalAlpha = blink;
                drawDeformedSprite(ctx, blinkImage, params);
            }
            ctx.restore();

            const character = art.PET_CHARACTERS[this.state.characterId];
            const projectPoint = (px, py) => {
                const row = meshRow(py / 100, params);
                const lx = (row.left + row.width * px / 100 - size * .5) * flip;
                const ly = (py / 100) * size * scaleY + row.lift - standY;
                return {
                    x: center + Math.cos(tilt) * lx - Math.sin(tilt) * ly,
                    y: base + Math.sin(tilt) * lx + Math.cos(tilt) * ly,
                    angle: tilt,
                };
            };
            const mouth = projectPoint(character.mouth.x, character.mouth.y);
            this.drawEffects({ w, size, center, base, floor, time, mouth, character, projectPoint });
        }

        drawEffects({ w, size, center, base, floor, time, mouth, character, projectPoint }) {
            const { ctx } = this;
            const { pose } = this.state;
            const fade = this.transition
                ? computeTransitionBlend(this.transition.elapsed, TRANSITION_SECONDS, this.reducedMotion) : 1;
            const t = this.reducedMotion ? 0 : this.poseTime;
            const starY = base - size * .68;
            ctx.save();
            ctx.globalAlpha = fade;
            if (pose === "full") {
                drawFist(ctx, Math.min(w - size * .12, center + size * .33), starY + size * .18, size * .102, time);
                if (!this.reducedMotion) this.orbitStars(center, starY, size, time, "#FFF0A3", fade);
            } else if (pose === "degraded") {
                drawDerpEyes(ctx, character.derpEyes, projectPoint, size, time, this.reducedMotion);
                const tip = droolTip(mouth, size, time);
                if (!this.reducedMotion) this.drool = stepDroolPhysics(this.drool, this.effectDt ?? 0, { ...tip, floor, gravity: size * 2.9 });
                drawDrool(ctx, mouth, tip, floor, this.drool, size);
                if (!this.reducedMotion) {
                    const drift = (t % 3.6) / 3.6;
                    ctx.globalAlpha = fade * Math.sin(Math.PI * drift);
                    drawGhost(ctx, center + size * (.28 + .04 * Math.sin(3 * time)),
                        starY - size * (.12 + .14 * drift), size * .13);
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
                const palette = ["#D680FF", "#6AD6FF", "#FFE078", "#FF92C2"];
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
            } else if (pose === "running" || pose === "thinking") {
                if (this.reducedMotion) star(ctx, center + size * .37, starY, size * .04, "#D3CBFF");
                else this.orbitStars(center, starY, size, time, "#D3CBFF", fade);
            } else if (pose === "yawn") {
                const pulse = .84 + .16 * Math.sin(time * 2.8);
                ellipse(ctx, mouth.x + size * .11, mouth.y - size * .08, size * .05 * pulse, size * .042 * pulse, "#E9E9FF9C");
                ctx.strokeStyle = "#BDB6E7";
                ctx.stroke();
            } else if (["pass", "hum", "pat", "error"].includes(pose)) {
                this.drawSymbols(pose, center, starY, size, t, fade);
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
            this.resizeObserver?.disconnect();
            this.motionPreference?.removeEventListener?.("change", this.onMotionPreference);
            root.removeEventListener?.("resize", this.onResize);
        }
    }

    const api = { PetCanvasAnimator, preloadCharacter, drawDeformedSprite, springStep, computeTransitionBlend, stepDroolPhysics, computeDoubleJumpArc };
    if (typeof window !== "undefined") window.SanityPetAnimator = api;
    if (typeof module !== "undefined") module.exports = api;
})();
