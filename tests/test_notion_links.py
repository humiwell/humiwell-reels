"""Every lane writes its own post link into its column on the batch's Notion row (reels/notion.py write_link):
missing columns are skipped quietly, each link is written once, a failure is tried again next run, and the
Instagram robot fills "Instagram" for podcasts and B-roll winners (older rows back-filled)."""
import json

import pytest

from reels import common, notion, publish, results
from reels.common import load_config
from tests.fake_notion import FakeLinkNotion

REELS = "396a51a3-46ad-49e7-945d-e6d69fcf7253"
PODS = "421f6635-23bd-81ba-90b6-000bf292bde7"
URL = "https://www.tiktok.com/@humiwell/video/1"


@pytest.fixture
def cfg():
    return load_config()


# ---- the shared helper ------------------------------------------------------------
def test_missing_column_is_skipped_quietly_and_checked_again(cfg):
    n = FakeLinkNotion(columns=("YouTube",))
    mem = {}
    assert notion.write_link(n, cfg, "2026-12-12", "TikTok", URL, mem, log=lambda *_: None) == "missing"
    assert n.updates == [] and n.queries == [] and mem == {}
    n.columns.add("TikTok")                       # the column is added later: the next run writes it
    assert notion.write_link(n, cfg, "2026-12-12", "TikTok", URL, mem, log=lambda *_: None) == "written"
    assert n.updates == [("row20261215", {"TikTok": {"url": URL}})]   # B-roll row is dated trial + 3


def test_page_without_the_column_is_skipped_once(cfg):
    n = FakeLinkNotion(page_columns=("YouTube",))   # the database has it, the manifest's page does not
    mem = {}
    assert notion.write_link(n, cfg, "2026-12-12", "TikTok", URL, mem, log=lambda *_: None) == "skipped"
    assert notion.write_link(n, cfg, "2026-12-12", "TikTok", URL, mem, log=lambda *_: None) == "skipped"
    assert n.updates == [] and len(n.reads) == 1


def test_talking_head_and_song_databases_without_columns_never_break(cfg):
    n = FakeLinkNotion(columns=())
    for key in ("th-2026-11-20", "song-2026-11-22"):
        assert notion.write_link(n, cfg, key, "YouTube", URL, {}, log=lambda *_: None) == "missing"
    assert n.updates == []


def test_written_once(cfg):
    n = FakeLinkNotion()
    mem = {}
    assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "written"
    assert mem == {"page": "row20261214", "link": URL}
    for _ in range(3):
        assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "done"
    assert len(n.updates) == 1 and len(n.reads) == 1 and n.queries == [(PODS, "2026-12-14")]


def test_same_value_already_on_the_row_needs_no_write(cfg):
    n = FakeLinkNotion()
    n.values[("row20261214", "TikTok")] = URL
    mem = {}
    assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "written"
    assert n.updates == [] and mem["link"] == URL


def test_failure_is_retried_next_run_then_given_up(cfg):
    n = FakeLinkNotion(fail=1)
    mem = {}
    assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "error"
    assert mem["link_tries"] == 1 and "502" in mem["link_error"] and "link" not in mem
    assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "written"
    assert mem == {"page": "row20261214", "link": URL}
    # A row Notion keeps refusing is left alone after LINK_MAX_TRIES runs.
    n = FakeLinkNotion(fail=10_000)
    mem = {}
    for _ in range(notion.LINK_MAX_TRIES):
        assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "error"
    assert notion.write_link(n, cfg, "pod-2026-12-14", "TikTok", URL, mem, log=lambda *_: None) == "gave_up"


def test_row_that_cannot_be_found_is_an_error_not_a_crash(cfg):
    n = FakeLinkNotion(rows={})                    # no row on that date
    mem = {}
    assert notion.write_link(n, cfg, "2026-12-12", "TikTok", URL, mem, log=lambda *_: None) == "error"
    assert "0 rows dated 2026-12-15" in mem["link_error"]


def test_page_comes_from_instagram_state_then_manifest_then_date(cfg):
    n = FakeLinkNotion()
    ig = {"days": {"2026-12-12": {"notion": {"page": "igpage"}}}}
    ms = {"2026-12-13": {"notion_page": "https://www.notion.so/Row-42ef663523bd812e839df144e587c00f"}}
    log = lambda *_: None  # noqa: E731
    notion.write_link(n, cfg, "2026-12-12", "X", URL, {}, ig, ms, log=log)
    notion.write_link(n, cfg, "2026-12-13", "X", URL, {}, ig, ms, log=log)
    notion.write_link(n, cfg, "2026-12-14", "X", URL, {}, ig, ms, log=log)
    assert [u[0] for u in n.updates] == ["igpage", "42ef663523bd812e839df144e587c00f", "row20261217"]
    assert n.queries == [(REELS, "2026-12-17")]


def test_dry_run_writes_nothing(cfg):
    n = FakeLinkNotion()
    mem = {}
    assert notion.write_link(n, cfg, "pod-2026-12-14", "X", URL, mem, dry=True, log=lambda *_: None) == "dry"
    assert n.updates == [] and mem == {}


def test_no_client_or_no_link_does_nothing(cfg):
    assert notion.write_link(None, cfg, "pod-2026-12-14", "X", URL, {}) == "off"
    assert notion.write_link(FakeLinkNotion(), cfg, "pod-2026-12-14", "X", None, {}) == "off"


def test_shorts_records_written_before_13_dec_count_as_done(cfg):
    n = FakeLinkNotion()
    mem = {"done": True, "page": "p"}
    assert notion.write_link(n, cfg, "2026-11-12", "YouTube", URL, mem) == "done" and n.updates == []


def test_lane_links_cover_posted_records_only_and_keep_state_clean(cfg):
    n = FakeLinkNotion()
    batches = {"2026-12-09": {"status": "posted", "url": URL},
               "2026-12-10": {"status": "scheduled", "post_id": "p2"},
               "2026-12-11": {"status": "posted", "post_id": "p3"},              # published, link not known yet
               "th-2026-11-20": {"status": "posted", "url": URL + "9"}}
    n_th = FakeLinkNotion(columns=())

    class Split:                                   # talking-head database has no link columns
        def __getattr__(self, name):
            return getattr(n, name)

        def schema(self, ds):
            return (n if ds == REELS else n_th).schema(ds)
    counts = notion.write_lane_links(Split(), cfg, "TikTok", batches, log=lambda *_: None)
    assert counts == {"written": 1, "missing": 1}
    assert n.updates == [("row20261212", {"TikTok": {"url": URL}})]
    assert batches["2026-12-09"]["notion"]["link"] == URL
    assert all("notion" not in batches[k] for k in ("2026-12-10", "2026-12-11", "th-2026-11-20"))


def test_notion_class_set_url_uses_the_page_then_patches(monkeypatch):
    calls = []

    class Resp:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class Session:
        headers = {}

        def request(self, method, url, data=None, timeout=None):
            calls.append((method, url.rsplit("/v1/", 1)[1], json.loads(data) if data else None))
            return Resp({"properties": {"X": {"type": "url", "url": None}}} if method == "GET" else {})
    c = notion.Notion("secret-token", session=Session())
    assert c.set_url("abc", "X", URL) is True
    assert c.set_url("abc", "Nope", URL) is False
    assert calls == [("GET", "pages/abc", None), ("PATCH", "pages/abc", {"properties": {"X": {"url": URL}}}),
                     ("GET", "pages/abc", None)]


# ---- Instagram -------------------------------------------------------------------------
def _ig(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    (tmp_path / "results").mkdir()
    report = {"winner": "F", "trusted": True, "why": "best watch",
              "variants": [{"variant": "A", "hook": "HA", "permalink": "https://ig/A"},
                           {"variant": "F", "hook": "HF", "permalink": "https://ig/F"}]}
    for key in ("2026-12-09", "2026-11-20"):
        (tmp_path / "results" / f"{key}.json").write_text(json.dumps(report))
    posted = lambda v: {"status": "posted", "permalink": f"https://ig/{v}"}  # noqa: E731
    return {"days": {
        "pod-2026-12-11": {"kind": "podcast", "variants": {"A": posted("pod")}, "notion": {"page": "podpage"}},
        "pod-2026-12-12": {"kind": "podcast", "variants": {"A": {"status": "pending"}}},
        "2026-12-09": {"kind": "broll", "results_done": True, "variants": {"A": posted("A"), "F": posted("F")},
                       "notion": {"page": "brollpage", "posted": True, "winner": "F"}},
        "2026-12-11": {"kind": "broll", "variants": {"A": posted("A"), "F": posted("F")},
                       "notion": {"page": "notyet", "posted": True}},
        "2026-11-20": {"kind": "broll", "results_done": True, "variants": {"A": posted("A"), "F": posted("F")}},
        "th-2026-11-20": {"kind": "talking-head", "results_done": True, "variants": {"A": posted("A")}},
    }}


def test_instagram_link_is_the_podcast_post_or_the_broll_winner(tmp_path, monkeypatch):
    state = _ig(tmp_path, monkeypatch)
    d = state["days"]
    assert notion.instagram_link("pod-2026-12-11", d["pod-2026-12-11"]) == "https://ig/pod"
    assert notion.instagram_link("pod-2026-12-12", d["pod-2026-12-12"]) is None
    assert notion.instagram_link("2026-12-09", d["2026-12-09"]) == "https://ig/F"     # same as "Winner link"
    assert notion.instagram_link("2026-12-11", d["2026-12-11"]) is None               # no winner yet


def test_instagram_robot_writes_its_links_and_backfills_older_rows(tmp_path, monkeypatch):
    state = _ig(tmp_path, monkeypatch)
    cfg = load_config()
    cfg["dry_run"] = False
    n = FakeLinkNotion()
    notion.run(cfg, state, {}, client=n, log=lambda *_: None)
    links = {pid: props["Instagram"]["url"] for pid, props in n.updates if "Instagram" in props}
    assert links == {"podpage": "https://ig/pod", "brollpage": "https://ig/F",
                     "row20261123": "https://ig/F"}                                   # back-filled by date
    assert state["days"]["2026-11-20"]["notion"] == {"page": "row20261123", "link": "https://ig/F"}
    assert "notion" not in state["days"]["th-2026-11-20"]
    assert "link" not in state["days"]["pod-2026-12-12"].get("notion", {})
    before = len(n.updates)
    notion.run(cfg, state, {}, client=n, log=lambda *_: None)
    assert len(n.updates) == before                                                    # once only


def test_instagram_notion_failure_never_raises(tmp_path, monkeypatch):
    state = _ig(tmp_path, monkeypatch)
    cfg = load_config()
    cfg["dry_run"] = False
    n = FakeLinkNotion(fail=10_000)
    notion.instagram_links(cfg, state, {}, n, log=lambda *_: None)
    assert state["days"]["pod-2026-12-11"]["notion"]["link_tries"] == 1


# ---- triggers ------------------------------------------------------------------------------
def test_x_and_pinterest_triggers_start_their_workflows(monkeypatch):
    started = []
    monkeypatch.setattr(common, "trigger_workflow", lambda file, name, log=print: started.append(file) or True)
    common.trigger_x()
    common.trigger_pinterest()
    assert started == ["x.yml", "pinterest.yml"]


def test_x_and_pinterest_triggers_follow_the_lane_switches():
    on = {"enabled": True, "podcast": {"enabled": True}}
    for fn, name in ((publish.x_trigger, "x"), (publish.pinterest_trigger, "pinterest")):
        assert fn({name: on})
        assert not fn({name: dict(on, enabled=False)})
        assert not fn({name: dict(on, podcast={"enabled": False})})
        assert not fn({})
    cfg = load_config()
    assert publish.x_trigger(cfg) and publish.pinterest_trigger(cfg)


def test_followers_max_age_leaves_room_for_the_day_5_fallback():
    cfg = load_config()
    for lane in ("linkedin", "x", "pinterest", "tiktok"):
        assert int(cfg[lane]["max_age_days"]) >= int(cfg[lane]["fallback_after_days"]) == 5


def test_follower_workflows_get_the_notion_token():
    from reels.common import ROOT
    for f in ("reels", "shorts", "tiktok", "linkedin", "x", "pinterest"):
        text = (ROOT / ".github" / "workflows" / f"{f}.yml").read_text(encoding="utf-8")
        assert "NOTION_TOKEN: ${{ secrets.NOTION_TOKEN }}" in text, f
