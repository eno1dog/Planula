"""The shipped `planula webseed` server: range support (206s) end to end —
both as an HTTP surface and as an actual webseed behind a torrent download
(the availability floor at zero peers)."""

from __future__ import annotations

import hashlib
import threading
import urllib.request

import pytest
from planula import engine, webseed_server
from planula import torrent as tr


@pytest.fixture()
def content(tmp_path):
    d = tmp_path / "wsmodel"
    d.mkdir()
    (d / "README.md").write_text("# ws\n")
    (d / "model.gguf").write_bytes(b"\x42" * 900_000)
    return d


@pytest.fixture()
def server(tmp_path):
    srv = webseed_server.make_server(tmp_path)  # serves the content parent
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, port
    srv.shutdown()


def test_range_requests(server, content):
    _srv, port = server
    base = f"http://127.0.0.1:{port}/wsmodel/model.gguf"
    # full GET
    with urllib.request.urlopen(base, timeout=10) as r:
        assert r.status == 200 and len(r.read()) == 900_000
    # range GET -> 206 with exactly the requested bytes
    req = urllib.request.Request(base, headers={"Range": "bytes=100-199"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.status == 206
        assert r.headers["Content-Range"] == "bytes 100-199/900_000".replace("_", "")
        assert len(r.read()) == 100
    # HEAD works (used by probes)
    req = urllib.request.Request(base, method="HEAD")
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.status == 200 and r.headers["Content-Length"] == str(900_000)
    # path traversal is contained
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/../etc/passwd", timeout=5)
        pytest.fail("traversal escaped the root")
    except Exception:
        pass


def test_webseed_server_as_availability_floor(content, tmp_path, server):
    """Zero peers: the shipped server alone completes a hybrid torrent."""
    _srv, port = server
    creation = tr.create_torrent(
        content,
        model_id="test/ws-server",
        trackers=[],
        webseeds=[f"http://127.0.0.1:{port}/"],
    )
    torrent_path = tmp_path / "ws.torrent"
    torrent_path.write_bytes(creation.torrent_bytes)

    dl_dir = tmp_path / "dl"
    dl_dir.mkdir()
    ses = engine.make_session(listen="127.0.0.1:0", dht=False, allow_private_webseeds=True)
    handle = engine.add_torrent(ses, torrent_path, dl_dir, allow_private_webseeds=True)
    engine.run_until_complete(ses, handle, timeout=120)

    got = dl_dir / content.name / "model.gguf"
    assert got.stat().st_size == 900_000
    assert (
        hashlib.sha256(got.read_bytes()).hexdigest()
        == hashlib.sha256(b"\x42" * 900_000).hexdigest()
    )
