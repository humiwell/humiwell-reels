"""Which batch and version go to YouTube, and when (fixed clock, UK winter time = UTC)."""
import json
from datetime import datetime, timezone

import pytest

from reels.common import load_config
from shorts import pick, settings

UTC = timezone.utc
T = "2026-12-12"


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def broll(d=T, ids="ABFE"):
    return {"reel": "r", "post_date": d, "caption": "c",
            "variants": [{"id": i, "hook": f"HOOK {i}", "file": f"{d}_{i}.mp4", "length_s": 10} for i in ids]}


def th(d=T):
    m = broll(d, "ABCD")
    m["kind"] = "talking-head"
    return m


def song(d=T):
    return {"kind": "song", "reel": "s", "post_date": d, "caption": "c",
            "variants": [{"id": "A", "hook": "Song", "file": f"{d}_s.mp4", "length_s": 60}]}


def ig(**status):
    return {"variants": {k: {"status": v} for k, v in status.items()}}


POSTED = ig(A="posted", B="posted", F="posted", E="posted")


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def y():
    return settings.youtube_settings({"youtube": {"start_date": "2026-12-01"}})


def write_results(root, key, winner, trusted=True):
    (root / "results").mkdir(exist_ok=True)
    (root / "results" / f"{key}.json").write_text(json.dumps({"winner": winner, "trusted": trusted}))


def test_broll_winner_at_18_on_results_day(cfg, y, tmp_path):
    write_results(tmp_path, T, "F")
    d = pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-15T17:59"), tmp_path)
    assert d.status == "waiting" and d.variant == "F" and d.due_at == at("2026-12-15T18:00")
    d = pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-15T18:20"), tmp_path)
    assert (d.status, d.variant, d.reason) == ("due", "F", "winner from Instagram results")


def test_broll_early_leader(cfg, y, tmp_path):
    write_results(tmp_path, T, "B", trusted=False)
    d = pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-15T18:20"), tmp_path)
    assert d.status == "due" and d.variant == "B" and "early leader" in d.reason


def test_broll_waits_for_results_then_falls_back_to_first_posted(cfg, y, tmp_path):
    posted = ig(A="skipped", B="posted", F="posted", E="posted")
    d = pick.decide(cfg, y, T, broll(), posted, None, at("2026-12-16T18:20"), tmp_path)
    assert d.status == "waiting" and d.variant is None and "results" in d.reason
    # trial + 5 days at 18:00: no results, so the first version Instagram posted (A was skipped, so B)
    d = pick.decide(cfg, y, T, broll(), posted, None, at("2026-12-17T18:05"), tmp_path)
    assert (d.status, d.variant) == ("due", "B") and "first version" in d.reason


def test_results_arriving_late_wait_for_the_next_slot_time(cfg, y, tmp_path):
    write_results(tmp_path, T, "F")
    # results appeared late, it is now 10:00 the next day: not before today's 18:00 slot
    d = pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-16T10:00"), tmp_path)
    assert d.status == "waiting" and d.due_at == at("2026-12-16T18:00")
    assert pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-16T18:00"), tmp_path).status == "due"


def test_talking_head_winner_at_1230_on_trial_plus_3(cfg, y, tmp_path):
    key = f"th-{T}"
    write_results(tmp_path, key, "D")
    posted = ig(A="posted", B="posted", C="posted", D="posted")
    d = pick.decide(cfg, y, key, th(), posted, None, at("2026-12-14T17:30"), tmp_path)
    assert d.status == "waiting" and d.due_at == at("2026-12-15T12:30")
    d = pick.decide(cfg, y, key, th(), posted, None, at("2026-12-15T12:31"), tmp_path)
    assert (d.status, d.variant) == ("due", "D")


def test_song_version_a_same_day_once_posted(cfg, y, tmp_path):
    key = f"song-{T}"
    d = pick.decide(cfg, y, key, song(), ig(A="pending"), None, at("2026-12-12T19:20"), tmp_path)
    assert d.status == "waiting" and "waiting for Instagram" in d.reason
    d = pick.decide(cfg, y, key, song(), ig(A="posted"), None, at("2026-12-12T19:10"), tmp_path)
    assert d.status == "waiting"
    d = pick.decide(cfg, y, key, song(), ig(A="posted"), None, at("2026-12-12T19:20"), tmp_path)
    assert (d.status, d.variant) == ("due", "A")
    d = pick.decide(cfg, y, key, song(), ig(A="skipped"), None, at("2026-12-12T19:20"), tmp_path)
    assert d.status == "skip"


def test_start_date_and_max_age(cfg, tmp_path):
    y = settings.youtube_settings({"youtube": {"start_date": "2026-12-12"}})
    write_results(tmp_path, "2026-12-11", "A")
    d = pick.decide(cfg, y, "2026-12-11", broll("2026-12-11"), POSTED, None, at("2026-12-14T18:30"), tmp_path)
    assert d.status == "skip" and "start_date" in d.reason
    write_results(tmp_path, T, "A")
    d = pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-23T18:30"), tmp_path)
    assert d.status == "skip" and "older than 10 days" in d.reason
    assert pick.decide(cfg, y, T, broll(), POSTED, None, at("2026-12-22T18:30"), tmp_path).status == "due"


def test_never_twice_and_other_states(cfg, y, tmp_path):
    write_results(tmp_path, T, "F")
    now = at("2026-12-15T18:30")
    done = {"status": "uploaded", "video_id": "abc", "url": "https://youtube.com/shorts/abc"}
    assert pick.decide(cfg, y, T, broll(), POSTED, done, now, tmp_path).status == "done"
    # even a strange record with a video id never uploads again
    assert pick.decide(cfg, y, T, broll(), POSTED, {"status": "pending", "video_id": "x"}, now, tmp_path).status == "done"
    assert pick.decide(cfg, y, T, broll(), POSTED, {"status": "uploading"}, now, tmp_path).status == "uploading"
    assert pick.decide(cfg, y, T, broll(), POSTED, {"status": "failed"}, now, tmp_path).status == "failed"
    assert pick.decide(cfg, y, T, broll(), POSTED, {"status": "pending", "attempts": 1}, now, tmp_path).status == "due"


def test_lane_switched_off(cfg, tmp_path):
    y = settings.youtube_settings({"youtube": {"start_date": "2026-12-01", "song": {"enabled": False}}})
    d = pick.decide(cfg, y, f"song-{T}", song(), ig(A="posted"), None, at("2026-12-12T20:00"), tmp_path)
    assert d.status == "skip"


def test_plan_is_oldest_first(cfg, y, tmp_path):
    ms = {"2026-12-13": broll("2026-12-13"), T: broll(), f"song-{T}": song(), f"th-{T}": th()}
    ds = pick.plan(cfg, y, ms, {"days": {}}, {"batches": {}}, at("2026-12-12T10:00"), tmp_path)
    assert [d.key for d in ds] == [T, f"th-{T}", f"song-{T}", "2026-12-13"]


def test_manifest_can_skip_youtube(cfg, y, tmp_path):
    m = song()
    m["youtube"] = {"skip": True}
    d = pick.decide(cfg, y, f"song-{T}", m, ig(A="posted"), None, at("2026-12-12T20:00"), tmp_path)
    assert d.status == "skip" and "skip" in d.reason


def test_manifest_slot_overrides_the_lane_slot_for_that_reel_only(cfg, y, tmp_path):
    m = dict(song(), instagram="posted_by_hand", slot="11:30")   # Bramble, 22 Dec 2026: sent out straight away
    d = pick.decide(cfg, y, f"song-{T}-x", m, None, None, at("2026-12-12T11:20"), tmp_path)
    assert d.status == "waiting" and d.due_at == at("2026-12-12T11:30")
    d = pick.decide(cfg, y, f"song-{T}-x", m, None, None, at("2026-12-12T11:31"), tmp_path)
    assert d.status == "due"
    d = pick.decide(cfg, y, f"song-{T}-y", dict(song(), instagram="posted_by_hand"), None, None,
                    at("2026-12-12T11:31"), tmp_path)
    assert d.status == "waiting"   # no "slot": the lane's own 19:15
