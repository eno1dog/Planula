"""`planula webseed DIR` — be your own availability floor.

A zero-config static file server with proper Range support (BEP 19 webseed
host requirement — see docs/reference: v1 webseed downloads can stream a
full-body 200, but v2/hybrid block requests need 206 Partial Content).

Not for public internet exposure: it's the "I want to test / self-host a
webseed on my LAN" tool. For production, put the packed files on any
range-supporting object store or CDN (R2/S3/nginx) — same bytes, same URLs.

Path handling is deliberately strict: the request path is URL-decoded, the
result must resolve inside the served directory (so `..`, symlinks and
`/root-evil` tricks all fail), and only regular files are served — the file is
opened with `O_NOFOLLOW` and the *descriptor* is what gets validated, so a
symlink swapped in after the containment check is refused too. Error bodies are
fixed strings: a filesystem path never reaches a client.
"""

from __future__ import annotations

import http.server
import mimetypes
import os
import re
import stat
import threading
import urllib.parse
from pathlib import Path
from typing import BinaryIO

from . import netguard

CHUNK = 1 << 16
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class RangeStaticHandler(netguard.GuardedHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    root: Path = Path(".")  # bound per-server via factory
    bind_host: str = "127.0.0.1"
    _flushed = False
    # Torrent clients open many parallel range requests; 64 in flight is plenty
    # for a self-hosted webseed and bounds the thread count for the rest.
    slots = threading.BoundedSemaphore(64)

    def do_GET(self) -> None:
        self._flushed = False
        self._guarded(head_only=False)

    def do_HEAD(self) -> None:
        self._flushed = False
        self._guarded(head_only=True)

    # -- request guard ---------------------------------------------------------

    def _guarded(self, head_only: bool) -> None:
        """Run the request; never let an exception text become a response.

        A traceback or an ``OSError`` message from the filesystem carries the
        absolute path of the served directory, which we do not hand to a
        client. Anything unexpected becomes a body-less 500 and (under
        PLANULA_DEBUG) a traceback on stderr.

        A slot is taken before any work starts and given back in ``finally``,
        so a burst above the cap is refused with a fixed 503 instead of adding
        another thread.
        """
        reject = netguard.check(self, bind_host=self.bind_host, require_json=False)
        if reject:
            # A rebinding page arrives with its own domain in Host and gets a
            # same-origin view of every file under the served directory.
            # An operator behind a public name lists it in PLANULA_ALLOWED_HOSTS.
            try:
                self._refuse(reject[0])
            except OSError:
                pass
            return
        if not self.slots.acquire(blocking=False):
            try:
                self._refuse(503)
            except OSError:
                pass
            return
        try:
            self._serve(head_only)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001 — fail closed, leak nothing
            if os.environ.get("PLANULA_DEBUG"):
                raise
            if not self._flushed:
                try:
                    self._refuse(500)
                except OSError:
                    pass
        finally:
            self.slots.release()

    def end_headers(self) -> None:  # noqa: N802 — stdlib spelling
        self._flushed = True
        super().end_headers()

    def _refuse(self, code: int) -> None:
        """Error response with a fixed body, never a filesystem path."""
        body = {
            404: b"not found\n",
            421: b"unexpected host\n",
            503: b"server busy\n",
        }.get(code, b"internal error\n")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if code == 503:
            self.send_header("Retry-After", "5")
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _unsatisfiable(self, size: int) -> None:
        """416 for a range we will not honour (also framing-correct: no body)."""
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- file open -------------------------------------------------------------

    def _open_target(self) -> tuple[BinaryIO, os.stat_result] | None:
        """Open the requested file and prove the *fd* is a regular file in root.

        The containment check and the ``open`` are separate syscalls, so a
        symlink swapped in between used to be followed out of the served tree.
        Here we resolve first, then open with ``O_NOFOLLOW`` and ``fstat`` the
        descriptor, and finally require that the opened inode is the one we
        resolved — a swap is either refused by ``O_NOFOLLOW`` or caught by the
        inode comparison.
        """
        path = urllib.parse.urlparse(self.path).path
        rel = urllib.parse.unquote(path).lstrip("/")
        if "\x00" in rel or any(ord(ch) < 0x20 for ch in rel):
            return None
        root = Path(self.root).resolve()
        try:
            target = (root / rel).resolve()
        except (OSError, ValueError):
            return None
        if not target.is_relative_to(root):
            return None
        try:
            fd = os.open(target, os.O_RDONLY | _O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError("not a regular file")
            lst = os.lstat(target)
            if (lst.st_dev, lst.st_ino) != (st.st_dev, st.st_ino):
                raise OSError("file changed between resolve and open")
        except OSError:
            os.close(fd)
            return None
        return os.fdopen(fd, "rb"), st

    # -- serving ---------------------------------------------------------------

    def _serve(self, head_only: bool) -> None:
        opened = self._open_target()
        if opened is None:
            self._refuse(404)
            return
        f, st = opened
        with f:
            size = st.st_size
            # the *requested* name (not a filesystem path) picks the type
            name = urllib.parse.unquote(urllib.parse.urlparse(self.path).path).rsplit("/", 1)[-1]
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            etag = f'"{size:x}-{int(st.st_mtime):x}"'

            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self._common_headers(ctype, etag)
                self.end_headers()
                return

            rng = (self.headers.get("Range") or "").strip()
            if not rng:
                self._send_file(f, size, ctype, etag, head_only)
                return
            if "," in rng:
                # Multi-range: never sent by a webseed client and it would mean
                # assembling multipart/byteranges — refuse instead of answering
                # a two-byte request with the whole model.
                self._unsatisfiable(size)
                return
            m = RANGE_RE.match(rng)
            if not m or not (m.group(1) or m.group(2)):
                # Not a single byte range we understand: no Range semantics,
                # serve the whole body rather than pretending to honour it.
                self._send_file(f, size, ctype, etag, head_only)
                return
            if not m.group(1):
                # suffix range: "bytes=-500" means the last 500 bytes
                suffix = int(m.group(2))
                start = max(size - suffix, 0)
                end = size - 1
            else:
                start = int(m.group(1))
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            if start > end or start >= size:
                self._unsatisfiable(size)
                return
            length = end - start + 1
            self.send_response(206)
            self._common_headers(ctype, etag)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            if not head_only:
                self._copy(f, start, length)

    def _send_file(self, f: BinaryIO, size: int, ctype: str, etag: str, head_only: bool) -> None:
        self.send_response(200)
        self._common_headers(ctype, etag)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        if not head_only:
            self._copy(f, 0, size)

    def _common_headers(self, ctype: str, etag: str) -> None:
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "public, max-age=300")

    def _copy(self, f: BinaryIO, start: int, length: int) -> None:
        """Stream a range from the already-open fd (sendfile when possible)."""
        try:
            sent = 0
            if hasattr(self.connection, "sendfile"):
                while sent < length:
                    try:
                        n = self.connection.sendfile(f, start + sent, length - sent)
                    except (AttributeError, OSError):
                        break
                    if not n:
                        return
                    sent += n
            if sent >= length:
                return
            f.seek(start + sent)
            remaining = length - sent
            while remaining > 0:
                chunk = f.read(min(remaining, CHUNK))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, fmt, *args):  # default: quiet unless PLANULA_DEBUG
        if os.environ.get("PLANULA_DEBUG"):
            super().log_message(fmt, *args)


def make_server(
    directory: Path, host: str = "127.0.0.1", port: int = 0
) -> http.server.ThreadingHTTPServer:
    """Construct (but don't start) the server — for tests and embedding."""
    directory = Path(directory).resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"not a directory: {directory}")
    handler = type(
        "BoundRangeHandler",
        (RangeStaticHandler,),
        {"root": directory, "bind_host": host},
    )

    # The thread cap is taken before a thread exists, so a range-request flood
    # cannot spawn one per connection; the handler's own slot cap is the
    # second, request-level limit.
    return netguard.ThreadBoundedHTTPServer((host, port), handler)


def serve_forever(
    directory: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    ready: threading.Event | None = None,
) -> None:
    """Serve a directory (blocking). Call in a thread or the CLI main thread."""
    server = make_server(directory, host, port)
    bound_port = server.server_address[1]
    if ready is not None:
        ready.port = bound_port  # type: ignore[attr-defined]
        ready.set()
    try:
        server.serve_forever()
    finally:
        server.server_close()
