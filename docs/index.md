# Planula

**Open-weight AI models, distributed by swarm. Every download founds a reef.**

A planula is the tiny free-swimming coral larva that lands somewhere new and
founds an entire reef. Planula does the same for open-weight models: download
them over BitTorrent v2 swarms, verify them against signed publisher manifests,
land them in the tools you already use, and keep seeding so the swarm grows.

```bash
uv tool install planula
planula doctor
planula init          # publisher key + local catalog, idempotent
planula web           # UI on http://127.0.0.1:8080
```

## The problem it solves

A 100 GB model is usually pulled from one host, over one HTTP connection, at the
exact moment everyone else wants it. That is slow on release day, expensive for
whoever pays the egress bill, and fragile when the host rate-limits, deplatforms,
or disappears.

Torrenting fixes the bandwidth and availability problems. Unlike media
torrenting, **sharing open-weight models is legal** — Apache-2.0, MIT, BSD,
Llama, Gemma, and Qwen licenses permit redistribution. Planula is built around
that difference: open licenses are a first-class field, gated content is
refused, and provenance is checked at every stage.

The one-sentence pitch:

> Discover and download open-weight models from a swarm of peers instead of one
> server — with cryptographic proof you got the exact bytes the publisher
> released.

## What you get

| | |
|---|---|
| **Signed manifests** | Ed25519 over RFC 8785 canonical JSON plus a sorted `sha256sum` payload. The signature is the trust root, not the host. |
| **BitTorrent v2 hybrid torrents** | Per-file SHA-256 Merkle trees verify every 16 KiB block; hybrid v1+v2 keeps Transmission and aria2 in the swarm. |
| **A verified landing zone** | Zero-copy hardlinks into the Hugging Face cache, optional zero-copy Ollama import, plus llama.cpp and LM Studio paths. |
| **Seeding by default** | `planula get` keeps seeding when it finishes. A daemon keeps transfers alive between commands and resumes from fastresume. |
| **A catalog you can mirror** | Plain JSON and `.torrent` files, served by `planula web` or any static host. CC0 metadata, so mirrors are equal citizens. |
| **A verification suite** | Signature, license, exec-risk files, path traversal, GGUF and safetensors headers, file sizes, torrent btih, webseed range probes. |
| **Community endorsements** | Ed25519 signatures binding `{modelId, revision, checksDigest}` — the "is it actually good" layer beyond "was it signed". |

## How the pieces fit

```
catalog (CC0 JSON + .torrent)      discovery, never trust
        │
        ▼
manifest.json ──► Ed25519 signature        trust root
        │
        ├── v2 infohash (BEP 52)
        ├── per-file SHA-256
        └── license + upstream provenance
        │
        ▼
BitTorrent v2 swarm ──► verified bytes ──► HF cache / Ollama / LM Studio / llama.cpp
        ▲
        └── webseed floor (R2 / S3 / nginx / planula webseed)
```

Three planes, cleanly separated:

1. **Discovery** — the catalog. Centralized is fine; the data is a plain
   artifact anyone can mirror.
2. **Trust** — signed manifests. Works identically whether bytes come from a
   peer, a webseed, or a USB stick.
3. **Data** — BitTorrent v2 swarms, open to any standard client, with DHT and
   PEX for peer discovery and webseeds for cold-start availability.

## Next steps

- [Install Planula](install.md) on your platform.
- Follow the [quickstart](quickstart.md) to seed and fetch a model in two
  terminals.
- Read the [trust model](trust-model.md) before you run anything you did not
  pack yourself.
- [Run a node](self-hosting.md) and give other people a catalog to use.
