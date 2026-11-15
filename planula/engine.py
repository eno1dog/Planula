"""libtorrent engine: sessions, downloads, seeding.

Reference: docs/reference/01-bittorrent-v2-and-libtorrent.md §2.
Patterns follow libtorrent's official python client example: settings-pack
session, add_torrent_params objects, pop_alerts() polling (never
set_alert_notify — GIL deadlock), DHT bootstrap nodes, seed_mode for
already-complete data.
"""

from __future__ import annotations

import time
from pathlib import Path

import libtorrent as lt

from . import __version__

DHT_BOOTSTRAP_NODES = [
    ("router.bittorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
    ("router.utorrent.com", 6881),
]


class EngineError(Exception):
    pass


def make_session(
    listen: str = "0.0.0.0:0",
    dht: bool = True,
    allow_private_webseeds: bool = False,
) -> lt.session:
    """A Planula-tuned libtorrent session.

    allow_private_webseeds disables SSRF mitigation so loopback/private-range
    webseed URLs work — for local testing only, never in production.
    """
    settings = {
        "user_agent": f"planula/{__version__}",
        "listen_interfaces": listen,
        "alert_mask": (
            lt.alert.category_t.status_notification
            | lt.alert.category_t.error_notification
            | lt.alert.category_t.storage_notification
        ),
        "enable_dht": dht,
        "enable_lsd": False,
        "enable_upnp": True,
        "enable_natpmp": True,
        "active_downloads": -1,
        "active_seeds": -1,
        "announce_to_all_trackers": True,
        "announce_to_all_tiers": True,
        "ssrf_mitigation": not allow_private_webseeds,
    }
    ses = lt.session(lt.session_params(settings))
    if dht:
        for node in DHT_BOOTSTRAP_NODES:
            try:
                ses.add_dht_node(node)
            except Exception:  # noqa: BLE001 — bootstrap is best-effort
                pass
    return ses


def add_direct_peer(handle, host: str, port: int) -> None:
    """Best-effort direct peer injection (probed on libtorrent 2.1.1:
    connect_peer((host, port)) is the working binding)."""
    try:
        handle.connect_peer((str(host), int(port)))
    except Exception:  # noqa: BLE001 — best effort; swarm discovery remains
        pass


def add_torrent(
    ses: lt.session,
    source: str | Path,
    save_path: Path,
    *,
    seed_mode: bool = False,
    peers: list[tuple[str, int]] | None = None,
):
    """Add a torrent from a .torrent file or magnet URI; returns a handle."""
    source = str(source)
    if source.startswith("magnet:"):
        atp = lt.parse_magnet_uri(source)
    else:
        atp = lt.add_torrent_params()
        atp.ti = lt.torrent_info(source)
    atp.save_path = str(save_path)
    atp.flags |= lt.torrent_flags.auto_managed | lt.torrent_flags.duplicate_is_error
    if seed_mode:
        atp.flags |= lt.torrent_flags.seed_mode
    if peers:
        # probed: atp.peers = [(host, port)] works on libtorrent 2.1.1
        atp.peers = [(str(h), int(p)) for h, p in peers]
    handle = ses.add_torrent(atp)
    for host, port in peers or []:
        add_direct_peer(handle, host, port)
    return handle


def wait_for_metadata(ses: lt.session, handle, timeout: float = 120.0) -> None:
    """For magnet adds: block until torrent metadata is available."""
    deadline = time.monotonic() + timeout
    while not handle.status().has_metadata:
        ses.wait_for_alert(500)
        for a in ses.pop_alerts():
            _raise_on_error(a)
        if time.monotonic() > deadline:
            raise EngineError("timed out waiting for torrent metadata (no peers?)")


def _wait_for_files_on_disk(ses: lt.session, handle, timeout: float = 60.0) -> None:
    """is_seeding can be reported while the disk thread is still flushing.
    Block until every non-pad file exists at its full size (probed necessary
    on libtorrent 2.1.1: right after is_seeding, large files may still be
    missing from the save path)."""
    ti = handle.torrent_file()
    if ti is None:
        return
    fs = ti.files()
    save = Path(handle.save_path())
    targets = [
        (save / fs.file_path(i), fs.file_size(i))
        for i in range(ti.num_files())
        if not fs.file_flags(i) & lt.file_flags_t.flag_pad_file
    ]
    deadline = time.monotonic() + timeout
    pending = list(targets)
    while pending and time.monotonic() < deadline:
        ses.wait_for_alert(100)
        ses.pop_alerts()
        pending = [
            (p, sz) for p, sz in pending
            if not (p.is_file() and p.stat().st_size == sz)
        ]
    if pending:
        missing = ", ".join(str(p) for p, _ in pending[:3])
        raise EngineError(
            f"torrent reports complete but files did not materialize: {missing}"
        )


def run_until_complete(
    ses: lt.session,
    handle,
    *,
    progress=None,
    timeout: float = 1800.0,
) -> None:
    """Drive the alert loop until the torrent is complete (seeding-capable)."""
    deadline = time.monotonic() + timeout
    while True:
        ses.wait_for_alert(500)
        for a in ses.pop_alerts():
            _raise_on_error(a)
        st = handle.status()
        if progress is not None:
            progress(st)
        if st.is_seeding:
            try:
                handle.flush_cache()
            except Exception:  # noqa: BLE001 — best effort
                pass
            _wait_for_files_on_disk(ses, handle)
            return
        if time.monotonic() > deadline:
            raise TimeoutError(
                f"download did not complete within {timeout}s "
                f"(state={st.state}, peers={st.num_peers})"
            )


def seed_forever(ses: lt.session, handle, *, progress=None) -> None:
    """Keep a completed torrent seeding until interrupted."""
    while True:
        ses.wait_for_alert(1000)
        for a in ses.pop_alerts():
            _raise_on_error(a)
        st = handle.status()
        if progress is not None:
            progress(st)


def _raise_on_error(alert) -> None:
    if isinstance(alert, lt.torrent_error_alert):
        msg = getattr(alert, "error_message", None) or str(alert)
        raise EngineError(f"torrent error: {msg}")
    if isinstance(alert, lt.torrent_removed_alert):
        raise EngineError(f"torrent removed: {alert.msg if hasattr(alert, 'msg') else alert}")
