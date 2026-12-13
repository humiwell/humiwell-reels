"""The Pinterest robot against a pretend Pinterest: the login and its renewal (rotating refresh tokens), the video
upload + processing wait + Pin calls, claim-then-pin (never twice), practice mode, the sandbox, the Pin's words
and link, and a missing pinterest: block."""
import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from reels.common import BATCH_DIR, load_config
from pinterest import api, auth, settings, store
from pinterest import __main__ as cli
from pinterest import robot as R
from pinterest import text as X

UTC = timezone.utc
T = "2026-12-12"
P = "pod-2026-12-14"
RESULTS_TIME = datetime(2026, 12, 15, 18, 5, tzinfo=UTC)      # results 17:00 UK on trial + 3, slot 18:00 UK
POD_TIME = datetime(2026, 12, 14, 11, 50, tzinfo=UTC)
LIVE = settings.PRODUCTION


@pytest.fixture(autouse=True)
def _private_state(tmp_path, monkeypatch):
    """No test may write the real state/pinterest.json."""
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "pinterest.json")
    for n in (auth.APP_ID, auth.APP_SECRET, auth.TOKEN, auth.REFRESH, "GH_SECRETS_TOKEN", "FORCE_DRY_RUN",
              "PINTEREST_CONFIG"):
        monkeypatch.delenv(n, raising=False)


# ---- fakes ------------------------------------------------------------------------
class Resp:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else json.dumps(body if body is not None else {})
        self.content = self.text.encode() if (body is not None or text) else b""
        self.headers = {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHTTP:
    """Answers each call with the next answer queued for its (method, path-start)."""

    def __init__(self, answers):
        self.answers = answers          # list of (method, url-contains, Resp or Exception)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for i, (m, part, ans) in enumerate(self.answers):
            if m == method and part in url:
                self.answers.pop(i)
                if isinstance(ans, Exception):
                    raise ans
                return ans
        raise AssertionError(f"unexpected call {method} {url}")


class FakeAccount:
    """Stands in for pinterest.api.PinterestAccount. Counts calls through spend() like the real one."""

    def __init__(self, pin_error=None, upload_error=None, uploads_fail=0, boards=({"id": "777", "name": "Healthy habits"},)):
        self.pins, self.uploads, self.board_reads = [], [], 0
        self.pin_error, self.upload_error, self.uploads_fail = pin_error, upload_error, uploads_fail
        self._boards = list(boards)
        self.spend = lambda n=1, final=False: None

    def find_board(self, name):
        self.spend(1)
        self.board_reads += 1
        return next((b for b in self._boards if b["name"].lower() == str(name).lower()), None)

    def upload_video(self, data, log=print):
        self.spend(2)                                  # register + S3 upload
        if self.uploads_fail:
            self.uploads_fail -= 1
            raise self.upload_error or api.PinterestError(500, "upload broke", stage="server")
        self.uploads.append(data)
        return f"M{len(self.uploads)}"

    def wait_ready(self, media_id, log=print):
        self.spend(1)
        return "succeeded"

    def create_pin(self, board_id, title, description, link, alt_text, media_id, cover):
        self.spend(1, final=True)
        if self.pin_error:
            raise self.pin_error
        self.pins.append({"board": board_id, "title": title, "description": description, "link": link,
                          "alt": alt_text, "media": media_id, "cover": cover})
        return f"10{len(self.pins)}"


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
         "variants": [{"id": i, "hook": f"HOOK {i} — about fibre", "file": f"{d}_{i}.mp4", "length_s": 10}
                      for i in ids]}
    if kind:
        m["kind"] = kind
    m.update(extra)
    return m


def ig_state(*keys):
    return {"days": {k: {"variants": {i: {"status": "posted"} for i in "ABFE"}} for k in keys}}


def live_settings(**over):
    block = {"dry_run": False, "api_base": LIVE, "start_date": "2026-12-01"}
    block.update(over)
    return settings.pinterest_settings({"pinterest": block})


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / f"{T}.json").write_text(json.dumps({"winner": "F", "trusted": True}))
    issues, events = [], []
    monkeypatch.setattr(R, "open_issue", lambda title, body, dry=False, labels=(): issues.append(title))
    cfg = load_config()

    def make(account, now=RESULTS_TIME, pstate=None, manifests=None, ig=None, sync_ok=True, s_over=None, media=None):
        st = pstate if pstate is not None else store.empty()

        def save(x):
            events.append("save")

        def sync(msg="x"):
            events.append(("sync", msg, json.loads(json.dumps(st))))
            return sync_ok
        media = media or FakeMedia()
        media.dir = tmp_path
        robot = R.Robot(cfg, live_settings(**(s_over or {})), account, manifests or {T: manifest()},
                        ig or ig_state(T), st, now, media=media, sync=sync, save=save, log=lambda *_: None,
                        root=tmp_path, cover=lambda path, sec: base64.b64encode(b"jpeg").decode())
        return robot, st, media
    return make, issues, events


# ---- posting ------------------------------------------------------------------------
def test_broll_winner_pins_with_music_cover_and_claim_saved_first(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, media = make(acct)
    robot.run()
    assert len(acct.pins) == 1
    pin = acct.pins[0]
    assert pin["board"] == "777" and pin["media"] == "M1"
    assert pin["cover"] == {"cover_image_data": base64.b64encode(b"jpeg").decode(),
                            "cover_image_content_type": "image/jpeg"}
    url, key, variant, mode, track, _ = media.prepared[0]
    assert key == T and variant == "F" and mode == "add" and track.startswith("linkedin-")
    assert url.endswith(f"/day-{T}/{T}_F.mp4")
    claim = next(e for e in events if isinstance(e, tuple) and "pinning" in e[1])
    assert claim[2]["batches"][T]["status"] == "posting" and claim[2]["batches"][T]["media_id"] == "M1"
    rec = st["batches"][T]
    assert rec["status"] == "posted" and rec["pin_id"] == "101"
    assert rec["url"] == "https://www.pinterest.com/pin/101/"
    assert st["board"]["id"] == "777" and st["live_since"] == "2026-12-15"
    assert not issues


def test_never_twice(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, _ = make(acct)
    robot.run()
    r2, _, _ = make(acct, now=RESULTS_TIME + timedelta(hours=2), pstate=st)
    r2.run()
    assert len(acct.pins) == 1 and acct.board_reads == 1      # the board id is remembered too


def test_podcast_after_instagram_with_fixed_quiet_track(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, media = make(acct, now=POD_TIME, manifests={P: manifest(P, kind="podcast", ids="A")}, ig=ig_state(P))
    robot.run()
    assert len(acct.pins) == 1
    _, key, variant, mode, track, vol = media.prepared[0]
    assert (key, variant, mode, track, vol) == (P, "A", "bed", "01-humiwell-new-light.mp3", 0.18)


def test_waits_for_slot_and_results(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, _ = make(acct, now=datetime(2026, 12, 15, 16, 0, tzinfo=UTC))
    robot.run()
    assert acct.pins == []


def test_dry_run_pins_and_saves_nothing(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, media = make(acct, s_over={"dry_run": True})
    assert robot.run() == 0
    assert acct.pins == [] and acct.uploads == [] and media.prepared == []
    assert events == [] and st["batches"] == {} and not st["live_since"]


def test_sandbox_is_always_practice(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, media = make(acct, s_over={"api_base": settings.SANDBOX})
    assert robot.sandbox_practice and robot.dry
    robot.run()
    assert acct.pins == [] and acct.uploads == [] and events == []


def test_no_claim_saved_means_no_pin(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, _ = make(acct, sync_ok=False)
    robot.run()
    assert acct.pins == [] and (st["batches"].get(T) or {}).get("status") != "posting"


def test_uncertain_pin_is_unsure_with_issue_and_never_sent_again(env):
    make, issues, events = env
    acct = FakeAccount(pin_error=api.Uncertain(0, "timeout", "sent"))
    robot, st, _ = make(acct)
    robot.run()
    assert st["batches"][T]["status"] == "unsure" and issues == [f"Pinterest Pin unclear for {T}"]
    acct.pin_error = None
    r2, _, _ = make(acct, now=RESULTS_TIME + timedelta(hours=1), pstate=st)
    r2.run()
    assert acct.pins == []


def test_crashed_claim_becomes_unsure(env):
    make, issues, events = env
    st = store.empty()
    st["live_since"] = "2026-12-01"
    st["batches"][T] = {"status": "posting", "claimed_at": RESULTS_TIME.isoformat()}
    acct = FakeAccount()
    robot, st, _ = make(acct, pstate=st)
    robot.run()
    assert st["batches"][T]["status"] == "unsure" and acct.pins == []
    assert issues == [f"Pinterest Pin unclear for {T}"]


def test_refused_pin_fails_once_and_is_not_retried(env):
    make, issues, events = env
    acct = FakeAccount(pin_error=api.PinterestError(400, "bad"))
    robot, st, _ = make(acct)
    robot.run()
    assert st["batches"][T]["status"] == "failed" and issues == [f"Pinterest Pin failed for {T}"]
    acct.pin_error = None
    r2, _, _ = make(acct, now=RESULTS_TIME + timedelta(hours=1), pstate=st)
    r2.run()
    assert acct.pins == []


def test_rate_limited_pin_stays_pending_and_goes_later(env):
    make, issues, events = env
    acct = FakeAccount(pin_error=api.RateLimited(429, "slow down"))
    robot, st, _ = make(acct)
    robot.run()
    assert st["batches"][T]["status"] == "pending" and "claimed_at" not in st["batches"][T]
    acct.pin_error = None
    r2, _, _ = make(acct, now=RESULTS_TIME + timedelta(hours=1), pstate=st)
    r2.run()
    assert len(acct.pins) == 1


def test_upload_problems_are_retried_then_given_up(env):
    make, issues, events = env
    acct = FakeAccount(uploads_fail=5)
    robot, st, _ = make(acct)
    for h in range(3):
        r, st, _ = make(acct, now=RESULTS_TIME + timedelta(hours=h), pstate=st)
        r.run()
    assert st["batches"][T]["status"] == "failed" and st["batches"][T]["upload_errors"] == 3
    assert issues == [f"Pinterest upload failed for {T}"] and acct.pins == []


def test_never_pins_without_music(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, _ = make(acct, media=FakeMedia(tracks=()))
    robot.run()
    assert acct.pins == [] and issues == ["Pinterest music missing"]


def test_missing_board_opens_issue_and_uploads_nothing(env):
    make, issues, events = env
    acct = FakeAccount(boards=())
    robot, st, media = make(acct)
    robot.run()
    assert acct.uploads == [] and media.prepared == [] and issues == ["Pinterest board missing"]


def test_board_id_in_config_skips_the_lookup(env):
    make, issues, events = env
    acct = FakeAccount(boards=())
    robot, st, _ = make(acct, s_over={"board_id": "555"})
    robot.run()
    assert acct.pins[0]["board"] == "555" and acct.board_reads == 0


def test_at_most_two_pins_a_day(env):
    make, issues, events = env
    acct = FakeAccount()
    st = store.empty()
    st["live_since"] = "2026-12-01"
    for k in ("2026-12-01", "2026-12-02"):
        st["batches"][k] = {"status": "posted", "claimed_at": RESULTS_TIME.isoformat(), "video_id": "1"}
    robot, st, _ = make(acct, pstate=st)
    robot.run()
    assert acct.pins == []


def test_manifest_can_skip_pinterest(env):
    make, issues, events = env
    acct = FakeAccount()
    robot, st, _ = make(acct, manifests={T: manifest(pinterest={"skip": True})})
    robot.run()
    assert acct.pins == []


def test_call_budget_stops_before_the_upload():
    from reels.common import load_config as lc
    st = store.empty()
    b = R.Budget(st, lc(), live_settings(daily_call_limit=3), RESULTS_TIME)
    b.spend(2)
    with pytest.raises(api.BudgetSpent):
        b.spend(1)               # the last call is kept for the Pin
    b.spend(1, final=True)


# ---- the API calls -------------------------------------------------------------------
def test_upload_poll_and_pin_send_the_right_requests():
    http = FakeHTTP([
        ("POST", "/v5/media", Resp(201, {"media_id": "12345", "media_type": "video",
                                        "upload_url": "https://pinterest-media-upload.s3.amazonaws.com/",
                                        "upload_parameters": {"key": "k1", "policy": "p", "x-amz-signature": "s"}})),
        ("POST", "s3.amazonaws.com", Resp(204, None, text="")),
        ("GET", "/v5/media/12345", Resp(200, {"media_id": "12345", "status": "registered"})),
        ("GET", "/v5/media/12345", Resp(200, {"media_id": "12345", "status": "processing"})),
        ("GET", "/v5/media/12345", Resp(200, {"media_id": "12345", "status": "succeeded"})),
        ("POST", "/v5/pins", Resp(201, {"id": "999"})),
    ])
    sleeps = []
    acct = api.PinterestAccount("TOKEN-abcdef", LIVE, http=http, sleep=sleeps.append, wait_every=10)
    mid = acct.upload_video(b"mp4", log=lambda *_: None)
    assert mid == "12345"
    assert acct.wait_ready(mid) == "succeeded" and sleeps == [10, 10]
    pin = acct.create_pin("777", "T" * 150, "D" * 900, "https://humiwell.co.uk/tools/", "A" * 600, mid,
                          {"cover_image_key_frame_time": 1})
    assert pin == "999"
    m, url, kw = http.calls[0]
    assert url == f"{LIVE}/media" and kw["json"] == {"media_type": "video"}
    assert kw["headers"]["Authorization"] == "Bearer TOKEN-abcdef"
    m, url, kw = http.calls[1]
    assert kw["data"] == {"key": "k1", "policy": "p", "x-amz-signature": "s"} and "file" in kw["files"]
    assert "headers" not in kw                     # the Pinterest token never goes to the storage address
    body = http.calls[-1][2]["json"]
    assert body["board_id"] == "777" and len(body["title"]) == 100 and len(body["description"]) == 500
    assert len(body["alt_text"]) == 500
    assert body["media_source"] == {"source_type": "video_id", "media_id": "12345", "cover_image_key_frame_time": 1}


def test_failed_processing_is_an_error():
    http = FakeHTTP([("GET", "/media/9", Resp(200, {"status": "failed"}))])
    acct = api.PinterestAccount("tok-123456", LIVE, http=http, sleep=lambda s: None)
    with pytest.raises(api.PinterestError, match="could not process"):
        acct.wait_ready("9")


def test_upload_steps_retry_once_after_a_server_error():
    http = FakeHTTP([("POST", "/media", Resp(503, {"message": "busy"})),
                     ("POST", "/media", Resp(201, {"media_id": "1", "upload_url": "https://u.s3.amazonaws.com/",
                                                   "upload_parameters": {}}))])
    acct = api.PinterestAccount("tok-123456", LIVE, http=http)
    assert acct.register_media()["media_id"] == "1"


@pytest.mark.parametrize("answer", [requests.ConnectionError("reset"), Resp(502, {"message": "bad gateway"}),
                                    Resp(201, {})])
def test_pin_without_clear_answer_is_uncertain_and_sent_once(answer):
    http = FakeHTTP([("POST", "/pins", answer)])
    acct = api.PinterestAccount("tok-123456", LIVE, http=http)
    with pytest.raises(api.Uncertain):
        acct.create_pin("1", "t", "d", "https://x", "a", "9", {})
    assert len(http.calls) == 1


def test_refused_pin_is_plain_error_and_token_never_shows():
    http = FakeHTTP([("POST", "/pins", Resp(403, {"code": 29, "message": "Trial tok-SECRET99 may not pin"}))])
    acct = api.PinterestAccount("tok-SECRET99", LIVE, http=http)
    with pytest.raises(api.PinterestError) as e:
        acct.create_pin("1", "t", "d", "https://x", "a", "9", {})
    assert not isinstance(e.value, api.Uncertain)
    assert "tok-SECRET99" not in str(e.value) and "Standard access" in str(e.value)


def test_429_is_rate_limited():
    http = FakeHTTP([("POST", "/pins", Resp(429, {"code": 8, "message": "too many"}))])
    with pytest.raises(api.RateLimited):
        api.PinterestAccount("tok-123456", LIVE, http=http).create_pin("1", "t", "d", "https://x", "a", "9", {})


def test_boards_keep_paging_through_empty_pages():
    http = FakeHTTP([("GET", "/boards?page_size=250", Resp(200, {"items": [], "bookmark": "b1"})),
                     ("GET", "bookmark=b1", Resp(200, {"items": [{"id": "1", "name": "Healthy habits"}],
                                                       "bookmark": None}))])
    acct = api.PinterestAccount("tok-123456", settings.SANDBOX, http=http)
    assert acct.find_board("healthy HABITS")["id"] == "1"
    assert http.calls[0][1].startswith(settings.SANDBOX)


def test_refresh_uses_basic_auth_and_continuous_refresh():
    http = FakeHTTP([("POST", "/oauth/token", Resp(200, {"access_token": "pina_new", "refresh_token": "pinr_new",
                                                         "expires_in": 2592000}))])
    api.refresh("pinr_old123", "app1", "appsecret1", LIVE, http)
    m, url, kw = http.calls[0]
    assert url == f"{LIVE}/oauth/token"
    assert kw["headers"]["Authorization"] == "Basic " + base64.b64encode(b"app1:appsecret1").decode()
    assert kw["data"] == {"grant_type": "refresh_token", "refresh_token": "pinr_old123", "continuous_refresh": "true"}


def test_token_error_never_shows_secrets():
    http = FakeHTTP([("POST", "/oauth/token", Resp(400, {"message": "bad pinr_old123 for appsecret1"}))])
    with pytest.raises(api.PinterestError) as e:
        api.refresh("pinr_old123", "app1", "appsecret1", LIVE, http)
    assert "pinr_old123" not in str(e.value) and "appsecret1" not in str(e.value)


def test_login_link_has_comma_scopes_and_state():
    s = live_settings()
    q = parse_qs(urlparse(api.login_url("app1", s["redirect_url"], s["scopes"], "xyz")).query)
    assert q["response_type"] == ["code"] and q["state"] == ["xyz"] and q["client_id"] == ["app1"]
    assert q["scope"] == ["boards:read,boards:write,pins:read,pins:write,user_accounts:read"]
    assert q["redirect_uri"] == ["http://localhost:8085/"]


# ---- the login and its renewal -----------------------------------------------------------
@pytest.fixture
def login_env(monkeypatch):
    issues = []
    monkeypatch.setattr(auth, "open_issue", lambda title, body, labels=(): issues.append(title))
    monkeypatch.setenv(auth.APP_ID, "app1")
    monkeypatch.setenv(auth.APP_SECRET, "appsecret1")
    return issues


def _token_http(rt="pinr_new456"):
    return FakeHTTP([("POST", "/oauth/token", Resp(200, {"access_token": "pina_new123", "refresh_token": rt,
                                                         "expires_in": 2592000, "refresh_token_expires_in": 5184000,
                                                         "scope": "boards:read,pins:write"}))])


def test_refresh_token_renews_and_saves_the_rotated_refresh_token(login_env, monkeypatch):
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    saved = []
    st = store.empty()
    now = RESULTS_TIME
    tok = auth.check(live_settings(), st, now, http=_token_http(), log=lambda *_: None,
                     set_secret=lambda n, v: saved.append((n, v)) or True, saver_ok=lambda: True)
    assert tok == "pina_new123"
    assert saved == [(auth.REFRESH, "pinr_new456"), (auth.TOKEN, "pina_new123")]   # refresh token first
    assert st["token"]["expires_at"].startswith("2027-01-14") and st["token"]["api_base"] == LIVE
    dumped = json.dumps(st)
    assert "pina_new123" not in dumped and "pinr_new456" not in dumped                # dates only, no token


def test_valid_token_is_used_without_a_call(login_env, monkeypatch):
    monkeypatch.setenv(auth.TOKEN, "pina_cur123")
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    st = store.empty()
    st["token"] = {"api_base": LIVE, "expires_at": (RESULTS_TIME + timedelta(days=20)).isoformat()}
    assert auth.check(live_settings(), st, RESULTS_TIME, http=FakeHTTP([]), log=lambda *_: None) == "pina_cur123"


def test_renews_seven_days_before_the_end(login_env, monkeypatch):
    monkeypatch.setenv(auth.TOKEN, "pina_cur123")
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    st = store.empty()
    st["token"] = {"api_base": LIVE, "expires_at": (RESULTS_TIME + timedelta(days=5)).isoformat()}
    tok = auth.check(live_settings(), st, RESULTS_TIME, http=_token_http(), log=lambda *_: None,
                     set_secret=lambda n, v: True, saver_ok=lambda: True)
    assert tok == "pina_new123"


def test_never_renews_without_a_way_to_save(login_env, monkeypatch):
    monkeypatch.setenv(auth.TOKEN, "pina_cur123")
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    st = store.empty()
    tok = auth.check(live_settings(), st, RESULTS_TIME, http=FakeHTTP([]), log=lambda *_: None)
    assert tok == "pina_cur123" and login_env == ["Pinterest robot needs GH_SECRETS_TOKEN"]


def test_renewed_but_not_saved_opens_issue(login_env, monkeypatch):
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    st = store.empty()
    tok = auth.check(live_settings(), st, RESULTS_TIME, http=_token_http(), log=lambda *_: None,
                     set_secret=lambda n, v: False, saver_ok=lambda: True)
    assert tok == "pina_new123" and login_env == ["Pinterest login could not be saved"]


def test_sandbox_dates_do_not_count_for_production(login_env, monkeypatch):
    monkeypatch.setenv(auth.TOKEN, "pina_cur123")
    monkeypatch.setenv(auth.REFRESH, "pinr_old123")
    st = store.empty()
    st["token"] = {"api_base": settings.SANDBOX, "expires_at": (RESULTS_TIME + timedelta(days=20)).isoformat()}
    http = _token_http()
    auth.check(live_settings(), st, RESULTS_TIME, http=http, log=lambda *_: None, set_secret=lambda n, v: True,
               saver_ok=lambda: True)
    assert len(http.calls) == 1 and http.calls[0][1].startswith(LIVE)


def test_not_connected_logs_only(monkeypatch):
    logs = []
    assert auth.check(live_settings(), store.empty(), RESULTS_TIME, log=logs.append) is None
    assert "not connected" in logs[0]


def test_owner_login_saves_secrets_and_never_prints_them(login_env):
    saved, logs = {}, []
    st_word = {}

    def browser(link):
        st_word["state"] = parse_qs(urlparse(link).query)["state"][0]

    code = auth.local_login(live_settings(), http=_token_http(), log=logs.append,
                            set_secret=lambda n, v: saved.setdefault(n, v) or True,
                            catcher=lambda url: {"code": "CODE123456", "state": st_word["state"]},
                            open_browser=browser, now=RESULTS_TIME)
    assert code == 0
    assert saved == {auth.REFRESH: "pinr_new456", auth.TOKEN: "pina_new123"}
    text = "\n".join(logs)
    assert "pina_new123" not in text and "pinr_new456" not in text and "CODE123456" not in text


def test_owner_login_rejects_a_wrong_state(login_env):
    saved = {}
    code = auth.local_login(live_settings(), http=FakeHTTP([]), log=lambda *_: None,
                            set_secret=lambda n, v: saved.setdefault(n, v) or True,
                            catcher=lambda url: {"code": "C", "state": "someone-else"}, open_browser=lambda u: None)
    assert code == 1 and saved == {}


def test_pasted_address_gives_the_code():
    assert auth.code_from("https://humiwell.co.uk/?code=abc123&state=s1") == ("abc123", "s1")
    assert auth.code_from("abc123") == ("abc123", None)


# ---- words and link --------------------------------------------------------------------
def test_title_is_the_hook_in_sentence_case_without_dashes_and_fits():
    t = X.title("STOP — " + "THIS IS A VERY LONG HOOK ABOUT FIBRE AND YOUR GUT " * 5)
    assert len(t) <= 100 and "—" not in t and t[0].isupper() and not t.isupper()
    assert X.title("x", {"pinterest": {"title": "Own title"}}) == "Own title"


def test_description_is_plain_fits_and_has_two_to_four_hashtags():
    s = live_settings()
    long_cap = ("Comment FIBRE for your free counter 🥣\n\n" + "A long and useful sentence — about fibre. " * 40
                + "\n\nSave this.\n\n#Fibre #GutHealth #UKFood #Wellness #Six #Seven")
    d, src = X.description({"caption": long_cap}, s)
    assert len(d) <= 500 and "—" not in d and "🥣" not in d and "Comment" not in d and "Save this" not in d
    tags = [w for w in d.split() if w.startswith("#")]
    assert tags == ["#Fibre", "#GutHealth", "#UKFood"]
    assert "Nutrition Scientist" in d and "Get the free 30g fibre counter tool on humiwell.co.uk." in d
    d2, _ = X.description({"caption": "Short text. #One"}, s)
    assert len([w for w in d2.split() if w.startswith("#")]) == 2       # topped up to two


def test_link_is_the_matching_tool_with_utm():
    s = live_settings()
    u = urlparse(X.link({"caption": "Comment FIBRE for the counter"}, s, T))
    q = parse_qs(u.query)
    assert u.netloc == "humiwell.co.uk" and u.path == "/tools/fibre/"
    assert q["utm_source"] == ["pinterest"] and q["utm_content"] == [T] and q["utm_medium"] == ["social"]
    assert urlparse(X.link({"caption": "Comment NOPE for it"}, s, T)).path == "/tools/"
    own = X.link({"caption": "x", "pinterest": {"link": "https://humiwell.co.uk/shop/?ref=a"}}, s, T)
    assert "/shop/" in own and "ref=a" in own and "utm_source=pinterest" in own


def _real():
    from reels.common import load_manifests
    return load_manifests()[0]


@pytest.mark.parametrize("key", sorted(p.name for p in BATCH_DIR.iterdir() if (p / "manifest.json").exists())[-25:])
def test_every_real_pin_fits_and_is_clean(key):
    m = _real().get(key)
    if not m:
        pytest.skip("not a valid batch")
    s = live_settings()
    d, _ = X.description(m, s)
    assert len(d) <= 500 and "—" not in d and "Comment " not in d and "link in bio" not in d.lower()
    assert 2 <= len([w for w in d.split() if w.startswith("#")]) <= 4
    for v in m["variants"]:
        t = X.title(v.get("hook", ""), m)
        assert 0 < len(t) <= 100 and "—" not in t
    assert X.link(m, s, key).startswith("https://humiwell.co.uk/")


# ---- settings and the command line --------------------------------------------------------
def test_missing_block_means_off_and_no_crash(monkeypatch, capsys):
    s = settings.pinterest_settings({})
    assert s["enabled"] is False and s["configured"] is False
    monkeypatch.setattr(settings, "load_config", lambda: {"timezone": "Europe/London"})
    assert cli.main(["pinterest", "run"]) == 0
    assert "Pinterest is off" in capsys.readouterr().out


def test_defaults_are_safe():
    s = settings.pinterest_settings({"pinterest": {"enabled": True}})
    assert s["dry_run"] is True and s["api_base"] == settings.SANDBOX and settings.is_sandbox(s)
    assert s["max_posts_per_day"] == 2 and s["broll"]["slot"] == "18:00" and s["podcast"]["slot"] == "11:45"
    assert s["music"]["folder"] == "linkedin" and settings.problems(s) == []


def test_force_dry_run(monkeypatch):
    monkeypatch.setenv("FORCE_DRY_RUN", "true")
    assert live_settings()["dry_run"] is True


def test_temporary_config_file(tmp_path, monkeypatch):
    f = tmp_path / "pin.yml"
    f.write_text("pinterest:\n  enabled: true\n  board_name: Test board\n", encoding="utf-8")
    monkeypatch.setenv("PINTEREST_CONFIG", str(f))
    s = settings.pinterest_settings({})
    assert s["configured"] and s["enabled"] and s["board_name"] == "Test board"


def test_settings_problems_are_reported():
    bad = settings.pinterest_settings({"pinterest": {"api_base": "https://example.com", "board_id": "abc",
                                                     "hashtags_max": 9, "cover": "x",
                                                     "utm": {"source": "instagram"},
                                                     "broll": {"music": "loud"}}})
    text = "\n".join(settings.problems(bad))
    for word in ("api_base", "board_id", "hashtags_max", "cover", "utm", "broll: music"):
        assert word in text


def test_cli_run_without_secrets_is_a_clean_no_op(monkeypatch, capsys):
    monkeypatch.setattr(settings, "load_config", lambda: {"timezone": "Europe/London",
                                                          "pinterest": {"enabled": True, "dry_run": False}})
    assert cli.main(["pinterest", "run"]) == 0
    assert "not connected" in capsys.readouterr().out
    assert not store.STATE_FILE.exists() or "pina" not in store.STATE_FILE.read_text()


# ---- Notion link write-back -------------------------------------------------------------
def test_notion_gets_the_pin_link_and_backfills_older_pins(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    st = store.empty()
    st["batches"]["pod-2026-12-11"] = {"status": "posted", "pin_id": "55", "url": R.pin_link("55")}
    acct, n = FakeAccount(), FakeLinkNotion()
    robot, st, media = make(acct, pstate=st)
    robot.notion = n
    robot.run()
    assert st["batches"][T]["status"] == "posted"
    assert sorted(n.updates) == [("row20261211", {"Pinterest": {"url": "https://www.pinterest.com/pin/55/"}}),
                                 ("row20261215", {"Pinterest": {"url": "https://www.pinterest.com/pin/101/"}})]
    robot, _, _ = make(acct, pstate=st)
    robot.notion = n
    robot.run()
    assert len(n.updates) == 2


def test_notion_failure_never_stops_a_pin(env):
    from tests.fake_notion import FakeLinkNotion
    make, issues, events = env
    acct = FakeAccount()
    robot, st, media = make(acct)
    robot.notion = FakeLinkNotion(fail=1)
    robot.run()
    assert len(acct.pins) == 1 and st["batches"][T]["notion"]["link_tries"] == 1
