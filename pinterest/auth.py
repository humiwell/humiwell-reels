"""The Pinterest login for the Humiwell business account: keeps the tokens safe and renews them by itself.

Where things live (this repo is PUBLIC, so no token is ever written to a file or a log):
- PINTEREST_APP_ID, PINTEREST_APP_SECRET: the Pinterest developer app (secrets, pasted in by hand once).
- PINTEREST_ACCESS_TOKEN: the access token (30 days).
- PINTEREST_REFRESH_TOKEN: the refresh token (60 days, "continuous"). Pinterest gives a NEW refresh token every
  time it is used, so the robot must save the new one straight away. It does that with GH_SECRETS_TOKEN (the same
  helper the Instagram and LinkedIn robots use to save renewed tokens: `gh secret set`). Without GH_SECRETS_TOKEN
  the robot never renews (a renewal it cannot save would lose the login), it opens an issue instead.
- state/pinterest.json "token": only dates (expires_at, refresh_expires_at) and which api_base they belong to.

The first login is done once on the owner's computer: `python -m pinterest auth` (see docs/PINTEREST.md).
"""
import getpass
import os
import secrets as pysecrets
import subprocess
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import requests

from reels.common import REPO, open_issue, set_repo_secret

from . import api

APP_ID = "PINTEREST_APP_ID"
APP_SECRET = "PINTEREST_APP_SECRET"
TOKEN = "PINTEREST_ACCESS_TOKEN"
REFRESH = "PINTEREST_REFRESH_TOKEN"
LOGIN_TITLE = "Log in to Pinterest for the Humiwell account"


def env(name):
    return (os.environ.get(name) or "").replace("﻿", "").strip()


def secrets():
    """Every secret value, so errors can be scrubbed of them."""
    return tuple(v for v in (env(TOKEN), env(REFRESH), env(APP_SECRET)) if v)


def can_save():
    return bool(env("GH_SECRETS_TOKEN"))


def how_to_login(s):
    return ("On your own computer, in the humiwell-reels folder, run:\n\n"
            "```\npython -m pinterest auth\n```\n\n"
            "It opens Pinterest. Log in as the **Humiwell business account** and press **Give access**. The "
            "command saves the new login as GitHub secrets (it never shows them). "
            f"The developer app must have this redirect URI: `{s['redirect_url']}`. See docs/PINTEREST.md.")


def not_connected(s):
    """Why the robot cannot reach Pinterest yet (plain English), or None when everything is there."""
    missing = [f"the {n} secret" for n in (APP_ID, APP_SECRET) if not env(n)]
    if not env(TOKEN) and not env(REFRESH):
        missing.append(f"a login ({TOKEN} or {REFRESH})")
    return ", ".join(missing) if missing else None


def _issue_daily(state, now, title, body):
    last = state["issues"].get(title)
    if last and now - datetime.fromisoformat(last) < timedelta(hours=20):
        return
    open_issue(title, body, labels=("robot", "pinterest"))
    state["issues"][title] = now.isoformat()


def _token_dates(state, s):
    """The saved dates, but only when they belong to this api_base (sandbox and live logins are different)."""
    tok = state.setdefault("token", {})
    if tok and tok.get("api_base") != s["api_base"]:
        tok.clear()
    return tok


def check(s, state, now, http=requests, log=print, set_secret=set_repo_secret, saver_ok=can_save):
    """The access token if it can be used right now, else None (and a login issue when that helps)."""
    why = not_connected(s)
    if why:
        log(f"Pinterest not connected yet (missing: {why}). Nothing posted.")
        if env(APP_ID) and env(APP_SECRET):
            _issue_daily(state, now, LOGIN_TITLE, "The Pinterest robot has no login for the Humiwell account yet."
                         "\n\n" + how_to_login(s))
        return None
    tok = _token_dates(state, s)
    access, refresh_tok = env(TOKEN), env(REFRESH)
    warn = int(s.get("warn_days_before_expiry", 7))
    days_left = None
    if access and tok.get("expires_at"):
        days_left = (datetime.fromisoformat(tok["expires_at"]) - now).total_seconds() / 86400
    if refresh_tok and (not access or days_left is None or days_left <= warn):
        if saver_ok():
            new = renew(s, state, now, http, log, set_secret)
            if new:
                return new
        else:
            log("The Pinterest login should be renewed, but GH_SECRETS_TOKEN is missing, so the new login could not "
                "be saved. Not renewing (that would lose the login).")
            _issue_daily(state, now, "Pinterest robot needs GH_SECRETS_TOKEN",
                         "Pinterest gives a new refresh token every time the login is renewed, and the robot must "
                         "save it as a GitHub secret straight away. Add the GH_SECRETS_TOKEN secret (the same one "
                         "the LinkedIn robot uses) so it can.")
    if not access:
        log("No Pinterest access token, and it could not be renewed.")
        _issue_daily(state, now, LOGIN_TITLE, "The Pinterest robot has no working login.\n\n" + how_to_login(s))
        return None
    if days_left is None:
        log("Pinterest did not say when this login ends; trying it anyway.")
        return access
    if days_left <= 0:
        log("The Pinterest login has run out.")
        _issue_daily(state, now, "Pinterest login has run out",
                     "Nothing can be pinned until you log in again.\n\n" + how_to_login(s))
        return None
    ends = tok["expires_at"][:10]
    log(f"Pinterest login ({settings_where(s)}): {days_left:.0f} days left (ends {ends}).")
    if days_left <= warn:
        _issue_daily(state, now, f"Pinterest login runs out on {ends}",
                     f"About {days_left:.0f} days left and the robot could not renew it by itself.\n\n"
                     + how_to_login(s))
    return access


def settings_where(s):
    from .settings import where
    return where(s).lower()


def save_login(answer, state, now, s, set_secret=set_repo_secret):
    """Saves a new login: refresh token first (it is the one that cannot be got back), then the access token.
    Only the dates go in state. Returns True when both were saved."""
    ok = True
    try:
        if answer.get("refresh_token"):
            ok = bool(set_secret(REFRESH, answer["refresh_token"])) and ok
        ok = bool(set_secret(TOKEN, answer["access_token"])) and ok
    except Exception:  # noqa: BLE001 - gh failed; never show its output (it could echo a value)
        ok = False
    tok = {"api_base": s["api_base"], "saved_at": now.isoformat(),
           "expires_at": (now + timedelta(seconds=int(answer.get("expires_in") or 2592000))).isoformat(),
           "scope": answer.get("scope", "")}
    if answer.get("refresh_token_expires_at"):
        tok["refresh_expires_at"] = datetime.fromtimestamp(int(answer["refresh_token_expires_at"]),
                                                           timezone.utc).isoformat()
    elif answer.get("refresh_token_expires_in"):
        tok["refresh_expires_at"] = (now + timedelta(seconds=int(answer["refresh_token_expires_in"]))).isoformat()
    if ok:
        state["token"] = tok
    return ok


def renew(s, state, now, http=requests, log=print, set_secret=set_repo_secret):
    """A new access token (and a new refresh token) from the refresh token. Returns the access token, or None."""
    try:
        answer = api.refresh(env(REFRESH), env(APP_ID), env(APP_SECRET), s["api_base"], http)
    except api.PinterestError as e:
        log(f"Could not renew the Pinterest login by itself: {api.scrub(e, secrets())}")
        if e.status in (400, 401):
            _issue_daily(state, now, "Pinterest login is not valid",
                         "Pinterest refused to renew the login (the refresh token was cancelled or has run out). "
                         "Nothing is pinned until you log in again.\n\n" + how_to_login(s))
        return None
    if save_login(answer, state, now, s, set_secret):
        log(f"Pinterest login renewed until {state['token']['expires_at'][:10]}.")
    else:
        log("Renewed the Pinterest login but could not save it as a GitHub secret. Using it for this run only.")
        _issue_daily(state, now, "Pinterest login could not be saved",
                     "The robot renewed the Pinterest login but could not save the new tokens as GitHub secrets "
                     "(GH_SECRETS_TOKEN missing or not allowed). Pinterest replaces the refresh token on every "
                     "renewal, so please log in again now.\n\n" + how_to_login(s))
    return answer["access_token"]


# ---- the owner's login on their own computer ----------------------------------------------
def set_secret_local(name, value, run=subprocess.run):
    """Saves a GitHub secret from the owner's computer: with GH_SECRETS_TOKEN if it is set, else with the
    GitHub CLI's own login (`gh auth login`). The value goes in on stdin and is never printed."""
    if env("GH_SECRETS_TOKEN"):
        return set_repo_secret(name, value)
    r = run(["gh", "secret", "set", name, "--repo", REPO], input=value.encode(), capture_output=True)
    return r.returncode == 0


class _Catcher(BaseHTTPRequestHandler):
    got = None

    def do_GET(self):  # noqa: N802 - http.server's name
        q = parse_qs(urlparse(self.path).query)
        if "code" in q or "error" in q:
            type(self).got = {k: v[0] for k, v in q.items()}
            msg = b"Pinterest login received. You can close this tab and go back to the terminal."
        else:
            msg = b"Waiting for Pinterest..."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(msg)

    def log_message(self, *args):     # keep the code out of the terminal
        pass


def catch_code(redirect_url, timeout=300):
    """Runs a tiny web page on localhost for one login. Returns the query (code, state) or None."""
    u = urlparse(redirect_url)
    _Catcher.got = None
    server = HTTPServer(("127.0.0.1", u.port or 80), _Catcher)
    server.timeout = 5
    end = datetime.now() + timedelta(seconds=timeout)
    try:
        while _Catcher.got is None and datetime.now() < end:
            server.handle_request()
    finally:
        server.server_close()
    return _Catcher.got


def code_from(text):
    """The code from a pasted address (…?code=…&state=…) or a bare code."""
    text = str(text or "").strip()
    if "code=" in text:
        q = parse_qs(urlparse(text).query or text.split("?", 1)[-1])
        return (q.get("code") or [None])[0], (q.get("state") or [None])[0]
    return (text or None), None


def is_local(redirect_url):
    u = urlparse(redirect_url)
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")


def local_login(s, code=None, http=requests, log=print, set_secret=set_secret_local, catcher=catch_code,
                ask=input, ask_secret=getpass.getpass, open_browser=webbrowser.open, now=None):
    """`python -m pinterest auth`: the owner logs in once; the tokens are saved as GitHub secrets, never shown."""
    now = now or datetime.now(timezone.utc)
    typed = {}
    app_id = env(APP_ID) or ask("Pinterest app id (from developers.pinterest.com, My apps): ").strip()
    app_secret = env(APP_SECRET)
    if not app_secret:
        app_secret = ask_secret("Pinterest app secret (hidden while you type): ").strip()
        typed[APP_SECRET] = app_secret
    if not env(APP_ID):
        typed[APP_ID] = app_id
    if not app_id or not app_secret:
        log("No app id or app secret. Nothing changed.")
        return 1
    state_word = None
    if not code:
        state_word = pysecrets.token_urlsafe(16)
        link = api.login_url(app_id, s["redirect_url"], s.get("scopes") or "", state_word)
        log(f"Logging in to Pinterest {settings_where(s)} ({s['api_base']}).")
        log("Open this link, log in as the Humiwell business account and press Give access:\n")
        log(link + "\n")
        try:
            open_browser(link)
        except Exception:  # noqa: BLE001 - no browser is fine, the link is printed
            pass
        if is_local(s["redirect_url"]):
            log(f"Waiting up to 5 minutes for Pinterest to send you back to {s['redirect_url']} ...")
            got = catcher(s["redirect_url"]) or {}
            if got.get("error"):
                log(f"Pinterest said: {got.get('error')}. Nothing changed.")
                return 1
            code, back = got.get("code"), got.get("state")
        else:
            code, back = code_from(ask("Paste the whole address of the page Pinterest sent you to: "))
        if not code:
            log("No login code came back. Nothing changed.")
            return 1
        if back is not None and back != state_word:
            log("The login answer did not match this login (state check). Nothing changed. Try again.")
            return 1
    else:
        code, _ = code_from(code)
    try:
        answer = api.exchange_code(code, app_id, app_secret, s["redirect_url"], s["api_base"], http)
    except api.PinterestError as e:
        log(f"Login did not work: {api.scrub(e, (code, app_secret))} (codes work once and only for a short time).")
        return 1
    scope = str(answer.get("scope") or "")
    if scope and "pins:write" not in scope:
        log("Pinterest did not give permission to make Pins (pins:write). Check the scopes and press Give access.")
        return 1
    state = {"token": {}}
    saved = save_login(answer, state, now, s, set_secret)
    for name, value in typed.items():
        saved = bool(set_secret(name, value)) and saved
    if not saved:
        log("Logged in, but the tokens could NOT be saved as GitHub secrets. Run `gh auth login` (or set "
            "GH_SECRETS_TOKEN) and try again. Nothing was printed.")
        return 1
    ends = state["token"]["expires_at"][:10]
    log(f"Logged in. Saved {REFRESH} and {TOKEN} as GitHub secrets on {REPO} (not shown). "
        f"The access token lasts until {ends}; the robot renews it by itself after that.")
    if not answer.get("refresh_token"):
        log("Pinterest gave no refresh token, so you will need to run this again before that date.")
    return 0
