"""Verification checks + community endorsements.

The checks suite must catch real problems (bad GGUF magic, hostile
safetensors headers, pickles, path tricks), be honest about what it
couldn't run (skips), and endorsements must bind cryptographically to
the exact revision + check outcome — with revocation and self-vouching
handled.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import struct
from datetime import UTC, datetime, timedelta

import nacl.signing
import pytest
from planula import catalog as cat
from planula import checks as ck
from planula import endorse as en
from planula import identity as ident
from planula import manifest as mf
from planula import netguard, publish


def _gguf_bytes(
    n_bytes: int = 4096, magic: bytes = b"GGUF", version: int = 3, arch: str = "llama"
) -> bytes:
    key = b"general.architecture"
    val = arch.encode()
    head = magic + struct.pack("<I", version) + struct.pack("<QQ", 0, 1)
    head += (
        struct.pack("<Q", len(key)) + key + struct.pack("<I", 8) + struct.pack("<Q", len(val)) + val
    )
    return head + b"\x00" * (n_bytes - len(head))


def _safetensors_bytes(tensor_bytes: int = 64) -> bytes:
    header = json.dumps(
        {
            "tok": {"dtype": "I32", "shape": [2], "data_offsets": [0, 8]},
            "emb": {"dtype": "I32", "shape": [2], "data_offsets": [8, tensor_bytes]},
        }
    ).encode()
    return struct.pack("<Q", len(header)) + header + b"\x00" * tensor_bytes


@pytest.fixture()
def good_content(tmp_path):
    d = tmp_path / "goodmodel"
    d.mkdir()
    (d / "model.gguf").write_bytes(_gguf_bytes())
    (d / "model.safetensors").write_bytes(_safetensors_bytes())
    (d / "config.json").write_text('{"arch": "llama"}')
    return d


@pytest.fixture()
def publisher_key():
    return nacl.signing.SigningKey.generate()


@pytest.fixture()
def packed(tmp_path, good_content, publisher_key):
    return publish.pack_model(
        good_content,
        name="acme/goodmodel",
        license_spdx="Apache-2.0",
        webseeds=["http://127.0.0.1:1/"],
        out=tmp_path / "packed",
        publisher={"public": base64.b64encode(bytes(publisher_key.verify_key)).decode()},
        signing_key=publisher_key,
    )


def _by_id(report, cid):
    return next(c for c in report.checks if c.id == cid)


# --- the deep checks -----------------------------------------------------------


def test_good_pack_passes(packed, good_content, tmp_path):
    report = ck.run_checks(
        packed.manifest,
        content_dir=tmp_path,  # manifest paths are torrent-relative
        torrent_file=packed.torrent_path,
        check_webseeds=False,
    )
    assert report.ok(), [(c.id, c.status, c.detail) for c in report.checks]
    s = report.summary
    assert s[ck.PASS] >= 8
    assert s[ck.FAIL] == 0
    assert _by_id(report, "gguf-format").status == ck.PASS
    assert _by_id(report, "safetensors-format").status == ck.PASS
    # the pack carries its own verification report
    v = json.loads((packed.out_dir / "verification.json").read_text())
    assert v["summary"][ck.FAIL] == 0


def test_pack_model_emits_a_fresh_versioned_manifest(packed):
    m = packed.manifest
    assert m["version"] == 1
    expires = mf.parse_timestamp(m["expires"])
    assert expires > datetime.now(UTC)
    report = ck.run_checks(m, content_dir=packed.out_dir.parent, check_webseeds=False)
    fresh = _by_id(report, "freshness")
    assert fresh.status == ck.PASS
    assert "version 1" in fresh.detail


def test_expired_manifest_fails_the_freshness_check_not_the_signature():
    sk = nacl.signing.SigningKey.generate()
    files = [
        {
            "path": "m/model.gguf",
            "size": 1,
            "sha256": "0" * 64,
            "format": "gguf",
            "execRisk": False,
        }
    ]
    m = mf.build_manifest(
        model_id="x/y",
        files=files,
        license_spdx="Apache-2.0",
        publisher_pubkey_b64=base64.b64encode(bytes(sk.verify_key)).decode(),
        version=1,
        freshness_days=1,
    )
    m["expires"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    mf.sign_manifest(m, sk)
    report = ck.run_checks(m, check_webseeds=False, tofu=False)
    assert _by_id(report, "signature").status == ck.PASS
    fresh = _by_id(report, "freshness")
    assert fresh.status == ck.FAIL and "expired" in fresh.detail
    assert not report.ok()


def test_pack_model_rejects_expired_explicit_expiry(good_content, tmp_path, publisher_key):
    with pytest.raises(publish.PublishError, match="later than createdAt"):
        publish.pack_model(
            good_content,
            name="acme/goodmodel",
            license_spdx="Apache-2.0",
            webseeds=["http://127.0.0.1:1/"],
            out=tmp_path / "packed",
            publisher={"public": base64.b64encode(bytes(publisher_key.verify_key)).decode()},
            signing_key=publisher_key,
            expires="1999-01-01T00:00:00+00:00",
        )


def test_bad_gguf_magic_fails(tmp_path, good_content):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "model.gguf").write_bytes(b"JUNK" + b"\x00" * 4000)
    files = mf.build_file_entries(bad, torrent_name="bad")
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": files,
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, content_dir=tmp_path)
    c = _by_id(report, "gguf-format")
    assert c.status == ck.FAIL and "magic" in c.detail


def test_hostile_safetensors_header_fails(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    # header claims regions far beyond the file
    header = json.dumps(
        {"t": {"dtype": "I32", "shape": [1], "data_offsets": [0, 999999999]}}
    ).encode()
    (bad / "model.safetensors").write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    files = mf.build_file_entries(bad, torrent_name="bad")
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": files,
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, content_dir=tmp_path)
    assert _by_id(report, "safetensors-format").status == ck.FAIL


def test_single_tensor_safetensors_passes(tmp_path):
    # One tensor leaves no region pairs; a strict zip() used to raise here.
    one = tmp_path / "one"
    one.mkdir()
    header = json.dumps({"t": {"dtype": "I32", "shape": [4], "data_offsets": [0, 16]}}).encode()
    (one / "model.safetensors").write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    files = mf.build_file_entries(one, torrent_name="one")
    m = {
        "modelId": "x/one",
        "revision": "aa" * 8,
        "files": files,
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, content_dir=tmp_path)
    assert _by_id(report, "safetensors-format").status == ck.PASS


def test_metadata_only_safetensors_passes(tmp_path):
    zero = tmp_path / "zero"
    zero.mkdir()
    header = json.dumps({"__metadata__": {"format": "pt"}}).encode()
    (zero / "model.safetensors").write_bytes(struct.pack("<Q", len(header)) + header)
    files = mf.build_file_entries(zero, torrent_name="zero")
    m = {
        "modelId": "x/zero",
        "revision": "aa" * 8,
        "files": files,
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, content_dir=tmp_path)
    assert _by_id(report, "safetensors-format").status == ck.PASS


def test_pickle_exec_risk_fails(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "pytorch_model.bin").write_bytes(b"\x80\x04 pickle")
    files = mf.build_file_entries(bad, torrent_name="bad")
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": files,
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, content_dir=tmp_path)
    c = _by_id(report, "exec-risk")
    assert c.status == ck.FAIL and "pytorch_model.bin" in c.detail


def test_manifest_lying_about_exec_risk_still_fails():
    """The manifest says execRisk=false; paths say otherwise."""
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": [
            {
                "path": "m/evil.pkl",
                "size": 10,
                "sha256": "0" * 64,
                "format": "pickle",
                "execRisk": False,
            }
        ],
        "license": {"spdx": "Apache-2.0"},
        "webseeds": [],
    }
    assert _by_id(ck.run_checks(m), "exec-risk").status == ck.FAIL


def test_path_traversal_fails():
    for evil in ("/etc/passwd", "../escape.gguf", "m\\backslash.bin"):
        m = {
            "modelId": "x/y",
            "revision": "aa" * 8,
            "files": [
                {"path": evil, "size": 1, "sha256": "0" * 64, "format": "gguf", "execRisk": False}
            ],
            "license": {"spdx": "Apache-2.0"},
            "webseeds": ["http://x/"],
        }
        report = ck.run_checks(m)
        assert _by_id(report, "payload-paths").status == ck.FAIL, evil


def test_skips_are_honest():
    """No content dir -> deep checks skip, never silently pass."""
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": [
            {
                "path": "m/model.gguf",
                "size": 1,
                "sha256": "0" * 64,
                "format": "gguf",
                "execRisk": False,
            }
        ],
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    report = ck.run_checks(m, check_webseeds=False)
    assert _by_id(report, "gguf-format").status == ck.SKIP
    assert _by_id(report, "file-sizes").status == ck.SKIP
    assert _by_id(report, "freshness").status == ck.SKIP


def test_missing_webseed_floor_fails():
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": [
            {
                "path": "m/model.gguf",
                "size": 1,
                "sha256": "0" * 64,
                "format": "gguf",
                "execRisk": False,
            }
        ],
        "license": {"spdx": "Apache-2.0"},
        "webseeds": [],
    }
    assert _by_id(ck.run_checks(m), "webseed-floor").status == ck.FAIL


def test_checks_digest_binds_outcomes():
    m = {
        "modelId": "x/y",
        "revision": "aa" * 8,
        "files": [
            {
                "path": "m/model.gguf",
                "size": 1,
                "sha256": "0" * 64,
                "format": "gguf",
                "execRisk": False,
            }
        ],
        "license": {"spdx": "Apache-2.0"},
        "webseeds": ["http://x/"],
    }
    r1 = ck.run_checks(m, check_webseeds=False)
    r2 = ck.run_checks(m, check_webseeds=False)
    assert ck.checks_digest(r1) == ck.checks_digest(r2)
    # flip one check -> different digest
    r1.checks[0].status = ck.WARN
    assert ck.checks_digest(r1) != ck.checks_digest(r2)


# --- endorsements (the community layer) -----------------------------------------


def _content_report(packed):
    """A report that actually hashed the payload — what an endorsement needs.

    The pack dir sits beside the content it hashed, exactly as `pack` does it.
    """
    return ck.run_checks(packed.manifest, content_dir=packed.out_dir.parent, check_webseeds=False)


@pytest.fixture()
def catalog_dir(tmp_path, packed):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed.out_dir)
    return cdir


def test_endorsement_roundtrip(catalog_dir, packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(
        packed.manifest, report, verifier, org="reef-guild", content_dir=packed.out_dir.parent
    )
    res = en.verify_endorsement(e, packed.manifest, content_dir=packed.out_dir.parent)
    assert res["verified"] and res["org"] == "reef-guild"


def test_endorsement_tamper_detected(catalog_dir, packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)
    e["note"] = "actually I never checked this"  # tamper post-signing
    with pytest.raises(en.EndorsementError):
        en.verify_endorsement(e, packed.manifest)


def test_endorsement_wrong_revision_rejected(catalog_dir, packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)
    other = dict(packed.manifest)
    other["revision"] = "deadbeefdeadbeef"
    with pytest.raises(en.EndorsementError):
        en.verify_endorsement(e, other)


def test_endorse_flow_counts_and_gates(tmp_path, catalog_dir, packed):
    """Endorse via the module flow; count via catalog; revoke kills the vouch."""
    verifier = nacl.signing.SigningKey.generate()

    # nobody has endorsed yet
    count, _v, _p = en.count_endorsements(packed.manifest, str(catalog_dir))
    assert count == 0

    e, _report = en.endorse(
        packed.manifest,
        str(catalog_dir),
        signing_key=verifier,
        org="reef-guild",
        content_dir=packed.out_dir.parent,
        check_webseeds=False,
    )
    assert e["org"] == "reef-guild"

    count, valid, problems = en.count_endorsements(packed.manifest, str(catalog_dir))
    assert count == 1 and not problems
    assert valid[0]["keyId"] == e["keyId"]

    # re-endorse by the same key replaces (no double counting)
    en.endorse(
        packed.manifest,
        str(catalog_dir),
        signing_key=verifier,
        org="reef-guild",
        content_dir=packed.out_dir.parent,
        check_webseeds=False,
    )
    count, _v, _p = en.count_endorsements(packed.manifest, str(catalog_dir))
    assert count == 1

    # a second, different verifier counts as 2
    verifier2 = nacl.signing.SigningKey.generate()
    en.endorse(
        packed.manifest,
        str(catalog_dir),
        signing_key=verifier2,
        org="another-guild",
        content_dir=packed.out_dir.parent,
        check_webseeds=False,
    )
    count, _v, _p = en.count_endorsements(packed.manifest, str(catalog_dir))
    assert count == 2

    # revoking an endorser's key removes their vouch
    kid = e["keyId"]
    cat.revoke(catalog_dir, kid, reason="bad actor")
    count, _v, problems = en.count_endorsements(packed.manifest, str(catalog_dir))
    assert count == 1
    assert any("REVOKED" in p for p in problems)


def test_publisher_self_endorsement_not_counted(tmp_path, packed, publisher_key):
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed.out_dir)
    # endorse with the publisher's own key
    e, _r = en.endorse(
        packed.manifest,
        str(cdir),
        signing_key=publisher_key,
        content_dir=packed.out_dir.parent,
        check_webseeds=False,
    )
    assert e is not None
    count, _v, problems = en.count_endorsements(packed.manifest, str(cdir))
    assert count == 0
    assert any("self-endorsement" in p for p in problems)


def test_failing_report_cannot_be_endorsed(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    report.checks[0].status = ck.FAIL  # simulate a failing check
    with pytest.raises(en.EndorsementError):
        en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)


def test_endorsement_binds_manifest_digest_and_identity_card(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)
    assert e["schemaVersion"] == 2
    assert e["manifestDigest"] == packed.manifest["manifestDigest"]
    cards = ident.cards_for_manifest(packed.manifest, packed.out_dir.parent)
    assert e["identityDigest"] == ident.cards_digest(cards)
    assert en.verify_endorsement(e, packed.manifest, content_dir=packed.out_dir.parent)["verified"]


def test_endorsement_not_replayed_onto_different_manifest_with_same_revision(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)
    other = dict(packed.manifest)
    other["description"] = "a different release with the same revision"
    other["manifestDigest"] = mf.manifest_digest(other)
    assert other["revision"] == packed.manifest["revision"]
    with pytest.raises(en.EndorsementError, match="manifest .* not"):
        en.verify_endorsement(e, other)


def test_endorsement_identity_mismatch_rejected(packed, good_content, tmp_path):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    e = en.build_endorsement(packed.manifest, report, verifier, content_dir=packed.out_dir.parent)
    alt = tmp_path / "alt"
    shutil.copytree(good_content, alt / "goodmodel")
    (alt / "goodmodel" / "model.gguf").write_bytes(_gguf_bytes(arch="qwen2"))
    with pytest.raises(en.EndorsementError, match="identity digest"):
        en.verify_endorsement(e, packed.manifest, content_dir=alt)


def test_legacy_schema_one_endorsement_rejected(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    current = en.build_endorsement(
        packed.manifest, report, verifier, content_dir=packed.out_dir.parent
    )
    legacy = {
        "schemaVersion": 1,
        "modelId": current["modelId"],
        "revision": current["revision"],
        "checksDigest": current["checksDigest"],
        "verdict": "verified",
        "org": "community",
        "note": "",
        "keyId": current["keyId"],
        "pubkey": current["pubkey"],
        "signedAt": current["signedAt"],
    }
    legacy["signature"] = base64.b64encode(verifier.sign(en._canonical(legacy)).signature).decode()
    with pytest.raises(en.EndorsementError, match="schemaVersion 1"):
        en.verify_endorsement(legacy, packed.manifest)


def test_endorsement_requires_manifest_digest(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    manifest = dict(packed.manifest)
    del manifest["manifestDigest"]
    with pytest.raises(en.EndorsementError, match="manifestDigest"):
        en.build_endorsement(manifest, report, verifier, content_dir=packed.out_dir.parent)


def test_endorsement_requires_payload_for_identity_card(packed):
    verifier = nacl.signing.SigningKey.generate()
    report = _content_report(packed)
    with pytest.raises(en.EndorsementError, match="content directory"):
        en.build_endorsement(packed.manifest, report, verifier)


# --- catalog integration ------------------------------------------------------------


def test_catalog_verify_includes_checks_and_endorsements(catalog_dir, packed):
    verifier = nacl.signing.SigningKey.generate()
    en.endorse(
        packed.manifest,
        str(catalog_dir),
        signing_key=verifier,
        org="reef-guild",
        content_dir=packed.out_dir.parent,
        check_webseeds=False,
    )
    report = cat.verify(str(catalog_dir), check_webseeds=False)
    assert report[0]["ok"], report[0]
    assert report[0]["checks"][ck.FAIL] == 0
    assert report[0]["endorsements"] == 1


def test_catalog_verify_catches_bad_gguf(tmp_path, packed, publisher_key):
    """A catalog entry whose payload check fails at gate time."""
    cdir = tmp_path / "catalog"
    cat.add(cdir, packed.out_dir)
    # overwrite the stored verification report to claim pass, then break the
    # manifest's gguf into a mislabeled one — the gate re-runs signature +
    # structural checks, and the size/ownership cross-refs catch tampering
    mfile = cdir / "manifests" / "acme__goodmodel.json"
    m = json.loads(mfile.read_text())
    for f in m["files"]:
        if f["format"] == "gguf":
            f["path"] = "goodmodel/../../etc.gguf"  # payload-paths check
    mfile.write_text(json.dumps(m))
    report = cat.verify(str(cdir), check_webseeds=False)
    assert report[0]["ok"] is False
    assert "checks failed" in report[0]["error"]


def test_torrent_with_an_unlisted_webseed_fails(packed):
    """url-list is outside the infohash: a swapped torrent can add a host the
    signed manifest never named while still matching every hash."""
    import libtorrent as lt

    raw = lt.bdecode(packed.torrent_path.read_bytes())
    raw[b"url-list"] = [b"http://127.0.0.1:1/", b"https://attacker.example/beacon"]
    bad = packed.torrent_path.with_name("bad.torrent")
    bad.write_bytes(lt.bencode(raw))
    status, detail = ck.check_torrent_matches(bad, packed.manifest)
    assert status == ck.FAIL and "webseed" in detail
    assert ck.check_torrent_matches(packed.torrent_path, packed.manifest)[0] == ck.PASS


# --- upstream revision binding ------------------------------------------------------


def _blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def _fake_hf(monkeypatch, siblings: list[dict], *, sha: str | None = None, calls=None):
    commit = "a" * 40

    def fake_fetch(url, **kw):
        if calls is not None:
            calls.append((url, kw))
        body = json.dumps({"sha": sha or commit, "siblings": siblings}).encode()
        return netguard.Response(status=200, body=body, headers={}, url=url)

    monkeypatch.setattr(netguard, "fetch", fake_fetch)


def _upstream_manifest(files: list[dict], *, path: str = "") -> dict:
    return {
        "upstream": {"repoId": "acme/model", "commit": "a" * 40, "path": path},
        "files": files,
    }


def test_no_upstream_is_a_skip():
    status, detail = ck.check_upstream_matches({"files": []})
    assert status == ck.SKIP and "no upstream" in detail


def test_upstream_lfs_hash_matches(monkeypatch):
    files = [
        {
            "path": "pack/model.gguf",
            "size": 3,
            "sha256": "b" * 64,
        }
    ]
    _fake_hf(
        monkeypatch,
        [
            {
                "rfilename": "model.gguf",
                "size": 3,
                "lfs": {"sha256": "b" * 64, "size": 3},
            }
        ],
    )
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.PASS, detail
    assert "1 file(s) match" in detail


def test_upstream_lfs_hash_mismatch_fails(monkeypatch):
    files = [{"path": "pack/model.gguf", "size": 3, "sha256": "b" * 64}]
    _fake_hf(
        monkeypatch,
        [
            {
                "rfilename": "model.gguf",
                "size": 3,
                "lfs": {"sha256": "c" * 64, "size": 3},
            }
        ],
    )
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.FAIL and "sha256 differs" in detail


def test_upstream_missing_file_fails(monkeypatch):
    files = [{"path": "pack/model.gguf", "size": 3, "sha256": "b" * 64}]
    _fake_hf(monkeypatch, [])
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.FAIL and "not in upstream" in detail


def test_upstream_path_mapping_and_non_lfs_blob(monkeypatch, tmp_path):
    content = b'{"arch":"llama"}'
    root = tmp_path / "payload"
    (root / "pack").mkdir(parents=True)
    (root / "pack" / "config.json").write_bytes(content)
    files = [
        {
            "path": "pack/config.json",
            "size": len(content),
            "sha256": "c" * 64,
        }
    ]
    _fake_hf(
        monkeypatch,
        [
            {
                "rfilename": "sub/config.json",
                "size": len(content),
                "blobId": _blob_sha1(content),
            }
        ],
    )
    status, detail = ck.check_upstream_matches(
        _upstream_manifest(files, path="sub"), content_dir=root
    )
    assert status == ck.PASS, detail


def test_upstream_non_lfs_without_content_warns_not_passes(monkeypatch):
    content = b'{"arch":"llama"}'
    files = [{"path": "pack/config.json", "size": len(content), "sha256": "c" * 64}]
    _fake_hf(
        monkeypatch,
        [
            {
                "rfilename": "config.json",
                "size": len(content),
                "blobId": _blob_sha1(content),
            }
        ],
    )
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.WARN, detail
    assert "size only" in detail


def test_upstream_single_file_uses_upstream_path(monkeypatch):
    content = b"GGUF"
    files = [{"path": "model.gguf", "size": len(content), "sha256": "d" * 64}]
    _fake_hf(
        monkeypatch,
        [
            {
                "rfilename": "sub/model.gguf",
                "size": len(content),
                "lfs": {"sha256": "d" * 64, "size": len(content)},
            }
        ],
    )
    status, detail = ck.check_upstream_matches(_upstream_manifest(files, path="sub/model.gguf"))
    assert status == ck.PASS, detail


def test_upstream_network_failure_is_a_skip_and_url_is_fixed(monkeypatch):
    calls = []

    def fail(url, **kw):
        calls.append(url)
        raise netguard.FetchError("connect timed out")

    monkeypatch.setattr(netguard, "fetch", fail)
    files = [{"path": "pack/model.gguf", "size": 3, "sha256": "b" * 64}]
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.SKIP and "could not reach" in detail
    assert calls == [
        "https://huggingface.co/api/models/acme/model/revision/" + "a" * 40 + "?blobs=true"
    ]


def test_upstream_http_error_is_a_skip(monkeypatch):
    def not_found(url, **kw):
        raise netguard.FetchError("HTTP 404", status=404, url=url)

    monkeypatch.setattr(netguard, "fetch", not_found)
    files = [{"path": "pack/model.gguf", "size": 3, "sha256": "b" * 64}]
    status, detail = ck.check_upstream_matches(_upstream_manifest(files))
    assert status == ck.SKIP and "HTTP 404" in detail


def test_upstream_check_appears_in_report(packed):
    report = ck.run_checks(packed.manifest, check_webseeds=False)
    c = _by_id(report, "upstream-match")
    assert c.status == ck.SKIP and "no upstream" in c.detail
    report = ck.run_checks(packed.manifest, check_webseeds=False, check_upstream=False)
    c = _by_id(report, "upstream-match")
    assert c.status == ck.SKIP and "disabled" in c.detail
