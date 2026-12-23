"""Replay a captured population locally to compare browser rendering costs."""

import argparse
import json
from pathlib import Path
import re
import sys

from flask import Response, render_template, request, send_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--snapshot', type=Path, required=True)
parser.add_argument('--baseline', type=Path, required=True)
parser.add_argument('--port', type=int, default=5059)
args = parser.parse_args()
snapshot = json.loads(args.snapshot.read_text(encoding='utf-8'))


def index():
    mode = 'baseline' if request.args.get('mode') == 'baseline' else 'optimized'
    html = render_template('index.html')
    html = re.sub(r'<script src="https://cdnjs[^>]+></script>', '', html)
    html = re.sub(r'<script src="/static/simulation.js[^>]+></script>',
                  f'<script src="/fixture.js?mode={mode}"></script>'
                  f'<script src="/client.js?mode={mode}"></script>'
                  f'<script src="/measure.js?mode={mode}"></script>', html)
    return html


server.app.view_functions['index'] = index


@server.app.route('/client.js')
def client():
    path = args.baseline.resolve() if request.args.get('mode') == 'baseline' else Path(server.__file__).parent / 'static/simulation.js'
    return send_file(path, mimetype='text/javascript')


@server.app.route('/fixture.js')
def fixture():
    interval = 100 if request.args.get('mode') == 'baseline' else 200
    script = '''
const fixture = SNAPSHOT;
const handlers = {};
window.io = () => ({ connected: true, on: (name, fn) => { handlers[name] = fn; }, emit() {}, connect() {}, disconnect() {} });
window.addEventListener('load', () => {
    let ticks = 0;
    handlers.connect();
    const send = () => {
        ticks++;
        const creatures = fixture.creatures.map((c, i) => ({ ...c,
            x: c.x + Math.sin(ticks * INTERVAL / 3000 + i) * 12,
            y: c.y + Math.cos(ticks * INTERVAL / 3000 + i) * 12,
        }));
        // Birth/death churn while keeping both variants' populations identical.
        creatures[0] = { ...creatures[0], id: 100000 + Math.floor(ticks * INTERVAL / 2000) };
        handlers.simulation_state({ ...fixture, simulationTime: ticks * INTERVAL / 1000,
            creatures, events: [], extinct: false });
    };
    send();
    setInterval(send, INTERVAL);
});
'''.replace('SNAPSHOT', json.dumps(snapshot)).replace('INTERVAL', str(interval))
    return Response(script, mimetype='text/javascript')


@server.app.route('/measure.js')
def measure():
    mode = 'baseline' if request.args.get('mode') == 'baseline' else 'optimized'
    script = '''
const measurements = { durations: [], removedRows: 0, addedRows: 0, longTasks: 0, start: performance.now() };
const originalDraw = draw;
draw = (...args) => {
    const started = performance.now();
    originalDraw(...args);
    measurements.durations.push(performance.now() - started);
};
const observer = new MutationObserver(records => {
    for (const record of records) {
        measurements.removedRows += [...record.removedNodes].filter(n => n.nodeName === 'TR').length;
        measurements.addedRows += [...record.addedNodes].filter(n => n.nodeName === 'TR').length;
    }
});
document.querySelectorAll('.creature-table tbody').forEach(el => observer.observe(el, { childList: true, subtree: true }));
try { new PerformanceObserver(list => { measurements.longTasks += list.getEntries().length; }).observe({ type: 'longtask', buffered: true }); } catch {}
setTimeout(() => {
    const seconds = (performance.now() - measurements.start) / 1000;
    const times = measurements.durations.sort((a, b) => a - b);
    const result = { mode: 'MODE', seconds, population: fixture.creatures.length,
        drawsPerSecond: times.length / seconds, drawMsP95: times[Math.floor(times.length * .95)],
        removedRows: measurements.removedRows, addedRows: measurements.addedRows, longTasks: measurements.longTasks };
    console.log('PERF ' + JSON.stringify(result));
    const output = document.createElement('output');
    output.id = 'performance-result';
    output.textContent = JSON.stringify(result);
    document.body.appendChild(output);
}, 30000);
'''.replace('MODE', mode)
    return Response(script, mimetype='text/javascript')


if __name__ == '__main__':
    server.socketio.run(server.app, host='127.0.0.1', port=args.port, allow_unsafe_werkzeug=True)
