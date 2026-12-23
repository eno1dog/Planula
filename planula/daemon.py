"""`planula daemon` — a persistent libtorrent session owning all transfers.

Why: a per-invocation CLI session pays DHT bootstrap (~minutes) every run,
loses peer continuity, and stops transfers when the process exits. The
daemon keeps one session alive: downloads continue after `planula get`
returns, seeding survives terminal close, and fastresume is saved
continuously so restarts are instant.

Control API (JSON over HTTP, loopback by default):
    GET  /ping                       -> {"ok": true, "version", "uptime"}
    POST /add    {source, dest, peers?, seed?}      -> {"id", "name", "alreadyActive"}
    GET  /status                     -> {"torrents": [...], ...}
    POST /stop    {id, remove?}      -> {"ok": true}
    POST /shutdown                   -> {"ok": true}

`dest` must resolve inside the daemon's download root (`$PLANULA_DOWNLOADS`,
else `$PLANULA_HOME/downloads`): the control API is reachable by any local
process, so it is not allowed to write a torrent's files into `~/.ssh` or an
autostart directory. Off loopback the API always needs a token; on loopback it
needs the one already in `$PLANULA_HOME/daemon.token`, if there is one, which
`planula status`/`stop`/`get` send automatically. `--no-token` opts a
loopback-only dev node out of that (it is refused off loopback).

`planula get` auto-delegates to a running daemon (same machine, shared
disk) and then does verification + landing locally — trust stays in the
manifest, never in the daemon.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit

import libtorrent as lt

from . import __version__, engine, fsutil, netguard, tokens

DEFAULT_URL = "http://127.0.0.1:7337"

# The only fields POST /add accepts. Splatting the request body into kwargs let
# a local caller reach any future parameter, so the wire format is closed.
ADD_FIELDS = frozenset({"source", "dest", "peers", "seed"})
STOP_FIELDS = frozenset({"id", "remove"})


class DaemonError(Exception):
    pass


def _source_tid(source: str) -> str | None:
    """The infohash this session keys a source by, or None if unreadable.

    v1 when the source carries one, else v2 — the same rule ``add`` and
    ``status`` use, so a duplicate is recognised before libtorrent sees it.
    """
    try:
        if source.startswith("magnet:"):
            hashes = lt.parse_magnet_uri(source).info_hashes
        else:
            hashes = lt.torrent_info(source).info_hashes()
    except Exception:  # noqa: BLE001
        return None
    if getattr(hashes, "has_v1", lambda: False)():
        return str(hashes.v1)
    if getattr(hashes, "has_v2", lambda: False)():
        return str(hashes.v2)
    return None


def _canonical_tid(handle) -> str:
    """v1 when the handle has metadata for it, else v2 — the id `status` uses."""
    hashes = handle.info_hashes()
    if hashes.has_v1():
        return str(hashes.v1)
    return str(hashes.v2)


def parse_peer(value: object) -> tuple[str, int]:
    """``'host:port'`` or ``'[::1]:6881'`` -> (host, port).

    ``str(p).split(":")[1]`` crashed on ``[::1]:6881`` and silently took the
    wrong field for anything with more than one colon, so the split has to be
    bracket-aware. ``urlsplit("//" + value)`` is the stdlib parser that already
    knows that grammar; a value that does not yield a host and a port is
    refused with the same "bad peers list" wording as before.
    """
    text = value if isinstance(value, str) else str(value)
    if not text or any(ch.isspace() for ch in text):
        raise DaemonError(f"bad peers list (expected host:port): {text!r}")
    try:
        parts = urlsplit("//" + text.strip())
        host, port = parts.hostname, parts.port
    except ValueError as e:
        raise DaemonError(f"bad peers list (expected host:port): {e}") from e
    if (
        not host
        or port is None
        or parts.path
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
    ):
        raise DaemonError(f"bad peers list (expected host:port): {text!r}")
    if not 0 < port < 65536:
        raise DaemonError(f"bad peers list (expected host:port): {text!r}")
    return host, port


def default_download_root() -> Path:
    """Where this daemon may write, unless the caller configured a root.

    Same directory `planula get` lands in by default, so delegating a download
    to the daemon keeps putting files where the CLI would have.
    """
    if v := os.environ.get("PLANULA_DOWNLOADS"):
        return Path(v).expanduser()
    return tokens.home() / "downloads"


def daemon_url(explicit: str | None = None) -> str:
    return explicit or os.environ.get("PLANULA_DAEMON", DEFAULT_URL)


def token_file() -> Path:
    return tokens.path(tokens.DAEMON_TOKEN)


def _read_token() -> str | None:
    try:
        return tokens.read(tokens.DAEMON_TOKEN)
    except tokens.TokenError:
        # The client cannot fix an unreadable token file, and a traceback here
        # would replace the server's own 401. Send nothing and let the daemon
        # say "missing or invalid token".
        return None


# --- daemon -------------------------------------------------------------------


STATE_NAMES = {
    1: "checking",
    2: "fetching-metadata",
    3: "downloading",
    4: "finished",
    5: "seeding",
}


def refuse_trust_root(root: Path) -> None:
    """Refuse a download root that contains the keys, pins and tokens.

    `--downloads ~/.planula` put the signing key, the TOFU store and the
    control tokens inside the confined write surface, so a torrent whose
    top-level directory was named `keys` could replace a pinned publisher.
    The default (`~/.planula/downloads`) sits *inside* the state dir, which is
    fine: only a root that reaches over the trust root is refused.
    """
    from . import keys

    try:
        trust = keys.current_home().resolve()
        candidate = Path(root).expanduser().resolve()
    except OSError:
        return
    if trust == candidate or trust.is_relative_to(candidate):
        raise DaemonError(
            f"refusing download root {candidate}: it contains {trust}, where the "
            "publisher key, TOFU pins and tokens live — a torrent could overwrite them"
        )


class Daemon:
    def __init__(
        self,
        *,
        listen: str = "0.0.0.0:6881",
        allow_private_webseeds: bool = False,
        interface: str | None = None,
        resume_base: Path | None = None,
        download_root: Path | None = None,
        no_token: bool = False,
        dht: bool = True,
        upnp: bool = True,
    ):
        # Remembered so the banner can explain a moved peer port.
        self.wanted_peer_port = engine.parse_listen_port(listen)
        self.interface = interface
        self.ses = engine.make_session(
            listen=listen,
            dht=dht,
            allow_private_webseeds=allow_private_webseeds,
            upnp=upnp,
            interface=interface,
        )
        self.torrents: dict[str, dict[str, Any]] = {}  # id -> {handle, settled}
        self.lock = threading.Lock()
        self.resume_base = resume_base
        self.download_root = Path(
            download_root if download_root is not None else default_download_root()
        ).expanduser()
        refuse_trust_root(self.download_root)
        self.bind_host = "127.0.0.1"
        self.started = time.time()
        self.stopping = threading.Event()
        self._last_resume_save = 0.0
        self.skipped_resume = 0
        # resume saves are REQUESTED by any thread but PERFORMED only by the
        # pump loop (the sole alert consumer) — two alert waiters deadlock/
        # race otherwise (probed: /stop hung exactly this way).
        self._resume_requested: dict[str, Any] = {}  # tid -> handle
        self.auth_token: str | None = None
        self.no_token = no_token
        self.allow_private_webseeds = allow_private_webseeds
        self._drain = False
        self._drain_deadline: float | None = None
        self._sigterm = False

    # -- torrent operations (called from HTTP threads; libtorrent is thread-safe)

    def confine_dest(self, dest: object) -> Path:
        """Resolve a requested save path, refusing anything outside the root.

        This is the whole point of the control API's write surface: without it
        any local process could POST `{"dest": "~/.ssh"}` and have the daemon
        drop a torrent's files there (or anywhere else the user can write).
        Relative paths are taken relative to the root, never to the daemon's
        cwd, and the tree is re-checked after `mkdir` because
        ``parents=True`` follows a symlink planted in between.
        """
        if not isinstance(dest, str) or not dest.strip():
            raise DaemonError("dest required (a directory inside the download root)")
        candidate = Path(dest).expanduser()
        if not candidate.is_absolute():
            candidate = self.download_root / candidate
        if not fsutil.is_within(self.download_root, candidate):
            raise DaemonError(
                "dest must be inside the daemon's download root "
                "(restart it with PLANULA_DOWNLOADS=<dir> to change the root)"
            )
        candidate.mkdir(parents=True, exist_ok=True)
        if not fsutil.is_within(self.download_root, candidate):
            raise DaemonError("dest resolves outside the download root")
        return candidate

    def _find_in_session(self, tid: str) -> dict | None:
        """A handle the session still owns under either infohash.

        `stop` drops the record but (without --remove) keeps the paused handle
        in the session so its pieces and resume data survive. The dictionary is
        therefore not the whole truth: a re-get after `planula stop` has to find
        the paused handle, or libtorrent answers duplicate_is_error and the user
        is told their own paused download is "already in session".
        """
        for h in self.ses.get_torrents():
            try:
                if not h.is_valid():
                    continue
                hashes = h.info_hashes()
                ids = set()
                if hashes.has_v1():
                    ids.add(str(hashes.v1))
                if hashes.has_v2():
                    ids.add(str(hashes.v2))
                if tid not in ids:
                    continue
                return {"handle": h, "settled": bool(h.status().is_seeding)}
            except Exception:  # noqa: BLE001 — a stale handle must not break the scan
                continue
        return None

    def add(self, source: str, dest: str, peers: list | None = None, seed: bool = False) -> dict:
        if not isinstance(source, str) or not source:
            raise DaemonError("source required (.torrent path or magnet URI)")
        if not (source.startswith("magnet:") or Path(source).exists()):
            raise DaemonError(f"no such source: {source}")
        if not isinstance(seed, bool):
            raise DaemonError("seed must be true or false")
        if peers is not None and not isinstance(peers, list):
            raise DaemonError("peers must be a list of host:port strings")
        save_path = self.confine_dest(dest)
        # parse_peer raises DaemonError("bad peers list ...") for anything that
        # is not host:port (including bracketed IPv6).
        peer_list = [parse_peer(p) for p in peers or []]
        # Adding a torrent this session already has is the normal second
        # `planula get` (or a get after a daemon restart, where fastresume
        # restored it). libtorrent answers with duplicate_is_error and the
        # caller used to see a raw "torrent already exists in session" string
        # as a failure, even though the transfer was right there and seeding.
        # Same infohash + same save path is the same transfer: hand it back.
        # A different path is a genuine conflict, because the operator asked
        # for a second copy elsewhere.
        prior_id = _source_tid(source)
        if prior_id is not None:
            with self.lock:
                prior = self.torrents.get(prior_id)
            if prior is None:
                prior = self._find_in_session(prior_id)
            if prior is not None:
                handle = prior["handle"]
                st = handle.status()
                here = Path(st.save_path or "").resolve()
                if here != save_path.resolve():
                    raise DaemonError(
                        f"this node already has {st.name or prior_id} at {st.save_path}; "
                        f"stop it first (`planula stop {prior_id[:12]}`) or pick another --dest"
                    )
                if bool(getattr(st, "paused", False)):
                    # `get` after `stop` is how you resume: same files, same
                    # pieces, no second copy.
                    handle.resume()
                tid = _canonical_tid(handle)
                with self.lock:
                    for key, rec in list(self.torrents.items()):
                        if rec is prior and key != tid:
                            self.torrents.pop(key, None)
                    self.torrents[tid] = prior
                return {"id": tid, "name": st.name or tid, "alreadyActive": True}
        try:
            handle = engine.add_torrent(
                self.ses,
                source,
                save_path,
                seed_mode=seed,
                peers=peer_list,
                resume_base=self.resume_base,
                allow_private_webseeds=self.allow_private_webseeds,
            )
        except (RuntimeError, engine.EngineError) as e:
            # libtorrent: duplicate_is_error or a bad source. EngineError: a
            # file list Planula refuses. Both are the caller's problem, so both
            # are a 400-shaped answer rather than a 500 that keeps the torrent.
            raise DaemonError(str(e).strip() or "refused the torrent") from e
        ih = handle.info_hashes()
        tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
        with self.lock:
            self.torrents[tid] = {"handle": handle, "settled": False}
        return {
            "id": tid,
            "name": handle.status().name or "pending-metadata",
            "alreadyActive": False,
        }

    def status(self) -> dict:
        out = []
        with self.lock:
            items = list(self.torrents.items())
        ses_status = self.ses.status()
        for tid, rec in items:
            h = rec["handle"]
            if not h.is_valid():
                continue
            st = h.status()
            out.append(
                {
                    "id": tid,
                    "name": st.name,
                    "state": STATE_NAMES.get(int(st.state), str(st.state)),
                    "progress": st.progress,
                    "isSeeding": st.is_seeding,
                    "settled": rec["settled"],
                    "hasMetadata": st.has_metadata,
                    "peers": st.num_peers,
                    "downloadRate": st.download_rate,
                    "uploadRate": st.upload_rate,
                    "totalWanted": st.total_wanted,
                    "totalDone": st.total_wanted_done,
                    "savePath": st.save_path,
                    "infoHashV1": (str(ih.v1) if (ih := h.info_hashes()).has_v1() else None),
                    "infoHashV2": (str(ih.v2) if (ih := h.info_hashes()).has_v2() else None),
                    "error": str(st.errc.message()) if st.errc.value() else None,
                }
            )
        return {
            "ok": True,
            "version": __version__,
            "uptime": round(time.time() - self.started, 1),
            "dhtNodes": ses_status.dht_nodes if hasattr(ses_status, "dht_nodes") else None,
            "torrents": out,
        }

    def recover(self) -> int:
        """Re-add every fastresume file so a restart (or reboot) keeps seeding.

        Resume data carries the save path, so nothing else has to be remembered
        — which is exactly why it is checked. POST /add confines a caller to the
        download root, and a resume blob written while the root pointed
        somewhere else (or edited by hand) must not be the way around that.
        """
        resumed = 0
        self.skipped_resume = 0
        for path in sorted(engine.resume_dir(self.resume_base).glob("*.fastresume")):
            try:
                data = lt.read_resume_data(path.read_bytes())
                if not data.save_path or not fsutil.is_within(self.download_root, data.save_path):
                    # Not ours to resume. Leave the blob alone: the resume dir
                    # is shared by every download root this home has used, and
                    # renaming it would destroy another root's state.
                    self.skipped_resume += 1
                    continue
                handle = self.ses.add_torrent(data)
                ih = handle.info_hashes()
                tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
                with self.lock:
                    self.torrents[tid] = {"handle": handle, "settled": False}
                resumed += 1
            except Exception:  # noqa: BLE001 — one bad blob must not block the rest
                continue
        return resumed

    def _request_resume(self, tid: str, handle) -> None:
        """Ask for fastresume; the pump loop writes it when the alert lands."""
        for flags in (
            lambda: lt.save_resume_flags_t.save_info_dict,
            lambda: lt.save_flags_t.save_info_dict,
            lambda: None,
        ):
            try:
                # Without save_info_dict the blob has no metadata and cannot be
                # re-added after a restart; that flag is the whole point.
                flag = flags()
                if flag is None:
                    handle.save_resume_data()
                else:
                    handle.save_resume_data(flag)
                self._resume_requested[tid] = handle
                return
            except Exception:  # noqa: BLE001 — enum name varies by version
                continue

    def _resolve_id(self, wanted: str) -> str:
        """Accept an unambiguous id prefix.

        The infohash is 40 (v1) or 64 (v2) hex characters, which nobody retypes
        without a copy buffer. `status` shows the first 12 and `stop` takes that
        or the full value; anything matching more than one torrent is refused
        with the candidates rather than guessed.
        """
        wanted = (wanted or "").strip().lower()
        with self.lock:
            if wanted in self.torrents:
                return wanted
            known = list(self.torrents)
        candidates = {tid for tid in known if tid.startswith(wanted)}
        for handle in self.ses.get_torrents():
            try:
                if not handle.is_valid():
                    continue
                hashes = handle.info_hashes()
                for full in (
                    str(hashes.v1) if hashes.has_v1() else None,
                    str(hashes.v2) if hashes.has_v2() else None,
                ):
                    if full and full.startswith(wanted):
                        candidates.add(full)
            except Exception:  # noqa: BLE001 — a stale handle must not break the scan
                continue
        if not candidates:
            raise DaemonError(f"unknown torrent id: {wanted or '(empty)'}")
        if len(candidates) > 1:
            shown = ", ".join(sorted(c[:12] for c in candidates))
            raise DaemonError(f"ambiguous torrent id prefix: {wanted} matches {shown}")
        return next(iter(candidates))

    def stop(self, id: str, remove: bool = False) -> dict:  # noqa: A002 (wire name)
        id = self._resolve_id(id)
        with self.lock:
            rec = self.torrents.pop(id, None)
        if rec is None:
            rec = self._find_in_session(id)
        if rec is None:
            raise DaemonError(f"unknown torrent id: {id}")
        handle = rec["handle"]
        if remove:
            self.ses.remove_torrent(handle)
        else:
            handle.pause()
            self._request_resume(id, handle)
        return {"ok": True}

    def request_shutdown(self) -> dict:
        # ask the pump loop to save resume data for everything, then die
        with self.lock:
            items = list(self.torrents.items())
        for tid, rec in items:
            if rec["handle"].is_valid():
                self._request_resume(tid, rec["handle"])
        self._drain = True
        self._drain_deadline = time.monotonic() + 10.0
        return {"ok": True}

    def drain_resume(self, timeout: float = 10.0) -> None:
        """Pump until every requested fastresume has been written.

        The web UI stops its pump thread before calling this; the daemon loop
        already drains itself. A caller that skips this after SIGTERM loses the
        resume data that `stop_grace_period: 45s` in the shipped units promises.
        """
        deadline = time.monotonic() + timeout
        while self._resume_requested and time.monotonic() < deadline:
            self.pump_once()

    # -- main loop

    def _write_resume(self, params) -> None:
        try:
            data = lt.bencode(lt.write_resume_data(params))
            ih = params.info_hashes
            tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
            path = engine.resume_dir(self.resume_base) / f"{tid}.fastresume"
            fsutil.atomic_write_bytes(path, data)
        except Exception:  # noqa: BLE001
            pass

    def pump_once(self) -> None:
        self.ses.wait_for_alert(1000)
        for a in self.ses.pop_alerts():
            if isinstance(a, lt.save_resume_data_alert):
                ih = a.params.info_hashes
                tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
                self._write_resume(a.params)
                self._resume_requested.pop(tid, None)
            elif isinstance(a, lt.save_resume_data_failed_alert):
                try:
                    ih = a.handle.info_hashes()
                    self._resume_requested.pop(str(ih.v1) if ih.has_v1() else str(ih.v2), None)
                except Exception:  # noqa: BLE001
                    pass
        with self.lock:
            items = list(self.torrents.items())
        for tid, rec in items:
            h = rec["handle"]
            if not h.is_valid():
                continue
            st = h.status()
            if getattr(st, "has_metadata", False):
                # A magnet gives us only the infohash in its URI. Once metadata
                # arrives a hybrid torrent has both, and the rest of the daemon
                # (status, resume files, stop) keys on v1. Move the record so
                # one transfer has one id.
                canonical = _canonical_tid(h)
                if canonical != tid:
                    with self.lock:
                        if self.torrents.get(tid) is rec:
                            self.torrents.pop(tid, None)
                        self.torrents.setdefault(canonical, rec)
                    tid = canonical
            if st.is_seeding and not rec["settled"]:
                try:
                    h.flush_cache()
                except Exception:  # noqa: BLE001
                    pass
                if self._files_present(h):
                    rec["settled"] = True
                    self._request_resume(tid, h)
        now = time.monotonic()
        if now - self._last_resume_save > 30:
            self._last_resume_save = now
            for tid, rec in items:
                h = rec["handle"]
                if not h.is_valid() or rec["settled"]:
                    continue
                # Only re-save when progress actually moved: a full info dict
                # per torrent every 30s is pure I/O for a stalled transfer.
                progress = h.status().progress
                last = rec.get("_resume_progress")
                rec["_resume_progress"] = progress
                if last is None or progress - last >= 0.05:
                    self._request_resume(tid, h)

    def _files_present(self, handle) -> bool:
        try:
            ti = handle.torrent_file()
            if ti is None:
                return False
            fs = ti.files()
            save = Path(handle.save_path())
            return all(
                (save / fs.file_path(i)).is_file()
                and (save / fs.file_path(i)).stat().st_size == fs.file_size(i)
                for i in range(ti.num_files())
                if not fs.file_flags(i) & lt.file_flags_t.flag_pad_file
            )
        except Exception:  # noqa: BLE001
            return False

    def resolve_token(self, host: str) -> str | None:
        """Decide control-API auth; the bind address is not the question.

        The API can write files anywhere inside the download root, so a token
        is mandatory. It is generated on first use in `daemon.token` (0600), so
        a restart keeps the one the CLI already sends; off loopback it has
        always been required. `--no-token` is the explicit, warned-about way
        out for a loopback-only dev node, and it is refused off loopback.
        """
        self._refuse_public_ssrf_optout(host)
        if not netguard.is_loopback(host):
            if self.no_token:
                raise DaemonError(
                    "--no-token is only allowed on loopback: an off-loopback control API "
                    "can write files and must be authenticated"
                )
            self.auth_token = self._ensure_token()
        elif self.no_token:
            print(
                "planula daemon: WARNING: --no-token disables control-API authentication — "
                "use it only for loopback development",
                file=sys.stderr,
                flush=True,
            )
            self.auth_token = None
        else:
            # Loopback is not "private": other local users and anything sharing
            # this mount can reach 127.0.0.1. A token that exists is required,
            # and one is created on first use — a fresh machine otherwise ran
            # with no control auth at all, while `planula web` never did.
            self.auth_token = self._ensure_token()
        return self.auth_token

    @staticmethod
    def _ensure_token() -> str:
        try:
            return tokens.ensure(tokens.DAEMON_TOKEN)
        except tokens.TokenError as e:
            raise DaemonError(str(e)) from e

    def _refuse_public_ssrf_optout(self, host: str) -> None:
        """`--allow-private-webseeds` is process state, not a per-download choice.

        It disables libtorrent's SSRF mitigation for every later download this
        node runs — including ones started by another user of the web UI — and
        it lets the unauthenticated catalog listing probe private addresses.
        That is a testing flag, so it may not be set on a reachable bind, and
        when it is set the operator is told what it turned off.
        """
        if not self.allow_private_webseeds:
            return
        if not netguard.is_loopback(host):
            raise DaemonError(
                "--allow-private-webseeds is refused on a bind other machines can reach: "
                "it disables the private-address guard for every download and probe this "
                "node makes, not just the one you are testing"
            )
        print(
            "planula daemon: WARNING: --allow-private-webseeds disables the SSRF guard "
            "for every download and probe this node runs — loopback testing only",
            file=sys.stderr,
            flush=True,
        )

    def run(self, host: str = "127.0.0.1", port: int = 7337) -> None:
        daemon = self
        self.resolve_token(host)

        class Handler(netguard.GuardedHTTPRequestHandler):
            def _json(self, code: int, obj: dict) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                netguard.security_headers(self)
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> dict:
                return netguard.read_json(self)

            def _authorized(self) -> bool:
                if not daemon.auth_token:
                    return True
                got = (
                    self.headers.get("X-Planula-Token")
                    or self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                )
                if not got:
                    return False
                try:
                    # compare_digest raises TypeError on non-ASCII str. That is
                    # not an auth bypass, but it was an unauthenticated
                    # traceback and a log-flood primitive outside the handler's
                    # try, so it is a plain rejection instead.
                    return secrets.compare_digest(got, daemon.auth_token)
                except TypeError:
                    return False

            def do_GET(self):
                if reject := netguard.check(self, bind_host=daemon.bind_host, require_json=False):
                    self._json(*reject)
                    return
                if not self._authorized():
                    self._json(401, {"error": "missing or invalid token"})
                    return
                try:
                    path = urlparse(self.path).path
                    if path == "/ping":
                        self._json(
                            200,
                            {
                                "ok": True,
                                "version": __version__,
                                "uptime": round(time.time() - daemon.started, 1),
                            },
                        )
                    elif path == "/status":
                        self._json(200, daemon.status())
                    else:
                        self._json(404, {"error": "not found"})
                except TimeoutError:
                    raise  # the request deadline fired: the transport answers 408
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": f"{type(e).__name__}: {e}"})

            def do_POST(self):
                if reject := netguard.check(self, bind_host=daemon.bind_host):
                    self._json(*reject)
                    return
                if not self._authorized():
                    self._json(401, {"error": "missing or invalid token"})
                    return
                try:
                    path = urlparse(self.path).path
                    if path == "/add":
                        body = self._body()
                        self._reject_unknown(body, ADD_FIELDS)
                        self._json(
                            200,
                            daemon.add(
                                source=body.get("source"),
                                dest=body.get("dest"),
                                peers=body.get("peers"),
                                seed=body.get("seed", False),
                            ),
                        )
                    elif path == "/stop":
                        body = self._body()
                        self._reject_unknown(body, STOP_FIELDS)
                        tid = body.get("id")
                        remove = body.get("remove", False)
                        if not isinstance(tid, str) or not tid:
                            raise DaemonError("id required")
                        if not isinstance(remove, bool):
                            raise DaemonError("remove must be true or false")
                        self._json(200, daemon.stop(tid, remove))
                    elif path == "/shutdown":
                        self._reject_unknown(self._body(), frozenset())
                        self._json(200, daemon.request_shutdown())
                    else:
                        self._json(404, {"error": "not found"})
                except DaemonError as e:
                    self._json(400, {"error": str(e)})
                except TypeError as e:
                    self._json(400, {"error": f"bad request: {e}"})
                except TimeoutError:
                    raise  # the request deadline fired: the transport answers 408
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": f"{type(e).__name__}: {e}"})

            @staticmethod
            def _reject_unknown(body: dict, allowed: frozenset[str]) -> None:
                unknown = sorted(set(body) - allowed)
                if unknown:
                    raise DaemonError(f"unknown field(s): {', '.join(unknown)}")

            def log_message(self, *a):
                if os.environ.get("PLANULA_DEBUG"):
                    super().log_message(*a)

        self.bind_host = host
        server = netguard.ThreadBoundedHTTPServer((host, port), Handler)
        bound = server.server_address[1]
        self.http_port = bound
        resumed = self.recover()
        print(
            f"planula daemon {__version__} listening on http://{host}:{bound} (ctrl-c to stop)",
            flush=True,
        )
        peer_port = engine.listening_port(self.ses)
        if peer_port:
            # The number a `get --peer host:port` needs, and libtorrent moves
            # off a busy port silently: 6881 is also qBittorrent's classic
            # torrent port, so this is not an edge case.
            moved = ""
            if self.wanted_peer_port and peer_port != self.wanted_peer_port:
                moved = f" ({self.wanted_peer_port} was busy — another client may hold it)"
            print(f"  peers:        {peer_port}{moved}", flush=True)
        if resumed:
            print(
                f"  resumed {resumed} torrent(s) from {engine.resume_dir(self.resume_base)}",
                flush=True,
            )
        if self.skipped_resume:
            print(
                f"  skipped {self.skipped_resume} resume file(s) saved for another "
                f"download root than {self.download_root}",
                flush=True,
            )
        if self.interface:
            print(
                f"  egress:       pinned to {self.interface} (UPnP, NAT-PMP and LSD off)",
                flush=True,
            )
            print(f"  {engine.INTERFACE_NOTE.format(device=self.interface)}", flush=True)
        if self.auth_token:
            print(f"  control token: {token_file()} (0600)", flush=True)
        elif self.no_token:
            print("  control auth: disabled (--no-token) — loopback development only", flush=True)
        else:
            print("  control auth: off (no token file on this loopback bind)", flush=True)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        def _on_sigterm(*_args: object) -> None:
            # systemd and Docker stop with SIGTERM, then wait TimeoutStopSec /
            # stop_grace_period for fastresume. Without this handler the default
            # disposition kills the process before a single alert is pumped.
            #
            # Only set a flag: a signal handler runs in the main thread, which
            # holds `self.lock` in a dozen places, so `request_shutdown()` here
            # could deadlock the handler against itself and lose the resume
            # data it exists to save. The loop below does the real work.
            self._sigterm = True

        previous = None
        try:
            previous = signal.signal(signal.SIGTERM, _on_sigterm)
        except (AttributeError, OSError, ValueError):
            previous = None  # not the main thread, or no SIGTERM on this platform
        try:
            while not self.stopping.is_set():
                if self._sigterm and not self._drain:
                    self._sigterm = False
                    self.request_shutdown()
                self.pump_once()
                if self._drain:
                    if not self._resume_requested:
                        self.stopping.set()  # all resume data flushed
                    elif time.monotonic() > (self._drain_deadline or 0):
                        self.stopping.set()  # don't hang shutdown
        finally:
            if previous is not None:
                try:
                    signal.signal(signal.SIGTERM, previous)
                except (OSError, ValueError):
                    pass
            server.shutdown()


# --- client (used by the CLI) --------------------------------------------------


def _origin(url: str) -> tuple[str, int | None] | None:
    """(host, port) of a URL, or None when it does not parse.

    ``$PLANULA_DAEMON`` is user input; a bad port there must not turn every
    command into a traceback.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return (parts.hostname or "").lower(), port


def _token_goes_here(url: str) -> bool:
    """Whether the control token may be attached to this URL.

    The token is one shared secret per home, and it is the only auth off
    loopback. Attaching it to whatever URL a command names meant one line —
    `planula status --url http://203.0.113.9:7337` — disclosed it in cleartext.
    It now goes to loopback, to the daemon pinned in `$PLANULA_DAEMON`, or over
    TLS. For anything else, set `PLANULA_DAEMON` to that node first.
    """
    from urllib.parse import urlsplit

    from . import netguard

    if urlsplit(url).scheme == "https":
        return True
    host = urlsplit(url).hostname
    if netguard.is_loopback(host):
        return True
    pinned = os.environ.get("PLANULA_DAEMON")
    if not pinned:
        return False
    here = _origin(url)
    return here is not None and _origin(pinned) == here


def _request(
    base_url: str, method: str, path: str, body: dict | None = None, timeout: float = 10.0
):
    import urllib.request

    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    if (tok := _read_token()) and _token_goes_here(url):
        headers["X-Planula-Token"] = tok
    req = urllib.request.Request(url, data=data, method=method, headers=headers)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers_, newurl):
            raise DaemonError(
                f"the control API redirected to {newurl}; refusing to follow it "
                "with the token attached"
            )

    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(req, timeout=timeout) as resp:
        return fsutil.loads_json(resp.read())


def ping(base_url: str | None = None) -> dict | None:
    """Is a daemon alive at this URL? None if not."""
    try:
        return _request(daemon_url(base_url), "GET", "/ping", timeout=2.0)
    except Exception:  # noqa: BLE001
        return None


def add(
    base_url: str | None, source: str, dest: str, peers: list[str] | None = None, seed: bool = False
) -> dict:
    return _request(
        daemon_url(base_url),
        "POST",
        "/add",
        {"source": source, "dest": dest, "peers": peers, "seed": seed},
    )


def status(base_url: str | None = None) -> dict:
    return _request(daemon_url(base_url), "GET", "/status")


def wait_until_settled(
    base_url: str | None,
    tid: str,
    timeout: float = 0.0,
    stall_timeout: float = engine.STALL_SECONDS,
    progress=None,
) -> dict:
    """Poll the daemon until torrent tid is complete AND files are on disk.

    Watches progress rather than the clock: ``timeout`` is an optional absolute
    cap and ``stall_timeout`` is the real limit. The daemon keeps transferring
    after this returns, so a timeout is "stop watching", not "stop downloading".
    """
    deadline = time.monotonic() + timeout if timeout else None
    last_done = -1
    last_change = time.monotonic()
    while True:
        st = _request(daemon_url(base_url), "GET", "/status")
        for t in st["torrents"]:
            if t["id"] == tid:
                if progress is not None:
                    progress(t)
                if t["settled"]:
                    return t
                done = t.get("totalDone") or 0
                now = time.monotonic()
                if done != last_done:
                    last_done = done
                    last_change = now
                elif now - last_change > stall_timeout:
                    raise engine.EngineError(
                        f"{t.get('name') or tid} received no data for "
                        f"{now - last_change:.0f}s ({t.get('peers', 0)} peers) — the "
                        "transfer is still running in the daemon; `planula status` "
                        "shows the live rates, and `planula stop` cancels it."
                    )
                break
        else:
            raise DaemonError(f"the daemon has no torrent {tid} — it may have been stopped")
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError(f"torrent {tid} did not settle within {timeout:g}s")
        time.sleep(0.5)
