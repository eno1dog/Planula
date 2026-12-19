"""The curl installer: checksum enforcement, install layout, attestation gate."""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import sys
import threading
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "web" / "install.sh"
TAG = "v9.9.9"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="install.sh targets Linux and macOS"
)


def _platform_asset() -> str:
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Linux":
        os_key = "linux"
        arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}[
            machine
        ]
    elif system == "Darwin":
        os_key = "macos"
        arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64"}[machine]
    else:
        pytest.skip(f"unsupported test platform: {system}")
    return f"planula-{TAG}-{os_key}-{arch}.zip"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture()
def release(tmp_path):
    """A fake release tree served over loopback, with an installable binary."""
    asset = _platform_asset()
    dest = tmp_path / "www" / TAG
    dest.mkdir(parents=True)
    archive = dest / asset
    with zipfile.ZipFile(archive, "w") as z:
        info = zipfile.ZipInfo("planula/planula")
        info.external_attr = 0o755 << 16
        z.writestr(info, "#!/bin/sh\necho 'planula 9.9.9'\n")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    sums = dest / "SHA256SUMS.txt"
    sums.write_text(f"{digest}  {asset}\n")
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        lambda *a, **kw: _QuietHandler(*a, directory=str(tmp_path / "www"), **kw),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "base": f"http://127.0.0.1:{server.server_address[1]}",
            "asset": asset,
            "sums": sums,
            "archive": archive,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _run(args: list[str], base: str, dest: Path, *, extra_path: str | None = None):
    env = os.environ.copy()
    env["PLANULA_RELEASE_BASE_URL"] = base
    env.pop("PLANULA_INSTALL_DIR", None)
    if extra_path:
        env["PATH"] = extra_path + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        ["sh", str(SCRIPT), "--version", TAG, "--dest", str(dest), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_installs_verified_binary(release, tmp_path):
    dest = tmp_path / "bin"
    proc = _run(["--no-attestation"], release["base"], dest)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "sha256: verified" in proc.stdout
    assert "warning: using non-default release root" in proc.stderr
    binary = dest / "planula"
    assert binary.is_file() and os.access(binary, os.X_OK)
    assert subprocess.run([str(binary)], capture_output=True, text=True).stdout.strip() == (
        "planula 9.9.9"
    )


def test_checksum_mismatch_refuses_to_install(release, tmp_path):
    release["sums"].write_text(f"{'0' * 64}  {release['asset']}\n")
    dest = tmp_path / "bin"
    proc = _run(["--no-attestation"], release["base"], dest)
    assert proc.returncode != 0
    assert "checksum mismatch" in proc.stderr
    assert not (dest / "planula").exists()


def test_missing_checksum_entry_refuses_to_install(release, tmp_path):
    release["sums"].write_text(f"{'a' * 64}  something-else.zip\n")
    dest = tmp_path / "bin"
    proc = _run(["--no-attestation"], release["base"], dest)
    assert proc.returncode != 0
    assert "no entry" in proc.stderr
    assert not (dest / "planula").exists()


def test_invalid_tag_is_refused_without_network(tmp_path):
    proc = subprocess.run(
        ["sh", str(SCRIPT), "--version", "../escape", "--dest", str(tmp_path / "bin")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0
    assert "invalid release tag" in proc.stderr


def _fake_gh(tmp_path: Path, verify_code: int) -> str:
    bindir = tmp_path / "gh-bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        '  "attestation verify")\n'
        '    if [ "${3:-}" = "--help" ]; then exit 0; fi\n'
        f"    exit {verify_code} ;;\n"
        '  "auth status") exit 0 ;;\n'
        "esac\n"
        "exit 0\n"
    )
    gh.chmod(0o755)
    return str(bindir)


def test_attestation_failure_refuses_to_install(release, tmp_path):
    dest = tmp_path / "bin"
    proc = _run([], release["base"], dest, extra_path=_fake_gh(tmp_path, 1))
    assert proc.returncode != 0
    assert "attestation verify failed" in proc.stderr
    assert not (dest / "planula").exists()


def test_attestation_success_is_reported(release, tmp_path):
    dest = tmp_path / "bin"
    proc = _run([], release["base"], dest, extra_path=_fake_gh(tmp_path, 0))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "build provenance: verified with gh" in proc.stdout
    assert (dest / "planula").is_file()
