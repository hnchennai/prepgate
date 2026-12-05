# SPDX-License-Identifier: Apache-2.0
# PrepGate engine image.
# Build from the repo root, so that config/ is in the build context:
#   docker build -f engine/Dockerfile -t prepgate-engine .
# Run with the network off on a local folder:
#   docker run --rm --network none -v "$PWD/data:/data" prepgate-engine \
#     run --input /data/tape.csv --out /data/out --config /app/config \
#     --phase inspect --workspace demo

FROM python:3.12-slim-bookworm AS build

# uv is pinned to the version that wrote uv.lock. It also carries the build backend.
COPY --from=ghcr.io/astral-sh/uv:0.10.6 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /app/engine

# Dependencies first, from the lockfile only. This layer changes when uv.lock changes.
COPY engine/pyproject.toml engine/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Then the engine itself, installed into the venv as a normal package.
COPY engine/README.md ./
COPY engine/src ./src
RUN uv sync --frozen --no-dev --no-editable


FROM python:3.12-slim-bookworm

# The evidence pack (slice 5a): WeasyPrint draws with Pango and HarfBuzz from the system.
# No font package: the pack's fonts are files inside the engine package.
# Not pinned to Debian versions: a Debian release keeps only the current version of a
# package, so a pinned version breaks the build at the next point release. What freezes
# them is the base image pinned by digest, a follow-up for the first slice with Docker.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 prepgate \
    && useradd --system --uid 10001 --gid prepgate --create-home --home-dir /home/prepgate prepgate

# WORKDIR alone would make this folder root-owned. The engine user must own it.
RUN install -d -o 10001 -g 10001 /work

# Same path as in the build stage. The venv's scripts point at it.
COPY --from=build /app/engine/.venv /app/engine/.venv
COPY config /app/config

ENV PATH="/app/engine/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 10001:10001
WORKDIR /work

ENTRYPOINT ["prepgate-engine"]
