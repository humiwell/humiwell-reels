"""The YouTube client (resumable upload, errors), the one-time sign-in helper, and the git save."""
import json
import subprocess
import threading
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from shorts import auth, store
from shorts.youtube import YouTube, YouTubeError, credentials_from_env


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeSession:
    def __init__(self, script):
        self.script = list(script)     # list of (method, check, response)
        self.calls = []

    def _next(self, method, url, **kw):
        self.calls.append((method, url, kw))
        m, resp = self.script.pop(0)
        assert m == method, (m, method, url)
        if isinstance(resp, Exception):
            raise resp
        return resp

    def post(self, url, **kw):
        return self._next("POST", url, **kw)

    def put(self, url, **kw):
        return self._next("PUT", url, **kw)

    def get(self, url, **kw):
        return self._next("GET", url, **kw)


TOKEN = ("POST", Resp(200, {"access_token": "at"}))


def test_resumable_upload(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"0123456789")
    s = FakeSession([TOKEN, ("POST", Resp(200, {}, {"Location": "https://up/session1"})),
                     ("PUT", Resp(200, {"id": "abc", "status": {"privacyStatus": "private"}}))])
    yt = YouTube("id", "secret", "refresh", session=s, sleep=lambda *_: None)
    out = yt.upload(f, {"snippet": {"title": "t"}, "status": {"privacyStatus": "private"}}, notify_subscribers=False)
    assert out["id"] == "abc"
    _, url, kw = s.calls[1]
    assert url == "https://www.googleapis.com/upload/youtube/v3/videos"
    assert kw["params"] == {"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"}
    assert kw["headers"]["X-Upload-Content-Length"] == "10" and kw["headers"]["Authorization"] == "Bearer at"
    assert s.calls[2][2]["data"] == b"0123456789"


def test_upload_resumes_after_a_dropped_connection(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"0123456789")
    s = FakeSession([TOKEN, ("POST", Resp(200, {}, {"Location": "https://up/s"})),
                     ("PUT", requests.ConnectionError("reset")),
                     ("PUT", Resp(308, None, {"Range": "bytes=0-3"})),      # 4 bytes arrived
                     ("PUT", Resp(201, {"id": "abc"}))])
    yt = YouTube("id", "secret", "refresh", session=s, sleep=lambda *_: None)
    assert yt.upload(f, {})["id"] == "abc"
    last = s.calls[-1][2]
    assert last["data"] == b"456789" and last["headers"]["Content-Range"] == "bytes 4-9/10"


def test_quota_error_at_start_is_marked_init(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x")
    err = {"error": {"code": 403, "message": "quota", "errors": [{"reason": "quotaExceeded"}]}}
    s = FakeSession([TOKEN, ("POST", Resp(403, err))])
    with pytest.raises(YouTubeError) as e:
        YouTube("id", "s", "r", session=s).upload(f, {})
    assert e.value.is_quota and e.value.stage == "init"
    limit = {"error": {"code": 400, "errors": [{"reason": "uploadLimitExceeded"}]}}
    assert YouTubeError(400, "uploadLimitExceeded", "").is_quota and limit


def test_invalid_grant_is_an_auth_error():
    s = FakeSession([("POST", Resp(400, {"error": "invalid_grant", "error_description": "Token has been expired"}))])
    with pytest.raises(YouTubeError) as e:
        YouTube("id", "s", "r", session=s).my_channel()
    assert e.value.is_auth and e.value.stage == "auth"


def test_find_marker_reads_recent_uploads():
    s = FakeSession([TOKEN,
                     ("GET", Resp(200, {"items": [{"id": "UC1", "snippet": {"title": "Humiwell"},
                                                   "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})),
                     ("GET", Resp(200, {"items": [{"contentDetails": {"videoId": "v1"}},
                                                  {"contentDetails": {"videoId": "v2"}}]})),
                     ("GET", Resp(200, {"items": [{"id": "v1", "snippet": {"tags": ["a"]}},
                                                  {"id": "v2", "snippet": {"tags": ["hw-2026-12-12-F"]}}]}))])
    yt = YouTube("id", "s", "r", session=s)
    assert yt.find_marker("hw-2026-12-12-F") == "v2"
    assert s.calls[2][2]["params"]["playlistId"] == "UU1"
    assert s.calls[3][2]["params"]["id"] == "v1,v2"


def test_credentials_need_all_three(monkeypatch):
    monkeypatch.setenv("YT_CLIENT_ID", "a")
    monkeypatch.setenv("YT_CLIENT_SECRET", "b")
    monkeypatch.delenv("YT_REFRESH_TOKEN", raising=False)
    assert credentials_from_env() is None
    monkeypatch.setenv("YT_REFRESH_TOKEN", "﻿c\n")
    assert credentials_from_env() == ("a", "b", "c")


# ---- auth ----------------------------------------------------------------------
def test_auth_url_asks_for_offline_upload_and_readonly():
    url = auth.auth_url("cid", "http://127.0.0.1:5555", "st", "chal")
    q = parse_qs(urlparse(url).query)
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["scope"] == ["https://www.googleapis.com/auth/youtube.upload "
                          "https://www.googleapis.com/auth/youtube.readonly"]
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["http://127.0.0.1:5555"]


def test_secrets_go_through_stdin_only():
    seen = {}

    def fake_run(cmd, input=None, **kw):
        seen["cmd"], seen["input"] = cmd, input
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    auth.gh_set_secret("YT_REFRESH_TOKEN", "1//very-secret", run=fake_run)
    assert seen["cmd"] == ["gh", "secret", "set", "YT_REFRESH_TOKEN", "--repo", "humiwell/humiwell-reels"]
    assert seen["input"] == b"1//very-secret"


def test_read_client(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"installed": {"client_id": "x.apps.googleusercontent.com", "client_secret": "s"}}))
    assert auth.read_client(p) == ("x.apps.googleusercontent.com", "s")
    p.write_text("{}")
    with pytest.raises(ValueError):
        auth.read_client(p)


def test_local_catcher_receives_the_code():
    from http.server import HTTPServer
    server = HTTPServer(("127.0.0.1", 0), auth._Catcher)
    port = server.server_address[1]
    t = threading.Thread(target=lambda: requests.get(f"http://127.0.0.1:{port}/?code=abc&state=xyz", timeout=10))
    t.start()
    try:
        got = auth.wait_for_code(server, timeout=10)
    finally:
        t.join()
        server.server_close()
    assert got == {"code": "abc", "state": "xyz"}


# ---- git save ----------------------------------------------------------------
def test_git_sync_only_adds_shorts_files(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "youtube.json").write_text("{}")
    calls = []

    def fake_run(cmd, cwd=None, **kw):
        calls.append(cmd[1:])
        rc = 1 if cmd[1:3] == ["diff", "--cached"] else 0
        return subprocess.CompletedProcess(cmd, rc, "", "")
    assert store.git_sync("msg", root=tmp_path, run=fake_run, sleep=lambda *_: None)
    adds = [c for c in calls if c[0] == "add"]
    assert adds == [["add", "--", "state/youtube.json"]]
    assert ["commit", "-m", "msg"] in calls and ["push", "--quiet"] in calls


def test_git_sync_reports_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    fail = lambda cmd, cwd=None, **kw: subprocess.CompletedProcess(cmd, 1, "", "")  # noqa: E731
    assert store.git_sync("m", root=tmp_path, run=fail, sleep=lambda *_: None) is False
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert store.git_sync("m", root=tmp_path, run=fail) is True     # off GitHub: nothing to do
