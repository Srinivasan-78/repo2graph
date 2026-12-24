# Stage 1: Build
# 3.14 is the newest Python the tests cover. Pinned by digest; Dependabot moves it.
FROM python:3.14-slim@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58 AS builder

WORKDIR /build

# uv only exports the lock; it stays in this stage, outside the venv that ships.
RUN pip install --no-cache-dir "uv==0.12.15"
RUN python -m venv /opt/venv

# `mcp` only: `rag` pulls in torch+CUDA, which the default image should not carry.
# Every dependency comes from uv.lock, hash-checked, so the image runs what CI tests.
COPY . .
RUN uv export --locked --no-emit-project --extra mcp -o /tmp/requirements.txt \
    && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && /opt/venv/bin/pip install --no-cache-dir --no-deps .

# Stage 2: Runtime
FROM python:3.14-slim@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58

# Prevent Python from writing .pyc files which breaks on read-only rootfs
ENV PYTHONDONTWRITEBYTECODE=1
# Keep stdout/stderr unbuffered
ENV PYTHONUNBUFFERED=1
ENV PATH="/opt/venv/bin:$PATH"

# git: discovery uses `git ls-files` (honouring .gitignore), and --git-history and
# `repo2graph github` need it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user matching the docs (10000:10000)
RUN groupadd -g 10000 repo2graph && \
    useradd -u 10000 -g 10000 -s /bin/bash repo2graph

# Holds the key that marks an index as built here, so a volume mounted on it lets
# the next container serve that index. World-writable for `docker run --user`.
ENV HOME=/home/repo2graph
RUN mkdir -m 1777 "$HOME"

# Copy the virtual environment from the builder stage
COPY --from=builder /opt/venv /opt/venv

WORKDIR /repo
USER 10000:10000

# The host checkout mounted at /repo is owned by another uid, so git would refuse
# it. Set in the system config because the documented run is --read-only.
USER root
RUN git config --system --add safe.directory /repo
USER 10000:10000

CMD ["repo2graph", "--help"]
