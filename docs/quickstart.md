# Quickstart

Two terminals and a few minutes, using only your machine. It works offline
and does not depend on any public catalog.

You need a model directory — any open-weight model you already have, or a small
synthetic one for a dry run:

```bash
mkdir -p my-model
python3 - <<'EOF'
import json, pathlib

d = pathlib.Path("my-model")
# A minimal, valid GGUF container: magic, version 3, no tensors, no metadata.
# Real weights are not needed to exercise pack, seed, download and verify.
header = b"GGUF" + (3).to_bytes(4, "little") + (0).to_bytes(8, "little") + (0).to_bytes(8, "little")
(d / "weights.gguf").write_bytes(header + b"\0" * (4 * 1024 * 1024 - len(header)))
(d / "config.json").write_text(json.dumps({"model_type": "demo"}) + "\n")
(d / "LICENSE").write_text("Apache-2.0\n")
EOF
```

`python3` is already required by Planula, and this avoids `head -c 20M`, which
BSD `head` (macOS) does not accept.

## 1. Publisher identity and catalog

```bash
planula init
```

This writes an Ed25519 key to `~/.planula/keys/publisher.json` (mode `600`),
prints a fingerprint like `ed25519:sha256:1a2b3c4d5e6f7a8b`, and creates an empty
catalog at `~/.planula/catalog`. That fingerprint is what other people will
compare when they pin you. Running it again is safe: an existing key or catalog
is left alone. `planula pack` generates a key automatically if you skip this.

Only want the key? `planula keygen` does exactly that.

## 2. Pack the model

```bash
planula pack ./my-model \
  --name acme/mymodel \
  --license Apache-2.0 \
  --description "Tiny test model"
```

Output, in `acme__mymodel.planula/`:

| File | What it is |
|---|---|
| `my-model.torrent` | Hybrid v1+v2 torrent with per-file SHA-256 Merkle trees |
| `manifest.json` | Signed manifest: file list, hashes, magnet, license, publisher |
| `SHA256SUMS` | `sha256sum -c`-compatible text, also signed |
| `verification.json` | The pack-time check report |

The torrent's name is the content directory's name (`my-model`), and manifest
paths are torrent-relative (`my-model/weights.gguf`). That matters when you seed:
`--save-path` must be the *parent* of `my-model`, not `my-model` itself.

## 3. Seed it

In terminal 1:

```bash
planula seed acme__mymodel.planula/my-model.torrent --save-path . --bind 127.0.0.1 --port 6881
```

The bind is `127.0.0.1` here to avoid a firewall prompt on a local test. For a
real swarm use the default `0.0.0.0` and open the port.

## 4. Fetch it

In terminal 2:

```bash
planula get acme__mymodel.planula/my-model.torrent \
  --dest ./downloads \
  --peer 127.0.0.1:6881 \
  --runner none \
  --no-seed
```

`get` finds `manifest.json` next to the `.torrent`, verifies the signature and
every file hash after the transfer, then runs the rest of the check suite on the
bytes it just wrote. `--runner none` skips the landing step for this dry run; the
default is `hf`. `--no-seed` returns after verification — without it the command
keeps seeding and does not exit until you press Ctrl-C (that is step 7's job).

You should see the progress bar, then `✓ Signed by acme (...)`, then
`✓ All 3 files verified` and the check count. Compare the result:

```bash
cmp my-model/weights.gguf downloads/my-model/weights.gguf && echo "byte-identical"
```

## 5. Land it where your tools look

Drop `--runner none` and `get` hardlinks the verified files into the Hugging Face
cache layout, so `transformers` loads them with no changes:

```bash
planula get acme__mymodel.planula/my-model.torrent --dest ./downloads
```

The snapshot is repo-relative: if the manifest records an `upstream.path` for
the same repository, the landed files keep that subdirectory so Hugging Face
loading and `hf://` verification agree on where they live. `get` also writes
`refs/main`, so the snapshot it just landed can be verified directly with
`hf://acme/mymodel@main`.

For a GGUF pack, ask for Ollama import instead (zero-copy: the blob is a
hardlink, not a second copy):

```bash
planula get acme__mymodel.planula/my-model.torrent --dest ./downloads --runner ollama
ollama run acme/mymodel
```

`--runner hf,ollama` lands in both. Safetensors-only packs cannot go to Ollama —
it speaks GGUF — so those land in the HF cache for transformers.

## 6. Verify without downloading

```bash
planula verify ./downloads --manifest acme__mymodel.planula/manifest.json \
  --no-webseed-check
```

`--no-webseed-check` is for this local dry run only: the pack has no webseed, and
the `webseed-floor` check fails a manifest that has none, because a swarm with no
webseed and no peers cannot be downloaded. A published model should have one.

The content root is `./downloads`, not `./downloads/my-model`: files land as
`<dest>/<torrent-name>/…`, and the manifest's paths are relative to `<dest>`.
Passing `./downloads/my-model` directly also works — the single wrapper
directory is mapped safely — as do flat single-file packs.

To check bytes already in the Hugging Face cache, name the cached snapshot:

```bash
python -m planula.verify hf://acme/mymodel@<rev> \
  --manifest acme__mymodel.planula/manifest.json --no-webseed-check
```

`rev` may be a 16-hex Planula revision slot, a 40-hex Hugging Face commit, or a
branch name resolved through `refs/<branch>` (`main` by default in the cache).
The cache is found through `$HF_HUB_CACHE`, `$HF_HOME/hub`, or
`~/.cache/huggingface/hub`. With `--manifest` no peer or catalog is needed; a
local `--catalog` can supply the manifest by matching model id instead. The
snapshot's leaf symlinks may point only at regular files directly in that model
entry's `blobs/` directory; any other symlink fails, and every signed digest
still has to match.

This runs the full suite: signature, signed freshness/rollback, license, payload
paths, exec-risk files, format headers, file sizes, torrent binding, the
upstream revision claim (when the manifest names one), and the webseed floor.
`upstream-match` asks Hugging Face for that commit's metadata; offline it is
reported as `skip`, and `--no-upstream-check` disables it explicitly. Checks
that cannot run are reported as `skip`, never as a silent pass.

## 7. Keep it alive

A `planula get` keeps seeding until you stop it. To make transfers survive the
terminal, start the daemon and let it own the swarm:

```bash
planula catalog add acme__mymodel.planula   # index it in ~/.planula/catalog
planula daemon                             # terminal 3
planula status                             # in another terminal
planula get acme/mymodel --peer 127.0.0.1:6881
```

`get` by model id uses the catalog `init` created, so no `--catalog` is needed.
Point it elsewhere with `--catalog URL` or `$PLANULA_CATALOG`.

When a daemon is running, `get` hands the transfer to it and returns after
verification, leaving the swarm alive. `planula stop <id>` pauses one torrent and
saves fastresume; re-adding it later checks existing pieces instead of starting
over.

## Downloading from a shared catalog

A catalog is just a URL that serves `index.json` plus manifests and torrents:

```bash
planula get acme/mymodel --catalog http://127.0.0.1:7339/catalog/
```

Read [Publish a model](publishing.md) to build your own catalog, or
[Run a node](self-hosting.md) to serve one to other people.

## What to read next

- [Trust model](trust-model.md) — what verification does and does not prove.
- [CLI reference](cli.md) — every command and flag.
- [Troubleshooting](troubleshooting.md) — when zero peers is a firewall, not a
  dead swarm.
