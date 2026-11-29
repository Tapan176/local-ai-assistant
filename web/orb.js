// The assistant's "core": a living 3D sphere of particles with orbiting rings, drawn on a plain 2D canvas (no 3D library, nothing
// fetched). It shows what the assistant is doing: idle (slow breathing), listening (waves), thinking (fast spin), speaking (pulses).
// It rests when it is off screen, the tab is hidden, or the user prefers reduced motion (then it draws one still frame).
(function () {
    'use strict';
    const COUNT = 340;
    const STATES = {
        idle: { spin: 0.18, wave: 0.035, speed: 1.0, pulse: 0.018, glow: 0.55 },
        listening: { spin: 0.35, wave: 0.14, speed: 3.2, pulse: 0.05, glow: 0.95 },
        thinking: { spin: 1.5, wave: 0.07, speed: 4.5, pulse: 0.03, glow: 0.8 },
        speaking: { spin: 0.45, wave: 0.11, speed: 5.5, pulse: 0.085, glow: 1.0 },
    };

    // evenly spread points on a sphere (Fibonacci), and the short links between neighbours that make it look wired
    const points = [];
    for (let i = 0; i < COUNT; i++) {
        const y = 1 - (i / (COUNT - 1)) * 2, r = Math.sqrt(1 - y * y), a = i * Math.PI * (3 - Math.sqrt(5));
        points.push({ x: Math.cos(a) * r, y, z: Math.sin(a) * r, k: (i * 7919) % 97 / 97 });
    }
    const links = [];
    for (let i = 0; i < COUNT && links.length < 380; i++) {
        for (let j = i + 1; j < COUNT && links.length < 380; j++) {
            const dx = points[i].x - points[j].x, dy = points[i].y - points[j].y, dz = points[i].z - points[j].z;
            if (dx * dx + dy * dy + dz * dz < 0.05 && (i + j) % 3 === 0) links.push([i, j]);
        }
    }
    const rings = [
        { tilt: 1.15, roll: 0.35, r: 1.34, speed: 0.55 },
        { tilt: -0.9, roll: -0.7, r: 1.52, speed: -0.4 },
        { tilt: 0.25, roll: 1.35, r: 1.18, speed: 0.8 },
    ];

    let canvas = null, ctx = null, raf = 0, last = 0, angle = 0, clock = 0, size = 0, visible = true, colors = null, colorsAt = 0;
    let override = null;                                  // set by the wake word / microphone; wins over the app's own state
    let current = Object.assign({}, STATES.idle);
    const reduced = () => Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

    function stateName() {
        if (override && STATES[override]) return override;
        const app = document.getElementById('app'), mic = document.getElementById('voice-toggle');
        if (mic && mic.classList.contains('active')) return 'listening';
        const s = app && app.dataset.orb;
        return STATES[s] ? s : 'idle';
    }
    function readColors(now) {
        if (colors && now - colorsAt < 800) return colors;
        const css = getComputedStyle(document.documentElement);
        const pick = (name, fallback) => (css.getPropertyValue(name) || '').trim() || fallback;
        const rgb = pick('--accent-rgb', '143, 152, 255');
        colors = { a: pick('--accent', '#8f98ff'), b: pick('--accent-2', '#5fd8c8'), rgb, dark: isDark(pick('--bg', '#0c0f15')) };
        colorsAt = now;
        return colors;
    }
    function isDark(hex) {
        const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
        if (!m) return true;
        const n = parseInt(m[1], 16);
        return ((n >> 16) * 299 + ((n >> 8) & 255) * 587 + (n & 255) * 114) / 1000 < 128;
    }

    function resize() {
        const css = canvas.clientWidth || 200, dpr = Math.min(window.devicePixelRatio || 1, 2);
        const px = Math.round(css * dpr);
        if (px !== size) { size = px; canvas.width = px; canvas.height = px; }
    }
    // rotate around y then tilt around x, then a gentle perspective
    function project(x, y, z, cy, sy, cx, sx, R, mid) {
        const x1 = x * cy + z * sy, z1 = -x * sy + z * cy;
        const y2 = y * cx - z1 * sx, z2 = y * sx + z1 * cx;
        const f = 3.2 / (3.2 - z2);
        return { x: mid + x1 * R * f, y: mid + y2 * R * f, z: z2 };
    }

    function draw(now) {
        resize();
        const c = readColors(now), mid = size / 2, R = size * 0.262;                  // small enough that the widest ring never touches the edge
        const cy = Math.cos(angle), sy = Math.sin(angle), cx = Math.cos(0.42), sx = Math.sin(0.42);
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.globalCompositeOperation = 'source-over';
        ctx.clearRect(0, 0, size, size);
        const breathe = 1 + Math.sin(clock * current.speed) * current.pulse;
        const halo = ctx.createRadialGradient(mid, mid, R * 0.1, mid, mid, R * 1.75);
        halo.addColorStop(0, `rgba(${c.rgb}, ${0.30 * current.glow})`);
        halo.addColorStop(0.55, `rgba(${c.rgb}, ${0.09 * current.glow})`);
        halo.addColorStop(1, `rgba(${c.rgb}, 0)`);
        ctx.fillStyle = halo; ctx.fillRect(0, 0, size, size);
        ctx.globalCompositeOperation = c.dark ? 'lighter' : 'source-over';

        const moved = points.map((p) => {
            const swell = breathe * (1 + Math.sin(clock * current.speed + p.y * 7 + p.x * 4 + p.k * 6) * current.wave);
            return project(p.x * swell, p.y * swell, p.z * swell, cy, sy, cx, sx, R, mid);
        });
        ctx.lineWidth = Math.max(1, size / 420);
        ctx.strokeStyle = `rgba(${c.rgb}, ${c.dark ? 0.2 : 0.28})`;
        ctx.beginPath();
        links.forEach(([i, j]) => { if (moved[i].z > -0.35) { ctx.moveTo(moved[i].x, moved[i].y); ctx.lineTo(moved[j].x, moved[j].y); } });
        ctx.stroke();
        moved.forEach((m, i) => {
            const depth = (m.z + 1.2) / 2.4;
            ctx.globalAlpha = Math.min(1, 0.18 + depth * 0.85);
            ctx.fillStyle = points[i].y + points[i].k > 0.55 ? c.b : c.a;
            const r = Math.max(0.8, (size / 300) * (0.45 + depth * 1.15));
            ctx.beginPath(); ctx.arc(m.x, m.y, r, 0, Math.PI * 2); ctx.fill();
        });
        // orbiting rings, each with a spark running along it
        rings.forEach((ring, n) => {
            const ct = Math.cos(ring.tilt), st = Math.sin(ring.tilt), cr = Math.cos(ring.roll), sr = Math.sin(ring.roll);
            const at = (a) => {
                const x = Math.cos(a) * ring.r, y0 = Math.sin(a) * ring.r;
                const y = y0 * ct, z = y0 * st;
                return project((x * cr - y * sr) * breathe, (x * sr + y * cr) * breathe, z * breathe, cy, sy, cx, sx, R, mid);
            };
            ctx.globalAlpha = 0.34;
            ctx.strokeStyle = n % 2 ? c.b : c.a;
            ctx.beginPath();
            for (let s = 0; s <= 72; s++) { const p = at((s / 72) * Math.PI * 2); if (s) ctx.lineTo(p.x, p.y); else ctx.moveTo(p.x, p.y); }
            ctx.stroke();
            const spark = at(clock * ring.speed * (1 + current.spin) + n * 2.1);
            ctx.globalAlpha = 0.95; ctx.fillStyle = n % 2 ? c.b : c.a;
            ctx.beginPath(); ctx.arc(spark.x, spark.y, Math.max(2, size / 110), 0, Math.PI * 2); ctx.fill();
        });
        ctx.globalAlpha = 1;
    }

    function frame(now) {
        raf = requestAnimationFrame(frame);
        const dt = Math.min(0.1, (now - last) / 1000);
        if (dt < 0.032) return;                           // about 30 frames a second is plenty
        last = now;
        const target = STATES[stateName()];
        Object.keys(target).forEach((k) => { current[k] += (target[k] - current[k]) * Math.min(1, dt * 5); });       // ease between states
        clock += dt; angle += dt * current.spin;
        if (canvas.dataset.state !== stateName()) canvas.dataset.state = stateName();
        draw(now);
    }
    function running() { return raf !== 0; }
    function stop() { if (raf) cancelAnimationFrame(raf); raf = 0; }
    function start() {
        if (!ctx || raf || document.hidden || !visible) return;
        if (reduced()) { current = Object.assign({}, STATES[stateName()]); draw(performance.now()); return; }
        last = performance.now(); raf = requestAnimationFrame(frame);
    }

    function init(el) {
        const node = el || document.getElementById('core-canvas');
        if (!node || !node.getContext) return false;
        let g = null;
        try { g = node.getContext('2d'); } catch (e) { g = null; }
        if (!g) return false;                             // the static logo underneath stays visible
        canvas = node; ctx = g;
        const holder = canvas.parentElement; if (holder) holder.classList.add('live');
        if (window.IntersectionObserver) new IntersectionObserver((entries) => { visible = entries.some((e) => e.isIntersecting); if (visible) start(); else stop(); }).observe(canvas);
        document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); else start(); });
        start();
        return true;
    }

    window.TapanOrb = {
        init,
        set(state) { override = state; if (ctx && reduced()) start(); },
        running,
        _state: stateName,
    };
}());
