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

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import rfc8785

from . import fsutil
from . import manifest as mf
from .content import ContentLayout

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"

# sanity ceilings (reject pathological metadata, not big models)
MAX_FILES = 50_000
MAX_GGUF_TENSORS = 100_000_000
MAX_GGUF_KEYS = 10_000_000
MAX_ST_HEADER = 100_000_000  # 100 MB of safetensors header JSON is already absurd
# A manifest-declared .json larger than this is not sanity-checked: reading and
# parsing it costs the verifier far more memory than the file itself.
MAX_JSON_CHECK = 32 * 1024 * 1024


class ChecksError(Exception):
    pass


@dataclass
class Check:
    id: str
    title: str
    status: str = SKIP
    detail: str = ""

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "status": self.status, "detail": self.detail}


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

    def content_executed(self) -> bool:
        """True when the payload itself was hashed and no check failed.

        ``ok()`` is only "no FAIL", so a run where every content check SKIPped
        (no bytes on disk) looks clean. Anything that turns a report into a
        verdict about content — an endorsement, a "verified" badge — must ask
        this instead, or a skipped check is laundered into a pass.
        """
        return self.ok() and any(
            c.id == "payload-digest" and c.status in (PASS, WARN) for c in self.checks
        )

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
        return FAIL, (
            f"pathological metadata ({tensors} tensors, {kv} keys) — corrupt or hostile file"
        )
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
            return FAIL, (
                f"header claims {hlen} bytes but file is only {size} — truncated or hostile"
            )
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
            return FAIL, (
                f"tensor {key!r} region [{s}, {e}) exceeds data area (0, {size - data_start}]"
            )
        regions.append((s, e))
        tensors += 1
    regions.sort()
    for (_s1, e1), (s2, _e2) in pairwise(regions):
        if s2 < e1:
            return FAIL, "overlapping tensor regions — hostile header"
    return PASS, f"{tensors} tensors, regions within bounds"


def check_json_file(path: Path) -> tuple[str, str]:
    # A manifest may declare any file, and this check materialises the file and
    # the parsed object. A publisher could otherwise ship a multi-gigabyte .json
    # and have every verifier try to hold it in memory.
    try:
        size = path.stat().st_size
        if size > MAX_JSON_CHECK:
            return FAIL, f"{size} bytes is too large to sanity-check as JSON"
        json.loads(path.read_text())
    except (OSError, ValueError) as e:
        return FAIL, f"invalid JSON: {e}"
    return PASS, "parses"


# --- manifest-level checks (no bytes needed) ----------------------------------


def _check_payload_paths(files: list[dict], content: ContentLayout | None) -> Check:
    c = Check("payload-paths", "Payload paths are safe and self-contained")
    if len(files) > MAX_FILES:
        c.status, c.detail = FAIL, f"{len(files)} files exceeds {MAX_FILES}"
        return c
    for f in files:
        p = f.get("path", "")
        parts = Path(p).parts
        if (
            p.startswith("/")
            or "\\" in p
            or ".." in parts
            or not p.strip()
            or any(ord(ch) < 0x20 for ch in p)
        ):
            # Control characters matter: sums_text writes "<sha>  <path>" lines,
            # so a newline in a path would inject an extra (unsigned) entry.
            c.status = FAIL
            c.detail = f"unsafe path in manifest: {p!r}"
            return c
        if Path(p).name in ("SHA256SUMS", "SHA256SUMS.txt"):
            c.status = FAIL
            c.detail = f"payload file collides with the signed sums file: {p!r}"
            return c
    if content is not None:
        # the pack source itself must not smuggle symlinks (they'd break the
        # hash-what-you-ship model: hash the link or the target?). An HF cache
        # snapshot allows only leaf symlinks to its own blobs directory.
        for f in files:
            problem = content.symlink_problem(str(f.get("path", "")))
            if problem:
                c.status = FAIL
                c.detail = f"symlink in payload: {problem}"
                return c
    c.status, c.detail = PASS, f"{len(files)} paths clean"
    return c


def _check_exec_risk(manifest: dict, *, allow_pickle: bool = False) -> Check:
    """Recompute exec-risk from paths — never trust the manifest's own flag.

    ``allow_pickle`` does not make the risk go away; it records the user's
    decision as WARN. Before this, `get --allow-pickle` passed the CLI gate,
    printed that the choice was accepted, and then the suite FAILed anyway —
    the flag could never succeed and the two messages contradicted each other.
    """
    c = Check("exec-risk", "No executable-risk formats (pickle etc.) in payload")
    risky = []
    for f in manifest.get("files", []):
        fmt, risk = mf.classify_file(f.get("path", ""))
        if risk or f.get("execRisk"):
            risky.append(f["path"])
    if risky:
        listed = ", ".join(risky[:5]) + (f" (+{len(risky) - 5} more)" if len(risky) > 5 else "")
        if allow_pickle:
            c.status, c.detail = (
                WARN,
                f"pickle-family formats execute code on load, accepted with --allow-pickle: {listed}",
            )
        else:
            c.status, c.detail = (
                FAIL,
                f"pickle-family formats execute code on load: {listed}",
            )
    else:
        c.status, c.detail = PASS, "no pickle-family formats"
    return c


def _check_deep_formats(files: list[dict], content: ContentLayout | None) -> list[Check]:
    """Header-level format validation for every model file. Skipped (not
    silently passed) when the content isn't on disk here.

    The group a file is checked by comes from its *extension*
    (``classify_file``), never from the manifest's own ``format`` label: a
    publisher labelling ``w.gguf`` as ``"text"`` would otherwise pick which
    checks run. A label that disagrees with the extension is its own FAIL.
    """
    checks = []
    label = Check("format-labels", "Manifest format labels match file extensions")
    by_fmt: dict[str, list[dict]] = {}
    bad_labels = []
    for f in files:
        # Classify by the file's basename, exactly as `build_file_entries` did
        # when it wrote the label (a root LICENSE/NOTICE/README is "text" by
        # name, not by extension). The extension still decides the group, so a
        # `w.gguf` labelled "text" lands in the GGUF check regardless.
        derived, _risk = mf.classify_file(Path(f.get("path", "")).name)
        declared = f.get("format")
        if declared != derived:
            bad_labels.append(f"{f.get('path', '?')}: says {declared!r}, extension is {derived!r}")
        by_fmt.setdefault(derived, []).append(f)
    if bad_labels:
        label.status = FAIL
        label.detail = "format label does not match extension: " + "; ".join(bad_labels[:3])
    else:
        label.status, label.detail = PASS, f"{len(files)} label(s) match extensions"
    checks.append(label)

    ggufs = by_fmt.get("gguf", [])
    sts = by_fmt.get("safetensors", [])
    jsons = by_fmt.get("json", [])

    c = Check("gguf-format", "GGUF files are structurally valid")
    if not ggufs:
        c.status, c.detail = SKIP, "no GGUF files"
    elif content is None:
        c.status, c.detail = SKIP, f"{len(ggufs)} GGUF file(s) — content not on disk"
    else:
        notes = []
        status = PASS
        for f in ggufs:
            try:
                target = content.path_for(str(f["path"]))
            except (ValueError, fsutil.PathEscapeError) as e:
                notes.append(f"{f['path']}: unsafe path ({e})")
                status = FAIL
                continue
            s, d = check_gguf_file(target)
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)

    c = Check("safetensors-format", "safetensors headers are valid and bounded")
    if not sts:
        c.status, c.detail = SKIP, "no safetensors files"
    elif content is None:
        c.status, c.detail = SKIP, f"{len(sts)} safetensors file(s) — content not on disk"
    else:
        notes = []
        status = PASS
        for f in sts:
            try:
                target = content.path_for(str(f["path"]))
            except (ValueError, fsutil.PathEscapeError) as e:
                notes.append(f"{f['path']}: unsafe path ({e})")
                status = FAIL
                continue
            s, d = check_safetensors_file(target)
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)

    c = Check("json-format", "JSON files parse")
    if not jsons:
        c.status, c.detail = SKIP, "no JSON files"
    elif content is None:
        c.status, c.detail = SKIP, f"{len(jsons)} JSON file(s) — content not on disk"
    else:
        notes, status = [], PASS
        for f in jsons:
            try:
                target = content.path_for(str(f["path"]))
            except (ValueError, fsutil.PathEscapeError) as e:
                notes.append(f"{f['path']}: unsafe path ({e})")
                status = FAIL
                continue
            s, d = check_json_file(target)
            notes.append(f"{f['path']}: {d}")
            if s == FAIL:
                status = FAIL
        c.status, c.detail = status, "; ".join(notes[:3])
    checks.append(c)
    return checks


def _check_sizes(files: list[dict], content: ContentLayout | None) -> Check:
    c = Check("file-sizes", "Manifest sizes match reality")
    if content is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    bad = []
    for f in files:
        try:
            p = content.path_for(str(f["path"]))
        except (ValueError, fsutil.PathEscapeError):
            bad.append(f"{f['path']} (unsafe path)")
            continue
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


def _check_chat_template(files: list[dict], content: ContentLayout | None) -> Check:
    """Advisory: does this pack have what a chat UI needs? Warn, never fail."""
    c = Check("chat-template", "A chat template is present (advisory)")
    names = {Path(f["path"]).name for f in files}
    if content is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    rel = next((f["path"] for f in files if Path(f["path"]).name == "tokenizer_config.json"), None)
    if rel is not None:
        try:
            tok_cfg = content.path_for(str(rel))
        except (ValueError, fsutil.PathEscapeError) as e:
            c.status, c.detail = FAIL, f"unsafe tokenizer_config.json path ({e})"
            return c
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


def probe_webseed(
    root: str,
    file_path: str,
    expected_size: int | None = None,
    *,
    allow_private: bool = False,
    timeout: float = 15.0,
) -> tuple[str, str]:
    """A webseed is trustworthy-as-floor iff it serves torrent-relative paths
    with Range support (206) — and if expected_size is given, the total size
    it reports must match the manifest (catches wrong-root / stale mirrors).

    The probe is an outbound request to a URL that came from a manifest, so it
    goes through the SSRF policy: private/loopback targets are refused unless
    the caller opted in (``--allow-private-webseeds``, for a LAN mirror).
    """
    import re
    from urllib.parse import quote

    from . import netguard

    url = root.rstrip("/") + "/" + quote(file_path.lstrip("/"))
    try:
        resp = netguard.fetch(
            url,
            timeout=timeout,
            max_bytes=64,
            headers={"Range": "bytes=0-0"},
            allow_private=allow_private,
        )
    except Exception as e:  # noqa: BLE001
        # A bare TimeoutError has no message; refuse to report a blank reason.
        return FAIL, str(e) or type(e).__name__
    code = resp.status
    cr = resp.headers.get("content-range") or ""
    if code == 206:
        mo = re.match(r"bytes 0-0/(\d+)$", cr.strip())
        if mo and expected_size is not None and int(mo.group(1)) != expected_size:
            return FAIL, (
                f"serves {int(mo.group(1))} bytes, manifest says "
                f"{expected_size} — wrong root or stale mirror"
            )
        return PASS, f"range ok (206, {cr or 'no size reported'})"
    if code == 200:
        return (
            FAIL,
            "no Range support (HTTP 200 to a range request) — v2/hybrid webseeds must serve 206s",
        )
    return FAIL, f"HTTP {code}"


# --- torrent ⇄ manifest binding --------------------------------------------------

# magnet xt=urn:btih:<40 hex> or the 32-char base32 form of the same 20 bytes
_BTIH_RE = re.compile(r"btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})")
# v2 multihash: 0x12 (sha2-256) + 0x20 (32 bytes) + the digest in hex
_BTMH_RE = re.compile(r"btmh:1220([0-9a-fA-F]{64})")


def _magnet_hashes(magnet: str) -> tuple[str | None, str | None]:
    """(v1 btih as hex, v2 btmh digest) from a magnet URI, either may be None."""
    v1 = None
    mo = _BTIH_RE.search(magnet or "")
    if mo:
        raw = mo.group(1)
        if len(raw) == 40:
            v1 = raw.lower()
        else:
            try:
                v1 = base64.b32decode(raw.upper()).hex()
            except (binascii.Error, ValueError):
                v1 = None
    v2 = None
    mo = _BTMH_RE.search(magnet or "")
    if mo:
        v2 = mo.group(1).lower()
    return v1, v2


def _torrent_files(ti) -> dict[str, int]:
    """{torrent-relative path: size} exactly as the manifest should spell it.

    Manifest paths are torrent-relative: `<torrent name>/<file>` for directory
    packs, the bare name for single-file torrents. libtorrent's ``file_path``
    normally already includes the name directory; the prefix is added only if
    a torrent was built with paths relative to the torrent root instead.
    Padding files exist only in the transport layout (v2 alignments) and are
    not payload.
    """
    import libtorrent as lt

    st = ti.files()
    name = ti.name()
    out: dict[str, int] = {}
    for i in range(ti.num_files()):
        if st.file_flags(i) & lt.file_flags_t.flag_pad_file:
            continue
        # libtorrent spells paths with the platform separator; the manifest
        # always uses "/" (Windows would otherwise report every file as both
        # missing and extra).
        rel = st.file_path(i).replace("\\", "/")
        if rel != name and not rel.startswith(f"{name}/"):
            rel = f"{name}/{rel}"
        out[rel] = st.file_size(i)
    return out


def _torrent_webseeds(ti) -> list[str]:
    """BEP 19 URLs declared by a torrent, as plain strings.

    The 2.x bindings expose `web_seeds()` returning `{"url", "auth"}` dicts;
    there is no `url_seeds()`. An unusable entry is skipped rather than
    stringified into a false mismatch.
    """
    try:
        entries = ti.web_seeds()
    except (AttributeError, RuntimeError):
        return []
    out = []
    for entry in entries:
        url = entry.get("url") if isinstance(entry, dict) else entry
        if isinstance(url, str) and url:
            out.append(url)
    return out


def _diff_file_lists(ti, manifest: dict) -> str:
    want = {f["path"]: f["size"] for f in manifest.get("files") or []}
    got = _torrent_files(ti)
    if got == want:
        return ""
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    resized = sorted(p for p in set(want) & set(got) if want[p] != got[p])
    parts = []
    if missing:
        parts.append(f"missing from torrent: {', '.join(missing[:3])}")
    if extra:
        parts.append(f"not in manifest: {', '.join(extra[:3])}")
    if resized:
        parts.append(f"size differs: {', '.join(resized[:3])}")
    return "torrent file list does not match the manifest — " + "; ".join(parts)


def check_torrent_matches(torrent_file: str | Path, manifest: dict) -> tuple[str, str]:
    """Bind a .torrent to the *signed* magnet: v1 btih, v2 btmh, file list.

    Returns (PASS|FAIL|SKIP, detail) — a mismatch is FAIL, never an exception,
    so the value can be recorded verbatim in a report. SKIP is reserved for
    the one case that cannot be compared: a v2-only magnet (no btih) against a
    torrent that *does* carry a v1 infohash, i.e. nothing pinned v1. A magnet
    with neither hash is FAIL: there is nothing to check the torrent against.
    """
    magnet = manifest.get("magnet") or ""
    want_v1, want_v2 = _magnet_hashes(magnet)
    if not want_v1 and not want_v2:
        return FAIL, (
            "manifest magnet carries neither btih nor btmh — the torrent cannot be "
            "bound to the signed release; re-pack with a magnet, or drop --v2-only "
            "from an older pack"
        )
    try:
        import libtorrent as lt

        ti = lt.torrent_info(str(torrent_file))
        ih = ti.info_hashes()
        got_v1 = str(ih.v1) if ih.has_v1() else None
        got_v2 = str(ih.v2) if ih.has_v2() else None
        file_problem = _diff_file_lists(ti, manifest)
    except Exception as e:  # noqa: BLE001 — unreadable/hostile torrent is a verdict
        return FAIL, f"cannot read torrent {torrent_file}: {e}"

    notes = []
    v1_pinned = False
    if want_v1:
        if got_v1 is None:
            return FAIL, (
                f"manifest magnet pins btih {want_v1} but the torrent carries no v1 "
                "infohash — different swarm"
            )
        if got_v1.lower() != want_v1:
            return FAIL, (
                "catalog torrent does not match the signed manifest "
                f"(torrent v1 {got_v1}, manifest btih {want_v1})"
            )
        v1_pinned = True
        notes.append(f"v1 {want_v1}")
    else:
        notes.append("manifest magnet has no v1 btih")

    if want_v2:
        if got_v2 is None:
            return FAIL, (
                f"manifest magnet pins btmh {want_v2} but the torrent carries no v2 "
                "infohash — different swarm"
            )
        if got_v2.lower() != want_v2:
            return FAIL, (
                "catalog torrent does not match the signed manifest "
                f"(torrent v2 {got_v2}, manifest btmh {want_v2})"
            )
        notes.append(f"v2 {want_v2[:16]}…")
    elif got_v2 is not None:
        notes.append("torrent also carries an unpinned v2 hash")

    if file_problem:
        return FAIL, file_problem
    # url-list lives outside the infohash, so a swapped .torrent can point the
    # transfer at any host while still matching the signed hashes. The manifest
    # signs its own webseeds, so a seed the manifest does not name was added by
    # whoever supplied the torrent.
    allowed = {w.rstrip("/") for w in manifest.get("webseeds") or []}
    extra = [u for u in _torrent_webseeds(ti) if u.rstrip("/") not in allowed]
    if extra:
        return FAIL, (
            "torrent adds webseeds the signed manifest does not name: " + ", ".join(extra[:3])
        )
    notes.append(f"{len(manifest.get('files') or [])} file(s) match")

    if not v1_pinned and got_v1 is not None:
        return SKIP, "; ".join(notes) + " — v1 infohash not pinned by the magnet"
    return PASS, "; ".join(notes)


def _check_payload_digest(
    manifest: dict, content: ContentLayout | None, *, verified: bool
) -> Check:
    """Re-hash the payload against the signed manifest.

    A signature proves who wrote the list of hashes; only this proves the bytes
    on disk are the bytes in the list. Skipped (never passed) when there is no
    content directory, so a report cannot claim a digest it did not compute.
    """
    c = Check("payload-digest", "Payload files hash to the signed manifest")
    files = manifest.get("files", [])
    if content is None:
        c.status, c.detail = SKIP, "no content directory"
        return c
    if verified:
        c.status, c.detail = PASS, f"{len(files)} file(s) verified by the caller"
        return c
    try:
        problems = content.verify_files(manifest)
    except (OSError, KeyError, ValueError, mf.ManifestError) as e:
        c.status, c.detail = FAIL, f"could not read the payload: {e}"
        return c
    if problems:
        c.status = FAIL
        shown = "; ".join(problems[:5])
        if len(problems) > 5:
            shown += f" (+{len(problems) - 5} more)"
        c.detail = shown
        return c
    c.status, c.detail = PASS, f"{len(files)} file(s) match"
    return c


# --- upstream revision binding --------------------------------------------------

HF_API_ROOT = "https://huggingface.co/api/models"
MAX_UPSTREAM_BYTES = 8 << 20


def _upstream_repo_paths(manifest: dict) -> tuple[dict[str, dict], str]:
    """Map signed manifest paths to repository-relative paths.

    Manifest paths are torrent-relative: a directory pack prefixes every path
    with the torrent's top-level name, while a single-file pack has no wrapper.
    ``upstream.path`` is the path *inside the Hugging Face repository* that the
    packed content came from (empty for a repository root, the file itself for a
    single-file pack). Returns ((repo_path -> file entry), error).
    """
    upstream = manifest.get("upstream") or {}
    base = str(upstream.get("path") or "").strip("/")
    files = manifest.get("files") or []
    single = len(files) == 1 and "/" not in str(files[0].get("path", ""))
    mapping: dict[str, dict] = {}
    for f in files:
        path = str(f.get("path", ""))
        if single:
            repo_path = base or path
        else:
            parts = path.split("/")
            if len(parts) < 2:
                return {}, f"directory pack path has no top-level directory: {path!r}"
            rel = "/".join(parts[1:])
            repo_path = f"{base}/{rel}" if base else rel
        if repo_path in mapping:
            return {}, f"two manifest files map to the same upstream path {repo_path!r}"
        mapping[repo_path] = f
    return mapping, ""


def _git_blob_sha1(path: Path, size: int) -> str:
    """Git blob object id for a non-LFS file; Hugging Face reports it as blobId."""
    import hashlib

    h = hashlib.sha1()
    h.update(f"blob {size}\0".encode())
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_upstream_matches(
    manifest: dict,
    content_dir: Path | ContentLayout | None = None,
    *,
    timeout: float = 15.0,
) -> tuple[str, str]:
    """Check a signed manifest's ``upstream`` claim against Hugging Face.

    The manifest records ``upstream: {repoId, commit, path}`` and signs it, but
    a signature only proves the publisher *said* where the bytes came from. This
    asks Hugging Face for that commit's file metadata and compares every signed
    file: LFS files carry a SHA-256 and size, which are checked directly; non-LFS
    files are in git, so their blob id is checked against the local file when a
    content directory is available. Without the payload, non-LFS files can only
    be compared by size, and that partial result is reported as WARN.
    """
    upstream = manifest.get("upstream")
    if not upstream:
        return SKIP, "no upstream revision claimed"
    if not isinstance(upstream, dict):
        return FAIL, "manifest upstream is not an object"
    repo = upstream.get("repoId")
    commit = upstream.get("commit")
    if (
        not isinstance(repo, str)
        or not mf.MODEL_ID_RE.match(repo)
        or not isinstance(commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
    ):
        return FAIL, "manifest upstream revision is malformed"

    mapping, problem = _upstream_repo_paths(manifest)
    if problem:
        return FAIL, problem
    content = None
    if content_dir is not None:
        content = (
            content_dir
            if isinstance(content_dir, ContentLayout)
            else ContentLayout.local(content_dir)
        )

    from urllib.parse import quote

    from . import netguard

    url = f"{HF_API_ROOT}/{quote(repo, safe='/')}/revision/{commit}?blobs=true"
    try:
        resp = netguard.fetch(url, timeout=timeout, max_bytes=MAX_UPSTREAM_BYTES)
    except netguard.FetchError as e:
        if e.status is not None:
            return SKIP, (
                f"upstream {repo}@{commit[:12]} could not be read: HTTP {e.status} — "
                "claim unverified"
            )
        return SKIP, f"could not reach huggingface.co to check {repo}@{commit[:12]}: {e}"
    except Exception as e:  # noqa: BLE001 — inability to check is a skip, not a crash
        return SKIP, f"upstream check could not run: {e}"

    try:
        data = json.loads(resp.body)
    except (ValueError, UnicodeDecodeError):
        return SKIP, "upstream returned a response that is not JSON"
    if not isinstance(data, dict):
        return SKIP, "upstream returned an unrecognized response"
    got_sha = data.get("sha")
    if isinstance(got_sha, str) and got_sha and got_sha != commit:
        return FAIL, (f"upstream says revision {commit[:12]} is {got_sha[:12]} — wrong commit")
    siblings = data.get("siblings")
    if not isinstance(siblings, list):
        return SKIP, "upstream response has no file list"
    upstream_files: dict[str, dict] = {}
    for sibling in siblings:
        if not isinstance(sibling, dict):
            continue
        name = sibling.get("rfilename")
        if isinstance(name, str) and name:
            upstream_files[name] = sibling

    problems: list[str] = []
    unhashed: list[str] = []
    for repo_path, f in mapping.items():
        sibling = upstream_files.get(repo_path)
        if sibling is None:
            problems.append(f"not in upstream: {repo_path}")
            continue
        lfs = sibling.get("lfs")
        up_size = None
        if (
            isinstance(lfs, dict)
            and isinstance(lfs.get("size"), int)
            and not isinstance(lfs.get("size"), bool)
        ):
            up_size = lfs["size"]
        elif isinstance(sibling.get("size"), int) and not isinstance(sibling.get("size"), bool):
            up_size = sibling["size"]
        if up_size is not None and up_size != f["size"]:
            problems.append(f"size differs: {repo_path} (upstream {up_size}, manifest {f['size']})")
            continue
        if isinstance(lfs, dict) and isinstance(lfs.get("sha256"), str):
            if lfs["sha256"].lower() != f["sha256"]:
                problems.append(f"sha256 differs: {repo_path}")
            continue
        blob_id = sibling.get("blobId")
        if (
            not isinstance(blob_id, str)
            or not re.fullmatch(r"[0-9a-f]{40}", blob_id)
            or content is None
        ):
            unhashed.append(repo_path)
            continue
        try:
            target = content.path_for(str(f["path"]))
            got = _git_blob_sha1(target, f["size"])
        except Exception as e:  # noqa: BLE001 — unreadable local file is a failure here
            problems.append(f"could not hash {f['path']} for its upstream blob id: {e}")
            continue
        if got != blob_id:
            problems.append(
                f"git blob id differs: {repo_path} (upstream {blob_id[:12]}, local {got[:12]})"
            )

    if problems:
        shown = "; ".join(problems[:5])
        if len(problems) > 5:
            shown += f" (+{len(problems) - 5} more)"
        return FAIL, shown
    if unhashed:
        listed = ", ".join(unhashed[:3])
        if len(unhashed) > 3:
            listed += f" (+{len(unhashed) - 3} more)"
        return WARN, (
            f"matched huggingface.co/{repo}@{commit[:12]} for "
            f"{len(mapping) - len(unhashed)} file(s); {len(unhashed)} non-LFS file(s) "
            f"matched by size only ({listed}) — pass the content directory to verify "
            "their git blob ids"
        )
    return PASS, f"{len(mapping)} file(s) match huggingface.co/{repo}@{commit[:12]}"


# --- the suite ------------------------------------------------------------------


def run_checks(
    manifest: dict,
    *,
    content_dir: Path | None = None,
    content_layout: ContentLayout | None = None,
    torrent_file: str | Path | None = None,
    check_webseeds: bool = True,
    check_upstream: bool = True,
    tofu: bool = False,
    accept_new_key: bool = False,
    allow_private_webseeds: bool = False,
    content_verified: bool = False,
    allow_pickle: bool = False,
    tofu_source: str | None = None,
) -> Report:
    """Run the full check suite. Available inputs decide depth:

    content_dir     deep per-file checks (formats, sizes, symlinks) and every
                    signed hash, because a format check is not a digest
    content_layout  the same, with an explicit path mapping and symlink policy
                    (a local payload directory or an HF cache snapshot);
                    overrides ``content_dir`` when provided
    content_verified  the caller already hashed the payload (``get`` and the
                    web node do this on the bytes they just accepted), so the
                    digest check is recorded as a pass instead of re-reading
                    several GB
    torrent_file    btih/btmh + file-list cross-check against the signed manifest
    check_webseeds  live range/size probes of the availability floor
    check_upstream  compare the signed upstream revision with Hugging Face's
                    commit metadata (skipped when no upstream is claimed)

    ``tofu`` runs the pin check on the publisher key, so a substituted key is a
    FAIL and not just a valid signature by somebody else. Callers that are only
    inspecting a local catalog pass ``tofu=False`` deliberately (pinning on a
    CI box would make its pin store the trust root); anything that verifies
    downloaded content should pass ``tofu=True``. ``accept_new_key`` is the
    user's explicit "yes, that rotation is genuine" and is meaningless without
    ``tofu``.
    """
    files = manifest.get("files", [])
    content = content_layout
    if content is None and content_dir is not None:
        content = ContentLayout.local(Path(content_dir))
    report = Report(
        model_id=manifest.get("modelId", "?"),
        revision=manifest.get("revision", "?"),
        generated_at=fsutil.reproducible_timestamp(),
    )

    # 1. signature — the trust root. Freshness failures are raised only after
    # the signature and body checks passed; they belong to the next check.
    c = report.add(Check("signature", "Manifest signature is valid"))
    fresh = report.add(
        Check("freshness", "Manifest version is current (not expired or rolled back)")
    )
    try:
        res = mf.verify_manifest(
            manifest, tofu=tofu, accept_new_key=accept_new_key, tofu_source=tofu_source
        )
        c.status = PASS
        c.detail = f"signed by {res['publisher']} ({res['keyId']})"
        if res.get("tofu") == "rotated":
            c.detail += "; accepted a changed key (--accept-new-key)"
        if res.get("version") is None:
            fresh.status = SKIP
            fresh.detail = "manifest carries no version/expires (pre-freshness manifest)"
        else:
            fresh.status = PASS
            fresh.detail = f"version {res['version']}, expires {res['expires']}"
            if tofu:
                fresh.detail += "; rollback guard active"
            else:
                fresh.detail += "; pin/rollback store not consulted"
    except mf.FreshnessError as e:
        # verify_manifest checks the signature and self-consistency before
        # expiry or the rollback high-water mark, so the signature itself is
        # valid even though this release is refused.
        c.status = PASS
        pub = (manifest.get("publisher") or {}).get("org", "?")
        pubkey = (manifest.get("publisher") or {}).get("pubkey")
        try:
            kid = mf.key_id(pubkey) if isinstance(pubkey, str) and pubkey else "?"
        except Exception:  # noqa: BLE001
            kid = "?"
        c.detail = f"signed by {pub} ({kid})"
        fresh.status, fresh.detail = FAIL, str(e)
    except Exception as e:  # noqa: BLE001
        c.status, c.detail = FAIL, str(e)
        fresh.status, fresh.detail = SKIP, "manifest did not verify"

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
    report.add(_check_exec_risk(manifest, allow_pickle=allow_pickle))
    report.add(_check_payload_paths(files, content))
    report.checks.extend(_check_deep_formats(files, content))
    report.add(_check_sizes(files, content))
    report.add(_check_chat_template(files, content))
    # Every signed hash, plus nothing unlisted inside the tree. This is the
    # check an endorsement asserts, and it used to live only in `get`, so
    # `verify --content` could report a clean sheet without reading a byte.
    report.add(_check_payload_digest(manifest, content, verified=content_verified))

    # 7. torrent consistency
    c = report.add(Check("torrent-match", "Torrent matches the signed manifest (btih)"))
    if torrent_file is None:
        c.status, c.detail = SKIP, "no torrent file provided"
    else:
        try:
            c.status, c.detail = check_torrent_matches(torrent_file, manifest)
        except Exception as e:  # noqa: BLE001 — a mismatch or a bad file, never a crash
            c.status, c.detail = FAIL, str(e)

    # 8. upstream revision binding
    c = report.add(Check("upstream-match", "Signed files match the claimed upstream revision"))
    if not check_upstream:
        c.status, c.detail = SKIP, "upstream check disabled"
    elif not manifest.get("upstream"):
        c.status, c.detail = SKIP, "no upstream revision claimed"
    else:
        try:
            c.status, c.detail = check_upstream_matches(manifest, content)
        except Exception as e:  # noqa: BLE001 — a check that cannot run is a skip
            c.status, c.detail = SKIP, f"upstream check could not run: {e}"

    # 9. webseed floor
    c = report.add(Check("webseed-floor", "Webseeds serve the payload with Range support"))
    ws = manifest.get("webseeds") or []
    if not check_webseeds:
        c.status, c.detail = SKIP, f"{len(ws)} webseed(s) — probing disabled"
    elif not ws:
        c.status, c.detail = (
            FAIL,
            (
                "no webseeds — a swarm with no webseed has no floor. A publisher-run "
                "seeder can still serve this pack, but nothing here can check that, "
                "and a public catalog is a promise that someone can"
            ),
        )
    else:
        first = sorted(files, key=lambda f: f["path"])[0]
        notes, status = [], PASS
        for root in ws:
            s, d = probe_webseed(
                root,
                first["path"],
                first["size"],
                allow_private=allow_private_webseeds,
            )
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

    return hashlib.sha256(rfc8785.dumps([{"id": i, "status": s} for i, s in pairs])).hexdigest()[
        :16
    ]


def _no_dup_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ChecksError(f"duplicate JSON key {key!r} in verification report")
        out[key] = value
    return out


def load_report_dict(text: str) -> dict:
    """Parse a verification report's JSON, rejecting duplicate keys.

    Verification reports arrive with a pack, so the text is untrusted:
    ``{"fail": 0, "fail": 3}`` would otherwise let whichever key comes last
    rewrite the summary. Callers that only *display* a report use this too, so
    the UI and the gate read the same bytes the same way.
    """
    try:
        d = json.loads(text, object_pairs_hook=_no_dup_keys)
    except ValueError as e:
        raise ChecksError(f"verification report is not valid JSON: {e}") from e
    if not isinstance(d, dict):
        raise ChecksError("verification report is not a JSON object")
    return d


def report_from_dict(d: dict | str) -> Report:
    """Build a Report from its dict — or from the JSON text of one.

    Files written before duplicate-key rejection existed are unaffected: they
    were canonical JSON.
    """
    if isinstance(d, str):
        d = load_report_dict(d)
    if not isinstance(d, dict):
        raise ChecksError("verification report is not a JSON object")
    r = Report(
        model_id=d.get("modelId", "?"),
        revision=d.get("revision", "?"),
        generated_at=d.get("generatedAt", ""),
    )
    for c in d.get("checks", []):
        if not isinstance(c, dict):
            raise ChecksError("verification report check entry is not an object")
        r.checks.append(Check(**c))
    return r


def is_symlink_free(path: Path) -> bool:
    """Guard for pack sources: no symlinks anywhere under path."""
    path = Path(path)
    if path.is_file():
        return not path.is_symlink()
    return all(not p.is_symlink() for p in path.rglob("*"))
