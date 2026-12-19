"""The standalone verifier: what it checks, and what it says it could not check."""

from __future__ import annotations

import json
from pathlib import Path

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


# --- local directories and HF cache snapshots ---------------------------------


def _gguf_payload() -> bytes:
    import struct

    head = b"GGUF" + struct.pack("<I", 2) + struct.pack("<QQ", 0, 0)
    return head + b"\x00" * 64


def _signed_manifest(
    content_dir,
    *,
    model_id: str = "acme/standalone",
    torrent_name: str = "payload",
    upstream: dict | None = None,
):
    import base64

    key = nacl.signing.SigningKey.generate()
    files = mf.build_file_entries(content_dir, torrent_name=torrent_name)
    m = mf.build_manifest(
        model_id=model_id,
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:" + "a" * 40,
        org=model_id.split("/", 1)[0],
        publisher_pubkey_b64=base64.b64encode(bytes(key.verify_key)).decode(),
        upstream=upstream,
    )
    mf.sign_manifest(m, key)
    return m, files


def _write_manifest(path, manifest) -> None:
    path.write_text(json.dumps(manifest))


def _check(report: dict, check_id: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == check_id)


@pytest.fixture()
def local_manifest(tmp_path):
    content = tmp_path / "payload"
    content.mkdir()
    (content / "config.json").write_text('{"architectures": ["LlamaForCausalLM"]}')
    (content / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(content, torrent_name="payload")
    mpath = tmp_path / "manifest.json"
    _write_manifest(mpath, m)
    return m, mpath, content


def test_local_directory_direct_layout_with_manifest(local_manifest, tmp_path, capsys):
    m, mpath, content = local_manifest
    download = tmp_path / "downloads"
    download.mkdir()
    content.rename(download / "payload")  # manifests spell paths "payload/..."
    code = vf.main(
        [
            str(download),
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
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    assert _check(report, "gguf-format")["status"] == vf.ck.PASS
    assert _check(report, "file-sizes")["status"] == vf.ck.PASS
    assert _check(report, "torrent-match")["status"] == vf.ck.SKIP


def test_local_payload_directory_accepts_stripped_top_level(local_manifest, tmp_path, capsys):
    _m, mpath, content = local_manifest
    # Point at the payload directory itself: manifest paths "payload/x" map to "x".
    code = vf.main(
        [
            str(content),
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
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    assert _check(report, "gguf-format")["status"] == vf.ck.PASS


def test_local_payload_directory_still_checks_tamper_extra_and_missing(
    local_manifest, tmp_path, capsys
):
    m, mpath, content = local_manifest
    original = (content / "config.json").read_text()
    (content / "config.json").write_text('{"architectures": ["MistralForCausalLM"]}')
    code = vf.main(
        [
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL

    # restore, then add an unlisted file inside the payload tree
    (content / "config.json").write_text(original)
    (content / "extra.bin").write_bytes(b"not signed")
    code = vf.main(
        [
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert "not in manifest" in _check(report, "payload-digest")["detail"]

    # extra gone, model file missing
    (content / "extra.bin").unlink()
    (content / "model.gguf").unlink()
    code = vf.main(
        [
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert "missing" in _check(report, "payload-digest")["detail"]


def test_local_payload_directory_rejects_a_symlink_to_an_outside_copy(
    local_manifest, tmp_path, capsys
):
    _m, mpath, content = local_manifest
    outside = tmp_path / "outside.gguf"
    outside.write_bytes((content / "model.gguf").read_bytes())
    (content / "model.gguf").unlink()
    (content / "model.gguf").symlink_to(outside)
    code = vf.main(
        [
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-paths")["status"] == vf.ck.FAIL
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL


def test_local_flat_single_file_pack(tmp_path, capsys):
    content = tmp_path / "model.gguf"
    content.write_bytes(_gguf_payload())
    m, _files = _signed_manifest(content, model_id="acme/single", torrent_name="model.gguf")
    mpath = tmp_path / "manifest.json"
    _write_manifest(mpath, m)
    code = vf.main(
        [
            str(tmp_path),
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
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    # tampering the flat file is caught too
    content.write_bytes(b"tampered")
    code = vf.main(
        [
            str(tmp_path),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL


def test_local_directory_with_a_sibling_manifest_in_download_root(tmp_path, capsys):
    """A manifest copied next to the download dir must not skip the digest."""
    content = tmp_path / "root"
    payload = content / "payload"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text("{}")
    (payload / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(payload, torrent_name="payload")
    _write_manifest(content / "manifest.json", m)
    code = vf.main(
        [
            str(content),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0, report
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS


def test_local_explicit_manifest_with_a_stray_manifest_never_skips_missing_files(tmp_path, capsys):
    """An explicit --manifest names a content root; absent payload is FAIL, not SKIP."""
    content = tmp_path / "root"
    content.mkdir()
    payload = content / "payload"
    payload.mkdir()
    (payload / "config.json").write_text("{}")
    (payload / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(payload, torrent_name="payload")
    mpath = tmp_path / "signed-manifest.json"
    _write_manifest(mpath, m)
    # Unrelated manifest.json in the target directory used to select the
    # "pack only" path and let every content check skip.
    _write_manifest(content / "manifest.json", {"not": "the signed manifest"})
    (payload / "model.gguf").unlink()
    code = vf.main(
        [
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL
    assert "missing" in _check(report, "payload-digest")["detail"]


def test_hf_rejects_symlinked_ref_file(tmp_path, capsys):
    m, mpath, _content, cache, model_dir, _snap = _hf_fixture(tmp_path)
    ref = model_dir / "refs" / "main"
    other = model_dir / "other-ref"
    other.write_text(m["revision"])
    ref.unlink()
    ref.symlink_to(other.name)
    with pytest.raises(vf.VerifyError, match="symlinked HF cache ref"):
        vf.resolve_hf_target("hf://acme/hfmodel@main", manifest_path=mpath, cache_dir=cache)


def _make_hf_cache(tmp_path, manifest, content_dir, repo, slot, *, cache_dir=None, ref_text=None):
    import os

    from planula import content as ct

    cache = cache_dir or (tmp_path / "hfhub")
    model_dir = cache / f"models--{repo.replace('/', '--')}"
    blobs = model_dir / "blobs"
    snap = model_dir / "snapshots" / slot
    blobs.mkdir(parents=True)
    snap.mkdir(parents=True)
    mapping = ct.manifest_repo_paths(manifest, repo_id=repo)
    single = content_dir.is_file()
    for f in manifest["files"]:
        src = content_dir if single else content_dir.joinpath(*Path(f["path"]).parts[1:])
        blob = blobs / f["sha256"]
        if not blob.exists():
            blob.write_bytes(src.read_bytes())
        link = snap / mapping[f["path"]]
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(os.path.relpath(blob, link.parent))
    (model_dir / "refs").mkdir(exist_ok=True)
    (model_dir / "refs" / "main").write_text(ref_text if ref_text is not None else slot)
    return cache, model_dir, snap


def _hf_fixture(tmp_path, *, repo="acme/hfmodel", slot=None, cache_dir=None):
    content = tmp_path / "src" / "hfmodel"
    content.mkdir(parents=True)
    (content / "config.json").write_text('{"architectures": ["LlamaForCausalLM"]}')
    (content / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(content, model_id=repo, torrent_name="hfmodel")
    mpath = tmp_path / "hf-manifest.json"
    _write_manifest(mpath, m)
    if slot is None:
        slot = m["revision"]
    cache, model_dir, snap = _make_hf_cache(tmp_path, m, content, repo, slot, cache_dir=cache_dir)
    return m, mpath, content, cache, model_dir, snap


def test_hf_target_verifies_snapshot_symlinks_to_blobs(tmp_path, monkeypatch, capsys):
    m, mpath, _content, cache, _model_dir, snap = _hf_fixture(tmp_path)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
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
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    assert _check(report, "torrent-match")["status"] == vf.ck.SKIP
    assert _check(report, "payload-paths")["status"] == vf.ck.PASS
    assert _check(report, "gguf-format")["status"] == vf.ck.PASS
    assert snap.is_dir()


def test_hf_branch_ref_and_40_hex_commit(tmp_path, monkeypatch, capsys):
    commit = "a" * 40
    _m, mpath, _content, cache, _model_dir, _snap = _hf_fixture(
        tmp_path, slot=commit, cache_dir=tmp_path / "hub"
    )
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    for target in ("hf://acme/hfmodel@" + commit, "hf://acme/hfmodel@main"):
        code = vf.main(
            [
                target,
                "--manifest",
                str(mpath),
                "--no-webseed-check",
                "--no-upstream-check",
                "--no-pin",
                "--json",
            ]
        )
        report = json.loads(capsys.readouterr().out)
        assert code == 0, (target, report)
        assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    assert cache.is_dir()


def test_hf_snapshot_verifies_against_manifest_upstream_path(tmp_path, monkeypatch, capsys):
    repo = "acme/hfmodel"
    upstream = {"repoId": repo, "commit": "b" * 40, "path": "quant"}
    content = tmp_path / "src" / "nested"
    content.mkdir(parents=True)
    (content / "config.json").write_text("{}")
    (content / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(content, model_id=repo, torrent_name="nested", upstream=upstream)
    mpath = tmp_path / "nested-manifest.json"
    _write_manifest(mpath, m)
    cache, _model_dir, snap = _make_hf_cache(tmp_path, m, content, repo, m["revision"])
    # _make_hf_cache maps through manifest_repo_paths (quant/...).
    assert (snap / "quant" / "model.gguf").is_symlink()
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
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
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS


def test_hf_rejects_symlink_outside_blobs_even_with_matching_bytes(tmp_path, monkeypatch, capsys):
    m, mpath, _content, cache, _model_dir, snap = _hf_fixture(tmp_path)
    link = snap / "model.gguf"
    outside = tmp_path / "outside-blob"
    outside.write_bytes(link.read_bytes())
    link.unlink()
    link.symlink_to(outside)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-paths")["status"] == vf.ck.FAIL
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL
    assert "blobs" in _check(report, "payload-paths")["detail"]


def test_hf_rejects_dangling_symlink(tmp_path, monkeypatch, capsys):
    m, mpath, _content, cache, _model_dir, snap = _hf_fixture(tmp_path)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    link = snap / "config.json"
    link.unlink()
    link.symlink_to("../../blobs/" + "f" * 64)  # dangling
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-paths")["status"] == vf.ck.FAIL
    assert "dangling" in _check(report, "payload-paths")["detail"]
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL


def test_hf_rejects_parent_directory_symlink_in_manifest_path(tmp_path, monkeypatch, capsys):
    repo = "acme/hfmodel"
    content = tmp_path / "src" / "nested"
    content.mkdir(parents=True)
    sub = content / "sub"
    sub.mkdir()
    (sub / "config.json").write_text("{}")
    (sub / "model.gguf").write_bytes(_gguf_payload())
    m, _files = _signed_manifest(content, model_id=repo, torrent_name="nested")
    mpath = tmp_path / "nested-manifest.json"
    _write_manifest(mpath, m)
    cache, _model_dir, snap = _make_hf_cache(tmp_path, m, content, repo, m["revision"])
    # Replace the snapshot's "sub" directory with a symlink to a copy of it.
    real_dir = snap / "real-sub"
    (snap / "sub").rename(real_dir)
    (snap / "sub").symlink_to(real_dir.name, target_is_directory=True)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-paths")["status"] == vf.ck.FAIL
    assert "parent" in _check(report, "payload-paths")["detail"]
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL


def test_hf_rejects_tampered_blob_and_missing_manifest(tmp_path, monkeypatch, capsys):
    m, mpath, _content, cache, _model_dir, snap = _hf_fixture(tmp_path)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    (snap / "model.gguf").resolve().write_bytes(b"tampered")
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert _check(report, "payload-digest")["status"] == vf.ck.FAIL

    # No manifest and no catalog: a clear error, exit 2.
    code = vf.main(
        [
            "hf://acme/hfmodel@" + m["revision"],
            "--no-webseed-check",
            "--no-pin",
        ]
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "no manifest" in err and "--manifest" in err


def test_hf_manifest_from_local_catalog(tmp_path, monkeypatch, capsys):
    from planula import catalog as cat

    repo = "acme/hfmodel"
    m, _mpath, _content, cache, _model_dir, _snap = _hf_fixture(tmp_path)
    cdir = tmp_path / "catalog"
    cat.init(cdir)
    packdir = tmp_path / "pack"
    packdir.mkdir()
    _write_manifest(packdir / "manifest.json", m)
    cat.add(cdir, packdir)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    code = vf.main(
        [
            f"hf://{repo}@{m['revision']}",
            "--catalog",
            str(cdir),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0, report
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS


def test_hf_target_parsing_and_cache_failures(tmp_path, monkeypatch, capsys):
    assert vf.parse_hf_target("hf://acme/hfmodel@main") == ("acme/hfmodel", "main", "ref")
    assert vf.parse_hf_target("hf://acme/hfmodel@" + "0" * 40) == (
        "acme/hfmodel",
        "0" * 40,
        "slot",
    )
    assert vf.parse_hf_target("hf://acme/hfmodel@0123456789abcdef") == (
        "acme/hfmodel",
        "0123456789abcdef",
        "slot",
    )
    for bad in (
        "hf://acme/hfmodel",
        "hf://acme/hfmodel@",
        "hf://../evil@main",
        "hf://acme/hfmodel@../main",
        "hf://acme/hfmodel@a/b",
        "hf://acme/hfmodel@.hidden",
    ):
        with pytest.raises(vf.VerifyError):
            vf.parse_hf_target(bad)

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "empty-hub"))
    with pytest.raises(vf.VerifyError, match="no Hugging Face cache entry"):
        vf.resolve_hf_target(
            "hf://acme/hfmodel@0123456789abcdef", manifest_path=None, catalog_source=None
        )

    # A cache ref that names an unsafe revision is refused.
    m, mpath, _content, cache, _model_dir, _snap = _hf_fixture(
        tmp_path, cache_dir=tmp_path / "hub-bad-ref"
    )
    (cache / "models--acme--hfmodel" / "refs" / "main").write_text("../../../../etc/passwd")
    with pytest.raises(vf.VerifyError, match="unsafe revision"):
        vf.resolve_hf_target("hf://acme/hfmodel@main", manifest_path=mpath, cache_dir=cache)

    # A symlinked snapshot directory is refused.
    cache2, model_dir2, snap2 = _make_hf_cache(
        tmp_path,
        m,
        _content,
        "acme/hfmodel",
        "0123456789abcdef",
        cache_dir=tmp_path / "hub-symlink-snap",
    )
    real_snap = model_dir2 / "snapshots" / "real-snap"
    snap2.rename(real_snap)
    snap2.symlink_to(real_snap.name, target_is_directory=True)
    with pytest.raises(vf.VerifyError, match="symlinked snapshot"):
        vf.resolve_hf_target(
            "hf://acme/hfmodel@0123456789abcdef", manifest_path=mpath, cache_dir=cache2
        )

    # A 16-hex slot must match the manifest revision.
    cache3 = tmp_path / "hub-mismatch"
    (cache3 / "models--acme--hfmodel" / "snapshots" / "ffffffffffffffff").mkdir(parents=True)
    with pytest.raises(vf.VerifyError, match="does not match manifest revision"):
        vf.resolve_hf_target(
            "hf://acme/hfmodel@ffffffffffffffff", manifest_path=mpath, cache_dir=cache3
        )

    # A missing target is exit 2 with a clear message.
    code = vf.main([str(tmp_path / "missing"), "--no-pin"])
    assert code == 2
    assert "no such path" in capsys.readouterr().err


def test_cli_verify_accepts_local_and_hf_targets(tmp_path, monkeypatch):
    from planula.cli import app
    from typer.testing import CliRunner

    m, mpath, content, cache, _model_dir, snap = _hf_fixture(tmp_path)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    runner = CliRunner()
    common = ["--no-webseed-check", "--no-upstream-check", "--no-pin"]
    res = runner.invoke(app, ["verify", str(content), "--manifest", str(mpath), *common])
    assert res.exit_code == 0, res.output
    assert "passed" in res.output and "0 failed" in res.output

    res = runner.invoke(
        app,
        [
            "verify",
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            *common,
        ],
    )
    assert res.exit_code == 0, res.output
    assert "snapshot" in res.output

    (snap / "model.gguf").resolve().write_bytes(b"tampered")
    res = runner.invoke(
        app,
        [
            "verify",
            "hf://acme/hfmodel@" + m["revision"],
            "--manifest",
            str(mpath),
            *common,
        ],
    )
    assert res.exit_code == 1, res.output


def test_standalone_module_never_imports_libtorrent(local_manifest, tmp_path):
    """python -m planula.verify must not touch libtorrent at import or runtime."""
    import os
    import subprocess
    import sys

    _m, mpath, content = local_manifest
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    (blocker / "sitecustomize.py").write_text(
        "import sys\n"
        "class _NoLibtorrent:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'libtorrent' or fullname.startswith('libtorrent.'):\n"
        "            raise ImportError('libtorrent must not be imported by planula.verify')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _NoLibtorrent())\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(blocker) + os.pathsep + env.get("PYTHONPATH", "")
    env["PLANULA_HOME"] = str(tmp_path / "home")
    env["HF_HUB_CACHE"] = str(tmp_path / "hub")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "planula.verify",
            str(content),
            "--manifest",
            str(mpath),
            "--no-webseed-check",
            "--no-upstream-check",
            "--no-pin",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).resolve().parent.parent,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert _check(report, "payload-digest")["status"] == vf.ck.PASS
    assert _check(report, "torrent-match")["status"] == vf.ck.SKIP


def test_verify_smoke_script_passes():
    import subprocess
    import sys

    root = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "scripts/verify_smoke.py", "--module"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "verify smoke passed" in proc.stdout
