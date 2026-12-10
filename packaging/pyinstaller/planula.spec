# -*- mode: python ; coding: utf-8 -*-
"""One-file binary build for a GitHub Release asset.

    uv pip install pyinstaller
    pyinstaller packaging/pyinstaller/planula.spec --distpath dist/bin

The binary is a convenience, not the primary channel: it embeds CPython,
libtorrent, and the static assets, so it is ~40-60 MB. PyPI is smaller, faster
to update, and gets attestations; use this for people who want no Python at all.
"""

import os

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# PyInstaller resolves relative paths against the spec's own directory, so
# anchor both the entry script and the import root at the repository root.
ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

datas = collect_data_files("planula")          # webui.html and friends
binaries = collect_dynamic_libs("libtorrent")  # the native P2P engine

hiddenimports = [
    "libtorrent",
    "nacl",
    "nacl.bindings",
    "nacl.signing",
    "_cffi_backend",
    "cffi",
    "rfc8785",
    "typer",
    "click",
    "rich",
    "rich.console",
    "rich.table",
]

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "IPython", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="planula",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # UPX + native libtorrent is a bad combination
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
