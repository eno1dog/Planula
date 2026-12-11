"""libtorrent engine: sessions, downloads, seeding.

Reference: docs/reference/01-bittorrent-v2-and-libtorrent.md §2.
Patterns follow libtorrent's official python client example: settings-pack
session, add_torrent_params objects, pop_alerts() polling (never
set_alert_notify — GIL deadlock), DHT bootstrap nodes, seed_mode for
already-complete data.
"""

from __future__ import annotations

import os
import re
import socket
import time
from pathlib import Path

import libtorrent as lt

from . import __version__, fsutil, netguard
from . import manifest as mf

DHT_BOOTSTRAP_NODES = [
    ("router.bittorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
    ("router.utorrent.com", 6881),
]

DEFAULT_RESUME_DIR = None  # resolved lazily from keys.DEFAULT_DIR


def resume_dir(base: Path | None = None) -> Path:
    """Where fastresume blobs live (~/.planula/resume by default).

    Resolved per call (env-aware) so tests and embedded use can isolate."""
    if base is not None:
        return Path(base)
    import os

    home = Path(os.environ.get("PLANULA_HOME", Path.home() / ".planula"))
    return home / "resume"


def _source_infohash(source: str) -> str:
    """Best infohash for a .torrent path / magnet URI (v1 preferred: stable
    across hybrid and v1-only clients)."""
    if source.startswith("magnet:"):
        atp = lt.parse_magnet_uri(source)
        ih = atp.info_hashes
        if getattr(ih, "has_v1", lambda: False)():
            return str(ih.v1)
        return str(ih.v2)
    ti = lt.torrent_info(source)
    ih = ti.info_hashes()
    return str(ih.v1) if ih.has_v1() else str(ih.v2)


def find_resume(source: str | Path, base: Path | None = None) -> bytes | None:
    """Fastresume bytes for a source, or None."""
    try:
        p = resume_dir(base) / f"{_source_infohash(str(source))}.fastresume"
        if p.is_file():
            return p.read_bytes()
    except Exception:  # noqa: BLE001 — unparseable source, no resume
        return None
    return None


def save_resume(
    ses: lt.session, handle, base: Path | None = None, timeout: float = 10.0
) -> Path | None:
    """Request resume data for a handle and block until it is written.

    Returns the fastresume path, or None on failure/timeout. Resume data
    includes the info dict (self-contained: no .torrent file needed to re-add).
    """
    try:
        # save_info_dict makes the blob self-contained: without it there is no
        # metadata to re-add on restart, which silently breaks resume.
        handle.save_resume_data(lt.save_resume_flags_t.save_info_dict)
    except Exception:  # noqa: BLE001 — enum moved between 2.0 and 2.1
        try:
            handle.save_resume_data(lt.save_flags_t.save_info_dict)
        except Exception:  # noqa: BLE001
            try:
                handle.save_resume_data()
            except Exception:  # noqa: BLE001
                return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ses.wait_for_alert(500)
        for a in ses.pop_alerts():
            if isinstance(a, lt.save_resume_data_alert):
                data = lt.bencode(lt.write_resume_data(a.params))
                path = resume_dir(base) / f"{_source_infohash_from_params(a.params)}.fastresume"
                fsutil.atomic_write_bytes(path, data)
                return path
            if isinstance(a, lt.save_resume_data_failed_alert):
                return None
    return None


def _source_infohash_from_params(atp) -> str:
    ih = atp.info_hashes
    try:
        if ih.has_v1():
            return str(ih.v1)
        return str(ih.v2)
    except Exception:  # noqa: BLE001
        return str(ih.v1)


class EngineError(Exception):
    pass


#: ``{8-4-4-4-12}`` — the form libtorrent takes for a Windows adapter.
_WINDOWS_GUID = re.compile(r"^\{[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}$")

INTERFACE_NOTE = (
    "Planula pins libtorrent's sockets to {device}: peers, the DHT and UDP "
    "trackers leave by that device or not at all. It does not pin libtorrent's "
    "webseed fetches, and it does not pin Planula's own HTTP fetches (catalog, "
    "manifest, revocation), which use the normal route. For an enforced "
    "boundary use a network namespace or a container; see docs/privacy.md."
)


def interface_exists(device: str) -> bool:
    """Is ``device`` an interface this machine has?

    Checked before the session, because libtorrent does not fail on a name it
    cannot resolve — it comes up listening on nothing, and the first symptom is
    a download that never starts. BiglyBT makes this a separate checkbox
    precisely because their default is fail-open.
    """
    try:
        names = {name for _, name in socket.if_nameindex()}
    except (OSError, AttributeError):
        return True  # cannot enumerate: let the post-check decide
    # Windows also accepts the adapter GUID, which is not a name
    # `if_nameindex()` returns. A typo does not look like a GUID, so the shape
    # is enough to tell the two apart.
    return device in names or (os.name == "nt" and bool(_WINDOWS_GUID.match(device)))


def make_session(
    listen: str = "0.0.0.0:0",
    dht: bool = True,
    allow_private_webseeds: bool = False,
    upnp: bool = True,
    interface: str | None = None,
) -> lt.session:
    """A Planula-tuned libtorrent session.

    allow_private_webseeds disables SSRF mitigation so loopback/private-range
    webseed URLs work — for a LAN mirror, never on a node others can reach.

    ``upnp`` is libtorrent's default on, and that default asks every router the
    user meets to forward the BitTorrent port for the life of the process. It
    stays on because a swarm behind NAT needs it, but it is now a documented
    flag (`--no-upnp`) rather than a side effect nobody was told about.

    ``interface`` pins libtorrent to one network device: both the listening
    socket and outgoing connections. That is what makes a VPN-interface setup
    honest — the traffic is on the tunnel because the socket is on the tunnel,
    not because a route table was edited. Everything that would punch a hole
    around it (UPnP, NAT-PMP, LSD) is forced off in this mode, and a device
    that does not come up is an error rather than a silent fallback.
    """
    if interface and not interface_exists(interface):
        raise EngineError(
            f"no network interface named {interface!r} on this machine — "
            "check `planula doctor` for the list. Refusing to start without "
            "the interface you asked for: falling back to the default route is "
            "the leak this flag exists to prevent."
        )
    settings = {
        "user_agent": f"planula/{__version__}",
        "listen_interfaces": (f"{interface}:{parse_listen_port(listen)}" if interface else listen),
        "alert_mask": (
            lt.alert.category_t.status_notification
            | lt.alert.category_t.error_notification
            | lt.alert.category_t.storage_notification
        ),
        "enable_dht": dht,
        "enable_lsd": False,
        "enable_upnp": upnp,
        "enable_natpmp": upnp,
        "active_downloads": -1,
        "active_seeds": -1,
        "announce_to_all_trackers": True,
        "announce_to_all_tiers": True,
        "ssrf_mitigation": not allow_private_webseeds,
    }
    if interface:
        settings["outgoing_interfaces"] = interface
        # These three are the ways libtorrent can be talked into a socket the
        # caller did not choose: NAT traversal asks the router to forward, and
        # LSD multicasts on every interface it can find.
        settings["enable_upnp"] = False
        settings["enable_natpmp"] = False
        settings["enable_lsd"] = False
    ses = lt.session(lt.session_params(settings))
    if interface and listening_port(ses) == 0:
        raise EngineError(
            f"interface {interface!r} did not come up (libtorrent bound no "
            "listening socket). Check that it exists and is up; Planula will "
            "not silently use the default route instead."
        )
    if dht:
        for node in DHT_BOOTSTRAP_NODES:
            try:
                ses.add_dht_node(node)
            except Exception:  # noqa: BLE001 — bootstrap is best-effort
                pass
    return ses


def parse_listen_port(listen: str) -> int:
    """The port asked for in ``host:port`` / ``[::1]:port``, or 0 when 0."""
    try:
        return int(listen.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0


def listening_port(ses: lt.session, wait: float = 3.0) -> int:
    """The port libtorrent actually bound, or 0.

    With a fixed port libtorrent does not fail when it is taken: it silently
    tries the next one. `planula seed --port 6881` therefore printed "seeding
    on 6881" while listening on 6882, and a `get --peer host:6881` never
    connected. Callers must report this number, not the requested one.
    """
    deadline = time.monotonic() + wait
    while True:
        port = ses.listen_port()
        if port:
            return int(port)
        if time.monotonic() > deadline:
            return 0
        time.sleep(0.1)


def add_direct_peer(handle, host: str, port: int) -> None:
    """Best-effort direct peer injection (probed on libtorrent 2.1.1:
    connect_peer((host, port)) is the working binding)."""
    try:
        handle.connect_peer((str(host), int(port)))
    except Exception:  # noqa: BLE001 — best effort; swarm discovery remains
        pass


def check_metadata_paths(ti) -> None:
    """Refuse torrent metadata whose payload paths Planula would not accept.

    libtorrent neutralises traversal today (``../evil`` becomes ``..evil``), but
    AGENTS invariant 1 puts path rejection on Planula, and the same validator
    that guards a signed manifest is the one definition of a safe payload path.
    A torrent with a backslash, a drive letter, a control character or a
    ``..`` segment is refused before a byte is written.
    """
    fs = ti.files()
    for i in range(ti.num_files()):
        if fs.file_flags(i) & lt.file_flags_t.flag_pad_file:
            continue
        rel = fs.file_path(i)
        if os.sep == "\\":
            # libtorrent reports native separators; a manifest path is always
            # `/`-separated, and on Windows a backslash *is* a separator, so
            # normalise before applying the portable-path rule.
            rel = rel.replace("\\", "/")
        why = mf.check_rel_path(rel)
        if why:
            raise EngineError(f"torrent metadata has an unsafe payload path ({why}): {rel!r}")


def _webseed_urls(atp) -> list[str]:
    """Every webseed URL libtorrent would fetch for these params."""
    urls: list[str] = []
    ti = getattr(atp, "ti", None)
    if ti is not None:
        try:
            for entry in ti.web_seeds():
                url = entry.get("url") if isinstance(entry, dict) else str(entry)
                if url:
                    urls.append(url)
        except Exception:  # noqa: BLE001 — older bindings, no web seed list
            pass
    for url in getattr(atp, "url_seeds", None) or []:
        if isinstance(url, str) and url not in urls:
            urls.append(url)
    return urls


def add_torrent(
    ses: lt.session,
    source: str | Path,
    save_path: Path,
    *,
    seed_mode: bool = False,
    peers: list[tuple[str, int]] | None = None,
    resume_data: bytes | None = None,
    resume_base: Path | None = None,
    allow_private_webseeds: bool = False,
):
    """Add a torrent from a .torrent file or magnet URI; returns a handle.

    Resume: pass resume_data (fastresume bytes) to restore state (pieces,
    trackers, peers); when omitted, any fastresume blob found on disk for the
    source's infohash is used automatically.
    """
    source = str(source)
    if resume_data is None:
        resume_data = find_resume(source, resume_base)
    if resume_data is not None:
        atp = lt.read_resume_data(resume_data)
        if not source.startswith("magnet:"):
            atp.ti = lt.torrent_info(source)  # fresh metadata + resume state
            # A fastresume blob also carries trackers, url seeds and peers, and
            # none of those are bound by the infohash. Replacing `ti` keeps the
            # blob's list, so a blob dropped in the resume dir could point this
            # transfer at any tracker or peer set. The torrent file is the
            # authority for where to announce, so start from its lists.
            try:
                atp.trackers = []
                atp.peers = []
            except Exception:  # noqa: BLE001 — attribute support varies
                pass
    elif source.startswith("magnet:"):
        atp = lt.parse_magnet_uri(source)
    else:
        atp = lt.add_torrent_params()
        atp.ti = lt.torrent_info(source)
    refusal = netguard.webseed_refusal(_webseed_urls(atp), allow_private=allow_private_webseeds)
    if refusal:
        raise EngineError(refusal)
    atp.save_path = str(save_path)
    atp.flags |= lt.torrent_flags.auto_managed | lt.torrent_flags.duplicate_is_error
    if seed_mode:
        atp.flags |= lt.torrent_flags.seed_mode
    if peers:
        # probed: atp.peers = [(host, port)] works on libtorrent 2.1.1
        atp.peers = [(str(h), int(p)) for h, p in peers]
    # Validate the file list *before* the session knows about the torrent: a
    # refused add that is already registered would 500 at the API and keep
    # running, which is the opposite of a gate. Metadata for a .torrent is on
    # disk; for a magnet it arrives from peers, so `wait_for_metadata` checks
    # it and removes the handle if it fails.
    if atp.ti is not None:
        check_metadata_paths(atp.ti)
    handle = ses.add_torrent(atp)
    try:
        ti = handle.torrent_file()
        if ti is not None:
            check_metadata_paths(ti)
    except EngineError:
        ses.remove_torrent(handle)
        raise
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
            raise EngineError(
                f"no metadata after {timeout:g}s — no peer supplied it. Check that a "
                "seeder is reachable (`--peer host:port`) or that a webseed is online."
            )
    # Metadata arrives from the swarm, so this is also a gate on peers: a
    # magnet whose file list is unsafe is dropped before anything is written.
    ti = handle.torrent_file()
    if ti is not None:
        try:
            check_metadata_paths(ti)
        except EngineError:
            ses.remove_torrent(handle)
            raise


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
        pending = [(p, sz) for p, sz in pending if not (p.is_file() and p.stat().st_size == sz)]
    if pending:
        missing = ", ".join(str(p) for p, _ in pending[:3])
        raise EngineError(f"torrent reports complete but files did not materialize: {missing}")


STALL_SECONDS = 600.0


def _stall_message(st, seconds: float) -> str:
    """Say why nothing is happening, in the words a first-time user needs."""
    name = st.name or "this torrent"
    if not st.has_metadata:
        return (
            f"no metadata for {name} after {seconds:.0f}s — no peer answered. "
            "Pass --peer host:port, or check that a seeder or webseed is online."
        )
    if st.num_peers == 0 and st.num_seeds == 0:
        return (
            f"{name} has no peers after {seconds:.0f}s and nothing can be fetched. "
            "A swarm needs at least one seeder or a webseed: pass --peer host:port, "
            "or pick a pack whose manifest lists webseeds."
        )
    stalled = st.total_wanted - st.total_wanted_done
    return (
        f"{name} stopped receiving data {seconds:.0f}s ago ({st.num_peers} peers, "
        f"{st.num_seeds} seeds, {stalled} bytes outstanding). The swarm may be "
        "choking, or the webseed may be refusing ranges; `planula status` shows "
        "the live rates."
    )


def run_until_complete(
    ses: lt.session,
    handle,
    *,
    progress=None,
    timeout: float = 0.0,
    stall_timeout: float = STALL_SECONDS,
    resume_base: Path | None = None,
) -> None:
    """Drive the alert loop until the torrent is complete (seeding-capable).

    ``timeout`` is an absolute cap and defaults to none: a 70 GB model over a
    home connection takes longer than any number picked in advance, and the old
    1800 s default killed every transfer past roughly 5 GB. What actually
    matters is *progress*: ``stall_timeout`` gives up when no new bytes arrive
    for that long, which is the condition a user needs told about.
    """
    deadline = time.monotonic() + timeout if timeout else None
    last_done = -1
    last_change = time.monotonic()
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
            save_resume(ses, handle, resume_base)  # instant restarts later
            return
        now = time.monotonic()
        if st.total_wanted_done != last_done:
            last_done = st.total_wanted_done
            last_change = now
        elif now - last_change > stall_timeout:
            raise EngineError(_stall_message(st, now - last_change))
        if deadline is not None and now > deadline:
            raise TimeoutError(
                f"download did not complete within {timeout:g}s "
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
