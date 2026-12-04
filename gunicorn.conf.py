# Used only when the app is started with gunicorn (`gunicorn app:app`). The Render start command runs
# uvicorn directly. Client addresses come from X-Forwarded-For in api/client_ip.py, not from the server.
worker_class = "uvicorn_worker.UvicornWorker"
