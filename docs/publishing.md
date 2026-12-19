# Publish a model

Publishing is four steps: make a key, pack the payload, put the result somewhere
people can fetch it, and (optionally) index it in a catalog. The signature is
what makes the release trustworthy; hosting is just plumbing.

## 1. A publisher identity

```bash
planula init
```

This writes `~/.planula/keys/publisher.json` with mode `600` and prints a key ID
like `ed25519:sha256:1a2b3c4d5e6f7a8b`, plus a catalog under
`~/.planula/catalog`. Keep the private key. If you lose it you cannot publish an
update under the same identity, and people who pinned it will see a key change
as a hard failure.

Back it up somewhere you would trust with a signing key. Do not put it in the
model directory, a container image, or a git repository.

## 2. Pack

```bash
planula pack ./my-model \
  --name acme/mymodel \
  --license Apache-2.0 \
  --version 1 \
  --expires 90d \
  --description "A small instruct model, Q8_0 GGUF" \
  --webseed https://cdn.example.com/models/
```

`--name` must be `org/name`. `--license` is an SPDX identifier and is enforced
at pack time:

| Allowed without flags | Needs `--allow-restricted` |
|---|---|
| `Apache-2.0`, `MIT`, `BSD-2-Clause`, `BSD-3-Clause`, `CC-BY-4.0`, `CC-BY-SA-4.0`, `CC0-1.0`, `OpenRAIL-permissive` | `Llama-Community-License`, `Llama-2-Community-License`, `Gemma-Terms-of-Use`, `Qwen-License` |

Anything else is refused. This is a protocol-level gate, not a suggestion: a
catalog entry that points at gated or private weights is out of scope.

When `--allow-restricted` is used, put the upstream `LICENSE` and any `NOTICE`
file inside the payload before packing. The manifest records the SPDX id, and
the bytes carry the terms.

## What `pack` writes

```
acme__mymodel.planula/
├── my-model.torrent     hybrid v1+v2, per-file SHA-256 Merkle trees
├── manifest.json        signed: file list, hashes, magnet, license, publisher
├── SHA256SUMS           sorted "<sha256>  <path>" lines, also signed
└── verification.json    the pack-time check report
```

The torrent's top-level name is the content directory's basename. Manifest paths
are torrent-relative, so a pack of `./my-model` lists `my-model/weights.gguf`.
A single-file payload (for example one `.gguf`) packs flat, with no wrapper
directory.

If the payload was packed from a Hugging Face cache snapshot
(`models--org--name/snapshots/<commit>/…`), the manifest records
`upstream: {repoId, commit, path}`. A branch moves and a commit does not, so
this is the field that answers "which revision of which repo is this", which no
digest can answer by itself. `--upstream org/name@<commit>` sets it for payloads
that came from somewhere else. `pack` and `verify` then run `upstream-match`,
which checks every signed file against Hugging Face's metadata for that commit;
a missing file or a hash/size mismatch fails the pack, and an unreachable
upstream is reported as a `skip` rather than a pass.

`revision` is the first 16 hex characters of `sha256(SHA256SUMS)`. It is stable
for identical file sets and doubles as the Hugging Face cache snapshot id, so the
same release lands in the same cache slot on every machine. `manifestDigest` is
the full 256-bit SHA-256 of the canonical signed body: `revision` is a directory
name and only 64 bits, which is enough to fill a cache slot and not enough to be
an identity someone could not grind.

Every pack carries a signed freshness window. `--version` is a positive integer
release sequence for that model id (default `1`); `--expires` is either `<N>d`
days from `createdAt` (default `90d`) or an ISO-8601 timestamp with a timezone.
Verification refuses an expired manifest, and clients remember the highest
version they have seen for that publisher and model, so bump `--version` on
every release and republish before expiry. Two different signed manifests
claiming the same version are refused, and `catalog add` rejects a reused
version with different bytes or a lower version than the catalog already holds.
A key rotation (`--accept-new-key`) resets that client-side history because the
trust anchor was replaced; the new key should still continue the sequence.
When `SOURCE_DATE_EPOCH` is historical, pass an explicit `--expires` if you need
the reproduced manifest to remain fresh today.

Packing is reproducible. Set `SOURCE_DATE_EPOCH` and two people packing the same
directory produce byte-identical `manifest.json`, `.torrent` and
`SHA256SUMS`, including the signature — which is what makes "we independently
got the same signed bytes" a checkable claim instead of a promise. `expires`
defaults relative to the same `createdAt`, so the freshness field reproduces too.

Paths are validated before that digest is trusted (`..`, absolute paths, control
characters, backslashes and drive letters are refused at verification time),
because a line-oriented digest can otherwise be forged with a filename that
contains a newline. The revision covers **bytes**: license, webseeds, magnet and
publisher are signed but are not part of it, so changing where a release is
hosted does not change its revision — and an endorsement binds the revision
and the 256-bit `manifestDigest`, so it is a statement about the payload, not
about the mirror.

## 3. Seed or host it

The payload has to be reachable. Pick any combination:

**Seed from your machine.** Give people the `.torrent` file or magnet and run:

```bash
planula seed acme__mymodel.planula/my-model.torrent --save-path .
```

Use the default `--bind 0.0.0.0` and open port `6881` (TCP and UDP). A seeder
behind a firewall with no port forward can still download, but it cannot accept
incoming peers.

**Put a webseed floor underneath it.** A range-capable static host is the
difference between "works while the publisher is awake" and "works". Point
`--webseed` at the root that contains the torrent's top-level directory:

```
https://cdn.example.com/models/my-model/weights.gguf
```

`planula webseed ./models --port 7338` is fine for a test or a LAN; for anything
public, use R2, S3, nginx, or a CDN. The host must answer HTTP Range requests.

**Publish the torrent in a catalog.** A magnet alone cannot bootstrap metadata
from a webseed, because BEP 19 serves pieces, not torrent metadata. The catalog
serves the `.torrent`, which is why the two belong together.

## 4. Catalog it

```bash
planula catalog add acme__mymodel.planula
planula catalog verify
```

`catalog add` copies the manifest, torrent, and verification report into the
catalog `init` created and regenerates `index.json`. Pass `--catalog DIR` to use
a different one. The result is plain files:

```
catalog/
├── index.json
├── manifests/acme__mymodel.json
├── torrents/acme__mymodel.torrent
├── verifications/acme__mymodel.json
├── endorsements/...
└── revoked.json
```

Serve it with `planula web --catalog ./catalog`, or copy it to any static host.
The catalog is discovery only: every manifest still verifies on its own
signature, so a mirror cannot change what a download means.

```bash
# anyone can now fetch by id
planula get acme/mymodel --catalog https://catalog.example.com/catalog/
```

## Publishing an update

Pack a new revision with the next `--version` and a fresh `--expires`, add it,
and keep the old one in the catalog. A revision is content-addressed, so old
torrents keep working and old pins keep verifying, while clients that already
saw the newer version refuse a mirror replaying the older signed manifest. Do
not reuse a version number or a revision for different bytes; `catalog add`
refuses that reuse, a lower version, or dropping `version`/`expires` for the
same publisher key.

`catalog add` verifies the signature and recomputes the revision before it
writes anything, and it refuses to replace an existing entry for that model id
unless you pass `--replace`. If you meant to publish a new payload, pack a new
revision; `--replace` is for the case where the old entry was simply wrong.

If a publisher key is compromised, revoke it:

```bash
planula catalog revoke ed25519:sha256:1a2b3c4d5e6f7a8b \
  --reason "key compromise" --catalog ./catalog
```

Future `get` and `verify` of manifests signed by that key fail loudly. Revoking
is not a retraction of the model, and it does not invalidate already-downloaded
bytes; it stops new installs through a catalog that carries the revocation. If
the catalog's `revoked.json` cannot be read at all, the lookup fails closed:
an unreachable or malformed revocation list is not the same thing as an empty
one.

Revocation is per key. A compromised publisher can sign again with a fresh key,
and that is a **rotation, not a remediation**: the new key is a new identity with
no endorsements, and its first releases have to earn them like anyone else's.

## Asking other people to vouch

A signature says who published. An endorsement says someone else ran the checks
and was satisfied:

```bash
planula endorse acme/mymodel --catalog ./catalog \
  --content ./downloads/acme__mymodel \
  --org reef-guild --note "ran it on an M3 Max, outputs sane"
```

Endorsements bind the model id, revision, `manifestDigest`, check digest, and
the payload's identity digest (structure and vocabulary) with the endorser's
key, so they cannot be replayed onto another release — even one ground to the
same 64-bit revision — or a different check outcome. You need a publisher key
to endorse (`planula keygen`); `endorse` will not create one, because a gate
that mints the keys it counts is not a gate.

They are advisory: a download is verified by the manifest, not by popularity.
`--min-endorsements N` counts distinct keys per model, excludes the publisher's
own key (computed from the public key, not from the optional `keyId` field), and
reports how many distinct orgs those keys claim — `org` is self-asserted text.

## Checklist before announcing

- [ ] Payload contains `LICENSE` (and `NOTICE` if the license needs it).
- [ ] `--license` matches the upstream terms.
- [ ] `--version` is higher than the previous release and `--expires` gives the
      window you intend to publish the next one within.
- [ ] `planula verify ./downloads/<model> --manifest ...` passes on a machine
      that did not pack it (and `python -m planula.verify` passes there too on a
      host without libtorrent). If the manifest claims an `upstream` revision,
      `upstream-match` passes there too (pass the content directory so non-LFS
      files are checked by git blob id, not just size); a matching HF cache
      snapshot can be checked as `hf://<repo>@<rev> --manifest ...`.
- [ ] At least one webseed answers Range requests, or a seeder is online.
- [ ] Catalog entry added, `catalog verify` passes, catalog is reachable.
- [ ] The key is backed up and its fingerprint is published somewhere.
