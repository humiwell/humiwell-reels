"""Talks to Pinterest's own API v5 for the Humiwell business account: login, boards, video upload and the Pin.

Docs (checked 13 Dec 2026): developers.pinterest.com/docs/ and the OpenAPI spec github.com/pinterest/api-description
- Login: https://www.pinterest.com/oauth/ then POST {api_base}/oauth/token with Basic auth (app id : app secret).
  Access tokens last 30 days. Refresh tokens are "continuous": 60 days, and every refresh returns a NEW refresh
  token (save it each time). continuous_refresh=true is sent for apps made before 25 Sep 2025.
- Video Pin: POST /media {"media_type": "video"} -> POST the file to upload_url (an S3 form: every
  upload_parameters field, then the file as "file") -> GET /media/{id} until status "succeeded" ->
  POST /pins with board_id, title (max 100), description (max 800; we keep 500), link (max 2048),
  alt_text (max 500) and media_source {source_type: "video_id", media_id, cover}.
- The sandbox (api-sandbox.pinterest.com) has its own tokens and cannot make video Pins.

Rules this file keeps:
- Upload steps may be tried again (nothing is public until the Pin call).
- The Pin call is sent once and never repeated by this file: no clear answer means Uncertain, and the robot
  then asks a person instead of trying again.
- Tokens and the app secret never appear in logs or errors (scrubbed).
"""
import base64
import time
from urllib.parse import quote, urlencode

import requests

from .settings import AUTHORIZE_URL

MAX_TITLE = 100
MAX_DESCRIPTION = 500          # Pinterest allows 800; Humiwell keeps Pins to 500
MAX_ALT = 500
MAX_LINK = 2048


class PinterestError(Exception):
    def __init__(self, status, message, stage="call", code=None):
        super().__init__(f"Pinterest error {status}: {message}")
        self.status, self.message, self.stage, self.code = status, message, stage, code

    @property
    def login_problem(self):
        return self.status == 401


class Uncertain(PinterestError):
    """The Pin request was sent but no clear answer came back. It may or may not be live."""


class RateLimited(PinterestError):
    """Pinterest said 429 (too many calls). Nothing was made; try again later."""


class BudgetSpent(PinterestError):
    """The robot's own daily limit of Pinterest calls is used up. Nothing was sent."""

    def __init__(self, message="the daily Pinterest call limit is used up"):
        super().__init__("budget", message, stage="budget")


def scrub(text, secrets=()):
    out = str(text)
    for s in secrets:
        if s and len(str(s)) >= 6:
            out = out.replace(str(s), "***")
    return out


# ---- login (OAuth 2) ------------------------------------------------------------
def login_url(app_id, redirect_uri, scopes, state):
    """The link the owner clicks. Pinterest sends them back to redirect_uri?code=...&state=..."""
    return AUTHORIZE_URL + "?" + urlencode({"client_id": app_id, "redirect_uri": redirect_uri,
                                            "response_type": "code", "scope": scopes, "state": state},
                                           quote_via=quote, safe=",")


def token_url(api_base):
    return f"{str(api_base).rstrip('/')}/oauth/token"


def _token_call(api_base, data, app_id, app_secret, http, secrets=()):
    basic = base64.b64encode(f"{app_id}:{app_secret}".encode()).decode()
    hide = tuple(secrets) + (app_secret, basic)
    try:
        r = http.request("POST", token_url(api_base), data=data, timeout=60,
                         headers={"Authorization": f"Basic {basic}",
                                  "Content-Type": "application/x-www-form-urlencoded"})
    except requests.RequestException as e:
        raise PinterestError(0, scrub(f"Could not reach Pinterest: {e}", hide), stage="network") from None
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400 or not body.get("access_token"):
        msg = body.get("message") or body.get("error_description") or body.get("error") or r.text[:300]
        raise PinterestError(r.status_code, scrub(msg, hide), code=body.get("code"))
    return body


def exchange_code(code, app_id, app_secret, redirect_uri, api_base, http=requests):
    """Swaps the one-time login code for an access token (30 days) and a refresh token (60 days)."""
    return _token_call(api_base, {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                                  "continuous_refresh": "true"}, app_id, app_secret, http, (code,))


def refresh(refresh_token, app_id, app_secret, api_base, http=requests):
    """A new access token AND a new refresh token (Pinterest rotates it: the new one must be saved)."""
    return _token_call(api_base, {"grant_type": "refresh_token", "refresh_token": refresh_token,
                                  "continuous_refresh": "true"}, app_id, app_secret, http, (refresh_token,))


# ---- the account -----------------------------------------------------------------
class PinterestAccount:
    def __init__(self, token, api_base, http=requests, sleep=time.sleep, spend=None, wait_every=10, wait_tries=30):
        self.token = token
        self.base = str(api_base).rstrip("/")
        self.http, self.sleep = http, sleep
        self.spend = spend or (lambda n=1, final=False: None)   # counts each call (may raise BudgetSpent)
        self.wait_every, self.wait_tries = wait_every, wait_tries

    def _scrub(self, text):
        return scrub(text, (self.token,))

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    def _fail(self, r, stage="call"):
        try:
            body = r.json()
        except ValueError:
            body = {}
        msg = body.get("message") or r.text or ""
        code = body.get("code")
        if r.status_code == 403 and code == 29:
            msg = f"{msg} (Trial access cannot make Pins on the live site: apply for Standard access, docs/PINTEREST.md)"
        cls = RateLimited if r.status_code == 429 else PinterestError
        return cls(r.status_code, self._scrub(str(msg)[:500]), stage=stage, code=code)

    def _call(self, method, path, tries=1, **kw):
        """One API call. tries=2 sends it once more after a network error or a Pinterest server error
        (only used for steps that are safe to repeat)."""
        last = None
        for _ in range(max(1, tries)):
            self.spend(1)
            try:
                r = self.http.request(method, f"{self.base}{path}", headers=self._headers(), timeout=120, **kw)
            except requests.RequestException as e:
                last = PinterestError(0, self._scrub(f"Could not reach Pinterest: {e}"), stage="network")
                continue
            if r.status_code >= 500:
                last = self._fail(r, stage="server")
                continue
            if r.status_code >= 400:
                raise self._fail(r)
            return r.json() if r.content else {}
        raise last

    # ---- account and boards (read-only, plus making a board) -----------------------
    def user_account(self):
        return self._call("GET", "/user_account", tries=2)

    def boards(self, max_pages=20):
        """Every board (the sandbox can return empty pages that still have a bookmark, so keep going)."""
        out, bookmark = [], None
        for _ in range(max_pages):
            q = "?page_size=250" + (f"&bookmark={quote(bookmark, safe='')}" if bookmark else "")
            body = self._call("GET", f"/boards{q}", tries=2)
            out.extend(body.get("items") or [])
            bookmark = body.get("bookmark")
            if not bookmark:
                break
        return out

    def find_board(self, name):
        want = str(name or "").strip().lower()
        return next((b for b in self.boards() if str(b.get("name", "")).strip().lower() == want), None)

    def create_board(self, name, description="", privacy="PUBLIC"):
        return self._call("POST", "/boards", json={"name": name, "description": description[:500],
                                                    "privacy": privacy})

    # ---- video upload (safe to repeat) ---------------------------------------------
    def register_media(self):
        body = self._call("POST", "/media", tries=2, json={"media_type": "video"})
        if not body.get("media_id") or not body.get("upload_url"):
            raise PinterestError(500, "Pinterest did not give an upload address for the video", stage="server")
        return body

    def upload_file(self, upload_url, params, data, filename="video.mp4"):
        """The file goes straight to Pinterest's storage (Amazon S3): every upload_parameters field, then the file
        as "file". No Pinterest token is sent there."""
        last = None
        for _ in range(2):
            self.spend(1)
            try:
                up = self.http.request("POST", upload_url, data=dict(params or {}), timeout=900,
                                       files={"file": (filename, data, "video/mp4")})
            except requests.RequestException as e:
                last = PinterestError(0, self._scrub(f"Video upload failed: {e}"), stage="network")
                continue
            if up.status_code >= 500:
                last = PinterestError(up.status_code, self._scrub(f"Video upload failed: {up.text[:300]}"), "server")
                continue
            if up.status_code >= 400:
                raise PinterestError(up.status_code, self._scrub(f"Video upload failed: {up.text[:300]}"))
            return True
        raise last

    def upload_video(self, data, log=print):
        """Registers and uploads the video. Returns the media id."""
        reg = self.register_media()
        self.upload_file(reg["upload_url"], reg.get("upload_parameters"), data)
        log(f"  Pinterest: uploaded {len(data) // 1_000_000} MB as media {reg['media_id']}.")
        return str(reg["media_id"])

    def media_status(self, media_id):
        return self._call("GET", f"/media/{quote(str(media_id), safe='')}", tries=2).get("status")

    def wait_ready(self, media_id, log=print):
        """Waits until Pinterest has processed the video (status "succeeded")."""
        for _ in range(max(1, int(self.wait_tries))):
            status = self.media_status(media_id)
            if status == "succeeded":
                return status
            if status == "failed":
                raise PinterestError(422, "Pinterest could not process the video (status failed). Check it is an "
                                          "MP4 (H.264), 4 seconds to 5 minutes long.")
            self.sleep(self.wait_every)
        raise PinterestError(408, "Pinterest was still processing the video when the wait ran out.")

    # ---- the Pin (sent once, never repeated) -------------------------------------
    def create_pin(self, board_id, title, description, link, alt_text, media_id, cover):
        """cover: {"cover_image_data": base64 jpeg} or {"cover_image_key_frame_time": seconds}. Returns the Pin id."""
        source = {"source_type": "video_id", "media_id": str(media_id)}
        source.update(cover or {})
        if source.get("cover_image_data"):
            source.setdefault("cover_image_content_type", "image/jpeg")
        body = {"board_id": str(board_id), "title": title[:MAX_TITLE], "description": description[:MAX_DESCRIPTION],
                "link": link[:MAX_LINK], "alt_text": alt_text[:MAX_ALT], "media_source": source}
        self.spend(1, final=True)       # the call kept back for the Pin itself
        try:
            r = self.http.request("POST", f"{self.base}/pins", headers=self._headers(), json=body, timeout=120)
        except requests.RequestException as e:
            raise Uncertain(0, self._scrub(f"No answer from Pinterest after sending the Pin: {e}"), "sent") from None
        if r.status_code >= 500:
            raise Uncertain(r.status_code, self._scrub(f"Pinterest had a server problem after the Pin was sent: "
                                                       f"{r.text[:300]}"), "sent")
        if r.status_code >= 400:
            raise self._fail(r)
        try:
            pin_id = str((r.json() or {}).get("id") or "")
        except ValueError:
            pin_id = ""
        if not pin_id:
            raise Uncertain(r.status_code, "Pinterest accepted the Pin but did not say its id.", "sent")
        return pin_id


def pin_link(pin_id):
    return f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else ""
