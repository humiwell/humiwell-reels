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


def test_backfill_loops_until_nothing_new(monkeypatch):
    import shorts.__main__ as M
    state = {"batches": {}}
    uploads = iter(["2026-11-12", "2026-11-13"])

    def fake_run(cfg, y, manifests, problems, log=print):
        # Every lane in the span (pick leaves out lanes that are off); out-of-span batches left out.
        assert set(manifests) == {"2026-11-12", "2026-11-13", "th-2026-11-12"}
        assert y["dry_run"] is False and y["start_date"] == "2026-11-12"
        k = next(uploads, None)
        if k:
            state["batches"][k] = {"video_id": "v" + k}
        return 0
    monkeypatch.setattr(M, "run", fake_run)
    monkeypatch.setattr(store, "load", lambda: state)
    monkeypatch.setattr(M.pick, "plan", lambda *a, **k: [])
    man = {"2026-11-12": {}, "2026-11-13": {}, "2026-12-20": {}, "th-2026-11-12": {}}
    logs = []
    assert M.backfill({}, {"privacy": "public"}, man, [], "2026-11-12..2026-12-06", log=logs.append,
                      sleep=lambda s: None) == 0
    assert "v2026-11-12" == state["batches"]["2026-11-12"]["video_id"]
    assert M.backfill({}, {}, man, [], "bad", log=logs.append) == 1
