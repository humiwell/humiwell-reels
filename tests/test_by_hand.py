"""Batches already posted by hand on Instagram: YouTube only."""
from datetime import datetime, timedelta, timezone

import pytest

from reels.common import batch_key, by_hand, check_manifest, ig_manifests, key_date, load_config
from shorts import pick
from shorts.settings import youtube_settings
import shorts.__main__ as M


def hand(kind="podcast", date="2026-12-01", suffix="", length=70):
    m = {"kind": kind, "reel": "x", "post_date": date, "caption": "Comment GUT for your free gut diary" + chr(10) * 2 + "Hi",
         "instagram": "posted_by_hand",
         "variants": [{"id": "A", "lever": kind, "hook": "Emotional stress and your gut", "file": "x.mp4",
                       "length_s": length}]}
    if suffix:
        m["key_suffix"] = suffix
    return m


def test_suffix_keys_and_dates():
    m = hand(suffix="-2")
    assert batch_key(m) == "pod-2026-12-01-2"
    assert key_date("pod-2026-12-01-2") == "2026-12-01" and key_date("2026-12-01") == "2026-12-01"
    check_manifest(m, "pod-2026-12-01-2")
    with pytest.raises(ValueError):
        check_manifest(dict(m, key_suffix="2"), "pod-2026-12-012")


def test_every_reel_may_be_up_to_3_minutes():
    # Raised from 90 s for robot reels on 21 Dec 2026 (Sajjad): hand-posted and robot reels both up to 180 s.
    check_manifest(hand(length=170), "pod-2026-12-01")
    m = hand(length=170); m.pop("instagram")
    check_manifest(m, "pod-2026-12-01")
    with pytest.raises(ValueError):
        check_manifest(hand(length=181), "pod-2026-12-01")


def test_instagram_robot_never_sees_hand_posted_batches():
    ms = {"pod-2026-12-01": hand(), "2026-12-01": {"kind": "broll"}}
    assert set(ig_manifests(ms)) == {"2026-12-01"} and by_hand(ms["pod-2026-12-01"])


def test_youtube_treats_hand_posted_as_posted_and_backfill_makes_it_due():
    cfg = load_config()
    y = dict(youtube_settings(cfg), start_date="2026-11-15", max_age_days=10_000)
    now = datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc)
    d = pick.decide(cfg, y, "pod-2026-12-01", hand(), None, None, now)
    assert d.status == "due" and d.variant == "A"
    d = pick.decide(cfg, y, "song-2026-11-24", hand("song", "2026-11-24"), None, None, now)
    assert d.status == "due"


def test_backfill_cap_counts_uploads_since_the_quota_reset():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)          # reset was 08:00 UTC today
    st = {"batches": {"a": {"uploaded_at": (now - timedelta(hours=1)).isoformat(), "status": "uploaded"},
                      "b": {"uploaded_at": (now - timedelta(hours=5)).isoformat(), "status": "uploaded"}}}
    assert M.quota_day_uploads(st, now) == 1


def test_podcast_shorts_use_akatsuki_rising_broll_rotates():
    from pathlib import Path as P
    from shorts.media import pick_track
    want = "06-akatsuki-rising-the-mini-vandals.mp3"
    tracks = [P("01-a.mp3"), P(want), P("09-b.mp3")]
    y = youtube_settings(load_config())
    assert y["podcast"]["track"] == want and not y["broll"].get("track")
    for key in ("pod-2026-12-01", "pod-2026-12-02", "pod-2026-12-08"):
        assert pick_track(tracks, key, "09-b.mp3", want).name == want
    assert pick_track([P("01-a.mp3")], "pod-2026-12-01", None, want) is None   # missing: wait, never swap
    assert pick_track(tracks, "2026-12-01", None, None) in tracks                # B-roll: no fixed track, rotates


def test_catch_up_uploads_do_not_use_the_daily_allowance():
    from datetime import datetime, timezone
    from shorts.robot import Robot
    r = Robot.__new__(Robot)
    r.cfg = load_config()
    r.now = datetime(2026, 12, 10, 12, 30, tzinfo=timezone.utc)
    recs = {f"pod-2026-12-0{i}": {"status": "uploaded", "uploaded_at": "2026-12-10T01:00:00+00:00", "backfill": True}
            for i in range(1, 9)}
    recs["2026-12-09"] = {"status": "uploaded", "uploaded_at": "2026-12-10T10:00:00+00:00"}
    r.recs = lambda *a: list(recs.items())
    assert r.uploads_today() == 1
