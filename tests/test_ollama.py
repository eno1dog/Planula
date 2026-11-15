"""Ollama runner tests — everything except the actual `ollama create`
subprocess (that needs a real GGUF + a running Ollama; proven live in the
M1 smoke run instead)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from planula import ollama_runner as orun


def _manifest(files):
    return {"modelId": "Acme/My Model!!", "files": files}


def test_sanitize_name():
    assert orun.sanitize_name("Acme/My Model!!") == "acme/my-model"
    assert orun.sanitize_name("ORG/model.Q8_0") == "org/model.q8_0"
    assert orun.sanitize_name("---") == "planula-model"


def test_gguf_selection_and_naming():
    gguf = {"path": "m/model.gguf", "format": "gguf"}
    other = {"path": "m/config.json", "format": "json"}
    names = orun.model_names(_manifest([gguf, other]))
    assert [n for _, n in names] == ["acme/my-model"]

    # multiple GGUFs (e.g. quants) -> one model per file
    a = {"path": "m/model-q8.gguf", "format": "gguf"}
    b = {"path": "m/model-q4.gguf", "format": "gguf"}
    names = orun.model_names(_manifest([a, b]))
    assert [n for _, n in names] == ["acme/my-model-model-q8", "acme/my-model-model-q4"]


def test_prelink_blob_hardlink(tmp_path):
    src = tmp_path / "model.gguf"
    src.write_bytes(b"\x01" * 4096)
    digest = "ab" * 32
    odir = tmp_path / "ollama"

    blob = orun.prelink_blob(src, digest, odir)
    assert blob == odir / "blobs" / f"sha256-{digest}"
    assert blob.is_file()
    assert blob.stat().st_nlink == 2, "must be a hardlink of the download"
    assert blob.read_bytes() == b"\x01" * 4096

    # idempotent: existing blob is untouched
    blob2 = orun.prelink_blob(src, digest, odir)
    assert blob2 == blob


def test_prelink_blob_copy_fallback(tmp_path, monkeypatch):
    src = tmp_path / "model.gguf"
    src.write_bytes(b"\x02" * 2048)

    def _no_link(*a, **kw):
        raise OSError("cross-device")

    monkeypatch.setattr(os, "link", _no_link)
    odir = tmp_path / "ollama"
    blob = orun.prelink_blob(src, "cd" * 32, odir)
    assert blob.is_file() and blob.read_bytes() == b"\x02" * 2048


def test_install_requires_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(orun.shutil, "which", lambda _: None)
    gguf = {"path": "m/model.gguf", "format": "gguf",
            "sha256": "ef" * 32, "size": 1}
    m = _manifest([gguf])
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "model.gguf").write_bytes(b"x")
    with pytest.raises(orun.OllamaNotInstalled):
        orun.install_to_ollama(m, tmp_path)


def test_no_ggufs_is_noop(tmp_path):
    m = _manifest([{"path": "m/config.json", "format": "json"}])
    assert orun.install_to_ollama(m, tmp_path) == []


def test_modelfile(tmp_path):
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"x")
    mf_path = orun.write_modelfile(gguf, tmp_path / "sub" / "Modelfile")
    assert mf_path.read_text() == f"FROM {gguf.resolve()}\n"
