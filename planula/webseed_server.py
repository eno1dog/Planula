"""`planula webseed DIR` — be your own availability floor.

A zero-config static file server with proper Range support (BEP 19 webseed
host requirement — see M0-NOTES.md: v1 webseed downloads can stream a
full-body 200, but v2/hybrid block requests need 206 Partial Content).

Not for public internet exposure: it's the "I want to test / self-host a
webseed on my LAN" tool. For production, put the packed files on any
range-supporting object store or CDN (R2/S3/nginx) — same bytes, same URLs.
"""

from __future__ import annotations

import http.server
import re
import threading
from pathlib import Path


class RangeStaticHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    root: Path = Path(".")  # bound per-server via factory

    def do_GET(self) -> None:
        self._serve(head_only=False)

    def do_HEAD(self) -> None:
        self._serve(head_only=True)

    def _serve(self, head_only: bool) -> None:
        # path safety: only files under root
        root = self.root.resolve()
        target = (root / self.path.lstrip("/")).resolve()
        if not str(target).startswith(str(root)) or not target.is_file():
            self.send_error(404)
            return
        size = target.stat().st_size
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if not m:
                self.send_error(416)
                return
            start = int(m.group(1) or 0)
            end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if not head_only:
                with open(target, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(remaining, 1 << 16))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        if not head_only:
            with open(target, "rb") as f:
                while True:
                    chunk = f.read(1 << 16)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def log_message(self, fmt, *args):  # default: quiet unless PLANULA_DEBUG
        import os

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
        {"root": directory},
    )
    return http.server.ThreadingHTTPServer((host, port), handler)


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
