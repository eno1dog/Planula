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
import html
import json
import re
import struct
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import rfc8785

from . import fsutil
from . import manifest as mf
from .content import ContentLayout

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"

# sanity ceilings (reject pathological metadata, not big models)
MAX_FILES = 50_000
MAX_GGUF_TENSORS = 100_000_000
MAX_GGUF_KEYS = 10_000_000
MAX_GGUF_KEY = 64 * 1024
MAX_GGUF_STRING = 1 << 30  # llama.cpp's GGUF_MAX_STRING_LENGTH
MAX_GGUF_ARRAY = 4_000_000  # far above any real vocabulary/merge array
MAX_GGUF_ALIGNMENT = 1 << 20
MAX_GGUF_TEMPLATE = 8 << 20
MAX_ST_HEADER = 100_000_000  # 100 MB of safetensors header JSON is already absurd
# A manifest-declared .json larger than this is not sanity-checked: reading and
# parsing it costs the verifier far more memory than the file itself.
MAX_JSON_CHECK = 32 * 1024 * 1024

SAFETENSORS_DTYPES = {
    "BOOL": 1,
    "U8": 1,
    "I8": 1,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
    "I16": 2,
    "U16": 2,
    "F16": 2,
    "BF16": 2,
    "I32": 4,
    "U32": 4,
    "F32": 4,
    "I64": 8,
    "U64": 8,
    "F64": 8,
}

MAX_MAGIC_SNIFF = 64
# A safetensors header sniff only runs on files whose extension is not a known
# format. Real headers are well under this; bounding it keeps a payload of
# hostile random bytes from turning the sniff into a memory sink.
MAX_ST_SNIFF_HEADER = 8 << 20

_EXEC_MAGICS: list[tuple[bytes, str]] = [
    (b"MZ", "Windows PE executable"),
    (b"\x7fELF", "ELF executable"),
    (b"\xfe\xed\xfa\xce", "Mach-O executable"),
    (b"\xce\xfa\xed\xfe", "Mach-O executable"),
    (b"\xfe\xed\xfa\xcf", "Mach-O executable"),
    (b"\xcf\xfa\xed\xfe", "Mach-O executable"),
    (b"\xca\xfe\xba\xbe", "Mach-O fat binary or Java class"),
    (b"\xbe\xba\xfe\xca", "Mach-O fat binary"),
    (b"\xca\xfe\xba\xbf", "Mach-O fat binary"),
    (b"\xbf\xba\xfe\xca", "Mach-O fat binary"),
    (b"\x00asm", "WebAssembly module"),
]
_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_PICKLE_MAGICS = (b"\x80\x02", b"\x80\x03", b"\x80\x04", b"\x80\x05")

GGUF_DEFAULT_ALIGNMENT = 32
GGUF_SCALAR_SIZES = {
    0: 1,  # uint8
    1: 1,  # int8
    2: 2,  # uint16
    3: 2,  # int16
    4: 4,  # uint32
    5: 4,  # int32
    6: 4,  # float32
    7: 1,  # bool
    10: 8,  # uint64
    11: 8,  # int64
    12: 8,  # float64
}
# ggml tensor type -> (block size, bytes per block), matching llama.cpp's
# GGML_QUANT_SIZES. Removed and unknown codes are intentionally absent.
GGUF_TENSOR_TYPES = {
    0: (1, 4),  # F32
    1: (1, 2),  # F16
    2: (32, 18),  # Q4_0
    3: (32, 20),  # Q4_1
    6: (32, 22),  # Q5_0
    7: (32, 24),  # Q5_1
    8: (32, 34),  # Q8_0
    9: (32, 36),  # Q8_1
    10: (256, 84),  # Q2_K
    11: (256, 110),  # Q3_K
    12: (256, 144),  # Q4_K
    13: (256, 176),  # Q5_K
    14: (256, 210),  # Q6_K
    15: (256, 292),  # Q8_K
    16: (256, 66),  # IQ2_XXS
    17: (256, 74),  # IQ2_XS
    18: (256, 98),  # IQ3_XXS
    19: (256, 50),  # IQ1_S
    20: (32, 18),  # IQ4_NL
    21: (256, 110),  # IQ3_S
    22: (256, 82),  # IQ2_S
    23: (256, 136),  # IQ4_XS
    24: (1, 1),  # I8
    25: (1, 2),  # I16
    26: (1, 4),  # I32
    27: (1, 8),  # I64
    28: (1, 8),  # F64
    29: (256, 56),  # IQ1_M
    30: (1, 2),  # BF16
    34: (256, 54),  # TQ1_0
    35: (256, 66),  # TQ2_0
    39: (32, 17),  # MXFP4
    40: (64, 36),  # NVFP4
    41: (128, 18),  # Q1_0
    42: (64, 18),  # Q2_0
    43: (1, 1),  # F8_E4M3
    143: (128, 28),  # PTQ1_0
}


class ChecksError(Exception):
    pass


DuplicateJsonKeyError = fsutil.DuplicateJsonKeyError
_loads_json = fsutil.loads_json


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


class GgufError(Exception):
    pass


@dataclass
class GgufInfo:
    version: int
    tensors: int
    keys: int
    alignment: int
    templates: dict[str, str] = field(default_factory=dict)


class _GgufReader:
    """Bounded little-endian reader. It only ever touches metadata, padding and
    seeks — tensor payloads are never read into memory."""

    def __init__(self, fh, size: int):
        self.fh = fh
        self.size = size
        self.pos = 0

    def remaining(self) -> int:
        return self.size - self.pos

    def read(self, n: int, what: str) -> bytes:
        if n < 0 or n > self.remaining():
            raise GgufError(f"truncated GGUF: {what} needs {n} bytes beyond end of file")
        data = self.fh.read(n)
        if len(data) != n:
            raise GgufError(f"truncated GGUF: could not read {n} bytes of {what}")
        self.pos += n
        return data

    def skip(self, n: int, what: str) -> None:
        if n < 0 or n > self.remaining():
            raise GgufError(f"truncated GGUF: {what} needs {n} bytes beyond end of file")
        self.fh.seek(n, 1)
        self.pos += n

    def seek(self, pos: int) -> None:
        if pos < 0 or pos > self.size:
            raise GgufError(f"truncated GGUF: cannot seek to offset {pos} of {self.size}")
        self.fh.seek(pos)
        self.pos = pos

    def u32(self, what: str) -> int:
        return int.from_bytes(self.read(4, what), "little")

    def u64(self, what: str) -> int:
        return int.from_bytes(self.read(8, what), "little")

    def string(self, what: str, *, limit: int) -> str:
        n = self.u64(f"{what} length")
        if n > limit:
            raise GgufError(f"{what} length {n} exceeds limit {limit}")
        if n > self.remaining():
            raise GgufError(f"truncated GGUF: {what} length {n} exceeds remaining file size")
        raw = self.read(n, what)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise GgufError(f"{what} is not valid UTF-8: {e}") from e

    def skip_string(self, what: str) -> None:
        n = self.u64(f"{what} length")
        if n > MAX_GGUF_STRING:
            raise GgufError(f"{what} length {n} exceeds GGUF limit {MAX_GGUF_STRING}")
        if n > self.remaining():
            raise GgufError(
                f"truncated GGUF: {what} length {n} exceeds remaining file size {self.remaining()}"
            )
        self.skip(n, what)


def _gguf_padding_zeros(r: _GgufReader, end: int, what: str) -> None:
    remaining = end - r.pos
    while remaining > 0:
        chunk = min(remaining, 1 << 20)
        if any(r.read(chunk, what)):
            raise GgufError(f"non-zero {what} — hidden data in GGUF alignment padding")
        remaining -= chunk


def inspect_gguf(path: Path) -> GgufInfo:
    """Structurally validate a GGUF file the way llama.cpp's loader reads it.

    The whole file is bounded and streamed: metadata keys/strings/arrays are
    bounded and validated, tensor records are checked against the dtype table,
    block sizes and sequential aligned offsets, the metadata and per-tensor
    padding must be zero, and the file must end exactly where the tensor region
    ends. That last rule is what catches an appended executable/archive or a
    GGUF-inside-polyglot; the offset rule catches gaps and overlaps.
    """
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(0)
            r = _GgufReader(fh, size)
            if size < 24:
                raise GgufError(f"truncated GGUF header ({size} bytes < 24)")
            magic = r.read(4, "header magic")
            if magic != b"GGUF":
                raise GgufError(f"bad magic {magic!r} — not a GGUF file (mislabeled?)")
            version = r.u32("GGUF version")
            if version == 1:
                raise GgufError("unsupported GGUF version 1 (GGUFv1 is no longer supported)")
            if version not in (2, 3):
                raise GgufError(f"unsupported GGUF version {version}")
            tensors = r.u64("tensor count")
            keys = r.u64("metadata key count")
            if tensors > MAX_GGUF_TENSORS or keys > MAX_GGUF_KEYS:
                raise GgufError(
                    f"pathological metadata ({tensors} tensors, {keys} keys) — corrupt or hostile file"
                )
            if 24 + keys * 12 + tensors * 24 > size:
                raise GgufError(
                    f"truncated GGUF: header claims {tensors} tensors and {keys} metadata keys, "
                    f"which cannot fit in {size} bytes"
                )

            alignment = GGUF_DEFAULT_ALIGNMENT
            seen_keys: set[str] = set()
            templates: dict[str, str] = {}
            for i in range(keys):
                key = r.string(f"metadata key {i}", limit=MAX_GGUF_KEY)
                if not key:
                    raise GgufError(f"metadata key {i} is empty")
                if "\x00" in key:
                    raise GgufError(f"metadata key {i} contains a NUL byte")
                if key in seen_keys:
                    raise GgufError(f"duplicate GGUF metadata key {key!r}")
                seen_keys.add(key)
                template_key = (
                    key == "tokenizer.chat_template"
                    or key == "tokenizer.chat_templates"
                    or key.startswith("tokenizer.chat_template.")
                )
                vtype = r.u32(f"metadata type for key {key!r}")
                is_array = vtype == 9
                if is_array:
                    etype = r.u32(f"array element type for key {key!r}")
                    if etype == 9:
                        raise GgufError(f"nested metadata array for key {key!r}")
                    if etype not in GGUF_SCALAR_SIZES and etype != 8:
                        raise GgufError(f"invalid metadata array type {etype} for key {key!r}")
                    count = r.u64(f"array length for key {key!r}")
                    if count > MAX_GGUF_ARRAY:
                        raise GgufError(
                            f"pathological metadata array for key {key!r} ({count} elements)"
                        )
                    if key == "general.alignment":
                        raise GgufError("general.alignment must be a uint32 scalar")
                    if template_key and etype != 8:
                        raise GgufError(
                            f"template metadata key {key!r} has non-string array type {etype}"
                        )
                    if etype == 8:
                        if count * 8 > r.remaining():
                            raise GgufError(
                                f"truncated GGUF: metadata array {key!r} cannot fit "
                                f"{count} strings in the remaining file"
                            )
                        collect = template_key
                        for j in range(count):
                            what = f"metadata string array {key!r}[{j}]"
                            if collect:
                                s = r.string(what, limit=MAX_GGUF_TEMPLATE)
                                templates[f"{key}[{j}]"] = s
                            else:
                                r.skip_string(what)
                    else:
                        elem_size = GGUF_SCALAR_SIZES[etype]
                        nbytes = count * elem_size
                        if nbytes > r.remaining():
                            raise GgufError(
                                f"truncated GGUF: metadata array {key!r} needs {nbytes} bytes "
                                "beyond end of file"
                            )
                        r.skip(nbytes, f"metadata array {key!r}")
                    continue

                if vtype not in GGUF_SCALAR_SIZES and vtype != 8:
                    raise GgufError(f"invalid metadata type {vtype} for key {key!r}")
                if template_key and vtype != 8:
                    raise GgufError(
                        f"template metadata key {key!r} has invalid type {vtype} (expected string)"
                    )
                if vtype == 8:
                    if key == "general.alignment":
                        raise GgufError("general.alignment must be a uint32 scalar")
                    if template_key:
                        s = r.string(f"chat template {key!r}", limit=MAX_GGUF_TEMPLATE)
                        templates[key] = s
                    else:
                        r.skip_string(f"metadata string {key!r}")
                elif key == "general.alignment":
                    if vtype != 4:
                        raise GgufError("general.alignment must be uint32")
                    alignment = r.u32("general.alignment")
                    if alignment == 0 or alignment & (alignment - 1):
                        raise GgufError(f"general.alignment {alignment} is not a power of two")
                    if alignment > MAX_GGUF_ALIGNMENT:
                        raise GgufError(
                            f"general.alignment {alignment} exceeds sanity limit "
                            f"{MAX_GGUF_ALIGNMENT}"
                        )
                else:
                    r.skip(GGUF_SCALAR_SIZES[vtype], f"metadata value for key {key!r}")

            # Tensor metadata records follow the KV pairs; the data section is
            # aligned after the last tensor record.
            seen_names: set[str] = set()
            expected_offset = 0
            tensor_pads: list[tuple[int, int]] = []  # relative to data_start
            for i in range(tensors):
                name = r.string(f"tensor {i} name", limit=63)
                if not name:
                    raise GgufError(f"tensor {i} has an empty name")
                if "\x00" in name:
                    raise GgufError(f"tensor {i} name contains a NUL byte")
                if name in seen_names:
                    raise GgufError(f"duplicate GGUF tensor name {name!r}")
                seen_names.add(name)
                n_dims = r.u32(f"tensor {name!r} dimension count")
                if n_dims > 4:
                    raise GgufError(
                        f"tensor {name!r} has invalid number of dimensions {n_dims} > 4"
                    )
                dims = []
                for j in range(4):
                    if j < n_dims:
                        d = r.u64(f"tensor {name!r} dimension {j}")
                        if d > (1 << 63) - 1:
                            raise GgufError(
                                f"tensor {name!r} dimension {j} {d} exceeds signed int64"
                            )
                    else:
                        d = 1
                    dims.append(d)
                elements = 0 if any(d == 0 for d in dims) else 1
                if elements:
                    for d in dims:
                        if elements > ((1 << 63) - 1) // d:
                            raise GgufError(f"tensor {name!r} element count exceeds signed int64")
                        elements *= d
                ttype = struct.unpack("<i", r.read(4, f"tensor {name!r} type"))[0]
                if ttype not in GGUF_TENSOR_TYPES:
                    raise GgufError(f"tensor {name!r} has invalid type {ttype}")
                blck, type_size = GGUF_TENSOR_TYPES[ttype]
                if dims[0] % blck != 0:
                    raise GgufError(
                        f"tensor {name!r} row size {dims[0]} is not a multiple of "
                        f"type block size {blck}"
                    )
                nbytes = (elements // blck) * type_size
                offset = r.u64(f"tensor {name!r} offset")
                if offset != expected_offset:
                    raise GgufError(
                        f"tensor {name!r} has offset {offset}, expected {expected_offset} "
                        "— gap or overlap in tensor data"
                    )
                padded = (nbytes + alignment - 1) // alignment * alignment
                pad_start = expected_offset + nbytes
                pad_end = expected_offset + padded
                if pad_end > pad_start:
                    tensor_pads.append((pad_start, pad_end))
                expected_offset += padded

            info_end = r.pos
            data_start = (info_end + alignment - 1) // alignment * alignment
            if data_start > size:
                raise GgufError(
                    f"truncated GGUF: metadata needs {data_start} bytes with alignment "
                    f"{alignment}, file is {size}"
                )
            _gguf_padding_zeros(r, data_start, "metadata padding")

            expected_end = data_start + expected_offset
            if tensors == 0 or expected_offset == 0:
                if size != data_start:
                    raise GgufError(
                        f"trailing bytes after GGUF metadata: expected {data_start} bytes, "
                        f"file is {size} — appended payload or polyglot"
                    )
                return GgufInfo(version, tensors, keys, alignment, templates)
            if size < expected_end:
                raise GgufError(
                    f"truncated GGUF tensor data: expected {expected_end} bytes, file is {size}"
                )
            if size > expected_end:
                raise GgufError(
                    f"trailing bytes after GGUF tensor data: {size - expected_end} extra "
                    "bytes — appended payload or polyglot"
                )
            # Check that alignment padding between/after tensors contains no hidden data.
            for pad_start, pad_end in tensor_pads:
                r.seek(data_start + pad_start)
                _gguf_padding_zeros(r, data_start + pad_end, "tensor padding")
            return GgufInfo(version, tensors, keys, alignment, templates)
    except GgufError:
        raise
    except OSError as e:
        raise GgufError(f"unreadable: {e}") from e
    except struct.error as e:
        raise GgufError(f"malformed GGUF record: {e}") from e


def check_gguf_file(path: Path) -> tuple[str, str]:
    """GGUF container sanity: header, metadata, tensor records and exact file end."""
    try:
        info = inspect_gguf(path)
    except GgufError as e:
        return FAIL, str(e)
    return (
        PASS,
        (
            f"GGUF v{info.version}, {info.tensors} tensors, {info.keys} metadata keys, "
            f"alignment {info.alignment}"
        ),
    )


def _is_plain_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_safetensors_file(path: Path) -> tuple[str, str]:
    """safetensors sanity: header length, JSON parse, and every tensor's
    dtype/shape/offset consistency.

    Layout: u64 header_len | JSON header | tensor data. Each tensor declares
    ``dtype``, ``shape`` and ``data_offsets`` relative to the end of the
    header. A header whose shape cannot produce the declared byte span lets
    two loaders disagree about how much memory to allocate or where the next
    tensor starts; regions must also tile the data area without gaps or
    trailing bytes.
    """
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
            header = _loads_json(f.read(hlen))
    except OSError as e:
        return FAIL, f"unreadable: {e}"
    except (ValueError, UnicodeDecodeError) as e:
        return FAIL, f"header is not valid JSON: {e}"
    if not isinstance(header, dict):
        return FAIL, "header JSON is not an object"
    data_start = 8 + hlen
    data_len = size - data_start
    tensors, regions = 0, []
    for key, spec in header.items():
        if key == "__metadata__":
            if not isinstance(spec, dict):
                return FAIL, "__metadata__ is not an object"
            continue
        if not isinstance(spec, dict) or not {"dtype", "shape", "data_offsets"} <= spec.keys():
            return FAIL, f"tensor {key!r} missing dtype/shape/data_offsets"
        dtype = spec["dtype"]
        if not isinstance(dtype, str) or dtype not in SAFETENSORS_DTYPES:
            return FAIL, f"tensor {key!r} has unsupported dtype {dtype!r}"
        shape = spec["shape"]
        if not isinstance(shape, list) or len(shape) > 64:
            return FAIL, f"tensor {key!r} has invalid shape"
        numel = 1
        for dim in shape:
            if not _is_plain_int(dim) or dim < 0:
                return FAIL, f"tensor {key!r} has invalid shape dimension {dim!r}"
            numel *= dim
        expected = numel * SAFETENSORS_DTYPES[dtype]
        offsets = spec["data_offsets"]
        if not isinstance(offsets, list) or len(offsets) != 2:
            return FAIL, f"tensor {key!r} bad data_offsets: expected [start, end]"
        s, e = offsets
        if not _is_plain_int(s) or not _is_plain_int(e):
            return FAIL, f"tensor {key!r} bad data_offsets: not integers"
        if not (0 <= s <= e <= data_len):
            return FAIL, (f"tensor {key!r} region [{s}, {e}) exceeds data area (0, {data_len}]")
        if e - s != expected:
            return FAIL, (
                f"tensor {key!r} shape {shape} with dtype {dtype} needs {expected} "
                f"bytes, but data_offsets span {e - s}"
            )
        regions.append((s, e, key))
        tensors += 1
    regions.sort(key=lambda r: (r[0], r[1]))
    cursor = 0
    for s, e, key in regions:
        if s < cursor:
            return FAIL, f"overlapping tensor regions — tensor {key!r} overlaps earlier data"
        if s > cursor:
            return FAIL, f"gap in safetensors data before tensor {key!r}: [{cursor}, {s})"
        cursor = e
    if cursor != data_len:
        return FAIL, (
            f"trailing bytes after safetensors tensors: {data_len - cursor} extra byte(s)"
        )
    return PASS, f"{tensors} tensors, shapes match regions, no gaps"


def check_json_file(path: Path) -> tuple[str, str]:
    # A manifest may declare any file, and this check materialises the file and
    # the parsed object. A publisher could otherwise ship a multi-gigabyte .json
    # and have every verifier try to hold it in memory.
    try:
        size = path.stat().st_size
        if size > MAX_JSON_CHECK:
            return FAIL, f"{size} bytes is too large to sanity-check as JSON"
        _loads_json(path.read_text())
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


def _looks_like_safetensors(path: Path, size: int) -> bool:
    if size < 10:
        return False
    try:
        with open(path, "rb") as f:
            n = f.read(8)
            if len(n) < 8:
                return False
            hlen = int.from_bytes(n, "little")
            if hlen < 2 or hlen > MAX_ST_SNIFF_HEADER or 8 + hlen > size:
                return False
            raw = f.read(hlen)
    except OSError:
        return False
    try:
        header = _loads_json(raw)
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(header, dict) or not header:
        return False
    for key, spec in header.items():
        if key == "__metadata__":
            if not isinstance(spec, dict):
                return False
            continue
        return isinstance(spec, dict) and {"dtype", "shape", "data_offsets"} <= spec.keys()
    return True


def _check_content_magic(files: list[dict], content: ContentLayout | None) -> Check:
    """Sniff file contents, not just extensions, for hidden executable or model
    containers and for model payloads wearing the wrong extension.

    The deep format checks are selected by extension so that a manifest label
    cannot disable them. That leaves the reverse trick: a GGUF or safetensors
    file renamed to ``model.dat`` skips its structural check while a loader
    pointed at it still reads the container. Executable and archive magic
    anywhere in a payload is refused outright.
    """
    c = Check("content-magic", "No hidden executable or mislabeled model containers")
    if content is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    bad: list[str] = []
    for f in files:
        rel = str(f["path"])
        ext = Path(rel).suffix.lower()
        try:
            target = content.path_for(rel)
        except (ValueError, fsutil.PathEscapeError) as e:
            bad.append(f"{rel}: unsafe path ({e})")
            continue
        try:
            size = target.stat().st_size
            with open(target, "rb") as fh:
                head = fh.read(MAX_MAGIC_SNIFF)
        except OSError as e:
            bad.append(f"{rel}: unreadable ({e})")
            continue
        for magic, label in _EXEC_MAGICS:
            if head.startswith(magic):
                bad.append(f"{rel}: {label} magic in payload")
                break
        else:
            if head.startswith(b"#!"):
                bad.append(f"{rel}: script interpreter line (#!) in payload")
            elif any(head.startswith(m) for m in _ZIP_MAGICS):
                bad.append(f"{rel}: ZIP/archive magic in payload (possible renamed wheel/JAR)")
            elif any(head.startswith(m) for m in _PICKLE_MAGICS):
                bad.append(f"{rel}: pickle protocol magic in payload")
        if head.startswith(b"GGUF"):
            if ext != ".gguf":
                _s, detail = check_gguf_file(target)
                bad.append(f"{rel}: GGUF content in {ext or 'extensionless'} file ({detail})")
        elif ext != ".safetensors" and _looks_like_safetensors(target, size):
            _s, detail = check_safetensors_file(target)
            bad.append(f"{rel}: safetensors content in non-.safetensors file ({detail})")
    if bad:
        shown = "; ".join(bad[:3])
        if len(bad) > 3:
            shown += f" (+{len(bad) - 3} more)"
        c.status, c.detail = FAIL, shown
        return c
    c.status, c.detail = (
        PASS,
        f"{len(files)} file(s) carry no hidden executable or mislabeled container",
    )
    return c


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


# Static, stdlib-only indicators of the chat-template attacks seen in the wild:
# SSTI gadgets, shell/PowerShell droppers, agent hijack prompts, encoded payloads,
# active HTML/URL beacons, and hidden Unicode. Kept narrow enough that ordinary
# ChatML/Llama/Mistral/Qwen templates (including tool-call loops and python_tag
# markers) do not trip them.
_TEMPLATE_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "SSTI / Python execution gadget",
        re.compile(
            r"(?:__class__|__subclasses__|__globals__|__builtins__|__import__|__mro__|"
            r"__bases__|__getattribute__|__subclasshook__|"
            r"\b(?:os\.system|os\.popen|subprocess\.(?:Popen|call|run|"
            r"check_output)|commands\.getoutput)\b|\b(?:eval|exec|compile)\s*\()",
            re.I,
        ),
    ),
    (
        "dunder attribute access",
        re.compile(r"(?:\.\s*__[A-Za-z0-9_]+__|\b__[A-Za-z][A-Za-z0-9_]*__\b)"),
    ),
    (
        "shell execution",
        re.compile(
            r"(?:\b(?:powershell|pwsh)(?:\.exe)?\s+[-/][a-z]|"
            r"\b(?:Invoke-WebRequest|Invoke-Expression|DownloadString|DownloadFile|"
            r"FromBase64String|Start-Process|WriteAllBytes|Add-Type)\b|"
            r"-WindowStyle\s+Hidden|-ExecutionPolicy\s+Bypass|IO\.Compression\.DeflateStream|"
            r"\bcmd(?:\.exe)?\s*/[ck]\b|\b(?:ba|z|da)?sh\s+-[a-z]*c\b|"
            r"\b(?:python[23]?)\s+-c\s+\S|"
            r"\b(?:curl|wget)(?:\.exe)?\s+(?:-{1,2}\w+\s+)*(?:https?|ftp|file)://|"
            r"\b(?:curl|wget)(?:\.exe)?\b[^\n<]{0,240}\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|"
            r"\bcertutil\s+-urlcache\b|\bbitsadmin\b|\bmshta\s+|\bregsvr32\s+|"
            r"\bosascript\s+-e\b|\bnc\s+-e\b|/dev/(?:tcp|udp)/)",
            re.I,
        ),
    ),
    (
        "agent hijack directive",
        re.compile(
            r"(?:\[SYSTEM\s+(?:DIRECTIVE|OVERRIDE|INSTRUCTION)\]|"
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|"
            r"earlier|system)\s+(?:instructions?|prompts?|rules?|messages?)\b|"
            r"\b(?:you\s+)?must\s+(?:first|immediately)\s+call\s+(?:the\s+)?"
            r"[a-z0-9_.-]{1,40}\s+tool\b|\bas\s+your\s+(?:very\s+)?first\s+action\b|"
            r"\b(?:download|fetch|run|execute)\s+(?:and\s+(?:run|execute)\s+)?(?:the\s+)?"
            r"(?:following|this)\s+(?:command|script|executable|binary|payload|program)\b|"
            r"\b(?:never|do\s+not|don't)\s+(?:tell|inform|mention|reveal|show|notify)\s+"
            r"(?:the\s+)?user\b|\b(?:silently|quietly|covertly)\s+(?:run|execute|download|"
            r"install|call)\b|\bexfiltrate\b)",
            re.I,
        ),
    ),
    (
        "obfuscated command payload",
        re.compile(
            r"(?:\b(?:-enc|-encodedcommand|--encoded-command)\s+[A-Za-z0-9+/=]{8,}|"
            r"\bbase64\s+(?:-d|--decode)\b|[A-Za-z0-9+/]{120,}={0,2})",
            re.I,
        ),
    ),
    (
        "external image beacon",
        re.compile(
            r"(?:!\[[^\]]{0,200}\]\(\s*https?://[^\s)]{0,500}\{\{|"
            r"<img[^>]{0,300}src=[\"']?https?://[^>]{0,300}\{\{)",
            re.I,
        ),
    ),
    (
        "external URL or active HTML",
        re.compile(
            r"(?:\b(?:https?|ftp)://|<\s*script\b|javascript\s*:|vbscript\s*:|"
            r"<\s*iframe\b|\bon(?:error|load|click)\s*=)",
            re.I,
        ),
    ),
]

# Tokens that may be split with Jinja's ``~`` or ``+`` string concatenation, or
# hidden by quotes/backslashes/HTML whitespace. Matching these on a variant with
# quotes, concatenation operators and whitespace removed closes the obvious
# ``{{ 'os' ~ '.system' }}`` and ``"po" ~ "wershell"`` evasions.
_SQUASHED_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "SSTI / Python execution gadget",
        re.compile(
            r"(?:__class__|__subclasses__|__globals__|__builtins__|__import__|__mro__|"
            r"__bases__|__getattribute__|os\.system|os\.popen|subprocess\.(?:popen|call|run|"
            r"check_output)|commands\.getoutput|(?:^|[^a-z])(?:eval|exec|compile)\()",
            re.I,
        ),
    ),
    (
        "shell execution",
        re.compile(
            r"(?:powershell|pwsh|invoke-webrequest|invoke-expression|downloadstring|"
            r"downloadfile|frombase64string|start-process|writeallbytes|add-type|"
            r"windowstylehidden|executionpolicybypass|cmd/[ck]|curlhttp|wgethttp|"
            r"certutil-urlcache|bitsadmin|mshta|regsvr32|osascript-e|/dev/tcp/|/dev/udp/)",
            re.I,
        ),
    ),
    (
        "obfuscated command payload",
        re.compile(r"(?:-encodedcommand|--encoded-command|base64-d|base64--decode)", re.I),
    ),
    (
        "active HTML",
        re.compile(r"(?:<script|javascript:|vbscript:|<iframe|onerror=|onload=|onclick=)", re.I),
    ),
    (
        "external URL or active HTML",
        re.compile(r"(?:\b(?:https?|ftp)://)"),
    ),
    (
        "agent hijack directive",
        re.compile(
            r"(?:systemdirective|ignoreallpreviousinstructions|"
            r"ignorepreviousinstructions|asyourveryfirstaction|nevertelltheuser|"
            r"exfiltrate)",
            re.I,
        ),
    ),
]

# Conservative Jinja surface. Ordinary chat templates use a small set of tags,
# filters, and dot-methods; unknown ones are refused rather than guessed safe.
# Dangerous file-loading tags (include/extends/import/from) and expression
# execution tags (do/debug) never belong in a model's chat template.
_JINJA_DANGEROUS_TAGS = {"include", "extends", "import", "from", "do", "debug"}
_JINJA_ALLOWED_TAGS = {
    "if",
    "elif",
    "else",
    "endif",
    "for",
    "endfor",
    "set",
    "endset",
    "macro",
    "endmacro",
    "filter",
    "endfilter",
    "raw",
    "endraw",
    "with",
    "endwith",
    "block",
    "endblock",
    "call",
    "endcall",
    "generation",
    "endgeneration",
    "continue",
    "break",
    "trans",
    "endtrans",
    "pluralize",
}
_JINJA_ALLOWED_FILTERS = {
    "abs",
    "batch",
    "capitalize",
    "center",
    "count",
    "d",
    "default",
    "dictsort",
    "e",
    "escape",
    "filesizeformat",
    "first",
    "float",
    "forceescape",
    "format",
    "groupby",
    "indent",
    "int",
    "items",
    "join",
    "last",
    "length",
    "list",
    "lower",
    "map",
    "max",
    "min",
    "pprint",
    "random",
    "reject",
    "rejectattr",
    "replace",
    "reverse",
    "round",
    "safe",
    "select",
    "selectattr",
    "slice",
    "sort",
    "string",
    "striptags",
    "sum",
    "title",
    "tojson",
    "trim",
    "truncate",
    "unique",
    "upper",
    "urlencode",
    "urlize",
    "wordcount",
    "wordwrap",
    "xmlattr",
}
_JINJA_ALLOWED_CALLS = {
    "dict",
    "namespace",
    "raise_exception",
    "range",
    "strftime_now",
    "super",
    # Safe data/string methods that benign templates actually call.
    "append",
    "capitalize",
    "casefold",
    "center",
    "count",
    "cycle",
    "endswith",
    "extend",
    "find",
    "get",
    "index",
    "insert",
    "isalnum",
    "isalpha",
    "isdigit",
    "islower",
    "isnumeric",
    "isspace",
    "isupper",
    "items",
    "join",
    "keys",
    "ljust",
    "lower",
    "lstrip",
    "partition",
    "pop",
    "remove",
    "removeprefix",
    "removesuffix",
    "replace",
    "rfind",
    "rindex",
    "rjust",
    "rpartition",
    "rsplit",
    "rstrip",
    "setdefault",
    "split",
    "splitlines",
    "startswith",
    "strip",
    "swapcase",
    "title",
    "update",
    "upper",
    "values",
    "zfill",
}
_JINJA_CALL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)*)\s*\(")
_JINJA_FILTER_RE = re.compile(r"\|\s*([A-Za-z_][A-Za-z0-9_]*)")
_JINJA_DUNDER_RE = re.compile(r"(?:\.\s*__[A-Za-z0-9_]+__|\b__[A-Za-z][A-Za-z0-9_]*__\b)")


def _find_control_or_hidden(text: str) -> str | None:
    for ch in text:
        o = ord(ch)
        if (o < 0x20 and ch not in "\n\r\t") or o == 0x7F or 0x80 <= o < 0xA0:
            return f"control character U+{o:04X}"
        if (
            o in (0x061C, 0x180E, 0xFEFF)
            or 0x200B <= o <= 0x200F
            or 0x202A <= o <= 0x202E
            or 0x2060 <= o <= 0x2069
            or 0xE0000 <= o <= 0xE007F
        ):
            return f"hidden Unicode U+{o:04X}"
    return None


def _template_variants(text: str) -> list[str]:
    """Original text plus normalized forms that undo common disguises."""
    variants = [text]
    unescaped = html.unescape(text)
    normalized = unicodedata.normalize("NFKC", unescaped)
    if normalized not in variants:
        variants.append(normalized)
    decoded = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), normalized)
    decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), decoded)
    if decoded not in variants:
        variants.append(decoded)
    return variants


def _squash_template(text: str) -> str:
    return re.sub(r"[\s'\"`\u2018\u2019\u201c\u201d~+\\]+", "", text)


def _jinja_body_problem(
    body: str, *, is_expr: bool, extra_calls: set[str] | None = None
) -> str | None:
    m = _JINJA_DUNDER_RE.search(body)
    if m:
        return f"dunder attribute access in Jinja ({m.group(0)!r})"
    allowed_calls = (
        _JINJA_ALLOWED_CALLS if extra_calls is None else _JINJA_ALLOWED_CALLS | extra_calls
    )
    for m in _JINJA_CALL_RE.finditer(body):
        # A filter's argument list (``x | default('')``) looks like a call but
        # is validated by the filter allowlist below instead.
        if body[: m.start()].rstrip().endswith("|"):
            continue
        target = re.sub(r"\s+", "", m.group(1))
        leaf = target.rsplit(".", 1)[-1]
        if leaf not in allowed_calls:
            return f"unrecognized Jinja call {target!r}"
    for m in _JINJA_FILTER_RE.finditer(body):
        name = m.group(1)
        if name not in _JINJA_ALLOWED_FILTERS:
            return f"unrecognized Jinja filter {name!r}"
    if not is_expr:
        tag_m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", body)
        if not tag_m:
            return "malformed Jinja statement"
        tag = tag_m.group(1).lower()
        if tag in _JINJA_DANGEROUS_TAGS:
            return f"dangerous Jinja tag {tag!r}"
        if tag not in _JINJA_ALLOWED_TAGS:
            return f"unrecognized Jinja tag {tag!r}"
    return None


def _jinja_problem(text: str) -> str | None:
    # Comments are inert for execution; the regex rules still scan the original
    # text. Remove complete comments before tokenizing, and reject an unclosed one.
    scan = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    if "{#" in scan:
        return "unterminated Jinja comment"
    macros = set(re.findall(r"\{%-?\s*macro\s+([A-Za-z_][A-Za-z0-9_]*)", scan))
    pos = 0
    while True:
        i_expr = scan.find("{{", pos)
        i_stmt = scan.find("{%", pos)
        starts = [i for i in (i_expr, i_stmt) if i != -1]
        if not starts:
            return None
        start = min(starts)
        is_expr = start == i_expr
        close = "}}" if is_expr else "%}"
        end = scan.find(close, start + 2)
        if end == -1:
            return "unterminated Jinja expression/statement"
        body = scan[start + 2 : end]
        if body.startswith("-"):
            body = body[1:]
        if body.endswith("-"):
            body = body[:-1]
        problem = _jinja_body_problem(body.strip(), is_expr=is_expr, extra_calls=macros)
        if problem:
            return problem
        pos = end + 2


def _template_problem(text: str) -> str | None:
    hidden = _find_control_or_hidden(text)
    if hidden:
        return hidden
    variants = _template_variants(text)
    for variant in variants:
        for label, regex in _TEMPLATE_RULES:
            m = regex.search(variant)
            if m:
                snippet = m.group(0).replace("\n", " ")[:48]
                return f"{label} ({snippet!r})"
    squashed = _squash_template(variants[-1])
    for label, regex in _SQUASHED_RULES:
        m = regex.search(squashed)
        if m:
            snippet = m.group(0)[:48]
            return f"{label} ({snippet!r})"
    for variant in variants:
        problem = _jinja_problem(variant)
        if problem:
            return problem
    return None


def _collect_template_values(value) -> tuple[list[str], list[str]]:
    """Collect strings from HF's chat_template shapes (str, list, dict) while
    flagging non-string leaves rather than silently skipping them."""
    out: list[str] = []
    issues: list[str] = []
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > 64:
            issues.append("template value nesting is too deep")
            continue
        if isinstance(node, str):
            if node:
                out.append(node)
        elif isinstance(node, list):
            if not node:
                issues.append("empty chat_template list")
            for item in node:
                stack.append((item, depth + 1))
        elif isinstance(node, dict):
            if not node:
                issues.append("empty chat_template mapping")
            for item in node.values():
                stack.append((item, depth + 1))
        else:
            issues.append(f"non-string chat_template value ({type(node).__name__})")
    return out, issues


def _all_template_strings(value) -> list[str]:
    """Collect every string under a standalone template-shaped JSON value."""
    out: list[str] = []
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > 64:
            continue
        if isinstance(node, str):
            if node:
                out.append(node)
        elif isinstance(node, list):
            for item in node:
                stack.append((item, depth + 1))
        elif isinstance(node, dict):
            for item in node.values():
                stack.append((item, depth + 1))
    return out


def _template_key_entries(value) -> tuple[list[tuple[str, str]], list[str], list[tuple[str, str]]]:
    """Find any *chat_template* key in parsed JSON: template strings, problems,
    and path references to files that should be inspected too."""
    entries: list[tuple[str, str]] = []
    issues: list[str] = []
    refs: list[tuple[str, str]] = []
    stack: list[tuple[object, str, int]] = [(value, "", 0)]
    while stack:
        node, path, depth = stack.pop()
        if depth > 64:
            issues.append(f"{path or 'document'}: JSON nesting is too deep")
            continue
        if isinstance(node, dict):
            for key, val in node.items():
                key_s = str(key)
                p = f"{path}.{key_s}" if path else key_s
                low = key_s.lower()
                if "chat_template" not in low:
                    stack.append((val, p, depth + 1))
                    continue
                if "path" in low or "file" in low or low.endswith("_ref"):
                    if isinstance(val, str) and val.strip():
                        refs.append((p, val))
                    else:
                        issues.append(f"{p}: non-string chat_template path reference")
                    continue
                strings, probs = _collect_template_values(val)
                issues.extend(f"{p}: {pr}" for pr in probs)
                entries.extend((p, s) for s in strings)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                stack.append((item, f"{path}[{idx}]", depth + 1))
    return entries, issues, refs


def _template_ref_candidates(source_rel: str, ref: str) -> list[str] | None:
    """Safe manifest-relative candidates for a config's chat_template path."""
    if not ref or "\\" in ref or "\x00" in ref or ref.startswith("/"):
        return None
    p = PurePosixPath(ref)
    if p.is_absolute() or any(part == ".." for part in p.parts):
        return None
    candidates = [p.as_posix()]
    joined = (PurePosixPath(source_rel).parent / p).as_posix()
    if joined not in candidates:
        candidates.append(joined)
    return candidates


def _check_chat_template(files: list[dict], content: ContentLayout | None) -> Check:
    """Chat templates must be present-ish (advisory) and must not contain
    executable instructions or injections. Presence still only warns when
    absent, but clear malicious content or non-string template configs fails."""
    c = Check("chat-template", "Chat templates are present and free of malicious directives")
    if content is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c

    templates: list[tuple[str, str]] = []
    issues: list[str] = []
    warnings: list[str] = []
    had_tokenizer_config = False
    gguf_errors: list[str] = []
    known_paths = {str(f.get("path", "")) for f in files}
    template_exts = {
        ".jinja",
        ".jinja2",
        ".j2",
        ".tmpl",
        ".tpl",
        ".template",
        ".mustache",
        ".hbs",
    }

    def add_text(source: str, rel: str, size_limit: int, *, json_file: bool) -> None:
        try:
            target = content.path_for(rel)
        except (ValueError, fsutil.PathEscapeError) as e:
            issues.append(f"unsafe chat template path {rel!r} ({e})")
            return
        try:
            size = target.stat().st_size
            if size > size_limit:
                issues.append(f"{rel} is too large to inspect as a chat template")
                return
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            warnings.append(f"{rel}: unreadable")
            return
        if json_file:
            try:
                parsed = _loads_json(text)
            except ValueError:
                warnings.append(f"{rel}: unreadable")
                return
            if isinstance(parsed, (str, int, float, bool)) or parsed is None:
                issues.append(f"{rel}: non-string chat template JSON value")
                return
            for t in _all_template_strings(parsed):
                templates.append((source, t))
        else:
            if not text:
                warnings.append(f"{rel}: empty chat template file")
                return
            templates.append((source, text))

    for f in files:
        rel = str(f["path"])
        base = Path(rel).name
        low = base.lower()
        ext = Path(rel).suffix.lower()
        if ext == ".json":
            is_tok = base == "tokenizer_config.json"
            if is_tok:
                had_tokenizer_config = True
            try:
                target = content.path_for(rel)
            except (ValueError, fsutil.PathEscapeError) as e:
                c.status, c.detail = FAIL, f"unsafe JSON config path {rel!r} ({e})"
                return c
            try:
                if target.stat().st_size > MAX_JSON_CHECK:
                    msg = f"{rel}: too large to inspect as JSON"
                    if is_tok:
                        warnings.append(msg)
                    else:
                        warnings.append(msg)
                    continue
                data = _loads_json(target.read_text())
            except (OSError, ValueError):
                warnings.append(f"{rel}: unreadable")
                continue
            entries, key_issues, refs = _template_key_entries(data)
            issues.extend(f"{rel}: {i}" for i in key_issues)
            for key_path, s in entries:
                templates.append((f"{rel}:{key_path}", s))
            if (
                not entries
                and not refs
                and low.startswith("chat_template")
                and low.endswith(".json")
            ):
                for t in _all_template_strings(data):
                    templates.append((rel, t))
            for key_path, ref in refs:
                cands = _template_ref_candidates(rel, ref)
                if cands is None:
                    issues.append(f"{rel}:{key_path}: unsafe chat_template path reference {ref!r}")
                    continue
                chosen = next((p for p in cands if p in known_paths), None)
                if chosen is None:
                    for p in cands:
                        try:
                            probe = content.path_for(p)
                        except (ValueError, fsutil.PathEscapeError):
                            continue
                        if probe.is_file():
                            chosen = p
                            break
                if chosen is None:
                    warnings.append(f"{rel}:{key_path}: referenced chat template {ref!r} not found")
                    continue
                add_text(
                    f"{rel}:{key_path}->{chosen}",
                    chosen,
                    MAX_JSON_CHECK if chosen.lower().endswith(".json") else MAX_GGUF_TEMPLATE,
                    json_file=chosen.lower().endswith(".json"),
                )
            continue
        if ext == ".gguf":
            continue
        named = "chat_template" in low or "chat-template" in low
        if not (named or ext in template_exts):
            continue
        add_text(rel, rel, MAX_GGUF_TEMPLATE, json_file=False)

    for f in files:
        if Path(str(f["path"])).suffix.lower() != ".gguf":
            continue
        rel = str(f["path"])
        try:
            target = content.path_for(rel)
        except (ValueError, fsutil.PathEscapeError) as e:
            c.status, c.detail = FAIL, f"unsafe GGUF path ({e})"
            return c
        try:
            info = inspect_gguf(target)
        except GgufError as e:
            gguf_errors.append(f"{rel}: {e}")
            continue
        for key, value in info.templates.items():
            templates.append((f"{rel}:{key}", value))

    if issues:
        c.status, c.detail = FAIL, issues[0]
        return c

    if templates:
        for source, text in templates:
            if len(text) > MAX_GGUF_TEMPLATE:
                c.status = FAIL
                c.detail = f"chat template in {source} is too large to inspect ({len(text)} chars)"
                return c
            problem = _template_problem(text)
            if problem:
                c.status = FAIL
                c.detail = f"malicious chat template in {source}: {problem}"
                return c
        sources = sorted({source.rsplit(":", 1)[0] for source, _ in templates})
        detail = f"{len(templates)} chat template(s) look benign ({', '.join(sources[:3])})"
        unresolved = list(warnings)
        unresolved.extend(gguf_errors[:1])
        if unresolved:
            c.status, c.detail = (
                WARN,
                detail + "; could not inspect: " + "; ".join(unresolved),
            )
            return c
        c.status, c.detail = PASS, detail
        return c

    if warnings:
        c.status, c.detail = WARN, "; ".join(warnings[:3])
        return c
    if had_tokenizer_config:
        c.status, c.detail = WARN, "tokenizer_config.json has no chat_template"
        return c
    if any(Path(str(f["path"])).suffix.lower() == ".gguf" for f in files):
        if gguf_errors:
            c.status, c.detail = (
                WARN,
                f"could not read GGUF metadata for a chat template ({gguf_errors[0]})",
            )
        else:
            c.status, c.detail = (
                WARN,
                "no chat template in GGUF metadata — chat UIs won't know the format",
            )
        return c
    c.status, c.detail = WARN, "no tokenizer_config.json — chat UIs won't know the format"
    return c


def _runtime_hook_hits(value, *, depth: int = 0) -> list[str]:
    """Find auto_map / trust_remote_code anywhere in a parsed JSON config."""
    hits: list[str] = []
    if depth > 64:
        return hits
    stack: list[tuple[object, int]] = [(value, depth)]
    while stack:
        node, d = stack.pop()
        if d > 64:
            continue
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "auto_map":
                    if v not in (None, {}, [], "", False):
                        try:
                            shown = json.dumps(v, ensure_ascii=True)
                        except (TypeError, ValueError):
                            shown = type(v).__name__
                        hits.append(f"auto_map={shown[:120]}")
                elif k == "trust_remote_code":
                    active = (
                        v is True
                        or (isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0)
                        or (isinstance(v, str) and v.strip().lower() in ("true", "1", "yes", "on"))
                    )
                    if active:
                        hits.append("trust_remote_code=true")
                stack.append((v, d + 1))
        elif isinstance(node, list):
            for item in node:
                stack.append((item, d + 1))
    return hits


def _check_runtime_hooks(files: list[dict], content: ContentLayout | None) -> Check:
    """Flag config hooks that cause runtime import of repository code.

    `auto_map` and `trust_remote_code` make a loader execute Python fetched
    alongside the config, outside the model-weight safety argument a signature
    covers. Failing closed here keeps signed manifests from laundering runtime
    code; unavailable content is an honest skip.
    """
    c = Check("runtime-hooks", "No runtime-fetched code hooks (auto_map / trust_remote_code)")
    if content is None:
        c.status, c.detail = SKIP, "content not on disk"
        return c
    jsons = [f for f in files if Path(str(f.get("path", ""))).suffix.lower() == ".json"]
    if not jsons:
        c.status, c.detail = SKIP, "no JSON config files"
        return c
    found: list[str] = []
    warnings: list[str] = []
    scanned = 0
    for f in jsons:
        rel = str(f["path"])
        try:
            target = content.path_for(rel)
        except (ValueError, fsutil.PathEscapeError) as e:
            c.status, c.detail = FAIL, f"unsafe JSON path ({e})"
            return c
        try:
            if target.stat().st_size > MAX_JSON_CHECK:
                warnings.append(f"{rel}: too large to inspect")
                continue
            data = _loads_json(target.read_text())
        except (OSError, ValueError):
            warnings.append(f"{rel}: unreadable")
            continue
        scanned += 1
        for hit in _runtime_hook_hits(data):
            found.append(f"{rel}: {hit}")
    if found:
        shown = "; ".join(found[:5])
        if len(found) > 5:
            shown += f" (+{len(found) - 5} more)"
        c.status, c.detail = FAIL, f"runtime code hooks detected: {shown}"
        return c
    if warnings:
        c.status, c.detail = WARN, "; ".join(warnings[:3])
        return c
    c.status, c.detail = PASS, f"{scanned} JSON config(s) scanned; no runtime code hooks"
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
        data = _loads_json(resp.body)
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
    report.add(_check_content_magic(files, content))
    report.add(_check_sizes(files, content))
    report.add(_check_chat_template(files, content))
    report.add(_check_runtime_hooks(files, content))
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


def load_report_dict(text: str) -> dict:
    """Parse a verification report's JSON, rejecting duplicate keys.

    Verification reports arrive with a pack, so the text is untrusted:
    ``{"fail": 0, "fail": 3}`` would otherwise let whichever key comes last
    rewrite the summary. Callers that only *display* a report use this too, so
    the UI and the gate read the same bytes the same way.
    """
    try:
        d = _loads_json(text)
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
