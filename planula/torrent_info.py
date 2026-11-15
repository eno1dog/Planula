"""Helpers for inspecting content paths without libtorrent."""

from __future__ import annotations

from pathlib import Path


def info_from_path(content: Path) -> tuple[str, int, list[Path]]:
    """Return (torrent_name, total_size, files) for a dir or single file.

    Matches the layout libtorrent produces: a directory's torrent name is
    the directory's own name; a single file's torrent name is the file's
    basename, stored flat in the save path.
    """
    content = Path(content)
    if content.is_file():
        return content.name, content.stat().st_size, [content]
    files = sorted(p for p in content.rglob("*") if p.is_file())
    total = sum(p.stat().st_size for p in files)
    return content.name, total, files
