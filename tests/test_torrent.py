"""Torrent creation tests: hybrid metadata + reproducible infohashes."""

from __future__ import annotations

import libtorrent as lt
import pytest

from planula import torrent as tr


@pytest.fixture()
def content(tmp_path):
    d = tmp_path / "mymodel"
    d.mkdir()
    (d / "config.json").write_text('{"a": 1}')
    (d / "README.md").write_text("# test model\n")
    sub = d / "shards"
    sub.mkdir()
    (sub / "model-00001.safetensors").write_bytes(b"\x00" * 300_000)
    (sub / "model-00002.safetensors").write_bytes(b"\x01" * 250_000)
    return d


def test_hybrid_torrent(content):
    c = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    ti = lt.torrent_info(c.torrent_bytes)
    ih = ti.info_hashes()
    assert ih.has_v1() and ih.has_v2(), "must be a hybrid v1+v2 torrent"
    assert ti.name() == "mymodel"
    # hybrid torrents add .pad alignment files; count only real files
    st = ti.files()
    real = sum(
        1 for i in range(ti.num_files())
        if not st.file_flags(i) & lt.file_flags_t.flag_pad_file
    )
    assert real == 4
    assert c.info_hash_v1 and len(c.info_hash_v1) == 40
    assert c.info_hash_v2 and len(c.info_hash_v2) == 64


def test_reproducible_infohash(content):
    """Same input bytes must always produce the same torrent (pack twice →
    identical swarm). This is the quant rule: hash the file, not the folder."""
    c1 = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    c2 = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    assert c1.info_hash_v1 == c2.info_hash_v1
    assert c1.info_hash_v2 == c2.info_hash_v2
    assert c1.torrent_bytes == c2.torrent_bytes, "torrent metadata must be byte-identical"


def test_content_change_changes_infohash(content):
    c1 = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    (content / "config.json").write_text('{"a": 2}')
    c2 = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    assert c1.info_hash_v2 != c2.info_hash_v2


def test_webseeds_do_not_change_infohash(content):
    c1 = tr.create_torrent(content, model_id="test/mymodel", trackers=[])
    c2 = tr.create_torrent(
        content, model_id="test/mymodel", trackers=[],
        webseeds=["https://mirror.example.com/mymodel/"],
    )
    assert c1.info_hash_v1 == c2.info_hash_v1, "url-list is outside info dict"
    assert c1.info_hash_v2 == c2.info_hash_v2
    assert "ws=" in c2.magnet


def test_magnet_format(content):
    c = tr.create_torrent(content, model_id="test/mymodel")
    assert c.magnet.startswith("magnet:?xt=urn:btih:")
    assert "xt=urn:btmh:1220" in c.magnet
    assert "dn=" in c.magnet and "xl=" in c.magnet
    assert "tr=" in c.magnet


def test_piece_size_selection():
    assert tr.piece_size_for(500_000) == 1 << 20
    assert tr.piece_size_for(2 << 30) == 4 << 20
    assert tr.piece_size_for(600 << 30) == 16 << 20  # ≥512 GiB
    assert tr.piece_size_for(2 << 40) == 32 << 20    # ≥1 TiB
    ps = tr.piece_size_for(1)
    assert ps >= 16 * 1024 and ps & (ps - 1) == 0  # power of 2, >= 16 KiB


def test_single_file_torrent(tmp_path):
    f = tmp_path / "model.gguf"
    f.write_bytes(b"\x07" * 100_000)
    c = tr.create_torrent(f, model_id="test/single", trackers=[])
    ti = lt.torrent_info(c.torrent_bytes)
    ih = ti.info_hashes()
    assert ti.name() == "model.gguf"  # flat single-file torrent: name = basename
    assert ti.num_files() == 1  # single files get no padding entries
    assert ti.size_on_disk() == 100_000
    assert ti.files().file_path(0) == "model.gguf"  # stored flat in save path
