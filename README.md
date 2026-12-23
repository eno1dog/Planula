# Planula

[![CI: GitHub Actions](docs/assets/badges/ci.svg)](https://github.com/eno1dog/Planula/actions/workflows/ci.yml)
[![CodeQL: enabled](docs/assets/badges/codeql.svg)](https://github.com/eno1dog/Planula/actions/workflows/codeql.yml)
[![version](docs/assets/badges/version.svg)](https://pypi.org/project/planula/)
[![python versions](docs/assets/badges/python.svg)](https://github.com/eno1dog/Planula/blob/main/pyproject.toml)
[![license: Apache-2.0](docs/assets/badges/license.svg)](https://github.com/eno1dog/Planula/blob/main/LICENSE)
[![catalog license: CC0-1.0](docs/assets/badges/catalog-license.svg)](https://github.com/eno1dog/Planula/blob/main/LICENSE-CATALOG)
[![OpenSSF Scorecard](docs/assets/badges/scorecard.svg)](https://scorecard.dev/viewer/?uri=github.com/eno1dog/Planula)

**A tool for moving open-weight models over BitTorrent, with a signature you
can check. Every download founds a reef.**

A planula is the tiny free-swimming coral larva that lands somewhere new and
founds an entire reef. The tool does the same for a model release: pack it as a
signed torrent, download it from a swarm, verify it against the publisher's
signature, land it in the tools you already use, and keep seeding so the next
person has someone to download from.

Planula is not a hub and it is not a network. It ships no models and no catalog
of record — the example ids in the screenshots are invented. What it ships is
the tool: point it at a catalog you trust, and use the same tool to publish the
catalog you want other people to trust.

![The Planula web UI: a catalog of verified models, served by your own node](docs/assets/screenshots/web-catalog.png)

A hub decides who may publish today. One URL decides whether a model is
reachable. Planula moves that decision into an Ed25519 signature you can check
offline, so hosting no longer grants authority.

---

## Contents

- [Why this exists](#why-this-exists)
- [What one command does](#what-one-command-does)
- [Screenshots](#screenshots)
- [Install](#install)
- [Quickstart](#quickstart)
- [Publishing a model](#publishing-a-model)
- [Getting a model](#getting-a-model)
- [Catalogs: discovery without trust](#catalogs-discovery-without-trust)
- [Verification: signature is not enough](#verification-signature-is-not-enough)
- [Community endorsements](#community-endorsements)
- [The web UI](#the-web-ui)
- [Running your own node](#running-your-own-node)
- [Command reference](#command-reference)
- [Configuration](#configuration)
- [Security model and non-goals](#security-model-and-non-goals)
- [Troubleshooting](#troubleshooting)
- [Repository layout](#repository-layout)
- [Documentation, contributing, license](#documentation-contributing-license)

---

## Why this exists

Model distribution has re-centralised.

- **One company decides who publishes.** A repo can be made private, gated
  behind an account, or removed, and every downstream mirror breaks at once.
- **URLs are the unit of blocking.** Blocking a model is a DNS or CDN policy
  change. The weights themselves are 1–70 GB — small enough to move, too large
  to re-host casually.
- **Torrents solve the transfer but not the trust.** A `.torrent` tells you
  nothing about what is inside, who made it, or whether the file labelled
  `model.safetensors` is really safetensors.
- **The local tooling is already there.** `llama.cpp`, Ollama, LM Studio and
  `transformers` all read files off disk. What is missing is a safe way to get
  those bytes.

Planula is that safe way to get the bytes, as one CLI:

| Layer | What Planula adds |
|---|---|
| Transfer | Hybrid BitTorrent v1+v2 swarms, plus HTTP webseeds as a floor at zero peers |
| Identity | Ed25519 publisher keys, TOFU pinning, catalog revocations |
| Metadata | RFC 8785 (JCS) canonical JSON manifests, signed, with per-file SHA-256 |
| Safety | 17 checks: signature, signed version/expiry (freshness and rollback), license allowlist, path traversal, executable-risk formats/code artifacts, format labels, content magic sniffing, streaming GGUF/safetensors/JSON structure, file sizes, payload digest, chat-template scanning, runtime code hooks, btih, upstream commit match, webseed range |
| Judgement | Community endorsements — signatures over *"I ran this and the checks passed"* |
| Landing | Hugging Face cache layout (zero-copy hardlinks), Ollama import, plain paths for everything else |

It is not a new protocol. It is BitTorrent, a signed manifest, and checks that
report what they could not run, packaged for one laptop.

## What one command does

```
   model dir ──pack──▶  .torrent  +  manifest.json (signed)  +  SHA256SUMS
                              │
                     catalog  │  index only — no trust in the index
                              ▼
     you ──get──▶  BitTorrent swarm  ◀──seed──  everyone who downloaded
                        │
                        └── webseed (HTTP Range) — keeps zero-peer swarms alive
                              ▼
        verify: signature → license → paths → format → sizes → btih → webseed
                              ▼
   HF cache (hardlink) + Ollama (Modelfile) + raw path — and you keep seeding
```

Three things follow from that design:

1. **The signature is the trust root.** A webseed can serve you corrupted
   bytes; the per-file SHA-256 in the signed manifest catches it. A catalog can
   point at a swapped torrent; the btih check catches it. A host can disappear;
   the swarm does not care.
2. **Every downloader becomes an uploader.** Seeding is on by default, so
   popularity adds capacity instead of exhausting it.
3. **Nothing is installed until it verifies.** A mismatch exits non-zero and
   leaves the bytes in the download directory, unlanded.

## Screenshots

The web UI is the same catalog, transfers and publish flow the CLI uses, in a
browser. It also *serves* the catalog, so other people's CLIs can use your
node as their index.

![Model detail with checks, endorsements, and webseed health](docs/assets/screenshots/web-model-detail.png)

| Publish from the browser | Watch transfers |
|---|---|
| [![Publish tab](docs/assets/screenshots/web-publish.png)](docs/assets/screenshots/web-publish.png) | [![Downloads tab](docs/assets/screenshots/web-downloads.png)](docs/assets/screenshots/web-downloads.png) |

*(Screenshots are a local demo catalog — `acme/*` and `reef-guild/*` are
invented model ids used for the docs.)*

## Install

| Channel | Command | Notes |
|---|---|---|
| **From source** (works today) | `uv tool install git+https://github.com/eno1dog/Planula && planula doctor` | Python 3.11–3.13, no compiler |
| **uv / pipx / pip** | `uv tool install planula` · `pipx install planula` · `pip install planula` | Published at the first tagged release; `0.1.0` is not on PyPI yet |
| **Homebrew** | `brew install eno1dog/tap/planula` | After the first release; the formula's checksum is a placeholder until then |
| **Container** | `docker run --rm -it ghcr.io/eno1dog/planula:latest --help` | Multi-arch (amd64/arm64), built by `container.yml`; the image is private until the first release |
| **Release binary** | `curl -fsSL https://planula.dev/install.sh \| sh` | No Python, no sudo; checks `SHA256SUMS.txt` and the build attestation when `gh` is available. After the first tag — the script has no release to fetch until then |
| **Release zip** | download `planula-v<version>-<os>-<arch>.zip` | Manual download from the GitHub Releases page after the first tag |

The badges at the top of this README are local SVG files generated from
`pyproject.toml` by `scripts/make_badges.py`, not hosted services. GitHub's own
`.../actions/workflows/ci.yml/badge.svg` endpoints return 404 while a repository
is private, so a README full of those shows broken images precisely when someone
is evaluating the project. They are referenced by relative path, which resolves
on GitHub whether the repository is public or not, and in a fork. The PyPI
project page renders this same file with no repository around it, so it needs
absolute URLs; `governance/RELEASE-CHECKLIST.md` §0.6 covers that one swap.
`check_release.py` fails the release gate if the files are stale.

Requires Python 3.11–3.13. `libtorrent` ships binary wheels for Linux, macOS and
Windows on those versions — there is no compiler step and no system
`libtorrent` to install.

**After installing, run the doctor.** It checks the things that actually break:
the installed `planula` command (by running it), libtorrent import and v2
support, disk space, HF cache writability, publisher keys, catalog validity, a
running daemon, whether the `ollama` binary is on `PATH`, and whether the
default control ports 7337/7338/7339 are free. (6881 is the peer port; it is
expected to be in use while a daemon is seeding, so the doctor does not probe it.)

```bash
planula --version
planula doctor          # or: planula doctor --json for CI
```

```
planula 0.1.0 — install check
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ check                     ┃ status    ┃ detail                            ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ Python version            │ ✓ ok      │ Python 3.13.18 (CPython) …        │
│ libtorrent                │ ✓ ok      │ libtorrent 2.1.1.0                │
│ BitTorrent v2 support     │ ✓ ok      │ libtorrent 2.1.1.0                │
│ Publisher key             │ ⚠ warn    │ none yet                          │
└───────────────────────────┴───────────┴───────────────────────────────────┘
12 ok, 4 warnings, 0 failures
```

Three of the seventeen checks are shown. Warnings are fine on a fresh install:
there is no key, no catalog and no daemon yet, and the tool's bin directory may
not be on `PATH`. `planula init` creates the first two; `planula web` starts the
third.

<details>
<summary><b>Docker details</b></summary>

```bash
# CLI in a container, sharing a data volume and the current directory
docker run --rm -it \
  -v planula-data:/data \
  -v "$PWD:/models" \
  ghcr.io/eno1dog/planula:latest \
  get acme/qwen3-1.7b-gguf --catalog http://192.168.1.20:7339/catalog/
```

The image installs the locked dependency set, then the wheel with `--no-deps`,
runs under `init`, carries no compiler, and has a healthcheck defined. See
[install](https://github.com/eno1dog/Planula/blob/main/docs/install.md#docker).

</details>

<details>
<summary><b>Release binary details</b></summary>

```bash
curl -fsSL https://planula.dev/install.sh | sh
```

The script checks the archive against `SHA256SUMS.txt` (refusing on a mismatch)
and runs `gh attestation verify` when `gh` is installed and authenticated. It
installs to `$HOME/.local/bin`, needs no sudo, and accepts `--version`,
`--dest`, `--attestation`, and `--no-attestation`; see
[install](https://github.com/eno1dog/Planula/blob/main/docs/install.md#release-binary).

Each GitHub Release carries one zip per platform, plus `SHA256SUMS.txt` and a
build-provenance attestation:

```
planula-v0.1.0-linux-x86_64.zip     glibc 2.35+ (Ubuntu 22.04 or newer)
planula-v0.1.0-linux-arm64.zip
planula-v0.1.0-macos-arm64.zip      macOS 15+, arm64
planula-v0.1.0-macos-x86_64.zip     macOS 15+, Intel
planula-v0.1.0-windows-x86_64.zip   Windows 10/11 x64
```

```bash
# verify just the asset you downloaded (Linux: sha256sum, macOS: shasum -a 256)
grep "planula-v0.1.0-linux-x86_64.zip" SHA256SUMS.txt | sha256sum -c -
grep "planula-v0.1.0-macos-arm64.zip" SHA256SUMS.txt | shasum -a 256 -c -
gh attestation verify planula-v0.1.0-linux-x86_64.zip --repo eno1dog/Planula
```

The Linux binaries inherit the glibc of the oldest runner they are built on,
which is why the matrix pins Ubuntu 22.04 rather than `ubuntu-latest`. The
macOS binaries are ad-hoc signed but not notarised; Gatekeeper may require
`xattr -d com.apple.quarantine planula`. See
[install](https://github.com/eno1dog/Planula/blob/main/docs/install.md#release-binary).

</details>

## Quickstart

Five minutes from nothing to a verified model on disk. `planula init` creates
the publisher key and a local catalog in one step (idempotent); `planula web`
then serves that catalog and a transfer session.

```bash
# 1. Identity and catalog. One key per publisher; refuses to overwrite.
planula init
# ✓ publisher key: ed25519:sha256:06e0c00279a9ecbd
#   private: ~/.planula/keys/publisher.json (back this up, keep it secret)
# ✓ catalog at ~/.planula/catalog

# 2. Pack a model directory (or a single .gguf) into a torrent + signed manifest.
planula pack ./qwen3-1.7b-gguf \
  --name acme/qwen3-1.7b-gguf \
  --license Apache-2.0 \
  --description "Qwen3 1.7B, Q4_K_M, chat template included." \
  --webseed https://cdn.example.com/models/
# ✓ Packed acme/qwen3-1.7b-gguf (1.07 GB, 4 MiB pieces, 12s)
# v1 infohash  148e325539d323afa09ed6d0ebb989acea63da3b
# v2 infohash  ee3e3028c5a69915acb62a6fb03dae99ba544459…
# magnet: magnet:?xt=urn:btih:148e…&xt=urn:btmh:1220ee3e…&dn=…

# 3. Index it in the catalog `planula init` created.
planula catalog add ./acme__qwen3-1.7b-gguf.planula
# ✓ indexed acme/qwen3-1.7b-gguf (revision 54077716d1f82aed, 1.07 GB)
planula catalog list
# model                  revision  license     size     publisher
# acme/qwen3-1.7b-gguf   54077716  Apache-2.0  1.07 GB  acme

# 4. Seed the payload and serve the catalog (two terminals, or use the daemon).
planula seed ./acme__qwen3-1.7b-gguf.planula/qwen3-1.7b-gguf.torrent --save-path .
planula web --port 7339

# 5. On another machine: download, verify, land, keep seeding.
planula get acme/qwen3-1.7b-gguf \
  --catalog http://192.168.1.20:7339/catalog/ --peer 192.168.1.20:6881

# 6. Check it whenever you like.
planula verify acme/qwen3-1.7b-gguf
```

`--peer` is just a shortcut for a LAN test: the publisher's seeder is reachable
directly, so there is no wait for DHT or a tracker. Drop it once the swarm
knows about the torrent. If you would rather not keep a seeder running, put the
payload on any static host that supports HTTP Range and pass it to `pack
--webseed` — the payload stays downloadable at zero peers.

What step 5 actually did:

1. resolved `acme/qwen3-1.7b-gguf` through the catalog and fetched its
   `.torrent` and `manifest.json`;
2. checked the signature against the publisher key pinned on first use;
3. downloaded over the swarm, cross-checking every 16 KiB block against the v2
   Merkle tree;
4. re-hashed every file and compared it to the signed manifest;
5. hardlinked the files into `~/.cache/huggingface/hub/models--acme--qwen3-1.7b-gguf/`
   (no second copy of the weights);
6. kept seeding.

## Publishing a model

### 1. Prepare the payload

A model directory of files, or a single `.gguf`. Planula does not transform
weights — it hashes and describes exactly what you give it. Include the
license text: `LICENSE` and, for restricted licenses, `NOTICE` must be in the
payload.

Prefer `.gguf` (Ollama, llama.cpp) or `.safetensors` (`transformers`). The
packer will *warn* about executable-risk files (pickle `.bin`/`.pt`/`.pkl`, shipped `.py`/scripts, native binaries) and the verifier will *fail* them, because loading or running one executes code.

### 2. Pack

```bash
planula keygen                       # once per publisher identity
planula pack ./qwen3-1.7b-gguf \
  --name acme/qwen3-1.7b-gguf \
  --license Apache-2.0 \
  --description "one line shown in the catalog and web UI" \
  --base-model Qwen/Qwen3-1.7B \
  --webseed https://cdn.example.com/models/
```

`pack` writes a `.planula` directory:

| File | What it is |
|---|---|
| `manifest.json` | The signed description: model id, license, every file's path/size/sha256/format, webseeds, publisher, `revision` |
| `<name>.torrent` | Hybrid v1+v2 torrent over the payload |
| `SHA256SUMS` | Sorted `sha256  path` lines — this exact byte string is what the signature covers |
| `verification.json` | The check report produced at pack time, portable and re-checkable |

`revision` is `sha256(SHA256SUMS)[:16]`, so it changes iff the file set
changes. Payload paths are validated before hashing (no control characters,
`..`, absolute paths or drive letters), which is what keeps that digest
injective — without it a path containing a newline could forge a different
file list with the same revision. The license, webseeds, magnet and publisher
are covered by the manifest signature, not by the revision; an endorsement
binds both the revision and the 256-bit `manifestDigest`, so it vouches for
the signed release, not for where its bytes came from.
The v1 infohash keeps Transmission/aria2 clients in the swarm; the v2 infohash
gives per-file Merkle verification.

Options worth knowing:

| Flag | Use |
|---|---|
| `--v2-only` | Pure v2 torrent. Smaller metadata, but older clients cannot join. |
| `--allow-restricted` | Permit a non-allowlisted license — only with `LICENSE` + `NOTICE` in the payload. |
| `--webseed` | Repeatable. Point at R2/S3/nginx/CDN, not at your laptop. |
| `--out` | Where to write the `.planula` dir (default `./<org>__<name>.planula`). |

### 3. Publish the catalog entry

A catalog is just a directory: `index.json`, `manifests/`, `torrents/`,
`revoked.json`, `endorsements/`. Publish it anywhere static — GitHub Pages,
R2, S3, a `planula web` node.

```bash
planula catalog init ./catalog
planula catalog add ./acme__qwen3-1.7b-gguf.planula --catalog ./catalog
planula catalog verify ./catalog     # the gate: exits 1 on any failure
```

For a shared community catalog, the workflow is a pull request against the
catalog repo: add the manifest, torrent, and your endorsement file. CI runs
`planula catalog verify`. The catalog is a git repository, so contributing needs
an account on whatever host runs it; moderation is review, not a moderator.

### 4. Keep it alive

Three independent availability layers, in order of cost:

1. **Your own seeding** — `planula seed ./acme__qwen3-1.7b-gguf.planula/qwen3-1.7b-gguf.torrent --save-path .`
   or leave the daemon running.
2. **A webseed** — any static host that supports HTTP Range requests.
   `planula webseed . --port 7338` serves the directory that *contains* the
   payload (BEP 19 resolves `<root>/<torrent-name>/<file>`); for production,
   use R2/S3/CDN.
3. **Everyone who downloads** — seeding is on by default, so the swarm grows.

And if the license or a key is compromised:

```bash
planula catalog revoke ed25519:sha256:06e0c00279a9ecbd \
  --reason "key compromise" --catalog ./catalog
```

Revoked keys fail `get`, `verify`, and endorsement counting until the catalog
is updated. That is the whole emergency lever, and it is a plain JSON file you
can diff.

## Getting a model

```bash
# From a catalog (local dir or index.json URL)
planula get acme/qwen3-1.7b-gguf --catalog ./catalog

# From a torrent file and a direct peer (no catalog; add --no-dht to skip DHT)
planula get ./acme__qwen3-1.7b-gguf.planula/qwen3-1.7b-gguf.torrent \
  --peer 192.168.1.10:6881

# From a magnet URI
planula get 'magnet:?xt=urn:btih:148e…&dn=qwen3-1.7b-gguf'

# Into Ollama, zero-copy, still seeding
planula get acme/qwen3-1.7b-gguf --catalog ./catalog --runner ollama
ollama run acme/qwen3-1.7b-gguf

# Both landing zones
planula get acme/qwen3-1.7b-gguf --runner hf,ollama

# Refuse anything the community has not vouched for
planula get acme/qwen3-1.7b-gguf --min-endorsements 2
```

### Landing zones

| `--runner` | What happens |
|---|---|
| `hf` (default) | Hardlink into `$HF_HUB_CACHE/models--org--name/{blobs,snapshots,refs}` using the repo-relative layout (including a matching signed `upstream.path`), so `hf://org/model@main` verifies the snapshot. `transformers`, LM Studio and llama.cpp can point at the snapshot dir. |
| `ollama` | Generate a Modelfile and `ollama create` against the same hardlinked blob. GGUF only. |
| `hf,ollama` | Both, still zero extra bytes on disk. |
| `none` | Leave the bytes in `--dest` and seed. |

Hardlinking means a 4 GB model costs 4 GB, not 8 GB, when both the download
directory and the HF cache are on one filesystem. Cross-device falls back to a
copy and says so.

### The daemon

The CLI is a thin client when a daemon is running: transfers survive the
command exiting, DHT stays warm, and interrupted downloads resume from
fastresume instead of re-hashing from zero.

```bash
planula daemon                    # foreground; or run it under systemd
planula status                    # torrents, rates, peers, states
planula get acme/qwen3-1.7b-gguf  # auto-delegates to the daemon
planula stop <torrent-id>         # pause + save fastresume
planula stop <torrent-id> --remove
```

`--no-daemon` forces an inline transfer. The daemon's control API is loopback
JSON on `127.0.0.1:7337`; `$PLANULA_DAEMON` overrides the URL. It refuses
non-loopback `Host` headers, non-JSON writes and cross-origin writes (the
DNS-rebinding and CSRF pair). Off loopback the control API always requires
`$PLANULA_HOME/daemon.token` (mode 0600), generated on first use. Loopback uses
the same token, and `--no-token` is the warned opt-out for local development —
refused on a bind another machine can reach.

### What can go wrong, and what it means

| Symptom | Meaning |
|---|---|
| `Publisher key for … does not match the pinned key` | The key signing now is not the key you pinned. Hard stop in `get` and `verify` — treat as hostile, and only pass `--accept-new-key` after confirming the rotation out of band. |
| `pin store … is empty/corrupt` | `known_publishers.json` was damaged. Restore it from backup; deleting it deliberately re-pins *every* publisher, including the one whose key changed. |
| `revoked` | The catalog revoked that key. No override. |
| `sha256 mismatch` | Bytes on the wire do not match the signed manifest. Refused, not installed. |
| `not enough endorsements` | `--min-endorsements` is set and the community count is lower. |

See [troubleshooting](https://github.com/eno1dog/Planula/blob/main/docs/troubleshooting.md) for the long tail (Python 3.14,
libtorrent wheels, HF hardlinks, Ollama store mismatch, Windows long paths).

## Catalogs: discovery without trust

A catalog answers "what exists" and "where is its torrent". It cannot answer
"is this safe" — that is the signature, and the signature travels with the
model.

Whose catalog you point at is your decision, and it is the only editorial
decision in the system. There is no catalog of record here: this project
publishes the format and the tool, and a catalog is a directory you can carry on
a laptop. Run one for a team, one for a topic, one that mirrors somebody else's.

```
catalog/
  index.json                          # modelId → revision, sizes, paths
  manifests/<org>__<name>.json        # signed manifest
  torrents/<org>__<name>.torrent      # the torrent that manifest describes
  verifications/<org>__<name>.json    # check reports, served to clients
  revoked.json                        # compromised keys, with reasons
  endorsements/<org>__<name>.json     # community verdicts
```

```bash
planula catalog init ./catalog
planula catalog add ./packed-dir --catalog ./catalog
planula catalog verify ./catalog          # CI gate: signatures, licenses,
                                          # revocations, webseed range probes
planula catalog revoke <keyId> --reason "key compromise"
```

Point any command at a remote catalog by passing its URL; the CLI fetches
`index.json`, then the manifest and torrent it names, and still verifies them
locally:

```bash
planula get acme/qwen3-1.7b-gguf --catalog https://catalog.example.org/
```

`planula web` serves `/catalog/` from the same node, so one process is UI,
catalog host, and downloader.

## Verification: signature is not enough

A valid signature proves *who published*, not *what they published*. A
compromised or lazy publisher can sign a pickle, a traversal path, or a
mislabelled file. So every model runs a 17-check suite at every stage where
bytes exist.

That still leaves the question a hash cannot answer: whether the weights are the
model the name promises. Reproducible packs, a 256-bit manifest digest, an
upstream commit, structure and tokenizer comparison, and a key safety number are
what this project does about it, each with its assumption named.
[Model identity](docs/provenance.md) is the long version.

| Check | Catches |
|---|---|
| `signature` | Forged or tampered manifests, key swaps (TOFU pin) |
| `freshness` | Expired manifests, replayed older `version` values, and the same version with different signed bytes (TOFU high-water mark) |
| `license` | Non-open-source licenses (protocol-level allowlist) |
| `exec-risk` | Pickle-family files (`.bin/.pt/.pkl`) plus shipped source, scripts and native binaries (`.py`, `.sh`, `.so`, `.exe`, `.whl`, …) — all execute code on load |
| `payload-paths` | `../`, absolute paths, NUL bytes, symlinks escaping the root |
| `format-labels` | A manifest label that disagrees with the file's real extension |
| `content-magic` | Hidden executable/archive/pickle/script magic in any file, or a GGUF/safetensors container renamed to skip its structural check |
| `gguf-format` | Bad magic, unsupported version, malformed metadata or tensor records, wrong block sizes or offsets, non-zero alignment padding, truncation, and trailing bytes or polyglot payloads |
| `safetensors-format` | Hostile headers: absurd lengths, out-of-bounds/overlapping regions, bad dtype/shape/offset math, gaps, trailing bytes, duplicate JSON keys |
| `json-format` | Unparseable, duplicate-key or pathologically nested `config.json` and friends |
| `file-sizes` | Manifest/reality drift |
| `payload-digest` | The bytes on disk are not the bytes in the signed file list — including a file inside the signed tree that the manifest does not name. `skip` when there is no content directory; `get` records a pass only for bytes it hashed itself. |
| `chat-template` | Malicious Jinja/SSTI gadgets, dunder access, unknown calls/filters/tags, shell or PowerShell droppers, agent-hijack directives, encoded/entity/concat obfuscation, hidden Unicode, active HTML, or external URLs/beacons in any `*chat_template*` JSON key, standalone template file (`.jinja`/`.j2`/etc.), referenced path, or GGUF metadata; non-string template values and unreadable/oversized sources fail or warn rather than pass; warns when absent |
| `runtime-hooks` | Non-empty `auto_map` or truthy `trust_remote_code` in a JSON config — hooks that make a loader fetch and execute repository code outside the signed model weights |
| `torrent-match` | A swapped `.torrent` (btih vs. signed manifest) |
| `upstream-match` | A signed upstream claim that disagrees with Hugging Face's commit metadata: LFS files by SHA-256, non-LFS by git blob id with the payload (size-only `warn` without it); unreachable upstream is `skip` |
| `webseed-floor` | Dead zero-peer swarms, wrong-root mirrors (size cross-check via Range) |

A signature covers the files in the manifest, not code a model loader fetches
later. That is why `runtime-hooks` fails a pack whose config asks for
`trust_remote_code` or repository-defined `auto_map` classes, and why
`chat-template` scans the template text that a chat UI will render as an
instruction. GGUF validation streams metadata and tensor records without
reading tensor payloads, so multi-GB weights stay cheap to check while an
appended script or archive is caught by the exact-end rule.

When a check cannot run it reports **skip**, never a silent pass. The report is
a portable artifact: `verification.json` ships inside every pack, and
endorsements are signatures over its digest.

Freshness is part of the signed manifest: `version` is a per-model release
sequence and `expires` is a UTC timestamp. A mirror replaying an older signed
manifest is refused against the highest version your pin store has seen for that
publisher and model, and a manifest whose expiry has passed is refused before
anything is trusted or pinned. Packing defaults to version `1` for 90 days;
bump `--version` on every release and pass `--expires <N>d` or an ISO-8601
timestamp when you need a different window. Manifests from before these fields
still verify on a fresh store, and become refused once a versioned release has
been seen.

```bash
planula verify acme/qwen3-1.7b-gguf --catalog ./catalog
planula verify ./downloads/acme__qwen3-1.7b-gguf \
  --manifest ./acme__qwen3-1.7b-gguf.planula/manifest.json
planula verify acme/qwen3-1.7b-gguf --json     # for CI
```

For a local `--manifest` target, pass either the download root (whose paths are
spelled `<torrent-name>/…` as in the signed manifest) or the payload directory
itself; the wrapper directory is mapped safely. `hf://org/model@rev` checks a
snapshot already in the Hugging Face cache (`$HF_HUB_CACHE`, `$HF_HOME`, or
`~/.cache/huggingface/hub`). `rev` can be a 16-hex Planula revision slot, a
40-hex Hugging Face commit, or a branch resolved through `refs/<branch>` (such
as `main`). The manifest comes from `--manifest` or a local `--catalog`; with
`--manifest`, no catalog or peer is needed.

An HF snapshot is read through its usual layout: a leaf symlink is allowed only
when it resolves to a regular file directly inside that model cache entry's
`blobs/` directory. Parent-directory symlinks, links outside `blobs/`, dangling
links, symlinks to directories, and extra files inside the signed tree all fail.
Local payloads still reject symlinks outright, and every signed hash must match
regardless of layout.

Exit codes: `0` pass or warnings only, `1` any failure, `2` bad invocation.

### Verifying without the CLI

The `planula` command needs libtorrent to pack and seed, and on some machines
libtorrent will not install at all: CPython 3.14 has no wheel, Windows arm64 and
Linux armv7 have none. Those machines can still check a release:

```bash
pip install pynacl rfc8785
python -m planula.verify ./acme__mymodel.planula
python -m planula.verify ./downloads/acme__mymodel --manifest ./manifest.json
python -m planula.verify hf://acme/mymodel@<rev> --manifest ./manifest.json
```

Same checks, same report, plain text, and the same local-directory and
`hf://org/model@rev` targets as `planula verify`. Without libtorrent, the one it
cannot run is `torrent-match` — the check that stops a catalog pairing a correct
manifest with somebody else's `.torrent` — and the output says so below the
table rather than letting a skipped check read as a clean sheet.
`--no-pin` checks the signature (and expiry) without reading or writing the pin
store, for a host whose home directory should stay untouched; the trade is that
a valid signature by a *different* key passes and rollback memory is not
consulted.

`scripts/verify_smoke.py` creates a synthetic signed local download and HF cache
snapshot, then exercises `--module` or a `--bin` executable against both targets
and a tampered copy. CI runs it in a venv with only `pynacl` and `rfc8785` (no
libtorrent); the release workflow runs it on every standalone binary.

## Community endorsements

Verification answers "are these the bytes the publisher meant". It does not
answer "does this model actually work". Endorsements are the second layer: a
signature binding `{modelId, revision, manifestDigest, checksDigest,
identityDigest}` from someone who downloaded and checked the model themselves.

```bash
planula endorse acme/qwen3-1.7b-gguf \
  --catalog ./catalog \
  --content ./downloads/acme__qwen3-1.7b-gguf \
  --org reef-guild \
  --note "ran on M3, outputs sane"
# ✓ endorsed acme/qwen3-1.7b-gguf rev 54077716 (7 checks passed) as reef-guild
```

Properties that matter:

- Endorsements are bound to a **revision**, the 256-bit **manifest digest**,
  a **checks digest**, and the payload's **identity digest** (structure and
  tokenizer card), so they cannot be replayed onto a different release with
  the same 64-bit revision or onto a different check outcome. When the payload
  is present locally, `get` and `verify` recompute the identity card and check
  the binding.
- Publisher self-endorsements do not count.
- Revoked endorsers stop counting; one vouch per key per model.
- Contributing to a shared catalog is a git PR, which means moderation is
  review, not a moderator.

```bash
planula get acme/qwen3-1.7b-gguf --min-endorsements 2
```

## The web UI

```bash
planula web --catalog ./catalog --downloads ./downloads --port 7339
# open http://localhost:7339
```

One process serves the UI, an embedded daemon, and `/catalog/`. Three tabs:

| Tab | What it does |
|---|---|
| **Catalog** | Cards for every model: license, size, description, check status, webseed health, endorsement count. Click for the full detail modal (files, hashes, publisher, endorsers). |
| **Downloads** | Live progress, rate, peers, state, and the check result once a transfer lands. Import into Ollama with a checkbox. |
| **Publish** | Point at a local directory, fill in model id / license / description / webseeds, and the node packs, signs, indexes, and starts seeding. |

Sharing beyond localhost:

```bash
planula web --bind 0.0.0.0 --port 7339
# planula web 0.1.0 on http://0.0.0.0:7339
#   write token: /home/you/.planula/web.token (0600)
```

Writes are token-gated on every bind, loopback included: `127.0.0.1` does not
mean private when the shipped systemd unit and Caddyfile both put a proxy in
front of it. The token is generated on first use, stored in
`$PLANULA_HOME/web.token` with mode `0600`, and reused across restarts so the
browser does not have to be re-taught. Paste it into the UI's **this node →
token** field once; the UI stores it in `localStorage` and shows an unlock
banner when a write is refused. It is printed on a terminal only — service logs
get the path, never the secret. `--no-token` disables write auth and warns; it
is refused on a bind another machine can reach, so it is only usable on a
loopback development machine.

`--token` (or `$PLANULA_TOKEN`) overrides the generated value and requires
`X-Planula-Token` on every write — `get`, `publish`, `verify`, `endorse` and
`stop`. Reads stay public, so anyone can use your node as their catalog:

```bash
planula get acme/qwen3-1.7b-gguf --catalog http://192.168.1.20:7339/catalog/
```

Put TLS in front before exposing it. `packaging/Caddyfile` is a ready
reverse-proxy config.

## Running your own node

### Docker Compose (fastest)

```bash
docker compose up -d                  # web node on :7339 (UI + embedded daemon + catalog)
docker compose --profile seed up -d   # + range-capable webseed on :7338

# no browser? swap the UI for a headless daemon (both want port 6881):
docker compose rm -sf web && docker compose --profile daemon up -d
```

The compose file drops all capabilities, sets `no-new-privileges`, raises
`nofile` to 65536, gives the daemon 45 seconds to flush fastresume on SIGTERM,
and healthchecks every service. Run `web` **or** `daemon`, not both: they want
the same peer port, and the second one silently moves to the next free port, so
`--peer host:6881` reaches the wrong process.

### systemd (bare metal or VPS)

```bash
sudo install -m 0644 packaging/systemd/*.service /etc/systemd/system/
sudo useradd --system --home /var/lib/planula --shell /usr/sbin/nologin planula
sudo install -d -o planula -g planula -m 0700 /var/lib/planula
sudo systemctl enable --now planula-web          # or planula-daemon, not both
```

Four units ship: `planula-daemon`, `planula-web`, `planula-webseed`, and a
per-torrent `planula-seed@.service` template. `planula-web` declares
`Conflicts=planula-daemon.service` because both own the peer port, so enabling
both leaves one of them stopped. They are hardened
(`ProtectSystem=strict`, `ProtectHome=true`, `NoNewPrivileges`, restricted
address families) and keep control APIs on loopback.

### What to run where

| Setup | Good for | Watch out for |
|---|---|---|
| VPS with a disk | Always-on seeder, catalog host | Egress billing — a popular 20 GB model can cost real money per month |
| Home box behind Caddy | Personal catalog, LAN sharing | Residential upload; no inbound port without a tunnel |
| Object storage (R2/S3) | Webseed only — the cheapest floor | Egress fees on S3; R2 has none |
| Fly.io / PaaS | Web UI demo | Egress pricing and ephemeral disks make it a poor seeder |

Sizing: catalog and keys are megabytes; downloads are the models you keep.
Seeding costs upload bandwidth, not disk — a 70 GB model at 20 Mbit/s moves
roughly 9 GB/hour at full tilt.

Back up `$PLANULA_HOME/keys/publisher.json` (unrecoverable identity),
`$PLANULA_HOME/catalog/` (your index), and
`$PLANULA_HOME/known_publishers.json` (your TOFU pins). Model payloads are
reproducible from the swarm; do not back those up unless you are the only
seeder.

## Command reference

Every command accepts `--help`; `planula doctor` is the first thing to run when
something is wrong. Full detail in [docs/cli.md](https://github.com/eno1dog/Planula/blob/main/docs/cli.md).

| Command | What it does |
|---|---|
| `planula init [DIR]` | Publisher key + local catalog, idempotently. The one command to start with. |
| `planula keygen` | Create a publisher Ed25519 key at `~/.planula/keys/publisher.json` (mode 600). Refuses to overwrite. |
| `planula keys fingerprint [--org ORG \| --all]` | The 24-digit safety number for a key, to compare over a second channel. |
| `planula pack CONTENT --name ORG/NAME --license SPDX` | Hash, build a hybrid torrent, sign the manifest, write `verification.json`. |
| `planula seed TORRENT [--save-path DIR]` | Seed an existing payload. |
| `planula get SOURCE` | Download from `org/model`, `.torrent`, or magnet; verify; land; keep seeding. |
| `planula verify TARGET` | Run the 17-check suite on a catalog id, packed/downloaded dir, or cached `hf://org/model@rev` snapshot. |
| `planula endorse ORG/MODEL --catalog DIR` | Sign a verdict and store it in the catalog. |
| `planula daemon` | Persistent transfer session with a loopback JSON API on :7337. |
| `planula status [--json]` | Torrents with ids, rates, peers, states. |
| `planula stop ID [--remove]` | Pause a torrent; the id may be a unique prefix. |
| `planula web [--catalog DIR] [--token T]` | Web UI + embedded daemon + catalog server on :7339. |
| `planula webseed DIR [--port 7338]` | Range-capable BEP 19 webseed for self-hosting. |
| `planula info PATH` | Torrent or manifest metadata as JSON. |
| `planula identity PATH [--compare OTHER]` | Structure and tokenizer digests; `different` proves substitution, `same` does not prove identity. |
| `planula doctor [--json]` | 16 installation checks. |
| `planula catalog <init\|add\|list\|verify\|revoke>` | Build, list, gate, and revoke in a catalog. |

Flags that decide behaviour:

| Flag | Commands | Meaning |
|---|---|---|
| `--runner hf\|ollama\|hf,ollama\|none` | `get` | Landing zone(s); default `hf` |
| `--accept-new-key` | `get`, `verify` | Accept a changed publisher key (rotation); first contact pins automatically |
| `--no-pin` | `verify` | Do not read or write the pin store (signature and expiry only; no rollback memory) |
| `--min-endorsements N` | `get` | Refuse below N valid community endorsements |
| `--require-manifest` | `get` | Exit 1 instead of downloading unverified |
| `--allow-pickle` | `get` | Permit exec-risk files (refused by default) |
| `--no-seed` | `get` | Exit after download |
| `--allow-private-webseeds` | `get`, `seed`, `verify`, `endorse`, `daemon`, `web`, `catalog verify` | Permit loopback/private webseeds, which a LAN mirror needs (it turns off the outbound SSRF filter). Refused on a reachable bind, and by `get` when a daemon owns the transfer |
| `--no-upnp` | `get`, `seed`, `daemon`, `web` | Do not ask the router to forward the port (UPnP/NAT-PMP is on by default) |
| `--bind-interface` | the same four | Pin libtorrent's sockets to one device (a VPN). UPnP/NAT-PMP/LSD off, missing device refuses the start. Webseed and catalog fetches are *not* covered — [details](https://planula.dev/docs/privacy/) |
| `--v2-only` | `pack` | Pure v2 torrent |
| `--allow-restricted` | `pack` | Non-allowlisted license, with LICENSE + NOTICE in payload |

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PLANULA_HOME` | `~/.planula` | Keys, catalog, downloads, TOFU pins, fastresume |
| `PLANULA_CATALOG` | `$PLANULA_HOME/catalog` | Default catalog for every command that takes `--catalog` |
| `PLANULA_DAEMON` | `http://127.0.0.1:7337` | Daemon control URL |
| `SOURCE_DATE_EPOCH` | unset | Fixed timestamp for `pack`, so independent packers produce identical signed bytes |
| `PLANULA_DOWNLOADS` | `$PLANULA_HOME/downloads` | Default download root for `get`, `daemon` and `web`; `--dest`/`--downloads` win, and a `--dest` outside the daemon's root is refused |
| `PLANULA_TOKEN` | generated | Require `X-Planula-Token` on web writes. Unset: read from (or created in) `$PLANULA_HOME/web.token` (0600); `--no-token` opts out |
| `PLANULA_ALLOWED_HOSTS` | bind address | Extra `Host` values the node answers, for a proxy in front |
| `HF_HOME` / `HF_HUB_CACHE` | `~/.cache/huggingface` | HF cache root: the landing zone writes here, and `hf://` verification reads cached snapshots here |
| `OLLAMA_MODELS` | probed | Ollama's model store (`/usr/share/ollama/.ollama/models`, then `~/.ollama/models`) |

| Path under `$PLANULA_HOME` | Contents |
|---|---|
| `keys/publisher.json` | Your Ed25519 private key. Back this up. |
| `web.token`, `daemon.token` | Write tokens (mode `0600`), created on first use and reused across restarts |
| `known_publishers.json` | TOFU pins: org → pinned pubkey and key id |
| `revocations.json` | Revocations already seen, per catalog. Deleting it forgets them. |
| `catalog/` | Index, manifests, torrents, verification reports, revocations, endorsements |
| `downloads/` | Torrent payloads (still seeding) |
| `resume/` | libtorrent fastresume data — safe to delete, costs a re-check |

| Port | Process |
|---|---|
| 6881 tcp/udp | Peer traffic (BitTorrent + uTP) |
| 7337 | Daemon control API (loopback JSON) |
| 7338 | `planula webseed` HTTP |
| 7339 | `planula web` HTTP (UI + `/catalog/`) |

## Security model and non-goals

**What the design protects against**

| Threat | Defence |
|---|---|
| Tampered payload on a webseed or in the swarm | Per-file SHA-256 in the signed manifest; v2 per-block Merkle trees |
| Forged or edited manifest | Ed25519 signature over JCS-canonical JSON and sorted `SHA256SUMS` |
| Silent key swap | TOFU pin; a changed key aborts and requires explicit action |
| Compromised publisher | Catalog revocation, checked on every `get`/`verify`/endorse count |
| Malicious payload content | Path traversal rejection (validated at signature-check time, not just in the report), pickle refusal derived from the file's real extension, GGUF/safetensors structural checks, size cross-check, extra-file detection |
| A web page you visit poking your local node | Host allowlist, `Origin` check, `Content-Type: application/json` requirement, no CORS, `OPTIONS` refused |
| A manifest or catalog pointing at `169.254.169.254` or `localhost` | Webseed probes resolve and refuse private, loopback, link-local and metadata addresses; redirects into those ranges are refused too. `--allow-private-webseeds` is the explicit opt-out |
| Swapped torrent in a catalog | btih compared against the signed manifest |
| "It is signed so it must be good" | Endorsements are separate, per-revision, and exclude the publisher |

**What it does not do**

- **Not anonymity.** BitTorrent exposes your IP to peers. Use a VPN if that
  matters; Planula does not pretend otherwise.
- **Not censorship-proof against a network that blocks BitTorrent.** It removes
  the single-host dependency, not the ability of an ISP to drop the protocol.
- **Not an availability guarantee.** A model with no seeders and no webseed is
  gone. The catalog keeps the metadata; the bytes need someone.
- **Not a license launderer.** The allowlist gates what may be packed, and the
  manifest records the model's own license. It never relicenses weights.
- **Not a moderation system.** Endorsements and catalog PRs are community
  signals, not a court.
- **TOFU has a first-use problem.** The first key you see for a publisher is
  trusted. Compare fingerprints out of band if the stakes are high.

The full threat model, including what each check does and does not prove, is in
[docs/trust-model.md](https://github.com/eno1dog/Planula/blob/main/docs/trust-model.md).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: libtorrent` | Python 3.14 has no wheel yet. Use 3.11–3.13 (`uv python install 3.13`). |
| `planula doctor` says no v2 support | You have a v1-only libtorrent build (common on distro packages). Install the wheel in a venv (`uv tool install git+https://github.com/eno1dog/Planula` until it is on PyPI). |
| HF landing made a copy, not a hardlink | Download dir and HF cache are on different filesystems. Set `HF_HOME` next to `PLANULA_HOME`. |
| Ollama import says "model store not found" | Set `OLLAMA_MODELS` or run Ollama once so it creates its store. |
| `Publisher key for … does not match` | The key changed under a pinned publisher. Confirm the rotation out of band before `--accept-new-key`. |
| Webseed probe fails | The host must support HTTP Range (206). Many "download" endpoints do not. |
| `hf://` verify says no cache entry / snapshot | Check `HF_HUB_CACHE` or `HF_HOME`, the ref/commit, and that the snapshot was landed by `planula get --runner hf`; see [troubleshooting](https://github.com/eno1dog/Planula/blob/main/docs/troubleshooting.md). |
| Windows: paths too long / firewall prompt | Enable long paths; allow `planula.exe` on private networks. |
| Web UI refuses `get`/`publish` | The node is token-gated. Paste the token from `$PLANULA_HOME/web.token` into **this node → token** (the UI shows an unlock banner) or send `X-Planula-Token`. |

More: [docs/troubleshooting.md](https://github.com/eno1dog/Planula/blob/main/docs/troubleshooting.md).

## Repository layout

```
planula/            the package — manifest, keys, checks, torrent, engine,
                    daemon, web, webseed, hf_cache, ollama_runner, catalog
tests/              unit + loopback integration tests (`-m "not network"`)
docs/               MkDocs Material site (strict build); reference/ = design record
scripts/            check_release.py (release gate), make_badges.py, build_site.py,
                    deploy_site.sh, check_actions_pinned.py, verify_smoke.py
packaging/          Homebrew formula, systemd units, Caddyfile, PyInstaller spec
.github/workflows/  ci, release, codeql, scorecard, docs, container, testpypi
```

Build the docs locally with `uv sync --group docs && uv run mkdocs serve`.

## Documentation, contributing, license

- **User docs** — [docs/](https://github.com/eno1dog/Planula/tree/main/docs): install, quickstart, publishing,
  self-hosting, trust model, CLI reference, FAQ, troubleshooting.
- **Design record** — [docs/reference/](https://github.com/eno1dog/Planula/tree/main/docs/reference): protocol internals,
  trust design, legal analysis, seeding economics.
- **Contributing** — [CONTRIBUTING.md](https://github.com/eno1dog/Planula/blob/main/CONTRIBUTING.md). DCO, not a CLA;
  `git commit -s`. Run `uv run ruff check . && uv run pytest` before a PR.
- **Security reports** — [SECURITY.md](https://github.com/eno1dog/Planula/blob/main/SECURITY.md), never a public issue.
- **Governance** — [governance/](https://github.com/eno1dog/Planula/tree/main/governance): roles, maintainers,
  roadmap, release process, trademark.

License:

- **Code** — [Apache-2.0](https://github.com/eno1dog/Planula/blob/main/LICENSE), with [NOTICE](https://github.com/eno1dog/Planula/blob/main/NOTICE).
- **Catalog metadata** (manifests, index, revocations, endorsements) —
  [CC0-1.0](https://github.com/eno1dog/Planula/blob/main/LICENSE-CATALOG).
- **Docs** — Apache-2.0, same as the code.
- **Model weights** — the model's own license, recorded as `license.spdx` in
  its manifest. The packer refuses anything off the allowlist without
  `--allow-restricted` plus the license files in the payload.

---

*Every download founds a reef.*
