"""Talks to LinkedIn for the Humiwell Company Page: login, video upload and the post.

Adapted from the linkedin-poster repo (poster/linkedin.py), but the author is the Page (urn:li:organization:<id>)
and the app uses LinkedIn's Community Management API (Development tier). Docs:
learn.microsoft.com/linkedin/marketing/community-management/shares/videos-api and posts-api.

Rules this file keeps:
- Upload steps may be tried again (nothing is public until the post call).
- The post call is sent once and never repeated by this file: no clear answer means
  Uncertain, and the robot then asks a person instead of trying again.
- The token, client secret and refresh token never appear in logs or errors (scrubbed).
"""
import time
from urllib.parse import quote, urlencode

import requests

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
INTROSPECT_URL = "https://www.linkedin.com/oauth/v2/introspectToken"
REST = "https://api.linkedin.com/rest"
MAX_CAPTION = 3000
RESERVED = set("|{}@[]()<>#\\*_~")


class LinkedInError(Exception):
    def __init__(self, status, message, stage="call"):
        super().__init__(f"LinkedIn error {status}: {message}")
        self.status, self.message, self.stage = status, message, stage

    @property
    def login_problem(self):
        return self.status == 401


class Uncertain(LinkedInError):
    """The post request was sent but no clear answer came back. It may or may not be live."""


class BudgetSpent(LinkedInError):
    """The robot's own daily limit of LinkedIn calls is used up. Nothing was sent."""

    def __init__(self, message="the daily LinkedIn call limit is used up"):
        super().__init__("budget", message, stage="budget")


def scrub(text, secrets=()):
    out = str(text)
    for s in secrets:
        if s and len(str(s)) >= 6:
            out = out.replace(str(s), "***")
    return out


# ---- caption text -----------------------------------------------------------
def little_text(text):
    """LinkedIn reads some characters as commands ( like ( ) * _ @ ). Put a backslash in front of
    them so they show as normal text. Hashtags like #Wellbeing are left alone so they still work."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#" and i + 1 < n and text[i + 1].isalnum() and (i == 0 or not text[i - 1].isalnum()):
            j = i + 1
            while j < n and text[j].isalnum():
                j += 1
            out.append(text[i:j])
            i = j
            continue
        out.append("\\" + ch if ch in RESERVED else ch)
        i += 1
    return "".join(out)


# ---- login (OAuth) ----------------------------------------------------------
def login_url(client_id, redirect_uri, scopes, state="humiwell-reels-linkedin"):
    """The link you click to log in. LinkedIn then sends you back to redirect_uri with a code."""
    return AUTH_URL + "?" + urlencode({"response_type": "code", "client_id": client_id,
                                       "redirect_uri": redirect_uri, "state": state,
                                       "scope": scopes}, quote_via=quote)


def _form(url, data, http, secrets=()):
    try:
        r = http.request("POST", url, data=data, timeout=60,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
    except requests.RequestException as e:
        raise LinkedInError(0, scrub(f"Could not reach LinkedIn: {e}", secrets), stage="network") from None
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400:
        msg = body.get("error_description") or body.get("error") or r.text[:300]
        raise LinkedInError(r.status_code, scrub(msg, secrets))
    return body


def exchange_code(code, client_id, client_secret, redirect_uri, http=requests):
    """Swaps the one-time login code for an access token (about 60 days), and a refresh token if LinkedIn
    gives this app one."""
    return _form(TOKEN_URL, {"grant_type": "authorization_code", "code": code, "client_id": client_id,
                             "client_secret": client_secret, "redirect_uri": redirect_uri}, http,
                 (code, client_secret))


def refresh(refresh_token, client_id, client_secret, http=requests):
    """A new access token from a refresh token (only for apps LinkedIn gives refresh tokens to)."""
    return _form(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": refresh_token,
                             "client_id": client_id, "client_secret": client_secret}, http,
                 (refresh_token, client_secret))


def introspect(token, client_id, client_secret, http=requests):
    """Asks LinkedIn whether a token still works and when it ends (expires_at, in seconds)."""
    return _form(INTROSPECT_URL, {"client_id": client_id, "client_secret": client_secret, "token": token}, http,
                 (token, client_secret))


# ---- the Page -----------------------------------------------------------------
class LinkedInPage:
    def __init__(self, token, org_id, api_version="202611", http=requests, sleep=time.sleep, spend=None,
                 wait_every=15, wait_tries=20):
        self.token = token
        self.author = f"urn:li:organization:{org_id}"
        self.version = str(api_version)
        self.http, self.sleep = http, sleep
        self.spend = spend or (lambda n=1, final=False: None)     # counts each call against the daily limit (may raise BudgetSpent)
        self.wait_every, self.wait_tries = wait_every, wait_tries

    def _scrub(self, text):
        return scrub(text, (self.token,))

    def _headers(self, json_body=True):
        h = {"Authorization": f"Bearer {self.token}", "X-Restli-Protocol-Version": "2.0.0",
             "LinkedIn-Version": self.version}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _fail(self, r, stage="call"):
        try:
            msg = r.json().get("message") or r.text
        except ValueError:
            msg = r.text
        if r.status_code == 426 or ("version" in str(msg).lower() and "not active" in str(msg).lower()):
            msg = f"{msg} (Fix: set linkedin: api_version in config.yml to a newer month.)"
        return LinkedInError(r.status_code, self._scrub(str(msg)[:500]), stage=stage)

    def _rest(self, method, path, tries=1, **kw):
        """One REST call. tries=2 sends it once more after a network error or a LinkedIn server error
        (only used for steps that are safe to repeat)."""
        last = None
        for _ in range(max(1, tries)):
            self.spend(1)
            try:
                r = self.http.request(method, f"{REST}{path}", headers=self._headers(), timeout=120, **kw)
            except requests.RequestException as e:
                last = LinkedInError(0, self._scrub(f"Could not reach LinkedIn: {e}"), stage="network")
                continue
            if r.status_code >= 500:
                last = self._fail(r, stage="server")
                continue
            if r.status_code >= 400:
                raise self._fail(r)
            return r
        raise last

    # ---- checks -------------------------------------------------------------------
    def latest_posts(self, count=1):
        """The Page's newest posts (read-only). Proves the login can read the Page."""
        q = f"/posts?q=author&author={quote(self.author, safe='')}&count={int(count)}&sortBy=LAST_MODIFIED"
        return self._rest("GET", q).json().get("elements", [])

    # ---- video upload (safe to repeat) -------------------------------------------
    def upload_video(self, data, log=print):
        r = self._rest("POST", "/videos?action=initializeUpload", tries=2,
                       json={"initializeUploadRequest": {"owner": self.author, "fileSizeBytes": len(data),
                                                         "uploadCaptions": False, "uploadThumbnail": False}})
        value = r.json()["value"]
        part_ids = []
        for part in value["uploadInstructions"]:  # LinkedIn wants the file in pieces of about 4 MB
            chunk = data[part["firstByte"]:part["lastByte"] + 1]
            part_ids.append(self._put_part(part["uploadUrl"], chunk))
        self._rest("POST", "/videos?action=finalizeUpload", tries=2,
                   json={"finalizeUploadRequest": {"video": value["video"],
                                                   "uploadToken": value.get("uploadToken", ""),
                                                   "uploadedPartIds": part_ids}})
        log(f"  LinkedIn: uploaded {len(data) // 1_000_000} MB in {len(part_ids)} part(s) as {value['video']}.")
        return value["video"]

    def _put_part(self, url, chunk):
        last = None
        for _ in range(2):
            self.spend(1)
            try:
                up = self.http.request("PUT", url, data=chunk, timeout=600,
                                       headers={"Content-Type": "application/octet-stream"})
            except requests.RequestException as e:
                last = LinkedInError(0, self._scrub(f"Video upload failed: {e}"), stage="network")
                continue
            if up.status_code >= 500:
                last = LinkedInError(up.status_code, self._scrub(f"Video upload failed: {up.text[:300]}"), "server")
                continue
            if up.status_code >= 400:
                raise LinkedInError(up.status_code, self._scrub(f"Video upload failed: {up.text[:300]}"))
            return up.headers.get("etag") or up.headers.get("ETag") or ""
        raise last

    def video_status(self, urn):
        body = self._rest("GET", f"/videos/{quote(urn, safe='')}", tries=2).json()
        return body.get("status"), body.get("processingFailureReason")

    def wait_available(self, urn, log=print):
        """Waits until LinkedIn has finished processing the video (status AVAILABLE): every 15 s, 20 times."""
        for _ in range(max(1, int(self.wait_tries))):
            status, reason = self.video_status(urn)
            if status == "AVAILABLE":
                return status
            if status == "PROCESSING_FAILED":
                raise LinkedInError(422, f"LinkedIn could not process the video: {reason or 'no reason given'}")
            self.sleep(self.wait_every)
        raise LinkedInError(408, "LinkedIn was still processing the video when the wait ran out.")

    # ---- the post (sent once, never repeated) -------------------------------------
    def create_post(self, caption, video_urn, title=""):
        """Returns the new post's id (a urn like urn:li:share:... or urn:li:ugcPost:...)."""
        body = {"author": self.author, "commentary": little_text(caption), "visibility": "PUBLIC",
                "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                                 "thirdPartyDistributionChannels": []},
                "content": {"media": {"title": title[:200], "id": video_urn}},
                "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        self.spend(1, final=True)       # the call kept back for the post itself
        try:
            r = self.http.request("POST", f"{REST}/posts", headers=self._headers(), json=body, timeout=120)
        except requests.RequestException as e:
            raise Uncertain(0, self._scrub(f"No answer from LinkedIn after sending the post: {e}"), "sent") from None
        if r.status_code >= 500:
            raise Uncertain(r.status_code, self._scrub(f"LinkedIn had a server problem after the post was sent: "
                                                       f"{r.text[:300]}"), "sent")
        if r.status_code >= 400:
            raise self._fail(r)
        urn = r.headers.get("x-restli-id") or r.headers.get("X-RestLi-Id") or ""
        if not urn:
            raise Uncertain(r.status_code, "LinkedIn accepted the post but did not say its id.", "sent")
        return urn


def post_link(urn):
    return f"https://www.linkedin.com/feed/update/{urn}/" if urn else ""
