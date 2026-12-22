"""Parable lane (22 Dec 2026): works like the podcast lane (one version, main feed, quiet track from its own list,
Notion approval) but has its own slot (19:30), its own tracks and the Parables database, and is OFF until Sajjad
switches it on. Instagram only: the other platforms leave parables alone."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from reels import common, notion, publish, results
from reels.common import check_manifest, key_date, key_kind, lane, load_config
from shorts.pick import decide
from shorts.settings import youtube_settings
from tests.fake_graph import FakeGraph
from tests.test_podcast import FakeNotion, pod_manifest
from tests.test_simulation import tick_through

D = "2026-12-11"
KEY = f"par-{D}"
TRACK = "373762533071591"
CAPTION = "The Master smiled.\n\nWhat are you really searching for?\n\n#sufi #wisdom"


def par_manifest(d=D, **extra):
    m = {"contract_version": 1, "kind": "parable", "reel": "the-lost-key", "post_date": d, "caption": "Old caption",
         "notion_page": "https://www.notion.so/43ef663523bd81e881f4000b940b3bd1",
         "variants": [{"id": "A", "lever": "parable", "hook": "The lost key", "file": f"{d}_the-lost-key.mp4",
                       "length_s": 86.4}]}
    m.update(extra)
    return m


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(results, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg = load_config()
    cfg["dry_run"] = False
    fake = FakeNotion(caption=CAPTION)
    monkeypatch.setattr(notion, "make_client", lambda: fake)
    issues = []
    for mod in (publish, results):
        monkeypatch.setattr(mod, "open_issue", lambda title, body, dry=False, labels=("robot",): issues.append(
            (title, body)))
    return cfg, fake, issues


def own(issues):
    """Issues other than the B-roll lane's "No batch for <day>" (these tests send no B-roll batch)."""
    return [(t, b) for t, b in issues if not t.startswith("No batch for")]


def switch_on(cfg, audio_ids=(TRACK,)):
    cfg["parable"] = dict(cfg["parable"], enabled=True, audio_ids=list(audio_ids))
    return cfg


def run_day(cfg, manifests, hours=24):
    state, graph, logs = common.load_state(), FakeGraph(), []
    start = datetime(2026, 12, 11, 0, tzinfo=timezone.utc)
    tick_through(cfg, state, graph, manifests, start, start + timedelta(hours=hours), logs.append)
    return state, graph, logs


# ---- batches and settings --------------------------------------------------------------------------------
def test_par_keys_and_manifest_checks():
    assert key_kind(KEY) == "parable" and key_date(KEY) == D
    assert key_kind(f"par-{D}-2") == "parable" and key_date(f"par-{D}-2") == D
    check_manifest(par_manifest(), KEY)
    two = par_manifest(variants=par_manifest()["variants"] * 2)
    with pytest.raises(ValueError, match="a parable batch has exactly one version"):
        check_manifest(two, KEY)
    with pytest.raises(ValueError, match="folder should be par-"):
        check_manifest(par_manifest(), f"pod-{D}")
    with pytest.raises(ValueError, match="folder should be par-"):
        check_manifest(par_manifest(), D)


def test_lane_settings_from_config():
    cfg = load_config()
    L = lane(cfg, "parable")
    assert L["enabled"] is False                       # built switched off
    assert L["slots"] == ["19:30"] and L["audio_ids"] == ["373762533071591"]   # Pearl of Wisdom
    assert L["audio_volume"] == 12 and L["video_volume"] == 100
    assert L["feed"] and L["needs_approval"] and L["strict_audio"] and L["audio"]
    n = cfg["notion"]["parable"]
    assert n["data_source"] == "43ef6635-23bd-81e8-81f4-000b940b3bd1" and n["days_after_trial"] == 0
    assert notion.LANE_KEYS["parable"] == "parable"
    # No parable: block at all = still off.
    assert lane({}, "parable")["enabled"] is False


# ---- the off switch --------------------------------------------------------------------------------------
def test_disabled_lane_posts_nothing_and_reports_nothing(env):
    cfg, fake, issues = env
    cfg["parable"] = dict(cfg["parable"], audio_ids=[TRACK])   # everything ready except the switch
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []
    assert KEY not in state["days"]                            # never even queued
    assert own(issues) == []
    assert not any("parable" in l.lower() for l in logs)


def test_disabled_lane_with_a_podcast_the_same_day_only_posts_the_podcast(env):
    cfg, fake, issues = env
    state, graph, logs = run_day(cfg, {KEY: par_manifest(), f"pod-{D}": pod_manifest()})
    assert len(graph.posts) == 1 and f"pod-{D}" in graph.posts[0]["url"]


# ---- switched on -----------------------------------------------------------------------------------------
def test_approved_parable_posts_once_at_1930_to_the_feed(env):
    cfg, fake, issues = env
    switch_on(cfg)
    seen = []
    orig = FakeGraph.create_reel_container

    def spy(self, url, caption, *a, **k):
        seen.append(caption)
        return orig(self, url, caption, *a, **k)
    FakeGraph.create_reel_container = spy
    try:
        state, graph, logs = run_day(cfg, {KEY: par_manifest()}, hours=96)
    finally:
        FakeGraph.create_reel_container = orig
    assert len(graph.posts) == 1
    post = graph.posts[0]
    assert post["strategy"] is None                                   # main feed, not a trial reel
    assert post["audio"] == {"audio_id": TRACK, "audio_volume": 12, "video_volume": 100}
    assert seen == [CAPTION]                                           # the caption from Notion
    rec = state["days"][KEY]["variants"]["A"]
    slot = datetime(2026, 12, 11, 19, 30, tzinfo=timezone.utc)        # December: UK time = UTC
    assert timedelta(0) <= datetime.fromisoformat(rec["posted_at"]) - slot < timedelta(minutes=15)
    # Results are saved, but no winner issue: there is nothing to compare.
    assert state["days"][KEY]["results_done"]
    assert own(issues) == []
    # Notion row set to Posted afterwards.
    cfg["notion"]["enabled"] = True
    notion.run(cfg, state, {KEY: par_manifest()}, client=fake)
    assert fake.status == "Posted"


def test_empty_audio_ids_refuses_and_says_so(env):
    cfg, fake, issues = env
    switch_on(cfg, audio_ids=())
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []
    assert state["days"][KEY]["variants"]["A"]["status"] == "pending"
    titles = [t for t, _ in issues]
    assert "Parable audio is not attaching" in titles
    body = dict(issues)["Parable audio is not attaching"]
    assert "parable: audio_ids" in body and "trending" not in body.split("\n")[0]


def test_never_falls_back_to_trending_even_if_audio_not_required(env):
    cfg, fake, issues = env
    switch_on(cfg, audio_ids=())
    cfg["audio"]["required"] = False
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []


def test_not_approved_in_notion_refuses(env):
    cfg, fake, issues = env
    switch_on(cfg)
    fake.status = "Not approved"
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []
    assert any("[parable]" in l and "not Approved" in l for l in logs)
    assert f"Parable {D} is waiting for approval" in [t for t, _ in issues]
    assert "19:30" in dict(issues)[f"Parable {D} is waiting for approval"]


def test_empty_data_source_refuses_and_says_so(env):
    cfg, fake, issues = env
    switch_on(cfg)
    cfg["notion"]["parable"] = dict(cfg["notion"]["parable"], data_source="")
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []
    assert "Parable robot can't read Notion" in [t for t, _ in issues]
    assert "Parables database" in dict(issues)["Parable robot can't read Notion"]


def test_notion_down_means_no_post(env):
    cfg, fake, issues = env
    switch_on(cfg)

    def boom(pid):
        raise notion.NotionError("HTTP 500")
    fake.page = boom
    state, graph, logs = run_day(cfg, {KEY: par_manifest()})
    assert graph.posts == []


# ---- other platforms leave parables alone ----------------------------------------------------------------
def test_follower_robots_skip_parables():
    cfg = load_config()
    y = youtube_settings(cfg)
    ig_day = {"variants": {"A": {"status": "posted"}}}
    now = datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc)
    d = decide(cfg, y, KEY, par_manifest(), ig_day, None, now)
    assert d.status == "skip" and "Instagram only" in d.reason
    assert "parable" not in (cfg["facebook"].get("lanes") or [])
    # Only podcasts start the follower robots straight after posting.
    assert "kind == \"podcast\" and result == \"ok\"" in open(publish.__file__, encoding="utf-8").read()


# ---- the podcast lane is unchanged -----------------------------------------------------------------------
def test_podcast_lane_unchanged():
    cfg = load_config()
    assert lane(cfg, "podcast") == {
        "enabled": True, "slots": ["11:45"], "audio_volume": 12, "video_volume": 100, "issue_days_after": 2,
        "audio": True, "feed": True, "audio_ids": [TRACK], "needs_approval": True}
    assert lane({}, "podcast")["enabled"] is True and lane({}, "podcast")["slots"] == ["11:45"]
    with pytest.raises(ValueError, match="a podcast batch has exactly one version"):
        check_manifest(pod_manifest(variants=pod_manifest()["variants"] * 2), f"pod-{D}")
    assert publish.choose_audio(dict(cfg, podcast={"audio_ids": []}), None, f"pod-{D}", kind="podcast") == \
        {"id": None, "note": "no track set in podcast: audio_ids"}


def test_podcast_messages_unchanged(env):
    cfg, fake, issues = env
    fake.status = "Not approved"
    state, graph, logs = run_day(cfg, {f"pod-{D}": pod_manifest()})
    assert graph.posts == []
    assert any(l.startswith(f"[podcast] pod-{D}: Notion status is 'Not approved'") for l in logs)
    body = dict(issues)[f"Podcast {D} is waiting for approval"]
    assert body.startswith("'bmi-200-years' is due at 11:45 today")


# ---- tools/send_parable.py --------------------------------------------------------------------------------
def test_send_parable_helpers(tmp_path):
    import importlib.util
    path = common.ROOT / "tools" / "send_parable.py"
    spec = importlib.util.spec_from_file_location("send_parable", path)
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)                     # importing runs nothing
    video = tmp_path / "02-the-lost-key.mp4"
    assert sp.story_from_file(video) == "The lost key"
    assert sp.default_caption_file(video) == tmp_path / "02-the-lost-key-caption.txt"
    key, m = sp.build_manifest(D, "The lost key", CAPTION, 86.43)
    assert key == KEY and m["kind"] == "parable" and len(m["variants"]) == 1
    assert m["variants"][0]["file"] == f"{D}_the-lost-key.mp4" and "notion_page" not in m
    json.dumps(m)
