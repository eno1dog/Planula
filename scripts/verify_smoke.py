#!/usr/bin/env python3
"""Smoke-test verification against a synthetic local download and HF snapshot.

Builds a tiny signed pack in a temporary directory, lands it with
``install_to_hf_cache`` (the same path ``planula get --runner hf`` uses), and
runs the verifier against both the local directory and ``hf://org/model@rev``.
A tampered local copy must then exit 1.

Run it against the standalone module (no libtorrent required):

    uv run python scripts/verify_smoke.py --module

or against the release binary:

    uv run python scripts/verify_smoke.py --bin dist/bin/planula

Exit code 0 means every positive target passed and the negative case failed;
1 means a check disagreed; 2 means the invocation or fixture setup broke.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import struct
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import nacl.signing
from planula import hf_cache
from planula import manifest as mf


def _gguf_payload() -> bytes:
    """Smallest canonical zero-tensor GGUF the structural check accepts."""
    head = b"GGUF" + struct.pack("<I", 2) + struct.pack("<QQ", 0, 0)
    return head + b"\x00" * 8


def build_fixture(root: Path) -> tuple[Path, Path, dict, Path]:
    downloads = root / "downloads"
    payload = downloads / "payload"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text("{}")
    (payload / "model.gguf").write_bytes(_gguf_payload())

    key = nacl.signing.SigningKey.generate()
    files = mf.build_file_entries(payload, torrent_name="payload")
    manifest = mf.build_manifest(
        model_id="acme/smoke",
        files=files,
        license_spdx="Apache-2.0",
        magnet="magnet:?xt=urn:btih:" + "a" * 40,
        org="acme",
        publisher_pubkey_b64=base64.b64encode(bytes(key.verify_key)).decode(),
        version=1,
        expires=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
    )
    mf.sign_manifest(manifest, key)
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))

    cache = root / "hfhub"
    hf_cache.install_to_hf_cache("acme/smoke", manifest, downloads, "payload", cache_dir=cache)
    return downloads, manifest_path, manifest, cache


def _check(report: dict, check_id: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == check_id)


def _run_verify(
    base: list[str],
    target: str,
    manifest_path: Path,
    env: dict[str, str],
) -> tuple[int, dict | None, str, str]:
    command = [
        *base,
        target,
        "--manifest",
        str(manifest_path),
        "--no-webseed-check",
        "--no-upstream-check",
        "--json",
    ]
    proc = subprocess.run(command, capture_output=True, text=True, env=env, timeout=120)
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        report = None
    return proc.returncode, report, proc.stdout, proc.stderr


def _expect_pass(
    base: list[str],
    label: str,
    target: str,
    manifest_path: Path,
    env: dict[str, str],
) -> None:
    code, report, out, err = _run_verify(base, target, manifest_path, env)
    if code != 0 or report is None:
        raise AssertionError(
            f"{label}: expected exit 0, got {code}\nstdout:\n{out}\nstderr:\n{err}"
        )
    if _check(report, "payload-digest")["status"] != "pass":
        raise AssertionError(f"{label}: payload-digest did not pass: {report}")
    if _check(report, "signature")["status"] != "pass":
        raise AssertionError(f"{label}: signature did not pass: {report}")
    if _check(report, "torrent-match")["status"] != "skip":
        raise AssertionError(f"{label}: torrent-match must be an honest skip without a torrent")
    print(f"ok  {label}")


def _expect_failure(
    base: list[str],
    label: str,
    target: str,
    manifest_path: Path,
    env: dict[str, str],
) -> None:
    code, report, out, err = _run_verify(base, target, manifest_path, env)
    if code != 1 or report is None:
        raise AssertionError(
            f"{label}: expected exit 1, got {code}\nstdout:\n{out}\nstderr:\n{err}"
        )
    if _check(report, "payload-digest")["status"] != "fail":
        raise AssertionError(f"{label}: tampered payload did not fail: {report}")
    print(f"ok  {label}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--bin",
        metavar="PATH",
        help="verify with this standalone planula CLI executable",
    )
    mode.add_argument(
        "--module",
        action="store_true",
        help="verify with `sys.executable -m planula.verify` (the default)",
    )
    args = ap.parse_args(argv)

    if args.bin:
        binary = Path(args.bin).expanduser()
        if not binary.is_file():
            print(f"error: --bin executable not found: {binary}", file=sys.stderr)
            return 2
        base = [str(binary.resolve()), "verify"]
    else:
        base = [sys.executable, "-m", "planula.verify"]

    with tempfile.TemporaryDirectory(prefix="planula-verify-smoke-") as tmp:
        root = Path(tmp)
        try:
            downloads, manifest_path, manifest, cache = build_fixture(root)
        except Exception as e:  # noqa: BLE001 — a fixture failure is not a binary result
            print(f"error: could not build smoke fixture: {e}", file=sys.stderr)
            return 2

        env = os.environ.copy()
        env["PLANULA_HOME"] = str(root / "planula-home")
        env["HF_HUB_CACHE"] = str(cache)
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_COLOR"] = "1"

        try:
            _expect_pass(base, "local directory", str(downloads), manifest_path, env)
            _expect_pass(
                base,
                "hf:// snapshot slot",
                "hf://acme/smoke@" + manifest["revision"],
                manifest_path,
                env,
            )
            _expect_pass(
                base,
                "hf:// branch ref",
                "hf://acme/smoke@main",
                manifest_path,
                env,
            )
            # Break the hardlink before editing so the HF snapshot stays intact
            # for the checks that already ran and the local tamper still shows up.
            cfg = downloads / "payload" / "config.json"
            cfg.unlink()
            cfg.write_text('{"tampered": true}')
            _expect_failure(base, "tampered local payload", str(downloads), manifest_path, env)
        except AssertionError as e:
            print(f"FAIL: {e}", file=sys.stderr)
            return 1
        except OSError as e:
            print(f"error: could not run verifier: {e}", file=sys.stderr)
            return 2

    print("verify smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
