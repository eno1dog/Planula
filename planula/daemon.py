"""`planula daemon` — a persistent libtorrent session owning all transfers.

Why: a per-invocation CLI session pays DHT bootstrap (~minutes) every run,
loses peer continuity, and stops transfers when the process exits. The
daemon keeps one session alive: downloads continue after `planula get`
returns, seeding survives terminal close, and fastresume is saved
continuously so restarts are instant.

Control API (JSON over HTTP, loopback by default):
    GET  /ping                       -> {"ok": true, "version", "uptime"}
    POST /add    {source, dest, peers?, seed?}      -> {"id", "name"}
    GET  /status                     -> {"torrents": [...], ...}
    POST /stop    {id, remove?}      -> {"ok": true}
    POST /shutdown                   -> {"ok": true}

`planula get` auto-delegates to a running daemon (same machine, shared
disk) and then does verification + landing locally — trust stays in the
manifest, never in the daemon.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import libtorrent as lt

from . import __version__, engine

DEFAULT_URL = "http://127.0.0.1:7337"


class DaemonError(Exception):
    pass


def daemon_url(explicit: str | None = None) -> str:
    import os

    return explicit or os.environ.get("PLANULA_DAEMON", DEFAULT_URL)


# --- daemon -------------------------------------------------------------------


STATE_NAMES = {
    1: "checking",
    2: "fetching-metadata",
    3: "downloading",
    4: "finished",
    5: "seeding",
}


class Daemon:
    def __init__(
        self,
        *,
        listen: str = "0.0.0.0:0",
        allow_private_webseeds: bool = False,
        resume_base: Path | None = None,
    ):
        self.ses = engine.make_session(
            listen=listen, dht=True, allow_private_webseeds=allow_private_webseeds
        )
        self.torrents: dict[str, dict[str, Any]] = {}  # id -> {handle, settled}
        self.lock = threading.Lock()
        self.resume_base = resume_base
        self.started = time.time()
        self.stopping = threading.Event()
        self._last_resume_save = 0.0
        # resume saves are REQUESTED by any thread but PERFORMED only by the
        # pump loop (the sole alert consumer) — two alert waiters deadlock/
        # race otherwise (probed: /stop hung exactly this way).
        self._resume_requested: dict[str, Any] = {}  # tid -> handle
        self._drain = False
        self._drain_deadline: float | None = None

    # -- torrent operations (called from HTTP threads; libtorrent is thread-safe)

    def add(self, source: str, dest: str, peers: list | None = None, seed: bool = False) -> dict:
        if not isinstance(source, str) or not source:
            raise DaemonError("source required (.torrent path or magnet URI)")
        if not (source.startswith("magnet:") or Path(source).exists()):
            raise DaemonError(f"no such source: {source}")
        save_path = Path(dest).expanduser()
        save_path.mkdir(parents=True, exist_ok=True)
        peer_list = [(p.split(":")[0], int(p.split(":")[1])) for p in peers or []]
        handle = engine.add_torrent(
            self.ses,
            source,
            save_path,
            seed_mode=seed,
            peers=peer_list,
            resume_base=self.resume_base,
        )
        ih = handle.info_hashes()
        tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
        with self.lock:
            self.torrents[tid] = {"handle": handle, "settled": False}
        return {"id": tid, "name": handle.status().name or "pending-metadata"}

    def status(self) -> dict:
        out = []
        with self.lock:
            items = list(self.torrents.items())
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
                }
            )
        return {
            "ok": True,
            "version": __version__,
            "uptime": round(time.time() - self.started, 1),
            "dhtNodes": self.ses.status().dht_nodes
            if hasattr(self.ses.status(), "dht_nodes")
            else None,
            "torrents": out,
        }

    def _request_resume(self, tid: str, handle) -> None:
        """Ask for fastresume; the pump loop writes it when the alert lands."""
        try:
            handle.save_resume_data(lt.save_flags_t.save_info_dict)
            self._resume_requested[tid] = handle
        except Exception:  # noqa: BLE001 — flag enum varies by version
            try:
                handle.save_resume_data()
                self._resume_requested[tid] = handle
            except Exception:  # noqa: BLE001
                pass

    def stop(self, id: str, remove: bool = False) -> dict:  # noqa: A002 (wire name)
        with self.lock:
            rec = self.torrents.pop(id, None)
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

    # -- main loop

    def _write_resume(self, params) -> None:
        try:
            data = lt.bencode(lt.write_resume_data(params))
            ih = params.info_hashes
            tid = str(ih.v1) if ih.has_v1() else str(ih.v2)
            path = engine.resume_dir(self.resume_base) / f"{tid}.fastresume"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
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
                if rec["handle"].is_valid() and not rec["settled"]:
                    self._request_resume(tid, rec["handle"])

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

    def run(self, host: str = "127.0.0.1", port: int = 7337) -> None:
        daemon = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _json(self, code: int, obj: dict) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}") if n else {}

            def do_GET(self):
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
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": str(e)})

            def do_POST(self):
                try:
                    path = urlparse(self.path).path
                    if path == "/add":
                        self._json(200, daemon.add(**self._body()))
                    elif path == "/stop":
                        self._json(200, daemon.stop(**self._body()))
                    elif path == "/shutdown":
                        self._json(200, daemon.request_shutdown())
                    else:
                        self._json(404, {"error": "not found"})
                except DaemonError as e:
                    self._json(400, {"error": str(e)})
                except TypeError as e:
                    self._json(400, {"error": f"bad request: {e}"})
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"error": str(e)})

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer((host, port), Handler)
        bound = server.server_address[1]
        self.http_port = bound
        print(
            f"planula daemon {__version__} listening on http://{host}:{bound} (ctrl-c to stop)",
            flush=True,
        )
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            while not self.stopping.is_set():
                self.pump_once()
                if self._drain:
                    if not self._resume_requested:
                        self.stopping.set()  # all resume data flushed
                    elif time.monotonic() > (self._drain_deadline or 0):
                        self.stopping.set()  # don't hang shutdown
        finally:
            server.shutdown()


# --- client (used by the CLI) --------------------------------------------------


def _request(
    base_url: str, method: str, path: str, body: dict | None = None, timeout: float = 10.0
):
    import urllib.request

    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"} if data else {}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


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
    base_url: str | None, tid: str, timeout: float = 1800.0, progress=None
) -> dict:
    """Poll the daemon until torrent tid is complete AND files are on disk."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = _request(daemon_url(base_url), "GET", "/status")
        for t in st["torrents"]:
            if t["id"] == tid:
                if progress is not None:
                    progress(t)
                if t["settled"]:
                    return t
                break
        time.sleep(0.5)
    raise TimeoutError(f"torrent {tid} did not settle within {timeout}s")
