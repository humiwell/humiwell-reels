"""test-upload: one batch, always private, never a batch that is already on YouTube."""
import shorts.__main__ as M
from shorts import store


def _run_spy(calls):
    def fake(cfg, y, manifests, problems, log=print):
        calls.append((y, manifests))
        return 0
    return fake


def test_test_upload_forces_private_and_one_batch(monkeypatch):
    calls = []
    monkeypatch.setattr(M, "run", _run_spy(calls))
    monkeypatch.setattr(store, "load", lambda: {"batches": {}})
    man = {"2026-12-01": {"variants": []}, "2026-12-02": {"variants": []}}
    y = {"dry_run": True, "privacy": "public", "start_date": "2026-12-12", "max_age_days": 10}
    assert M.test_upload({}, y, man, [], "2026-12-01", log=lambda *a: None) == 0
    y2, only = calls[0]
    assert y2["privacy"] == "private" and y2["dry_run"] is False and y2["start_date"] == "2026-12-01"
    assert list(only) == ["2026-12-01"]
    assert y["privacy"] == "public"                                  # config itself is not changed


def test_test_upload_refuses_unknown_or_already_uploaded(monkeypatch):
    calls = []
    monkeypatch.setattr(M, "run", _run_spy(calls))
    monkeypatch.setattr(store, "load", lambda: {"batches": {"2026-12-01": {"video_id": "abc"}}})
    man = {"2026-12-01": {"variants": []}}
    assert M.test_upload({}, {}, man, [], "2026-12-01", log=lambda *a: None) == 1
    assert M.test_upload({}, {}, man, [], "nope", log=lambda *a: None) == 1
    assert calls == []
