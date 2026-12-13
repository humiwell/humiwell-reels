"""A small client for Zernio (zernio.com), the TikTok-audited app that posts to our TikTok account.

TikTok's own Content Posting API does not accept tools that only post to your own account, so the robot posts
through Zernio instead. Secret: ZERNIO_API_KEY (Zernio > API Keys). Docs: https://zernio.com/openapi.json
"""
import os

import requests

BASE = "https://zernio.com/api/v1"


class ZernioError(Exception):
    def __init__(self, status, message, stage="call"):
        super().__init__(f"{status}: {message}")
        self.status, self.message, self.stage = status, message, stage

    @property
    def is_auth(self):
        return self.status in (401, 403)

    @property
    def nothing_sent(self):
        """True when Zernio refused the request outright, so trying again cannot make a duplicate."""
        return self.stage == "call" and isinstance(self.status, int) and 400 <= self.status < 500 \
            and self.status not in (408, 409)


def key_from_env():
    return (os.environ.get("ZERNIO_API_KEY") or "").replace("\ufeff", "").strip() or None


class Zernio:
    def __init__(self, api_key, session=None, base=BASE, timeout=120):
        self.key, self.base, self.timeout = api_key, base, timeout
        self.s = session or requests.Session()

    def _call(self, method, path, idem=None, **kw):
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        try:
            r = self.s.request(method, f"{self.base}{path}", headers=headers, timeout=self.timeout, **kw)
        except requests.RequestException as e:
            # The request may or may not have reached Zernio: the caller retries with the same Idempotency-Key.
            raise ZernioError("network", str(e)[:300], stage="network") from e
        try:
            body = r.json()
        except ValueError:
            body = {"error": (r.text or "")[:300]}
        if r.status_code >= 400:
            msg = body.get("error") or body.get("message") or body
            stage = "server" if r.status_code >= 500 else "call"
            raise ZernioError(r.status_code, str(msg)[:500], stage=stage)
        return body

    def tiktok_accounts(self):
        return [a for a in self._call("GET", "/accounts").get("accounts", []) if a.get("platform") == "tiktok"]

    def creator_info(self, account_id):
        return self._call("GET", f"/accounts/{account_id}/tiktok/creator-info")

    def commercial_music(self, account_id, country="GB"):
        return self._call("GET", f"/accounts/{account_id}/tiktok/commercial-music",
                          params={"countryCode": country}).get("tracks", [])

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


def tiktok_entry(post):
    """The TikTok part of a post: status, platformPostUrl, errorMessage."""
    for p in (post or {}).get("platforms") or []:
        if p.get("platform") == "tiktok":
            return p
    return {}
