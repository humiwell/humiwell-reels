"""The X robot against a pretend Zernio: claim-then-post, never twice, length gate, billing stop, monthly cap,
captions, and the shared Zernio client."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import x.store as xstore
from reels.common import load_config
from x import robot as R
from x import settings
from x import text as X
from x.media import VideoTooLong, transcode_command
from zernio.client import Zernio, ZernioError

UTC = timezone.utc
T = "2026-12-12"
P = "pod-2026-12-14"
RESULTS_TIME = datetime(2026, 12, 15, 17, 5, tzinfo=UTC)      # results written 17:00 UK, slot 18:00 UK
POD_TIME = datetime(2026, 12, 14, 11, 50, tzinfo=UTC)
BATCH_DIR = Path(__file__).resolve().parent.parent / "batches"


@pytest.fixture(autouse=True)
def _private_x_state(tmp_path, monkeypatch):
    monkeypatch.setattr(xstore, "STATE_FILE", tmp_path / "x.json")


class FakeZernio:
    def __init__(self, fail=None, upload_fail=None, active=True, status=201):
        self.fail, self.upload_fail, self.active = list(fail or []), list(upload_fail or []), active
        self.posts, self.by_key, self.uploads = [], {}, []
        self.status, self.last_status = status, None

    def x_accounts(self):
        return [{"_id": "6b1ddf3b53e04e9e49d1b0c2", "username": "humiwell", "platform": "twitter",
                 "isActive": self.active}]

    def upload_media(self, path, content_type="video/mp4"):
        if self.upload_fail:
            raise self.upload_fail.pop(0)
        self.uploads.append(Path(path).name)
        return f"https://media.zernio.test/{Path(path).name}"

    def create_post(self, body, idem):
        if self.fail:
            raise self.fail.pop(0)
        if idem in self.by_key:                         # Zernio's Idempotency-Key: same post back
            self.last_status = 200
            return self.by_key[idem]
        self.last_status = self.status
        self.posts.append((body, idem))
        sched = "scheduledFor" in body
        post = {"_id": f"post{len(self.posts)}", "status": "scheduled" if sched else "published",
                "platforms": [{"platform": "twitter", "status": "pending" if sched else "published",
                               "platformPostUrl": None if sched else f"https://x.com/humiwell/status/{len(self.posts)}"}]}
        self.by_key[idem] = post
        return post

    def get_post(self, pid):
        for p in self.by_key.values():
            if p["_id"] == pid:
                return {**p, "status": "published",
                        "platforms": [{"platform": "twitter", "status": "published",
                                       "platformPostUrl": "https://x.com/humiwell/status/99"}]}
        raise ZernioError(404, "not found")


class FakeMedia:
    def __init__(self, tracks=("x-one.mp3", "x-two.mp3", "01-humiwell-new-light.mp3"), seconds=20.0):
        self._tracks = [Path(t) for t in tracks]
        self.seconds, self.prepared, self.dir = seconds, [], None

        class M:
            problem = None if tracks else "no music files found"
        self.music = M()

    def tracks(self):
        return self._tracks

    def prepare(self, url, key, variant, mode, lane_cfg, track, max_seconds=140):
        if self.seconds > max_seconds:
            raise VideoTooLong(self.seconds, max_seconds)
        self.prepared.append((url, key, variant, mode, track.name if track else None))
        p = self.dir / f"{key}_{variant}_x.mp4"
        p.write_bytes(b"video-bytes")
        return p


def manifest(d=T, kind=None, ids="ABFE", caption=None, length=10, **extra):
    m = {"reel": "r", "post_date": d.replace("pod-", ""),
         "caption": caption or ("Your tea is hiding sugar 🍵\n\nThree swaps cut it by half — and you won't miss it. "
                                "Read more at https://humiwell.co.uk/tools/sugar/ today.\n\n"
                                "Comment SUGAR for your free sugar swap list\n\nSave this for later.\n\n"
                                "#SugarSwaps #CuppaTea #UKWellness #Three"),
         "variants": [{"id": i, "hook": f"HOOK {i}", "file": f"{d}_{i}.mp4", "length_s": length} for i in ids]}
    if kind:
        m["kind"] = kind
    m.update(extra)
    return m


def ig_state(*keys):
    return {"days": {k: {"variants": {i: {"status": "posted"} for i in "ABFE"}} for k in keys}}


BLOCK = {"enabled": True, "dry_run": False, "start_date": "2026-12-01", "username": "humiwell",
         "account_id": "", "max_posts_per_day": 2, "max_seconds": 140, "monthly_post_cap": 70,
         "allow_links": False, "lookahead_minutes": 60}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCE_DRY_RUN", raising=False)
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / f"{T}.json").write_text(json.dumps({"winner": "F", "trusted": True}))
    issues, events = [], []
    monkeypatch.setattr(R, "open_issue", lambda title, body, dry=False, labels=(): issues.append(title))
    cfg = load_config()

    def make(z, now=RESULTS_TIME, xstate=None, manifests=None, ig=None, sync_ok=True, over=None, media=None):
        st = xstate if xstate is not None else xstore.empty()
        s = settings.x_settings({"x": settings._merge(BLOCK, over or {})})
        media = media or FakeMedia()
        media.dir = tmp_path

        def save(state):
            events.append("save")

        def sync(msg="x"):
            events.append(("sync", msg, json.loads(json.dumps(st))))
            return sync_ok
        return R.Robot(cfg, s, z, manifests or {T: manifest()}, ig or ig_state(T), st, now, media=media,
                       sync=sync, save=save, log=lambda *_: None, root=tmp_path), st
    return make, issues, events


# ---- posting ---------------------------------------------------------------------------
def test_broll_winner_scheduled_at_slot_with_music_and_claim_saved_first(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z)
    robot.run()
    assert len(z.posts) == 1
    body, idem = z.posts[0]
    assert idem == f"hw-x-{T}-F" and body["externalId"] == idem
    assert body["scheduledFor"] == "2026-12-15T18:00:00Z"           # 18:00 UK, ahead of time
    assert body["platforms"] == [{"platform": "twitter", "accountId": "6b1ddf3b53e04e9e49d1b0c2"}]
    assert body["mediaItems"] == [{"type": "video", "url": f"https://media.zernio.test/{T}_F_x.mp4"}]
    url, key, variant, mode, track = robot.media.prepared[0]
    assert url.endswith(f"/{T}_F.mp4") and mode == "add" and track in ("x-one.mp3", "x-two.mp3")
    claim = next(e for e in events if isinstance(e, tuple) and "posting" in e[1])
    assert claim[2]["batches"][T]["status"] == "posting"
    rec = st["batches"][T]
    assert rec["status"] == "scheduled" and rec["post_id"] == "post1" and "request" not in rec
    assert not issues


def test_podcast_posts_now_after_instagram_with_quiet_bed(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P))
    robot.run()
    body, idem = z.posts[0]
    assert body.get("publishNow") is True and "scheduledFor" not in body
    assert robot.media.prepared[0][3:] == ("bed", "01-humiwell-new-light.mp3")
    assert st["batches"][P]["status"] == "posted" and st["batches"][P]["url"].endswith("/status/1")


def test_never_twice_and_scheduled_post_gets_its_link_later(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z)
    robot.run()
    robot2, _ = make(z, now=RESULTS_TIME + timedelta(hours=2), xstate=st)
    robot2.run()
    assert len(z.posts) == 1
    assert st["batches"][T]["status"] == "posted" and st["batches"][T]["url"].endswith("/99")


def test_unclear_answer_is_sent_again_with_the_same_key_and_makes_one_post(env):
    make, issues, events = env
    z = FakeZernio(fail=[ZernioError("network", "timed out", stage="network")])
    robot, st = make(z)
    robot.run()
    assert st["batches"][T]["status"] == "posting" and st["batches"][T]["request"]
    robot2, _ = make(z, now=RESULTS_TIME + timedelta(minutes=15), xstate=st)
    robot2.run()
    assert len(z.posts) == 1 and z.posts[0][1] == f"hw-x-{T}-F"
    assert st["batches"][T]["attempts"] == 2 and st["batches"][T]["status"] == "scheduled"
    # And a third run with Zernio returning the same post for the same key still makes nothing new.
    z.by_key[f"hw-x-{T}-F"]["status"] = "scheduled"
    st["batches"][T].update(status="posting", request=z.posts[0][0])
    robot3, _ = make(z, now=RESULTS_TIME + timedelta(minutes=30), xstate=st)
    robot3.run()
    assert len(z.posts) == 1


def test_no_claim_saved_means_no_post(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, sync_ok=False)
    robot.run()
    assert z.posts == [] and st["batches"][T].get("status") != "posting"


def test_dry_run_posts_uploads_and_saves_nothing(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, over={"dry_run": True})
    robot.run()
    assert z.posts == [] and z.uploads == [] and robot.media.prepared == []
    assert "save" not in events and not any(isinstance(e, tuple) for e in events)
    assert st["batches"] == {}


def test_force_dry_run_env_wins(monkeypatch):
    monkeypatch.setenv("FORCE_DRY_RUN", "true")
    assert settings.x_settings({"x": {"dry_run": False}})["dry_run"] is True


def test_at_most_two_posts_a_day(env):
    make, issues, events = env
    z = FakeZernio()
    today = RESULTS_TIME.isoformat()
    st = xstore.empty()
    st["batches"] = {"pod-2026-12-15": {"status": "posted", "claimed_at": today, "post_id": "p1", "video_id": "p1"},
                     "2026-12-11": {"status": "posted", "claimed_at": today, "post_id": "p2", "video_id": "p2"}}
    robot, st = make(z, xstate=st)
    robot.run()
    assert z.posts == []


def test_manifest_can_skip_x(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, manifests={T: manifest(x={"skip": True})})
    robot.run()
    assert z.posts == []


def test_never_posts_without_music(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, media=FakeMedia(tracks=()))
    robot.run()
    assert z.posts == [] and issues == ["X music missing"]


# ---- length gate ----------------------------------------------------------------------------
def test_too_long_by_manifest_is_skipped_with_one_issue_never_trimmed(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A", length=170)},
                     ig=ig_state(P))
    robot.run()
    assert z.posts == [] and z.uploads == [] and robot.media.prepared == []
    assert st["batches"][P]["status"] == "too_long"
    assert issues == [f"X skipped {P}: video too long"]
    robot2, _ = make(z, now=POD_TIME + timedelta(minutes=15), xstate=st,
                     manifests={P: manifest(P, kind="podcast", ids="A", length=170)}, ig=ig_state(P))
    robot2.run()
    assert z.posts == [] and issues == [f"X skipped {P}: video too long"]
    assert next(d for d in robot2.plan() if d.key == P).status == "skip"


def test_too_long_by_ffprobe_is_skipped(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, media=FakeMedia(seconds=141.5))
    robot.run()
    assert z.posts == [] and z.uploads == []
    assert st["batches"][T]["status"] == "too_long" and issues == [f"X skipped {T}: video too long"]


def test_max_seconds_is_configurable(env):
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z, media=FakeMedia(seconds=100), over={"max_seconds": 90})
    robot.run()
    assert z.posts == [] and st["batches"][T]["status"] == "too_long"


# ---- money ---------------------------------------------------------------------------------
def _billing_error():
    return ZernioError(402, "Insufficient balance", code="insufficient_balance",
                       body={"code": "insufficient_balance", "funding_url": "https://zernio.com/billing"})


def test_402_stops_posting_with_one_issue_and_no_retry(env):
    make, issues, events = env
    z = FakeZernio(fail=[_billing_error()])
    robot, st = make(z)
    robot.run()
    assert z.posts == [] and st["batches"][T]["status"] == "billing" and st["blocked"]
    assert issues == [R.BILLING_ISSUE]
    for i in range(1, 4):                       # later runs: nothing sent again, no new issue
        robot2, _ = make(z, now=RESULTS_TIME + timedelta(minutes=15 * i), xstate=st)
        robot2.run()
    assert z.posts == [] and z.uploads == [f"{T}_F_x.mp4"] and issues == [R.BILLING_ISSUE]
    # After billing is fixed: resume, and the held batch posts once.
    assert R.resume(st, log=lambda *_: None) == [T]
    robot3, _ = make(z, now=RESULTS_TIME + timedelta(minutes=60), xstate=st)
    robot3.run()
    assert len(z.posts) == 1 and st["blocked"] is None


def test_402_at_upload_also_stops(env):
    make, issues, events = env
    z = FakeZernio(upload_fail=[_billing_error()])
    robot, st = make(z)
    robot.run()
    assert z.posts == [] and st["blocked"] and issues == [R.BILLING_ISSUE]
    assert "claimed_at" not in st["batches"][T]


def test_202_waiting_for_funds_keeps_the_post_and_stops_new_ones(env):
    make, issues, events = env
    z = FakeZernio(status=202)
    robot, st = make(z)
    robot.run()
    assert len(z.posts) == 1 and st["batches"][T]["post_id"] == "post1" and st["blocked"]
    assert issues == [R.BILLING_ISSUE]


def test_monthly_cap_stops_posting(env):
    make, issues, events = env
    z = FakeZernio()
    st = xstore.empty()
    for i in range(3):
        st["batches"][f"2026-12-0{i + 1}"] = {"status": "posted", "post_id": f"p{i}", "video_id": f"p{i}",
                                              "claimed_at": f"2026-12-0{i + 1}T18:00:00+00:00"}
    st["batches"]["2026-11-30"] = {"status": "posted", "post_id": "old", "video_id": "old",
                                   "claimed_at": "2026-11-30T18:00:00+00:00"}       # last month: not counted
    robot, st = make(z, xstate=st, over={"monthly_post_cap": 3})
    assert robot.posts_this_month() == 3
    robot.run()
    assert z.posts == [] and issues == ["X monthly post cap reached (December 2026)"]
    robot2, _ = make(z, xstate=st, over={"monthly_post_cap": 4})
    robot2.run()
    assert len(z.posts) == 1


def test_refused_post_is_retried_then_given_up(env):
    make, issues, events = env
    z = FakeZernio(fail=[ZernioError(400, "bad media")] * 3)
    robot, st = make(z)
    robot.run()
    assert st["batches"][T]["status"] == "pending"
    for i in (1, 2):
        make(z, now=RESULTS_TIME + timedelta(minutes=15 * i), xstate=st)[0].run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"X post failed for {T}"]
    assert z.posts == []


def test_account_not_connected_opens_issue(env):
    make, issues, events = env
    z = FakeZernio(active=False)
    robot, st = make(z)
    robot.run()
    assert z.posts == [] and issues == ["X needs reconnecting in Zernio"]


# ---- settings ------------------------------------------------------------------------------
def test_missing_config_block_means_disabled_no_crash(monkeypatch, capsys):
    s = settings.x_settings({"tiktok": {}})
    assert s["enabled"] is False and s["dry_run"] is True and s["missing_block"]
    from x import __main__ as main
    monkeypatch.setenv("ZERNIO_API_KEY", "")
    assert main.run({}, s, {}, []) == 0
    assert "no x: block" in capsys.readouterr().out


def test_defaults_are_safe_and_valid():
    s = settings.x_settings({"x": {}})
    assert s["enabled"] is True and s["dry_run"] is True and s["allow_links"] is False
    assert s["max_posts_per_day"] in (2, 3) and s["max_seconds"] == 140 and s["monthly_post_cap"] == 70
    assert s["broll"]["slot"] == "18:00" and s["broll"]["pick"] == "winner" and s["broll"]["music"] == "add"
    assert s["podcast"]["slot"] == "11:45" and s["podcast"]["music"] == "bed"
    assert s["music"]["repo"] == "humiwell/humiwell-music"
    assert settings.problems(s) == []


def test_settings_problems_are_reported():
    s = settings.x_settings({"x": {"start_date": "soon", "max_seconds": "long",
                                   "broll": {"music": "tiktok", "slot": "6pm"}}})
    bad = " ".join(settings.problems(s))
    assert "start_date" in bad and "max_seconds" in bad and "music must be" in bad and "slot" in bad


def test_cli_run_without_key_is_a_clean_no_op(monkeypatch, capsys):
    from x import __main__ as main
    monkeypatch.delenv("ZERNIO_API_KEY", raising=False)
    s = settings.x_settings({"x": {"dry_run": True}})
    assert main.run(load_config(), s, {}, []) == 0
    assert "ZERNIO_API_KEY" in capsys.readouterr().out


# ---- text ------------------------------------------------------------------------------------
S = settings.x_settings({"x": {}})


def test_caption_is_short_plain_with_no_links_and_ends_with_link_in_bio():
    cap = X.caption(manifest(), S)
    assert X.x_length(cap) < 280 and X.problems(cap) == []
    assert "http" not in cap and "humiwell.co.uk" not in cap
    assert "—" not in cap and "–" not in cap and "🍵" not in cap
    assert cap.startswith("Your tea is hiding sugar")
    assert cap.endswith("#SugarSwaps #CuppaTea\nFree tools: link in bio")
    low = cap.lower()
    assert "comment sugar" not in low and "save this" not in low


def test_long_caption_is_cut_at_a_sentence_end():
    long = "Hook line here.\n\n" + " ".join(f"Benefit number {i} is a full sentence." for i in range(40))
    cap = X.caption(manifest(caption=long + "\n\n#One #Two #Three"), S)
    assert X.x_length(cap) <= 275
    body = cap.split("\n\n#")[0]
    assert body.startswith("Hook line here.") and body.endswith(".")
    assert cap.endswith("#One #Two\nFree tools: link in bio")


def test_manifest_x_caption_wins_but_is_still_checked():
    m = manifest(x={"caption": "Our own words — see https://humiwell.co.uk/tools/ for more."})
    cap = X.caption(m, S)
    assert cap.startswith("Our own words, see") and "http" not in cap and X.problems(cap) == []


def test_links_stay_when_allowed_and_count_23():
    s = settings.x_settings({"x": {"allow_links": True}})
    m = manifest(x={"caption": "Try it: https://humiwell.co.uk/tools/a-very-long-tool-name-that-goes-on-and-on/"})
    cap = X.caption(m, s)
    assert "https://humiwell.co.uk/tools/" in cap
    assert X.x_length("https://humiwell.co.uk/tools/a-very-long-tool-name-that-goes-on-and-on/") == 23


def test_emoji_and_wide_characters_count_two():
    assert X.x_length("ab") == 2 and X.x_length("a🍵") == 3


def _real_keys():
    return sorted(p.parent.name for p in BATCH_DIR.glob("*/manifest.json"))


@pytest.mark.parametrize("key", _real_keys())
def test_every_real_caption_fits_x(key):
    m = json.loads((BATCH_DIR / key / "manifest.json").read_text(encoding="utf-8"))
    cap = X.caption(m, S)
    assert X.problems(cap) == [], (key, cap)
    assert len(X.sentences(cap.split("\n\n#")[0])) >= 1
    assert len([w for w in cap.split() if w.startswith("#")]) <= 2


# ---- media and the shared client ----------------------------------------------------------
def test_transcode_is_720x1280_h264_aac_30fps_faststart():
    cmd = " ".join(transcode_command("in.mp4", "out.mp4"))
    for part in ("scale=720:1280", "pad=720:1280", "fps=30", "libx264", "-c:a aac", "+faststart", "yuv420p"):
        assert part in cmd
    assert "-an" in transcode_command("in.mp4", "out.mp4", has_audio=False)


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


class _Session:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, url, headers=None, timeout=None, **kw):
        self.calls.append((method, url, headers, kw))
        return self.answers.pop(0)

    def put(self, url, data=None, headers=None, timeout=None):
        self.calls.append(("PUT", url, headers, {}))
        return _Resp(200, {})


def test_client_reads_402_code_and_funding_link():
    sess = _Session([_Resp(402, {"error": "Insufficient balance", "code": "insufficient_balance",
                                 "funding_url": "https://zernio.com/f"})])
    with pytest.raises(ZernioError) as e:
        Zernio("k", session=sess).create_post({"content": "x"}, "hw-x-1-A")
    assert e.value.is_billing and e.value.code == "insufficient_balance" and e.value.nothing_sent
    assert e.value.body["funding_url"] == "https://zernio.com/f"
    assert sess.calls[0][2]["Idempotency-Key"] == "hw-x-1-A"


def test_client_upload_presigns_then_puts_without_the_key(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"1234")
    sess = _Session([_Resp(200, {"uploadUrl": "https://store.test/up", "publicUrl": "https://cdn.test/v.mp4"})])
    url = Zernio("secret-key", session=sess).upload_media(f)
    assert url == "https://cdn.test/v.mp4"
    method, path, headers, kw = sess.calls[0]
    assert path.endswith("/media/presign") and kw["json"] == {"filename": "v.mp4", "contentType": "video/mp4", "size": 4}
    put = sess.calls[1]
    assert put[0] == "PUT" and "Authorization" not in put[2] and put[2]["Content-Type"] == "video/mp4"


def test_tiktok_still_imports_the_moved_client():
    from tiktok import zernio as old
    import zernio.client as new
    assert old.Zernio is new.Zernio and old.ZernioError is new.ZernioError and old.tiktok_entry is new.tiktok_entry


# ---- Notion link write-back -------------------------------------------------------------
def test_notion_gets_the_x_link_once_published_and_backfills(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    st = xstore.empty()
    st["batches"]["pod-2026-12-11"] = {"status": "posted", "post_id": "o1", "url": "https://x.com/humiwell/status/1"}
    z, n = FakeZernio(), FakeLinkNotion()
    robot, st = make(z, xstate=st)
    robot.notion = n
    robot.run()
    assert st["batches"][T]["status"] == "scheduled"
    assert n.updates == [("row20261211", {"X": {"url": "https://x.com/humiwell/status/1"}})]   # back-fill only
    robot, _ = make(z, now=RESULTS_TIME + timedelta(hours=2), xstate=st)
    robot.notion = n
    robot.run()
    assert n.updates[-1] == ("row20261215", {"X": {"url": "https://x.com/humiwell/status/99"}})
    assert len(n.updates) == 2


def test_notion_failure_never_stops_an_x_post(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    z = FakeZernio()
    robot, st = make(z)

    class Broken(FakeLinkNotion):
        def schema(self, ds):
            raise RuntimeError("notion down")
    robot.notion = Broken()
    robot.run()
    assert len(z.posts) == 1
