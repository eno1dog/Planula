# Planula

[![CI](https://github.com/planula-ai/planula/actions/workflows/ci.yml/badge.svg)](https://github.com/planula-ai/planula/actions/workflows/ci.yml)
[![CodeQL](https://github.com/planula-ai/planula/actions/workflows/codeql.yml/badge.svg)](https://github.com/planula-ai/planula/actions/workflows/codeql.yml)
[![PyPI](https://img.shields.io/pypi/v/planula.svg)](https://pypi.org/project/planula/)
[![Python versions](https://img.shields.io/pypi/pyversions/planula.svg)](https://pypi.org/project/planula/)
[![License: Apache-2.0](https://img.shields.io/badge/code-Apache--2.0-blue.svg)](LICENSE)
[![Catalog: CC0-1.0](https://img.shields.io/badge/catalog-CC0--1.0-lightgrey.svg)](LICENSE-CATALOG)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/planula-ai/planula/badge)](https://scorecard.dev/viewer/?uri=github.com/planula-ai/planula)

**Open-weight AI models, distributed by swarm. Every download founds a reef.**

A planula is the tiny free-swimming coral larva that lands somewhere new and
founds an entire reef. Planula the tool does the same for open-weight AI
models: download them over BitTorrent v2 swarms, verify them against signed
publisher manifests, land them in the tools you already use, and keep
seeding so the swarm grows with every download.

New here? Start with **[the quickstart](docs/quickstart.md)** or run
`planula doctor` after installing.

## Install

```bash
uv tool install planula   # or: pipx install planula   # or: pip install planula
planula doctor            # checks libtorrent, disk, HF cache, ports — 2 seconds
```

Requires Python 3.11–3.13. `libtorrent` ships binary wheels for Linux, macOS,
and Windows on those versions; there is no compiler step.

<details>
<summary>Other ways to install</summary>

**Docker (CLI in a container):**

```bash
docker run --rm -it -v planula-data:/data -v "$PWD:/models" \
  ghcr.io/planula-ai/planula:latest --help
```

**Homebrew (macOS):**

```bash
brew tap planula-ai/tap && brew install planula
```

**From a release binary** — each GitHub Release carries
`planula-v<version>-<os>-<arch>.zip` for Linux, macOS, and Windows, plus
`SHA256SUMS.txt` and build provenance; no Python needed. See
[install](docs/install.md#release-binary).

**From source:**

```bash
git clone https://github.com/planula-ai/planula && cd planula
uv sync && uv run planula --help
```

</details>

## Quick start

```bash
planula keygen                       # one-time publisher identity (ed25519)
planula pack ./model-dir --name acme/mymodel --license Apache-2.0 --webseed https://cdn.example.com/models/
planula seed acme__mymodel.planula/mymodel.torrent --save-path .

# second machine (or second terminal):
planula get acme__mymodel.planula/mymodel.torrent --peer 192.168.1.10:6881
```

Downloads verify against `manifest.json` (JCS-canonical JSON + sha256sum
text, both ed25519-signed), land in the Hugging Face cache layout
(zero-copy hardlinks), and keep seeding by default.

**Ollama auto-import** — `--runner ollama` populates straight into Ollama,
zero-copy: Ollama content-addresses blobs by the same sha256 our manifests
carry, so import = hardlink + `ollama create` (no second copy of the
weights; the download keeps seeding):

```bash
planula get huggingfacetb/smollm2-135m-instruct-q8_0 --catalog ./catalog --runner ollama
ollama run huggingfacetb/smollm2-135m-instruct-q8_0
```

`--runner hf,ollama` lands in both. Safetensors-only packs can't go to
Ollama (it speaks GGUF) — those land in the HF cache for transformers.

## The full system

**Daemon** — a persistent session so transfers survive the CLI exiting,
DHT stays warm, and interrupted downloads resume instead of restarting:

```bash
planula daemon            # start (downloads + seeding continue in background)
planula status            # watch
planula get <torrent-or-org/model>   # auto-delegates to the daemon
planula stop <id>         # pause one torrent (fastresume saved)
```

Every completed torrent writes fastresume; re-adding it checks existing
pieces and resumes — a re-`get` after restart is seconds, not a re-download.

**Webseed floor** — zero peers never means unavailable:

```bash
planula webseed ./models-dir --port 7338    # self-host (range-capable)
```

Real deployments should point `--webseed` at any range-supporting static
host (R2/S3/nginx/CDN). Note: magnets can't bootstrap from a webseed
alone (BEP 19 serves pieces, not metadata) — that's why the catalog also
serves each `.torrent`.

**Catalog** — `planula get org/model`, discovery without trust (manifests
carry their own signatures; the catalog is just an index):

```bash
planula catalog init ./catalog
planula catalog add acme__mymodel.planula --catalog ./catalog
planula catalog verify ./catalog   # the CI gate for catalog PRs:
                                   # signatures, licenses, revocations,
                                   # webseed range-probes
planula get acme/mymodel --catalog ./catalog
planula catalog revoke <keyId> --reason "key compromise" --catalog ./catalog
```

Revoked publisher keys fail `get` and `verify` loudly.

**Web UI** — `planula web` is the whole system behind a browser: browse the
catalog, watch live downloads, publish new models — and it *serves* the
catalog so other people's CLIs can use your node as their index:

```bash
planula web --catalog ./catalog --port 8080 [--token sekrit]
# you:      open http://localhost:8080
# anyone:   planula get acme/mymodel --catalog http://you:8080/catalog/
```

Downloads through the web UI go through the embedded daemon, verify against
the signed manifests, and can auto-import into Ollama (checkbox) — same
trust model, friendlier door. `--token` protects the action endpoints
(get/publish) when you share beyond localhost.

## Verification & community trust

A valid signature only proves *who* published — not that the payload is
what it claims to be. So every model runs through a check suite at every
stage where bytes exist:

```bash
planula verify org/model --catalog ./catalog   # human-readable report
planula verify ./downloaded-dir --manifest manifest.json
```

| Check | Catches |
|---|---|
| signature + TOFU pin | forged/tampered manifests, key swaps |
| license allowlist | non-open-source models (protocol-level gate) |
| exec-risk | pickle-family files (`.bin/.pt/.pkl` — code execution on load) |
| payload paths | traversal (`../`), absolute paths, symlink smuggling |
| GGUF format | mislabeled/corrupt files (magic, version, tensor counts) |
| safetensors format | hostile headers (out-of-bounds/overlapping regions) |
| file sizes | manifest/reality drift |
| torrent btih | catalog torrent swap |
| webseed floor | dead zero-peer swarms, wrong-root mirrors (size cross-check) |

Checks that couldn't run are reported as **skip**, never a silent pass.
The report is a portable artifact (`verification.json` ships with every
pack; `planula verify --json` for CI).

**Community endorsements** — the "is this actually good" layer beyond
"was it signed". Anyone who downloads and verifies a model can vouch for
it with their own key:

```bash
planula endorse org/model --catalog ./catalog --content ./downloads/org__model \
    --org reef-guild --note "ran it, outputs sane"
planula get org/model --catalog ./catalog --min-endorsements 1
```

Endorsements are ed25519 signatures binding {modelId, revision,
checksDigest} — they can't be replayed onto a different release or a
different check outcome. Publisher self-endorsements don't count;
revoked endorsers stop counting; one vouch per key per model.
Contributing endorsements to a shared catalog is a git PR — community
moderation for free. The web UI shows endorsement counts on cards, the
verifier list in the model detail, and an Endorse button.

## How it works

- **BitTorrent v2 hybrid torrents** — per-file SHA-256 Merkle trees verify
  every 16 KiB block as it arrives; hybrid v1+v2 keeps every client in the
  swarm (Transmission/aria2 still can't do pure v2).
- **Signed manifests are the trust root** — not the host, not the swarm.
  Publisher keys are pinned on first use (TOFU); a key change aborts loudly,
  and the catalog can revoke keys outright.
- **Webseeds are the floor, never the trust root** — R2/any static host
  keeps torrents alive at zero peers; per-file SHA-256 detects tampering.
  (Webseed hosts must support HTTP Range requests.)
- **Universal landing zone** — one download, zero duplicate bytes: HF cache
  (transformers), Ollama (generated Modelfile), LM Studio (`lms import`),
  llama.cpp (raw path).
- **Seeding on by default** — `--no-seed` if you must; the daemon keeps
  transfers alive between CLI invocations and resumes from fastresume.

## Reference documentation

User docs live in [`docs/`](docs/) and build with `mkdocs serve`:
install, quickstart, publishing models, self-hosting a node, the trust model,
CLI reference, and troubleshooting.

The design record lives in [`docs/reference/`](docs/reference/) — protocol
internals, trust design, competitive landscape, legal analysis, seeding
economics, and the build plan.

## Contributing

Planula uses the DCO, not a CLA. See [CONTRIBUTING.md](CONTRIBUTING.md) for the
dev setup, the catalog-PR flow, and what gets merged. Security reports go to
[SECURITY.md](SECURITY.md), never a public issue.

## License

- **Code** — [Apache-2.0](LICENSE), with [NOTICE](NOTICE).
- **Catalog metadata** (manifests, index, revocations, endorsements) —
  [CC0-1.0](LICENSE-CATALOG).
- **Docs** — [Apache-2.0](LICENSE), same as the code.
- **Model weights** — the model's own license, recorded as `license.spdx` in
  its manifest. Planula never relicenses weights; the packer refuses anything
  off the allowlist without `--allow-restricted` plus the license files in the
  payload.

