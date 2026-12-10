"""Tests for keys + manifest signing/verification (the trust root)."""

from __future__ import annotations

import json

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
    m["publisher"]["org"] = "acme"
    mf.sign_manifest(m, signing_key)
    mf.verify_manifest(m, tofu=True, tofu_store=store)  # first use pins
    assert keys.get_pinned("acme", store) == pub

    # a different publisher claiming the same org must fail loudly
    impostor = nacl.signing.SigningKey.generate()
    impostor_pub = _b64(bytes(impostor.verify_key))
    m2 = _manifest(files, impostor_pub)
    m2["publisher"]["org"] = "acme"
    mf.sign_manifest(m2, impostor)
    with pytest.raises(keys.KeyMismatchError):
        mf.verify_manifest(m2, tofu=True, tofu_store=store)

    # deliberate rotation path
    mf.verify_manifest(m2, tofu=True, tofu_store=store, accept_new_key=True)
    assert keys.get_pinned("acme", store) == impostor_pub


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
