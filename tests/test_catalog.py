"""Catalog tests: init → add → verify (the CI gate) → resolve → revoke."""

from __future__ import annotations

import json
import threading

import nacl.signing
import pytest
from planula import catalog as cat
from planula import manifest as mf


def _gguf_bytes(n: int = 200_000) -> bytes:
    """Structurally valid GGUF with one I8 tensor filling exactly n bytes."""
    import struct

    key = b"general.architecture"
    val = b"llama"
    name = b"tensor"
    base = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, 1)
    base += (
        struct.pack("<Q", len(key)) + key + struct.pack("<I", 8) + struct.pack("<Q", len(val)) + val
    )
    record_len = len(struct.pack("<Q", len(name)) + name + struct.pack("<I", 1) + b"\0" * 8)
    record_len += 4 + 8  # type + offset

    data_start = (len(base) + record_len + 31) // 32 * 32
    data_len = n - data_start
    if data_len < 0 or data_len % 32:
        raise AssertionError("catalog GGUF fixture is not alignment-sized")
    meta = base + (
        struct.pack("<Q", len(name))
        + name
        + struct.pack("<I", 1)
        + struct.pack("<Q", data_len)
        + struct.pack("<i", 24)  # I8
        + struct.pack("<Q", 0)
    )
    meta += b"\x00" * ((-len(meta)) % 32)
    return meta + b"\x11" * data_len


@pytest.fixture()
def signing_key():
    return nacl.signing.SigningKey.generate()


@pytest.fixture()
def packed(tmp_path, signing_key):
    """A `planula pack`-style output dir (torrent + signed manifest)."""
    import base64

    content = tmp_path / "catmodel"
    content.mkdir()
    (content / "config.json").write_text("{}")
    (content / "model.gguf").write_bytes(_gguf_bytes())

    from planula import torrent as tr

    creation = tr.create_torrent(content, model_id="acme/catmodel", trackers=[])
    out = tmp_path / "catmodel.planula"
    out.mkdir()
    (out / "catmodel.torrent").write_bytes(creation.torrent_bytes)

    files = mf.build_file_entries(content, torrent_name="catmodel")
    m = mf.build_manifest(
        model_id="acme/catmodel",
        files=files,
        license_spdx="Apache-2.0",
        magnet=creation.magnet,
        webseeds=["http://127.0.0.1:1/"],  # floor present; not probed here
        publisher_pubkey_b64=base64.b64encode(bytes(signing_key.verify_key)).decode(),
        org="acme",
        version=1,
    )
    mf.sign_manifest(m, signing_key)
    mf.save_manifest(m, out / "manifest.json")
    return out


def test_init_add_verify(packed, tmp_path):
    cdir = tmp_path / "catalog"
    cat.init(cdir)
    assert (cdir / "manifests").is_dir()

    entry = cat.add(cdir, packed)
    assert entry["modelId"] == "acme/catmodel"
    assert entry["license"] == "Apache-2.0"

    # index reflects it
    index = cat.load_index(str(cdir))
    assert len(index["models"]) == 1

    # verify passes (webseed present but not probed)
    report = cat.verify(str(cdir), check_webseeds=False)
    assert len(report) == 1 and report[0]["ok"], report

    # resolve works and returns the manifest with the right revision
    m, entry, revoked = cat.resolve_manifest(str(cdir), "acme/catmodel")
    assert m["modelId"] == "acme/catmodel"
    assert m["revision"] == entry["revision"]
    assert revoked == []

    # unknown model
    with pytest.raises(cat.CatalogError):
        cat.resolve_manifest(str(cdir), "acme/nope")


def test_verify_catches_tampered_manifest(packed, tmp_path):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    # tamper: swap a file hash after signing
    mfile = cdir / "manifests" / "acme__catmodel.json"
    m = json.loads(mfile.read_text())
    m["files"][0]["sha256"] = "f" * 64
    mfile.write_text(json.dumps(m))
    report = cat.verify(str(cdir), check_webseeds=False)
    assert report[0]["ok"] is False
    assert "verification failed" in report[0]["error"] or "signature" in report[0]["error"]


def test_catalog_refuses_version_reuse_and_rollback(packed, tmp_path, signing_key):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    mfile = cdir / "manifests" / "acme__catmodel.json"

    # Same version, changed signed bytes (a changed webseed) is a substitution.
    m = json.loads(mfile.read_text())
    m["webseeds"] = ["http://127.0.0.1:2/"]
    mf.sign_manifest(m, signing_key)
    changed = tmp_path / "changed.planula"
    changed.mkdir()
    (changed / "manifest.json").write_text(json.dumps(m))
    (changed / "catmodel.torrent").write_bytes((packed / "catmodel.torrent").read_bytes())
    with pytest.raises(cat.CatalogError, match="different manifestDigest"):
        cat.add(cdir, changed, replace=True)

    # A lower version after a higher one is a rollback.
    current = json.loads(mfile.read_text())
    current["version"] = 2
    mf.sign_manifest(current, signing_key)
    (cdir / "manifests" / "acme__catmodel.json").write_text(json.dumps(current))
    m["version"] = 1
    mf.sign_manifest(m, signing_key)
    (changed / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(cat.CatalogError, match="older version"):
        cat.add(cdir, changed, replace=True)

    # Dropping the signed freshness fields is also a downgrade, not an update.
    m.pop("version")
    m.pop("expires")
    mf.sign_manifest(m, signing_key)
    (changed / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(cat.CatalogError, match="no version/expires"):
        cat.add(cdir, changed, replace=True)


def test_revocation_blocks(packed, tmp_path, signing_key):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    m = json.loads((packed / "manifest.json").read_text())
    kid = m["publisher"]["keyId"]

    # verify ok before revocation
    assert cat.verify(str(cdir), check_webseeds=False)[0]["ok"]

    entry = cat.revoke(cdir, kid, reason="key compromise test")
    assert entry["keyId"] == kid

    # resolve now refuses
    with pytest.raises(cat.RevokedKeyError):
        m2, e2, revoked = cat.resolve_manifest(str(cdir), "acme/catmodel")
        cat.check_not_revoked(m2, revoked)

    # verify fails with the revocation reason
    report = cat.verify(str(cdir), check_webseeds=False)
    assert report[0]["ok"] is False
    assert "REVOKED" in report[0]["error"]
    assert "key compromise test" in report[0]["error"]


def test_verify_catches_license_violation(packed, tmp_path, signing_key):
    """An index/manifest claiming a non-allowlist license fails the gate."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    mfile = cdir / "manifests" / "acme__catmodel.json"
    m = json.loads(mfile.read_text())
    m["license"]["spdx"] = "Proprietary"
    # re-sign so only the license gate can catch it
    mf.sign_manifest(m, signing_key)
    mfile.write_text(json.dumps(m))
    report = cat.verify(str(cdir), check_webseeds=False)
    assert report[0]["ok"] is False
    assert "allowlist" in report[0]["error"]


def test_webseed_probe(packed, tmp_path, signing_key):
    """The catalog webseed check requires real Range support (M0 finding)."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)

    # serve the content parent with the shipped webseed server
    from planula import webseed_server

    srv = webseed_server.make_server(tmp_path)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    # wire the webseed into the manifest (re-signed to stay consistent)
    mfile = cdir / "manifests" / "acme__catmodel.json"
    m = json.loads(mfile.read_text())
    m["webseeds"] = [f"http://127.0.0.1:{port}/"]
    mf.sign_manifest(m, signing_key)
    mfile.write_text(json.dumps(m))

    try:
        # the webseed is loopback; the probe refuses private addresses unless
        # the caller opts in, and this test's whole point is the 206 check.
        report = cat.verify(str(cdir), check_webseeds=True, allow_private_webseeds=True)
        assert report[0]["ok"], report
        assert report[0]["webseeds"][0]["ok"], report[0]["webseeds"]
    finally:
        srv.shutdown()


def test_a_catalog_cannot_serve_another_models_manifest(packed, tmp_path):
    """The signature is real; it just belongs to someone else."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    mfile = cdir / "manifests" / "acme__catmodel.json"
    m = json.loads(mfile.read_text())
    # Same org on purpose: the shape check already refuses a manifest whose
    # modelId is outside the publisher's own namespace. The remaining hole is
    # a *different model by the same publisher* served under this name.
    m["modelId"] = "acme/other-model"
    mfile.write_text(json.dumps(m))
    with pytest.raises(cat.CatalogError, match="points at a manifest for"):
        cat.resolve_manifest(str(cdir), "acme/catmodel")


def test_a_catalog_cannot_swap_the_revision(packed, tmp_path):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    index = json.loads((cdir / "index.json").read_text())
    index["models"][0]["revision"] = "0" * 16
    (cdir / "index.json").write_text(json.dumps(index))
    with pytest.raises(cat.CatalogError, match="the index says revision"):
        cat.resolve_manifest(str(cdir), "acme/catmodel")


def test_a_catalog_cannot_swap_the_publisher_key(packed, tmp_path):
    """Pinning is only meaningful if the catalog's entry names the same key."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    index = json.loads((cdir / "index.json").read_text())
    index["models"][0]["keyId"] = "ed25519:sha256:" + "0" * 16
    (cdir / "index.json").write_text(json.dumps(index))
    with pytest.raises(cat.CatalogError, match="the index names publisher key"):
        cat.resolve_manifest(str(cdir), "acme/catmodel")


def test_a_revocation_seen_once_is_not_forgotten(packed, tmp_path):
    """The list comes from the host it defends against; a later empty list
    must not restore a revoked key."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed)
    kid = json.loads((cdir / "index.json").read_text())["models"][0]["keyId"]
    cat.revoke(cdir, kid, "key leaked")
    assert any(e["keyId"] == kid for e in cat.load_revoked(str(cdir)))

    # The catalog changes hands and answers with nothing revoked.
    (cdir / "revoked.json").write_text('{"schemaVersion": 1, "revoked": []}')
    assert any(e["keyId"] == kid for e in cat.load_revoked(str(cdir)))

    # Deleting the file is the same trick with more steps.
    (cdir / "revoked.json").unlink()
    assert any(e["keyId"] == kid for e in cat.load_revoked(str(cdir)))


def test_revocation_memory_is_per_catalog(packed, tmp_path):
    first = tmp_path / "first"
    cat.add(first, packed)
    kid = json.loads((first / "index.json").read_text())["models"][0]["keyId"]
    cat.revoke(first, kid, "key leaked")
    cat.load_revoked(str(first))

    second = tmp_path / "second"
    cat.add(second, packed)
    assert cat.load_revoked(str(second)) == []
