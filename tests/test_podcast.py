"""Podcast lane (10 Dec 2026): one version on its Notion date at 11:45, straight to the main feed, Pearl of Wisdom
quiet under the voice, and only when the Notion row says Approved. Then the YouTube Short at 12:15."""
from datetime import datetime, timedelta, timezone

import pytest

from reels import common, notion, publish, results
from reels.common import check_manifest, key_date, key_kind, lane, load_config
from shorts.pick import decide
from shorts.settings import problems, youtube_settings
from shorts.text import build, freebie_line
from tests.fake_graph import FakeGraph
from tests.test_simulation import tick_through

D = "2026-12-11"
KEY = f"pod-{D}"
PEARL = "373762533071591"
CAPTION = "Comment WAIST for your free waist check 📏\n\nBMI is almost 200 years old.\n\n#BMI #bodycomposition"


def pod_manifest(d=D, **extra):
    m = {"contract_version": 1, "kind": "podcast", "reel": "bmi-200-years", "post_date": d, "caption": "Old caption",
         "notion_page": "https://www.notion.so/42ef663523bd812e839df144e587c00f",
         "variants": [{"id": "A", "lever": "podcast", "hook": "BMI was invented almost 200 years ago",
                       "file": f"{d}_bmi.mp4", "length_s": 62.1}]}
    m.update(extra)
    return m


class FakeNotion:
    def __init__(self, status="Approved", caption=CAPTION, link="https://humiwell.co.uk/tools/waist/"):
        self.status, self.caption, self.link, self.updates = status, caption, link, []

    def page(self, pid):
        return {"id": pid, "properties": {"Status": {"select": {"name": self.status}},
                                          "Freebie link": {"url": self.link}}}

    def blocks(self, pid):
        out = [{"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Reel"}]}},
               {"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Caption"}]}}]
        if self.caption:
            out.append({"type": "code", "code": {"rich_text": [{"plain_text": self.caption}]}})
        return out

    def schema(self, ds):
        return {"Status": {"type": "select"}, "Date": {"type": "date"}, "YouTube": {"type": "url"}}

    def update(self, pid, props):
        self.updates.append((pid, props))
        if "Status" in props:
            self.status = props["Status"]["select"]["name"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(results, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg = load_config()
    cfg["dry_run"] = False
    fake = FakeNotion()
    monkeypatch.setattr(notion, "make_client", lambda: fake)
    return cfg, fake


def run_day(cfg, manifests, start_hour=0, hours=24):
    state, graph, logs = common.load_state(), FakeGraph(), []
    start = datetime(2026, 12, 11, start_hour, tzinfo=timezone.utc)
    tick_through(cfg, state, graph, manifests, start, start + timedelta(hours=hours), logs.append)
    return state, graph, logs


def test_keys_lane_and_manifest():
    assert key_kind(KEY) == "podcast" and key_date(KEY) == D
    cfg = load_config()
    L = lane(cfg, "podcast")
    assert L["slots"] == ["11:45"] and L["feed"] and L["audio_ids"] == [PEARL]
    assert L["video_volume"] == 100 and 1 <= L["audio_volume"] <= 20
    check_manifest(pod_manifest(), KEY)
    two = pod_manifest(variants=pod_manifest()["variants"] * 2)
    with pytest.raises(ValueError):
        check_manifest(two, KEY)


def test_song_and_talking_head_lanes_are_off():
    cfg = load_config()
    # The song lane is on again from 20 Dec 2026, but only for the app launch films (launch/plan.json).
    assert lane(cfg, "song")["enabled"] and not lane(cfg, "talking-head")["enabled"]
    y = youtube_settings(cfg)
    # YouTube song lane stays on only for the songs already posted by hand (the catch-up).
    assert y["song"]["enabled"] and not y["talking_head"]["enabled"] and y["podcast"]["enabled"]
    assert problems(y) == []


def test_approved_podcast_posts_once_at_1145_to_the_feed_with_pearl_of_wisdom(env):
    cfg, fake = env
    state, graph, logs = run_day(cfg, {KEY: pod_manifest()})
    assert len(graph.posts) == 1
    post = graph.posts[0]
    assert post["strategy"] is None                         # main feed, not a trial reel
    assert post["audio"] == {"audio_id": PEARL, "audio_volume": 12, "video_volume": 100}
    rec = state["days"][KEY]["variants"]["A"]
    posted = datetime.fromisoformat(rec["posted_at"])
    slot = datetime(2026, 12, 11, 11, 45, tzinfo=timezone.utc)  # December: UK time = UTC
    assert timedelta(0) <= posted - slot < timedelta(minutes=15)
    assert state["days"][KEY]["caption"] == CAPTION          # the caption from Notion, not the manifest
    assert state["days"][KEY]["freebie_link"] == "https://humiwell.co.uk/tools/waist/"


def test_caption_reaches_instagram(env, monkeypatch):
    cfg, fake = env
    seen = []
    orig = FakeGraph.create_reel_container

    def spy(self, url, caption, *a, **k):
        seen.append(caption)
        return orig(self, url, caption, *a, **k)
    monkeypatch.setattr(FakeGraph, "create_reel_container", spy)
    run_day(cfg, {KEY: pod_manifest()})
    assert seen == [CAPTION]


def test_not_approved_is_never_posted_and_says_so(env):
    cfg, fake = env
    fake.status = "Not approved"
    state, graph, logs = run_day(cfg, {KEY: pod_manifest()})
    assert graph.posts == []
    assert any("not Approved" in l for l in logs)
    assert state["days"][KEY]["variants"]["A"]["status"] == "pending"


def test_approved_later_that_day_posts_then(env):
    cfg, fake = env
    fake.status = "Not approved"
    manifests = {KEY: pod_manifest()}
    state, graph, logs = common.load_state(), FakeGraph(), []
    start = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    tick_through(cfg, state, graph, manifests, start, start + timedelta(hours=3), logs.append)
    assert graph.posts == []
    fake.status = "Approved"
    tick_through(cfg, state, graph, manifests, start + timedelta(hours=3), start + timedelta(hours=4), logs.append)
    assert len(graph.posts) == 1


def test_next_day_it_is_dropped_not_posted(env):
    cfg, fake = env
    fake.status = "Not approved"
    manifests = {KEY: pod_manifest()}
    state, graph, logs = common.load_state(), FakeGraph(), []
    start = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    tick_through(cfg, state, graph, manifests, start, start + timedelta(hours=2), logs.append)
    fake.status = "Approved"  # approved too late: the next day
    tick_through(cfg, state, graph, manifests, start + timedelta(hours=24), start + timedelta(hours=26), logs.append)
    assert graph.posts == []
    assert state["days"][KEY]["variants"]["A"]["status"] == "skipped"


def test_row_already_posted_by_hand_is_left_alone(env):
    cfg, fake = env
    fake.status = "Posted"
    state, graph, logs = run_day(cfg, {KEY: pod_manifest()})
    assert graph.posts == []
    assert state["days"][KEY]["variants"]["A"]["status"] == "skipped"


def test_no_caption_on_page_uses_the_manifest(env, monkeypatch):
    cfg, fake = env
    fake.caption = None
    seen = []
    orig = FakeGraph.create_reel_container
    monkeypatch.setattr(FakeGraph, "create_reel_container",
                        lambda self, url, caption, *a, **k: (seen.append(caption), orig(self, url, caption, *a, **k))[1])
    run_day(cfg, {KEY: pod_manifest()})
    assert seen == ["Old caption"]


def test_notion_down_means_no_post(env, monkeypatch):
    cfg, fake = env

    def boom(pid):
        raise notion.NotionError("HTTP 500")
    fake.page = boom
    state, graph, logs = run_day(cfg, {KEY: pod_manifest()})
    assert graph.posts == []


def test_page_caption_reads_the_code_block_under_caption():
    assert notion.page_caption(FakeNotion(), "x") == CAPTION
    assert notion.page_caption(FakeNotion(caption=None), "x") is None


# ---- YouTube ------------------------------------------------------------------------------------------
def test_youtube_freebie_line():
    assert freebie_line(CAPTION, "https://humiwell.co.uk/tools/waist/") == \
        "Get your free waist check: https://humiwell.co.uk/tools/waist/"
    assert freebie_line("Comment FIBRE and I'll send you my free guide to fibre-rich foods", "L") == \
        "Get our free guide to fibre-rich foods: L"
    assert freebie_line("No comment line here", "L") == "Free tool from this video: L"
    assert freebie_line(CAPTION, None) is None


def test_youtube_description_drops_comment_line_and_adds_the_freebie():
    y = youtube_settings(load_config())
    meta = build(pod_manifest(caption=CAPTION, freebie_link="https://humiwell.co.uk/tools/waist/"), "A", y, KEY)
    assert "Comment WAIST" not in meta["description"]
    assert "Get your free waist check: https://humiwell.co.uk/tools/waist/" in meta["description"]
    assert meta["title"].startswith("BMI was invented almost 200 years ago")


def test_youtube_podcast_is_due_at_1145_once_instagram_posted():
    cfg = load_config()
    y = youtube_settings(cfg)
    ig_day = {"variants": {"A": {"status": "posted"}}}
    at_noon = datetime(2026, 12, 11, 11, 40, tzinfo=timezone.utc)      # GMT in December: UTC = UK time
    d = decide(cfg, y, KEY, pod_manifest(), ig_day, None, at_noon)
    assert d.status == "waiting" and d.variant == "A"
    d = decide(cfg, y, KEY, pod_manifest(), ig_day, None, at_noon + timedelta(minutes=20))
    assert d.status == "due"
    d = decide(cfg, y, KEY, pod_manifest(), {"variants": {"A": {"status": "pending"}}}, None,
               at_noon + timedelta(minutes=20))
    assert d.status == "waiting"
