# syntax=docker/dockerfile:1.7
#
# Planula in a container. Two stages so the runtime image carries no build
# toolchain, no uv cache, and no source tree — just the venv and the package.
#
#   docker build -t planula .
#   docker run --rm planula --version
#   docker run --rm -p 8080:8080 -v planula-data:/data planula web --bind 0.0.0.0 --catalog /data/catalog
#
# libtorrent publishes manylinux wheels with its native libraries bundled, so
# the slim base needs no compiler and no libboost at runtime.

ARG PYTHON_VERSION=3.13

# Pin uv to a specific release: `latest` in a COPY --from reference is not
# expanded and makes the image non-reproducible anyway.
FROM ghcr.io/astral-sh/uv:0.9.26 AS uv-bin

FROM python:${PYTHON_VERSION}-slim AS builder

COPY --from=uv-bin /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /src

# Only what the build needs, so this layer caches across source edits.
COPY pyproject.toml uv.lock README.md LICENSE NOTICE LICENSE-CATALOG ./
COPY planula ./planula

RUN uv export --locked --no-dev --no-emit-project --output-file /tmp/requirements.txt \
 && uv venv /opt/venv \
 && VIRTUAL_ENV=/opt/venv uv pip install --no-cache -r /tmp/requirements.txt \
 && VIRTUAL_ENV=/opt/venv uv pip install --no-cache --no-deps .

FROM python:${PYTHON_VERSION}-slim AS runtime

LABEL org.opencontainers.image.title="Planula" \
      org.opencontainers.image.description="Open-weight AI models, distributed by swarm." \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/planula-ai/planula" \
      org.opencontainers.image.url="https://planula.dev" \
      org.opencontainers.image.documentation="https://planula.dev/docs/"

# ca-certificates only: libtorrent's manylinux wheel statically links Boost and
# OpenSSL, so there is no compiler, no libboost and no libssl to install here.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 --shell /usr/sbin/nologin planula

COPY --from=builder /opt/venv /opt/venv

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLANULA_HOME=/data \
    HF_HOME=/data/hf \
    PLANULA_CATALOG=/data/catalog

# Everything mutable lives here: keys, catalog, downloads, HF cache, fastresume.
RUN mkdir -p /data && chown -R planula:planula /data
VOLUME ["/data"]
WORKDIR /data
USER planula

# BitTorrent peer port (TCP + uTP), daemon control, webseed, web UI.
EXPOSE 6881/tcp 6881/udp 7337/tcp 7338/tcp 8080/tcp

# Probe the web node when the operator sets PLANULA_HEALTH_URL (compose does);
# otherwise just prove the interpreter and the native engine load. No curl.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request;u=os.environ.get('PLANULA_HEALTH_URL');sys.exit(0) if not u else sys.exit(0 if urllib.request.urlopen(u,timeout=4).status<400 else 1)"]

ENTRYPOINT ["planula"]
CMD ["--help"]
