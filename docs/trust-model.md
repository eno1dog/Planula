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

## Two signed payloads

`pack` signs two things with the same key:

1. **JCS-canonical JSON** (RFC 8785) of the manifest with the `signatures` field
   removed. Canonicalisation is not hand-rolled: key order, number formatting,
   and string escaping follow the RFC so that every implementation hashes the
   same bytes.
2. **A sorted `sha256sum` text** — one `<sha256>  <path>` line per file, sorted
   by path. This is verifiable with ordinary `sha256sum -c` tooling, which means
   the integrity claim survives even if Planula does not.

The `revision` is `sha256(sums text)[0:16]`. Identical bytes produce the same
revision on every machine, and that value is also the Hugging Face cache
snapshot id.

## Keys and pinning

A manifest carries the publisher's public key and a key ID. On first use,
Planula pins the key for that publisher (trust on first use, TOFU). Later
manifests from the same publisher must use the same key.

- A **new publisher** needs `--accept-new-key`, or `get`/`verify` fails. This is
  deliberate: silently trusting whichever key arrives is how key substitution
  attacks work.
- A **changed key** is a hard failure, not a warning. That is what key rotation
  looks like from the outside, and it needs a human decision.
- The pin store is `$PLANULA_HOME/known_publishers.json`. Back it up.

A catalog can also **revoke** a key. Revocation is checked before bytes move:
`get` on a revoked publisher exits early, and `verify` fails. Revocation is not
retroactive for bytes already on disk; it stops new installs through a catalog
that carries the revocation list.

## What the transport is allowed to do

Peers, trackers, webseeds, and the catalog are untrusted transport. Any of them
may be wrong, malicious, or simply stale. They can:

- serve different bytes — caught by per-file SHA-256 and BEP 52 Merkle roots;
- serve a different `.torrent` — caught by the btih cross-check against the
  manifest;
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
| `license` | SPDX id off the allowlist, or a restricted license without the required files. |
| `exec-risk` | Pickle-family files (`.bin`, `.pt`, `.pkl`, …) that execute code on load. Refused unless `--allow-pickle`. |
| `payload-paths` | `..`, absolute paths, NUL bytes, symlinks that escape the download root, and similar path smuggling. |
| `gguf-format` | Wrong magic, implausible version, absurd tensor counts, truncation. |
| `safetensors-format` | Out-of-bounds or overlapping tensor regions, hostile header sizes. |
| `json-format` | Config or tokenizer JSON that does not parse. |
| `file-sizes` | Manifest/reality drift. |
| `chat-template` | Advisory: a chat template is present. |
| `torrent-match` | A catalog torrent that does not match the signed manifest's btih. |
| `webseed-floor` | A webseed that is dead, ignores Range, or serves the wrong root. |

A check that cannot run is `skip`, never a silent pass. `verify` exits `1` on
any failure. This is the rule that keeps the suite honest when a payload is not
present, a host is down, or a format is unfamiliar.

## Endorsements

An endorsement is a separate Ed25519 signature over
`{modelId, revision, checksDigest}` by someone other than the publisher. It
says: at this revision, with this check result, I vouch for it.

- It cannot be replayed onto another revision or a different check outcome.
- Publisher self-endorsements do not count.
- Revoked endorser keys stop counting.
- One endorsement per key per model.

Endorsements are advisory. `--min-endorsements N` makes them a gate when you
want one, and it fails if fewer valid endorsements exist. Popularity is not
integrity.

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

The full threat model, including parser denial-of-service, SSRF, and archive
extraction, is in [SECURITY.md](https://github.com/planula-ai/planula/blob/main/SECURITY.md).
To report a vulnerability, use private reporting, never a public issue.
