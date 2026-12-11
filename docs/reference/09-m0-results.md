# Early transfer results — proof of life

The first milestone ("M0" in the design record) was a single-machine spike.

**Date:** 2026-11-14 · **Planula 0.1.0** · libtorrent 2.1.1.0 (PyPI wheel) · Python 3.13

Goal: prove the core loop on one
machine — pack → seed → get → verify → land — with a real open-weight model,
plus independent-client interop.

## Exit criteria

| Criterion | Status | Evidence |
|---|---|---|
| Two-terminal transfer (real model) | ✅ | SmolLM2-135M-Instruct Q8_0 GGUF, 144,811,072 bytes, Apache-2.0. `planula pack` → `planula seed --bind 127.0.0.1 --port 26882` → `planula get --peer 127.0.0.1:26882`. Result byte-identical (`cmp`), sha256 `c4a3dd03…d6ce66a` matches the original HF download. |
| Independent-client interop | ✅ | Transmission 4.1.4 (transmission-cli, own C libtorrent — an independent implementation, arguably stronger than qBittorrent which shares our libtorrent). Full cycle: local HTTP tracker announce → peer-wire → download of our **hybrid v1+v2** torrent. Byte-identical result. `transmission-show` reports both infohashes matching planula's output. |
| Signature verification | ✅ | ed25519 dual signatures (JCS-canonical JSON + sha256sum text) verified in `planula get` and standalone `planula verify`. |
| HF-cache landing | ✅ | `models--<org>--<name>/blobs/<sha256>` hardlinks (nlink=2, zero copy), `snapshots/<revision>/` symlinks, `refs/main`. Notably the blob name equals the file's canonical sha256 — content addressing checks out end to end. |
| Webseed availability floor | ✅ | Covered by `tests/test_engine.py::test_webseed_floor` (see findings). |
| Test suite | ✅ | 21 passed (manifest signing/TOFU/license gate, torrent determinism/infohash rules, two-session transfer, webseed floor, HF cache). |

qBittorrent GUI itself wasn't driven (no GUI automation); transmission-cli
stands in as the independent client. If qBittorrent interop is wanted
formally, `interop.torrent` + a seeder reproduce the setup in minutes.

## Findings (libtorrent 2.1.1 Python bindings)

Probed empirically before writing code — recorded so nobody re-learns these:

1. **`lt.list_files(path)`** — the 2-arg form is `list_files(path, predicate,
   flags)` where the 2nd positional is a *filter callback*, not flags.
   Passing `create_torrent.no_attributes` (an int) there raises
   `TypeError: 'int' object is not callable`. Correct: `lt.list_files(path)`
   → list of `create_file_entry` with `filename` (relative to the content's
   parent dir) and `size`.
2. **`info_hashes()`**: `ih.v1` / `ih.v2` are *properties* (sha1_hash /
   sha256_hash objects, `str()` gives hex); `has_v1()` / `has_v2()` are
   methods. `torrent_info.v1()` / `.v2()` do **not** exist.
3. **Single-file torrents are flat**: torrent name = file basename, stored at
   `save_path/<basename>` — no wrapper directory. Manifest paths for single
   files must be the bare basename.
4. **Hybrid torrents get `.pad` files** (BEP 47) between files;
   `ti.num_files()` counts them. Count real files via
   `files().file_flags(i) & lt.file_flags_t.flag_pad_file`.
5. **Peers API**: `atp.peers = [(host, port)]` and
   `handle.connect_peer((host, port))` both work. `lt.tcp` and
   `handle.add_peer` don't exist in these bindings.
6. **`set_creation_date(0)`** works and is required for deterministic output:
   two packs of identical bytes are byte-identical .torrent files (tested).
7. **SSRF mitigation blocks loopback *trackers* too**, not just webseeds.
   The `seed` command gained `--allow-private-webseeds` for local testing
   (the mini-tracker interop test needs it).
8. **Disk-flush race**: `status().is_seeding` can be true while the disk
   thread is still flushing — large files may be missing moments later.
   `engine.run_until_complete` now calls `flush_cache()` and waits until
   every non-pad file exists at full size before returning.

## Findings (webseeds)

- **Python's `http.server` does not support `Range` requests.** v1 webseed
  downloads can stream a full-body 200, but **v2/hybrid block requests need
  proper `206 Partial Content`** — with a naive server they stall at ~0.1%
  forever. Real webseed hosts (R2/S3/nginx/CDNs) all support ranges. With a
  range-capable server, hybrid **and** v2-only torrents complete over webseeds
  in ~1s on libtorrent 2.1.1. The webseed-floor test carries its own
  range-capable handler and documents this.
- Consequence for M2: any Planula webseed must be a range-supporting host
  (true for every serious object store / CDN).

## Test rig

The interop rig lives outside the repo (throwaway): a ~40-line Python HTTP
tracker (BEP 3 + BEP 23 compact peers, `mini_tracker.py`) plus
`planula seed --allow-private-webseeds`. Torrent was repacked with
`trackers=["http://127.0.0.1:26890/announce"]` — same infohashes, since
trackers live outside the info dict, so the signed manifest stays valid.

## Model provenance

- SmolLM2-135M-Instruct Q8_0 GGUF, 144,811,072 bytes
- sha256 `c4a3dd037301b6ecea31d6da37f5cd793ead920dd5ddfe6d589294628d6ce66a`
- Source: `unsloth/SmolLM2-135M-Instruct-GGUF` (the original
  `HuggingFaceTB/...` path returned 401 on fetch day; unsloth mirror is the
  same Apache-2.0 artifact)
- Base model: HuggingFaceTB/SmolLM2-135M-Instruct (Apache-2.0)
