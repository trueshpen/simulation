const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function client(reduceMotion = false, hidden = false) {
    const handlers = {};
    const elements = new Map();
    const windowEvents = {};
    const frames = new Map();
    const timers = new Map();
    const documentEvents = {};
    const arcs = [];
    let now = 10;
    let nextFrame = 1;
    const emitted = [];
    const connection = {
        connected: true,
        on: (name, fn) => { handlers[name] = fn; },
        emit: (...args) => emitted.push(args),
        connect() { this.connected = true; },
        disconnect() { this.connected = false; },
    };
    const makeElement = () => ({
        html: '', textContent: '', children: [], writes: 0,
        get innerHTML() { return this.html + this.children.map(c => `<tr>${c.innerHTML}</tr>`).join(''); },
        set innerHTML(value) { this.html = value; this.children = []; this.writes++; },
        open: false, shown: 0, disabled: false, events: {},
        showModal() { this.open = true; this.shown++; },
        close() { this.open = false; },
        addEventListener(name, fn) { this.events[name] = fn; },
        closest: () => null,
        appendChild(child) { this.children.push(child); },
        insertBefore(child, before) {
            if (child.fragment) {
                this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, ...child.children);
            } else {
                const old = this.children.indexOf(child);
                if (old >= 0) this.children.splice(old, 1);
                this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, child);
            }
        },
        removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
        get firstChild() { return this.children[0]; },
        get lastChild() { return this.children.at(-1); },
        getContext: () => new Proxy({}, { get: (_, key) => key === 'arc' ? (...args) => arcs.push(args) : () => {} }),
    });
    const log = makeElement();
    Object.defineProperty(log, 'innerHTML', {
        set(value) { if (value === '') this.children = []; },
    });
    elements.set('log-list', log);
    const canvas = makeElement();
    elements.set('simulationCanvas', canvas);
    const context = vm.createContext({
        io: ({ autoConnect }) => { connection.connected = autoConnect; return connection; },
        document: {
            hidden,
            addEventListener: (name, fn) => { documentEvents[name] = fn; },
            getElementById(id) {
                if (!elements.has(id)) elements.set(id, makeElement());
                return elements.get(id);
            },
            createElement: makeElement,
            createDocumentFragment: () => ({ ...makeElement(), fragment: true }),
        },
        window: {
            innerWidth: 1600, innerHeight: 1000,
            addEventListener: (name, fn) => { windowEvents[name] = fn; },
            matchMedia: () => ({ matches: reduceMotion }),
        },
        requestAnimationFrame: (fn) => { const id = nextFrame++; frames.set(id, fn); return id; },
        cancelAnimationFrame: (id) => frames.delete(id),
        performance: { now: () => now },
        setTimeout: (fn, delay, ...args) => { const id = nextFrame++; timers.set(id, () => fn(...args)); return id; },
        clearTimeout: (id) => timers.delete(id),
        console,
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/simulation.js'), 'utf8'), context);
    windowEvents.load();
    return {
        receive: handlers.simulation_state, elements, log, frames, emitted, handlers, connection, arcs,
        time(value) { now = value; },
        second() {
            const callbacks = [...timers.values()];
            timers.clear();
            for (const callback of callbacks) callback();
        },
        visible(value) { context.document.hidden = !value; documentEvents.visibilitychange(); },
        frame(timestamp) {
            const callbacks = [...frames.values()];
            frames.clear();
            for (const callback of callbacks) callback(timestamp);
        },
    };
}

function snapshot(id, times, creatureId = 1) {
    return {
        simulationId: id, simulationTime: times.at(-1) || 0, food: [], extinct: false,
        creatures: [{ id: creatureId, species: 'herb', speed: 3, vision: 0, x: 10, y: 10 }],
        events: times.map(t => ({ type: 'stat', t, herb: 1, carn: 0, croc: 0, visionCount: 0 })),
    };
}

test('initial snapshot and a remote restart render lists immediately', () => {
    const ui = client();
    ui.receive(snapshot(1, [0, 15], 7));
    assert.match(ui.elements.get('herb-list-body').innerHTML, />7<\/td>/);
    ui.receive(snapshot(2, [0], 1));
    assert.equal(ui.log.children.length, 1);
    assert.match(ui.elements.get('herb-list-body').innerHTML, />1<\/td>/);
    assert.doesNotMatch(ui.elements.get('herb-list-body').innerHTML, />7<\/td>/);
});

test('reconnect history is deduplicated and newest samples stay first', () => {
    const ui = client();
    ui.receive(snapshot(1, [0, 15]));
    ui.receive(snapshot(1, [0, 15, 30, 45]));
    assert.equal(ui.log.children.length, 4);
    assert.match(ui.log.children[0].innerHTML, /<td>45s<\/td>/);
    assert.match(ui.log.children[3].innerHTML, /<td>0s<\/td>/);
});

test('history stays bounded', () => {
    const ui = client();
    ui.receive(snapshot(1, Array.from({ length: 160 }, (_, i) => i * 15)));
    assert.equal(ui.log.children.length, 150);
    assert.match(ui.log.children[0].innerHTML, /<td>2385s<\/td>/);
});

function extinction(id = 1) {
    return { ...snapshot(id, [0, 15, 20]), simulationTime: 20, creatures: [], extinct: true };
}

test('extinction opens once, clears lists immediately, and freezes logs during animation', () => {
    const ui = client();
    ui.receive(snapshot(1, [0, 15]));
    ui.receive(extinction());
    const dialog = ui.elements.get('extinctionDialog');
    assert.equal(dialog.open, true);
    assert.equal(dialog.shown, 1);
    assert.equal(ui.elements.get('herb-list-body').innerHTML, '');
    assert.equal(ui.frames.size, 1);
    const rows = ui.log.children.slice();
    ui.frame(12010);
    ui.frame(30010);
    assert.deepEqual(ui.log.children, rows);
    assert.equal(ui.elements.get('stat-time').textContent, '20s');
    ui.receive(extinction());
    assert.equal(dialog.shown, 1);
    assert.equal(ui.frames.size, 1);
});

test('modal restart waits for server then resets desert, history and dialog', () => {
    const ui = client();
    ui.receive(extinction());
    const button = ui.elements.get('extinctionRestartButton');
    button.events.click();
    button.events.click();
    assert.deepEqual(ui.emitted, [['init_simulation']]);
    assert.equal(button.disabled, true);
    assert.equal(ui.elements.get('extinctionDialog').open, true);
    ui.receive(snapshot(2, [0]));
    assert.equal(ui.elements.get('extinctionDialog').open, false);
    assert.equal(button.disabled, false);
    ui.frame(500);
    assert.equal(ui.frames.size, 0);
    assert.equal(ui.log.children.length, 1);
    assert.equal(ui.elements.get('stat-time').textContent, '0s');
});

test('initial empty snapshot is not extinction and reduced motion disables continuous animation', () => {
    const ui = client(true);
    ui.receive({ ...snapshot(1, [0]), creatures: [] });
    assert.equal(ui.elements.get('extinctionDialog').open, false);
    ui.receive(extinction());
    ui.frame(50);
    assert.equal(ui.frames.size, 0);
    assert.equal(ui.elements.get('extinctionDialog').open, true);
});

test('disconnected restart stays available without issuing a request', () => {
    const ui = client();
    ui.receive(extinction());
    ui.connection.connected = false;
    ui.handlers.disconnect();
    ui.elements.get('extinctionRestartButton').events.click();
    assert.equal(ui.emitted.length, 0);
    assert.equal(ui.elements.get('extinctionRestartButton').disabled, false);
    assert.notEqual(ui.elements.get('restartStatus').textContent, '');
});

test('refused restart counts down on the button and becomes available again', () => {
    const ui = client();
    ui.receive(snapshot(1, [0]));
    const button = ui.elements.get('restartButton');
    button.events.click();
    ui.handlers.restart_refused({ retryAfter: 2 });
    assert.equal(button.disabled, true);
    assert.match(button.textContent, /za 2 s/);
    ui.receive(snapshot(1, [1]));
    assert.equal(button.disabled, true);
    ui.second();
    assert.match(button.textContent, /za 1 s/);
    ui.second();
    assert.equal(button.disabled, false);
    assert.equal(button.textContent, '\u21bb Restart');
    button.events.click();
    assert.equal(ui.emitted.length, 2);
});

test('extinction during the countdown can be restarted from the dialog', () => {
    const ui = client();
    ui.receive(snapshot(1, [0]));
    ui.elements.get('restartButton').events.click();
    ui.handlers.restart_refused({ retryAfter: 30 });
    ui.receive(extinction());
    const button = ui.elements.get('extinctionRestartButton');
    assert.equal(button.disabled, false);
    button.events.click();
    assert.equal(ui.emitted.length, 2);
    ui.receive(snapshot(2, [0]));
    assert.equal(ui.elements.get('restartButton').disabled, false);
    assert.equal(ui.elements.get('restartButton').textContent, '\u21bb Restart');
});

test('movement interpolates between packets and settles without further packets', () => {
    const ui = client();
    ui.receive(snapshot(1, [0]));
    ui.frame(110);
    ui.time(110);
    const next = snapshot(1, [.1]);
    next.creatures[0].x = 30;
    ui.receive(next);
    ui.arcs.length = 0;
    ui.frame(160);
    assert.equal(ui.arcs.at(-1)[0], 20);
    ui.frame(210);
    assert.equal(ui.arcs.at(-1)[0], 30);
    assert.equal(ui.frames.size, 0);
});

test('lists retain unchanged row nodes and update births, deaths and traits', () => {
    const ui = client();
    const initial = snapshot(1, [0]);
    ui.receive(initial);
    const body = ui.elements.get('herb-list-body');
    const row = body.children[0];
    ui.time(600);
    ui.receive(initial);
    assert.equal(body.children[0], row);
    assert.equal(row.writes, 1);
    ui.time(1200);
    ui.receive({ ...initial, creatures: [{ ...initial.creatures[0], speed: 5 }, { ...initial.creatures[0], id: 2 }] });
    assert.equal(body.children[0], row);
    assert.equal(row.writes, 2);
    assert.equal(body.children.length, 2);
    ui.time(1800);
    ui.receive({ ...initial, creatures: [{ ...initial.creatures[0], id: 2 }] });
    assert.equal(body.children.length, 1);
    assert.notEqual(body.children[0], row);
});

test('hidden tabs stop drawing and resume from the latest snapshot', () => {
    const ui = client();
    ui.receive(snapshot(1, [0]));
    ui.visible(false);
    assert.equal(ui.frames.size, 0);
    const next = snapshot(1, [1]);
    next.creatures[0].x = 40;
    ui.time(1000);
    ui.receive(next);
    assert.equal(ui.frames.size, 0);
    ui.visible(true);
    ui.frame(1000);
    assert.equal(ui.arcs.at(-1)[0], 40);
});

test('a hidden tab leaves the world and comes back when it is visible', () => {
    const ui = client();
    assert.equal(ui.connection.connected, true);
    ui.receive(snapshot(1, [0, 15]));
    ui.visible(false);
    assert.equal(ui.connection.connected, false);
    ui.visible(true);
    assert.equal(ui.connection.connected, true);
    ui.receive(snapshot(1, [0, 15, 30]));
    assert.equal(ui.log.children.length, 3);
    const background = client(false, true);
    assert.equal(background.connection.connected, false);
    background.visible(true);
    assert.equal(background.connection.connected, true);
});

test('plants follow the changes until the next complete list', () => {
    const ui = client();
    const plants = () => { ui.arcs.length = 0; ui.frame(10); return ui.arcs.filter(a => a[2] === 3).map(a => a[0]); };
    const { food, ...changes } = snapshot(1, [1]);
    ui.receive({ ...snapshot(1, [0]), food: [{ id: 1, x: 100, y: 1 }, { id: 2, x: 200, y: 1 }, { id: 3, x: 300, y: 1 }] });
    assert.deepEqual(plants(), [100, 200, 300]);
    ui.receive({ ...changes, foodAdded: [{ id: 4, x: 400, y: 1 }], foodRemoved: [2] });
    assert.deepEqual(plants(), [100, 300, 400]);
    ui.receive({ ...changes, foodAdded: [], foodRemoved: [] });
    assert.deepEqual(plants(), [100, 300, 400]);
    ui.receive({ ...snapshot(2, [0]), food: [{ id: 1, x: 500, y: 1 }] });
    assert.deepEqual(plants(), [500]);
    assert.equal(ui.elements.get('stat-food').textContent, 1);
});
