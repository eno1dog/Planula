# Changelog

All notable changes to Planula are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Pre-1.0, a minor bump may include breaking changes to the manifest schema; such
changes are called out explicitly.

## [0.1.0] — 2026-12-10

First public release: the whole loop, end to end.

### Security

- Manifest verification now rejects unsafe payload paths (control characters,
  `..`, absolute paths, drive letters) before the line-oriented `SHA256SUMS`
  digest is trusted, which closes a revision-collision forgery.
- `verify_directory` is fail-closed: symlinked payloads, escaping paths and
  files outside the signed file list are failures, not warnings.
- `get` recomputes pickle exec-risk from each file's extension instead of
  trusting the manifest's own flag, and validates the manifest shape before
  any bytes move.
- Publisher pinning fails closed: an empty, unreadable or corrupt pin store is
  an error rather than "no pins", and `verify` now enforces the same pin check
  as `get`. A changed key needs `--accept-new-key`.
- Catalog revocation and endorsement stores fail closed on unreadable or
  malformed data; revocation is per key, and a replacement key is reported as
  a rotation rather than a remediation.
- Torrent-to-manifest matching is one fail-closed comparison (btih/btmh and
  the file list), used by `get`, `catalog add` and `catalog verify`.
- Outbound fetches (catalogs, webseeds, manifests) pin the validated IP before
  connecting, refuse private/link-local targets for untrusted URLs, and refuse
  redirects into them.
- Web and daemon writes require a token; it is generated into `$PLANULA_HOME`
  with mode `0600` and reused across restarts. Write routes reject unknown
  fields, `Host`/`Origin` mismatches and non-JSON bodies.
- Daemon downloads are confined to an explicit download root; webseed serving
  opens with `O_NOFOLLOW`, re-checks the inode, and caps concurrent handlers.
- Writes are atomic (`fsutil`), with `safe_join` used for every catalog,
  snapshot and webseed path.
- The `/catalog/` mount publishes only `index.json`, `revoked.json` and the
  `manifests/`, `torrents/`, `verifications/` and `endorsements/` trees, and
  never a dotfile. A catalog is normally a git checkout, so the mount used to
  serve `.git/config` — often a remote URL with a token — and the operator's
  own notes.
- `planula daemon` requires its control token on loopback too, created on first
  use; a fresh machine previously ran the control API with no authentication.
- `planula web --no-token` is refused on a bind that other machines can reach,
  as the daemon already did. `/api/publish` reads the operator's files and
  `/api/get` writes the download root, and `--bind 0.0.0.0 --no-token` used to
  print a warning and serve anyway.
- A manifest only pins a publisher key after its signature, revision and keyId
  agree. Pinning first meant a manifest that failed its own consistency check
  left the attacker's key in `known_publishers.json`, which then rejected every
  genuine manifest from that org. `publisher.org` must be a non-empty name, so
  a `null` org can no longer become a pin that never matches.
- Manifest shape checks reject duplicate payload paths, non-hex digests,
  negative sizes, a non-string `magnet`/`torrentUrl`, a missing publisher
  pubkey, and a `publisher.org` that is not a name.
- Torrent matching also binds the torrent's BEP 19 url-list to the manifest's
  signed webseeds. Those URLs sit outside the infohash, so a swapped `.torrent`
  could point the transfer at a host the publisher never named.
- A fastresume blob no longer supplies trackers or peers: the torrent file is
  the authority for where a download announces.
- The web node re-checks the catalog's revocation list after a transfer, so a
  key revoked mid-download cannot leave a "verified" stamp behind.
- The verifier caps a manifest-declared JSON file at 32 MiB before parsing it,
  and the Ollama landing zone uses `safe_join` like the HF cache does.
- HTTP request bodies with `Transfer-Encoding: chunked` are refused; the size
  cap cannot be enforced without a `Content-Length`.

### Added

- `planula init`: a publisher key plus a local catalog in one idempotent step.
  `doctor`, the web UI's empty catalog and the packaging hints all point at it.
- Documentation site (`mkdocs.yml`, `docs/`) covering install, quickstart,
  publishing, self-hosting, and the trust model.
- Landing page and docs bundle for <https://planula.dev> (`web/`,
  `scripts/build_site.py`): one static page plus the manual under `/docs/`,
  built for Cloudflare Pages.
- Local badge SVGs (`docs/assets/badges/`) so the README renders without
  hosted badge services.
- Container image, Homebrew formula, systemd units, and a Caddy reverse-proxy
  example under `packaging/`.
- Release tooling: `scripts/check_release.py`, trusted-publishing workflow,
  build provenance attestations, CodeQL, OpenSSF Scorecard, Dependabot.
- Community files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`,
  `GOVERNANCE.md`, `MAINTAINERS.md`, `ROADMAP.md`, `CITATION.cff`, issue and PR
  templates.
- `planula --version` and `planula doctor` for install diagnostics.
- `planula catalog list [--json]` reads a local or served catalog and marks
  revoked keys.
- `planula status --json`, an id column, and `stop` accepting a unique id
  prefix.
- `python -m planula` as an entry point for containers without the console
  script on `PATH`.
- Standalone PyInstaller binaries per platform on each GitHub Release, with
  `SHA256SUMS.txt` and build provenance.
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

### Changed

- `planula web` reads as a tool now, not a landing page: one graphite
  surface set, a single accent for the current section and the primary
  action, and colour kept for state. The catalog is a labelled table with
  sizes right-aligned, icons are inline SVG, and the model drawer puts
  Install and Download above the verification report instead of at the end
  of it. Narrow layouts are rebuilt rather than shrunk.
- Project documents are grouped: governance, maintainers, roadmap, trademark and
  the release checklist live in `governance/`, and the root is down to the files
  GitHub reads by name. The v0.1 planning draft that used to be
  `ARCHITECTURE.md` moved to the private notes; it described a system that has
  since shipped and been redesigned.
- `planula --help` groups commands by task and lists them in the order they are
  needed.
- `planula doctor` runs the installed entry point (or `python -m planula`),
  not just module imports, and prints the next step that clears each warning.
- Asking `get` for a torrent the node already has attaches to the existing
  transfer; after `planula stop` it resumes from the pieces on disk. A
  different destination is refused with the path the node already uses.
- Verification verdicts persist across restarts and are scoped to the download
  path and revision they describe. A resumed transfer only shows a verdict for
  the same files.
- `pyproject.toml` uses PEP 639 license expressions and declares classifiers,
  keywords, project URLs, and a `dev` extra.

### Fixed

- Windows: manifest file paths are written with forward slashes. They
  were built with `str(Path)`, which yields `catmodel\\config.json`
  there, and the path validator rejects a backslash — so every manifest
  packed on Windows failed its own verification. The torrent file list
  is compared the same way now, so a torrent read back on Windows
  matches the signed manifest.
- A failed webseed health probe is retried after ten seconds instead of
  keeping the model marked down for a minute, and the last good value is
  served while the retry runs. One refused connection should not make a
  healthy mirror look dead until the cache expires.
- A health probe that fails with an empty message now reports the
  exception type instead of a blank note.
- The TOFU pin store is looked up in `$PLANULA_HOME` when a pin is read or
  written, not once when the module is imported. A process that sets the
  variable after import — a test suite, an embedding, a wrapper that switches
  homes — used to pin into the home it started with, so the next run saw a pin
  it never wrote and refused a genuine publisher.
- A model resolved through a catalog keeps its signed manifest beside the cached
  torrent, so fetching that cached torrent again still checks the publisher.
  Before, only a `manifest.json` in the same directory counted, and the flat
  cache cannot hold one per model, so the second download printed the
  unverified warning and meant it.
- `planula get org/model` against a catalog that is down says the catalog did
  not answer and that a `.torrent` or magnet from the same publisher needs no
  catalog, instead of `fetch failed: ... [Errno 61] Connection refused`.
- A magnet with no manifest lands in `~/.planula/downloads/<torrent name>`. The
  default destination used to be named after a `magnet-download` placeholder,
  which put the payload one directory deeper than any other source.
- `planula get 'magnet:?...'` works. The source check only looked at paths, so
  every magnet was refused with "no such file" even though the docs listed that
  form. A hybrid transfer added from a magnet is also re-keyed on its v1 hash
  once metadata arrives, so `status`, fastresume and `stop` see one transfer.
- `recover()` no longer renames resume data that belongs to a different
  download root (the resume directory is shared); it skips those blobs and
  reports how many at startup.
- A `None` or `bytes` path in `is_within` reads as outside the root instead of
  raising `TypeError`.
- A refused `--dest` no longer leaves an empty directory behind before the
  daemon rejects it.
- Long hints containing commands keep their paths on one line.

- `/api/catalog/<id>` reports a local verification only when its report names
  the revision being listed; it used to accept any report for that model id.
- The catalog listing is rebuilt under one lock, so concurrent unauthenticated
  requests cannot each re-verify every endorsement.
- Webseed health in `/api/catalog` probes the signed manifest's webseeds, not
  the unsigned index's copy.
- Cached remote torrents are keyed by revision as well as filename, so two
  catalogs using `torrents/model.torrent` no longer collide.
- The Homebrew formula is no longer inside the sdist, so its `sha256` can be
  filled without changing the digest it records; the `build` job now fails if
  the two disagree. Tag values reach the shell through `env:`, not `${{ }}`.
- `CHANGELOG.md` folds the unreleased section into `0.1.0` and dates it, since
  no tag has ever been cut, and `CITATION.cff` carries the same date.
- Docs corrected against the code: `daemon` has no `--token` and no unpinned
  control API, `endorse` has no `--allow-private-webseeds`, tokens are created
  on first use rather than on every bind, `PLANULA_DOWNLOADS` is daemon-only,
  `catalog init` does not create `torrents/`, `get` exits `2` on safety
  refusals, the HF snapshot id is 16 hex, and the systemd example enables one
  unit rather than two that conflict. `LICENSE-CATALOG` names the real
  repository and drops a deleted file from its scope table.

### Verified

- Two-terminal transfer of a real model (SmolLM2-135M-Instruct Q8_0 GGUF,
  144,811,072 bytes), byte-identical result and matching SHA-256.
- Hybrid-torrent interop with Transmission 4.1.4 as an independent client.
- Zero-copy HF-cache landing (`nlink=2`) and webseed-only completion at zero
  peers with a range-capable server.

[0.1.0]: https://github.com/eno1dog/Planula/releases/tag/v0.1.0
