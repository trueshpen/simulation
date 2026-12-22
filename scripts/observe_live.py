"""Observe a live world without restarting or changing it (client extras required)."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import threading
import time

import socketio


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='https://simulation.trueshpen.com')
    parser.add_argument('--seconds', type=float, default=900)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.RLock()
    ready = threading.Event()
    client = socketio.Client(request_timeout=15)
    start = time.monotonic()
    previous = None
    initial = None
    latest = None
    worlds = set()
    minima = {kind: float('inf') for kind in ('herb', 'carn', 'croc')}
    intervals = []
    payload_bytes = 0
    updates = 0
    gaps = 0
    finishing = False
    seen_stats = set()
    output = args.output.open('w', encoding='utf-8')

    def write(record, echo=False):
        record['utc'] = datetime.now(timezone.utc).isoformat()
        line = json.dumps(record, ensure_ascii=False)
        output.write(line + '\n')
        output.flush()
        if echo:
            print(line, flush=True)

    @client.on('simulation_state')
    def receive(state):
        nonlocal previous, initial, latest, payload_bytes, updates, start
        with lock:
            now = time.monotonic()
            if initial is None:
                start = now
                initial = state
                if args.snapshot:
                    args.snapshot.write_text(json.dumps(state), encoding='utf-8')
                write({'type': 'start', 'world': state['simulationId'], 'simulation_time': state['simulationTime']}, True)
            if previous is not None:
                intervals.append((now - previous) * 1000)
            previous = now
            latest = state
            worlds.add(state['simulationId'])
            counts = Counter(c['species'] for c in state['creatures'])
            for species in minima:
                minima[species] = min(minima[species], counts[species])
            payload_bytes += len(json.dumps(state, separators=(',', ':')).encode())
            updates += 1
            for event in state.get('events', []):
                key = (state['simulationId'], event['t'])
                if event.get('type') == 'stat' and key not in seen_stats:
                    seen_stats.add(key)
                    write({'type': 'server_stat', 'world': state['simulationId'], 'event': event})
            ready.set()

    @client.on('disconnect')
    def disconnect(reason=None):
        nonlocal gaps
        with lock:
            if finishing:
                return
            gaps += 1
            write({'type': 'disconnect', 'reason': str(reason)}, True)

    def report(kind):
        with lock:
            ordered = sorted(intervals)
            elapsed = time.monotonic() - start
            write({
                'type': kind, 'wall_seconds': round(elapsed, 2),
                'simulation_from': initial['simulationTime'],
                'simulation_to': latest['simulationTime'], 'worlds': sorted(worlds),
                'populations': dict(Counter(c['species'] for c in latest['creatures'])),
                'minimum_populations': minima, 'extinct': latest['extinct'],
                'updates': updates, 'disconnects': gaps,
                'last_update_age_seconds': round(time.monotonic() - previous, 2),
                'continuous_observation': (
                    len(worlds) == 1 and gaps == 0
                    and time.monotonic() - previous < 2
                    and (max(ordered, default=0) < 2000)
                ),
                'updates_per_second': round(updates / max(elapsed, .001), 2),
                'json_kib_per_second': round(payload_bytes / max(elapsed, .001) / 1024, 2),
                'interval_ms_median': round(statistics.median(ordered), 2) if ordered else None,
                'interval_ms_p95': round(ordered[int((len(ordered) - 1) * .95)], 2) if ordered else None,
                'interval_ms_max': round(max(ordered), 2) if ordered else None,
            }, True)

    try:
        # Start with polling, then upgrade; matches the browser transport handshake.
        client.connect(args.url, wait_timeout=20)
        if not ready.wait(20):
            raise RuntimeError('No simulation states received')
        next_report = start + 30
        while time.monotonic() - start < args.seconds:
            time.sleep(min(1, max(.01, args.seconds - (time.monotonic() - start))))
            if time.monotonic() >= next_report:
                report('sample')
                next_report += 30
        report('complete')
    finally:
        # A deliberate observer shutdown is not a gap in the observation window.
        finishing = True
        client.disconnect()
        output.close()


if __name__ == '__main__':
    main()
