// The world runs only while somebody watches, and a hidden tab does not count.
const socket = io({ autoConnect: !document.hidden });
const canvas = document.getElementById('simulationCanvas');
const ctx = canvas.getContext('2d');

const MAP_SIZE = 1000;
const DEFAULT_VISION_HALF_CONE = Math.PI / 4;
const CREATURE_SIZE = 5;

// Mirror server's river curve.
const RIVER_AMPLITUDE = 90;
const RIVER_FREQUENCY = 0.008;
const RIVER_BASE_Y = 500;
const RIVER_HALF_WIDTH = 45;

function riverCenterY(x) {
    return RIVER_BASE_Y + RIVER_AMPLITUDE * Math.sin(x * RIVER_FREQUENCY);
}

let state = { creatures: [], food: [], simulationTime: 0 };
let lastLogTime = -1;
let extinctionStartedAt = null;
let animationFrame = null;
let receivedAt = 0;
let interpolationMs = 100;
let motionFrom = new Map();
const landscape = document.createElement('canvas');
let restartPending = false;
let restartCountdown = null;
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const DESERT_TRANSITION_MS = 24000;


function resizeCanvas() {
    const narrow = window.innerWidth <= 1180;
    const reservedW = narrow ? (window.innerWidth <= 640 ? 24 : 304) : 824;
    const size = Math.floor(Math.max(180, Math.min(
        window.innerWidth - reservedW, window.innerHeight - 100, MAP_SIZE
    )));
    canvas.width = size;
    canvas.height = size;
    ctx.setTransform(size / MAP_SIZE, 0, 0, size / MAP_SIZE, 0, 0);
    landscape.width = size;
    landscape.height = size;
    const background = landscape.getContext('2d');
    background.setTransform(size / MAP_SIZE, 0, 0, size / MAP_SIZE, 0, 0);
    background.fillStyle = '#f3eee0';
    background.fillRect(0, 0, MAP_SIZE, MAP_SIZE);
    drawRiver(0, background);
}

function mixColor(start, end, amount) {
    return `rgb(${start.map((v, i) => Math.round(v + (end[i] - v) * amount)).join(',')})`;
}

function drawRiver(dryness = 0, target = ctx) {
    const step = 4;
    const width = RIVER_HALF_WIDTH * (1 - dryness) ** 1.4;
    // The dry channel remains as a faint scar in the sand.
    target.strokeStyle = `rgba(161, 118, 61, ${0.22 * dryness})`;
    target.lineWidth = RIVER_HALF_WIDTH * 1.7;
    target.beginPath();
    for (let x = 0; x <= MAP_SIZE; x += step) {
        if (x === 0) target.moveTo(x, riverCenterY(x));
        else target.lineTo(x, riverCenterY(x));
    }
    target.stroke();
    if (width < 0.1) return;
    target.fillStyle = mixColor([126, 200, 232], [205, 182, 127], dryness);
    target.beginPath();
    for (let x = 0; x <= MAP_SIZE; x += step) {
        const y = riverCenterY(x) - width;
        if (x === 0) target.moveTo(x, y); else target.lineTo(x, y);
    }
    for (let x = MAP_SIZE; x >= 0; x -= step) {
        target.lineTo(x, riverCenterY(x) + width);
    }
    target.closePath();
    target.fill();
}

function renderPose(c, timestamp) {
    const from = motionFrom.get(c.id);
    if (!from || reducedMotion.matches || state.extinct) return c;
    const amount = Math.max(0, Math.min(1, (timestamp - receivedAt) / interpolationMs));
    const direction = c.direction || 0;
    const fromDirection = from.direction || 0;
    const turn = Math.atan2(Math.sin(direction - fromDirection), Math.cos(direction - fromDirection));
    return {
        x: from.x + (c.x - from.x) * amount,
        y: from.y + (c.y - from.y) * amount,
        direction: fromDirection + turn * amount,
    };
}

function drawDesert(dryness, seconds) {
    if (dryness <= 0) return;
    ctx.save();
    ctx.globalAlpha = dryness;
    // Quiet contours and wind trails keep the old map recognizable.
    for (let i = 0; i < 12; i++) {
        const y = 45 + i * 86;
        ctx.strokeStyle = i % 2 ? '#e6c78c' : '#caa268';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.bezierCurveTo(280, y - 45, 640, y + 60, MAP_SIZE, y - 10);
        ctx.stroke();
    }
    for (let i = 0; i < 6; i++) {
        const radius = 18 + (i % 3) * 7;
        const speed = 26 + i * 7;
        const x = ((seconds * speed + i * 207) % (MAP_SIZE + 180)) - 90;
        const baseline = 120 + i * 145;
        const bounce = Math.abs(Math.sin(seconds * 2 + i)) * 7;
        const y = baseline - bounce;
        ctx.fillStyle = '#74532b20';
        ctx.beginPath();
        ctx.ellipse(x + 4, baseline + radius * 0.75, radius * 1.05, radius * 0.25, 0, 0, Math.PI * 2);
        ctx.fill();
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(seconds * speed / radius);
        ctx.strokeStyle = '#826038';
        ctx.lineWidth = 1.3;
        // Interwoven, irregular twigs form a round tumbleweed.
        for (let ring = 0; ring < 4; ring++) {
            ctx.beginPath();
            for (let point = 0; point <= 36; point++) {
                const angle = point * Math.PI / 18;
                const r = radius * (0.52 + ring * 0.13 + 0.08 * Math.sin(angle * 7 + i + ring));
                const px = Math.cos(angle) * r;
                const py = Math.sin(angle) * r * (0.72 + ring * 0.07);
                if (point === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
            }
            ctx.stroke();
        }
        for (let twig = 0; twig < 11; twig++) {
            const a = twig * 2.399;
            const tx = Math.cos(a) * radius;
            const ty = Math.sin(a) * radius;
            ctx.beginPath();
            ctx.moveTo(-tx * 0.65, -ty * 0.65);
            ctx.lineTo(tx, ty);
            ctx.moveTo(tx * 0.5, ty * 0.5);
            ctx.lineTo(tx * 0.6 + Math.cos(a + 1) * radius * 0.35, ty * 0.6 + Math.sin(a + 1) * radius * 0.35);
            ctx.stroke();
        }
        ctx.restore();
    }
    ctx.restore();
}

function speciesColor(c) {
    if (c.species === 'croc') return c.isOld ? '#0d3d12' : '#2e7d32';
    if (c.species === 'carn') return c.isOld ? '#8b0000' : '#d32f2f';
    // herbivore: light brown / dark brown
    return c.isOld ? '#5d4037' : '#a1887f';
}

function draw(timestamp = performance.now()) {
    const elapsed = extinctionStartedAt === null ? 0 : Math.max(0, timestamp - extinctionStartedAt);
    const progress = state.extinct ? (reducedMotion.matches ? 1 : Math.min(1, elapsed / DESERT_TRANSITION_MS)) : 0;
    const dryness = progress * progress * (3 - 2 * progress);
    if (!state.extinct) {
        ctx.drawImage(landscape, 0, 0, MAP_SIZE, MAP_SIZE);
    } else {
        ctx.fillStyle = mixColor([243, 238, 224], [225, 192, 132], dryness);
        ctx.fillRect(0, 0, MAP_SIZE, MAP_SIZE);
        drawRiver(dryness);
    }

    ctx.strokeStyle = '#333';
    ctx.lineWidth = 2;
    ctx.strokeRect(0, 0, MAP_SIZE, MAP_SIZE);

    // Food (grass) — green
    ctx.save();
    ctx.globalAlpha = 1 - dryness;
    ctx.fillStyle = mixColor([76, 175, 80], [174, 139, 71], dryness);
    ctx.beginPath();
    for (const f of state.food) {
        ctx.moveTo(f.x + 3, f.y);
        ctx.arc(f.x, f.y, 3, 0, Math.PI * 2);
    }
    ctx.fill();

    ctx.restore();
    drawDesert(dryness, reducedMotion.matches ? 0 : elapsed / 1000);

    for (const c of state.creatures) {
        const pose = renderPose(c, timestamp);
        if (c.vision > 0) {
            const half = c.visionAngle || DEFAULT_VISION_HALF_CONE;
            ctx.fillStyle = 'rgba(120, 120, 120, 0.1)';
            ctx.beginPath();
            ctx.moveTo(pose.x, pose.y);
            const d = pose.direction || 0;
            ctx.arc(pose.x, pose.y, c.vision, d - half, d + half);
            ctx.closePath();
            ctx.fill();
        }

        ctx.fillStyle = speciesColor(c);
        const radius = c.isAdult ? CREATURE_SIZE : CREATURE_SIZE * 0.7;
        ctx.beginPath();
        ctx.arc(pose.x, pose.y, radius, 0, Math.PI * 2);
        ctx.fill();
    }
}

function updateStats() {
    const creatures = state.creatures;
    const herb = creatures.filter(c => c.species === 'herb').length;
    const carn = creatures.filter(c => c.species === 'carn').length;
    const croc = creatures.filter(c => c.species === 'croc').length;
    const withVision = creatures.filter(c => c.vision > 0);
    const avgVision = withVision.length
        ? withVision.reduce((a, c) => a + c.vision, 0) / withVision.length
        : 0;
    const avgSpeed = creatures.length
        ? creatures.reduce((a, c) => a + c.speed, 0) / creatures.length
        : 0;

    document.getElementById('stat-time').textContent = Math.floor(state.simulationTime || 0) + 's';
    document.getElementById('stat-herbivores').textContent = herb;
    document.getElementById('stat-carnivores').textContent = carn;
    document.getElementById('stat-crocodiles').textContent = croc;
    document.getElementById('stat-food').textContent = state.food.length;
    document.getElementById('stat-vision').textContent = avgVision.toFixed(1);
    document.getElementById('stat-speed').textContent = avgSpeed.toFixed(2);
}

const MAX_LOG_ENTRIES = 150;
const logList = () => document.getElementById('log-list');
const herbListBody = () => document.getElementById('herb-list-body');
const carnListBody = () => document.getElementById('carn-list-body');
const crocListBody = () => document.getElementById('croc-list-body');

const LIST_RENDER_INTERVAL_MS = 500;
let lastListRender = 0;
const listRows = { herb: new Map(), carn: new Map(), croc: new Map() };

function creatureRowHTML(c) {
    const color = speciesColor(c);
    const dotClass = c.isAdult ? 'adult' : 'child';
    let visCell;
    if (c.vision > 0) {
        const angleDeg = Math.round((c.visionAngle || DEFAULT_VISION_HALF_CONE) * 2 * 180 / Math.PI);
        visCell = `${c.vision.toFixed(1)} / ${angleDeg}°`;
    } else {
        visCell = '<span class="vis-dim">—</span>';
    }
    return `<td class="col-id">${c.id ?? ''}</td>`
        + `<td class="col-species"><span class="creature-dot ${dotClass}" style="background:${color}"></span></td>`
        + `<td>${c.speed.toFixed(2)}</td>`
        + `<td>${visCell}</td>`;
}

function renderCreatureList() {
    const herb = herbListBody();
    const carn = carnListBody();
    const croc = crocListBody();
    if (!herb || !carn || !croc) return;
    const sorted = state.creatures.slice().sort((a, b) => (a.id || 0) - (b.id || 0));
    const buckets = { herb: [], carn: [], croc: [] };
    for (const c of sorted) {
        buckets[c.species === 'carn' ? 'carn' : c.species === 'croc' ? 'croc' : 'herb'].push(c);
    }
    for (const [species, body] of Object.entries({ herb, carn, croc })) {
        const cache = listRows[species];
        const living = new Set(buckets[species].map(c => c.id));
        for (const [id, entry] of cache) {
            if (!living.has(id)) { body.removeChild(entry.row); cache.delete(id); }
        }
        buckets[species].forEach((c, index) => {
            let entry = cache.get(c.id);
            if (!entry) {
                entry = { row: document.createElement('tr'), html: null };
                cache.set(c.id, entry);
            }
            const html = creatureRowHTML(c);
            if (entry.html !== html) { entry.row.innerHTML = html; entry.html = html; }
            if (body.children[index] !== entry.row) body.insertBefore(entry.row, body.children[index] || null);
        });
    }
}

function appendLogs(events) {
    const list = logList();
    if (!list || !events.length) return;
    const scroller = list.closest('.log-scroll');

    // Newest at top: reverse batch order so the most recent event ends
    // up at index 0 after insertion at the front of the table.
    const frag = document.createDocumentFragment();
    for (let i = events.length - 1; i >= 0; i--) {
        const e = events[i];
        if (e.type !== 'stat' || e.t <= lastLogTime) continue;
        const tr = document.createElement('tr');
        tr.className = 'log-stat';
        const ts = Math.floor(e.t).toString() + 's';
        if (e.empty) {
            tr.innerHTML = `<td>${ts}</td><td colspan="5"><em>žádní tvorové</em></td>`;
        } else {
            const visStats = e.visionCount > 0
                ? `${e.visionDist.toFixed(1)} / ${Math.round(e.visionAngleDeg)}°`
                : '—';
            tr.innerHTML = `<td>${ts}</td><td>${e.herb}</td><td>${e.carn}</td><td>${e.croc ?? 0}</td>`
                + `<td>${e.visionCount}</td><td>${visStats}</td>`;
        }
        frag.appendChild(tr);
    }

    const heightBefore = scroller ? scroller.scrollHeight : 0;
    const wasScrolled = scroller ? scroller.scrollTop > 4 : false;

    list.insertBefore(frag, list.firstChild);
    for (const e of events) {
        if (e.type === 'stat') lastLogTime = Math.max(lastLogTime, e.t);
    }
    while (list.children.length > MAX_LOG_ENTRIES) {
        list.removeChild(list.lastChild);
    }

    // If user had scrolled away from the top to read history, keep their
    // viewport anchored to the same row instead of letting new entries
    // shove the visible content down.
    if (scroller && wasScrolled) {
        const delta = scroller.scrollHeight - heightBefore;
        if (delta > 0) scroller.scrollTop += delta;
    }
}

function showRestartCountdown(seconds) {
    clearTimeout(restartCountdown);
    const button = document.getElementById('restartButton');
    button.disabled = seconds > 0;
    button.textContent = seconds > 0 ? `\u21bb Restart za ${seconds} s` : '\u21bb Restart';
    if (seconds > 0) restartCountdown = setTimeout(showRestartCountdown, 1000, seconds - 1);
}

function setRestartPending(pending, message = '') {
    restartPending = pending;
    showRestartCountdown(0);
    document.getElementById('restartButton').disabled = pending;
    document.getElementById('extinctionRestartButton').disabled = pending;
    document.getElementById('restartStatus').textContent = message;
}

function requestRestart() {
    if (restartPending) return;
    if (!socket.connected) {
        setRestartPending(false, 'Nen\u00ed spojen\u00ed se serverem. Zkuste to po obnoven\u00ed spojen\u00ed.');
        return;
    }
    setRestartPending(true, 'Zakl\u00e1d\u00e1m nov\u00fd sv\u011bt...');
    socket.emit('init_simulation');
}

function scheduleDraw() {
    if (animationFrame === null && !document.hidden) animationFrame = requestAnimationFrame(animate);
}

function animate(timestamp) {
    animationFrame = null;
    if (document.hidden) return;
    draw(timestamp);
    if (!reducedMotion.matches && (state.extinct || timestamp < receivedAt + interpolationMs)) scheduleDraw();
}

function syncExtinction() {
    const dialog = document.getElementById('extinctionDialog');
    if (state.extinct) {
        if (extinctionStartedAt === null) {
            extinctionStartedAt = performance.now();
            const seconds = Math.floor(state.simulationTime || 0);
            document.getElementById('extinctionTime').textContent = `D\u00e9lka \u017eivota sv\u011bta: ${Math.floor(seconds / 60)} min ${seconds % 60} s`;
            if (!dialog.open) dialog.showModal();
            scheduleDraw();
        }
    } else {
        extinctionStartedAt = null;
        if (dialog.open) dialog.close();
    }
}

// Plants never move: a page gets them all on connect, then only the changes.
function currentFood(data) {
    if (data.food) return data.food;
    const removed = new Set(data.foodRemoved);
    return state.food.filter(f => !removed.has(f.id)).concat(data.foodAdded);
}

socket.on('simulation_state', function (data) {
    data.food = currentFood(data);
    const now = performance.now();
    const restarted = state.simulationId !== data.simulationId;
    if (restarted) {
        for (const el of [logList(), herbListBody(), carnListBody(), crocListBody()]) {
            if (el) el.innerHTML = '';
        }
        lastLogTime = -1;
        lastListRender = 0;
        for (const cache of Object.values(listRows)) cache.clear();
        extinctionStartedAt = null;
        setRestartPending(false);
    }
    const ended = !state.extinct && data.extinct;
    const poses = new Map();
    if (!restarted && !data.extinct && !document.hidden) {
        for (const c of state.creatures) poses.set(c.id, renderPose(c, now));
    }
    const stepMs = (data.simulationTime - state.simulationTime) * 1000;
    interpolationMs = Math.max(50, Math.min(300, stepMs || 100));
    motionFrom = poses;
    receivedAt = now;
    state = data;
    syncExtinction();
    scheduleDraw();
    if (data.events && data.events.length) appendLogs(data.events);

    if (restarted || ended || (!document.hidden && now - lastListRender >= LIST_RENDER_INTERVAL_MS)) {
        lastListRender = now;
        updateStats();
        renderCreatureList();
    }
});

// Somebody restarted the shared world a moment ago; the server limits how often.
socket.on('restart_refused', ({ retryAfter }) => {
    setRestartPending(false);
    showRestartCountdown(retryAfter);
});

socket.on('connect', () => {
    setRestartPending(false);
});
socket.on('disconnect', () => {
    setRestartPending(false, 'Spojen\u00ed se serverem bylo p\u0159eru\u0161eno.');
});
socket.on('connect_error', (err) => {
    setRestartPending(false, 'Server nen\u00ed dostupn\u00fd. \u010cek\u00e1m na obnoven\u00ed spojen\u00ed.');
    console.error('Connection error:', err);
});

document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
        if (animationFrame !== null) cancelAnimationFrame(animationFrame);
        animationFrame = null;
        socket.disconnect();
    } else {
        motionFrom.clear();
        updateStats();
        renderCreatureList();
        scheduleDraw();
        socket.connect();
    }
});

window.addEventListener('load', () => {
    resizeCanvas();
    draw();
    window.addEventListener('resize', () => { resizeCanvas(); draw(); });
    document.getElementById('restartButton').addEventListener('click', requestRestart);
    document.getElementById('extinctionRestartButton').addEventListener('click', requestRestart);
});
