# M0 Playbook — the Two-Terminal Spike

Goal: prove the whole pipeline in this project folder in 1–2 days. Every step uses only verified APIs (doc 01) and verified pricing/config (docs 02, 03, 07).

## Exit criteria

1. `qmodel pack` a real ~500 MB GGUF → hybrid v1+v2 `.torrent` + signed manifest.
2. Seed from one process; download from a **second** process; per-file SHA-256 verification passes.
3. qBittorrent can join the same swarm (interop proof).
4. Download lands in a valid HF-cache layout that `transformers`/offline tools can read.

## Step 0 — Environment

```bash
cd "/Users/liammecklenburg/Desktop/AI Projects/12_QModel"
uv init --python 3.13          # libtorrent wheels top out at 3.13 (doc 01)
uv add libtorrent pynacl rfc8785 typer rich
```

Verify: `uv run python -c "import libtorrent as lt; print(lt.__version__)"` → 2.1.1 (note: lacks the v2-webseed coalescing fix from 2.1.2 — acceptable for M0; do not rely on v2-webseed perf numbers).

Repo layout to converge on:

```
qmodel/
  __init__.py
  cli.py            # typer app: pack / get / seed / keygen / info
  torrent.py        # make_torrent wrapper (doc 01 §2)
  engine.py         # session, alert loop, download/seed (doc 01 §2)
  manifest.py       # schema, JCS canonicalization, ed25519 signing (doc 02 §7)
  hf_cache.py       # landing-zone writer (doc 02 §6)
  catalog/          # local index for the spike
tests/
```

## Step 1 — `qmodel keygen`

Ed25519 via PyNaCl; write `~/.qmodel/keys/{publisher.pub,publisher.key}` (base64, minisign-interop format per doc 02 §2). 30 lines.

## Step 2 — `qmodel pack <dir> --name org/model`

1. Walk the directory (single GGUF or safetensors dir).
2. Compute per-file SHA-256 (this is also the future HF-cache blob name — doc 02 §6).
3. Build the **hybrid** torrent (default, no flags) with `create_file_entry` + `set_piece_hashes` per doc 01 §2. Trackers: `udp://tracker.opentrackr.org:1337/announce` (public, works for the spike); piece_size 0 (auto) — record what libtorrent chose.
4. Webseed: for the spike, serve the directory with `python -m http.server` and point `add_url_seed` at it (this simulates the R2 floor; remember the trailing `/` + exact layout rule from doc 01 §Webseeds).
5. Emit `manifest.json` (doc 02 §7 schema): JCS-canonicalize with `rfc8785`, ed25519-sign the canonical bytes with signature field empty, also produce the `SHA256SUMS` text manifest and sign it (the sha256sum-convention second payload).
6. Output: `<name>.torrent`, `manifest.json`, `SHA256SUMS`, `SHA256SUMS.minisig`, and print the magnet (both `xt` params, `tr`, `ws`, `dn`, `xl` — doc 03 §6 template).

## Step 3 — `qmodel seed <torrent>` (terminal 1)

- `seed_mode` flag (files already verified by pack), alert loop from doc 01 §2, print peer/transfer stats.
- Confirm the process announces: visible in tracker scrape (`curl "https://tracker.opentrackr.org/scrape?info_hash=..."` or just watch `tracker_reply_alert`).

## Step 4 — `qmodel get <magnet-or-torrent>` (terminal 2)

- Fresh session (different save path or second machine on the LAN — **kill the http.server to prove peer transfer works without the webseed, then restart it to prove the floor works with zero peers**).
- On `torrent_finished_alert`: verify every file against the manifest SHA-256s, verify the manifest signature against the pinned publisher key (TOFU — this is the "first use"), then install into HF-cache layout via `hf_cache.py` (hardlink blobs, symlink snapshot, `refs/main`, revision = sha256(manifest)[0:16]).
- **Keep seeding after completion** (the default; `--no-seed` exists for one-shot).

## Step 5 — Interop + landing-zone checks

- Open the `.torrent` in qBittorrent → confirm it joins the swarm and downloads from both the seeder and the webseed.
- `HF_HUB_OFFLINE=1 python -c "from transformers import AutoConfig; print(AutoConfig.from_pretrained('org/model'))"` (or a GGUF: `llama-server -m <snapshot path>`; optionally `ollama create` from a generated Modelfile, `lms import --symbolic-link` for LM Studio — doc 05).

## Step 6 — Record results in this repo

[M0 results](09-m0-results.md): libtorrent version + auto piece size chosen, transfer rates (peer vs webseed), what broke. Anything that contradicts the reference docs gets a correction note.

## Known traps (from research)

- Webseed URL must be a root ending in `/` with the exact `<torrent-name>/<file>` layout beneath it.
- PyPI libtorrent 2.1.1 = no v2-webseed coalescing fix; if webseed + v2 seems slow, that's why (not our bug).
- `save_path` is mandatory; empty raises.
- Don't use `set_alert_notify` from Python — poll `pop_alerts()`.
- Test with a real GGUF (e.g. a ~500 MB quant) not synthetic files — real tensor files exercise the shard layout.

## After M0

M1 (per ARCHITECTURE.md §10): full CLI + FastAPI index with web UI + catalog as git-mirrorable JSON. Name decision (doc 06 §6) must happen before anything public.
