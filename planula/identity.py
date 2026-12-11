"""What a file says it is, without trusting a hash or a signature.

A SHA-256 answers "are these the same bytes". It cannot answer "is this the
model I asked for", and when the cryptography is what you are worried about, it
is no answer at all. Two things survive that worry because they are read out of
the container itself:

- the **structure** — every tensor's name, shape and type, plus the declared
  architecture. Two packs of the same model share it; a re-quantised copy
  shares it too, which is the point.
- the **tokenizer** — the vocabulary and merge table. Families do not share a
  BPE vocabulary, so a payload with the right shapes and someone else's
  tokenizer is a substitution that every hash-based check accepts.

Neither proves the weights are the ones that were signed. A different model
with the same architecture and the same tokenizer passes both. What they do is
make a *contradiction* visible at zero cost, which is more than a digest can do
when the digest is the thing in doubt.
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

SCALARS = {
    0: 1,
    1: 1,
    2: 2,
    3: 2,
    4: 4,
    5: 4,
    6: 4,
    7: 1,
    10: 8,
    11: 8,
    12: 8,
}
GGUF_MAGIC = b"GGUF"
TOKENIZER_KEYS = (
    "tokenizer.ggml.tokens",
    "tokenizer.ggml.merges",
    "tokenizer.ggml.token_type",
)


class IdentityError(Exception):
    """The container could not be read far enough to describe it."""


def _read_str(buf, off: int) -> tuple[str, int]:
    if off + 8 > len(buf):
        raise IdentityError("truncated length prefix")
    (n,) = struct.unpack_from("<Q", buf, off)
    off += 8
    if off + n > len(buf):
        raise IdentityError("truncated string")
    return bytes(buf[off : off + n]).decode("utf-8", "replace"), off + n


def _skip_array_body(buf, off: int, etype: int, count: int) -> int:
    """Advance past `count` elements whose header has already been read."""
    size = SCALARS.get(etype)
    if size is not None:
        return off + count * size
    for _ in range(count):
        _, off = _skip(buf, off, etype)
    return off


def _skip(buf, off: int, vtype: int) -> tuple[str, int]:
    """Skip one metadata value. Strings are returned so a tokenizer array can
    be hashed without being held in memory."""
    if vtype == 8:
        return _read_str(buf, off)
    if vtype == 9:
        (etype,) = struct.unpack_from("<I", buf, off)
        off += 4
        (count,) = struct.unpack_from("<Q", buf, off)
        off += 8
        size = SCALARS.get(etype)
        if size is not None:
            return "", off + count * size
        for _ in range(count):
            _, off = _skip(buf, off, etype)
        return "", off
    if vtype not in SCALARS:
        raise IdentityError(f"unknown metadata type {vtype}")
    return "", off + SCALARS[vtype]


def _gguf_card(path: Path) -> dict:
    buf = path.read_bytes() if path.stat().st_size < (1 << 26) else None
    if buf is None:
        # Large files: map instead of reading, the header walk only touches the
        # first megabytes but the tokenizer array can be tens of MB.
        import mmap

        with open(path, "rb") as f:
            buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            return _gguf_walk(buf)
    return _gguf_walk(buf)


def _gguf_walk(buf) -> dict:
    if len(buf) < 24 or bytes(buf[:4]) != GGUF_MAGIC:
        raise IdentityError("not a GGUF file")
    (version,) = struct.unpack_from("<I", buf, 4)
    (ntensors,) = struct.unpack_from("<Q", buf, 8)
    (nkv,) = struct.unpack_from("<Q", buf, 16)
    off = 24
    meta: dict[str, object] = {}
    tok = hashlib.sha256()
    tok_parts = 0
    for _ in range(nkv):
        key, off = _read_str(buf, off)
        (vtype,) = struct.unpack_from("<I", buf, off)
        off += 4
        if key in TOKENIZER_KEYS and vtype == 9:
            (etype,) = struct.unpack_from("<I", buf, off)
            off += 4
            (count,) = struct.unpack_from("<Q", buf, off)
            off += 8
            tok.update(f"{key}:{count}:{etype}".encode())
            if etype == 8:
                for _i in range(count):
                    s, off = _read_str(buf, off)
                    b = s.encode()
                    tok.update(len(b).to_bytes(4, "little"))
                    tok.update(b)
            else:
                off = _skip_array_body(buf, off, etype, count)
            meta["hasTokenizerArrays"] = True
            tok_parts += 1
            continue
        if vtype == 8:
            val, off = _read_str(buf, off)
        elif vtype == 9:
            val, off = _skip(buf, off, vtype)
        elif vtype in SCALARS:
            fmt = {
                1: "<B",
                2: "<H",
                3: "<h",
                4: "<I",
                5: "<i",
                6: "<f",
                7: "<?",
                10: "<Q",
                11: "<q",
                12: "<d",
            }[vtype]
            (val,) = struct.unpack_from(fmt, buf, off)
            off += struct.calcsize(fmt)
        else:
            raise IdentityError(f"unknown metadata type {vtype} for {key!r}")
        if key in (
            "general.architecture",
            "general.name",
            "general.size_label",
            "general.file_type",
            "general.alignment",
        ):
            meta[key] = val

    tensors = []
    params = 0
    types: dict[int, int] = {}
    lines: list[str] = []
    for _ in range(ntensors):
        name, off = _read_str(buf, off)
        (nd,) = struct.unpack_from("<I", buf, off)
        off += 4
        dims = list(struct.unpack_from("<" + "Q" * nd, buf, off))
        off += 8 * nd
        (ttype,) = struct.unpack_from("<I", buf, off)
        off += 4
        (toff,) = struct.unpack_from("<Q", buf, off)
        off += 8
        n = 1
        for d in dims:
            n *= d
        params += n
        types[ttype] = types.get(ttype, 0) + 1
        tensors.append(name)
        lines.append(f"{name}|{','.join(str(d) for d in dims)}|{ttype}")
        del toff

    # The architecture belongs in the digest: two files with no tensors at all
    # would otherwise share a structural digest while declaring different
    # model families.
    lines.append(f"arch:{meta.get('general.architecture')}")
    lines.sort()
    structural = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    return {
        "format": "gguf",
        "ggufVersion": version,
        "architecture": meta.get("general.architecture"),
        "name": meta.get("general.name"),
        "sizeLabel": meta.get("general.size_label"),
        "tensors": ntensors,
        "parameters": params,
        "tensorTypes": {str(k): v for k, v in sorted(types.items())},
        "structuralDigest": structural,
        "tokenizerDigest": tok.hexdigest() if tok_parts else None,
        "tokenizerArrays": tok_parts,
    }


def _safetensors_card(path: Path) -> dict:
    with open(path, "rb") as f:
        (n,) = struct.unpack("<Q", f.read(8))
        if n <= 0 or n > 100_000_000:
            raise IdentityError(f"absurd safetensors header length {n}")
        header = json.loads(f.read(n))
    lines = []
    params = 0
    dtypes = []
    for name, info in header.items():
        if name == "__metadata__":
            continue
        shape = info.get("shape") or []
        dtype = info.get("dtype")
        n_params = 1
        for d in shape:
            n_params *= int(d)
        params += n_params
        dtypes.append(dtype)
        lines.append(f"{name}|{','.join(str(d) for d in shape)}|{dtype}")
    lines.sort()
    return {
        "format": "safetensors",
        "tensors": len(lines),
        "parameters": params,
        "dtypes": sorted({d for d in dtypes if d}),
        "structuralDigest": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
        "tokenizerDigest": None,
    }


def card(path: Path | str) -> dict:
    """Describe one model file. Raises IdentityError if it is neither format."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix == ".gguf":
            return _gguf_card(path)
        if suffix == ".safetensors":
            return _safetensors_card(path)
    except (OSError, ValueError, struct.error) as e:
        raise IdentityError(f"{path.name}: {e}") from e
    raise IdentityError(f"{path.name}: not a GGUF or safetensors file")


def card_for(path: Path | str) -> list[dict]:
    """Every model file in a directory, or the file itself.

    A file that cannot be read is reported as an error entry rather than
    aborting the rest: refusing to describe nine good files because the tenth
    is truncated hides the nine.
    """
    path = Path(path)
    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.suffix.lower() in (".gguf", ".safetensors"))
    else:
        files = [path]
    if not files:
        raise IdentityError(f"{path}: no .gguf or .safetensors files")
    out = []
    for p in files:
        try:
            out.append({"file": p.name, **card(p)})
        except IdentityError as e:
            out.append({"file": p.name, "error": str(e)})
    return out


def compare(a: list[dict], b: list[dict]) -> dict:
    """Do two cards describe the same structure and the same tokenizer?

    A "different" is a fact worth acting on. A "same" is not a proof: two
    fine-tunes of one base share both.
    """
    by_name_a = {c["file"]: c for c in a if "error" not in c}
    by_name_b = {c["file"]: c for c in b if "error" not in c}
    shared = sorted(set(by_name_a) & set(by_name_b))
    out = {
        "sharedFiles": shared,
        "onlyInFirst": sorted(set(by_name_a) - set(by_name_b)),
        "onlyInSecond": sorted(set(by_name_b) - set(by_name_a)),
    }
    if not shared:
        out["structure"] = "different"
        out["tokenizer"] = "unknown"
        return out
    struct = all(
        by_name_a[n]["structuralDigest"] == by_name_b[n]["structuralDigest"] for n in shared
    )
    toks = [
        (by_name_a[n].get("tokenizerDigest"), by_name_b[n].get("tokenizerDigest")) for n in shared
    ]
    toks = [(x, y) for x, y in toks if x and y]
    out["structure"] = "same" if struct else "different"
    if not toks:
        out["tokenizer"] = "unknown"
    else:
        out["tokenizer"] = "same" if all(x == y for x, y in toks) else "different"
    return out
