# Trust model

Planula separates three questions that are usually tangled together:

1. **Discovery** — which model do I want, and where is it?
2. **Integrity and provenance** — are these the bytes someone signed?
3. **Judgement** — is this model good, safe to run, and what I think it is?

The catalog answers the first. Signed manifests answer the second. Nothing
answers the third for you; endorsements and the catalog's provenance fields are
inputs, not verdicts.

## What a signature proves

A manifest is signed with the publisher's Ed25519 key. Verification proves:

- the manifest bytes are exactly what the key holder signed;
- the file list, sizes, hashes, infohash, license, and magnet have not changed
  since signing;
- the key ID in the manifest is the hash of the public key it carries.

It does **not** prove that the publisher is honest, that the weights are safe to
load, or that the license claim is true. A signature is an identity, not a
character reference.

## A hash is an equality operator

`sha256(a) == sha256(b)` means one thing: the bytes are the same. It is not a
statement about what those bytes *are*. Two failures get conflated because of
that, and they need different answers:

- **Substitution.** The signature is valid and by the right key, and the weights
  are not the ones the model's name promises. Every check that compares a hash
  to a hash passes. A re-quantisation, a fine-tune passed off as the base, a
  checkpoint from an earlier or later training run — all of them sign perfectly.
- **Impersonation.** The key is not the one that name belongs to. Hashing cannot
  see this either; pinning is what addresses it (below).

The identity of a model is three things — a name, a digest, and a history — and
a digest is only the middle one. Planula does four things about the rest, all of
them cheap, none of them a proof:

1. **Packing is reproducible.** With `SOURCE_DATE_EPOCH` set, two people packing
   the same directory produce byte-identical `.torrent`, `SHA256SUMS` and
   `manifest.json`, signature included. That turns "we both packed it" into
   something you can check rather than something you are told, and agreement
   between independent packers is evidence that needs no trust in any one of
   them. Without the variable the clock lands in the signed body and every pack
   differs, which is why the variable exists at all.
2. **A manifest has a full-strength identity.** `revision` is
   `sha256(SHA256SUMS)[0:16]` — 64 bits, because it is also a cache directory
   name. That is enough to name a slot and not enough to be an identity: 2^32 of
   grinding finds a collision. `manifestDigest` is the SHA-256 of the canonical
   signed body, so the thing an endorsement or a mirror comparison rests on is
   256 bits.
3. **A pack can name its upstream revision.** When the payload came from a
   Hugging Face cache snapshot, the manifest records `repoId`, `commit` and the
   path inside it; `--upstream org/name@<commit>` does the same by hand. A branch
   moves and a commit does not. This is the field that answers "which revision of
   which repository", and no digest can answer it. `verify` checks the claim
   against Hugging Face's commit metadata (`upstream-match`): LFS files by
   SHA-256 and size, non-LFS files by git blob id when the payload is present.
4. **The container can be read.** `planula identity` digests each model file's
   **structure** (every tensor's name, shape and type, plus the declared
   architecture) and its **tokenizer** (vocabulary and merge table), and
   `--compare` says whether two copies agree.

The asymmetry in (4) is the reason it is stated this way everywhere it appears:
`different` is a fact — these are not the same model, whatever the file names
say, and a payload with the right shapes and someone else's tokenizer is a
substitution no signature would have caught. `same` is not proof. A
re-quantisation produces the same shapes, and so does a different fine-tune of
the same base.

There is no offline check that proves a model *is* the model it claims to be,
and the published proposals for one do not hold up: weight statistics cannot
separate a substitute from a re-quantisation (0.998 against 0.9945, measured),
behavioural watermarks separate families rather than releases, and there is no
reproducible build of a training run for attestation to sign. So a lineage claim
has to come from a witness you already trust, and the job here is to make each of
those comparisons possible and cheap.

[Model identity](provenance.md) is the long version: the failures in detail, the
measurements behind that paragraph, and the assumption each mechanism rests on.

## Two signed payloads

`pack` signs two things with the same key:

1. **JCS-canonical JSON** (RFC 8785) of the manifest with the `signatures` field
   removed. Canonicalisation is not hand-rolled: key order, number formatting,
   and string escaping follow the RFC so that every implementation hashes the
   same bytes.
2. **A sorted `sha256sum` text** — one `<sha256>  <path>` line per file, sorted
   lexicographically by line so the output is byte-for-byte what `sha256sum`
   prints for the same tree. This is verifiable with ordinary `sha256sum -c`
   tooling, which means the integrity claim survives even if Planula does not.

The `revision` is `sha256(sums text)[0:16]`. Identical file sets produce the
same revision on every machine, and that value is also the Hugging Face cache
snapshot id. It is 64 bits on purpose and it is a directory name, not an
identity; `manifestDigest` is the 256-bit digest of the signed body, and it is
what a comparison should use.

Because a line-oriented digest can be forged with a filename containing a
newline, payload paths are validated *before* the digest is trusted: no control
characters, no `..` or empty segments, no absolute paths, no backslashes or
drive letters. `check_shape()` rejects those in every manifest that is
verified, which is what makes the digest injective.

The revision is a claim about **bytes**. The license, webseeds, magnet,
description and publisher key are covered by the manifest signature but are not
part of the revision, so an endorsement binds the payload, not the sales pitch.
Read those fields from the signed manifest and treat a revision match alone as
"same files", not "same offer".

## Keys and pinning

A manifest carries the publisher's public key and a key ID. On first use,
Planula pins the key for that publisher (trust on first use, TOFU). Later
manifests from the same publisher must use the same key.

- **First contact** pins the key automatically. There is nothing to compare it
  to yet, which is the honest description of TOFU: for a publisher you have
  never seen, the first key that arrives *is* the identity. Compare
  fingerprints out of band when the stakes are high.
- A **changed key** is a hard failure in `get` and in `verify`, not a warning.
  `--accept-new-key` is the deliberate override, and it says in one flag that a
  human decided this rotation is real.
- `planula keys fingerprint` prints a 24-digit safety number (about 80 bits)
  for your key or a pinned org's. Compare it over a channel the key did not
  arrive on — a call, the publisher's site, a signed release note. That
  comparison is the only part of TOFU that is not a promise.
- The pin store is `$PLANULA_HOME/known_publishers.json`. Back it up. A store
  that exists but is empty or unparseable is treated as *corruption*, not as
  "no pins": failing open there would silently re-pin whichever key arrived
  next.

A catalog can also **revoke** a key. Revocation is checked before bytes move:
`get` on a revoked publisher exits early, and `verify` fails. If the revocation
list cannot be read — a 403, a parse error, a timeout on a remote catalog — the
lookup fails closed rather than assuming the list is empty.

The list is served by the same catalog it defends against, which is a real
limit and not a small one: a catalog that changes hands can answer
`{"revoked": []}`. So every revocation a client has seen is kept in
`$PLANULA_HOME/revocations.json`, and a later list can add to that memory but
never take anything away — an empty or deleted `revoked.json` does not restore
a key you already know was revoked. What it does not fix is first contact: a
catalog you have never met can hide a revocation, and no signature on the list
would help unless you already trust a key to sign it. Assume revocation works
for catalogs you keep using, not for ones you just met. Revocation is not
retroactive for bytes already on disk; it stops new installs through a catalog
that carries the revocation list. It is also per key: a revoked publisher can
mint a new key, which is a rotation, not a remediation, and the new key starts
with no endorsements.

Pinning decides *who* you are talking to. It says nothing about whether the
bytes are the model the name promises; that gap and what can be done about it
are in [A hash is an equality operator](#a-hash-is-an-equality-operator).

## Freshness and rollback

A valid signature does not say *when*. A mirror that keeps serving yesterday's
correctly signed manifest, or a publisher that stops publishing, would otherwise
freeze a client on an old release forever. New manifests carry two
publisher-signed fields:

- `version` — a positive integer release sequence for that `modelId`. Bump it on
  every release; `pack` defaults to `1`.
- `expires` — a timezone-aware ISO-8601 timestamp. `pack` defaults to 90 days
  after `createdAt` (`--expires <N>d` or an explicit timestamp). Because it is
  derived from `createdAt`, reproducible packs stay reproducible.

Verification refuses an expired manifest before pinning a key or accepting
bytes. The TOFU pin entry also remembers, for each model under that publisher,
the highest `version` and the `manifestDigest` it was seen with:

- a lower `version` than the remembered high-water mark is refused as a
  rollback;
- the same `version` with a different `manifestDigest` is refused as a
  substitution — two different signed documents cannot both be release 3;
- a pre-freshness manifest (no `version`/`expires`) still verifies on a fresh
  store, but once a versioned release has been seen for that model, an
  unversioned manifest is refused rather than allowed to bypass the check.

The high-water mark is per model and lives in the same `0600` pin store as the
key; a corrupt or tampered version history fails closed, like a corrupt pin.
`--accept-new-key` rotates the key and starts a fresh version history because the
user explicitly replaced the trust anchor. `--no-pin` still enforces `expires`,
but without a pin store there is no rollback memory. Neither field defends
against first contact being an already-old manifest: it bounds the damage
(expiry) and detects a downgrade on every later contact, which is the Debian
`Release` file model without a CA.

## What the transport is allowed to do

Peers, trackers, webseeds, and the catalog are untrusted transport. Any of them
may be wrong, malicious, or simply stale. They can:

- serve different bytes — caught by per-file SHA-256 and BEP 52 Merkle roots;
- serve a different `.torrent` — caught by comparing the torrent's v1 btih (or
  v2 btmh when the magnet carries one) *and* its file list against the signed
  manifest; a magnet with neither hash is a failure, not a pass;
- lie about a webseed — caught by a Range probe and a size cross-check;
- refuse to serve anything — a liveness problem, not a trust problem.

The one thing transport cannot do is change what a verified manifest says. That
is why a mirror is safe and why the catalog does not need to be trusted.

## The check suite

Every stage where bytes exist can run the same checks. `pack` writes the report;
`verify` re-runs it; `catalog verify` runs what it can without the payload.

| Check | What it catches |
|---|---|
| `signature` | Tampered or unsigned manifests, wrong key, bad key ID. |
| `freshness` | Expired `expires` timestamps; a lower signed `version` than the pinned high-water mark; a different `manifestDigest` claiming the same version; a pre-freshness manifest replayed after a versioned one. `skip` only for a legacy manifest on a fresh store. |
| `license` | SPDX id off the allowlist, or a restricted license without the required files. |
| `exec-risk` | Pickle-family files (`.bin`, `.pt`, `.pkl`, …) and shipped source/scripts/native binaries (`.py`, `.sh`, `.so`, `.exe`, `.whl`, …) that execute code on load or import. `get` recomputes this from the file's real extension rather than trusting the manifest's own flag, and refuses unless `--allow-pickle`. |
| `payload-paths` | `..`, absolute paths, NUL bytes, drive letters, symlinks that escape the download root, and similar path smuggling. `get` enforces this *before* landing bytes, not only in the report. |
| `format-labels` | The manifest's `format` label disagrees with the file's extension (or is missing). Labels never choose which deep checks run — the extension does. |
| `content-magic` | File contents are sniffed, not just extensions: executable/script/archive/pickle magic in any file fails, and a GGUF or safetensors container renamed (for example to `.dat`) is detected and structurally checked instead of skipping its format check. |
| `gguf-format` | Wrong magic, unsupported version (only v2/v3), malformed or duplicate metadata, invalid tensor names/dimensions/types, wrong quant block sizes, gaps or overlaps in tensor offsets, non-zero alignment padding, truncation, and trailing bytes or polyglot payloads. Validated by streaming the metadata and tensor records against llama.cpp's layout rules; tensor payloads are never read into memory. |
| `safetensors-format` | Hostile header sizes, duplicate JSON keys, unknown dtypes, invalid shapes, shape/dtype byte spans that disagree with `data_offsets`, out-of-bounds/overlapping regions, gaps, and trailing bytes after tensors. |
| `json-format` | Config or tokenizer JSON that does not parse, repeats a key (parser differential), or exceeds the bounded nesting depth. |
| `file-sizes` | Manifest/reality drift. |
| `payload-digest` | The bytes on disk are not the bytes the signed file list describes — including a file inside the signed tree that the manifest never names. `skip` when there is no content directory; `get` records a pass only for bytes it hashed itself. |
| `chat-template` | Static, fail-closed inspection of every `*chat_template*` JSON key (including nested keys and path references), standalone template files (`.jinja`, `.jinja2`, `.j2`, `.tmpl`, `.tpl`, etc.), and GGUF metadata (`tokenizer.chat_template`, named variants, `tokenizer.chat_templates`). Normalizes HTML entities, Unicode compatibility forms, backslash escapes, and quote/concatenation obfuscation; rejects dunder access, unknown Jinja calls/filters/tags, dangerous file-loading tags, SSTI/Python gadgets, shell or PowerShell droppers, agent-hijack directives, encoded payloads, hidden Unicode, active HTML, and any external URL/beacon. Non-string template values are suspicious failures; unreadable/oversized sources warn rather than pass; warns when a template is absent. |
| `runtime-hooks` | Non-empty `auto_map` or truthy `trust_remote_code` in a JSON config — hooks that make a loader fetch and execute code from the repository, outside the signed weights. Unavailable content is `skip`; unreadable or oversized configs are `warn`, never a silent pass. |
| `torrent-match` | A catalog torrent that does not match the signed manifest: btih/btmh and the file list are compared, and "no hash in the magnet" is a failure. |
| `upstream-match` | A signed `upstream` claim that disagrees with Hugging Face's metadata for that commit. Unreachable or absent upstream is `skip`; non-LFS files without the payload are `warn`, not a hash pass. |
| `webseed-floor` | A webseed that is dead, ignores Range, or serves the wrong root. |

A check that cannot run is `skip`, never a silent pass. `verify` exits `1` on
any failure. This is the rule that keeps the suite honest when a payload is not
present, a host is down, or a format is unfamiliar.

Three content checks deserve their exact limits stated:

- **GGUF validation follows the loader, not the model.** The parser enforces
  v2/v3 headers, bounded metadata strings/arrays, unique keys and tensor names,
  the current ggml quantization table, block-size divisibility, sequential
  aligned tensor offsets, zero padding, and an exact file end. It does not load
  or evaluate weights and cannot tell whether a structurally valid model is
  backdoored; the signed hashes prove the bytes are the publisher's bytes.
- **Chat-template scanning is a static heuristic, not a sandbox.** The rules
  target concrete attack shapes observed in malicious model packs (Jinja
  introspection chains and unknown calls/filters/tags, PowerShell/curl/wget
  droppers, agent-hijack wording, encoded/entity/concatenation obfuscation,
  bidi/tag/invisible characters, active HTML, and external URLs/beacons).
  Ordinary ChatML, Llama, Mistral, and tool-call templates pass, but a
  determined attacker can still phrase prose past any static check, and the
  template still runs in whatever chat stack consumes it.
- **Magic sniffing and strict JSON close known bypasses, not every loader
  differential.** Content magic catches renamed containers and obvious
  executables; JSON parsing rejects duplicate keys and deep nesting so two
  parsers cannot disagree on the checked document. A valid container and clean
  config still do not prove the weights are benign.
- **Runtime hooks are refused, not inspected.** `auto_map` and
  `trust_remote_code` point a loader at Python fetched with the repository,
  which the manifest's signed file list does not turn into trusted code simply
  by carrying a valid signature. A pack that needs custom modeling code must
  ship it under a separate review path rather than pass `verify`.

Two consequences worth stating plainly:

- **Format checks follow the file, not the label.** A file named `w.gguf` is
  parsed as GGUF whatever its `format` field claims. If the label disagrees with
  the extension the report carries a failure, because the label is the only
  thing a reader sees in a table.
- **`verified` is a claim about the directory.** Extra files inside the signed
  top-level tree, symlinked payload files, and paths that resolve outside the
  download root are mismatches. A directory that verifies is the manifest's
  file list and nothing else. One shared content-layout layer applies this to
  local downloads (including a payload directory whose torrent wrapper is
  stripped) and to Hugging Face cache snapshots, where the cache's usual leaf
  symlinks are accepted only when they resolve to regular files directly in that
  model entry's own `blobs/` directory; parent symlinks, links outside `blobs/`,
  dangling links and links to directories fail. `get --runner hf` writes that
  same repo-relative layout, including a matching signed `upstream.path`, so an
  `hf://` verification maps the landed snapshot back to the signed files. The
  standalone `python -m planula.verify` runs the same layout and digest checks;
  where libtorrent or a `.torrent` is absent, `torrent-match` is reported as a
  skip instead of a pass.

## Endorsements

An endorsement is a separate Ed25519 signature (schema version 2) over
`{modelId, revision, manifestDigest, checksDigest, identityDigest}` by someone
other than the publisher. It says: for this signed manifest, at this revision,
with this check result and this payload structure/vocabulary, I vouch for it.

- It cannot be replayed onto another revision, another manifest with the same
  64-bit revision (the 256-bit `manifestDigest` differs), another check
  outcome, or a payload whose identity card differs. When the payload is on
  disk, `get` and `verify` recompute the card and refuse a mismatch. Old
  schema-version-1 endorsements are refused with an explicit error rather than
  counted under the weaker binding.
- Publisher self-endorsements do not count, and "self" is decided by the key ID
  computed from the public key — never by the optional `publisher.keyId` field,
  which a publisher can simply omit.
- Revoked endorser keys stop counting.
- One endorsement per key per model; the count also reports how many distinct
  orgs those keys claim, because `org` is self-asserted text and one person can
  mint many keys.
- `endorse` will not create a key for you. If you have no publisher key it stops
  and tells you to run `planula keygen` — a gate that counts keys minted by the
  gate's own caller is not a gate.

Endorsements are advisory. `--min-endorsements N` makes them a gate when you
want one, and it fails if fewer valid endorsements exist. Popularity is not
integrity.

## What your own node refuses

A node serves two different audiences, and the local HTTP surface is where that
gets dangerous: a page you visit in another tab can issue cross-origin requests
to `localhost` even though it cannot read the responses, and DNS rebinding can
make an attacker's hostname resolve to your loopback address.

- Writes require `Content-Type: application/json` (so a plain HTML form or a
  `text/plain` simple request cannot reach a handler), a `Host` header that
  matches the configured bind, and a bearer token from
  `$PLANULA_HOME/web.token` (mode `0600`) on **every** bind. Loopback is not an
  exemption: the shipped unit runs `--bind 127.0.0.1` behind a public proxy.
  `--no-token` is an explicit, warned opt-out. `OPTIONS` is refused, and no CORS
  headers are sent.
- A daemon requires the same token off loopback, and every mutating route is
  checked, not just `get`/`publish`. On loopback it requires the token if one is
  already on disk (the CLI sends it automatically), so a local UI and the CLI
  agree about who may write.
- URLs that come from a manifest or a catalog are fetched through a policy that
  refuses loopback, private, link-local and cloud-metadata addresses, and
  refuses redirects into them. `--allow-private-webseeds` is the explicit,
  documented opt-out for local testing. URLs you type yourself are yours to
  choose.

## Non-goals

Planula explicitly does not provide:

- **Confidentiality.** BitTorrent swarms are public. Your IP is visible to peers
  and trackers unless you take steps outside Planula. There is no anonymity
  layer, and adding one is not on the roadmap.
- **Model safety.** A signed model can still be a bad model, a backdoor, or a
  license violation. Verification checks structure and integrity, not intent.
- **License enforcement.** The SPDX field is metadata and a pack-time gate. It
  is not DRM, and Planula does not phone home to check terms.
- **Hosting.** Planula distributes pointers, manifests, and torrents. It does
  not host weights.
- **A trusted catalog.** The catalog is a convenience. If it disappears, the
  manifests and torrents you already have still work.

## Known limits of a self-hosted node

Three are worth knowing before you put `planula web` behind a public proxy:

- **The catalog listing is unauthenticated work.** `/api/catalog` reads the
  index and every manifest, and verifies every endorsement for every model.
  The result is cached for five seconds and rebuilt under one lock, so the cost
  is bounded per five seconds rather than per request — but a large endorsement
  store still makes that one rebuild expensive. Keep it small or put the node
  behind a cache.
- **One thread per connection, capped at 128.** A client that keeps that many
  connections open, sending only enough to stay alive, gets a 503 for everyone
  else until they close. The cap is a backstop against runaway threads, not a
  defence against a deliberate flood; terminate at a proxy that limits
  connections per address.
- **A failed download is not deleted.** libtorrent writes payload files at
  their final paths while the transfer runs, so a manifest or check failure
  stops the *landing* step (HF cache, Ollama) but leaves the bytes in the
  download directory. `get` says where they are; treat that path as untrusted
  until `planula verify --content` passes on it. A staging directory would
  remove the distinction, but it also doubles peak disk use for a 70 GB model.
- **A signature says who, not that they are kind.** A hostile manifest can
  still point the *transfer* somewhere: libtorrent fetches webseeds by itself,
  and its `ssrf_mitigation` setting does not refuse an address literal. Planula
  therefore resolves every webseed in the torrent or magnet before adding it
  and refuses private targets, the same rule `fetch` applies to catalogs. A LAN
  mirror needs `--allow-private-webseeds`, and that flag is refused on a node
  other machines can reach.
- **First contact is unauthenticated — by definition.** A manifest proves who
  signed it, not that the signer is who you think. When `get` meets a publisher
  for the first time it pins the key and says so, including what served the
  pack, because a hostile catalog can name itself `qwen` and hand you its own
  key; the org-binding check stops it claiming a *different* org, not yours. The
  pin is recorded with its source in `known_publishers.json`, so the decision is
  auditable after the fact. To close the window instead of auditing it, get the
  fingerprint from the publisher out of band and pin it before the first fetch:
  copy the entry you trust into that file, or fetch once from a catalog you
  control. Every later key change is a hard failure without `--accept-new-key`.
- **Only an address you typed counts as your choice.** `planula get --catalog
  http://10.0.0.5:7339/catalog/` and `http://localhost:7339/catalog/` reach a
  private address without a flag, because the URL names one. A *hostname* that
  merely resolves there — `http://seedbox:7339/catalog/` — is refused: the DNS
  answer is the name owner's choice, and honouring it would let whoever owns an
  A record use your node as a proxy into your LAN. Keep catalogs you do not
  control on public hosts, and use an address literal for the ones you do.

The full threat model, including parser denial-of-service, SSRF, and archive
extraction, is in [SECURITY.md](https://github.com/eno1dog/Planula/blob/main/SECURITY.md).
To report a vulnerability, use private reporting, never a public issue.
