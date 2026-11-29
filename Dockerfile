# syntax=docker/dockerfile:1
#
# SoloBiz main app for Google Cloud Run (and any other container host).
# Build:  docker build -t solobiz .
# Run:    docker run --rm -p 8080:8080 -e ALLOW_DEV_OTP=1 -e SECRET_KEY=... solobiz

# ---- 1. Build the React app in web/ ------------------------------------------
# client/ is plain static files and templates, so it needs no build step.
FROM node:22-slim AS web-build
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2. Runtime ----------------------------------------------------------------
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SQLITE_DATABASE_PATH=/data/solobiz.db

WORKDIR /app

# Dependencies first, so code changes do not reinstall packages.
# The wheels used here (psycopg2-binary, pywebpush, ...) need no compiler.
COPY requirements.txt ./requirements.txt
COPY server/requirements.txt ./server/requirements.txt
RUN pip install -r requirements.txt

COPY app.py ./app.py
COPY api ./api
COPY server ./server
COPY client ./client
COPY --from=web-build /build/web/dist ./web/dist

# Non-root user. /app stays read-only to it; /data is only for the SQLite fallback
# (local runs). Production uses DATABASE_URL, so nothing is written to disk.
RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin solobiz \
 && mkdir -p /data \
 && chown solobiz:solobiz /data
USER solobiz

EXPOSE 8080

# Shell form so ${PORT} is expanded; `exec` makes uvicorn PID 1 so it receives SIGTERM.
CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'
