# Changelog

The canonical changelog is
[CHANGELOG.md](https://github.com/eno1dog/Planula/blob/main/CHANGELOG.md).
It follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Pre-1.0, a minor
release may change the manifest schema; when it does, the entry says so.

## Unreleased

- `planula init` sets up a publisher key and catalog in one idempotent command;
  `doctor` and the empty catalog point at it.
- Hardening pass across the trust chain: fail-closed pin/revocation stores,
  path validation before the revision digest, exec-risk recomputed from the
  file extension, one fail-closed torrent/manifest comparison, SSRF-pinned
  fetches, and token-gated writes on the local HTTP surfaces.
- Documentation site, container image, Homebrew formula, systemd units, and a
  Caddy example.
- Landing page and docs bundle for planula.dev (`web/`,
  `scripts/build_site.py`).
- Release automation: trusted publishing, build provenance, CodeQL, OpenSSF
  Scorecard, Dependabot.
- `planula --version` and `planula doctor`.
- PEP 639 license metadata and a proper `dev` dependency group.

## 0.1.0 — 2026-11-15

The whole loop, end to end.

- `pack`: hybrid BitTorrent v1+v2 torrents with per-file SHA-256 Merkle trees,
  deterministic infohashes, explicit piece sizing, repeatable webseeds, and a
  signed manifest (`manifest.json`, `SHA256SUMS`, `verification.json`).
- Ed25519 signatures over RFC 8785 canonical JSON and a sorted `sha256sum`
  payload; `revision` derived from the sums text and reused as the HF-cache
  snapshot id.
- `keygen`, `seed`, `get`, `daemon`, `status`, `stop`, `webseed`, `web`,
  `verify`, `endorse`, `info`.
- Verification suite: signature and TOFU pin, license allowlist, exec-risk
  detection, payload path safety, GGUF and safetensors header checks, file-size
  drift, torrent btih cross-check, and a webseed Range probe.
- Zero-copy landing into the Hugging Face cache, optional Ollama import, and
  llama.cpp / LM Studio hints.
- Catalog: `init`, `add`, `verify`, `revoke`, local or HTTP source, publisher
  key revocation, and community endorsements.
