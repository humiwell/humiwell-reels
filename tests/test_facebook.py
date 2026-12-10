"""Podcasts go to the Facebook Page after Instagram posts them, once, never retried blindly."""
from datetime import datetime, timezone

import reels.facebook as F
from reels.common import load_config


class Resp:
    def __init__(self, body, ok=True, content=b"video"):
        self._b, self.ok, self.content, self.text = body, ok, content, str(body)

    def json(self):
        return self._b

    def raise_for_status(self):
        pass


class FakeHttp:
    def __init__(self, fail_finish=False):
        self.calls, self.fail_finish = [], fail_finish

    def post(self, url, timeout=0, data=None, headers=None):
        self.calls.append((url, data if isinstance(data, dict) else "bytes", headers))
        if isinstance(data, dict) and data.get("upload_phase") == "start":
            return Resp({"video_id": "FB1"})
        if isinstance(data, dict) and data.get("upload_phase") == "finish" and self.fail_finish:
            return Resp({"error": {"message": "boom TOKEN"}}, ok=False)
        return Resp({"success": True})

    def get(self, url, timeout=0, params=None):
        return Resp({"status": {"video_status": "ready"}, "permalink_url": "/reel/FB1"})


NOW = datetime(2026, 12, 10, 11, 50, tzinfo=timezone.utc)


def setup(monkeypatch, status="posted"):
    base = load_config()
    cfg = dict(base, dry_run=False, facebook=dict(base["facebook"], enabled=True))
    state = {"days": {"pod-2026-12-10": {"kind": "podcast", "reel": "m", "caption": "From Notion",
                                         "variants": {"A": {"status": status}}}}}
    manifests = {"pod-2026-12-10": {"kind": "podcast", "caption": "c", "variants": [{"id": "A", "file": "x.mp4"}]}}
    monkeypatch.setattr(F, "save_state", lambda s: None)
    monkeypatch.setattr(F.requests, "get", lambda url, timeout=0: Resp({}, content=b"12345"))
    issues = []
    monkeypatch.setattr(F, "open_issue", lambda t, b, dry=False: issues.append(t))
    return cfg, state, manifests, issues


def test_posted_podcast_goes_to_the_page_once(monkeypatch):
    cfg, state, manifests, issues = setup(monkeypatch)
    http = FakeHttp()
    page = F.FacebookPage("1236642302860040", "TOKEN", "v27.0", http)
    assert F.run(cfg, state, manifests, NOW, log=lambda *a: None, checkpoint=lambda: True, page=page) == 1
    fb = state["days"]["pod-2026-12-10"]["facebook"]
    assert fb["status"] == "posted" and fb["video_id"] == "FB1"
    finish = [c for c in http.calls if isinstance(c[1], dict) and c[1].get("upload_phase") == "finish"][0]
    assert finish[1]["description"] == "From Notion" and finish[1]["video_state"] == "PUBLISHED"
    upload = [c for c in http.calls if c[1] == "bytes"][0]
    assert upload[0] == "https://rupload.facebook.com/video-upload/v27.0/FB1" and upload[2]["file_size"] == "5"
    assert F.run(cfg, state, manifests, NOW, log=lambda *a: None, checkpoint=lambda: True, page=page) == 0
    assert not issues


def test_not_posted_on_instagram_or_other_lanes_wait(monkeypatch):
    cfg, state, manifests, _ = setup(monkeypatch, status="pending")
    assert F.due_days(cfg, state, manifests, NOW) == []
    cfg, state, manifests, _ = setup(monkeypatch)
    state["days"]["pod-2026-12-10"]["kind"] = "broll"
    assert F.due_days(cfg, state, manifests, NOW) == []


def test_failure_at_publish_step_is_never_retried_and_token_is_hidden(monkeypatch):
    cfg, state, manifests, issues = setup(monkeypatch)
    page = F.FacebookPage("1", "TOKEN", "v27.0", FakeHttp(fail_finish=True))
    assert F.run(cfg, state, manifests, NOW, log=lambda *a: None, checkpoint=lambda: True, page=page) == 0
    fb = state["days"]["pod-2026-12-10"]["facebook"]
    assert fb["status"] == "unsure" and "TOKEN" not in fb["error"] and issues
    assert F.due_days(cfg, state, manifests, NOW) == []


def test_no_token_means_instagram_only(monkeypatch):
    cfg, state, manifests, _ = setup(monkeypatch)
    monkeypatch.delenv("FB_PAGE_TOKEN", raising=False)
    logs = []
    assert F.run(cfg, state, manifests, NOW, log=logs.append) == 0
    assert "not connected" in logs[0] and "facebook" not in state["days"]["pod-2026-12-10"]


def test_facebook_gets_instagrams_copy_with_music(monkeypatch):
    cfg, state, manifests, _ = setup(monkeypatch)
    state["days"]["pod-2026-12-10"]["variants"]["A"]["media_id"] = "IG1"
    got = []
    monkeypatch.setattr(F.requests, "get", lambda url, timeout=0: got.append(url) or Resp({}, content=b"12345"))

    class G:
        def _call(self, method, path, params=None):
            assert path == "IG1" and params == {"fields": "media_url"}
            return {"media_url": "https://cdn.instagram/ig.mp4"}
    page = F.FacebookPage("1", "TOKEN", "v27.0", FakeHttp())
    assert F.run(cfg, state, manifests, NOW, log=lambda *a: None, checkpoint=lambda: True, page=page, graph=G()) == 1
    assert got == ["https://cdn.instagram/ig.mp4"]


def test_facebook_is_paused_in_config_and_posts_nothing(monkeypatch):
    """10 Dec 2026: Sajjad shares to Facebook by hand from Instagram so the posts stay linked."""
    assert load_config()["facebook"]["enabled"] is False
    _, state, manifests, _ = setup(monkeypatch)
    page = F.FacebookPage("1", "TOKEN", "v27.0", FakeHttp())
    assert F.run(dict(load_config(), dry_run=False), state, manifests, NOW, log=lambda *a: None,
                 checkpoint=lambda: True, page=page) == 0
    assert "facebook" not in state["days"]["pod-2026-12-10"]
