# One image for the whole app. See docs/PLAN.md (Stack).
FROM python:3.12-slim

# uv installs the locked dependencies. The version is pinned so builds are repeatable.
RUN pip install --no-cache-dir uv==0.13.9

# UV_NO_CACHE keeps uv's download cache out of the image. Nothing in the image reuses it, and left
# in its layer it roughly doubled the size of the installed packages.
ENV UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    RUNLOG_DATA_DIR=/data

WORKDIR /app

# Install the dependencies first. This layer is rebuilt only when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Then the app itself.
COPY src ./src
RUN uv sync --locked --no-dev

# Run as a normal user, not root. /data is where Compose mounts ./data from the host.
# Secrets are never copied in: .env and data/ are excluded by .dockerignore, and Compose
# passes .env to the container as environment variables when it starts.
# Compose overrides the user (RUNLOG_UID and RUNLOG_GID in .env), so that the app can write to a
# ./data folder owned by someone other than 1000. That user has no home folder, so matplotlib's
# font cache goes to /tmp, which every user can write.
RUN useradd --create-home --uid 1000 runlog \
    && mkdir /data \
    && chown runlog /data
ENV MPLCONFIGDIR=/tmp/matplotlib
USER runlog

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

# Listen on all interfaces inside the container. Compose only publishes the port on 127.0.0.1.
CMD ["runlog", "serve", "--host", "0.0.0.0", "--port", "8000"]
