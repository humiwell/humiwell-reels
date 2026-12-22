"""The LinkedIn robot against a pretend LinkedIn: claim-then-post, never twice, music, the call budget,
no backfill, the login, and LinkedIn captions made from the real manifests in batches/."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from reels.common import BATCH_DIR, load_config
from linkedin import api, auth, settings, store
from linkedin import robot as R
from linkedin import text as X

UTC = timezone.utc
T = "2026-12-12"
P = "pod-2026-12-14"
RESULTS_TIME = datetime(2026, 12, 15, 18, 5, tzinfo=UTC)      # results 17:00 UK on trial + 3, slot 18:00 UK
POD_TIME = datetime(2026, 12, 14, 11, 50, tzinfo=UTC)


# ---- fakes ------------------------------------------------------------------------
class FakePage:
    """Stands in for linkedin.api.LinkedInPage. Counts calls through spend() like the real one."""

    def __init__(self, post_error=None, upload_error=None, uploads_fail=0):
        self.posts, self.uploads = [], []
        self.post_error, self.upload_error, self.uploads_fail = post_error, upload_error, uploads_fail
        self.spend = lambda n=1, final=False: None

    def upload_video(self, data, log=print):
        self.spend(3)                                  # init, one part, finalize
        if self.uploads_fail:
            self.uploads_fail -= 1
            raise self.upload_error or api.LinkedInError(500, "upload broke", stage="server")
        self.uploads.append(data)
        return f"urn:li:video:V{len(self.uploads)}"

    def wait_available(self, urn, log=print):
        self.spend(1)
        return "AVAILABLE"

    def create_post(self, caption, video_urn, title=""):
        self.spend(1, final=True)
        if self.post_error:
            raise self.post_error
        self.posts.append({"caption": caption, "video": video_urn, "title": title})
        return f"urn:li:share:{len(self.posts)}"


class FakeMedia:
    def __init__(self, tracks=("linkedin-one.mp3", "linkedin-two.mp3", "01-humiwell-new-light.mp3"), problem=None):
        self._tracks = [Path(t) for t in tracks]
        self.prepared = []
        self.dir = None

        class M:
            pass
        M.problem = problem if problem else (None if tracks else "no music files found")
        self.music = M()

    def tracks(self):
        return self._tracks

    def prepare(self, url, key, variant, mode, lane_cfg, track):
        self.prepared.append((url, key, variant, mode, track.name if track else None, lane_cfg.get("bed_volume")))
        p = self.dir / f"{key}_{variant}.mp4"
        p.write_bytes(b"video-bytes")
        return p


def manifest(d=T, kind=None, ids="ABFE", caption=None, **extra):
    m = {"reel": "r", "post_date": d.replace("pod-", ""),
         "caption": caption or ("Comment FIBRE for your free 30g fibre counter 🥣\n\nGood text here. It helps. ✨\n\n"
                                "Save this for later.\n\n#One #Two #Three #Four #Five"),
         "variants": [{"id": i, "hook": f"HOOK {i}", "file": f"{d}_{i}.mp4", "length_s": 10} for i in ids]}
    if kind:
        m["kind"] = kind
    m.update(extra)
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
    s = settings.linkedin_settings({"linkedin": {"dry_run": False, "org_id": "123", "start_date": "2026-12-01"}})

    def make(page, now=RESULTS_TIME, lstate=None, manifests=None, ig=None, sync_ok=True, s_over=None, media=None):
        st = lstate if lstate is not None else store.empty()

        def save(x):
            events.append("save")

        def sync(msg="x"):
            events.append(("sync", msg, json.loads(json.dumps(st))))
            return sync_ok
        media = media or FakeMedia()
        media.dir = tmp_path
        robot = R.Robot(cfg, settings._merge(s, s_over or {}), page, manifests or {T: manifest()},
                        ig or ig_state(T), st, now, media=media, sync=sync, save=save, log=lambda *_: None,
                        root=tmp_path, keywords=X.load_keywords())
        return robot, st, media
    return make, issues, events


# ---- posting ------------------------------------------------------------------------
def test_broll_winner_posts_with_music_and_claim_saved_first(env):
    make, issues, events = env
    page = FakePage()
    robot, st, media = make(page)
    robot.run()
    assert len(page.posts) == 1 and page.posts[0]["video"] == "urn:li:video:V1"
    url, key, variant, mode, track, _ = media.prepared[0]
    assert key == T and variant == "F" and mode == "add" and track.startswith(("linkedin-", "humiwell-"))
    assert url.endswith(f"/day-{T}/{T}_F.mp4")
    claim = next(e for e in events if isinstance(e, tuple) and "posting" in e[1])
    assert claim[2]["batches"][T]["status"] == "posting" and claim[2]["batches"][T]["video_urn"] == "urn:li:video:V1"
    rec = st["batches"][T]
    assert rec["status"] == "posted" and rec["post_urn"] == "urn:li:share:1"
    assert rec["url"] == "https://www.linkedin.com/feed/update/urn:li:share:1/"
    assert not issues


def test_never_twice(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page)
    robot.run()
    r2, _, _ = make(page, now=RESULTS_TIME + timedelta(hours=2), lstate=st)
    r2.run()
    assert len(page.posts) == 1


def test_waits_for_the_slot_and_the_results(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, now=datetime(2026, 12, 15, 16, 0, tzinfo=UTC))
    robot.run()
    assert page.posts == []


def test_podcast_after_instagram_with_fixed_quiet_track(env):
    make, issues, events = env
    page = FakePage()
    robot, st, media = make(page, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P))
    robot.run()
    assert len(page.posts) == 1
    _, key, variant, mode, track, vol = media.prepared[0]
    assert (key, variant, mode, track, vol) == (P, "A", "bed", "01-humiwell-new-light.mp3", 0.07)


def test_podcast_waits_for_instagram(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig={"days": {}})
    robot.run()
    assert page.posts == []


def test_podcast_caption_comes_from_notion_caption_instagram_used(env):
    make, issues, events = env
    page = FakePage()
    ig = ig_state(P)
    ig["days"][P]["caption"] = "Edited in Notion. 🌿\n\nComment WALK for your free timer\n\n#WalkUK"
    robot, st, _ = make(page, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig)
    robot.run()
    cap = page.posts[0]["caption"]
    assert cap.startswith("Edited in Notion.") and "🌿" not in cap and "Comment" not in cap
    assert "Free tool: Japanese walking timer at https://humiwell.co.uk/tools/walk/" in cap
    assert st["batches"][P]["caption_source"] == "cleaned-up Instagram caption"


def test_never_posts_without_music(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, media=FakeMedia(tracks=()))
    robot.run()
    assert page.posts == [] and issues == ["LinkedIn music missing"]


def test_podcast_track_missing_waits(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P),
                        media=FakeMedia(tracks=("linkedin-one.mp3",)))
    robot.run()
    assert page.posts == [] and issues == ["LinkedIn music missing"]


def test_no_claim_saved_means_no_post(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, sync_ok=False)
    robot.run()
    assert page.posts == [] and (st["batches"].get(T) or {}).get("status") != "posting"


def test_uncertain_post_is_unsure_with_issue_and_never_sent_again(env):
    make, issues, events = env
    page = FakePage(post_error=api.Uncertain(0, "timed out", "sent"))
    robot, st, _ = make(page)
    robot.run()
    assert st["batches"][T]["status"] == "unsure" and issues == [f"LinkedIn post unclear for {T}"]
    page.post_error = None
    for h in (1, 2, 5):
        r, _, _ = make(page, now=RESULTS_TIME + timedelta(hours=h), lstate=st)
        r.run()
    assert page.posts == [] and len(page.uploads) == 1


def test_refused_post_fails_once_and_is_not_retried(env):
    make, issues, events = env
    page = FakePage(post_error=api.LinkedInError(422, "bad commentary"))
    robot, st, _ = make(page)
    robot.run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"LinkedIn post failed for {T}"]
    page.post_error = None
    r, _, _ = make(page, now=RESULTS_TIME + timedelta(hours=1), lstate=st)
    r.run()
    assert page.posts == []


def test_crashed_claim_becomes_unsure(env):
    make, issues, events = env
    page = FakePage()
    st = store.empty()
    st["batches"][T] = {"status": "posting", "claimed_at": RESULTS_TIME.isoformat(), "variant": "F"}
    robot, st, _ = make(page, lstate=st, now=RESULTS_TIME + timedelta(hours=1))
    robot.run()
    assert st["batches"][T]["status"] == "unsure" and page.posts == []
    assert issues == [f"LinkedIn post unclear for {T}"]


def test_upload_problems_are_retried_then_given_up(env):
    make, issues, events = env
    page = FakePage(uploads_fail=3)
    robot, st, _ = make(page)
    robot.run()
    assert st["batches"][T]["status"] == "pending" and st["batches"][T]["upload_errors"] == 1
    for h in (1, 2):
        r, _, _ = make(page, now=RESULTS_TIME + timedelta(hours=h), lstate=st)
        r.run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"LinkedIn upload failed for {T}"]
    assert page.posts == []


def test_upload_works_on_a_later_run(env):
    make, issues, events = env
    page = FakePage(uploads_fail=1)
    robot, st, _ = make(page)
    robot.run()
    r, _, _ = make(page, now=RESULTS_TIME + timedelta(hours=1), lstate=st)
    r.run()
    assert len(page.posts) == 1 and st["batches"][T]["status"] == "posted"


def test_call_budget_stops_and_resets_next_uk_day(env):
    make, issues, events = env
    page = FakePage()
    st = store.empty()
    st["calls"] = {"day": "2026-12-15", "count": 78}
    robot, st, _ = make(page, lstate=st)
    robot.run()
    assert page.posts == [] and st["calls"]["count"] <= 80
    assert (st["batches"].get(T) or {}).get("status") in (None, "pending")
    r, _, _ = make(page, now=datetime(2026, 12, 16, 18, 5, tzinfo=UTC), lstate=st, s_over={"max_age_days": 5})
    r.run()
    assert len(page.posts) == 1 and st["calls"] == {"day": "2026-12-16", "count": 5}


def test_budget_keeps_the_last_call_for_the_post():
    st = store.empty()
    b = R.Budget(st, load_config(), {"daily_call_limit": 3}, RESULTS_TIME)
    b.spend(2)
    with pytest.raises(api.BudgetSpent):
        b.spend(1)
    b.spend(1, final=True)
    assert b.left() == 0


def test_at_most_two_posts_a_day(env):
    make, issues, events = env
    page = FakePage()
    st = store.empty()
    for k in ("pod-2026-12-15", "2026-12-11"):
        st["batches"][k] = {"status": "posted", "claimed_at": RESULTS_TIME.isoformat(), "video_id": "x"}
    robot, st, _ = make(page, lstate=st)
    robot.run()
    assert page.posts == []


def test_dry_run_posts_and_saves_nothing(env):
    make, issues, events = env
    page = FakePage()
    robot, st, media = make(page, s_over={"dry_run": True})
    robot.run()
    assert page.posts == [] and media.prepared == [] and st["batches"] == {} and events == []


def test_manifest_can_skip_linkedin(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, manifests={T: manifest(linkedin={"skip": True})})
    robot.run()
    assert page.posts == []


def test_no_backfill_from_the_first_live_day(env):
    make, issues, events = env
    page = FakePage()
    old = "pod-2026-12-13"
    ms = {old: manifest(old, kind="podcast", ids="A"), P: manifest(P, kind="podcast", ids="A")}
    robot, st, _ = make(page, now=POD_TIME, manifests=ms, ig=ig_state(old, P), s_over={"start_date": ""})
    robot.run()
    assert st["live_since"] == "2026-12-14"
    assert len(page.posts) == 1 and P in st["batches"] and old not in st["batches"]
    d = next(x for x in robot.plan() if x.key == old)
    assert d.status == "skip" and "no backfill" in d.reason


def test_lane_start_date(env):
    make, issues, events = env
    page = FakePage()
    robot, st, _ = make(page, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P),
                        s_over={"podcast": {"start_date": "2026-12-15"}})
    robot.run()
    assert page.posts == []


def test_missing_captions_lists_batches_without_a_linkedin_caption(env):
    make, issues, events = env
    k2 = "2026-12-13"
    ms = {T: manifest(), k2: manifest(k2, linkedin={"caption": "Written for LinkedIn."})}
    robot, st, _ = make(FakePage(), now=datetime(2026, 12, 14, 9, 0, tzinfo=UTC), manifests=ms, ig=ig_state(T, k2))
    keys = [d.key for d in robot.missing_captions()]
    assert keys == [T]


# ---- captions on the real manifests --------------------------------------------------
REAL = sorted(p.parent.name for p in BATCH_DIR.glob("*/manifest.json"))
S = settings.linkedin_settings({})
KW = X.load_keywords()


def _real(key):
    return json.loads((BATCH_DIR / key / "manifest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", REAL)
def test_every_real_caption_is_clean_professional_and_fits(key):
    m = _real(key)
    cap, source = X.caption(m, S, keywords=KW)
    # A hand-written manifest linkedin.caption (13 and 30 Nov) wins over the cleaned-up Instagram caption.
    assert source in ("cleaned-up Instagram caption", "manifest linkedin.caption")
    assert len(api.little_text(cap)) <= api.MAX_CAPTION
    assert not X._EMOJI.search(cap)
    low = cap.lower()
    for bad in ("link in bio", "save this", "tag a friend", "tag them", "send this to", "comment "):
        assert bad not in low, (key, bad)
    if (m.get("linkedin") or {}).get("caption") and str(m.get("reel", "")).startswith("launch-"):   # launch ad films link to the app
        assert "https://humiwell.co.uk/app/" in cap
    elif m.get("tools_link") is False:   # a reel Sajjad wanted with no link (Just thoughts, 21 Dec 2026)
        pass
    else:
        assert "Free wellness tools: https://humiwell.co.uk/tools/" in cap
    last = cap.splitlines()[-1]
    if X.T.hashtags(m["caption"]):
        assert last.startswith("#") and len(last.split()) <= 3
    word = X.comment_keyword(m["caption"])
    if word and word in KW and KW[word].get("slug") not in ("all-tools",):
        assert f"at {X.tool_link(KW[word], S['link'])}" in cap


def test_real_broll_caption_has_hook_first_and_tool_line_last():
    cap, _ = X.caption(_real("2026-12-08"), S, keywords=KW)
    assert cap.startswith("The supermarket says we need protein in everything")
    assert "Free tool: 30g fibre counter at https://humiwell.co.uk/tools/fibre/" in cap
    assert cap.index("Free tool:") > cap.index("Team protein or team fibre?")


def test_real_podcast_caption_drops_save_and_send_lines():
    cap, _ = X.caption(_real("pod-2026-12-18"), S, keywords=KW)
    assert "Save this" not in cap and "send it to" not in cap
    assert cap.startswith("What if you chose this life?") and cap.endswith("#AlanWatts #Philosophy #Consciousness")


def test_unknown_keyword_drops_the_line_and_gives_no_link():
    m = manifest(caption="Good hook.\n\nComment XYZZY for your free thing 🌟\n\n#One")
    cap, _ = X.caption(m, S, keywords=KW)
    assert "XYZZY" not in cap and "Free tool" not in cap and cap.startswith("Good hook.")


def test_caption_priority_manifest_then_notion_then_cleanup():
    m = dict(_real("pod-2026-12-17"), linkedin={"caption": "Hand written (for LinkedIn)."})
    assert X.caption(m, S, notion_caption="From Notion.", keywords=KW) == \
        ("Hand written (for LinkedIn).", "manifest linkedin.caption")
    m2 = _real("pod-2026-12-17")
    assert X.caption(m2, S, notion_caption="From Notion.", keywords=KW) == ("From Notion.", 'Notion "LinkedIn caption"')
    assert X.caption(m2, S, notion_caption="  ", keywords=KW)[1] == "cleaned-up Instagram caption"


def test_notion_caption_property_is_read_and_missing_is_none():
    class N:
        def __init__(self, props):
            self.props = props

        def page(self, pid):
            return {"properties": self.props}
    with_prop = N({"LinkedIn caption": {"type": "rich_text", "rich_text": [{"plain_text": "Line one. "},
                                                                         {"plain_text": "Line two."}]}})
    assert X.notion_caption(with_prop, "p1") == "Line one. Line two."
    assert X.notion_caption(N({"Status": {}}), "p1") is None
    assert X.notion_caption(None, "p1") is None


def test_keywords_copied_from_the_dm_bot():
    assert X.tool_link(KW["FIBRE"], S["link"]) == "https://humiwell.co.uk/tools/fibre/"
    assert KW["FIBER"]["keyword"] == "FIBRE"
    assert X.tool_link(KW["MENOPAUSE"], S["link"]) == "https://humiwell.co.uk/tools/meno/"
    assert "HWTEST" not in KW


def test_little_text_escapes_reserved_but_keeps_hashtags():
    assert api.little_text("Hi (there) #Gut_ok a_b @me") == "Hi \\(there\\) #Gut\\_ok a\\_b \\@me"


# ---- the API client against a pretend HTTP layer -------------------------------------
class Resp:
    def __init__(self, status=200, body=None, headers=None, text=""):
        self.status_code, self._body, self.headers, self.text = status, body, headers or {}, text or json.dumps(body)

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeHTTP:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, part), handler in self.routes.items():
            if m == method and part in url:
                out = handler(kw) if callable(handler) else handler
                if isinstance(out, list):
                    out = out.pop(0) if len(out) > 1 else out[0]
                if isinstance(out, Exception):
                    raise out
                return out
        raise AssertionError(f"unexpected {method} {url}")


def _routes(post=None, status=None, init=None):
    init_body = {"value": {"video": "urn:li:video:C1", "uploadToken": "tok",
                           "uploadInstructions": [{"uploadUrl": "https://up/1", "firstByte": 0, "lastByte": 3},
                                                  {"uploadUrl": "https://up/2", "firstByte": 4, "lastByte": 7}]}}
    return {("POST", "initializeUpload"): init or Resp(200, init_body),
            ("PUT", "https://up/"): Resp(200, {}, headers={"etag": "e"}),
            ("POST", "finalizeUpload"): Resp(200, {}),
            ("GET", "/videos/"): status or [Resp(200, {"status": "PROCESSING"}), Resp(200, {"status": "AVAILABLE"})],
            ("POST", "/rest/posts"): post or Resp(201, {}, headers={"x-restli-id": "urn:li:share:9"})}


def _page(http, **kw):
    sleeps = []
    p = api.LinkedInPage("SECRET-TOKEN-123", "123", "202611", http=http, sleep=sleeps.append, **kw)
    return p, sleeps


def test_upload_wait_and_post_send_the_right_requests():
    http = FakeHTTP(_routes())
    page, sleeps = _page(http)
    urn = page.upload_video(b"12345678", log=lambda *_: None)
    assert page.wait_available(urn) == "AVAILABLE" and sleeps == [15]
    assert page.create_post("Hello (world) #Tag", urn, "Title") == "urn:li:share:9"
    init = http.calls[0]
    h = init[2]["headers"]
    assert h["LinkedIn-Version"] == "202611" and h["X-Restli-Protocol-Version"] == "2.0.0"
    assert init[2]["json"]["initializeUploadRequest"]["owner"] == "urn:li:organization:123"
    assert init[2]["json"]["initializeUploadRequest"]["fileSizeBytes"] == 8
    puts = [c for c in http.calls if c[0] == "PUT"]
    assert [c[2]["data"] for c in puts] == [b"1234", b"5678"]
    fin = next(c for c in http.calls if "finalizeUpload" in c[1])[2]["json"]["finalizeUploadRequest"]
    assert fin == {"video": "urn:li:video:C1", "uploadToken": "tok", "uploadedPartIds": ["e", "e"]}
    assert any("/videos/urn%3Ali%3Avideo%3AC1" in c[1] for c in http.calls)
    body = http.calls[-1][2]["json"]
    assert body["author"] == "urn:li:organization:123" and body["visibility"] == "PUBLIC"
    assert body["lifecycleState"] == "PUBLISHED" and body["distribution"]["feedDistribution"] == "MAIN_FEED"
    assert body["content"]["media"]["id"] == "urn:li:video:C1"
    assert body["commentary"] == "Hello \\(world\\) #Tag"


def test_upload_steps_retry_once_after_a_server_error():
    http = FakeHTTP(_routes(init=[Resp(503, {"message": "busy"}), Resp(200, _routes()[("POST", "initializeUpload")]._body)]))
    page, _ = _page(http)
    assert page.upload_video(b"12345678", log=lambda *_: None) == "urn:li:video:C1"
    assert sum(1 for c in http.calls if "initializeUpload" in c[1]) == 2


@pytest.mark.parametrize("answer", [requests.ConnectionError("reset"), Resp(502, None, text="bad gateway")])
def test_post_without_clear_answer_is_uncertain_and_sent_once(answer):
    http = FakeHTTP(_routes(post=answer))
    page, _ = _page(http)
    with pytest.raises(api.Uncertain):
        page.create_post("x", "urn:li:video:C1")
    assert sum(1 for c in http.calls if c[1].endswith("/rest/posts")) == 1


def test_refused_post_is_a_plain_error_and_token_never_shows():
    http = FakeHTTP(_routes(post=Resp(403, {"message": "denied for SECRET-TOKEN-123"})))
    page, _ = _page(http)
    with pytest.raises(api.LinkedInError) as e:
        page.create_post("x", "urn:li:video:C1")
    assert not isinstance(e.value, api.Uncertain) and "SECRET-TOKEN-123" not in str(e.value)


def test_processing_wait_gives_up_after_twenty_checks():
    http = FakeHTTP(_routes(status=[Resp(200, {"status": "PROCESSING"})]))
    page, sleeps = _page(http)
    with pytest.raises(api.LinkedInError):
        page.wait_available("urn:li:video:C1")
    assert len(sleeps) == 20 and set(sleeps) == {15}


def test_every_call_is_counted():
    http = FakeHTTP(_routes())
    n = []
    page, _ = _page(http, spend=lambda k=1, final=False: n.append(k))
    urn = page.upload_video(b"12345678", log=lambda *_: None)
    page.wait_available(urn)
    page.create_post("x", urn)
    assert sum(n) == len(http.calls) == 7


# ---- login ----------------------------------------------------------------------------
@pytest.fixture
def login_env(monkeypatch):
    for n in (auth.CLIENT_ID, auth.CLIENT_SECRET, auth.TOKEN, auth.REFRESH, "GH_SECRETS_TOKEN"):
        monkeypatch.delenv(n, raising=False)
    opened = []
    monkeypatch.setattr(auth, "open_issue", lambda title, body, dry=False, labels=(): opened.append((title, body)))
    return opened


def test_not_connected_logs_only(login_env):
    s = settings.linkedin_settings({})
    log = []
    assert auth.check(s, store.empty(), RESULTS_TIME, log=log.append) is None
    assert "LinkedIn not connected yet" in log[0] and login_env == []


def test_app_set_but_no_login_opens_login_issue(login_env, monkeypatch):
    monkeypatch.setenv(auth.CLIENT_ID, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET, "csecret-value")
    s = settings.linkedin_settings({"linkedin": {"org_id": "123"}})
    st = store.empty()
    assert auth.check(s, st, RESULTS_TIME, log=lambda *_: None) is None
    title, body = login_env[0]
    assert title == auth.LOGIN_TITLE
    assert "redirect_uri=https%3A%2F%2Fhumiwell.github.io%2Fhumiwell-reels%2Flinkedin-login%2F" in body
    assert "scope=r_organization_social%20w_organization_social" in body
    auth.check(s, st, RESULTS_TIME + timedelta(hours=1), log=lambda *_: None)
    assert len(login_env) == 1                              # at most once a day


def test_login_from_issue_saves_secret_not_file(login_env, monkeypatch):
    monkeypatch.setenv(auth.CLIENT_ID, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET, "csecret-value")
    monkeypatch.setenv("GH_SECRETS_TOKEN", "gh")
    saved, finished = {}, []
    http = FakeHTTP({("POST", "accessToken"): Resp(200, {"access_token": "NEW-ACCESS-TOKEN", "expires_in": 5184000,
                                                        "scope": "r_organization_social,w_organization_social"})})
    s = settings.linkedin_settings({"linkedin": {"org_id": "123"}})
    st = store.empty()
    code = auth.login(s, st, "code: AQabc-123\n\nDo not change anything.", 7, RESULTS_TIME, http=http,
                      log=lambda *_: None, set_secret=lambda k, v: saved.update({k: v}) or True,
                      finish=lambda n, c, new_body=None: finished.append((n, c, new_body)),
                      close=lambda *a: None)
    assert code == 0 and saved == {auth.TOKEN: "NEW-ACCESS-TOKEN"}
    assert http.calls[0][2]["data"]["code"] == "AQabc-123"
    assert "NEW-ACCESS-TOKEN" not in json.dumps(st) and st["token"]["expires_at"].startswith("2027-02-13")
    assert finished[0][0] == 7 and finished[0][2] == "(login code removed)"


def test_login_without_post_permission_fails(login_env, monkeypatch):
    monkeypatch.setenv(auth.CLIENT_ID, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET, "csecret-value")
    monkeypatch.setenv("GH_SECRETS_TOKEN", "gh")
    http = FakeHTTP({("POST", "accessToken"): Resp(200, {"access_token": "A", "scope": "r_organization_social"})})
    saved = {}
    code = auth.login(settings.linkedin_settings({}), store.empty(), "code: X1", 7, RESULTS_TIME, http=http,
                      log=lambda *_: None, set_secret=lambda k, v: saved.update({k: v}) or True,
                      finish=lambda *a, **k: None, close=lambda *a: None)
    assert code == 1 and saved == {}


def _connected(monkeypatch, refresh=False):
    monkeypatch.setenv(auth.CLIENT_ID, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET, "csecret-value")
    monkeypatch.setenv(auth.TOKEN, "OLD-ACCESS-TOKEN")
    if refresh:
        monkeypatch.setenv(auth.REFRESH, "REFRESH-TOKEN-1")
    return settings.linkedin_settings({"linkedin": {"org_id": "123"}})


def test_reminder_ten_days_before_expiry(login_env, monkeypatch):
    s = _connected(monkeypatch)
    st = store.empty()
    st["token"] = {"expires_at": (RESULTS_TIME + timedelta(days=9)).isoformat(), "checked_at": RESULTS_TIME.isoformat()}
    assert auth.check(s, st, RESULTS_TIME, log=lambda *_: None) == "OLD-ACCESS-TOKEN"
    assert login_env[0][0].startswith("LinkedIn Page login runs out on 2026-12-24")
    st["token"]["expires_at"] = (RESULTS_TIME - timedelta(days=1)).isoformat()
    assert auth.check(s, st, RESULTS_TIME, log=lambda *_: None) is None
    assert login_env[-1][0] == "LinkedIn Page login has run out"


def test_refresh_token_renews_by_itself(login_env, monkeypatch):
    s = _connected(monkeypatch, refresh=True)
    st = store.empty()
    st["token"] = {"expires_at": (RESULTS_TIME + timedelta(days=5)).isoformat(), "checked_at": RESULTS_TIME.isoformat()}
    http = FakeHTTP({("POST", "accessToken"): Resp(200, {"access_token": "RENEWED-TOKEN", "expires_in": 5184000,
                                                        "refresh_token": "REFRESH-TOKEN-1"})})
    saved = {}
    monkeypatch.setattr(auth, "close_issues", lambda *a: None)
    tok = auth.check(s, st, RESULTS_TIME, http=http, log=lambda *_: None,
                     set_secret=lambda k, v: saved.update({k: v}) or True)
    assert tok == "RENEWED-TOKEN" and saved[auth.TOKEN] == "RENEWED-TOKEN" and login_env == []
    assert http.calls[0][2]["data"]["grant_type"] == "refresh_token"


def test_daily_introspect_catches_a_cancelled_login(login_env, monkeypatch):
    s = _connected(monkeypatch)
    http = FakeHTTP({("POST", "introspectToken"): Resp(200, {"active": False})})
    assert auth.check(s, store.empty(), RESULTS_TIME, http=http, log=lambda *_: None) is None
    assert login_env[0][0] == "LinkedIn Page login is not valid"


# ---- wiring ---------------------------------------------------------------------------
def test_config_linkedin_block_is_valid_and_safe():
    s = settings.linkedin_settings(load_config())
    assert settings.problems(s) == []
    assert s["dry_run"] is False and s["scopes"] == "r_organization_social w_organization_social"
    assert s["podcast"]["slot"] == "11:45" and s["broll"]["slot"] == "18:00" and s["broll"]["pick"] == "winner"
    assert s["music"]["folder"] == "linkedin" and s["max_posts_per_day"] in (2, 3, 4)   # 3-4 while the app launch films run


def test_settings_problems_are_reported():
    bad = settings.problems(settings.linkedin_settings({"linkedin": {"org_id": "urn:li:organization:1",
                                                                     "daily_call_limit": 150}}))
    assert any("org_id" in p for p in bad) and any("daily_call_limit" in p for p in bad)


def test_instagram_robot_starts_linkedin_after_a_podcast():
    from reels.publish import linkedin_trigger
    assert linkedin_trigger({"linkedin": {"enabled": True, "podcast": {"enabled": True}}})
    assert not linkedin_trigger({"linkedin": {"enabled": False}})
    assert not linkedin_trigger({})


def test_music_folder_is_linkedin_only_and_youtube_leaves_it_out(tmp_path):
    from shorts import media
    from shorts import settings as ysettings
    (tmp_path / "linkedin").mkdir()
    (tmp_path / "linkedin" / "li-calm.mp3").write_bytes(b"x")
    (tmp_path / "yt-track.mp3").write_bytes(b"x")
    s = settings.linkedin_settings({"linkedin": {"music": {"local_dir": str(tmp_path)}}})
    assert [t.name for t in media.Music(s, tmp_path).tracks()] == ["li-calm.mp3"]
    y = ysettings.youtube_settings({"youtube": {"music": {"local_dir": str(tmp_path)}}})
    assert [t.name for t in media.Music(y, tmp_path).tracks()] == ["yt-track.mp3"]
    assert media.pick_track([Path("linkedin/li-calm.mp3")], "pod-2026-12-14", fixed="linkedin/li-calm.mp3").name == "li-calm.mp3"


def test_missing_linkedin_folder_explains_itself(tmp_path):
    from shorts import media
    s = settings.linkedin_settings({"linkedin": {"music": {"local_dir": str(tmp_path)}}})
    m = media.Music(s, tmp_path)
    assert m.tracks() == [] and "linkedin/" in m.problem


def test_cli_run_without_secrets_is_a_clean_no_op(monkeypatch, capsys):
    from linkedin import __main__ as cli
    for n in (auth.CLIENT_ID, auth.CLIENT_SECRET, auth.TOKEN, "GITHUB_TOKEN"):
        monkeypatch.delenv(n, raising=False)
    cfg, s = settings.load()
    s["dry_run"] = False
    from reels.common import load_manifests
    ms, _ = load_manifests()
    assert cli.run(cfg, s, ms, []) == 0
    out = capsys.readouterr().out
    assert "LinkedIn not connected yet" in out and "[issue" not in out
    assert not store.STATE_FILE.exists()


def test_broll_rotation_never_uses_the_podcast_bed(tmp_path):
    from pathlib import Path
    from linkedin import settings as S
    from linkedin.robot import Robot
    s = S.load()
    s = s[1] if isinstance(s, tuple) else s
    names = ["01-humiwell-new-light.mp3", "02-humiwell-easy-day.mp3", "03-humiwell-bright-morning.mp3"]
    tracks = [Path(tmp_path / n) for n in names]

    class M:
        def tracks(self):
            return tracks
    r = Robot.__new__(Robot)
    r.s, r.media = s, M()
    broll = S.lane_settings(s, "broll")
    podcast = S.lane_settings(s, "podcast")
    picked = {r._track(f"2026-12-{d:02d}", {}, broll).name for d in range(1, 29)}
    assert picked == {"02-humiwell-easy-day.mp3", "03-humiwell-bright-morning.mp3"}
    assert r._track("pod-2026-12-20", {}, podcast).name == "01-humiwell-new-light.mp3"


# ---- catch-up of older videos (13 Dec 2026) -----------------------------------------
OLD1, OLD2 = "pod-2026-11-20", "pod-2026-11-21"
CU = {"catch_up": {"span": "2026-11-01..2026-12-12", "per_day": 2, "gap_minutes": 120}}


def _cu(env, now, lstate=None, s_over=CU):
    make, issues, events = env
    page = FakePage()
    mans = {T: manifest(), OLD1: manifest(OLD1, kind="podcast", ids="A"), OLD2: manifest(OLD2, kind="podcast", ids="A")}
    robot, st, media = make(page, now=now, lstate=lstate, manifests=mans, ig=ig_state(T, OLD1, OLD2), s_over=s_over)
    return robot, st, page


def test_catch_up_posts_oldest_first_and_never_counts_as_normal(env):
    robot, st, page = _cu(env, datetime(2026, 12, 13, 9, 30, tzinfo=UTC))
    robot.run()
    assert len(page.posts) == 1 and st["batches"][OLD1]["status"] == "posted" and st["batches"][OLD1]["catch_up"]
    assert OLD2 not in st["batches"] and robot.posts_today() == 0


def test_catch_up_waits_for_the_gap_then_posts_the_next(env):
    robot, st, page = _cu(env, datetime(2026, 12, 13, 9, 30, tzinfo=UTC))
    robot.run()
    robot2, st2, page2 = _cu(env, datetime(2026, 12, 13, 10, 30, tzinfo=UTC), lstate=st)
    robot2.run()
    assert not page2.posts and "under 120 minutes" in robot2.catch_up_wait()
    robot3, st3, page3 = _cu(env, datetime(2026, 12, 13, 13, 0, tzinfo=UTC), lstate=st)
    robot3.run()
    assert len(page3.posts) == 1 and st["batches"][OLD2]["status"] == "posted"


def test_catch_up_rules_hours_slots_per_day_and_off(env):
    r, _, page = _cu(env, datetime(2026, 12, 13, 22, 0, tzinfo=UTC))
    r.run()
    assert not page.posts and "between 08:00 and 21:00" in r.catch_up_wait()
    r, _, page = _cu(env, datetime(2026, 12, 13, 11, 0, tzinfo=UTC))
    assert "podcast post is due at 11:45" in r.catch_up_wait()
    done = store.empty()
    for k, h in ((OLD1, 8), (OLD2, 8)):
        done["batches"][k] = {"status": "posted", "catch_up": True, "video_id": "x",
                              "claimed_at": datetime(2026, 12, 13, h, 0, tzinfo=UTC).isoformat()}
    r, _, _ = _cu(env, datetime(2026, 12, 13, 15, 0, tzinfo=UTC), lstate=done)
    assert "already 2 catch-up posts today" in r.catch_up_wait()
    r, _, page = _cu(env, datetime(2026, 12, 13, 9, 30, tzinfo=UTC), s_over={"catch_up": {"span": ""}})
    r.run()
    assert not page.posts and r.catch_up_plan() == []


def test_catch_up_leaves_batches_the_normal_lane_is_waiting_for(env):
    robot, st, page = _cu(env, datetime(2026, 12, 13, 9, 30, tzinfo=UTC))
    assert T in {d.key for d in robot.plan() if d.status == "waiting"}
    assert T not in {d.key for d in robot.catch_up_plan()}


def test_catch_up_never_in_dry_run(env):
    robot, st, page = _cu(env, datetime(2026, 12, 13, 9, 30, tzinfo=UTC),
                          s_over={**CU, "dry_run": True})
    robot.run()
    assert not page.posts and not st["batches"]


# ---- Notion link write-back -------------------------------------------------------------
def test_notion_gets_the_linkedin_link_and_backfills_older_posts(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    st = store.empty()
    old = "https://www.linkedin.com/feed/update/urn:li:ugcPost:1/"
    st["batches"]["pod-2026-12-11"] = {"status": "posted", "post_urn": "urn:li:ugcPost:1", "url": old}
    page, n = FakePage(), FakeLinkNotion()
    robot, st, media = make(page, lstate=st)
    robot.notion = n
    robot.run()
    assert st["batches"][T]["status"] == "posted"
    new = st["batches"][T]["url"]
    assert sorted(n.updates) == [("row20261211", {"LinkedIn": {"url": old}}),
                                 ("row20261215", {"LinkedIn": {"url": new}})]
    robot, _, _ = make(page, lstate=st)
    robot.notion = n
    robot.run()
    assert len(n.updates) == 2 and len(page.posts) == 1


def test_notion_failure_never_stops_a_linkedin_post(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    page = FakePage()
    robot, st, media = make(page)
    robot.notion = FakeLinkNotion(fail=1)
    robot.run()
    assert len(page.posts) == 1 and st["batches"][T]["notion"]["link_tries"] == 1
