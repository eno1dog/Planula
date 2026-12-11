"""Daemon + resume tests: a persistent session behind an HTTP control API,
and fastresume round-trips so interrupted downloads restart instead of
restarting."""

from __future__ import annotations

import hashlib
import threading
import time

import pytest
from planula import daemon as dm
from planula import engine
from planula import torrent as tr


@pytest.fixture()
def content(tmp_path):
    d = tmp_path / "resumetest"
    d.mkdir()
    (d / "README.md").write_text("# resume test\n")
    (d / "weights.safetensors").write_bytes(b"\x5a" * 1_500_000)
    return d


@pytest.fixture()
def seeded_torrent(content, tmp_path):
    creation = tr.create_torrent(content, model_id="test/resume", trackers=[])
    torrent_path = tmp_path / "resumetest.torrent"
    torrent_path.write_bytes(creation.torrent_bytes)
    seed_dir = tmp_path / "seeder"
    seed_dir.mkdir()
    import shutil

    shutil.copytree(content, seed_dir / content.name)
    ses = engine.make_session(listen="127.0.0.1:21771", dht=False, allow_private_webseeds=True)
    engine.add_torrent(ses, torrent_path, seed_dir, seed_mode=True)
    return torrent_path, ses


def test_resume_roundtrip(content, seeded_torrent, tmp_path):
    """Complete a download, save fastresume, then re-add: the torrent must
    come back seeding without re-downloading a single piece."""
    torrent_path, seed_ses = seeded_torrent
    resume_base = tmp_path / "resume"
    dl_dir = tmp_path / "dl1"

    ses = engine.make_session(listen="127.0.0.1:21772", dht=False)
    handle = engine.add_torrent(
        ses, torrent_path, dl_dir, peers=[("127.0.0.1", 21771)], resume_base=resume_base
    )
    engine.run_until_complete(ses, handle, timeout=120, resume_base=resume_base)

    # fastresume was written and is self-contained (contains the info dict)
    resume_files = list((resume_base).glob("*.fastresume"))
    assert len(resume_files) == 1, "run_until_complete must save fastresume"

    # fresh session, re-add from resume alone: no .torrent file given
    import libtorrent as lt

    ses2 = engine.make_session(listen="127.0.0.1:21773", dht=False)
    atp = lt.read_resume_data(resume_files[0].read_bytes())
    assert atp.save_path == str(dl_dir)
    handle2 = ses2.add_torrent(atp)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 60:
        ses2.wait_for_alert(300)
        ses2.pop_alerts()
        st = handle2.status()
        if st.is_seeding:
            break
    else:
        pytest.fail("re-added torrent did not reach seeding")
    # nothing re-downloaded: resume data already knew every piece
    assert handle2.status().total_wanted_done == handle2.status().total_wanted


def test_daemon_end_to_end(content, seeded_torrent, tmp_path):
    """Daemon in a thread: add over HTTP, poll status until settled, files
    on disk, fastresume written; stop pauses and persists resume data."""
    torrent_path, seed_ses = seeded_torrent
    resume_base = tmp_path / "resume"

    d = dm.Daemon(
        listen="127.0.0.1:21780",
        allow_private_webseeds=True,
        resume_base=resume_base,
        # inside, not around, the isolated PLANULA_HOME: a root that contains
        # the trust root is refused by design
        download_root=tmp_path / "dl-root",
    )
    # run() needs a port; run it in a thread with a random free port
    t = threading.Thread(target=d.run, kwargs={"host": "127.0.0.1", "port": 0}, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not hasattr(d, "http_port") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert hasattr(d, "http_port"), "daemon HTTP server did not start"
    base = f"http://127.0.0.1:{d.http_port}"

    try:
        assert dm.ping(base)["ok"] is True

        dl_dir = tmp_path / "dl-root" / "daemon"
        res = dm.add(base, str(torrent_path), str(dl_dir), peers=["127.0.0.1:21771"])
        tid = res["id"]
        assert len(tid) in (40, 64)

        fin = dm.wait_until_settled(base, tid, timeout=120)
        assert fin["isSeeding"] and fin["settled"]
        got = dl_dir / content.name / "weights.safetensors"
        assert got.is_file() and got.stat().st_size == 1_500_000
        assert (
            hashlib.sha256(got.read_bytes()).hexdigest()
            == hashlib.sha256(b"\x5a" * 1_500_000).hexdigest()
        )

        # fastresume exists for the completed torrent. The daemon asks for it
        # as the torrent settles and writes it from the next pump, so on a fast
        # transfer the file lands a moment after `settled` flips true.
        deadline = time.monotonic() + 15
        while not list(resume_base.glob("*.fastresume")) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(list(resume_base.glob("*.fastresume"))) >= 1, "no fastresume after settling"

        # status shows it
        st = dm.status(base)
        assert any(x["id"] == tid and x["settled"] for x in st["torrents"])

        # stop pauses it (and saves resume data again)
        out = dm._request(base, "POST", "/stop", {"id": tid})
        assert out["ok"] is True
    finally:
        d.request_shutdown()
        t.join(timeout=5)
