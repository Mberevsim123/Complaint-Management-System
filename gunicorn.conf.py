"""Gunicorn settings. Railway/Heroku-style platforms inject $PORT."""
import multiprocessing
import os
import shutil

bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"
_on_railway = any(k.startswith("RAILWAY_") for k in os.environ)
workers = int(os.getenv("WEB_CONCURRENCY") or (2 if _on_railway else min(4, multiprocessing.cpu_count() * 2 + 1)))
threads = int(os.getenv("GUNICORN_THREADS", "4"))     # AI calls are I/O bound
worker_class = "gthread"
timeout = int(os.getenv("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
accesslog = None              # the app writes structured access logs itself
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "*")   # behind the platform's proxy

# Prometheus multi-process mode: every worker writes to a shared directory.
_metrics_dir = os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", "/tmp/prometheus-multiproc")  # noqa: S108


def on_starting(server):
    shutil.rmtree(_metrics_dir, ignore_errors=True)
    os.makedirs(_metrics_dir, exist_ok=True)


def child_exit(server, worker):
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
