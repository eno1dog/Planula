"""Landing-zone tests: HF cache install, Ollama Modelfile, where-paths."""

from __future__ import annotations

import base64
import json
import struct

import nacl.signing
from planula import hf_cache
from planula import manifest as mf
from planula import verify as vf


def test_install_to_hf_cache(tmp_path):
    # downloaded torrent layout: save_path/<name>/<files>
    content = tmp_path / "mymodel"
    content.mkdir()
    (content / "config.json").write_text("{}")
    gguf_payload = _gguf_payload()
    (content / "model.gguf").write_bytes(gguf_payload)

    files = mf.build_file_entries(content, torrent_name="mymodel")
    m = {
        "modelId": "acme/mymodel",
        "revision": mf.revision_for(files),
        "files": files,
    }
    cache = tmp_path / "hub"
    snapshot = hf_cache.install_to_hf_cache(
        "acme/mymodel", m, content.parent, "mymodel", cache_dir=cache
    )

    root = cache / "models--acme--mymodel"
    # blobs named by sha256 (hardlinks, zero copy)
    for f in files:
        blob = root / "blobs" / f["sha256"]
        assert blob.is_file()
        assert blob.stat().st_nlink >= 2, "blob should be a hardlink of the download"
    # snapshot symlinks resolve and content matches
    cfg = snapshot / "config.json"
    assert cfg.is_symlink() and cfg.read_text() == "{}"
    gguf = snapshot / "model.gguf"
    assert gguf.read_bytes() == gguf_payload
    # refs/main points at the revision
    assert (root / "refs" / "main").read_text() == m["revision"]
    # blob link is relative (relocatable cache)
    import os

    assert not os.path.isabs(os.readlink(snapshot / "config.json"))


def test_snapshot_relpath():
    # The result is joined onto a directory, so it carries the native
    # separator; manifest paths are always forward-slashed.
    from pathlib import Path

    assert hf_cache.snapshot_relpath("mymodel/a/b.gguf", "mymodel") == str(Path("a/b.gguf"))
    assert hf_cache.snapshot_relpath("single.gguf", "single.gguf") == "single.gguf"
    assert hf_cache.snapshot_relpath("x/a.gguf", "other") == str(Path("x/a.gguf"))


def test_modelfile(tmp_path):
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"x")
    mf_path = hf_cache.write_modelfile(gguf, tmp_path / "Modelfile")
    assert mf_path.read_text().startswith(f"FROM {gguf.resolve()}")


def _gguf_payload() -> bytes:
    head = b"GGUF" + struct.pack("<I", 2) + struct.pack("<QQ", 0, 0)
    return head + b"\x00" * 8


def _signed_manifest(content_dir, repo_id: str, torrent_name: str, *, upstream=None):
    key = nacl.signing.SigningKey.generate()
    files = mf.build_file_entries(content_dir, torrent_name=torrent_name)
    manifest = mf.build_manifest(
        model_id=repo_id,
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:" + "a" * 40,
        org=repo_id.split("/", 1)[0],
        publisher_pubkey_b64=base64.b64encode(bytes(key.verify_key)).decode(),
        upstream=upstream,
    )
    mf.sign_manifest(manifest, key)
    return manifest


def _report_check(report: dict, check_id: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == check_id)


def test_install_to_hf_cache_is_verifiable_end_to_end(tmp_path, monkeypatch, capsys):
    """The bytes `get --runner hf` lands verify through hf:// without changes."""
    downloads = tmp_path / "downloads"
    payload = downloads / "mymodel"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text("{}")
    (payload / "model.gguf").write_bytes(_gguf_payload())

    repo = "acme/mymodel"
    manifest = _signed_manifest(payload, repo, "mymodel")
    mpath = tmp_path / "manifest.json"
    mpath.write_text(json.dumps(manifest))
    cache = tmp_path / "hfhub"
    snapshot = hf_cache.install_to_hf_cache(repo, manifest, downloads, "mymodel", cache_dir=cache)
    assert (snapshot / "config.json").is_symlink()
    assert (snapshot / "model.gguf").read_bytes() == (payload / "model.gguf").read_bytes()
    model_dir = cache / "models--acme--mymodel"
    assert (model_dir / "refs" / "main").read_text() == manifest["revision"]
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))

    common = [
        "--manifest",
        str(mpath),
        "--no-webseed-check",
        "--no-upstream-check",
        "--no-pin",
        "--json",
    ]
    for target in (
        "hf://acme/mymodel@" + manifest["revision"],
        "hf://acme/mymodel@main",
    ):
        code = vf.main([target, *common])
        report = json.loads(capsys.readouterr().out)
        assert code == 0, (target, report)
        assert _report_check(report, "payload-digest")["status"] == vf.ck.PASS
        assert _report_check(report, "payload-paths")["status"] == vf.ck.PASS
        assert _report_check(report, "signature")["status"] == vf.ck.PASS
        assert _report_check(report, "torrent-match")["status"] == vf.ck.SKIP

    # Tampering the landed blob must still fail through the same target.
    sha = manifest["files"][1]["sha256"]
    (model_dir / "blobs" / sha).write_bytes(b"tampered")
    code = vf.main(["hf://acme/mymodel@" + manifest["revision"], *common])
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _report_check(report, "payload-digest")["status"] == vf.ck.FAIL


def test_install_to_hf_cache_uses_signed_upstream_path(tmp_path, monkeypatch, capsys):
    """A pack from an upstream subdirectory lands at that repo-relative path."""
    repo = "acme/nested"
    downloads = tmp_path / "downloads"
    payload = downloads / "nested"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text("{}")
    (payload / "model.gguf").write_bytes(_gguf_payload())
    upstream = {"repoId": repo, "commit": "b" * 40, "path": "quant"}
    manifest = _signed_manifest(payload, repo, "nested", upstream=upstream)
    mpath = tmp_path / "nested-manifest.json"
    mpath.write_text(json.dumps(manifest))
    cache = tmp_path / "hfhub"
    snapshot = hf_cache.install_to_hf_cache(repo, manifest, downloads, "nested", cache_dir=cache)
    assert (snapshot / "quant" / "config.json").is_symlink()
    assert (snapshot / "quant" / "model.gguf").is_symlink()
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))

    code = vf.main(
        [
            "hf://acme/nested@" + manifest["revision"],
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0, report
    assert _report_check(report, "payload-digest")["status"] == vf.ck.PASS
