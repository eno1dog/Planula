"""Universal landing zone: install verified downloads into the HF cache
layout and point Ollama / LM Studio / llama.cpp at them.

Reference: docs/reference/05-local-runner-integration.md and
docs/reference/02-trust-and-manifests.md §6.

The HF cache layout:
    models--<org>--<name>/
      blobs/<sha256>                    # hardlinked from the download (zero copy)
      snapshots/<revision>/<relpath>    # symlinks ../../blobs/<sha256>
      refs/main                         # text file containing the revision
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .manifest import sha256_file


def hf_hub_cache_dir() -> Path:
    if v := os.environ.get("HF_HUB_CACHE"):
        return Path(v)
    if v := os.environ.get("HF_HOME"):
        return Path(v) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def snapshot_relpath(torrent_file_path: str, torrent_name: str) -> str:
    """Manifest paths are torrent-relative ('<name>/x/y'); snapshot paths are
    repo-relative ('x/y'). Single-file torrents have no prefix to strip."""
    p = Path(torrent_file_path)
    if len(p.parts) > 1 and p.parts[0] == torrent_name:
        return str(Path(*p.parts[1:]))
    return str(p)


def install_to_hf_cache(
    repo_id: str,
    manifest: dict,
    content_dir: Path,
    torrent_name: str,
    *,
    cache_dir: Path | None = None,
) -> Path:
    """Hardlink verified files into the HF cache; returns the snapshot dir.

    content_dir is the directory containing the torrent's downloaded layout
    (i.e. save_path). Fails softly to copy when hardlinks are impossible
    (cross-device).
    """
    cache_root = (cache_dir or hf_hub_cache_dir()) / f"models--{repo_id.replace('/', '--')}"
    blobs = cache_root / "blobs"
    snapshot = cache_root / "snapshots" / manifest["revision"]
    blobs.mkdir(parents=True, exist_ok=True)
    snapshot.mkdir(parents=True, exist_ok=True)

    for f in manifest["files"]:
        src = Path(content_dir) / f["path"]
        if not src.is_file():
            raise FileNotFoundError(f"expected downloaded file missing: {src}")
        blob = blobs / f["sha256"]
        if not blob.exists():
            try:
                os.link(src, blob)
            except OSError:  # cross-device or unsupported → copy
                shutil.copy2(src, blob)
        rel = snapshot_relpath(f["path"], torrent_name)
        link = snapshot / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(os.path.relpath(blob, link.parent))
    (cache_root / "refs").mkdir(exist_ok=True)
    (cache_root / "refs" / "main").write_text(manifest["revision"])
    return snapshot


def find_in_snapshot(snapshot: Path, *suffixes: str) -> list[Path]:
    """Files in a snapshot with the given suffixes (e.g. '.gguf')."""
    return sorted(p for p in snapshot.rglob("*") if p.is_file() and p.suffix in suffixes)


def write_modelfile(gguf_path: Path, dest: Path, *, name: str | None = None) -> Path:
    """Write an Ollama Modelfile for a downloaded GGUF (doc 05 §1)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(f"FROM {gguf_path.resolve()}\n")
    return dest


def lmstudio_import_hint(gguf_path: Path, repo_id: str) -> str:
    return (
        f"lms import {gguf_path} --symbolic-link --user-repo {repo_id}"
    )


def llamacpp_hint(gguf_path: Path) -> str:
    return f"llama-server -m {gguf_path}"
