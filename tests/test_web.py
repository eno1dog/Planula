"""Web UI tests: the whole sharing story in-process — publish via the API,
browse the catalog, download through the embedded daemon from a webseed
floor, verify against the signed manifest, all over HTTP."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from planula import catalog as cat
from planula import webseed_server
from planula.web import WebError, WebUI


@pytest.fixture()
def content(tmp_path):
    d = tmp_path / "sharemodel"
    d.mkdir()
    (d / "config.json").write_text("{}")
    import struct

    key = b"general.architecture"
    val = b"llama"
    name = b"tensor"
    total = 1_200_000
    head = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, 1)
    head += (
        struct.pack("<Q", len(key)) + key + struct.pack("<I", 8) + struct.pack("<Q", len(val)) + val
    )
    record_len = 8 + len(name) + 4 + 8 + 4 + 8
    data_start = (len(head) + record_len + 31) // 32 * 32
    data_len = total - data_start
    assert data_len % 32 == 0
    head += (
        struct.pack("<Q", len(name))
        + name
        + struct.pack("<I", 1)
        + struct.pack("<Q", data_len)
        + struct.pack("<i", 24)  # I8
        + struct.pack("<Q", 0)
    )
    head += b"\x00" * (-len(head) % 32)
    payload = head + b"\x77" * data_len
    assert len(payload) == total
    (d / "model.gguf").write_bytes(payload)
    return d


@pytest.fixture()
def webseed(tmp_path):
    srv = webseed_server.make_server(tmp_path)  # serves the content parent
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}/"
    srv.shutdown()


@pytest.fixture()
def ui(tmp_path, webseed):
    cat_dir = tmp_path / "catalog"
    cat.init(cat_dir)
    ui = WebUI(
        cat_dir,
        download_root=tmp_path / "downloads",
        token="sekrit",
        allow_private_webseeds=True,
        listen="127.0.0.1:21890",
    )
    t = threading.Thread(target=ui.run, kwargs={"host": "127.0.0.1", "port": 0}, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not hasattr(ui, "http_port") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert hasattr(ui, "http_port")
    yield ui, f"http://127.0.0.1:{ui.http_port}"
    ui.stopping.set()


def _get(base, path, *, token="sekrit"):
    req = urllib.request.Request(base + path)
    if token:
        req.add_header("X-Planula-Token", token)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, json.loads(r.read())


def _post(base, path, body, headers=None, *, auth=True):
    send = {"Content-Type": "application/json", **(headers or {})}
    if auth and "X-Planula-Token" not in send:
        send["X-Planula-Token"] = "sekrit"
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode(),
        headers=send,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_html_and_catalog_mount(ui):
    _ui, base = ui
    with urllib.request.urlopen(base + "/", timeout=10) as r:
        html = r.read().decode()
        assert r.status == 200 and "planula" in html
    code, index = _get(base, "/catalog/index.json")
    assert code == 200 and index["models"] == []
    code, ver = _get(base, "/api/version")
    assert code == 200 and ver["ok"]


def test_publish_browse_get_verify(ui, content, webseed):
    """The full sharing loop, browser's side of the wire."""
    _ui, base = ui

    # 1. publish via the API (isolated PLANULA_HOME keygens a publisher key)
    code, res = _post(
        base,
        "/api/publish",
        {
            "content": str(content),
            "name": "acme/sharemodel",
            "license": "Apache-2.0",
            "webseeds": webseed,
            "description": "web ui test model",
        },
    )
    assert code == 200, res
    jid = res["id"]

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        code, st = _get(base, "/api/status")
        job = next((j for j in st["jobs"] if j["id"] == jid), None)
        if job and job["state"] == "done":
            break
        if job and job["state"] == "error":
            pytest.fail(f"publish job failed: {job['error']}")
        time.sleep(0.25)
    else:
        pytest.fail("publish job did not finish")

    # packed artifacts exist and the catalog indexes the model
    code, listing = _get(base, "/api/catalog")
    assert code == 200
    models = listing["models"]
    assert [m["modelId"] for m in models] == ["acme/sharemodel"]
    assert models[0]["license"] == "Apache-2.0"
    # The health probe runs off the request thread and answers "checking…"
    # until it lands, so the browser polls; wait the same way it does. A failed
    # probe is retried after ten seconds, so a transient refusal heals instead
    # of pinning the model to "down" for a minute.
    deadline = time.monotonic() + 45
    health = models[0]["webseedHealth"][0]
    while health["ok"] is not True and time.monotonic() < deadline:
        time.sleep(0.25)
        code, listing = _get(base, "/api/catalog")
        assert code == 200
        health = listing["models"][0]["webseedHealth"][0]
    assert health["ok"] is True, health

    # detail endpoint serves the manifest
    code, detail = _get(base, "/api/catalog/acme%2Fsharemodel")
    assert code == 200
    assert detail["manifest"]["modelId"] == "acme/sharemodel"

    # catalog mount serves the .torrent for remote CLI users
    with urllib.request.urlopen(
        base + "/catalog/torrents/acme__sharemodel.torrent", timeout=10
    ) as r:
        assert r.status == 200
        assert r.headers["Content-Type"] == "application/x-bittorrent"

    # 2. get it: embedded daemon downloads from the webseed floor
    code, res = _post(base, "/api/get", {"modelId": "acme/sharemodel"})
    assert code == 200, res
    tid = res["id"]

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        code, st = _get(base, "/api/status")
        t = next(t for t in st["torrents"] if t["id"] == tid)
        if t["settled"] and t["verified"] is not None:
            break
        time.sleep(0.5)
    else:
        pytest.fail("download did not settle+verify")

    assert t["verified"] is True, t.get("verifyError")
    assert t["modelId"] == "acme/sharemodel"
    assert t["checks"]["fail"] == 0, t.get("verifyError")
    got = Path(t["savePath"]) / content.name / "model.gguf"
    assert got.is_file() and got.read_bytes().startswith(b"GGUF")

    # 3. re-get is a dedupe, not a second transfer
    code, res = _post(base, "/api/get", {"modelId": "acme/sharemodel"})
    assert res["alreadyActive"] is True

    # 4. exec-risk / license gates still apply over the wire
    code, res = _post(
        base,
        "/api/publish",
        {
            "content": str(content),
            "name": "acme/bad-license",
            "license": "CC-BY-NC-4.0",
            "webseeds": webseed,
        },
    )
    assert code == 400 and "allowlisted" in res["error"]

    # 5. community endorsement: vouching with the publisher's own key is a
    #    self-endorsement — stored but not counted (that's the point)
    code, res = _post(base, "/api/endorse", {"modelId": "acme/sharemodel", "org": "publisher-self"})
    assert code == 200 and res["endorsement"]["checks"]["fail"] == 0, res
    code, listing = _get(base, "/api/catalog")
    m = next(m for m in listing["models"] if m["modelId"] == "acme/sharemodel")
    assert m["endorsements"] == 0 and m["checksOk"] is True

    # 6. an endorsement from a *different* key counts
    import nacl.signing
    from planula import checks as ck
    from planula import endorse as en2

    verifier = nacl.signing.SigningKey.generate()
    manifest = _ui.downloads[tid]["manifest"]
    content_dir = _ui.downloads[tid]["dest"]
    report = ck.run_checks(manifest, content_dir=content_dir, check_webseeds=False)
    e = en2.build_endorsement(manifest, report, verifier, org="reef-guild", content_dir=content_dir)
    en2.add_endorsement(_ui.catalog_dir, e)
    _ui._catalog_cache = (0.0, [])
    code, detail = _get(base, "/api/catalog/acme%2Fsharemodel")
    assert detail["endorsements"] == 1
    assert detail["endorsers"][0]["org"] == "reef-guild"
    assert detail["verification"]["summary"]["fail"] == 0


def test_publish_rejects_missing_webseed(ui, content):
    """No webseed floor = rejected: zero-peer swarms would be dead on arrival."""
    _ui, base = ui
    code, res = _post(
        base,
        "/api/publish",
        {"content": str(content), "name": "acme/nofloor", "license": "Apache-2.0", "webseeds": ""},
    )
    assert code == 400 and "webseed" in res["error"].lower()


def test_token_gate(tmp_path, webseed):
    """--token protects POSTs; GETs stay open for browsing."""
    cat_dir = tmp_path / "catalog"
    cat.init(cat_dir)
    ui = WebUI(
        cat_dir,
        download_root=tmp_path / "dl",
        token="sekrit",
        allow_private_webseeds=True,
        listen="127.0.0.1:21891",
    )
    t = threading.Thread(target=ui.run, kwargs={"host": "127.0.0.1", "port": 0}, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not hasattr(ui, "http_port") and time.monotonic() < deadline:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{ui.http_port}"
    try:
        # GETs open
        code, _ = _get(base, "/api/catalog", token=None)
        assert code == 200
        # POST without token -> 401
        code, res = _post(base, "/api/get", {"modelId": "acme/x"}, auth=False)
        assert code == 401 and "token" in res["error"]
        # POST with wrong token -> 401
        code, res = _post(
            base, "/api/get", {"modelId": "acme/x"}, headers={"X-Planula-Token": "wrong"}
        )
        assert code == 401
        # POST with the right token passes auth (fails on unknown model: 404)
        code, res = _post(
            base, "/api/get", {"modelId": "acme/x"}, headers={"X-Planula-Token": "sekrit"}
        )
        assert code == 404 and "not in catalog" in res["error"]
    finally:
        ui.stopping.set()


def test_catalog_mount_publishes_only_catalog_files(ui, tmp_path):
    """A catalog is normally a git checkout; serving it wholesale published
    `.git/config` (often a remote URL with a token) and the operator's notes."""
    ui_obj, base = ui
    hidden = Path(ui_obj.catalog_dir) / ".git"
    hidden.mkdir()
    (hidden / "config").write_text('[remote "origin"]\n\turl = https://u:p@example/x\n')
    (Path(ui_obj.catalog_dir) / "notes.md").write_text("private\n")
    for path in ("/catalog/.git/config", "/catalog/notes.md"):
        with pytest.raises(urllib.error.HTTPError) as err:
            _get(base, path, token=None)
        assert err.value.code == 404
    code, _ = _get(base, "/catalog/index.json", token=None)
    assert code == 200


def test_no_token_is_refused_on_a_reachable_bind(tmp_path):
    cat_dir = Path(tmp_path) / "catalog"
    cat.init(cat_dir)
    ui = WebUI(
        cat_dir,
        download_root=tmp_path / "dl",
        no_token=True,
        listen="127.0.0.1:21892",
    )
    with pytest.raises(WebError, match="loopback bind"):
        ui.run(host="0.0.0.0", port=0)
