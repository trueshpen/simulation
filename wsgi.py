"""Single-process entry point for the simulation systemd service behind nginx."""

from server import app, socketio


if __name__ == '__main__':
    # The first Socket.IO connection initializes the world and its single loop.
    socketio.run(
        app, host='127.0.0.1', port=5200, debug=False,
        allow_unsafe_werkzeug=True,
    )
