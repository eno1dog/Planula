"""Resolve signed manifest paths to bytes on disk — without trusting the layout.

Manifest paths are written relative to the torrent: a directory pack prefixes
every path with the torrent's top-level name, a single-file pack is flat.
Local downloads, a payload directory passed directly, and a Hugging Face cache
snapshot all spell the same files differently. This module keeps that mapping
in one place and makes every layout run the same fail-closed checks:

- a manifest path may not escape its root (``..``, absolute paths, controls);
- local payloads reject symlinks outright;
- an HF cache snapshot is trusted only for its own layout: a leaf symlink may
  point at a regular file directly under the sibling ``blobs/`` directory.
  Every other symlink — parent components, links outside ``blobs/``, links to
  directories, dangling links — is refused. The digest check still has to
  match the signed bytes; the link policy only decides which bytes may be
  read, never whether they are the right bytes.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import fsutil

_CHUNK = 1 << 20


class ContentError(ValueError):
    """A content layout cannot be constructed safely."""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _checked_parts(rel: str) -> tuple[str, ...]:
    """Validate a manifest or mapped path into non-empty path components."""
    if not isinstance(rel, str):
        raise fsutil.PathEscapeError(f"path is not a string: {rel!r}")
    p = fsutil.check_rel(rel)
    if "\\" in rel:
        raise fsutil.PathEscapeError(f"backslash in path: {rel!r}")
    parts = rel.split("/")
    if not p.parts or any(part in ("", ".", "..") for part in parts):
        raise fsutil.PathEscapeError(f"empty, '.' or '..' segment in path: {rel!r}")
    return tuple(parts)


def is_directory_pack(files: list[dict]) -> bool:
    """True for the torrent-relative form ``<torrent-name>/<relpath>``.

    A directory pack has every path under one shared top-level component. A
    single-file pack is flat and has no wrapper directory.
    """
    paths = [str(f.get("path", "")) for f in files]
    if not paths or any("/" not in p for p in paths):
        return False
    return len({p.split("/", 1)[0] for p in paths}) == 1


def manifest_repo_paths(manifest: dict, *, repo_id: str | None = None) -> dict[str, str]:
    """Map signed manifest paths to repo-relative paths in an HF snapshot.

    ``upstream.path`` is the repo-relative location the packed content came
    from. It is used only when the manifest's claimed upstream repository is
    the same repository the snapshot belongs to; otherwise the mapping falls
    back to stripping the torrent wrapper (the content was packed from the
    repository root). Raises ContentError when the mapping is ambiguous or two
    files collide on one snapshot path.
    """
    files = manifest.get("files") or []
    if not files:
        raise ContentError("manifest has no files to map")
    upstream = manifest.get("upstream")
    base = ""
    if (
        isinstance(upstream, dict)
        and (repo_id is None or upstream.get("repoId") == repo_id)
        and isinstance(upstream.get("path"), str)
    ):
        base = upstream["path"].strip("/")

    paths = [str(f.get("path", "")) for f in files]
    single = len(paths) == 1 and "/" not in paths[0]
    mapping: dict[str, str] = {}
    if single:
        repo_path = base or paths[0]
        mapping[paths[0]] = repo_path
    else:
        if not is_directory_pack(files):
            raise ContentError("directory pack paths do not share one top-level torrent directory")
        for path in paths:
            if "/" not in path:
                raise ContentError(f"directory pack path has no top-level directory: {path!r}")
            rel = path.split("/", 1)[1]
            mapping[path] = f"{base}/{rel}" if base else rel

    seen: set[str] = set()
    for path, repo_path in mapping.items():
        try:
            _checked_parts(repo_path)
        except ValueError as e:
            raise ContentError(f"unsafe snapshot path for {path!r}: {e}") from e
        if repo_path in seen:
            raise ContentError(f"two manifest files map to the same snapshot path {repo_path!r}")
        seen.add(repo_path)
    return mapping


@dataclass(frozen=True)
class ContentLayout:
    """How signed manifest paths resolve to bytes on disk.

    Three modes:
    - ``local``: manifest paths join directly under ``root`` (download dir,
      packed payload next to the pack). Symlinks are rejected.
    - ``mapped``: same strict local policy, but each manifest path maps to a
      path relative to ``root`` (for example, a payload directory passed
      directly instead of its parent).
    - ``hf``: a Hugging Face cache snapshot. Manifest paths map to repo-relative
      snapshot paths. A leaf symlink directly to a regular file in the sibling
      ``blobs/`` directory is the standard cache representation and is allowed.
    """

    root: Path
    mode: str = "local"
    path_map: Mapping[str, str] | None = None
    blobs_dir: Path | None = None
    whole_root_tree: bool = False

    @classmethod
    def local(cls, root: Path | str) -> ContentLayout:
        return cls(root=Path(root).expanduser().resolve(), mode="local")

    @classmethod
    def mapped(
        cls,
        root: Path | str,
        path_map: Mapping[str, str],
        *,
        whole_root_tree: bool = False,
    ) -> ContentLayout:
        return cls(
            root=Path(root).expanduser().resolve(),
            mode="mapped",
            path_map=dict(path_map),
            whole_root_tree=whole_root_tree,
        )

    @classmethod
    def hf(
        cls,
        snapshot: Path | str,
        cache_root: Path | str,
        path_map: Mapping[str, str],
    ) -> ContentLayout:
        cache_root_path = Path(cache_root).expanduser().resolve()
        raw_snapshot = Path(snapshot)
        if raw_snapshot.is_symlink():
            raise ContentError(f"refusing symlinked snapshot directory: {raw_snapshot}")
        root = raw_snapshot.expanduser().resolve()
        snapshots = (cache_root_path / "snapshots").resolve()
        if not root.is_relative_to(snapshots) or root == snapshots:
            raise ContentError(f"snapshot {root} is outside {snapshots}")
        blobs = cache_root_path / "blobs"
        if blobs.is_symlink():
            raise ContentError(f"refusing symlinked blobs directory: {blobs}")
        if blobs.exists() and not blobs.is_dir():
            raise ContentError(f"blobs path is not a directory: {blobs}")
        return cls(
            root=root,
            mode="hf",
            path_map=dict(path_map),
            blobs_dir=blobs.resolve(),
        )

    # --- path resolution ---------------------------------------------------

    def _mapped(self, rel: str) -> str:
        if self.path_map is not None:
            try:
                return self.path_map[rel]
            except KeyError as e:
                raise ContentError(f"manifest path {rel!r} is not mapped in this layout") from e
        return rel

    def raw_path_for(self, rel: str) -> Path:
        """Lexical path of the payload entry, without following symlinks."""
        return self.root.joinpath(*_checked_parts(self._mapped(rel)))

    def _raw(self, rel: str) -> Path:
        return self.raw_path_for(rel)

    def path_for(self, rel: str) -> Path:
        """Resolve one manifest path to the file that holds its bytes."""
        if self.mode == "hf":
            return self._hf_path(rel)
        return fsutil.safe_join(self.root, self._mapped(rel))

    def _hf_path(self, rel: str) -> Path:
        mapped = self._mapped(rel)
        try:
            parts = _checked_parts(mapped)
        except ValueError as e:
            raise fsutil.PathEscapeError(f"{rel}: unsafe snapshot path ({e})") from e
        cur = self.root
        for i, part in enumerate(parts[:-1]):
            cur = cur / part
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                return cur.joinpath(*parts[i + 1 :])
            except OSError as e:
                raise fsutil.PathEscapeError(f"{rel}: cannot read parent path ({e})") from e
            if stat.S_ISLNK(st.st_mode):
                raise fsutil.PathEscapeError(f"{rel}: symlink in parent path")
            if not stat.S_ISDIR(st.st_mode):
                return cur.joinpath(*parts[i + 1 :])
            if not fsutil.is_within(self.root, cur):
                raise fsutil.PathEscapeError(f"{rel}: path resolves outside the snapshot")
        leaf = cur / parts[-1]
        if not os.path.lexists(leaf):
            return leaf
        try:
            st = os.lstat(leaf)
        except OSError as e:
            raise fsutil.PathEscapeError(f"{rel}: cannot read payload path ({e})") from e
        if stat.S_ISLNK(st.st_mode):
            try:
                resolved = leaf.resolve(strict=True)
            except (OSError, RuntimeError) as e:
                raise fsutil.PathEscapeError(f"{rel}: dangling or unreadable symlink ({e})") from e
            if self.blobs_dir is None or resolved.parent != self.blobs_dir:
                raise fsutil.PathEscapeError(
                    f"{rel}: symlink points outside the cache blobs directory"
                )
            try:
                target_st = os.lstat(resolved)
            except OSError as e:
                raise fsutil.PathEscapeError(f"{rel}: blob cannot be read ({e})") from e
            if not stat.S_ISREG(target_st.st_mode):
                raise fsutil.PathEscapeError(f"{rel}: symlink does not point to a regular blob")
            return resolved
        return leaf

    def symlink_problem(self, rel: str) -> str | None:
        """Return why a payload entry's symlink policy is violated, or None."""
        if self.mode == "hf":
            try:
                self._hf_path(rel)
            except (ValueError, fsutil.PathEscapeError) as e:
                return str(e)
            return None
        try:
            raw = self._raw(rel)
            if raw.is_symlink():
                return f"{rel}: is a symlink"
        except (ValueError, fsutil.PathEscapeError):
            return None
        except OSError:
            return None
        return None

    # --- verification ------------------------------------------------------

    def verify_files(self, manifest: dict, *, allow_extra: bool = False) -> list[str]:
        """Re-hash every manifest file under this layout and fail on extras.

        Mirrors ``manifest.verify_directory``: escaping paths, symlinks under
        the layout's policy, missing files, size/digest drift and unlisted
        files inside the signed tree are all mismatches.
        """
        files = manifest.get("files") or []
        mismatches: list[str] = []
        listed: set[Path] = set()
        for f in files:
            rel = str(f.get("path", ""))
            try:
                p = self.path_for(rel)
            except (ValueError, fsutil.PathEscapeError) as e:
                mismatches.append(f"{rel}: unsafe path ({e})")
                continue
            if self.mode != "hf":
                try:
                    if self._raw(rel).is_symlink():
                        mismatches.append(f"{rel}: is a symlink")
                        continue
                except (ValueError, fsutil.PathEscapeError) as e:
                    mismatches.append(f"{rel}: unsafe path ({e})")
                    continue
                except OSError:
                    pass
            try:
                is_file = p.is_file()
            except OSError as e:
                mismatches.append(f"{rel}: unreadable ({e})")
                continue
            if not is_file:
                mismatches.append(f"{rel}: missing")
                continue
            resolved = p.resolve()
            listed.add(resolved)
            try:
                if p.stat().st_size != f["size"]:
                    mismatches.append(f"{rel}: size mismatch")
                    continue
                if _sha256_file(p) != f["sha256"]:
                    mismatches.append(f"{rel}: sha256 mismatch")
            except OSError as e:
                mismatches.append(f"{rel}: unreadable ({e})")

        if not allow_extra:
            mismatches.extend(self._extra_files(files, listed))
        return mismatches

    def _tree_roots(self, files: list[dict]) -> list[str]:
        if self.mode == "local":
            tops = {
                Path(str(f.get("path", ""))).parts[0]
                for f in files
                if Path(str(f.get("path", ""))).parts
            }
            return sorted(tops)
        if self.mode == "mapped":
            if self.whole_root_tree:
                return [""]
            tops = {
                Path(self._mapped(str(f.get("path", "")))).parts[0]
                for f in files
                if Path(self._mapped(str(f.get("path", "")))).parts
            }
            return sorted(tops)
        # hf snapshot: map to repo-relative paths and find the signed tree.
        mapped_paths = [self._mapped(str(f.get("path", ""))) for f in files]
        single = len(files) == 1 and "/" not in str(files[0].get("path", ""))
        if single:
            return [mapped_paths[0]]
        parents = [Path(p).parent.parts for p in mapped_paths]
        if not parents:
            return [""]
        common = list(parents[0])
        for parts in parents[1:]:
            i = 0
            while i < len(common) and i < len(parts) and common[i] == parts[i]:
                i += 1
            common = common[:i]
        return ["/".join(common)]

    def _extra_files(self, files: list[dict], listed: set[Path]) -> list[str]:
        mismatches: list[str] = []
        if self.mode == "hf":
            expected_raw = {Path(self._mapped(str(f.get("path", "")))) for f in files}
            blobs = self.blobs_dir
            for tree in self._tree_roots(files):
                try:
                    start = (
                        self.root
                        if tree == ""
                        else self.root.joinpath(*fsutil.check_rel(tree).parts)
                    )
                    start = self._scope_without_symlink(start, tree)
                except (ValueError, fsutil.PathEscapeError) as e:
                    mismatches.append(f"{tree}: unsafe path ({e})")
                    continue
                if start is None:
                    continue
                if start.is_symlink():
                    entries = [start]
                    unreadable = []
                elif start.is_dir():
                    entries, unreadable = _walk_nofollow(start)
                elif start.exists():
                    entries = [start]
                    unreadable = []
                else:
                    continue
                for err in unreadable:
                    mismatches.append(f"{err.relative_to(self.root).as_posix()}: unreadable")
                for p in entries:
                    raw_rel = Path(p.relative_to(self.root))
                    shown = raw_rel.as_posix()
                    if p.is_symlink():
                        try:
                            resolved = p.resolve(strict=True)
                            valid = (
                                blobs is not None
                                and resolved.parent == blobs
                                and resolved.is_file()
                                and resolved in listed
                                and raw_rel in expected_raw
                            )
                        except (OSError, RuntimeError):
                            valid = False
                        if not valid:
                            mismatches.append(f"{shown}: is a symlink")
                    elif p.is_dir():
                        continue
                    else:
                        try:
                            resolved = p.resolve()
                        except OSError:
                            mismatches.append(f"{shown}: unreadable")
                            continue
                        if resolved not in listed or raw_rel not in expected_raw:
                            mismatches.append(f"{shown}: not in manifest")
            return mismatches

        for top in self._tree_roots(files):
            try:
                raw = self.root if top == "" else self.root.joinpath(*fsutil.check_rel(top).parts)
            except (ValueError, fsutil.PathEscapeError):
                continue
            if raw.is_symlink():
                mismatches.append(f"{top}: is a symlink")
                continue
            try:
                root = self.root if top == "" else fsutil.safe_join(self.root, top)
            except (ValueError, fsutil.PathEscapeError):
                continue
            if not root.exists():
                continue
            if root.is_file():
                walk = [root]
                unreadable = []
            else:
                walk, unreadable = _walk_nofollow(root)
            for err in unreadable:
                mismatches.append(f"{err.relative_to(self.root).as_posix()}: unreadable")
            for p in walk:
                shown = p.relative_to(self.root).as_posix()
                if p.is_symlink():
                    mismatches.append(f"{shown}: is a symlink")
                elif p.is_dir():
                    continue
                elif p.resolve() not in listed:
                    mismatches.append(f"{shown}: not in manifest")
        return mismatches

    def _scope_without_symlink(self, start: Path, tree: str) -> Path | None:
        """Reject a symlink anywhere in a scope path; return None when absent."""
        if tree == "":
            if self.root.is_symlink():
                return None
            return self.root if self.root.exists() else None
        cur = self.root
        for part in fsutil.check_rel(tree).parts:
            cur = cur / part
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                return None
            except OSError as e:
                raise fsutil.PathEscapeError(f"cannot read path: {e}") from e
            if stat.S_ISLNK(st.st_mode):
                # Return the link itself so the caller reports it as a symlink.
                return cur
            if not stat.S_ISDIR(st.st_mode):
                return cur
        return cur


def _walk_nofollow(start: Path) -> tuple[list[Path], list[Path]]:
    """Non-directory entries under start (no symlink following), and unreadable dirs."""
    out: list[Path] = []
    unreadable: list[Path] = []
    stack = [start]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            unreadable.append(d)
            continue
        for entry in entries:
            p = Path(entry.path)
            try:
                is_link = entry.is_symlink()
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                out.append(p)
                continue
            if is_link or not is_dir:
                out.append(p)
            else:
                stack.append(p)
    return sorted(out), sorted(unreadable)


def local_layout_for_manifest(root: Path | str, manifest: dict) -> ContentLayout:
    """Pick direct vs payload-directory layout for a local manifest.

    A manifest built from a directory pack spells paths ``<torrent>/<rel>``.
    The caller may point at the root that contains ``<torrent>/`` (a download
    directory, say) or at the payload directory itself. Prefer whichever
    layout contains more manifest entries; when neither is complete, direct
    wins so the report says which signed files are missing rather than
    silently remapping. Symlinks count as present here so they are rejected
    by the layout's symlink policy instead of being mistaken for missing.
    """
    root = Path(root).expanduser()
    if not root.is_dir():
        raise ContentError(f"content path is not a directory: {root}")
    files = manifest.get("files") or []
    if not files or not is_directory_pack(files):
        return ContentLayout.local(root)
    direct = 0
    stripped_map: dict[str, str] = {}
    stripped = 0
    for f in files:
        rel = str(f.get("path", ""))
        mapped = rel.split("/", 1)[1]
        stripped_map[rel] = mapped
        try:
            if os.path.lexists(root / rel):
                direct += 1
            if os.path.lexists(root / mapped):
                stripped += 1
        except OSError:
            pass
    if stripped > direct:
        return ContentLayout.mapped(root, stripped_map, whole_root_tree=True)
    return ContentLayout.local(root)
