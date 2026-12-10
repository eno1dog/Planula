# Quickstart

Five minutes, two terminals, one model. This uses only your machine, so it works
offline and does not depend on any public catalog.

You need a model directory — any open-weight model you already have, or a small
synthetic one for a dry run:

```bash
mkdir -p my-model
head -c 20M /dev/urandom > my-model/weights.gguf
printf 'Apache-2.0\n' > my-model/LICENSE
```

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
  --runner none
```

`get` finds `manifest.json` next to the `.torrent`, verifies the signature, then
verifies every file hash after the transfer. `--runner none` skips the landing
step for this dry run; the default is `hf`.

You should see the progress bar, then `✓ Signed by acme (...)`, then
`✓ All 2 files verified`. Compare the result:

```bash
cmp my-model/weights.gguf downloads/my-model/weights.gguf && echo "byte-identical"
```

## 5. Land it where your tools look

Drop `--runner none` and `get` hardlinks the verified files into the Hugging Face
cache layout, so `transformers` loads them with no changes:

```bash
planula get acme__mymodel.planula/my-model.torrent --dest ./downloads
```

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
planula verify ./downloads/my-model --manifest acme__mymodel.planula/manifest.json
```

This runs the full suite: signature, license, payload paths, exec-risk files,
format headers, file sizes. Checks that cannot run are reported as `skip`, never
as a silent pass.

## 7. Keep it alive

A `planula get` keeps seeding until you stop it. To make transfers survive the
terminal, start the daemon and let it own the swarm:

```bash
planula daemon          # terminal 3
planula status          # in another terminal
planula get acme/mymodel --catalog ./catalog
```

When a daemon is running, `get` hands the transfer to it and returns after
verification, leaving the swarm alive. `planula stop <id>` pauses one torrent and
saves fastresume; re-adding it later checks existing pieces instead of starting
over.

## Downloading from a shared catalog

A catalog is just a URL that serves `index.json` plus manifests and torrents:

```bash
planula get acme/mymodel --catalog http://127.0.0.1:8080/catalog/
```

Read [Publish a model](publishing.md) to build your own catalog, or
[Run a node](self-hosting.md) to serve one to other people.

## What to read next

- [Trust model](trust-model.md) — what verification does and does not prove.
- [CLI reference](cli.md) — every command and flag.
- [Troubleshooting](troubleshooting.md) — when zero peers is a firewall, not a
  dead swarm.
