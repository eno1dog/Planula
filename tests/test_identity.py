"""Structure and tokenizer cards: the check that survives a doubt about hashes."""

from __future__ import annotations

import struct

import pytest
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


def _safetensors(path, tensors):
    """A safetensors header with the given (name, shape) tensors and no data."""
    import json

    header = {
        name: {"dtype": "F16", "shape": shape, "data_offsets": [0, 0]} for name, shape in tensors
    }
    blob = json.dumps(header).encode()
    path.write_bytes(struct.pack("<Q", len(blob)) + blob)


def _tokenizer(path, vocab, merges=()):
    import json

    path.write_text(json.dumps({"model": {"type": "BPE", "vocab": vocab, "merges": list(merges)}}))


def test_a_safetensors_pack_reads_its_tokenizer_neighbour(tmp_path):
    d = tmp_path / "m"
    d.mkdir()
    _safetensors(d / "model.safetensors", [("w", [2, 2])])
    _tokenizer(d / "tokenizer.json", {"a": 0, "b": 1}, ["a b"])
    card = identity.card_for(d)[0]
    assert card["tokenizerScheme"] == "hf-json-v1"
    assert card["tokenizerFrom"] == "tokenizer.json"


def test_cards_digest_binds_structure_and_refuses_errors(tmp_path):
    a = tmp_path / "a.gguf"
    b = tmp_path / "b.gguf"
    a.write_bytes(_gguf("qwen2", ["a", "b"]))
    b.write_bytes(_gguf("llama", ["a", "b"]))
    ca = {"file": "m.gguf", **identity.card(a)}
    cb = {"file": "m.gguf", **identity.card(b)}
    assert identity.cards_digest([ca]) != identity.cards_digest([cb])
    # directory order does not change the digest
    assert identity.cards_digest([ca, cb]) == identity.cards_digest([cb, ca])
    with pytest.raises(identity.IdentityError):
        identity.cards_digest([{"file": "m.gguf", "error": "truncated"}])


def test_cards_for_manifest_reads_only_signed_model_files(tmp_path):
    model = tmp_path / "packet"
    model.mkdir()
    (model / "model.gguf").write_bytes(_gguf("llama"))
    _safetensors(model / "model.safetensors", [("w", [2, 2])])
    _tokenizer(model / "tokenizer.json", {"a": 0, "b": 1}, ["a b"])
    # an unrelated model in the same download root must not join the card
    other = tmp_path / "other"
    other.mkdir()
    (other / "other.gguf").write_bytes(_gguf("qwen2"))
    manifest = {
        "files": [
            {"path": "packet/model.gguf"},
            {"path": "packet/model.safetensors"},
            {"path": "packet/tokenizer.json"},
        ]
    }
    cards = identity.cards_for_manifest(manifest, tmp_path)
    assert sorted(c["file"] for c in cards) == [
        "packet/model.gguf",
        "packet/model.safetensors",
    ]
    assert all(c["tokenizerDigest"] for c in cards)


def test_cards_for_manifest_ignores_unsigned_tokenizer(tmp_path):
    model = tmp_path / "packet"
    model.mkdir()
    _safetensors(model / "model.safetensors", [("w", [2, 2])])
    _tokenizer(model / "tokenizer.json", {"a": 0, "b": 1}, ["a b"])
    manifest = {"files": [{"path": "packet/model.safetensors"}]}
    cards = identity.cards_for_manifest(manifest, tmp_path)
    assert cards[0]["tokenizerDigest"] is None


def test_a_swapped_vocabulary_in_safetensors_is_visible(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
        _safetensors(d / "model.safetensors", [("w", [2, 2])])
    _tokenizer(a / "tokenizer.json", {"a": 0, "b": 1}, ["a b"])
    _tokenizer(b / "tokenizer.json", {"a": 0, "c": 2}, ["a b"])
    verdict = identity.compare(identity.card_for(a), identity.card_for(b))
    assert verdict["structure"] == "same"
    assert verdict["tokenizer"] == "different"


def test_two_container_spellings_are_unknown_not_different(tmp_path):
    """A GGUF and a tokenizer.json are different encodings of one vocabulary.

    Saying "different" there would be a false fact, so the comparison declines.
    """
    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(_gguf("qwen2", ["a", "b"]))
    d = tmp_path / "d"
    d.mkdir()
    _safetensors(d / "m.gguf-safe.safetensors", [("w", [2, 2])])
    _tokenizer(d / "tokenizer.json", {"a": 0, "b": 1})
    left = identity.card_for(gguf)
    left[0]["file"] = "m.safetensors"
    right = identity.card_for(d)
    right[0]["file"] = "m.safetensors"
    verdict = identity.compare(left, right)
    assert verdict["tokenizer"] == "unknown"


def test_two_single_files_are_paired_by_hand_not_by_name(tmp_path):
    a = tmp_path / "a.gguf"
    b = tmp_path / "b.gguf"
    a.write_bytes(_gguf("qwen2", ["a", "b"]))
    b.write_bytes(_gguf("qwen2", ["a", "b"]))
    verdict = identity.compare(identity.card_for(a), identity.card_for(b))
    assert verdict["structure"] == "same"
    assert verdict["tokenizer"] == "same"


def test_a_renamed_directory_is_unknown_not_different(tmp_path):
    """Four files on each side with nothing in common is "not compared"."""
    a, b = tmp_path / "a", tmp_path / "b"
    for d, stem in ((a, "one"), (b, "two")):
        d.mkdir()
        for n in (1, 2):
            (d / f"{stem}-{n}.gguf").write_bytes(_gguf("qwen2"))
    verdict = identity.compare(identity.card_for(a), identity.card_for(b))
    assert verdict["structure"] == "unknown"
    assert verdict["tokenizer"] == "unknown"
