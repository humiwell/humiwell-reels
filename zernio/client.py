"""A small client for Zernio (zernio.com), the service that posts to our TikTok and X accounts.

TikTok's own Content Posting API does not accept tools that only post to your own account, and X's API is paid per
call, so the robots post through Zernio instead. Secret: ZERNIO_API_KEY (Zernio > API Keys).
Docs: https://docs.zernio.com and https://zernio.com/openapi.json
"""
import os
from pathlib import Path

import requests

BASE = "https://zernio.com/api/v1"


class ZernioError(Exception):
    def __init__(self, status, message, stage="call", code=None, body=None):
        super().__init__(f"{status}: {message}")
        self.status, self.message, self.stage = status, message, stage
        self.code = code            # Zernio's own error code, e.g. insufficient_balance, duplicate_content
        self.body = body or {}

    @property
    def is_auth(self):
        return self.status in (401, 403)

    @property
    def is_billing(self):
        """402: Zernio refused because billing is not set up (no card) or the prepaid balance is empty."""
        return self.status == 402

    @property
    def nothing_sent(self):
        """True when Zernio refused the request outright, so trying again cannot make a duplicate."""
        return self.stage == "call" and isinstance(self.status, int) and 400 <= self.status < 500 \
            and self.status not in (408, 409)


def key_from_env():
    return (os.environ.get("ZERNIO_API_KEY") or "").replace("﻿", "").strip() or None


def _error_parts(body):
    """(message, code) from a Zernio error body, which may be {"error": "..."} or {"error": {"code", "message"}}."""
    err = body.get("error") if isinstance(body, dict) else None
    code = body.get("code") if isinstance(body, dict) else None
    if isinstance(err, dict):
        code = code or err.get("code")
        msg = err.get("message") or err
    else:
        msg = err or (body.get("message") if isinstance(body, dict) else None) or body
    if isinstance(body, dict):
        code = code or body.get("reason")
    return str(msg)[:500], code


class Zernio:
    def __init__(self, api_key, session=None, base=BASE, timeout=120):
        self.key, self.base, self.timeout = api_key, base, timeout
        self.s = session or requests.Session()
        self.last_status = None      # HTTP status of the last answer (201 created, 202 waiting for funds, 207 ...)

    def _call(self, method, path, idem=None, **kw):
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        try:
            r = self.s.request(method, f"{self.base}{path}", headers=headers, timeout=self.timeout, **kw)
        except requests.RequestException as e:
            # The request may or may not have reached Zernio: the caller retries with the same Idempotency-Key.
            raise ZernioError("network", str(e)[:300], stage="network") from e
        self.last_status = r.status_code
        try:
            body = r.json()
        except ValueError:
            body = {"error": (r.text or "")[:300]}
        if r.status_code >= 400:
            msg, code = _error_parts(body)
            stage = "server" if r.status_code >= 500 else "call"
            raise ZernioError(r.status_code, msg, stage=stage, code=code, body=body if isinstance(body, dict) else {})
        return body

    # ---- accounts ------------------------------------------------------------------
    def accounts(self, platform=None):
        """Connected accounts, optionally only one platform ("tiktok", "twitter")."""
        out = self._call("GET", "/accounts").get("accounts", [])
        return [a for a in out if platform is None or a.get("platform") == platform]

    def tiktok_accounts(self):
        return self.accounts("tiktok")

    def x_accounts(self):
        return self.accounts("twitter")

    def creator_info(self, account_id):
        return self._call("GET", f"/accounts/{account_id}/tiktok/creator-info")

    def commercial_music(self, account_id, country="GB"):
        return self._call("GET", f"/accounts/{account_id}/tiktok/commercial-music",
                          params={"countryCode": country}).get("tracks", [])

    # ---- media -----------------------------------------------------------------------
    def presign(self, filename, content_type, size=None):
        """{uploadUrl, publicUrl, key, expiresIn}. The upload URL works for one hour."""
        body = {"filename": filename, "contentType": content_type}
        if size is not None:
            body["size"] = int(size)
        return self._call("POST", "/media/presign", json=body)

    def upload_media(self, path, content_type="video/mp4"):
        """Uploads a local file to Zernio's storage (presign, then PUT the bytes) and returns its publicUrl,
        for mediaItems in a post. An unused upload expires after a day; a post copies it to permanent storage."""
        p = Path(path)
        size = p.stat().st_size
        pre = self.presign(p.name, content_type, size)
        try:
            with open(p, "rb") as f:
                # No Authorization header: the file goes straight to storage, not to the API.
                r = self.s.put(pre["uploadUrl"], data=f, headers={"Content-Type": content_type,
                                                                  "Content-Length": str(size)},
                               timeout=max(self.timeout, 600))
        except requests.RequestException as e:
            raise ZernioError("network", f"upload failed: {str(e)[:300]}", stage="upload") from e
        if r.status_code >= 300:
            raise ZernioError(r.status_code, f"storage refused the upload: {(r.text or '')[:200]}", stage="upload")
        return pre["publicUrl"]

    # ---- posts -------------------------------------------------------------------------
    def create_post(self, body, idem):
        """Creates (and publishes or schedules) a post. idem: our marker, so a retry within 24 hours
        returns the same post instead of making a second one."""
        out = self._call("POST", "/posts", idem=idem, json=body)
        return out.get("post") or out

    def get_post(self, post_id):
        out = self._call("GET", f"/posts/{post_id}")
        return out.get("post") or out


def post_id(post):
    return (post or {}).get("_id") or (post or {}).get("id")


def platform_entry(post, platform):
    """One platform's part of a post: status, platformPostUrl, errorMessage."""
    for p in (post or {}).get("platforms") or []:
        if p.get("platform") == platform:
            return p
    return {}


def tiktok_entry(post):
    """The TikTok part of a post: status, platformPostUrl, errorMessage."""
    return platform_entry(post, "tiktok")
