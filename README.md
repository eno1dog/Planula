# Planula

**Open-weight AI models, distributed by swarm. Every download founds a reef.**

A planula is the tiny free-swimming coral larva that lands somewhere new and
founds an entire reef. Planula the tool does the same for open-weight AI
models: download them over BitTorrent v2 swarms, verify them against signed
publisher manifests, land them in the tools you already use, and keep
seeding so the swarm grows with every download.

## Install

```bash
uv tool install planula   # or: pip install planula
```

## Quick start

```bash
planula keygen                       # one-time publisher identity (ed25519)
planula pack ./model-dir --name acme/mymodel --license Apache-2.0
planula seed acme__mymodel.planula/mymodel.torrent --save-path .

# second machine (or second terminal):
planula get acme__mymodel.planula/mymodel.torrent --peer 192.168.1.10:6881
```

Downloads verify against `manifest.json` (JCS-canonical JSON + sha256sum
text, both ed25519-signed), land in the Hugging Face cache layout
(zero-copy hardlinks), and keep seeding by default.

## How it works

- **BitTorrent v2 hybrid torrents** — per-file SHA-256 Merkle trees verify
  every 16 KiB block as it arrives; hybrid v1+v2 keeps every client in the
  swarm (Transmission/aria2 still can't do pure v2).
- **Signed manifests are the trust root** — not the host, not the swarm.
  Publisher keys are pinned on first use (TOFU); a key change aborts loudly.
- **Webseeds are the floor, never the trust root** — R2/any static host
  keeps torrents alive at zero peers; per-file SHA-256 detects tampering.
- **Universal landing zone** — one download, zero duplicate bytes: HF cache
  (transformers), Ollama (generated Modelfile), LM Studio (`lms import`),
  llama.cpp (raw path).
- **Seeding on by default** — `--no-seed` if you must.

## Reference documentation

See `docs/reference/` for the full research set (protocol internals, trust
design, competitive landscape, legal analysis, seeding economics, and the
build plan).

License: Apache-2.0 (code). Catalog metadata: CC0-1.0.
