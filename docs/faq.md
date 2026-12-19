# FAQ

## Is this legal?

Distributing open-weight models is legal when their licenses permit
redistribution. Apache-2.0, MIT, BSD, CC-BY, Llama, Gemma, and Qwen licenses do.
Planula refuses licenses that are not on its allowlist at pack time, and records
the SPDX id in the signed manifest.

Planula does not host weights, does not operate a central catalog, and does not
police what you do with a model. You are responsible for the terms of the model
you download and for the law where you live.

## Do I have to seed?

`planula get` seeds by default, because the swarm only works if downloads
become uploads. `--no-seed` exits after verification. If a daemon is running,
the transfer and the seeding live there, so you can close the terminal.

Seeding is bandwidth, not disk. There is no ratio requirement, no account, and
no tracker run by this project.

## Is my IP address exposed?

Yes, to the peers and trackers you connect to. BitTorrent is public by design.
Planula does not add an anonymity layer, and it does not claim to. If that
matters, use a VPN or a seedbox outside Planula. See
[the trust model](trust-model.md#non-goals).

## Can a hash prove this is the model I asked for?

No. A hash says two files are equal, not what they are, and a substituted model
signs as cleanly as the real one. When a manifest names an `upstream` Hugging
Face revision, the `upstream-match` check asks the hub for that commit's file
metadata and compares the signed files: LFS files by SHA-256 and size, non-LFS
files by git blob id when the payload is on disk (size only and `warn` without
it). That binds the bytes to what Hugging Face says that commit contained, and
still rests on the hub serving it honestly; an unreachable upstream is a `skip`,
not a pass. When there is no upstream claim, structure and vocabulary can be
compared between two copies (`planula identity --compare`); that proves two
files are *different* when they are, and proves nothing when they match.
Nothing offline proves lineage. See [Model identity](provenance.md).

## How do I install without Python?

Use the standalone release binary installer after the first tagged release:

```bash
curl -fsSL https://planula.dev/install.sh | sh
```

It detects your OS and architecture, checks the archive against the release's
`SHA256SUMS.txt` (refusing on a mismatch), and runs `gh attestation verify`
when `gh` is installed and authenticated. It installs to `$HOME/.local/bin`,
uses no `sudo`, and does not edit your shell profile. The
[install guide](install.md#release-binary) lists `--version`, `--dest`, and the
other options. Until a release exists, Python installs still work: see
[Install](install.md).

## Does the catalog have to be trusted?

No. The catalog is discovery: an index of manifests and torrents. A manifest
verifies on its own signature, and every file hash is checked after transfer. A
malicious mirror can hide a model or serve stale metadata; it cannot change what
a verified download means.

That is also why the catalog metadata is CC0: mirrors are equal citizens.

## What happens if the project disappears?

Your downloads still verify, your catalog copy still serves, and your torrents
still work as long as peers or webseeds exist. Nothing in the verification path
calls this project's servers. That is deliberate.

## What happens if a publisher key is compromised?

Revoke it in the catalog:

```bash
planula catalog revoke ed25519:sha256:... --reason "key compromise" --catalog ./catalog
```

Future `get` and `verify` of manifests signed by that key fail. The publisher
then publishes under a new key, and users who pinned the old one see a key
change and must accept it explicitly. A new key is a rotation, not a fix: the
new identity starts with no endorsements, and the old endorsements do not carry
over, because they were signatures about the old key's releases.

Revocation does not un-download bytes already on disk. If the payload itself is
suspect, delete it.

## Why is a model refused for its license?

The allowlist is a protocol-level gate, so a pack cannot quietly label a gated
model as Apache-2.0. Restricted licenses (`Llama-Community-License`,
`Gemma-Terms-of-Use`, `Qwen-License`, …) need `--allow-restricted` **and** the
upstream `LICENSE`/`NOTICE` files inside the payload. Everything else is
refused.

If the license is wrong in a catalog entry, that is a metadata bug: tell the
catalog's operator. A pull request against whichever catalog you are using is
the usual route; this project does not run one.

## Why does `get` refuse a `.bin` or `.pt` file?

Pickle-family formats execute code when loaded. Planula classifies them as
exec-risk and refuses unless you pass `--allow-pickle`. Prefer safetensors or
GGUF. A signature proves who packed it, not that loading it is safe.

## Can I use this with Ollama, LM Studio, or llama.cpp?

Yes. `--runner hf` (the default) hardlinks the verified files into the Hugging
Face cache and prints the `llama-server -m …` command for the landed snapshot;
LM Studio can be pointed at that same directory. `--runner ollama` imports GGUF
packs with a zero-copy hardlink and `ollama create`.
`--runner hf,ollama` does both. Safetensors cannot go to Ollama; it speaks GGUF.

## Does it work without a tracker?

Yes, with peers or webseeds and a `.torrent`. DHT and PEX provide discovery; a
direct `--peer host:port` works on a LAN. A magnet with no peers cannot fetch
metadata from a webseed, because BEP 19 serves pieces, not torrent metadata.
That is why catalogs serve `.torrent` files as well as magnets.

## Why BitTorrent v2 and not just v1?

BEP 52 gives per-file SHA-256 Merkle trees, so every 16 KiB block is verifiable
and a single bad block does not poison a whole piece. Hybrid v1+v2 torrents keep
older clients (Transmission, aria2) in the swarm while v2-capable clients get
the stronger verification.

`--v2-only` exists for a smaller, stricter swarm. Most publishers should not use
it yet.

## Is there a GUI?

`planula web` is a browser UI over the catalog and the daemon: browse, download,
publish, watch peers, endorse. There is no desktop app and no plan for a
general-purpose torrent client UI.

## Can I run my own catalog for a private team?

Yes. A catalog is a directory. Serve it with `planula web`, or copy it to an
internal static host. Verification does not require the public internet. Keep
the manifest signatures and the TOFU pins; those are what make it trustworthy
even inside a team.

## Is there an official catalog of models?

No. This project ships the tool, not a catalog of record, because whoever runs
the catalog decides what is discoverable — and that is the decision Planula
exists to move somewhere else. Point `--catalog` at an operator you trust, or at
your own directory. If you want a model to be reachable, publish it: pack it,
verify it, add it to the catalog people already use, or host your own.

The demo catalog in the screenshots is invented (`acme/*`, `reef-guild/*`). See
[Publish a model](publishing.md) and
[CONTRIBUTING.md](https://github.com/eno1dog/Planula/blob/main/CONTRIBUTING.md).

## How do I report a security problem?

Privately, through GitHub's **Report a vulnerability** button or the address in
[SECURITY.md](https://github.com/eno1dog/Planula/blob/main/SECURITY.md).
Never a public issue. Reports about a signature bypass, path traversal, SSRF, or
parser denial-of-service are in scope.

## Why is the Python ceiling 3.13?

libtorrent, the BitTorrent engine, has no cp314 wheels or source distribution.
The ceiling will move when upstream does. Windows arm64 and Linux armv7 are in
the same situation.
