"""Shared test fixtures: isolate every test from the real user home.

Tests must never read or write ~/.planula (keys, TOFU pins, fastresume) or
the real HF cache — otherwise one run poisons the next (e.g. stale
fastresume claiming pieces are complete at paths that no longer exist).
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "planula-home"
    home.mkdir()
    monkeypatch.setenv("PLANULA_HOME", str(home))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    yield home
