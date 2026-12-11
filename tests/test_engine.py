"""End-to-end engine test: two sessions in one process — one seeds, one
downloads over loopback via direct peer injection. This is the M0 proof in
miniature (no tracker, no DHT, no webseed: pure peer transfer)."""

from __future__ import annotations

import hashlib
import os
import time

import pytest
from planula import engine
from planula import torrent as tr


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _assert_payload(path, expected: bytes) -> None:
    """Compare a downloaded file to what was seeded, without a 2 MB diff.

    Two multi-megabyte byte strings in a failing assert make pytest build a
    sequence diff that can outlive the job's timeout; a first-offset report
    says more in one line and costs one pass.
    """
    assert path.is_file(), f"{path} was not written"
    got = path.read_bytes()
    if got == expected:
        return
    assert len(got) == len(expected), f"{path}: {len(got)} bytes, expected {len(expected)}"
    first = next(i for i, (a, b) in enumerate(zip(got, expected, strict=True)) if a != b)
    differing = sum(1 for a, b in zip(got, expected, strict=True) if a != b)
    pytest.fail(
        f"{path}: {differing} of {len(expected)} bytes differ, first at offset {first}\n"
        f"  got  {got[first : first + 24].hex()}\n"
        f"  want {expected[first : first + 24].hex()}"
    )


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
    _assert_payload(dst, src.read_bytes())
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
        # A loopback webseed is a LAN mirror: the add-time webseed policy
        # refuses private targets unless the session opted in.
        dl_handle = engine.add_torrent(dl_ses, torrent_path, dl_dir, allow_private_webseeds=True)
        engine.run_until_complete(dl_ses, dl_handle, timeout=120)

        got = dl_dir / content.name / "weights.safetensors"
        expected = b"\x5a" * 2_000_000
        # is_seeding can be reported while the disk thread is still flushing;
        # on Windows a fresh handle has read zero-filled stretches of a file
        # that libtorrent has already hash-checked. Flush and look again before
        # calling it a bad download.
        deadline = time.monotonic() + 30
        while True:
            if got.read_bytes() == expected:
                break
            if time.monotonic() > deadline:
                _assert_payload(got, expected)  # reports count and first offset
            try:
                dl_handle.flush_cache()
            except Exception:  # noqa: BLE001 — flush is best effort
                pass
            time.sleep(0.25)
    finally:
        server.shutdown()


def test_binding_to_a_missing_interface_is_refused(monkeypatch):
    """libtorrent does not fail on an unresolvable device; it listens on
    nothing and the traffic goes out the default route."""
    from planula import engine

    monkeypatch.setattr(engine, "interface_exists", lambda name: False)
    with pytest.raises(engine.EngineError, match="no network interface named"):
        engine.make_session(interface="utun-no-such-device")


def test_interface_exists_accepts_a_real_device():
    import socket

    from planula import engine

    names = [name for _, name in socket.if_nameindex()]
    assert names
    assert engine.interface_exists(names[0])
    assert not engine.interface_exists("planula-nonexistent0")


def test_listen_port_parsing_handles_brackets():
    from planula import engine

    assert engine.parse_listen_port("0.0.0.0:6881") == 6881
    assert engine.parse_listen_port("[::1]:6881") == 6881
    assert engine.parse_listen_port("0.0.0.0:0") == 0


@pytest.mark.skipif(
    os.name == "nt",
    reason="libtorrent wants a Windows adapter GUID, which if_nameindex() does "
    "not return; binding to a friendly name is unverified there and the flag "
    "says so in docs/privacy.md",
)
def test_a_bound_session_comes_up_on_the_device():
    import socket

    from planula import engine

    name = [n for _, n in socket.if_nameindex()][0]
    ses = engine.make_session(listen="0.0.0.0:0", dht=False, upnp=True, interface=name)
    assert ses.listen_port() > 0
    ses.pause()
