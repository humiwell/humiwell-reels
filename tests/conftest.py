"""No test may ever write the robots' real state files (a test once overwrote state/youtube.json on 10 Dec 2026)."""
import pytest

import reels.common as common
import shorts.store as store
import linkedin.store as lstore
import tiktok.store as tstore


@pytest.fixture(autouse=True)
def _private_state_files(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "youtube.json")
    monkeypatch.setattr(tstore, "STATE_FILE", tmp_path / "tiktok.json")
    monkeypatch.setattr(lstore, "STATE_FILE", tmp_path / "linkedin.json")
    monkeypatch.setattr(common, "STATE_FILE", tmp_path / "state.json")
