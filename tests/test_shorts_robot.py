"""Whole Shorts robot runs against a pretend YouTube: claim-then-upload, crash recovery, quota, issues, no-ops."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from reels.common import load_config
from shorts import __main__ as cli
from shorts import robot as R
from shorts import settings, store
from shorts.youtube import YouTubeError

UTC = timezone.utc
T = "2026-12-12"
RESULTS_TIME = datetime(2026, 12, 15, 18, 20, tzinfo=UTC)


class FakeYouTube:
    def __init__(self, channel="UCabcdefghijklmnopqrstuv", fail_upload=None, on_channel=(), auth_error=None):
        self.channel = channel
        self.fail_upload = fail_upload          # a YouTubeError to raise from upload()
        self.on_channel = {}                    # video id -> tags
        for vid, tags in on_channel:
            self.on_channel[vid] = tags
        self.auth_error = auth_error
        self.uploads = []
        self.status = {}                        # video id -> status block
        self.stats = {}

    def my_channel(self):
        if self.auth_error:
            raise self.auth_error
        return {"id": self.channel, "title": "Humiwell", "uploads": "UU1"}

    def find_marker(self, marker, n=50):
        return next((vid for vid, tags in self.on_channel.items() if marker in tags), None)

    def videos(self, ids, part="snippet,status"):
        out = []
        for i in ids:
            if i not in self.on_channel:
                continue
            item = {"id": i, "status": self.status.get(i, {"uploadStatus": "processed", "privacyStatus": "private"})}
            if i in self.stats:
                item["statistics"] = self.stats[i]
            out.append(item)
        return out

    def upload(self, path, body, notify_subscribers=False):
        if self.fail_upload:
            raise self.fail_upload
        vid = f"vid{len(self.uploads) + 1}"
        self.uploads.append({"path": str(path), "body": body, "notify": notify_subscribers})
        self.on_channel[vid] = body["snippet"]["tags"]
        return {"id": vid, "status": {"privacyStatus": body["status"]["privacyStatus"]}}


class FakeMedia:
    def __init__(self, tracks=("calm-piano.mp3", "soft-guitar.mp3")):
        self._tracks = [Path(t) for t in tracks]
        self.prepared = []

        class M:
            problem = None if tracks else "no music files found"
        self.music = M()

    def tracks(self):
        return self._tracks

    def prepare(self, url, key, variant, mode, lane_cfg, track):
        self.prepared.append((url, key, variant, mode, track.name if track else None))
        return Path(f"/tmp/{key}_{variant}.mp4")


def manifest(d=T, kind=None, ids="ABFE"):
    m = {"reel": "r", "post_date": d, "caption": "Comment GLOW for picks\n\nGood text.\n\n#One #Two #Three #Four",
         "variants": [{"id": i, "hook": f"HOOK FOR VERSION {i}", "file": f"{d}_{i}.mp4", "length_s": 10} for i in ids]}
    if kind:
        m["kind"] = kind
    return m


def ig_state(*keys):
    return {"days": {k: {"variants": {i: {"status": "posted"} for i in "ABFE"}} for k in keys}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("FORCE_DRY_RUN", raising=False)
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / f"{T}.json").write_text(json.dumps({"winner": "F", "trusted": True}))
    issues, events = [], []
    monkeypatch.setattr(R, "open_issue", lambda title, body, dry=False, labels=(): issues.append(title))
    cfg = load_config()
    y = settings.youtube_settings({"youtube": {"dry_run": False, "start_date": "2026-12-01"}})
    state_file = tmp_path / "state" / "youtube.json"

    def make(yt, now=RESULTS_TIME, ystate=None, media=None, manifests=None, ig=None, sync_ok=True, y_over=None):
        st = ystate if ystate is not None else store.empty()

        def save(s):
            events.append("save")
            store.save(s, state_file)

        def sync(msg="x"):
            events.append(("sync", msg, json.loads(json.dumps(st))))
            return sync_ok
        yy = dict(y, **(y_over or {}))
        return R.Robot(cfg, yy, yt, manifests or {T: manifest()}, ig or ig_state(T), st, now,
                       media=media or FakeMedia(), sync=sync, save=save, log=lambda *_: None, root=tmp_path), st
    return make, issues, events, tmp_path


def test_uploads_winner_once_with_claim_saved_first(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    robot, st = make(yt)
    assert robot.run() == 0
    assert len(yt.uploads) == 1
    up = yt.uploads[0]["body"]
    assert up["snippet"]["title"] == "Hook for version f"
    assert up["snippet"]["tags"][0] == f"hw-{T}-F"
    assert up["snippet"]["categoryId"] == "26" and up["snippet"]["defaultLanguage"] == "en-GB"
    assert up["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False}
    assert yt.uploads[0]["notify"] is False
    rec = st["batches"][T]
    assert rec["status"] == "uploaded" and rec["video_id"] == "vid1" and rec["url"] == "https://youtube.com/shorts/vid1"
    assert rec["music"]["mode"] == "add" and rec["music"]["track"] in ("calm-piano.mp3", "soft-guitar.mp3")
    # the claim ("uploading") reached GitHub before the upload
    claims = [e for e in events if isinstance(e, tuple) and e[1].startswith("Shorts robot: uploading")]
    assert claims and claims[0][2]["batches"][T]["status"] == "uploading"
    # a second run (and a third) never uploads it again
    for _ in range(2):
        robot2, _ = make(yt, now=RESULTS_TIME + timedelta(hours=1), ystate=st)
        robot2.run()
    assert len(yt.uploads) == 1 and not issues


def test_no_upload_when_the_claim_cannot_be_saved(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    robot, st = make(yt, sync_ok=False)
    robot.run()
    assert yt.uploads == [] and st["batches"][T].get("status") != "uploading"


def test_dry_run_uploads_nothing_and_saves_nothing(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    robot, st = make(yt, y_over={"dry_run": True})
    robot.run()
    assert yt.uploads == [] and st["batches"] == {} and "save" not in events


def test_crash_recovery_marker_found_is_adopted(env):
    make, issues, events, root = env
    yt = FakeYouTube(on_channel=[("old1", [f"hw-{T}-F", "x"])])
    st = store.empty()
    st["batches"][T] = {"status": "uploading", "claimed_at": RESULTS_TIME.isoformat(), "attempts": 1,
                        "variant": "F", "marker": f"hw-{T}-F"}
    robot, st = make(yt, now=RESULTS_TIME + timedelta(minutes=5), ystate=st)
    robot.run()
    assert yt.uploads == []
    assert st["batches"][T]["video_id"] == "old1" and st["batches"][T]["adopted"]


def test_crash_recovery_marker_missing_waits_then_retries_then_gives_up(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    claim = {"status": "uploading", "claimed_at": RESULTS_TIME.isoformat(), "attempts": 1, "variant": "F",
             "marker": f"hw-{T}-F"}
    # under 30 minutes: wait, upload nothing new
    st = store.empty()
    st["batches"][T] = dict(claim)
    robot, st = make(yt, now=RESULTS_TIME + timedelta(minutes=10), ystate=st)
    robot.run()
    assert yt.uploads == [] and st["batches"][T]["status"] == "uploading"
    # over 30 minutes: tried again in the same run
    robot, st = make(yt, now=RESULTS_TIME + timedelta(minutes=40), ystate=st)
    robot.run()
    assert len(yt.uploads) == 1 and st["batches"][T]["attempts"] == 2 and st["batches"][T]["status"] == "uploaded"
    # 3 attempts used: failed + issue, no more uploads
    st2 = store.empty()
    st2["batches"][T] = dict(claim, attempts=3)
    yt2 = FakeYouTube()
    robot, st2 = make(yt2, now=RESULTS_TIME + timedelta(hours=2), ystate=st2)
    robot.run()
    assert yt2.uploads == [] and st2["batches"][T]["status"] == "failed"
    assert issues == [f"YouTube upload failed for {T}"]


def test_marker_already_on_channel_before_upload_is_adopted(env):
    make, issues, events, root = env
    yt = FakeYouTube(on_channel=[("lost1", [f"hw-{T}-F"])])
    robot, st = make(yt)
    robot.run()
    assert yt.uploads == [] and st["batches"][T]["video_id"] == "lost1"


def test_upload_cut_off_part_way_stays_uploading_for_recovery(env):
    make, issues, events, root = env
    yt = FakeYouTube(fail_upload=YouTubeError(0, "network", "connection reset", "upload"))
    robot, st = make(yt)
    robot.run()
    assert st["batches"][T]["status"] == "uploading"


def test_quota_pauses_until_pacific_midnight(env):
    make, issues, events, root = env
    yt = FakeYouTube(fail_upload=YouTubeError(403, "quotaExceeded", "quota", "init"))
    robot, st = make(yt)
    robot.run()
    rec = st["batches"][T]
    assert rec["status"] == "pending" and rec["attempts"] == 0
    assert st["paused_until"] == "2026-12-16T08:00:00+00:00"      # midnight Pacific = 08:00 UK in winter
    yt.fail_upload = None
    robot, st = make(yt, now=datetime(2026, 12, 16, 7, 20, tzinfo=UTC), ystate=st)
    robot.run()
    assert yt.uploads == []
    robot, st = make(yt, now=datetime(2026, 12, 16, 18, 20, tzinfo=UTC), ystate=st)
    robot.run()
    assert len(yt.uploads) == 1


def test_next_quota_reset_handles_summer_time():
    assert R.next_quota_reset(datetime(2026, 7, 1, 12, 0, tzinfo=UTC)) == datetime(2026, 7, 2, 7, 0, tzinfo=UTC)


def test_refused_before_start_counts_attempts_then_fails(env):
    make, issues, events, root = env
    yt = FakeYouTube(fail_upload=YouTubeError(400, "invalidTitle", "bad", "init"))
    st = store.empty()
    for i in range(3):
        robot, st = make(yt, now=RESULTS_TIME + timedelta(hours=i), ystate=st)
        robot.run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"YouTube upload failed for {T}"]


def test_max_uploads_per_day(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    days = ["2026-12-08", "2026-12-09", "2026-12-10"]
    ms = {d: manifest(d) for d in days}
    robot, st = make(yt, manifests=ms, ig=ig_state(*days), now=datetime(2026, 12, 15, 18, 20, tzinfo=UTC),
                     y_over={"max_uploads_per_day": 2})
    for h in range(4):
        robot, st = make(yt, manifests=ms, ig=ig_state(*days), ystate=st,
                         now=datetime(2026, 12, 15, 18 + h, 20, tzinfo=UTC), y_over={"max_uploads_per_day": 2})
        robot.run()
    # one per run, oldest first, and no more than 2 in the day
    assert [u["body"]["snippet"]["tags"][0][3:13] for u in yt.uploads] == ["2026-12-08", "2026-12-09"]


def test_music_missing_does_not_upload_silent_and_opens_one_issue(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    st = store.empty()
    for h in range(2):
        robot, st = make(yt, media=FakeMedia(tracks=()), ystate=st, now=RESULTS_TIME + timedelta(hours=h))
        robot.run()
    assert yt.uploads == [] and issues == ["YouTube music tracks missing"]


def test_song_needs_no_music_and_is_marked_synthetic(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    key = f"song-{T}"
    m = manifest(kind="song", ids="A")
    media = FakeMedia(tracks=())
    robot, st = make(yt, manifests={key: m}, ig={"days": {key: {"variants": {"A": {"status": "posted"}}}}},
                     media=media, now=datetime(2026, 12, 12, 19, 20, tzinfo=UTC))
    robot.run()
    assert len(yt.uploads) == 1 and yt.uploads[0]["body"]["status"]["containsSyntheticMedia"] is True
    assert media.prepared[0][3] == "none" and media.prepared[0][4] is None


def test_sign_in_broken_opens_one_issue(env):
    make, issues, events, root = env
    yt = FakeYouTube(auth_error=YouTubeError(400, "invalid_grant", "Token has been expired or revoked.", "auth"))
    st = store.empty()
    for h in range(3):
        robot, st = make(yt, ystate=st, now=RESULTS_TIME + timedelta(hours=h))
        assert robot.run() == 0
    assert issues == ["YouTube sign-in needs redoing"] and yt.uploads == []


def test_wrong_channel_uploads_nothing(env):
    make, issues, events, root = env
    yt = FakeYouTube(channel="UCzzzzzzzzzzzzzzzzzzzzzz")
    robot, st = make(yt, y_over={"channel_id": "UCabcdefghijklmnopqrstuv"})
    robot.run()
    assert yt.uploads == [] and issues == ["YouTube channel does not match"]


def test_rejected_video_opens_issue_and_results_are_saved(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    robot, st = make(yt)
    robot.run()
    yt.status["vid1"] = {"uploadStatus": "rejected", "rejectionReason": "duplicate", "privacyStatus": "private"}
    robot, st = make(yt, ystate=st, now=RESULTS_TIME + timedelta(hours=1))
    robot.run()
    assert issues == [f"YouTube rejected the Short for {T}"]
    # 2 days later the numbers are saved
    yt.stats["vid1"] = {"viewCount": "321", "likeCount": "12", "commentCount": "3"}
    robot, st = make(yt, ystate=st, now=RESULTS_TIME + timedelta(days=2, hours=1))
    robot.run()
    saved = json.loads((root / "results" / "youtube" / f"{T}.json").read_text())
    assert saved["views"] == 321 and saved["variant"] == "F"
    rows = (root / "results" / "youtube.csv").read_text().splitlines()
    assert rows[0].startswith("key,lane,variant") and rows[1].startswith(f"{T},B-roll,F,vid1")
    assert st["batches"][T]["results_done"]


class FakeNotion:
    def __init__(self, has_property=True):
        self.has = has_property
        self.updates = []

    def schema(self, ds):
        return {"Status": {"type": "select"}, **({"YouTube": {"type": "url"}} if self.has else {})}

    def rows_on(self, ds, day):
        return [{"id": "page-1", "properties": {}}]

    def page(self, page_id):
        return {"properties": {"Status": {"type": "select"},
                               **({"YouTube": {"type": "url", "url": None}} if self.has else {})}}

    def update(self, page, props):
        self.updates.append((page, props))


def test_notion_gets_the_link_and_a_missing_property_is_skipped(env):
    make, issues, events, root = env
    yt = FakeYouTube()
    robot, st = make(yt)
    robot.run()
    for has, want in ((False, []), (True, [("page1", {"YouTube": {"url": "https://youtube.com/shorts/vid1"}})])):
        n = FakeNotion(has)
        robot, st = make(yt, ystate=st, now=RESULTS_TIME + timedelta(hours=1))
        robot.notion = n
        robot.run()
        assert n.updates == want
    assert st["batches"][T]["notion"]["link"] == "https://youtube.com/shorts/vid1"


def test_cli_run_without_secrets_is_a_clean_no_op(monkeypatch, capsys):
    for name in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FORCE_DRY_RUN", "false")
    before = store.STATE_FILE.read_text(encoding="utf-8") if store.STATE_FILE.exists() else None
    cfg, y = settings.load()
    y["dry_run"] = False           # even when live, no secrets = no-op
    from reels.common import load_manifests
    ms, _ = load_manifests()
    assert cli.run(cfg, y, ms, []) == 0
    out = capsys.readouterr().out
    assert "YouTube not connected yet" in out and "[issue" not in out
    after = store.STATE_FILE.read_text(encoding="utf-8") if store.STATE_FILE.exists() else None
    assert before == after


def test_config_is_safe_to_run():
    # Live since 9 Dec 2026 (Sajjad approved). Uploads must stay locked to the Humiwell channel,
    # never ping subscribers, and never go back before the agreed start date.
    cfg, y = settings.load()
    raw = cfg["youtube"]
    assert raw["channel_id"] == "UC0BJ6F7lB4jQb0LPcGUCjyQ"
    assert raw["notify_subscribers"] is False
    assert raw["privacy"] in ("private", "unlisted", "public")
    assert settings.problems(y) == []


def test_settings_problems_are_reported():
    y = settings.youtube_settings({"youtube": {"privacy": "everyone", "broll": {"pick": "best", "music": "loud"},
                                               "channel_id": "abc"}})
    p = " ".join(settings.problems(y))
    assert "privacy" in p and "pick" in p and "music" in p and "channel_id" in p
