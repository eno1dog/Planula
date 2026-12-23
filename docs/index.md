---
title: Docs
---

# Planula

**A tool for moving open-weight models over BitTorrent, with a signature you
can check. Every download founds a reef.**

A planula is the tiny free-swimming coral larva that lands somewhere new and
founds an entire reef. The tool does the same for a model release: download it
over a BitTorrent v2 swarm, verify it against the publisher's signed manifest,
land it in the tools you already use, and keep seeding so the next person has
someone to download from.

Planula is not a hub and not a network. It ships no models and no catalog of
record. Point it at a catalog you trust; host that catalog on a laptop if you
like.

`planula` is not on PyPI yet, so install from the repository:

```bash
uv tool install git+https://github.com/eno1dog/Planula
planula doctor
planula init        # publisher key + local catalog, idempotent
planula web         # UI on http://127.0.0.1:7339
```

Once 0.1.0 is published the first line becomes `uv tool install planula`. If
you want no Python at all, the standalone binary has a one-line installer:

```bash
curl -fsSL https://planula.dev/install.sh | sh
```

It verifies `SHA256SUMS.txt` before installing and checks the build-provenance
attestation when `gh` is available; it needs a tagged release to exist first.
The [install guide](install.md) covers pip, Docker, the release binary, and
working from a checkout.

## The problem it solves

A 70 GB model is usually pulled from one host, over one HTTP connection, at the
exact moment everyone else wants it. That is slow on release day, expensive for
whoever pays the egress bill, and fragile when the host rate-limits, deplatforms,
or disappears.

Torrenting fixes the bandwidth and availability problems. Redistribution is a
license question, not a piracy one: Apache-2.0, MIT and BSD allow it outright,
and Llama, Gemma and Qwen allow it with conditions. Planula refuses licenses
that are not on an SPDX allowlist, and requires `--allow-restricted` plus the
upstream LICENSE and NOTICE before it will pack a conditional one. The license
is a required manifest field, a license outside that list is refused, and seventeen checks run
between the swarm and your disk.

## What you get

| | |
|---|---|
| **Signed manifests** | Ed25519 over RFC 8785 canonical JSON plus a sorted `sha256sum` payload. Signed `version`/`expires` fields refuse expired releases and rollbacks against a per-model high-water mark. The signature is the trust root, not the host. |
| **BitTorrent v2 hybrid torrents** | Per-file SHA-256 Merkle trees verify every 16 KiB block; hybrid v1+v2 keeps Transmission and aria2 in the swarm. |
| **A verified landing zone** | Zero-copy hardlinks into the Hugging Face cache, optional zero-copy Ollama import, plus llama.cpp and LM Studio paths. |
| **Seeding by default** | `planula get` keeps seeding when it finishes. A daemon keeps transfers alive between commands and resumes from fastresume. |
| **A catalog you can mirror** | Plain JSON and `.torrent` files, served by `planula web` or any static host. CC0 metadata, so mirroring needs no permission and a mirror is as authoritative as the original. |
| **A verification suite** | Signature, signed freshness/rollback, license, exec-risk files/code artifacts, path traversal, content-magic sniffing (renamed containers and hidden executables), streaming GGUF structure (including trailing-payload and padding checks), safetensors shape/dtype/offset validation, strict JSON parsing, chat-template safety scanning, runtime code-hook checks (`auto_map` / `trust_remote_code`), file sizes, payload digest, torrent btih, upstream commit match against Hugging Face, webseed range probes. Also runs as `python -m planula.verify` on a local directory or cached `hf://org/model@rev` snapshot without libtorrent. |
| **Identity, not just a hash** | `planula identity` reads the container — tensor names, shapes, quantisation, vocabulary — and compares two copies. A `different` verdict is a fact; `same` is not proof of the same weights. Reproducible packs, a 256-bit manifest digest, and a signed upstream commit checked against Hugging Face back it up. [Why this is hard](provenance.md). |
| **Community endorsements** | Ed25519 signatures binding `{modelId, revision, manifestDigest, checksDigest, identityDigest}`: a second key saying it ran the checks on these exact bytes and read this structure and vocabulary. What a given key is worth is your call; `--min-endorsements` turns it into a gate. |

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

Three parts, and you can replace any one of them:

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
- Read [Model identity](provenance.md) for the failures a signature cannot see,
  the measurements that rule out the obvious fixes, and what is still unsolved.
- [Run a node](self-hosting.md) and give other people a catalog to use.
