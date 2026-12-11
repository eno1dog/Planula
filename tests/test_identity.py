"""Structure and tokenizer cards: the check that survives a doubt about hashes."""

from __future__ import annotations

import struct

from planula import identity


def _gguf(arch: str = "llama", tokens: list[str] | None = None) -> bytes:
    """A minimal GGUF with one metadata string and an optional token array."""
    kv = [("general.architecture", arch)]
    out = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, 0)
    body = b""
    count = 0
    for key, value in kv:
        body += struct.pack("<Q", len(key)) + key.encode()
        body += struct.pack("<I", 8)
        body += struct.pack("<Q", len(value)) + value.encode()
        count += 1
    if tokens is not None:
        body += struct.pack("<Q", len("tokenizer.ggml.tokens")) + b"tokenizer.ggml.tokens"
        body += struct.pack("<I", 9)  # array
        body += struct.pack("<I", 8)  # of strings
        body += struct.pack("<Q", len(tokens))
        for t in tokens:
            body += struct.pack("<Q", len(t)) + t.encode()
        count += 1
    return out[:16] + struct.pack("<Q", count) + body


def test_card_reads_structure_and_tokenizer(tmp_path):
    p = tmp_path / "m.gguf"
    p.write_bytes(_gguf("qwen2", ["a", "b", "c"]))
    c = identity.card(p)
    assert c["architecture"] == "qwen2"
    assert c["tensors"] == 0
    assert c["tokenizerArrays"] == 1
    assert len(c["structuralDigest"]) == 64


def test_a_different_architecture_is_a_different_structure(tmp_path):
    a = tmp_path / "a.gguf"
    b = tmp_path / "b.gguf"
    a.write_bytes(_gguf("qwen2"))
    b.write_bytes(_gguf("llama"))
    ca = identity.card(a)
    cb = identity.card(b)
    assert ca["structuralDigest"] != cb["structuralDigest"]
    verdict = identity.compare([{"file": "x", **ca}], [{"file": "x", **cb}])
    assert verdict["structure"] == "different"


def test_the_same_bytes_compare_same(tmp_path):
    a = tmp_path / "a.gguf"
    a.write_bytes(_gguf("qwen2", ["a", "b"]))
    ca = identity.card(a)
    verdict = identity.compare([{"file": "x", **ca}], [{"file": "x", **ca}])
    assert verdict["structure"] == "same"
    assert verdict["tokenizer"] == "same"


def test_a_swapped_vocabulary_is_visible(tmp_path):
    a = tmp_path / "a.gguf"
    b = tmp_path / "b.gguf"
    a.write_bytes(_gguf("qwen2", ["a", "b"]))
    b.write_bytes(_gguf("qwen2", ["a", "c"]))
    ca, cb = identity.card(a), identity.card(b)
    assert ca["structuralDigest"] == cb["structuralDigest"]  # same shapes
    verdict = identity.compare([{"file": "x", **ca}], [{"file": "x", **cb}])
    assert verdict["structure"] == "same"
    assert verdict["tokenizer"] == "different"


def test_a_truncated_file_does_not_hide_the_others(tmp_path):
    (tmp_path / "good.gguf").write_bytes(_gguf("llama"))
    # declares one tensor and then ends: the tensor table is truncated
    (tmp_path / "bad.gguf").write_bytes(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, 0))
    cards = identity.card_for(tmp_path)
    assert {c["file"] for c in cards} == {"good.gguf", "bad.gguf"}
    assert any("error" in c for c in cards)
