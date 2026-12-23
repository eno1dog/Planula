# Changelog

All notable changes to Planula are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Pre-1.0, a minor bump may include breaking changes to the manifest schema; such
changes are called out explicitly.

## [Unreleased]

### Added

- **Stricter GGUF structural validation closes trailing-payload and polyglot
  gaps.** `gguf-format` now streams the container with llama.cpp's layout rules
  instead of reading only the 24-byte header: v2/v3 only; bounded metadata
  strings and arrays; unique keys and tensor names; valid ggml quantization
  types and block-size divisibility; sequential aligned tensor offsets;
  zero-valued metadata and tensor padding; and an exact file end after the
  tensor region. Appended executables, archives, scripts, inter-tensor gaps
  with hidden bytes, and malformed tensor records now fail while tensor
  payloads are never read wholly into memory.
- **Chat-template inspection catches malicious directives, including in GGUF
  metadata and with common obfuscation.** `chat-template` now fails — not
  merely advises — on clear malicious template content: Jinja SSTI/Python
  gadgets, dunder access, unknown Jinja calls/filters/tags, shell and
  PowerShell droppers, agent-hijack directives, encoded command payloads,
  hidden Unicode/control characters, active HTML, and external URLs/image
  beacons. Text is normalized through HTML entity decoding, Unicode NFKC,
  backslash-escape decoding, and quote/concatenation squashing; non-string
  template values and unsafe path references fail; every `*chat_template*`
  JSON key, standalone template file (`.jinja`, `.jinja2`, `.j2`, `.tmpl`,
  etc.), referenced path, and GGUF key (`tokenizer.chat_template`, named
  variants, `tokenizer.chat_templates`) is inspected. Missing templates still
  warn; unavailable content is still `skip`; unreadable or oversized sources
  are reported honestly.
- **New `runtime-hooks` check refuses `auto_map` and `trust_remote_code`.**
  A JSON config carrying a non-empty `auto_map` or truthy
  `trust_remote_code` fails with `runtime-hooks`, because those hooks make a
  loader fetch and execute repository code outside the signed weight files.
  Empty/false values pass; unavailable content is `skip`; unreadable or
  oversized configs are `warn`.
- **Content sniffing and code-artifact blocking close renamed-container and
  sidecar-code bypasses.** `exec-risk` now rejects shipped source, scripts and
  native binaries (`.py`, `.sh`, `.ps1`, `.so`, `.dll`, `.exe`, `.whl`, …) in
  addition to pickle-family formats. New `content-magic` sniffs every file's
  bytes: hidden executable/script/archive/pickle magic fails, and a GGUF or
  safetensors container renamed to a non-model extension is detected and
  structurally checked instead of skipping its format check. The suite is now
  17 checks.
- **Strict JSON parsing and safetensors math close parser-differential and
  malformed-header gaps.** All JSON readers (checks, manifests, catalogs,
  identity cards, endorsements, pins, daemon/web API bodies) reject duplicate
  keys and bracket nesting over 256 levels instead of keeping the last key or
  crashing with `RecursionError`. `safetensors-format` now validates every
  tensor's dtype table membership, shape dimensions, `shape × dtype_size`
  against `data_offsets`, and requires contiguous non-overlapping regions that
  tile the data area with no gaps or trailing bytes.
- **Standalone verification reaches local directories and Hugging Face cache
  snapshots.** `planula verify` and `python -m planula.verify` accept a local
  download root or the payload directory itself with `--manifest`, and
  `hf://org/model@rev` (a 16-hex Planula slot, 40-hex HF commit, or branch resolved
  through `refs/<branch>`) with a manifest from `--manifest` or a local
  `--catalog`. A shared content-layout layer maps signed torrent-relative paths
  to bytes without weakening confinement: local payloads still reject symlinks
  outright, while an HF snapshot accepts only leaf symlinks to regular files
  directly in that cache entry's own `blobs/` directory and rejects parent
  symlinks, links outside `blobs/`, dangling links, links to directories,
  tampered blobs and extra files. `torrent-match` remains an honest `skip` when
  libtorrent or a `.torrent` is absent, and `planula verify` gained `--no-pin`
  for parity with the standalone entry point.
- **Verification smoke tests cover the standalone module and release binaries.**
  CI installs the built wheel into a venv with only `pynacl` and `rfc8785`,
  asserts `libtorrent` is absent, and runs `scripts/verify_smoke.py` against a
  synthetic local download and an `hf://` snapshot landed by
  `install_to_hf_cache`. The release workflow runs the same fixture against
  every PyInstaller binary, and a unit test blocks `libtorrent` imports while
  running `python -m planula.verify`.

### Fixed

- **HF cache landing keeps a pack's signed upstream layout.** `get --runner hf`
  wrote snapshot paths by stripping the torrent wrapper only, ignoring a
  matching signed `upstream.path`. A pack taken from a repository subdirectory
  therefore landed at the snapshot root, and `hf://` verification looked under
  `upstream.path` and reported the files missing. Landing and verification now
  share one repo-relative mapping (and reject ambiguous collisions before
  writing anything).

### Security

- **An endorsement now binds the full manifest and the payload's identity card.**
  Schema-version-2 endorsements sign `{modelId, revision, manifestDigest,
  checksDigest, identityDigest}`. Before, an endorsement covered only the
  64-bit `revision` and the check digest, so two manifests ground to the same
  revision (about 2^32 work) looked like one release, and the signature said
  nothing about the structure or vocabulary the endorser read. Old
  schema-version-1 endorsements are now refused with an explicit error instead
  of being counted under the weaker binding. `planula get` and `planula verify`
  recompute the identity digest when the payload is local; the card is built
  only from signed `.gguf`/`.safetensors` files and a `tokenizer.json` the
  manifest lists, so an unsigned sibling file cannot change the verdict.
- **Signed freshness closes rollback and freeze without a CA.** New packs carry
  a publisher-signed `version` (per model, default `1`) and `expires` timestamp
  (default 90 days from `createdAt`; `--expires <N>d` or an ISO-8601 instant).
  Verification refuses an expired manifest before any pin or bytes are trusted,
  and the TOFU pin store keeps the highest `version` and `manifestDigest` seen
  for each model under that publisher. A replayed older version, a
  pre-freshness manifest after a versioned one, and two different manifests
  claiming the same version are refused. Legacy manifests without the fields
  still verify on a fresh store, but cannot be replayed once a versioned release
  has been seen. `--accept-new-key` resets the per-model history because the
  user explicitly replaced the trust anchor, and `--no-pin` still checks expiry
  but has no rollback memory. `catalog add` refuses to publish a reused version
  with different signed bytes, a lower version, or an unversioned manifest over
  a versioned one for the same publisher key.

## [0.1.0] — 2026-12-10

First public release: the whole loop, end to end. The tag, the release
assets and the PyPI upload are cut from this commit; until they exist,
`uv tool install git+https://github.com/eno1dog/Planula` is the install channel.

### Security

- **An upstream claim is checked, not taken on faith.** A manifest can name the
  Hugging Face revision its payload came from, but nothing compared that claim
  with the repository. `upstream-match` now asks Hugging Face for the commit's
  metadata and compares every signed file: LFS files by SHA-256 and size,
  non-LFS files by git blob id when the payload is on disk (size-only `warn`
  otherwise, because a size match is not a hash match). A missing file or a
  mismatch fails; an unreachable upstream is a `skip` and never a pass. The
  request uses the fixed `huggingface.co` API endpoint through the existing
  SSRF-filtered fetch path. `verify`, pack-time reports, and `catalog verify`
  run it by default; `--no-upstream-check` disables it.
- **A catalog entry must match the manifest it points at.** `get` resolved the
  requested `org/model` to a manifest and checked the signature, but never
  compared the signed `modelId`, revision or publisher key with what the index
  claimed. A hostile catalog could serve a different model's genuine, correctly
  signed manifest under the name you asked for, and every check would pass
  because the signature really was valid. `catalog verify` already made those
  comparisons; `get` did not. Both go through one `bind_entry()` now, and the
  refusal names both the model you asked for and the one that was signed.
- **`python -m planula.verify` checks a pack without libtorrent.** Two
  dependencies (`pynacl`, `rfc8785`), same checks, plain-text report — for the
  platforms where the engine has no wheel, and for a host where a full install
  does not belong. The `torrent-match` check cannot run there, so the output
  says which check was skipped instead of letting twelve of thirteen read as a
  clean sheet.
- **A flat single-file pack now gets its deep checks.** `verify` on a pack of
  one `.gguf` used to find no content directory (there is no wrapper directory
  to look for), so `payload-digest` and the format checks were skipped and a
  tampered single-file pack still exited 0. It now looks for the bare paths
  beside the pack.
- **The landing page shows the metaphor instead of only naming it.** A reef
  band under the hero grows on scroll: a larva settles at each spot, the colony
  extends from the sand, and bubbles and drifting planulae keep the water alive.
  The call to action closes with the same reef, already grown. It is inline SVG
  and CSS only, triggered when the band is actually on screen, and
  `prefers-reduced-motion` shows the finished reef without the fall or the
  growth.
- **The landing page makes the identity argument instead of linking to it.**
  A section below the checks names the two failures a signature cannot see, the
  measured reasons the obvious fixes do not work, and the five mechanisms with
  the assumption each rests on. An animated `identity --compare` shows the three
  verdicts in turn: `different` as a fact, `same` as agreement that is not proof,
  and `unknown` as a comparison that could not be made. Motion stops for
  `prefers-reduced-motion`, and the first run stays readable without it.
- **A page that argues the identity problem instead of asserting it.** "Model
  identity" (`docs/provenance.md`) covers the failures a signature cannot see,
  the measurements that rule out weight statistics and watermarks as fixes, the
  five mechanisms and the assumption each rests on, and what is still unsolved.
- **`planula identity` reads the container instead of the hash.**
  Structure (tensor names, shapes, types, architecture) and tokenizer
  (vocabulary, merges) are digested and comparable between two copies.
  `different` is a fact and catches a substitution that a valid signature would
  not; `same` is explicitly not proof, because a re-quantisation produces the
  same shapes and so does another fine-tune of the same base. Half a second per
  300 MB file, no reference database, no model run. Safetensors get their
  vocabulary from a `tokenizer.json` beside the weights, and a comparison that
  cannot be made — two container spellings, or no shared file names — reports
  `unknown` rather than inventing a `different`.
- **A pack can name the upstream revision it came from.** When the content
  sits in a Hugging Face cache snapshot, `pack` records `repoId`, `commit` and
  the relative path inside the snapshot in the signed manifest; `--upstream
  org/name@<commit>` does the same by hand. Branches move, commits do not, so
  this binds the signed bytes to an immutable revision of a named repository —
  the one part of "which model is this" that a digest cannot state.
- **First contact is now checkable out loud.** `planula keys fingerprint`
  prints a 24-digit safety number for a key, and `--all` shows every pin with
  its age. TOFU has no defence against a catalog that serves the wrong key on
  the first request — that is what TOFU means — so the honest design gives the
  user a number to compare over a second channel instead of asking them to
  trust a hex digest they will not read.
- **A manifest carries a full-strength identity and can be reproduced.**
  `revision` is 64 bits because it is a cache directory name; a mirror could
  grind a collision in it for about 2^32 work. `manifestDigest` is the SHA-256
  of the canonical signed body, so the identity an endorsement or a mirror
  comparison uses is 256 bits. `pack` also honours `SOURCE_DATE_EPOCH`, which
  makes two independent packs of one directory byte-identical — signature
  included — so "we both packed it and got the same bytes" is checkable rather
  than asserted.
- **A revocation is remembered.** The list is fetched from the catalog it
  defends against, so a catalog that changed hands could answer
  `{"revoked": []}` and a revoked key was valid again. Revocations seen on any
  previous run are kept in `$PLANULA_HOME/revocations.json`; a later list can
  add to them but never remove them. First contact can still hide a revocation
  — the docs say so rather than implying otherwise.

- **Webseeds are checked before libtorrent gets the torrent.** libtorrent's
  own `ssrf_mitigation` does not refuse an address literal: a manifest listing
  `http://127.0.0.1:11434/` was downloaded from loopback with the mitigation
  enabled. Every webseed URL in the torrent or magnet is now resolved against
  the same policy as `fetch`, and a private target is refused unless
  `--allow-private-webseeds` says the mirror is yours. A signed manifest can
  still be hostile, and the transfer engine is a second outbound client.
- **Torrent metadata is validated before the session sees it.** A file list
  Planula refuses (a `..` segment, a backslash, a drive letter, a control
  character) is now rejected before `add_torrent`, and a refused magnet is
  removed from the session. The previous order added first and validated
  second, so an unsafe torrent answered `500` while it kept running.
- First contact with a publisher is recorded with the source of the manifest in
  `known_publishers.json`, and `get` says so out loud with the fingerprint.
  TOFU can never decide the first key for you — whatever served the pack chose
  it — so the decision is now visible and auditable instead of implicit. A
  catalog that names itself after another org is still refused by the
  namespace binding; this covers the org it legitimately owns.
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
- The private-address opt-in for outbound fetches is now the address you typed,
  not a DNS answer. `http://10.0.0.5:7339/catalog/` and `localhost` work without
  a flag; a hostname that merely resolves privately is refused, so a catalog
  domain cannot turn a client into a proxy into its LAN. Redirects are pinned to
  the origin host, so a private catalog cannot bounce to the metadata service.
- An endorsement must name a report that actually hashed the payload; a verdict
  signed from a run that never touched the bytes is refused. `catalog add` also
  refuses a pack whose own `verification.json` reports a failure, and the web
  publish route is gated the same way.
- `publisher.org` must match the org prefix of `modelId`. A manifest could
  previously claim to be `acme/…` while naming a different publisher org, which
  is the impersonation the TOFU pin is meant to prevent.
- The daemon control token is attached only to loopback, to the node named in
  `$PLANULA_DAEMON`, or over TLS, and a redirect from the control API is
  refused instead of forwarding the token. `status --url http://<host>` used to
  send the shared secret in cleartext to whatever URL it was given.
- A download root that is, or contains, `$PLANULA_HOME` is refused: a torrent
  whose top-level directory was named `keys` could otherwise replace the
  publisher key, the TOFU pins and the control tokens.
- Every GitHub Actions `uses:` is pinned to a commit SHA, checked by
  `scripts/check_actions_pinned.py` in CI. The PyPI publish step previously ran
  from a mutable branch.
- Outbound fetches have one wall-clock deadline for every hop and body read,
  so a server that drips a byte just inside each socket timeout can no longer
  pin the calling thread forever.
- An IPv6 address is judged by the IPv4 it carries: NAT64
  (`64:ff9b::7f00:1`), 6to4, Teredo and IPv4-compatible forms are unwrapped
  and checked, because `is_global` treats some of them as public on some
  CPython releases.
- `webseed` uses the same Host allowlist, per-request deadline and pre-thread
  concurrency cap as `web` and `daemon`. A rebinding page previously got a
  same-origin view of every file under the served directory.
- Torrent metadata is checked by Planula before any byte is written: a file
  named with `..`, a backslash, a drive letter or a control character is
  refused when the metadata arrives, including for magnets.
- The publisher key is tightened to `0600` on load and the reason is printed;
  a signing key another local user could read is not a secret. A key that
  cannot be tightened is a refusal, not a silent warning.
- The catalog listing caps and type-checks the manifest's `webseeds` before
  probing them: a string field used to iterate per character and spawn a
  request per character on an unauthenticated GET.

### Added

- **A one-line install for the standalone binary.** `curl -fsSL
  https://planula.dev/install.sh | sh` detects the OS and architecture, fetches
  the release archive and `SHA256SUMS.txt`, refuses to install on a checksum
  mismatch, and installs atomically to `$HOME/.local/bin/planula` without sudo
  or profile edits. When `gh` is installed and authenticated it also verifies
  the build-provenance attestation (`--attestation` makes that mandatory,
  `--no-attestation` skips it). `--version`, `--dest`, and
  `PLANULA_RELEASE_BASE_URL` (a mirror, with a warning) are supported. The
  script lives at `web/install.sh` and is deployed as `/install.sh`; it has no
  release to install until the first tag exists.
- `--bind-interface DEVICE` on `get`, `seed`, `daemon` and `web` pins libtorrent
  to one network device: both `listen_interfaces` and `outgoing_interfaces`.
  Peers, the DHT and UDP trackers leave by that device or not at all, because
  libtorrent 2.x is force-always about interface settings. UPnP, NAT-PMP and
  LSD are switched off in this mode, and a device that does not exist refuses
  the start — libtorrent would otherwise come up listening on nothing and fall
  back to the default route, which is the leak the flag exists to prevent.
  The documentation says out loud what it does not cover (libtorrent's webseed
  fetches, Planula's own catalog fetches, DNS), and what an enforced boundary
  needs instead (a network namespace or a container). It is deliberately not
  called a kill switch, and Planula deliberately does not manage tunnels.
- `planula doctor --egress` contacts a public IP-echo service twice — once on
  the default route, once from a socket bound to `--bind-interface` — and
  compares the two addresses, because one number cannot show whether the
  binding changed anything. Opt-in, because it is a network call; on Linux a
  userspace bind needs `CAP_NET_RAW` and the check says so instead of
  pretending it ran.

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
  header sanity, file-size drift, payload digest, torrent btih cross-check, and a
  webseed range probe. Unavailable checks report `skip`, never a silent pass.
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

- **`planula web` defaults to port 7339, not 8080.** 8080 is qBittorrent's Web
  UI default, and Tomcat's and Jenkins' and most dev servers': a user running a
  torrent client got `Address already in use` on their first command. Planula's
  three defaults now sit together — 7337 daemon, 7338 webseed, 7339 web — and a
  bind failure names the port and the flag rather than printing `Errno 48`. The
  node also prints the peer port it actually bound, since that is the number
  `get --peer` needs and nothing was printing it. The shipped systemd unit,
  desktop entry, Caddyfile and Compose file moved to 7339 with it, so a proxy
  in front and the command behind it agree on one port.
- **`get --timeout` defaults to no cap and watches progress instead.** The old
  1800 s wall clock killed every transfer past roughly 5 GB on a home
  connection. A transfer that receives no new bytes for 10 minutes now stops
  with a diagnosis (`no peers`, `metadata never arrived`, or `peers but no
  data`), and because the daemon keeps working, the message says the transfer
  is still running there.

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
- UPnP/NAT-PMP port forwarding is on by default — that is what makes a swarm
  behind NAT work — but it now has `--no-upnp` on `get`, `seed`, `daemon` and
  `web` and is documented, instead of silently changing router state.
- `get --require-manifest` exits `1` when a transfer has no signed manifest,
  for automation that must not accept a bare torrent. Without it the unverified
  warning is unchanged.
- `--allow-pickle` now records the exec-risk check as WARN rather than FAIL, so
  the flag the CLI accepts can actually complete. It still refuses the pack
  unless the decision is explicit.
- `--allow-private-webseeds` is refused on a bind other machines can reach, and
  `get` refuses it when a daemon owns the transfer instead of silently ignoring
  it. It disables the SSRF guard for the whole node, not one command.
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

- The catalog listing stamped its cache *before* building it, so any build
  slower than the 5 s TTL expired on arrival and every request rebuilt the
  whole listing under the lock. At a few thousand entries that queued readers
  until the node answered 503.
- A first-run node with an empty catalog told a *downloader* to publish
  something. The empty state now says there is no public catalog yet and gives
  both paths: add a pack you built, or point at a catalog someone gave you.

- SIGTERM no longer deadlocks the daemon. The signal handler called
  `request_shutdown()`, which takes the same lock the main thread holds while
  pumping alerts; the handler now sets a flag and the loop acts on it, so the
  resume data the handler exists to save is actually written.
- A non-ASCII `X-Planula-Token` is a `401`, not an unauthenticated traceback.
  `secrets.compare_digest` raises `TypeError` on non-ASCII `str`, and that call
  sat outside the handler's `try`.
- A token file that exists but cannot be read is a refusal to start, not "no
  token". Collapsing `EACCES` into "absent" produced a node that authenticated
  nothing. An empty token file is reported by name instead of spinning the
  create loop.
- Catalog and manifest parsing share one duplicate-key-rejecting parser. A
  catalog manifest was read with a plain `json.loads`, so the same bytes were
  two different signed documents depending on which path verified them.
- `planula verify --content <file>` exits `2` with a sentence instead of
  raising when the path is not a directory.
- A signed manifest with `schemaVersion: true` is rejected. `True == 1` in
  Python, so a bool passed the `!= 1` check.
- The exec-risk extension list covers `.hdf5`, `.keras`, `.model` and `.sav`
  as well as the pickle spellings.
- Publisher key paths are resolved when they are used, not at import, so a test
  suite or an embedder that sets `$PLANULA_HOME` after import no longer signs
  with — or creates — the real key in the developer's home.
- `*.torrent` is ignored by git and Docker. A sample pack was protected only by
  its parent directory's name, so a renamed fixture would have been committable.
- Payload symlink detection in `verify_directory` ran on the path `safe_join`
  had already resolved, so it could never fire. It now tests the name as
  written.
- Reading the process umask is serialised. Two interleaved writers could leave
  it at zero, making every directory created afterwards world-writable.
- `$PLANULA_DOWNLOADS` is honoured by the CLI, not only by the daemon.
- `--accept-new-key` prints a warning when it actually re-pinned a changed key,
  instead of the same success line as a routine verification.
- A failed verification or check now says the bytes remain in the download
  directory, instead of "files will not be installed" while they sat there.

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
