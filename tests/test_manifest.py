"""Tests for keys + manifest signing/verification (the trust root)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import nacl.signing
import pytest
from planula import keys
from planula import manifest as mf


@pytest.fixture()
def signing_key():
    return nacl.signing.SigningKey.generate()


@pytest.fixture()
def files():
    return [
        {
            "path": "mymodel/config.json",
            "size": 100,
            "sha256": "a" * 64,
            "format": "json",
            "execRisk": False,
        },
        {
            "path": "mymodel/model.gguf",
            "size": 500,
            "sha256": "b" * 64,
            "format": "gguf",
            "execRisk": False,
        },
    ]


def _manifest(files, pubkey=None):
    return mf.build_manifest(
        model_id="test/model",
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:x",
        publisher_pubkey_b64=pubkey,
    )


def test_sign_verify_roundtrip(signing_key, files, tmp_path):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    res = mf.verify_manifest(m, tofu=False)
    assert res["verified"] is True


def test_tampered_file_fails(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    m["files"][0]["sha256"] = "c" * 64  # swap a hash after signing
    with pytest.raises(mf.VerificationError):
        mf.verify_manifest(m, tofu=False)


def test_tampered_magnet_fails(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    m["magnet"] = "magnet:?xt=urn:btih:swapped"  # swapped swarm
    with pytest.raises(mf.VerificationError):
        mf.verify_manifest(m, tofu=False)


def test_tofu_pin_and_mismatch(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    mf.verify_manifest(m, tofu=True, tofu_store=store)  # first use pins
    assert keys.get_pinned("test", store) == pub

    # a different publisher claiming the same org must fail loudly
    impostor = nacl.signing.SigningKey.generate()
    impostor_pub = _b64(bytes(impostor.verify_key))
    m2 = _manifest(files, impostor_pub)
    mf.sign_manifest(m2, impostor)
    with pytest.raises(keys.KeyMismatchError):
        mf.verify_manifest(m2, tofu=True, tofu_store=store)

    # deliberate rotation path
    mf.verify_manifest(m2, tofu=True, tofu_store=store, accept_new_key=True)
    assert keys.get_pinned("test", store) == impostor_pub


def test_sums_text_sorted(files):
    text = mf.sums_text(files)
    lines = text.strip().split("\n")
    assert lines == sorted(lines)
    assert all("  " in ln for ln in lines)  # sha256sum double-space convention


def test_revision_is_content_addressed(files):
    assert mf.revision_for(files) == mf.revision_for(list(reversed(files)))
    files2 = [dict(files[0]), dict(files[1])]
    files2[1]["sha256"] = "d" * 64
    assert mf.revision_for(files2) != mf.revision_for(files)


def test_license_gate(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    with pytest.raises(mf.ManifestError):
        _manifest(files, pub) and mf.build_manifest(
            model_id="x/y", files=files, license_spdx="Proprietary"
        )
    with pytest.raises(mf.ManifestError):
        mf.build_manifest(model_id="x/y", files=files, license_spdx="Llama-Community-License")


def test_exec_risk_classification():
    fmt, risk = mf.classify_file("model.ckpt")
    assert risk is True
    fmt, risk = mf.classify_file("model.gguf")
    assert (fmt, risk) == ("gguf", False)
    fmt, risk = mf.classify_file("model.safetensors")
    assert (fmt, risk) == ("safetensors", False)


def test_canonical_determinism(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m1 = _manifest(files, pub)
    m2 = json.loads(json.dumps(m1))  # round-trip through plain JSON
    assert mf._canonical_bytes(m1) == mf._canonical_bytes(m2)


def _b64(raw: bytes) -> str:
    import base64

    return base64.b64encode(raw).decode()


# --- fail-closed shape, revision injectivity, directory verification ----------


def test_revision_cannot_be_forged_with_a_newline_path(signing_key):
    """A path containing a newline used to hash to another file list's revision."""
    good = [
        {"path": "m/x", "size": 1, "sha256": "a" * 64, "format": "text", "execRisk": False},
        {"path": "m/y", "size": 1, "sha256": "b" * 64, "format": "text", "execRisk": False},
    ]
    forged = [
        {
            "path": "m/x\n" + "b" * 64 + "  m/y",
            "size": 1,
            "sha256": "a" * 64,
            "format": "text",
            "execRisk": False,
        }
    ]
    # The collision itself is real for the raw line format — that is why the
    # loader refuses the path instead of trusting the digest alone.
    assert mf.revision_for(good) == mf.revision_for(forged)
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(forged, pub)
    mf.sign_manifest(m, signing_key)
    with pytest.raises(mf.VerificationError, match="control character"):
        mf.verify_manifest(m, tofu=False)


@pytest.mark.parametrize(
    "path",
    ["../escape", "/etc/passwd", "m/../../x", "C:/Windows/x.gguf", "m/\x7fname", " m/x"],
)
def test_check_shape_rejects_unsafe_payload_paths(signing_key, path):
    for bad in (path,):
        assert mf.check_rel_path(bad) is not None


def test_check_shape_rejects_a_model_id_that_is_not_org_name(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    m["modelId"] = "..\\..\\evil/x"
    with pytest.raises(mf.VerificationError, match="org/name"):
        mf.verify_manifest(m, tofu=False)


def test_verify_directory_rejects_escape_and_extras(tmp_path, signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)

    outside = tmp_path / "secret.txt"
    outside.write_text("not part of the model")
    root = tmp_path / "dl"
    root.mkdir()
    m2 = json.loads(json.dumps(m))
    m2["files"] = [
        {
            "path": "../secret.txt",
            "size": outside.stat().st_size,
            "sha256": mf.sha256_file(outside),
            "format": "text",
            "execRisk": False,
        }
    ]
    problems = mf.verify_directory(root, m2)
    assert any("unsafe path" in p for p in problems)

    (root / "mymodel").mkdir()
    for entry in m["files"]:
        p = root / entry["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00" * entry["size"])
        entry_sha = mf.sha256_file(p)
        entry["sha256"] = entry_sha
    mf.sign_manifest(m, signing_key)
    assert mf.verify_directory(root, m) == []
    (root / "mymodel" / "EXTRA.py").write_text("smuggled")
    assert any("not in manifest" in p for p in mf.verify_directory(root, m))


def test_verify_directory_rejects_a_symlinked_payload(tmp_path, signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    root = tmp_path / "dl"
    (root / "mymodel").mkdir(parents=True)
    for entry in m["files"]:
        p = root / entry["path"]
        p.write_bytes(b"\x00" * entry["size"])
        entry["sha256"] = mf.sha256_file(p)
    mf.sign_manifest(m, signing_key)
    target = tmp_path / "elsewhere"
    target.write_bytes((root / m["files"][0]["path"]).read_bytes())
    (root / m["files"][0]["path"]).unlink()
    (root / m["files"][0]["path"]).symlink_to(target)
    assert any("symlink" in p for p in mf.verify_directory(root, m))


def test_load_manifest_rejects_duplicate_keys(tmp_path):
    p = tmp_path / "manifest.json"
    p.write_text('{"schemaVersion": 1, "schemaVersion": 2}')
    with pytest.raises(mf.ManifestError, match="duplicate"):
        mf.load_manifest(p)


def test_duplicate_payload_paths_are_rejected(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest([files[0], dict(files[0])], pub)
    mf.sign_manifest(m, signing_key)
    with pytest.raises(mf.VerificationError, match="repeats"):
        mf.verify_manifest(m, tofu=False)


def test_publisher_org_must_be_a_name(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    for org in (None, "", "   "):
        m = _manifest(files, pub)
        m["publisher"]["org"] = org
        mf.sign_manifest(m, signing_key)
        with pytest.raises(mf.VerificationError, match="publisher.org"):
            mf.verify_manifest(m, tofu=False)


def test_a_self_inconsistent_manifest_pins_nothing(signing_key, files, tmp_path):
    """The key used to be pinned before the revision was checked, so a
    manifest that failed its own consistency check still poisoned the store."""
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    m["revision"] = "0" * 16
    mf.sign_manifest(m, signing_key)
    store = tmp_path / "pins.json"
    with pytest.raises(mf.VerificationError, match="revision mismatch"):
        mf.verify_manifest(m, tofu_store=store)
    assert not store.exists()


def test_a_publisher_may_not_sign_another_orgs_namespace(signing_key, files):
    """On first contact the unsigned index picks the model. This is what stops
    it from also picking whose name the bytes are installed under."""
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    m["publisher"]["org"] = "qwen"
    mf.sign_manifest(m, signing_key)
    with pytest.raises(mf.VerificationError, match="does not match the org"):
        mf.verify_manifest(m, tofu=False)


def test_the_same_input_packs_to_the_same_signed_bytes(files, monkeypatch):
    """SOURCE_DATE_EPOCH is what makes independent packing an argument."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1765000000")
    sk = nacl.signing.SigningKey.generate()
    pub = _b64(bytes(sk.verify_key))
    a = _manifest(files, pub)
    mf.sign_manifest(a, sk)
    b = _manifest(files, pub)
    mf.sign_manifest(b, sk)
    assert a == b
    assert a["createdAt"].startswith("2025-12-06T05:46:40")
    # and without it, the clock is still the clock
    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    c = _manifest(files, pub)
    assert c["manifestDigest"] != a["manifestDigest"]


def test_manifest_digest_covers_every_signed_field(files):
    m = _manifest(files, _b64(bytes(nacl.signing.SigningKey.generate().verify_key)))
    baseline = m["manifestDigest"]
    assert len(baseline) == 64
    m2 = dict(m)
    m2["description"] = "a word"
    assert mf.manifest_digest(m2) != baseline


def test_a_signed_manifest_with_a_wrong_digest_is_refused(signing_key, files):
    """A signature over a body that contradicts its own digest is still wrong.

    This is the shape of a publisher-side bug, or of a key holder signing
    whatever bytes someone handed them. It has to be produced by hand, because
    `sign_manifest` stamps the digest itself.
    """
    import base64

    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    m["manifestDigest"] = "0" * 64
    canonical = mf._canonical_bytes(m)
    sums = mf.sums_text(m["files"]).encode()
    m["signatures"] = {
        "manifest": base64.b64encode(signing_key.sign(canonical).signature).decode(),
        "sums": base64.b64encode(signing_key.sign(sums).signature).decode(),
    }
    with pytest.raises(mf.VerificationError, match="manifest digest mismatch"):
        mf.verify_manifest(m, tofu=False)


def test_a_manifest_from_before_the_digest_still_verifies(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    del m["manifestDigest"]
    mf.sign_manifest(m, signing_key)
    assert mf.verify_manifest(m, tofu=False)["verified"] is True


def test_the_safety_number_is_readable_and_stable():
    sk = nacl.signing.SigningKey.generate()
    pub = _b64(bytes(sk.verify_key))
    n = keys.safety_number(pub)
    groups = n.split(" ")
    assert len(groups) == 6
    assert all(len(g) == 4 and g.isdigit() for g in groups)
    assert keys.safety_number(pub) == n  # stable for the same key
    other = _b64(bytes(nacl.signing.SigningKey.generate().verify_key))
    assert keys.safety_number(other) != n


def test_a_pin_records_when_it_was_made(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    pub = _b64(bytes(signing_key.verify_key))
    m = _manifest(files, pub)
    mf.sign_manifest(m, signing_key)
    mf.verify_manifest(m, tofu=True, tofu_store=store)
    entry = keys.load_pins(store)["test"]
    assert entry["keyId"] == keys.key_id(pub)
    assert entry["pinnedAt"].endswith("+00:00")


def test_upstream_is_validated_when_present(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    good = {"repoId": "acme/model", "commit": "a" * 40, "path": "sub"}
    m = mf.build_manifest(
        model_id="test/model",
        files=files,
        license_spdx="Apache-2.0",
        publisher_pubkey_b64=pub,
        upstream=good,
    )
    mf.sign_manifest(m, signing_key)
    mf.check_shape(m)
    for bad in (
        {"repoId": "acme/model", "commit": "A" * 40},
        {"repoId": "acme/model", "commit": "a" * 39},
        {"repoId": "not a repo", "commit": "a" * 40},
        {"repoId": "acme/model", "commit": "a" * 40, "path": "../escape"},
    ):
        m = mf.build_manifest(
            model_id="test/model",
            files=files,
            license_spdx="Apache-2.0",
            publisher_pubkey_b64=pub,
            upstream=bad,
        )
        mf.sign_manifest(m, signing_key)
        with pytest.raises(mf.VerificationError):
            mf.check_shape(m)


# --- signed freshness and rollback protection ----------------------------------


def _versioned(
    files,
    signing_key,
    *,
    version=1,
    expires=None,
    freshness_days=30,
    description="",
    model_id="test/model",
):
    pub = _b64(bytes(signing_key.verify_key))
    m = mf.build_manifest(
        model_id=model_id,
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:x",
        publisher_pubkey_b64=pub,
        description=description,
        version=version,
        expires=expires,
        freshness_days=None if expires is not None else freshness_days,
    )
    mf.sign_manifest(m, signing_key)
    return m


def test_versioned_manifest_roundtrips_and_is_reproducible(files, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "4102444800")  # 2100-01-01T00:00:00Z
    sk = nacl.signing.SigningKey.generate()
    a = _versioned(files, sk, version=3)
    b = _versioned(files, sk, version=3)
    assert a == b
    assert a["version"] == 3
    assert a["expires"].startswith("2100-01-31T00:00:00")
    assert mf.verify_manifest(a, tofu=False)["version"] == 3


def test_freshness_fields_must_appear_together_and_be_well_typed(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    base = _manifest(files, pub)
    assert "version" not in base and "expires" not in base

    bad_shapes = [
        {"expires": "2030-01-01T00:00:00+00:00"},
        {"version": 1},
        {"version": 0, "expires": "2030-01-01T00:00:00+00:00"},
        {"version": True, "expires": "2030-01-01T00:00:00+00:00"},
        {"version": "1", "expires": "2030-01-01T00:00:00+00:00"},
        {"version": 1, "expires": "2030-01-01T00:00:00"},
        {"version": 1, "expires": "not-a-timestamp"},
    ]
    for change in bad_shapes:
        m = json.loads(json.dumps(base))
        m.update(change)
        with pytest.raises(mf.VerificationError):
            mf.check_shape(m)


def test_build_manifest_rejects_expiry_before_creation(signing_key, files):
    pub = _b64(bytes(signing_key.verify_key))
    with pytest.raises(mf.ManifestError, match="later than createdAt"):
        mf.build_manifest(
            model_id="test/model",
            files=files,
            license_spdx="Apache-2.0",
            publisher_pubkey_b64=pub,
            version=1,
            expires="1999-01-01T00:00:00+00:00",
        )


def test_expired_manifest_is_refused_before_pinning(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    m = _versioned(files, signing_key, version=1)
    m["expires"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    mf.sign_manifest(m, signing_key)
    with pytest.raises(mf.FreshnessError, match="expired"):
        mf.verify_manifest(m, tofu=True, tofu_store=store)
    assert not store.exists()


def test_rollback_is_refused_against_the_pinned_high_water_mark(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    older = _versioned(files, signing_key, version=1)
    newer = _versioned(files, signing_key, version=2, description="newer")
    mf.verify_manifest(newer, tofu=True, tofu_store=store)
    with pytest.raises(mf.FreshnessError, match="rollback refused"):
        mf.verify_manifest(older, tofu=True, tofu_store=store)
    # The refused manifest did not lower the mark.
    entry = keys.load_pins(store)["test"]
    assert entry["versions"]["test/model"]["version"] == 2
    assert mf.verify_manifest(newer, tofu=True, tofu_store=store)["verified"] is True


def test_same_version_with_different_manifest_is_refused(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    first = _versioned(files, signing_key, version=1, description="first")
    swapped = _versioned(files, signing_key, version=1, description="swapped")
    assert first["manifestDigest"] != swapped["manifestDigest"]
    mf.verify_manifest(first, tofu=True, tofu_store=store)
    with pytest.raises(mf.FreshnessError, match="substitution refused"):
        mf.verify_manifest(swapped, tofu=True, tofu_store=store)
    assert mf.verify_manifest(first, tofu=True, tofu_store=store)["verified"] is True


def test_unversioned_manifest_cannot_bypass_a_versioned_pin(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    versioned = _versioned(files, signing_key, version=2)
    mf.verify_manifest(versioned, tofu=True, tofu_store=store)
    legacy = _manifest(files, _b64(bytes(signing_key.verify_key)))
    mf.sign_manifest(legacy, signing_key)
    with pytest.raises(mf.FreshnessError, match="carries no version/expires"):
        mf.verify_manifest(legacy, tofu=True, tofu_store=store)


def test_legacy_manifest_still_verifies_before_any_freshness_version(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    legacy = _manifest(files, _b64(bytes(signing_key.verify_key)))
    mf.sign_manifest(legacy, signing_key)
    assert mf.verify_manifest(legacy, tofu=True, tofu_store=store)["verified"] is True
    assert "versions" not in keys.load_pins(store)["test"]


def test_high_water_mark_is_per_model(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    model_a_v5 = _versioned(files, signing_key, version=5, model_id="test/model")
    mf.verify_manifest(model_a_v5, tofu=True, tofu_store=store)
    # A different model id under the same publisher starts its own sequence.
    model_b_v1 = _versioned(files, signing_key, version=1, model_id="test/other")
    assert mf.verify_manifest(model_b_v1, tofu=True, tofu_store=store)["verified"] is True
    versions = keys.load_pins(store)["test"]["versions"]
    assert versions["test/model"]["version"] == 5
    assert versions["test/other"]["version"] == 1


def test_malformed_version_history_fails_closed(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    m = _versioned(files, signing_key, version=2)
    mf.verify_manifest(m, tofu=True, tofu_store=store)
    data = json.loads(store.read_text())
    data["test"]["versions"]["test/model"]["version"] = "2"
    store.write_text(json.dumps(data))
    with pytest.raises(mf.FreshnessError, match="malformed version"):
        mf.verify_manifest(m, tofu=True, tofu_store=store)


def test_rotation_resets_the_version_history(signing_key, files, tmp_path):
    store = tmp_path / "known_publishers.json"
    old_v5 = _versioned(files, signing_key, version=5)
    mf.verify_manifest(old_v5, tofu=True, tofu_store=store)

    rotated = nacl.signing.SigningKey.generate()
    new_v1 = _versioned(files, rotated, version=1)
    res = mf.verify_manifest(new_v1, tofu=True, tofu_store=store, accept_new_key=True)
    assert res["tofu"] == "rotated"
    entry = keys.load_pins(store)["test"]
    assert entry["pubkey"] == _b64(bytes(rotated.verify_key))
    assert entry["versions"]["test/model"]["version"] == 1


def test_upstream_is_detected_inside_a_hf_snapshot(tmp_path):
    from planula import hf_cache

    commit = "b" * 40
    snap = tmp_path / "models--acme--seven" / "snapshots" / commit / "sub"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    found = hf_cache.upstream_of(snap)
    assert found == {"repoId": "acme/seven", "commit": commit, "path": "sub"}
    assert hf_cache.upstream_of(tmp_path) is None
