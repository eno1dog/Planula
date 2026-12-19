"""The standalone verifier: what it checks, and what it says it could not check."""

from __future__ import annotations

import json

import nacl.signing
import pytest
from planula import manifest as mf
from planula import verify as vf


@pytest.fixture()
def pack(tmp_path):
    import base64

    content = tmp_path / "payload"
    content.mkdir()
    (content / "config.json").write_text('{"architectures": ["LlamaForCausalLM"]}')
    (content / "model.gguf").write_bytes(
        b"GGUF" + (2).to_bytes(4, "little") + (0).to_bytes(8, "little") * 2 + b"\x00" * 64
    )
    key = nacl.signing.SigningKey.generate()
    files = mf.build_file_entries(content, torrent_name="payload")
    m = mf.build_manifest(
        model_id="acme/standalone",
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:" + "a" * 40,
        org="acme",
        publisher_pubkey_b64=base64.b64encode(bytes(key.verify_key)).decode(),
    )
    mf.sign_manifest(m, key)
    out = tmp_path / "acme__standalone.planula"
    out.mkdir()
    (out / "manifest.json").write_text(json.dumps(m))
    return out, content


def test_a_good_pack_exits_zero(pack, capsys):
    out, content = pack
    # manifest paths are torrent-relative ("payload/config.json"), so the
    # content root is the directory that *contains* the payload
    code = vf.main([str(out), "--content", str(content.parent), "--no-webseed-check", "--no-pin"])
    text = capsys.readouterr().out
    assert code == 0, text
    assert "no manifest" not in text
    assert "manifestDigest" in text


def test_a_tampered_payload_exits_one(pack, capsys):
    out, content = pack
    (content / "config.json").write_text('{"architectures": ["MistralForCausalLM"]}')
    code = vf.main([str(out), "--content", str(content.parent), "--no-webseed-check", "--no-pin"])
    text = capsys.readouterr().out
    assert code == 1
    assert "FAIL" in text


def test_upstream_check_is_reported_and_can_be_skipped(pack, capsys):
    out, content = pack
    code = vf.main(
        [
            str(out),
            "--content",
            str(content.parent),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
        ]
    )
    text = capsys.readouterr().out
    assert code == 0, text
    assert "upstream check disabled" in text


def test_without_libtorrent_it_says_the_torrent_check_did_not_run(pack, capsys, monkeypatch):
    out, content = pack
    (out / "payload.torrent").write_bytes(b"d4:infod4:name7:payloadee")
    monkeypatch.setattr(vf.importlib.util, "find_spec", lambda name: None)
    code = vf.main([str(out), "--content", str(content.parent), "--no-webseed-check", "--no-pin"])
    text = capsys.readouterr().out
    assert code == 0, text
    assert "torrent-match did not run" in text
    assert "skip" in text
