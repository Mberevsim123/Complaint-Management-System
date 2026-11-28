"""Development server. Use gunicorn (see Dockerfile / wsgi.py) in production."""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    # Debug is opt-in, and the server binds to localhost by default: the Werkzeug
    # debugger allows code execution and must never be reachable from the network.
    debug = os.getenv("FLASK_DEBUG", "1" if app.config.get("APP_ENV") == "development" else "0") == "1"
    host = os.getenv("HOST", "127.0.0.1")
    if debug and host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Refusing to expose the debugger on a network interface. Set FLASK_DEBUG=0 or HOST=127.0.0.1.")
    app.run(host=host, port=int(os.getenv("PORT", "5000")), debug=debug)
