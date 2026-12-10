# Changelog

All notable changes to Planula are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Pre-1.0, a minor bump may include breaking changes to the manifest schema; such
changes are called out explicitly.

## [Unreleased]

### Added

- Documentation site (`mkdocs.yml`, `docs/`) covering install, quickstart,
  publishing, self-hosting, and the trust model.
- Container image, Homebrew formula, systemd units, and a Caddy reverse-proxy
  example under `packaging/`.
- Release tooling: `scripts/check_release.py`, trusted-publishing workflow,
  build provenance attestations, CodeQL, OpenSSF Scorecard, Dependabot.
- Community files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`,
  `GOVERNANCE.md`, `MAINTAINERS.md`, `ROADMAP.md`, `CITATION.cff`, issue and PR
  templates.
- `planula --version` and `planula doctor` for install diagnostics.
- Standalone PyInstaller binaries per platform on each GitHub Release, with
  `SHA256SUMS.txt` and build provenance.

### Changed

- `pyproject.toml` uses PEP 639 license expressions and declares classifiers,
  keywords, project URLs, and a `dev` extra.

## [0.1.0] — 2026-11-15

First working release: the whole loop, end to end.

### Added

- **`pack`** — hybrid BitTorrent v1+v2 torrents with per-file SHA-256 Merkle
  trees, deterministic infohashes, explicit piece sizing, BEP 38 collections,
  repeatable webseeds, and a signed manifest (`manifest.json`, `SHA256SUMS`,
  `verification.json`).
- **Signed manifests** — Ed25519 over JCS-canonical JSON (RFC 8785) plus a
  sorted `sha256sum` payload; `revision` derived from the sums text and reused
  as the HF-cache snapshot id.
- **`keygen`** — publisher identity at `~/.planula/keys/publisher.json`, chmod
  `600`, with a stable `ed25519:sha256:` fingerprint.
- **`get` / `seed`** — libtorrent transfers from a `.torrent`, a magnet, or a
  catalog id, with live progress, resume data, direct peers, and seeding on by
  default.
- **`daemon` / `status` / `stop`** — persistent session over a loopback JSON
  API; downloads survive the CLI exiting, fastresume is saved continuously.
- **Verification suite** — signature + TOFU pin, license allowlist, exec-risk
  (pickle) detection, payload path safety, GGUF header sanity, safetensors
  header sanity, file-size drift, torrent btih cross-check, and a webseed range
  probe. Unavailable checks report `skip`, never a silent pass.
- **Landing zones** — zero-copy hardlinks into the Hugging Face cache layout,
  optional zero-copy Ollama import via `ollama create`, plus llama.cpp and
  LM Studio hints.
- **Catalog** — git-mirrorable directory (`index.json`, `manifests/`,
  `torrents/`, `revoked.json`, `verifications/`), local or HTTP source,
  publisher-key revocation, and `catalog verify` as the PR gate.
- **Community endorsements** — Ed25519 signatures binding
  `{modelId, revision, checksDigest}`, revision-scoped, revocation-aware,
  publisher self-endorsements excluded, `--min-endorsements` enforcement.
- **Web UI** — `planula web` serves a browser front door, an embedded daemon,
  and the catalog itself at `/catalog/`, with optional token auth on writes.
- **`webseed`** — a range-capable static server for self-hosted availability.

### Verified

- Two-terminal transfer of a real model (SmolLM2-135M-Instruct Q8_0 GGUF,
  144,811,072 bytes), byte-identical result and matching SHA-256.
- Hybrid-torrent interop with Transmission 4.1.4 as an independent client.
- Zero-copy HF-cache landing (`nlink=2`) and webseed-only completion at zero
  peers with a range-capable server.

[Unreleased]: https://github.com/planula-ai/planula/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/planula-ai/planula/releases/tag/v0.1.0
