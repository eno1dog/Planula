# Publish a model

Publishing is four steps: make a key, pack the payload, put the result somewhere
people can fetch it, and (optionally) index it in a catalog. The signature is
what makes the release trustworthy; hosting is just plumbing.

## 1. A publisher identity

```bash
planula keygen
```

This writes `~/.planula/keys/publisher.json` with mode `600` and prints a key ID
like `ed25519:sha256:1a2b3c4d5e6f7a8b`. Keep the private key. If you lose it you
cannot publish an update under the same identity, and people who pinned it will
see a key change as a hard failure.

Back it up somewhere you would trust with a signing key. Do not put it in the
model directory, a container image, or a git repository.

## 2. Pack

```bash
planula pack ./my-model \
  --name acme/mymodel \
  --license Apache-2.0 \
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

`revision` is the first 16 hex characters of `sha256(SHA256SUMS)`. It is stable
for identical bytes and doubles as the Hugging Face cache snapshot id, so the
same release lands in the same cache slot on every machine.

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
planula catalog init ./catalog
planula catalog add acme__mymodel.planula --catalog ./catalog
planula catalog verify ./catalog
```

`catalog add` copies the manifest, torrent, and verification report into the
catalog and regenerates `index.json`. The result is plain files:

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

Pack a new revision, add it, and keep the old one in the catalog. A revision is
content-addressed, so old torrents keep working and old pins keep verifying.
Do not reuse a version number or a revision for different bytes.

If a publisher key is compromised, revoke it:

```bash
planula catalog revoke ed25519:sha256:1a2b3c4d5e6f7a8b \
  --reason "key compromise" --catalog ./catalog
```

Future `get` and `verify` of manifests signed by that key fail loudly. Revoking
is not a retraction of the model, and it does not invalidate already-downloaded
bytes; it stops new installs through a catalog that carries the revocation.

## Asking other people to vouch

A signature says who published. An endorsement says someone else ran the checks
and was satisfied:

```bash
planula endorse acme/mymodel --catalog ./catalog \
  --content ./downloads/acme__mymodel \
  --org reef-guild --note "ran it on an M3 Max, outputs sane"
```

Endorsements bind the model id, revision, and check digest with the endorser's
key, so they cannot be replayed onto another release. They are advisory: a
download is verified by the manifest, not by popularity.

## Checklist before announcing

- [ ] Payload contains `LICENSE` (and `NOTICE` if the license needs it).
- [ ] `--license` matches the upstream terms.
- [ ] `planula verify ./downloads/<model> --manifest ...` passes on a machine
      that did not pack it.
- [ ] At least one webseed answers Range requests, or a seeder is online.
- [ ] Catalog entry added, `catalog verify` passes, catalog is reachable.
- [ ] The key is backed up and its fingerprint is published somewhere.
