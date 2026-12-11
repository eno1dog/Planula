# syntax=docker/dockerfile:1.7
#
# Planula in a container. Two stages so the runtime image carries no build
# toolchain, no uv cache, and no source tree — just the venv and the package.
#
#   docker build -t planula .
#   docker run --rm planula --version
#   docker run --rm -p 127.0.0.1:8080:8080 -v planula-data:/data planula web --bind 0.0.0.0 --catalog /data/catalog
#
# libtorrent publishes manylinux wheels with its native libraries bundled, so
# the slim base needs no compiler and no libboost at runtime.
#
# Both base images are pinned by digest, and the digest is the multi-arch
# manifest list, so the same one resolves on amd64 and arm64. A tag alone
# floats: `3.13-slim` and `uv:0.9.26` get re-pointed when upstream republishes,
# which makes the base image an unhashed input to every build. Refresh with
#   docker buildx imagetools inspect python:3.13-slim
#   docker buildx imagetools inspect ghcr.io/astral-sh/uv:0.9.26
# and bump tag and digest in the same commit (resolved 2026-12-10):
#
#   python:3.13-slim  -> 3.13.18-slim-trixie
#   ghcr.io/astral-sh/uv -> 0.9.26

ARG PYTHON_VERSION=3.13

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv-bin

# The digest below is the 3.13 image. CI passes PYTHON_VERSION=3.13; a bump
# without a matching digest fails the build loudly rather than silently
# floating to whatever upstream last pushed.
FROM python:${PYTHON_VERSION}-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS builder

COPY --from=uv-bin /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /src

# Only what the build needs, so this layer caches across source edits.
COPY pyproject.toml uv.lock README.md LICENSE NOTICE LICENSE-CATALOG ./
COPY planula ./planula

# Dependencies come from a fully pinned, hashed export and are installed with
# --require-hashes, so uv rejects any artifact whose digest is not the one in
# uv.lock: a swapped or compromised wheel fails the build instead of shipping.
# The project itself is installed separately with --no-deps because it is built
# from this checkout and has no hash of its own.
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt --hashes \
      --output-file /tmp/requirements.txt \
 && uv venv /opt/venv \
 && VIRTUAL_ENV=/opt/venv uv pip install --no-cache --require-hashes -r /tmp/requirements.txt \
 && VIRTUAL_ENV=/opt/venv uv pip install --no-cache --no-deps .

FROM python:${PYTHON_VERSION}-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime

LABEL org.opencontainers.image.title="Planula" \
      org.opencontainers.image.description="Open-weight AI models, distributed by swarm." \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/eno1dog/Planula" \
      org.opencontainers.image.url="https://planula.dev" \
      org.opencontainers.image.documentation="https://planula.dev/docs/"

# ca-certificates only: libtorrent's manylinux wheel statically links Boost and
# OpenSSL, so there is no compiler, no libboost and no libssl to install here.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 --shell /usr/sbin/nologin planula

COPY --from=builder /opt/venv /opt/venv

# HOME points into the volume on purpose: compose runs this image with a
# read-only root filesystem, so any stray `~` write (a cache, a lock) has to
# land somewhere writable instead of turning into an EROFS crash at startup.
# Everything mutable lives in $PLANULA_HOME: keys, catalog, downloads, HF
# cache, fastresume data.
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    XDG_CACHE_HOME=/tmp/cache \
    PLANULA_HOME=/data \
    HF_HOME=/data/hf \
    PLANULA_CATALOG=/data/catalog

RUN mkdir -p /data && chown -R planula:planula /data
VOLUME ["/data"]
WORKDIR /data
USER planula

# BitTorrent peer port (TCP + uTP), webseed, web UI.
#
# 7337/tcp (the daemon control API) is deliberately not EXPOSEd: it is
# unauthenticated on loopback, so `docker run -P` would publish a token-less
# API on every host interface. Reach it deliberately instead, bound to
# loopback: `-p 127.0.0.1:7337:7337`.
EXPOSE 6881/tcp 6881/udp 7338/tcp 8080/tcp

# Liveness probes $PLANULA_HEALTH_URL, which defaults to the web node's
# /api/version — public, no token, cheap. The probe exits non-zero when the URL
# is unset or blank as well as when the request fails; a healthcheck that
# cannot fail reports a wedged node as healthy forever and quietly defeats the
# restart policy. Override per command:
#   daemon:  -e PLANULA_HEALTH_URL=http://127.0.0.1:7337/ping
#   webseed: no URL works — every path maps to a file, so "/" is a 404 by
#            design. docker-compose.yml overrides the test with a TCP connect
#            to the listening port instead.
ENV PLANULA_HEALTH_URL="http://127.0.0.1:8080/api/version"

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request as r;u=(os.environ.get('PLANULA_HEALTH_URL') or '').strip();sys.exit(2) if not u else None;sys.exit(0 if r.urlopen(u,timeout=4).status<400 else 1)"]

ENTRYPOINT ["planula"]
CMD ["--help"]
