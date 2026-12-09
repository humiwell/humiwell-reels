"""A small YouTube Data API v3 client (plain requests): sign-in refresh, channel, recent uploads, upload, stats.

Sign-in uses a refresh token made once with `python -m shorts auth` and kept in the GitHub secrets
YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN.
"""
import json
import os
import time
from pathlib import Path

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]

# Reasons that mean "stop for today": the project's API quota, or the channel's own daily upload limit.
QUOTA_REASONS = ("quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded", "userRateLimitExceeded")


class YouTubeError(Exception):
    """stage: "auth", "init" (nothing was uploaded), "upload" (bytes may have reached YouTube) or "api"."""

    def __init__(self, status, reason, message, stage="api"):
        super().__init__(f"HTTP {status} {reason}: {message}")
        self.status, self.reason, self.message, self.stage = status, reason, message, stage

    @property
    def is_quota(self):
        return self.reason in QUOTA_REASONS

    @property
    def is_auth(self):
        """The refresh token no longer works: the owner must sign in again."""
        return self.reason in ("invalid_grant", "unauthorized_client", "invalid_client")


def _error_from(r, stage):
    reason, message = "", r.text[:300]
    try:
        body = r.json()
        err = body.get("error")
        if isinstance(err, dict):                       # API errors
            message = err.get("message", message)
            errs = err.get("errors") or []
            reason = (errs[0].get("reason") if errs else "") or err.get("status", "")
        elif isinstance(err, str):                      # OAuth errors: {"error": "invalid_grant", ...}
            reason, message = err, body.get("error_description", err)
    except ValueError:
        pass
    return YouTubeError(r.status_code, reason or "error", message, stage)


def credentials_from_env():
    """(client_id, client_secret, refresh_token) or None when any of the three secrets is missing."""
    vals = [os.environ.get(n, "").replace("﻿", "").strip()
            for n in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")]
    return tuple(vals) if all(vals) else None


class YouTube:
    def __init__(self, client_id, client_secret, refresh_token, session=None, sleep=time.sleep):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.s = session or requests.Session()
        self.sleep = sleep
        self.access_token = None
        self._channel = None

    # ---- sign-in -----------------------------------------------------------
    def refresh(self):
        r = self.s.post(TOKEN_URL, timeout=30, data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
        if r.status_code != 200:
            raise _error_from(r, "auth")
        self.access_token = r.json()["access_token"]
        return self.access_token

    def _headers(self):
        if not self.access_token:
            self.refresh()
        return {"Authorization": f"Bearer {self.access_token}"}

    def _get(self, path, params):
        for attempt in range(2):
            r = self.s.get(f"{API}/{path}", params=params, headers=self._headers(), timeout=30)
            if r.status_code == 401 and attempt == 0:
                self.refresh()
                continue
            if r.status_code >= 400:
                raise _error_from(r, "api")
            return r.json()

    # ---- channel -----------------------------------------------------------
    def my_channel(self):
        """{"id", "title", "uploads"} of the signed-in channel (channels.list mine=true)."""
        if self._channel is None:
            items = self._get("channels", {"part": "snippet,contentDetails", "mine": "true"}).get("items") or []
            if not items:
                raise YouTubeError(200, "noChannel", "this Google account has no YouTube channel")
            c = items[0]
            self._channel = {"id": c["id"], "title": c["snippet"].get("title", ""),
                             "uploads": c["contentDetails"]["relatedPlaylists"]["uploads"]}
        return self._channel

    def recent_upload_ids(self, n=50):
        """Ids of the channel's newest uploads (private ones too, because we are the owner)."""
        data = self._get("playlistItems", {"part": "contentDetails", "playlistId": self.my_channel()["uploads"],
                                           "maxResults": min(50, n)})
        return [i["contentDetails"]["videoId"] for i in data.get("items") or []]

    def videos(self, ids, part="snippet,status"):
        if not ids:
            return []
        return self._get("videos", {"part": part, "id": ",".join(ids), "maxResults": 50}).get("items") or []

    def find_marker(self, marker, n=50):
        """The id of a recent upload that carries the robot's hidden marker tag, or None."""
        for v in self.videos(self.recent_upload_ids(n), "snippet"):
            if marker in (v.get("snippet", {}).get("tags") or []):
                return v["id"]
        return None

    # ---- upload ------------------------------------------------------------
    def upload(self, path, body, notify_subscribers=False, tries=3):
        """Resumable upload: start a session, then send the bytes (resuming after a dropped connection).
        Returns the new video resource."""
        path = Path(path)
        size = path.stat().st_size
        params = {"uploadType": "resumable", "part": "snippet,status",
                  "notifySubscribers": "true" if notify_subscribers else "false"}
        headers = dict(self._headers(), **{"Content-Type": "application/json; charset=UTF-8",
                                           "X-Upload-Content-Type": "video/mp4",
                                           "X-Upload-Content-Length": str(size)})
        r = self.s.post(UPLOAD_URL, params=params, headers=headers, data=json.dumps(body), timeout=60)
        if r.status_code == 401:
            self.refresh()
            headers.update(self._headers())
            r = self.s.post(UPLOAD_URL, params=params, headers=headers, data=json.dumps(body), timeout=60)
        if r.status_code != 200 or not r.headers.get("Location"):
            raise _error_from(r, "init")
        session_url = r.headers["Location"]
        data = path.read_bytes()
        offset, last = 0, None
        for attempt in range(tries):
            try:
                h = {"Content-Type": "video/mp4", "Content-Length": str(size - offset)}
                if offset:
                    h["Content-Range"] = f"bytes {offset}-{size - 1}/{size}"
                r = self.s.put(session_url, data=data[offset:], headers=h, timeout=600)
                if r.status_code in (200, 201):
                    return r.json()
                if r.status_code < 500 and r.status_code != 308:
                    raise _error_from(r, "upload")
                last = _error_from(r, "upload")
            except requests.RequestException as e:
                last = YouTubeError(0, "network", str(e), "upload")
            # Ask how much arrived, then send the rest.
            self.sleep(2 ** attempt)
            try:
                st = self.s.put(session_url, headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"},
                                timeout=60)
                if st.status_code in (200, 201):
                    return st.json()
                rng = st.headers.get("Range", "")
                offset = int(rng.split("-")[-1]) + 1 if st.status_code == 308 and rng else 0
            except requests.RequestException:
                pass
        raise last or YouTubeError(0, "network", "upload did not finish", "upload")
