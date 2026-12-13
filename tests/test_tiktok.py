"""The TikTok robot against a pretend Zernio: claim-then-post, never twice, sounds, scheduling, captions."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from reels.common import load_config
from tiktok import robot as R
from tiktok import settings, store
from tiktok.zernio import ZernioError

UTC = timezone.utc
T = "2026-12-12"
P = "pod-2026-12-14"
RESULTS_TIME = datetime(2026, 12, 15, 17, 5, tzinfo=UTC)      # results written 17:00 UK, slot 18:00 UK


class FakeZernio:
    def __init__(self, fail=None, active=True):
        self.fail, self.active = list(fail or []), active
        self.posts, self.by_key = [], {}

    def tiktok_accounts(self):
        return [{"_id": "acc1", "username": "humiwell", "platform": "tiktok", "isActive": self.active}]

    def creator_info(self, account_id):
        return {"creator": {"canPostMore": True}, "privacyLevels": [{"value": "PUBLIC_TO_EVERYONE"}]}

    def create_post(self, body, idem):
        if self.fail:
            raise self.fail.pop(0)
        if idem in self.by_key:                         # Zernio's Idempotency-Key: same post back
            return self.by_key[idem]
        self.posts.append((body, idem))
        sched = "scheduledFor" in body
        post = {"_id": f"post{len(self.posts)}", "status": "scheduled" if sched else "published",
                "platforms": [{"platform": "tiktok", "status": "pending" if sched else "published",
                               "platformPostUrl": None if sched else f"https://www.tiktok.com/@humiwell/video/{len(self.posts)}"}]}
        self.by_key[idem] = post
        return post

    def get_post(self, pid):
        for p in self.by_key.values():
            if p["_id"] == pid:
                return {**p, "status": "published",
                        "platforms": [{"platform": "tiktok", "status": "published",
                                       "platformPostUrl": "https://www.tiktok.com/@humiwell/video/99"}]}
        raise ZernioError(404, "not found")


def manifest(d=T, kind=None, ids="ABFE", caption=None):
    m = {"reel": "r", "post_date": d.replace("pod-", ""),
         "caption": caption or "Good text here.\n\nComment GLOW for your free glow guide\n\nSave this for later.\n\n#One #Two #Three #Four #Five #Six",
         "variants": [{"id": i, "hook": f"HOOK {i}", "file": f"{d}_{i}.mp4", "length_s": 10} for i in ids]}
    if kind:
        m["kind"] = kind
    return m


def ig_state(*keys):
    return {"days": {k: {"variants": {i: {"status": "posted"} for i in "ABFE"}} for k in keys}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCE_DRY_RUN", raising=False)
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / f"{T}.json").write_text(json.dumps({"winner": "F", "trusted": True}))
    issues, events = [], []
    monkeypatch.setattr(R, "open_issue", lambda title, body, dry=False, labels=(): issues.append(title))
    cfg = load_config()
    t = settings.tiktok_settings({"tiktok": {"dry_run": False, "start_date": "2026-12-01",
                                             "broll": {"sounds": ["111", "222"]},
                                             "podcast": {"sounds": ["333"]}}})

    def make(z, now=RESULTS_TIME, tstate=None, manifests=None, ig=None, sync_ok=True, t_over=None):
        st = tstate if tstate is not None else store.empty()

        def save(s):
            events.append("save")

        def sync(msg="x"):
            events.append(("sync", msg, json.loads(json.dumps(st))))
            return sync_ok
        tt = settings._merge(t, t_over or {})
        return R.Robot(cfg, tt, z, manifests or {T: manifest()}, ig or ig_state(T), st, now,
                       sync=sync, save=save, log=lambda *_: None, root=tmp_path), st
    return make, issues, events


def test_broll_winner_scheduled_at_slot_with_sound_and_claim_saved_first(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z)
    robot.run()
    assert len(z.posts) == 1
    body, idem = z.posts[0]
    assert idem == f"hw-tt-{T}-F" and body["externalId"] == idem
    assert body["scheduledFor"] == "2026-12-15T18:00:00Z"           # 18:00 UK, ahead of time
    assert body["mediaItems"][0]["url"].endswith(f"/{T}_F.mp4")
    s = body["tiktokSettings"]
    assert s["privacyLevel"] == "PUBLIC_TO_EVERYONE" and s["contentPreviewConfirmed"] and s["expressConsentGiven"]
    assert s["musicSoundInfo"]["musicSoundId"] in ("111", "222") and s["musicSoundInfo"]["musicSoundVolume"] == 50
    assert "videoOriginalSoundVolume" not in s
    claim = next(e for e in events if isinstance(e, tuple) and "posting" in e[1])
    assert claim[2]["batches"][T]["status"] == "posting"
    rec = st["batches"][T]
    assert rec["status"] == "scheduled" and rec["post_id"] == "post1" and "request" not in rec
    assert not issues


def test_never_twice_and_scheduled_post_gets_its_link_later(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z)
    robot.run()
    robot2, _ = make(z, now=RESULTS_TIME + timedelta(hours=2), tstate=st)
    robot2.run()
    assert len(z.posts) == 1
    assert st["batches"][T]["status"] == "posted" and st["batches"][T]["url"].endswith("/99")


def test_broll_never_posts_silent(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, t_over={"broll": {"sounds": []}})
    robot.run()
    assert z.posts == [] and issues == ["TikTok B-roll sound not chosen"]


def test_podcast_posts_now_after_instagram_with_quiet_bed(env):
    make, issues, events = env
    z = FakeZernio()
    now = datetime(2026, 12, 14, 11, 50, tzinfo=UTC)
    robot, st = make(z, now=now, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P))
    robot.run()
    body, idem = z.posts[0]
    assert body.get("publishNow") is True and "scheduledFor" not in body
    m = body["tiktokSettings"]["musicSoundInfo"]
    assert m == {"musicSoundId": "333", "musicSoundVolume": 12}
    assert body["tiktokSettings"]["videoOriginalSoundVolume"] == 100
    assert st["batches"][P]["status"] == "posted" and st["batches"][P]["url"]


def test_podcast_waits_for_instagram(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, now=datetime(2026, 12, 14, 11, 0, tzinfo=UTC),
                     manifests={P: manifest(P, kind="podcast", ids="A")}, ig={"days": {}})
    robot.run()
    assert z.posts == []


def test_lost_answer_is_resent_with_same_key_and_not_duplicated(env):
    make, issues, events = env
    z = FakeZernio(fail=[ZernioError("network", "timed out", stage="network")])
    robot, st = make(z)
    robot.run()
    assert st["batches"][T]["status"] == "posting" and z.posts == []
    robot2, _ = make(z, now=RESULTS_TIME + timedelta(minutes=60), tstate=st)
    robot2.run()
    assert len(z.posts) == 1 and st["batches"][T]["status"] in ("scheduled", "posted")


def test_refused_post_is_retried_then_given_up(env):
    make, issues, events = env
    z = FakeZernio(fail=[ZernioError(400, "bad", stage="call")] * 3)
    robot, st = make(z)
    robot.run()
    assert st["batches"][T]["status"] == "pending"
    for i in range(2):
        r, _ = make(z, now=RESULTS_TIME + timedelta(minutes=10 * (i + 1)), tstate=st)
        r.run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"TikTok post failed for {T}"]


def test_no_claim_saved_means_no_post(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, sync_ok=False)
    robot.run()
    assert z.posts == []


def test_disconnected_account_opens_issue(env):
    make, issues, events = env
    z = FakeZernio(active=False)
    robot, st = make(z)
    robot.run()
    assert z.posts == [] and issues == ["TikTok needs reconnecting in Zernio"]


def test_dry_run_posts_nothing(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, t_over={"dry_run": True})
    robot.run()
    assert z.posts == [] and st["batches"] == {}


def test_manifest_can_skip_tiktok(env):
    make, issues, events = env
    z = FakeZernio()
    m = dict(manifest(), tiktok={"skip": True})
    robot, st = make(z, manifests={T: m})
    robot.run()
    assert z.posts == []


def test_caption_drops_instagram_lines_and_keeps_five_hashtags():
    t = settings.tiktok_settings({})
    cap = R.caption(manifest(), t)
    assert "Comment GLOW" not in cap and "Save this" not in cap
    assert cap.startswith("Good text here.")
    assert "More free tools: humiwell.co.uk/tools" in cap
    assert cap.endswith("#One #Two #Three #Four #Five")
    cap2 = R.caption(manifest(), t, freebie_link="https://humiwell.co.uk/tools/glow/")
    assert "Get your free glow guide: humiwell.co.uk/tools/glow" in cap2


def test_pick_sound_rotates_by_date_and_remembers():
    assert R.pick_sound([], T) is None
    a = R.pick_sound(["1", "2"], "2026-12-12")
    b = R.pick_sound(["1", "2"], "2026-12-13")
    assert {a, b} == {"1", "2"}
    assert R.pick_sound(["1", "2"], "2026-12-12", remembered=b) == b


def test_config_tiktok_block_is_valid():
    t = settings.tiktok_settings(load_config())
    assert settings.problems(t) == []


def test_lane_start_date_keeps_older_podcasts_off(env):
    make, issues, events = env
    z = FakeZernio()
    now = datetime(2026, 12, 14, 11, 50, tzinfo=UTC)
    robot, st = make(z, now=now, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P),
                     t_over={"podcast": {"start_date": "2026-12-15"}})
    robot.run()
    assert z.posts == []


def test_choose_variant_uses_winner_then_first_posted(tmp_path):
    t = settings.tiktok_settings({})
    (tmp_path / "results").mkdir()
    assert R.choose_variant(t, T, manifest(), ig_state(T)[ "days"][T], tmp_path)[0] == "A"
    (tmp_path / "results" / f"{T}.json").write_text(json.dumps({"winner": "F"}))
    assert R.choose_variant(t, T, manifest(), ig_state(T)["days"][T], tmp_path)[0] == "F"


# ---- Notion link write-back -------------------------------------------------------------
def test_notion_gets_the_link_only_once_published_and_only_once(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    z, n = FakeZernio(), FakeLinkNotion()
    robot, st = make(z)
    robot.notion = n
    robot.run()                                          # scheduled ahead: no real link yet
    assert st["batches"][T]["status"] == "scheduled" and n.updates == []
    for _ in range(2):
        robot, _ = make(z, now=RESULTS_TIME + timedelta(hours=2), tstate=st)
        robot.notion = n
        robot.run()
    assert n.updates == [("row20261215", {"TikTok": {"url": "https://www.tiktok.com/@humiwell/video/99"}})]
    assert st["batches"][T]["notion"]["link"].endswith("/99")


def test_notion_backfills_older_posts_and_never_stops_posting(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    old = {"status": "posted", "post_id": "old1", "url": "https://www.tiktok.com/@humiwell/video/1"}
    st = store.empty()
    st["batches"]["2026-12-09"] = dict(old)
    z, n = FakeZernio(), FakeLinkNotion(fail=5)
    robot, st = make(z, tstate=st)
    robot.notion = n
    robot.run()                                          # Notion is down: the post still goes
    assert len(z.posts) == 1 and st["batches"]["2026-12-09"]["notion"]["link_tries"] == 1
    n.fail = 0
    robot, _ = make(z, tstate=st, now=RESULTS_TIME + timedelta(minutes=5))
    robot.notion = n
    robot.run()
    assert ("row20261212", {"TikTok": {"url": old["url"]}}) in n.updates
    assert st["batches"]["2026-12-09"]["notion"] == {"page": "row20261212", "link": old["url"]}


def test_published_post_without_a_link_is_asked_again(env):
    make, issues, events = env
    z = FakeZernio()
    z.by_key["k"] = {"_id": "p9", "status": "published", "platforms": []}
    st = store.empty()
    st["batches"]["2026-12-09"] = {"status": "posted", "post_id": "p9"}
    robot, st = make(z, tstate=st)
    robot.check_posts()
    rec = st["batches"]["2026-12-09"]
    assert rec["url"].endswith("/99") and rec["link_checks"] == 1
