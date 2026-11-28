import os

bind = f"{os.getenv('BIND_IP', '0.0.0.0')}:{os.getenv('PORT', '8000')}"
workers = int(os.getenv("WORKERS", "2"))
timeout, graceful_timeout, keepalive = 30, 20, 5
max_requests, max_requests_jitter = 2000, 200   # recyclage régulier des workers (fuites mémoire)
accesslog = "-"

d = os.getenv("PROMETHEUS_MULTIPROC_DIR")        # métriques agrégées sur tous les workers
if d:
    os.makedirs(d, exist_ok=True)

def child_exit(server, worker):
    if d:
        from prometheus_client import multiprocess
        multiprocess.mark_process_dead(worker.pid)
