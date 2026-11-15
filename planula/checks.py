"""Verification checks for uploaded models — beyond signatures and hashes.

A valid signature only proves "the publisher signed this". It says nothing
about whether the payload is what it claims to be. This module runs the
deeper checks, at every stage where bytes are available:

    pack time      content is on disk      -> deep checks, report ships with pack
    download time  content just landed     -> deep checks before "verified ✓"
    catalog gate   manifest only (+webseed probes) -> structural checks

Checks are honest about what they could not run: unavailable inputs become
"skip", never a silent pass. A report is a first-class portable artifact —
`verification.json` rides with the pack, and community endorsements
(endorse.py) sign their verdicts against a report's digest.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import rfc8785

from . import manifest as mf

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"

# sanity ceilings (reject pathological metadata, not big models)
MAX_FILES = 50_000
MAX_GGUF_TENSORS = 100_000_000
MAX_GGUF_KEYS = 10_000_000
MAX_ST_HEADER = 100_000_000  # 100 MB of safetensors header JSON is already absurd


class ChecksError(Exception):
    pass


@dataclass
class Check:
    id: str
    title: str
    status: str = SKIP
    detail: str = ""

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title,
                "status": self.status, "detail": self.detail}


@dataclass
class Report:
    model_id: str
    revision: str
    checks: list[Check] = field(default_factory=list)
    generated_at: str = ""

    def add(self, check: Check) -> Check:
        self.checks.append(check)
        return check

    @property
    def summary(self) -> dict:
        s = {PASS: 0, WARN: 0, FAIL: 0, SKIP: 0}
        for c in self.checks:
            s[c.status] = s.get(c.status, 0) + 1
        return s

    def ok(self) -> bool:
        return self.summary.get(FAIL, 0) == 0

    def as_dict(self) -> dict:
        return {
            "schemaVersion": 1,
            "modelId": self.model_id,
            "revision": self.revision,
            "generatedAt": self.generated_at,
            "checks": [c.as_dict() for c in self.checks],
            "summary": self.summary,
        }


# --- individual deep checks (need the actual bytes) ---------------------------


def check_gguf_file(path: Path) -> tuple[str, str]:
    """GGUF container sanity: magic, version, tensor/kv counts.
    Layout: 'GGUF' | u32 version | u64 tensor_count | u64 kv_count."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError as e:
        return FAIL, f"unreadable: {e}"
    if len(head) < 24:
        return FAIL, f"truncated GGUF header ({len(head)} bytes < 24)"
    if head[:4] != b"GGUF":
        return FAIL, f"bad magic {head[:4]!r} — not a GGUF file (mislabeled?)"
    version = int.from_bytes(head[4:8], "little")
    if version not in (1, 2, 3):
        return FAIL, f"unsupported GGUF version {version}"
    tensors = int.from_bytes(head[8:16], "little")
    kv = int.from_bytes(head[16:24], "little")
    if tensors > MAX_GGUF_TENSORS or kv > MAX_GGUF_KEYS:
        return FAIL, (f"pathological metadata ({tensors} tensors, {kv} keys) — "
                      "corrupt or hostile file")
    return PASS, f"GGUF v{version}, {tensors} tensors, {kv} metadata keys"


def check_safetensors_file(path: Path) -> tuple[str, str]:
    """safetensors sanity: header length, JSON parse, tensor region bounds.
    Layout: u64 header_len | JSON header | tensor data (regions referenced
    by data_offsets, relative to the end of the header)."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            n = f.read(8)
        if len(n) < 8:
            return FAIL, "truncated (< 8 bytes)"
        hlen = int.from_bytes(n, "little")
        if hlen == 0 or hlen > MAX_ST_HEADER:
            return FAIL, f"absurd header length {hlen}"
        if 8 + hlen > size:
            return FAIL, (f"header claims {hlen} bytes but file is only "
                          f"{size} — truncated or hostile")
        with open(path, "rb") as f:
            f.seek(8)
            try:
                header = json.loads(f.read(hlen))
            except (ValueError, UnicodeDecodeError) as e:
                return FAIL, f"header is not valid JSON: {e}"
    except OSError as e:
        return FAIL, f"unreadable: {e}"
    if not isinstance(header, dict):
        return FAIL, "header JSON is not an object"
    tensors, regions = 0, []
    data_start = 8 + hlen
    for key, spec in header.items():
        if key == "__metadata__":
            continue
        if not isinstance(spec, dict) or "dtype" not in spec or "data_offsets" not in spec:
            return FAIL, f"tensor {key!r} missing dtype/data_offsets"
        try:
            s, e = spec["data_offsets"]
        except (TypeError, ValueError) as er:
            return FAIL, f"tensor {key!r} bad data_offsets: {er}"
        if not (0 <= s <= e <= size - data_start):
            return FAIL, (f"tensor {key!r} region [{s}, {e}) exceeds data area "
                          f"(0, {size - data_start}]")
        regions.append((s, e))
        tensors += 1
    regions.sort()
    for (s1, e1), (s2, _e2) in zip(regions, regions[1:]):
        if s2 < e1:
            return FAIL, "overlapping tensor regions — hostile header"
    return PASS, f"{tensors} tensors, regions within bounds"


def check_json_file(path: Path) -> tuple[str, str]:
    try:
        json.loads(path.read_text())
    except (OSError, ValueError) as e:
        return FAIL, f"invalid JSON: {e}"
    return PASS, "parses"


# --- manifest-level checks (no bytes needed) ----------------------------------


def _check_payload_paths(files: list[dict], content_dir: Path | None) -> Check:
    c = Check("payload-paths", "Payload paths are safe and self-contained")
    if len(files) > MAX_FILES:
        c.status, c.detail = FAIL, f"{len(files)} files exceeds {MAX_FILES}"
        return c
    for f in files:
        p = f.get("path", "")
        parts = Path(p).parts
        if (p.startswith("/") or "\\" in p or ".." in parts or "\x00" in p
                or not p.strip()):
            c.status = FAIL
            c.detail = f"unsafe path in manifest: {p!r}"
            return c
    if content_dir is not None:
        # the pack source itself must not smuggle symlinks (they'd break the
        # hash-what-you-ship model: hash the link or the target?)
        for f in files:
            target = Path(content_dir) / f["path"]
            try:
                if target.is_symlink():
                    c.status = FAIL
                    c.detail = f"symlink in payload: {f['path']}"
                    return c
            except OSError:
                pass
    c.status, c.detail = PASS, f"{len(files)} paths clean"
    return c


def _check_exec_risk(manifest: dict) -> Check:
    """Recompute exec-risk from paths — never trust the manifest's own flag."""
    c = Check("exec-risk", "No executable-risk formats (pickle etc.) in payload")
    risky = []
    for f in manifest.get("files", []):
        fmt, risk = mf.classify_file(f.get("path", ""))
        if risk or f.get("execRisk"):
            risky.append(f["path"])
    if risky:
        c.status, c.detail = FAIL, (
            "pickle-family formats execute code on load: " + ", ".join(risky[:5]))
    else:
        c.status, c.detail = PASS, "no pickle-family formats"
    return c


def _check_deep_formats(files: list[dict], content_dir: Path | None) -> list[Check]:
    """Header-level format validation for every model file. Skipped (not
    silently passed) when the content isn't on disk here."""
    checks = []
    by_fmt: dict[str, list[dict]] = {}
    for f in files:
        by_fmt.setdefault(f.get("format", ""), []).append(f)
    ggufs = by_fmt.get("gguf", [])
    sts = by_fmt.get("safetensors", [])
    jsons = by_fmt.get("json", [])

    c = Check("gguf-format", "GGUF files are structurally valid")
    if not ggufs:
        c.status, c.detail = SKIP, "no GGUF files"
    elif content_dir is None:
        c.status, c.detail = SKIP, f"{len(ggufs)} GGUF file(s) — content not on disk"
    else:
        notes = []
        status = PASS
        for f in ggufs:
            s, d = check_gguf_file(Path(content_dir) / f["path"])
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)

    c = Check("safetensors-format", "safetensors headers are valid and bounded")
    if not sts:
        c.status, c.detail = SKIP, "no safetensors files"
    elif content_dir is None:
        c.status, c.detail = SKIP, f"{len(sts)} safetensors file(s) — content not on disk"
    else:
        notes = []
        status = PASS
        for f in sts:
            s, d = check_safetensors_file(Path(content_dir) / f["path"])
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)

    c = Check("json-format", "JSON files parse")
    if not jsons:
        c.status, c.detail = SKIP, "no JSON files"
    elif content_dir is None:
        c.status, c.detail = SKIP, f"{len(jsons)} JSON file(s) — content not on disk"
    else:
        notes, status = [], PASS
        for f in jsons:
            s, d = check_json_file(Path(content_dir) / f["path"])
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)
    return checks


def _check_sizes(files: list[dict], content_dir: Path | None) -> Check:
    c = Check("file-sizes", "Manifest sizes match reality")
    if content_dir is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    bad = []
    for f in files:
        p = Path(content_dir) / f["path"]
        try:
            if p.stat().st_size != f["size"]:
                bad.append(f["path"])
        except OSError:
            bad.append(f["path"])
    if bad:
        c.status, c.detail = FAIL, f"size mismatch: {', '.join(bad[:5])}"
    else:
        c.status, c.detail = PASS, f"{len(files)} sizes match"
    return c


def _check_chat_template(files: list[dict], content_dir: Path | None) -> Check:
    """Advisory: does this pack have what a chat UI needs? Warn, never fail."""
    c = Check("chat-template", "A chat template is present (advisory)")
    names = {Path(f["path"]).name for f in files}
    if content_dir is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    tok_cfg = Path(content_dir) / next(
        (f["path"] for f in files if Path(f["path"]).name == "tokenizer_config.json"),
        "")
    if tok_cfg and str(tok_cfg) != str(content_dir):
        try:
            cfg = json.loads(tok_cfg.read_text())
            if "chat_template" in cfg:
                c.status, c.detail = PASS, "tokenizer_config.json has chat_template"
                return c
            c.status = WARN
            c.detail = "tokenizer_config.json has no chat_template"
            return c
        except (OSError, ValueError):
            c.status, c.detail = WARN, "tokenizer_config.json unreadable"
            return c
    if any(n.endswith(".gguf") for n in names):
        c.status, c.detail = SKIP, "GGUF pack (template lives in GGUF metadata)"
        return c
    c.status, c.detail = WARN, "no tokenizer_config.json — chat UIs won't know the format"
    return c


# --- webseed probing -----------------------------------------------------------


def probe_webseed(root: str, file_path: str, expected_size: int | None = None) -> tuple[str, str]:
    """A webseed is trustworthy-as-floor iff it serves torrent-relative paths
    with Range support (206) — and if expected_size is given, the total size
    it reports must match the manifest (catches wrong-root / stale mirrors)."""
    import re
    import urllib.request
    url = root.rstrip("/") + "/" + file_path.lstrip("/")
    req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = resp.getcode()
            cr = resp.headers.get("Content-Range") or ""
            resp.read(1)
    except Exception as e:  # noqa: BLE001
        return FAIL, str(e)
    if code == 206:
        mo = re.match(r"bytes 0-0/(\d+)$", cr.strip())
        if mo and expected_size is not None and int(mo.group(1)) != expected_size:
            return FAIL, (f"serves {int(mo.group(1))} bytes, manifest says "
                          f"{expected_size} — wrong root or stale mirror")
        return PASS, f"range ok (206, {cr or 'no size reported'})"
    if code == 200:
        return FAIL, "no Range support (HTTP 200 to a range request) — " \
                     "v2/hybrid webseeds must serve 206s"
    return FAIL, f"HTTP {code}"


# --- the suite ------------------------------------------------------------------


def run_checks(
    manifest: dict,
    *,
    content_dir: Path | None = None,
    torrent_file: str | Path | None = None,
    check_webseeds: bool = True,
    tofu: bool = False,
) -> Report:
    """Run the full check suite. Available inputs decide depth:

      content_dir   deep per-file checks (formats, sizes, symlinks)
      torrent_file  btih cross-check against the signed manifest
      check_webseeds live range/size probes of the availability floor
    """
    files = manifest.get("files", [])
    report = Report(
        model_id=manifest.get("modelId", "?"),
        revision=manifest.get("revision", "?"),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )

    # 1. signature — the trust root
    c = report.add(Check("signature", "Manifest signature is valid"))
    try:
        res = mf.verify_manifest(manifest, tofu=tofu)
        c.status = PASS
        c.detail = f"signed by {res['publisher']} ({res['keyId']})"
    except Exception as e:  # noqa: BLE001
        c.status, c.detail = FAIL, str(e)

    # 2. license — protocol-level open-source gate
    c = report.add(Check("license", "License is open-source allowlisted"))
    spdx = (manifest.get("license") or {}).get("spdx")
    if spdx in mf.SPDX_ALLOWLIST:
        c.status, c.detail = PASS, spdx
    elif spdx in mf.RESTRICTED_LICENSES:
        c.status, c.detail = WARN, f"{spdx} is redistribution-restricted"
    else:
        c.status, c.detail = FAIL, f"{spdx!r} not on the allowlist"

    # 3-6. payload + deep formats
    report.add(_check_exec_risk(manifest))
    report.add(_check_payload_paths(files, content_dir))
    report.checks.extend(_check_deep_formats(files, content_dir))
    report.add(_check_sizes(files, content_dir))
    report.add(_check_chat_template(files, content_dir))

    # 7. torrent consistency
    c = report.add(Check("torrent-match", "Torrent matches the signed manifest (btih)"))
    if torrent_file is None:
        c.status, c.detail = SKIP, "no torrent file provided"
    else:
        try:
            from .catalog import verify_torrent_matches
            verify_torrent_matches(str(torrent_file), manifest)
            c.status, c.detail = PASS, "btih matches signed magnet"
        except Exception as e:  # noqa: BLE001
            c.status, c.detail = FAIL, str(e)

    # 8. webseed floor
    c = report.add(Check("webseed-floor", "Webseeds serve the payload with Range support"))
    ws = manifest.get("webseeds") or []
    if not check_webseeds:
        c.status, c.detail = SKIP, f"{len(ws)} webseed(s) — probing disabled"
    elif not ws:
        c.status, c.detail = FAIL, "no webseeds — zero-peer swarms would be dead"
    else:
        first = sorted(files, key=lambda f: f["path"])[0]
        notes, status = [], PASS
        for root in ws:
            s, d = probe_webseed(root, first["path"], first["size"])
            notes.append(f"{root}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes)

    return report


def checks_digest(report: Report | dict) -> str:
    """Stable digest of a report's check ids+statuses — endorsements bind to
    this, so a re-run with different results can't ride an old endorsement."""
    checks = report.as_dict()["checks"] if isinstance(report, Report) else report["checks"]
    pairs = sorted((c["id"], c["status"]) for c in checks)
    import hashlib
    return hashlib.sha256(rfc8785.dumps(
        [{"id": i, "status": s} for i, s in pairs])).hexdigest()[:16]


def report_from_dict(d: dict) -> Report:
    r = Report(model_id=d.get("modelId", "?"), revision=d.get("revision", "?"),
               generated_at=d.get("generatedAt", ""))
    for c in d.get("checks", []):
        r.checks.append(Check(**c))
    return r


def is_symlink_free(path: Path) -> bool:
    """Guard for pack sources: no symlinks anywhere under path."""
    path = Path(path)
    if path.is_file():
        return not path.is_symlink()
    for p in path.rglob("*"):
        if p.is_symlink():
            return False
    return True
