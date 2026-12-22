"""Local-only UI fixture: python tests/serve_ui_preview.py --extinction.

The first connection loses its initial population after two seconds. Restart
then runs a normal world. This fixture is never imported by the production app.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extinction', action='store_true')
    parser.add_argument('--port', type=int, default=5058)
    args = parser.parse_args()
    scheduled = False

    def exhaust_population():
        server.socketio.sleep(2)
        with server._state_lock:
            for creature in server.creatures:
                creature.energy = 0
                creature.last_food = server.sim_elapsed()

    @server.socketio.on('connect')
    def connect():
        global scheduled
        server.handle_connect()
        if args.extinction and not scheduled:
            scheduled = True
            server.socketio.start_background_task(exhaust_population)

    server.socketio.run(server.app, host='127.0.0.1', port=args.port, allow_unsafe_werkzeug=True)
