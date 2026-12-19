"""Universal landing zone: install verified downloads into the HF cache
layout and point Ollama / LM Studio / llama.cpp at them.

Reference: docs/reference/05-local-runner-integration.md and
docs/reference/02-trust-and-manifests.md §6.

The HF cache layout:
    models--<org>--<name>/
      blobs/<sha256>                    # hardlinked from the download (zero copy)
      snapshots/<revision>/<relpath>    # symlinks ../../blobs/<sha256>
      refs/main                         # text file containing the revision

Everything here is written from a *manifest*, which is signed but whose
strings are still attacker-chosen on first contact. The revision, repo id and
file paths are therefore validated before any of them becomes a path:
a revision of ``../../../../.ssh`` used to land a symlink in the user's home.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import stat
from pathlib import Path

from . import content as ct
from . import fsutil

REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
REVISION_RE = re.compile(r"^[0-9a-f]{16}$")
# A Hugging Face commit is a full 40-hex git SHA; the local cache slot
# Planula writes is the 16-hex revision above. Do not confuse them.
HF_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BLOB_BUFSIZE = 1 << 20
BLOB_STAGE_ATTEMPTS = 8
# O_NOFOLLOW is POSIX; on platforms without it the O_EXCL create plus the
# post-open fstat/lexists checks still refuse a planted symlink.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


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


def check_revision(revision: object) -> str:
    rev = str(revision or "")
    if not REVISION_RE.match(rev):
        raise ValueError(f"refusing unsafe revision id: {revision!r}")
    return rev


def _sha256_file(path: Path, bufsize: int = BLOB_BUFSIZE) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(bufsize), b""):
            h.update(chunk)
    return h.hexdigest()


def _require_reusable_blob(
    src: Path, blob: Path, *, sha256: str | None = None, size: int | None = None
) -> None:
    """Accept an existing blob only if it is the file it claims to be.

    A blob that is already in the store was written by someone else — another
    install, another user, or an attacker who can write the cache. Reusing it
    on faith means a poisoned or truncated file is handed to HF/Ollama under a
    digest the manifest vouched for, so: refuse symlinks and non-regular files,
    require the expected size, and require the digest to match (skipped only
    when the blob is literally the same inode as ``src``, which is the
    hardlink we made ourselves).
    """
    st = os.lstat(blob)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"refusing symlink at blob path: {blob.name}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular blob: {blob.name}")
    want = size if size is not None else os.stat(src).st_size
    if st.st_size != want:
        raise ValueError(
            f"existing blob {blob.name} is {st.st_size} bytes, expected {want} — not reusing it"
        )
    try:
        if os.path.samefile(src, blob):
            return  # already our hardlink: same inode, same bytes
    except OSError:
        pass
    if _sha256_file(blob) != (sha256 or _sha256_file(src)):
        raise ValueError(f"existing blob {blob.name} is not the content it names — not reusing it")


def _unlink_quiet(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _copy_into_place(src: Path, tmp: Path) -> bool:
    """Copy ``src`` to the staging path with an exclusive, non-following open.

    Returns False when another writer created the staging name first (retry
    with a fresh name); raises on any other error. ``O_EXCL`` means a planted
    file is never written through, and ``O_NOFOLLOW`` means a planted symlink
    is refused instead of being followed out of the store.
    """
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o644)
    except FileExistsError:
        return False
    except OSError as e:
        raise ValueError(f"refusing to stage blob through {tmp.name}: {e}") from e
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, BLOB_BUFSIZE)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        _unlink_quiet(tmp)
        raise
    return True


def install_blob(
    src: Path, blob: Path, *, sha256: str | None = None, size: int | None = None
) -> None:
    """Hardlink (or copy) ``src`` into place as ``blob``, atomically.

    The staging name is random rather than ``.<name>.<pid>.part``: a
    predictable path let another local process pre-create a symlink there,
    which the ``shutil.copy2`` fallback then followed — a write-through to
    anywhere the user can write. Staging is created with
    ``O_CREAT|O_EXCL|O_NOFOLLOW`` and unlinked on every failure path, and the
    final ``os.replace`` renames over whatever is there without following it.

    Shared with :mod:`planula.ollama_runner`: both landing zones key files by
    the manifest's sha256 and both must not trust a blob they did not write.
    """
    blob.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(blob):
        _require_reusable_blob(src, blob, sha256=sha256, size=size)
        return
    last: OSError | None = None
    for _attempt in range(BLOB_STAGE_ATTEMPTS):
        tmp = blob.with_name(f".{blob.name}.{secrets.token_hex(8)}.part")
        try:
            os.link(src, tmp)
        except FileExistsError as e:
            last = e
            continue
        except OSError:
            if not _copy_into_place(src, tmp):
                last = FileExistsError(f"staging name taken: {tmp.name}")
                continue
        try:
            os.replace(tmp, blob)
        except OSError:
            _unlink_quiet(tmp)
            raise
        return
    raise FileExistsError(
        f"could not create a staging file next to {blob.name} "
        f"after {BLOB_STAGE_ATTEMPTS} attempts: {last}"
    )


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
    (cross-device). ``torrent_name`` is kept for callers; the snapshot layout
    comes from the signed manifest so landing matches `hf://` verification.
    """
    if not REPO_ID_RE.match(repo_id) or ".." in repo_id.split("/"):
        raise ValueError(f"refusing unsafe repo id: {repo_id!r}")
    revision = check_revision(manifest.get("revision"))

    # A snapshot is repo-relative. Use the same mapping as `hf://` verification
    # so a pack that came from an upstream subdirectory lands where the signed
    # manifest says it came from (and a later verify maps it back to the same
    # bytes). A collision or malformed layout fails before anything is written.
    try:
        path_map = ct.manifest_repo_paths(manifest, repo_id=repo_id)
    except (ct.ContentError, ValueError) as e:
        raise ValueError(f"cannot map manifest paths to the HF snapshot: {e}") from e

    cache_root = (cache_dir or hf_hub_cache_dir()) / f"models--{repo_id.replace('/', '--')}"
    blobs = cache_root / "blobs"
    snapshots = cache_root / "snapshots"
    snapshot = (snapshots / revision).resolve()
    if not snapshot.is_relative_to(snapshots.resolve()):
        raise ValueError(f"refusing snapshot outside {snapshots}: {revision!r}")
    blobs.mkdir(parents=True, exist_ok=True)
    snapshots.mkdir(parents=True, exist_ok=True)
    snapshot.mkdir(parents=True, exist_ok=True)

    for f in manifest["files"]:
        try:
            src = fsutil.safe_join(content_dir, f["path"])
        except ValueError as e:
            raise ValueError(f"unsafe manifest path {f['path']!r}: {e}") from e
        if not src.is_file():
            raise FileNotFoundError(f"expected downloaded file missing: {src}")
        sha = str(f["sha256"])
        if not SHA256_RE.match(sha):
            raise ValueError(f"refusing unsafe blob name: {sha!r}")
        blob = blobs / sha
        install_blob(src, blob, sha256=sha, size=f.get("size"))
        rel = path_map[f["path"]]
        # Validate the *directory*, then name the leaf. A finished snapshot
        # holds symlinks to `blobs/<sha>`, which resolve outside the snapshot;
        # resolving the leaf would call the second install of a revision an
        # escape. The parent is still confined, and the leaf is created here.
        try:
            parent = fsutil.safe_join(snapshot, str(Path(rel).parent))
        except ValueError as e:
            raise ValueError(f"unsafe snapshot path {rel!r}: {e}") from e
        parent.mkdir(parents=True, exist_ok=True)
        if not fsutil.is_within(snapshot, parent):
            raise ValueError(f"unsafe snapshot path {rel!r}")
        link = parent / Path(rel).name
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            # A previous install on a machine without symlink permission copied
            # the blob here instead of linking it. Accept that only when it is
            # still the same bytes; anything else is not ours to replace.
            if link.is_file() and _sha256_file(link) == sha:
                continue
            raise FileExistsError(f"refusing to replace a non-symlink: {link}")
        try:
            # Relative to the *resolved* cache root: `snapshot` above is resolved,
            # so an unresolved blob path (macOS /tmp -> /private/tmp) produced
            # a symlink with nine ".." segments that pointed back through /.
            link.symlink_to(os.path.relpath(blob.resolve(), link.parent))
        except OSError:
            # Windows without developer mode or SeCreateSymbolicLink cannot make
            # symlinks. huggingface_hub falls back to a copy for the same reason;
            # do it via the blob so the snapshot never sees a partial file.
            try:
                os.link(blob, link)
            except OSError:
                shutil.copyfile(blob, link)
    refs = cache_root / "refs"
    refs.mkdir(exist_ok=True)
    fsutil.atomic_write_text(refs / "main", revision)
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
    return f"lms import {gguf_path} --symbolic-link --user-repo {repo_id}"


def llamacpp_hint(gguf_path: Path) -> str:
    return f"llama-server -m {gguf_path}"


def upstream_of(path: Path | str) -> dict | None:
    """If this path lives in an HF cache snapshot, name the immutable revision.

    The layout is ``models--<org>--<name>/snapshots/<commit>/<relpath>``. A
    branch moves; a commit does not. Recording the commit inside the signed
    manifest turns "the bytes I signed" into "the bytes I signed, at revision X
    of repo Y", which is the one claim a digest cannot make on its own.
    """
    p = Path(path).expanduser().resolve()
    for candidate in [p, *p.parents]:
        if not HF_COMMIT_RE.match(candidate.name):
            continue
        if candidate.parent.name != "snapshots":
            continue
        repo_dir = candidate.parent.parent
        if not repo_dir.name.startswith("models--"):
            continue
        repo_id = repo_dir.name[len("models--") :].replace("--", "/", 1)
        if not REPO_ID_RE.match(repo_id):
            return None
        rel = p.relative_to(candidate)
        return {
            "repoId": repo_id,
            "commit": candidate.name,
            "path": "" if str(rel) == "." else rel.as_posix(),
        }
    return None
