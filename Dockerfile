# syntax=docker/dockerfile:1.7
# LiveDesk control plane image (docs/DEPLOYMENT.md).
#
# Reproducible: base images are pinned by digest, Python dependencies come only from
# uv.lock (--locked), and Chromium is the build pinned by the locked Playwright.
# It runs as an unprivileged user, with tini as PID 1 so Chromium's child processes
# are reaped. The default command serves on :8000. Migrations run separately:
# `livedesk db upgrade` (compose's `migrate` service, or Fly's release_command).

# Pinned by digest (looked up 2026-12-20). To update: re-resolve the tags, then rebuild and test.
FROM ghcr.io/astral-sh/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82 AS uv

# ---- build: a locked virtualenv in /opt/venv ---------------------------------------------
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
# Optional extras in the image. The control plane needs server, browser and anthropic
# (the last only for LIVEDESK_SERVER_MODEL=anthropic). Add "stt" for local speech
# recognition; the web client does not stream audio yet, so it is off by default.
ARG EXTRAS="server browser anthropic"
# Piper TTS is GPL-3.0-or-later (D-035). It is not in uv.lock and is off by default:
# an image that includes it is a GPL distribution.
ARG WITH_PIPER=0
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN set -eu; set --; for e in $EXTRAS; do set -- "$@" --extra "$e"; done; \
    uv sync --locked --no-dev --no-install-project "$@"
COPY README.md LICENSE NOTICE ./
COPY src ./src
RUN set -eu; set --; for e in $EXTRAS; do set -- "$@" --extra "$e"; done; \
    uv sync --locked --no-dev --no-editable "$@"; \
    if [ "$WITH_PIPER" = "1" ]; then uv pip install --python /opt/venv/bin/python "piper-tts==1.9.2"; fi

# ---- runtime -------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
COPY --from=build /opt/venv /opt/venv
# tini, and Chromium's headless shell with exactly the system libraries it needs.
RUN set -eu; apt-get update; apt-get install -y --no-install-recommends tini=0.19.0-1+b3; \
    if [ -x /opt/venv/bin/playwright ]; then \
      playwright install --with-deps --only-shell chromium; \
      chmod -R a+rX /opt/ms-playwright; \
    fi; \
    rm -rf /var/lib/apt/lists/* /root/.cache
RUN useradd --system --uid 10001 --user-group --home-dir /home/livedesk --create-home \
    --shell /usr/sbin/nologin livedesk
USER 10001:10001
WORKDIR /home/livedesk
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--"]
CMD ["livedesk", "serve", "--host", "0.0.0.0", "--port", "8000"]
