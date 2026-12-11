"""End-to-end engine test: two sessions in one process — one seeds, one
downloads over loopback via direct peer injection. This is the M0 proof in
miniature (no tracker, no DHT, no webseed: pure peer transfer)."""

from __future__ import annotations

import hashlib

import pytest
from planula import engine
from planula import torrent as tr


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def content(tmp_path):
    d = tmp_path / "swarmtest"
    d.mkdir()
    (d / "README.md").write_text("# swarm test\n")
    (d / "weights.safetensors").write_bytes(b"\x5a" * 2_000_000)
    (d / "tokenizer.json").write_text("{}" * 1000)
    return d


def test_two_session_transfer(content, tmp_path):
    # 1. pack
    creation = tr.create_torrent(content, model_id="test/swarm", trackers=[])
    torrent_path = tmp_path / "swarmtest.torrent"
    torrent_path.write_bytes(creation.torrent_bytes)

    # 2. seeder session (seed_mode: files already on disk)
    seed_ses = engine.make_session(listen="127.0.0.1:21671", dht=False, allow_private_webseeds=True)
    seed_dir = tmp_path / "seeder"
    seed_dir.mkdir()
    # libtorrent expects the torrent's files under save_path/<name>/
    import shutil

    shutil.copytree(content, seed_dir / content.name)
    seed_handle = engine.add_torrent(seed_ses, torrent_path, seed_dir, seed_mode=True)

    # 3. downloader session on a different port, direct peer = the seeder
    dl_ses = engine.make_session(listen="127.0.0.1:21672", dht=False, allow_private_webseeds=True)
    dl_dir = tmp_path / "downloader"
    dl_dir.mkdir()
    dl_handle = engine.add_torrent(dl_ses, torrent_path, dl_dir, peers=[("127.0.0.1", 21671)])

    engine.run_until_complete(dl_ses, dl_handle, timeout=120)

    # 4. downloaded bytes must match the seeder's exactly
    src = seed_dir / content.name / "weights.safetensors"
    dst = dl_dir / content.name / "weights.safetensors"
    assert dst.is_file()
    # Compare digests, not the bytes: two 2 MB values in a failing assert make
    # pytest build a megabyte-scale diff, which on a slow runner outlives the
    # job's timeout and hides every other failure in the run.
    assert dst.stat().st_size == src.stat().st_size
    assert _digest(dst.read_bytes()) == _digest(src.read_bytes())
    readme_dst = dl_dir / content.name / "README.md"
    assert readme_dst.read_text() == "# swarm test\n"

    # seeder should observe having uploaded something
    st = seed_handle.status()
    assert st.total_upload > 0 or st.is_seeding


def test_webseed_floor(content, tmp_path):
    """Zero-peer availability: a plain HTTP server as webseed (BEP 19).

    The server MUST support Range requests (real webseed hosts — R2/S3/nginx
    — all do): v1 webseed requests can stream a full-body 200, but v2/hybrid
    block requests need proper 206 Partial Content responses. Probed on
    libtorrent 2.1.1: with Range support, hybrid and v2-only torrents both
    complete over webseeds.
    """
    import http.server
    import re
    import threading

    parent = content.parent

    class RangeHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            p = parent / self.path.lstrip("/")
            if not p.is_file():
                self.send_error(404)
                return
            size = p.stat().st_size
            rng = self.headers.get("Range")
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                start = int(m.group(1) or 0)
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
                with open(p, "rb") as f:
                    f.seek(start)
                    data = f.read(end - start + 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(data)
            else:
                data = p.read_bytes()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(data)

        def log_message(self, *a):  # silence
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        creation = tr.create_torrent(
            content,
            model_id="test/webseed",
            trackers=[],
            webseeds=[f"http://127.0.0.1:{port}/"],
        )
        torrent_path = tmp_path / "webseed.torrent"
        torrent_path.write_bytes(creation.torrent_bytes)

        dl_ses = engine.make_session(
            listen="127.0.0.1:0",
            dht=False,
            allow_private_webseeds=True,
        )
        dl_dir = tmp_path / "ws-downloader"
        dl_dir.mkdir()
        dl_handle = engine.add_torrent(dl_ses, torrent_path, dl_dir)
        engine.run_until_complete(dl_ses, dl_handle, timeout=120)

        got = dl_dir / content.name / "weights.safetensors"
        assert got.stat().st_size == 2_000_000
        assert _digest(got.read_bytes()) == _digest(b"\x5a" * 2_000_000)
    finally:
        server.shutdown()
