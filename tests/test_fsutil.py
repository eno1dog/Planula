"""Tests for the two primitives every other security check leans on."""

from __future__ import annotations

import stat
import sys

import pytest
from planula import fsutil

# Windows has no POSIX mode bits: chmod only toggles the read-only attribute and
# stat() reports 0o666 for every file. Access there is decided by NTFS ACLs
# inherited from the profile directory, so these two assertions can only hold
# on a POSIX filesystem.
posix_modes = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows has no POSIX mode bits; NTFS ACLs decide access",
)


@posix_modes
def test_atomic_write_is_0644_by_default(tmp_path):
    """Catalog files, manifests and torrents are meant to be served or committed."""
    p = fsutil.atomic_write_text(tmp_path / "index.json", "{}")
    assert stat.S_IMODE(p.stat().st_mode) == 0o644


@posix_modes
def test_atomic_write_honours_an_explicit_private_mode(tmp_path):
    p = fsutil.atomic_write_text(tmp_path / "token", "secret", mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_atomic_write_leaves_no_temp_file(tmp_path):
    fsutil.atomic_write_bytes(tmp_path / "x", b"data")
    litter = [p.name for p in tmp_path.iterdir() if p.name.startswith(".x.")]
    assert litter == []
    assert (tmp_path / "x").is_file()


def test_atomic_write_replaces_the_old_file_whole(tmp_path):
    p = tmp_path / "x"
    p.write_text("old and much longer")
    fsutil.atomic_write_text(p, "new")
    assert p.read_text() == "new"


@pytest.mark.parametrize(
    "rel",
    [
        "../escape",
        "/etc/passwd",
        "a/../../b",
        "a\x00b",
        "a\x1fb",
        "a\x7fb",
    ],
)
def test_safe_join_refuses_escapes(tmp_path, rel):
    with pytest.raises(fsutil.PathEscapeError):
        fsutil.safe_join(tmp_path, rel)


def test_safe_join_refuses_a_symlink_that_leaves_the_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_text("x")
    (root / "link").symlink_to(outside)
    with pytest.raises(fsutil.PathEscapeError):
        fsutil.safe_join(root, "link/f")


def test_safe_join_accepts_a_normal_relative_path(tmp_path):
    assert fsutil.safe_join(tmp_path, "a/b/c") == (tmp_path / "a/b/c").resolve()


def test_is_within(tmp_path):
    inside = tmp_path / "d" / "f"
    inside.parent.mkdir()
    inside.write_text("x")
    assert fsutil.is_within(tmp_path, inside)
    assert not fsutil.is_within(tmp_path / "d", tmp_path)
