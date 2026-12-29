# The hosted FinHive API, for Cloud Run (lane DEMO-CLOUD; this is lane H2's Dockerfile, without the
# Compose part). The image serves the API only: the web goes to Cloudflare Pages.
#
# No secret is baked in (H1 T4). The master key, the proxy key and the demo password arrive as
# environment variables, which Cloud Run maps from Secret Manager. `.dockerignore` keeps every
# `.env`, ledger and key out of the build context.
#
# Build from the repository root:   docker build -t finhive-api .
# The base image is pinned by digest (python:3.12-slim-bookworm, linux multi-arch index, read from
# the registry 2026-12-17). Refresh it on purpose, never by a floating tag.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies from the app's own requirements file (every line bounded to one major version).
# The test tools are left out.
COPY ["src/FinHive/requirements.txt", "/tmp/requirements.txt"]
RUN grep -viE '^pytest' /tmp/requirements.txt > /tmp/requirements-api.txt \
    && pip install -r /tmp/requirements-api.txt \
    && rm /tmp/requirements.txt /tmp/requirements-api.txt

# The `finhive` package (encryption, keys) and then the app itself.
COPY pyproject.toml ./
COPY finhive ./finhive
RUN pip install --no-deps .
COPY ["src/FinHive/finhive_app", "./finhive_app"]
# The running user cannot write to /app, so the bytecode is made here: a cold start would otherwise
# compile the whole app every time.
RUN python -m compileall -q --invalidation-mode unchecked-hash finhive_app

# A non-root user. The ledger is ephemeral: it lives under /tmp/finhive-data on the container's own
# disk and goes when Cloud Run starts a new instance (the demo ledger only; never real data).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin finhive \
    && mkdir -p /tmp/finhive-data \
    && chown finhive /tmp/finhive-data \
    && chmod 700 /tmp/finhive-data
USER 10001

ENV FINHIVE_HOSTED=1 \
    FINHIVE_DATA_DIR=/tmp/finhive-data \
    PORT=8080

# The CA certificate a hosted database connection is checked against (lane TLS: the app connects to a
# database on another machine only with sslmode=verify-full, and refuses to start without this
# file). The file is not in the image: it is public, but the image holds no certificate or key
# file (.dockerignore drops *.pem and *.key), and a CA that changes should not need a new image.
# Cloud Run mounts a Secret Manager secret at this exact path:
#   gcloud run deploy ... --set-secrets=/secrets/db-ca/ca.crt=finhive-db-ca:latest
# The demo container (SQLite, no FINHIVE_DATABASE_URL) never reads it.
ENV FINHIVE_DATABASE_CA_FILE=/secrets/db-ca/ca.crt
EXPOSE 8080

# The health route that exists today: GET /api/admin/health, no sign-in. It is sent with the first
# allowed host as its Host header, because the Host guard answers 400 to any other name (T1).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request as u; h = os.environ['FINHIVE_ALLOWED_HOSTS'].split(',')[0].strip(); u.urlopen(u.Request('http://127.0.0.1:%s/api/admin/health' % os.environ.get('PORT', '8080'), headers={'Host': h}), timeout=4)"]

# One process, one worker (Q160, T3): the single-instance slot allows no second one.
CMD ["python", "-m", "finhive_app.hosted_service"]
