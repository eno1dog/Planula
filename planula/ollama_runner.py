"""Ollama landing zone: auto-populate torrented models into Ollama, zero-copy.

Ollama content-addresses model blobs by sha256 — the same digest our signed
manifests already carry per file. So an import is:

1. hardlink the downloaded GGUF into ~/.ollama/models/blobs/sha256-<hash>
   (copy fallback cross-device),
2. `ollama create <name>` with a Modelfile pointing at the original file —
   Ollama sees the blob already exists and skips copying
   (probed on ollama 0.40.15: the pre-placed hardlink survives create,
   nlink stays 2 — one download, zero duplicate bytes),
3. seeding keeps serving the original, and `ollama run <name>` just works.

Safetensors-only packs can't go to Ollama (it speaks GGUF); the caller
should say so.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from . import fsutil


class OllamaError(Exception):
    pass


class OllamaNotInstalled(OllamaError):
    pass


def ollama_installed() -> bool:
    return shutil.which("ollama") is not None


def ollama_dir() -> Path:
    """Ollama's model store.

    $OLLAMA_MODELS wins. On Linux the packaged service stores models under
    /usr/share/ollama/.ollama/models, not ~/.ollama/models; writing to the
    user store there would leave `ollama create` looking at a different blob.
    """
    if v := os.environ.get("OLLAMA_MODELS"):
        return Path(v)
    system = Path("/usr/share/ollama/.ollama/models")
    if system.is_dir() and os.access(system, os.W_OK):
        return system
    return Path.home() / ".ollama" / "models"


def sanitize_name(name: str) -> str:
    """Ollama model names: lowercase, [a-z0-9._/-]."""
    name = name.lower()
    name = re.sub(r"[^a-z0-9._/-]+", "-", name)
    name = name.strip("-/.")
    return name or "planula-model"


def gguf_files(manifest: dict) -> list[dict]:
    return [f for f in manifest["files"] if f.get("format") == "gguf"]


def prelink_blob(
    src: Path, sha256_hex: str, base_dir: Path | None = None, *, size: int | None = None
) -> Path:
    """Place (hardlink, copy fallback) the file as an Ollama blob.

    Ollama loads whatever sits at ``blobs/sha256-<digest>``, so an existing
    blob is verified — regular file, expected size, matching digest — instead
    of trusted, and staging never follows a planted symlink or a predictable
    ``.<name>.<pid>.part`` path (see :func:`planula.hf_cache.install_blob`).
    """
    from .hf_cache import install_blob

    digest = str(sha256_hex or "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise OllamaError(f"refusing unsafe blob name: {sha256_hex!r}")
    blob = (base_dir or ollama_dir()) / "blobs" / f"sha256-{digest}"
    install_blob(src, blob, sha256=digest, size=size)
    return blob


def write_modelfile(gguf_path: Path, dest: Path) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(f"FROM {Path(gguf_path).resolve()}\n")
    return dest


def create_model(gguf_path: Path, name: str, timeout: float = 600.0) -> None:
    """`ollama create` for a local GGUF (requires the ollama binary; the
    server is started on demand by the CLI)."""
    if not ollama_installed():
        raise OllamaNotInstalled("ollama binary not found on PATH")
    modelfile = write_modelfile(gguf_path, Path(gguf_path).parent / "Modelfile.planula")
    try:
        proc = subprocess.run(
            ["ollama", "create", name, "-f", str(modelfile)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        try:
            modelfile.unlink()
        except OSError:
            pass
    if proc.returncode != 0:
        raise OllamaError(
            f"ollama create failed (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )


def model_names(manifest: dict) -> list[tuple[dict, str]]:
    """Ollama model name for each GGUF in a pack: the model id for a single
    GGUF; <modelId>-<file-stem> when a pack carries several (e.g. quants)."""
    base = sanitize_name(manifest["modelId"])
    ggufs = gguf_files(manifest)
    if len(ggufs) <= 1:
        return [(f, base) for f in ggufs]
    out = []
    for f in ggufs:
        stem = sanitize_name(Path(f["path"]).stem)
        out.append((f, f"{base}-{stem}"))
    return out


def install_to_ollama(
    manifest: dict,
    content_dir: Path,
    *,
    base_dir: Path | None = None,
) -> list[dict]:
    """Import every GGUF of a verified pack into Ollama, zero-copy.

    content_dir is the download's save path (manifest paths are relative to
    it). Returns [{"name", "blob", "path"}] per created model; raises
    OllamaNotInstalled / OllamaError. No GGUFs -> [] (caller informs).
    """
    if not gguf_files(manifest):
        return []
    if not ollama_installed():
        raise OllamaNotInstalled("ollama binary not found on PATH")
    created = []
    for f, name in model_names(manifest):
        # Same guard as the HF landing zone. Paths are checked in the manifest,
        # but this is the sibling of a path that already refuses `..`/absolute
        # names, and it feeds `ollama create` a Modelfile it will read.
        try:
            src = fsutil.safe_join(content_dir, f["path"])
        except ValueError as e:
            raise OllamaError(f"refusing unsafe path {f['path']!r}: {e}") from e
        if not src.is_file():
            raise OllamaError(f"expected file missing: {src}")
        blob = prelink_blob(src, f["sha256"], base_dir, size=f.get("size"))
        create_model(src, name)
        created.append({"name": name, "blob": str(blob), "path": str(src)})
    return created
