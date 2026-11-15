# BitTorrent v2 & libtorrent Reference

Verified against BEP 52/47/19/53 text, libtorrent source/docs, PyPI, and client release notes — 2026-11-14.

## 1. BitTorrent v2 (BEP 52)

### Info dictionary

A v2 `.torrent` has top-level keys `announce`/`announce-list`, `info`, and **`piece layers`**. The `info` dict contains:

| Key | Meaning |
|---|---|
| `name` | display name (advisory) |
| `piece length` | power of 2, **≥ 16 KiB** |
| `meta version` | must be `2` |
| `file tree` | nested path dict; each file has `"" : {length, pieces root}` |

`piece layers` maps each file's `pieces root` → concatenated hashes of one Merkle layer (chosen so one hash covers `piece length` bytes). Missing/mismatched layer = invalid torrent. Files smaller than one piece get no entry.

### Per-file Merkle trees

- Files split into **16 KiB blocks**; leaf hash = SHA-256 of each block; missing leaves beyond EOF are zero; root = `pieces root`.
- **The root is independent of `piece length`** → identical files in different torrents share the same root. This is the basis of cross-torrent seeding and mt's "hash the file, not the folder" quant rule. (BEP 38 `collections`/`similar` keys formalize this; libtorrent exposes `add_collection`/`add_similar_torrent`.)
- Wire protocol `hash request`/`hashes` messages (21/22/23) let peers fetch partial trees with proofs → **every 16 KiB block is verified as it arrives**, not per-piece.

### Infohashes & hybrid torrents

- v2 infohash = SHA-256 of bencoded `info` dict (32 bytes). v1 = SHA-1 (20 bytes).
- **Hybrid** torrents carry both v1 and v2 fields in the same `info` dict → two infohashes, two swarms, same storage. Required for v1-only clients (they use the v1 SHA-1 half). Multi-file hybrids need **BEP 47 pad files** (`.pad/N`, `attr: "p"`, zeros) in the v1 file list to make piece layouts match.
- Trackers/DHT announce v2 torrents with the SHA-256 infohash **truncated to 20 bytes**.

### Client support matrix (verified Nov 2026)

| Client | v2-only download | Hybrid | Webseeds | Notes |
|---|---|---|---|---|
| qBittorrent 5.x (libtorrent 2.0.x) | ✅ | ✅ | ✅ | creator supports v1/v2/hybrid (default hybrid) |
| Transmission 4.x | ❌ | ✅ (v1 half) | ✅ (v1) | cannot download pure v2 |
| aria2 | ❌ | ✅ (v1 half) | ✅ (v1) | can't even bdecode v2-only |
| rtorrent | ❌ | ✅ (v1) | partial | BEP 52 request open since 2020 |
| Deluge 2.x | ✅ (via libtorrent 2.0) | ✅ | ✅ | |

**Decision: create hybrid torrents by default; offer pure v2 as an alternative.**

### Piece size selection (v2)

Rules: power of 2, ≥16 KiB, libtorrent rejects >128 MiB; load limit 2,097,152 pieces. Verification granularity is always 16 KiB, so large pieces are cheap in v2 (only .torrent metadata and bitfield scale).

| Total size | Piece size | .torrent piece-layer size | Verdict |
|---|---|---|---|
| 50 GB | 4–8 MiB | 200–400 KB | fine |
| 200–500 GB | 8–16 MiB | 0.8–1 MB | fine |
| 1–1.5 TB | 16–32 MiB | 1.5–2.9 MB | good default |

**Rule of thumb: 8–16 MiB for 50–500 GB; 16–32 MiB above 1 TB.** `piece_size=0` = auto (verify heuristic empirically).

### Magnet URIs

- v1: `xt=urn:btih:<40-hex SHA-1>`; v2: `xt=urn:btmh:1220<64-hex SHA-256>` (multihash: 0x12=SHA-256, 0x20=len 32). Hybrid carries both `xt` params.
- Other params: `dn`, `xl` (size), `tr` (repeatable trackers), `ws` (repeatable webseeds), `so` (BEP 53 file select — sparsely supported), `x.pe`.
- libtorrent test magnets: `magnet:?xt=urn:btmh:1220caf1e1c30e81cb361b9ee167c4aa64228a7fa4fa9f6105232b28ad099f3a302e&dn=bittorrent-v2-test`

### Webseeds (BEP 19)

- `url-list` lives at the **top level, outside `info`** → adding webseeds does NOT change the infohash.
- Multi-file torrents: URL is a **root folder ending in `/`**; client appends `<torrent-name>/<file path>`. Single-file: trailing `/` → torrent name appended. Server needs plain static files + Range support.
- **v2 + webseed bug:** "fix web seed coalesced requests for v2 torrents" landed in libtorrent **2.1.2**, but **PyPI's latest wheel is 2.1.1** (as of 2026-11-14). Check `lt.__version__` at install; v2 webseed perf may be reduced on 2.1.1.
- SSRF mitigation: libtorrent blocks webseed URLs resolving to private/link-local ranges.

## 2. libtorrent Python bindings

### Version state

- PyPI `libtorrent` **2.1.1** (2026-08-10); wheels for **CPython 3.9–3.13** (manylinux/musllinux/macOS 14+/Windows). Upstream C++ is at 2.1.2. **Pin Python ≤ 3.13** (e.g., via `uv` + `.python-version`).
- Note: Pirate Face requires Python 3.12/3.13 for the same reason (no 3.14 wheels).

### Creating a torrent (hybrid by default)

```python
import os, sys, libtorrent as lt

def make_torrent(input_path, out_file, trackers, webseeds,
                 piece_size=0, v2_only=False, creator="QModel/0.1"):
    input_path = os.path.abspath(input_path)
    parent = os.path.split(input_path)[0]
    fs = []
    if os.path.isfile(input_path):
        fs.append(lt.create_file_entry(input_path, os.path.getsize(input_path)))
    else:
        fs = lt.list_files(input_path, lt.create_torrent.no_attributes)
    flags = lt.create_torrent.v2_only if v2_only else 0
    t = lt.create_torrent(fs, piece_size, flags)      # 0 = auto piece size
    for i, tr in enumerate(trackers):
        t.add_tracker(tr, i)
    for ws in webseeds:
        t.add_url_seed(ws)                              # BEP 19 url-list
    t.set_creator(creator)
    # t.add_collection("qmodel/<repo>")               # BEP 38, optional
    def progress(i): sys.stderr.write(f"\r{i}/{t.num_pieces()}")
    lt.set_piece_hashes(t, parent, progress)            # hashes all data
    with open(out_file, "wb") as f:
        f.write(lt.bencode(t.generate()))
```

- No flag = **hybrid** (sets both hash sets). `v2_only`/`v1_only` flags exist.
- All files must share a common root dir. `no_attributes` → deterministic cross-platform torrents. Avoid `modification_time` (breaks reproducible infohashes).
- `set_piece_hashes` releases the GIL but takes minutes-to-hours on TB corpora — run as a subprocess job with progress.

### Reading torrents & infohashes

```python
ti = lt.torrent_info("model.torrent")            # or lt.torrent_info(bytes)
ti.info_hashes()        # .v1 (sha1), .v2 (sha256, 32 bytes)
ti.v1(); ti.v2()        # which halves exist
ti.num_files(); ti.layout().file_path(i); ti.layout().file_size(i)
ti.total_size()         # includes hybrid pad files; size_on_disk() excludes
```

### Session + adding torrents + seeding

```python
ses = lt.session(lt.session_params({
    "listen_interfaces": "0.0.0.0:6881",
    "alert_mask": lt.alert.category_t.status_notification
                | lt.alert.category_t.error_notification,
    "user_agent": "qmodel/0.1",
}))
ses.add_dht_node(("router.bittorrent.com", 6881))
ses.add_dht_node(("dht.transmissionbt.com", 6881))

# from .torrent file:
atp = lt.add_torrent_params()
atp.ti = lt.torrent_info("model.torrent")
atp.save_path = "/data/models"                # REQUIRED
h = ses.add_torrent(atp)

# from magnet:
atp = lt.parse_magnet_uri("magnet:?xt=...&tr=...&ws=...")
atp.save_path = "/data/models"
h = ses.add_torrent(atp)                      # metadata via metadata_received_alert

# seeding already-downloaded files (skip re-hash):
atp.flags |= lt.torrent_flags.seed_mode
h = ses.add_torrent(atp)
# h.force_recheck() if unsure files match
```

Runtime webseeds: `h.add_url_seed(url)`, `h.remove_url_seed(url)`, `h.url_seeds()`; also `atp.url_seeds = [...]`.

### Alert loop (monitoring + completion)

```python
import time
while True:
    for a in ses.pop_alerts():
        if isinstance(a, lt.torrent_finished_alert):
            print("done:", a.torrent_name)          # keep seeding after this
        elif isinstance(a, lt.metadata_received_alert):
            ti = a.handle.torrent_file()            # magnet metadata now available
        elif isinstance(a, lt.torrent_error_alert):
            print("error:", a.error_message)
    s = h.status()
    print(f"\r{s.progress*100:6.2f}% peers={s.num_peers} "
          f"↓{s.download_rate/1e6:.1f}MB/s ↑{s.upload_rate/1e6:.1f}MB/s", end="")
    time.sleep(1)
```

Key alerts: `add_torrent_alert`, `metadata_received_alert`, `torrent_finished_alert`, `torrent_error_alert`, `state_update_alert` (via `ses.post_torrent_updates()`), `save_resume_data_alert`. `torrent_status.state`: checking_files / downloading_metadata / downloading / finished / seeding.

### Resume data (fast-restart seeding)

```python
h.save_resume_data(lt.torrent_handle.save_info_dict)
# in alert loop: blob = lt.write_resume_data_buf(a.params)
atp = lt.read_resume_data(open("x.fastresume","rb").read())
```

## 3. Pitfalls (verified)

1. **PyPI wheel 2.1.1 lacks the v2 webseed coalescing fix** (2.1.2 has it) — check `lt.__version__`.
2. Never use `set_alert_notify` from Python (GIL deadlock) — poll `pop_alerts()`.
3. `save_path` mandatory on add; empty raises.
4. `seed_mode` without verification: peers will catch mismatched pieces; `force_recheck()` when in doubt.
5. Hybrid pad files (`.pad/N`) may appear on disk for v1 clients; `size_on_disk()` excludes them.
6. Deprecated APIs: dict-style `add_torrent({...})`, `add_magnet_uri` — use `add_torrent_params` objects.
7. Default disk I/O in 2.0+ is mmap-based (page cache); `posix`/`pread` constructors available for odd filesystems.
8. Set a narrow `alert_mask` in production; drive state from `post_torrent_updates()`.
9. qBittorrent WebAPI "hash" for v2/hybrid = 20-byte truncated v2 hash (40 hex), not the 64-hex btmh.

## Sources

- BEP 52: https://www.bittorrent.org/beps/bep_0052.html
- BEP 47: https://www.bittorrent.org/beps/bep_0047.html
- BEP 19: https://www.bittorrent.org/beps/bep_0019.html
- libtorrent create_torrent ref: https://libtorrent.org/reference-Create_Torrents.html
- libtorrent python bindings: https://libtorrent.org/python_binding.html
- Python examples (`client.py`, `make_torrent.py`): https://github.com/arvidn/libtorrent/tree/RC_2_1/bindings/python
- PyPI: https://pypi.org/project/libtorrent/
- v2 test torrents: https://libtorrent.org/bittorrent-v2-test.torrent
- Transmission v2 issues: https://github.com/transmission/transmission/issues/7566, #458
- aria2 v2 issue: https://github.com/aria2/aria2/issues/1773
- rtorrent v2 issue: https://github.com/rakshasa/libtorrent/issues/213
