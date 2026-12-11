"""Landing-zone tests: HF cache install, Ollama Modelfile, where-paths."""

from __future__ import annotations

from planula import hf_cache
from planula import manifest as mf


def test_install_to_hf_cache(tmp_path):
    # downloaded torrent layout: save_path/<name>/<files>
    content = tmp_path / "mymodel"
    content.mkdir()
    (content / "config.json").write_text("{}")
    (content / "model.gguf").write_bytes(b"\x01" * 4096)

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
    assert gguf.read_bytes() == b"\x01" * 4096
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
