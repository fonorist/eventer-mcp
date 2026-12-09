# The image the hosted server runs (task 6.4: Render builds it from this file).
#
# Build and run it locally (Docker Desktop running):
#   docker build -t eventer-mcp .
#   docker run --rm -p 8000:8000 -e EVENTER_ADMIN_KEY=<key> -e EVENTER_ALLOWED_HOSTS="localhost:*" \
#     -e DATABASE_URL=sqlite:////home/eventer/eventer.db eventer-mcp
# DATABASE_URL is required: without it the server refuses to start (its fallback, a SQLite
# file inside the container, would vanish with the container). Locally we name that SQLite
# file on purpose - fine for a try; the hosted server gets Neon's Postgres URL.
#
# Two stages: "build" has uv and installs the app into /app/.venv; the final image gets
# only that folder - no uv, no source tree, no dev tools: smaller, less to attack.

# --- Stage 1: install the app + its dependencies into /app/.venv ------------------------
# python:3.12-slim in BOTH stages: the venv points at /usr/local/bin/python3, which must
# be the same Python in the final image.
FROM python:3.12-slim AS build

# uv, pinned to the version we develop with (copied in as a single binary).
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/uv

# COMPILE_BYTECODE: .pyc files now, so the server starts faster (matters when Render wakes it).
# LINK_MODE=copy: real files in the venv (uv's cache isn't in the final image).
# PYTHON_DOWNLOADS=never: use the image's Python, never download another one.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /src

# Dependencies first, in their own layer: Docker reuses it as long as pyproject.toml and
# uv.lock don't change, so a code-only change rebuilds in seconds.
# --locked: exact versions from uv.lock (fails if the lock is outdated, like CI);
# --no-dev: no pytest/ruff/pyright in the image.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Then the app itself. --no-editable: installed as a normal package into the venv, so the
# final image doesn't need /src. (README + LICENSE are part of the package metadata.)
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- Stage 2: the image that runs -------------------------------------------------------
FROM python:3.12-slim

# Run as an ordinary user, not root: a bug in the server can't take over the container.
RUN useradd --create-home --uid 10001 eventer

COPY --from=build /app/.venv /app/.venv

# PATH: `eventer-mcp` is the command the package installs into the venv.
# PYTHONUNBUFFERED: logs show up at once in `docker logs` / Render's log view.
# HOST=0.0.0.0: accept connections from outside the container (Docker / Render forward
# them in). That's why the server then REQUIRES EVENTER_ALLOWED_HOSTS and DATABASE_URL - it
# refuses to start without them. PORT: Render sets its own; 8000 for local runs.
# (Never set a default DATABASE_URL here: forgetting it on the host must stay an error.)
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000

USER eventer
WORKDIR /home/eventer
EXPOSE 8000

# Docker's own "is it alive?" check (docker ps shows healthy / unhealthy). Render uses its
# own setting instead (Health Check Path = /health).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health', timeout=4)"]

# Every start runs the database migrations first (db.init_db), then serves /mcp.
CMD ["eventer-mcp", "run", "--transport", "http"]
