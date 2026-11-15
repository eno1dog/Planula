"""Torrent creation (BitTorrent v2 hybrid) — the pack core.

Reference: docs/reference/01-bittorrent-v2-and-libtorrent.md.
Hybrid v1+v2 by default (max client compat in 2026: Transmission/aria2/
rtorrent still cannot download pure v2). Webseeds live in the top-level
url-list so they never change the infohash. Identical file bytes always
produce identical infohashes (determinism is tested).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import libtorrent as lt

from . import __version__

PUBLIC_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://open.stealth.si:80/announce",
]


class TorrentError(Exception):
    pass


@dataclass
class TorrentCreation:
    torrent_bytes: bytes
    name: str
    total_size: int
    piece_size: int
    info_hash_v1: str | None
    info_hash_v2: str | None
    files: list[dict] = field(default_factory=list)
    magnet: str = ""

    @property
    def info_hashes(self) -> dict:
        return {"v1": self.info_hash_v1, "v2": self.info_hash_v2}


def piece_size_for(total_size: int) -> int:
    """Explicit piece-size logic (never rely on library auto-selection).

    Powers of two, >=16 KiB, <=128 MiB (libtorrent hard limits). v2's 16 KiB
    Merkle leaves make verification granularity constant, so piece size only
    drives .torrent metadata size and per-peer bitfield memory.
    """
    gi = 1 << 30
    ti = 1 << 40
    if total_size < gi:
        return 1 << 20        # 1 MiB
    if total_size < 100 * gi:
        return 4 << 20        # 4 MiB
    if total_size < 512 * gi:
        return 8 << 20        # 8 MiB
    if total_size < ti:
        return 16 << 20       # 16 MiB
    return 32 << 20           # 32 MiB


def _file_entries(content: Path):
    """libtorrent 2.1 API: list_files(path) returns create_file_entry objects
    whose filenames are relative to the content's parent dir (which is also
    the base path for set_piece_hashes). A single file yields one entry named
    just its basename — the torrent is then a flat single-file torrent."""
    content = Path(content).resolve()
    return lt.list_files(str(content)), content.parent


def create_torrent(
    content: Path,
    *,
    model_id: str,
    trackers: list[str] | None = None,
    webseeds: list[str] | None = None,
    v2_only: bool = False,
    piece_size: int | None = None,
    progress=None,
    collection: str | None = None,
) -> TorrentCreation:
    """Create a deterministic hybrid torrent for a model directory/file."""
    content = Path(content)
    if not content.exists():
        raise TorrentError(f"content path does not exist: {content}")

    fs, parent = _file_entries(content)
    if not fs:
        raise TorrentError(f"no files found under {content}")

    total_size = sum(e.size for e in fs)

    flags = lt.create_torrent.v2_only if v2_only else 0
    ps = piece_size or piece_size_for(total_size)
    t = lt.create_torrent(fs, ps, flags)
    try:
        t.set_creation_date(0)  # determinism: no creation date in metadata
    except Exception:  # noqa: BLE001 — older bindings may reject 0
        pass

    for tr in trackers if trackers is not None else PUBLIC_TRACKERS:
        t.add_tracker(tr, 0)
    for ws in webseeds or []:
        t.add_url_seed(ws)
    t.set_creator(f"planula/{__version__}")
    t.add_collection(collection or f"planula/{model_id}")

    def _cb(i: int) -> None:
        if progress is not None:
            progress(i)

    lt.set_piece_hashes(t, str(parent), _cb)
    torrent_bytes = lt.bencode(t.generate())

    ti = lt.torrent_info(torrent_bytes)
    ih = ti.info_hashes()
    v1 = str(ih.v1) if ih.has_v1() else None
    v2 = str(ih.v2) if ih.has_v2() else None

    creation = TorrentCreation(
        torrent_bytes=torrent_bytes,
        name=ti.name(),
        total_size=ti.size_on_disk(),
        piece_size=ti.piece_length(),
        info_hash_v1=v1,
        info_hash_v2=v2,
    )
    creation.magnet = magnet_uri(
        name=ti.name(),
        info_hash_v1=v1,
        info_hash_v2=v2,
        trackers=trackers if trackers is not None else PUBLIC_TRACKERS,
        webseeds=webseeds or [],
        total_size=ti.size_on_disk(),
    )
    return creation


def magnet_uri(
    *,
    name: str,
    info_hash_v1: str | None,
    info_hash_v2: str | None,
    trackers: list[str],
    webseeds: list[str],
    total_size: int | None = None,
) -> str:
    """Best-practice magnet (reference: docs/reference/03 §6): both xt
    params for hybrid, trackers, webseeds, display name, exact length."""
    parts: list[str] = []
    if info_hash_v1:
        parts.append(f"xt=urn:btih:{info_hash_v1}")
    if info_hash_v2:
        parts.append(f"xt=urn:btmh:1220{info_hash_v2}")
    parts.append(f"dn={quote(name)}")
    if total_size:
        parts.append(f"xl={total_size}")
    for tr in trackers:
        parts.append(f"tr={quote(tr, safe='')}")
    for ws in webseeds:
        parts.append(f"ws={quote(ws, safe='')}")
    return "magnet:?" + "&".join(parts)


def torrent_metadata(torrent_path: Path) -> dict:
    """Parse a .torrent file into a summary dict."""
    ti = lt.torrent_info(str(torrent_path))
    ih = ti.info_hashes()
    st = ti.files()
    num_real = sum(
        1 for i in range(ti.num_files())
        if not st.file_flags(i) & lt.file_flags_t.flag_pad_file
    )
    return {
        "name": ti.name(),
        "totalSize": ti.size_on_disk(),
        "pieceSize": ti.piece_length(),
        "numPieces": ti.num_pieces(),
        "v1": ih.has_v1(),
        "v2": ih.has_v2(),
        "infoHashV1": str(ih.v1) if ih.has_v1() else None,
        "infoHashV2": str(ih.v2) if ih.has_v2() else None,
        "numFiles": num_real,
        "creator": ti.creator(),
    }
