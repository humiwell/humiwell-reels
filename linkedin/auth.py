"""The LinkedIn login for the Humiwell Company Page: keeps the token safe, reminds you before it runs out,
renews it with a refresh token when LinkedIn gives one, and finishes a new login from a GitHub issue.

Where things live (this repo is PUBLIC, so no token is ever written to a file or a log):
- LINKEDIN_PAGE_CLIENT_ID, LINKEDIN_PAGE_CLIENT_SECRET: the LinkedIn app (secrets, pasted in by hand once).
- LINKEDIN_PAGE_TOKEN: the access token (about 60 days). Saved as a secret by the login workflow, using
  GH_SECRETS_TOKEN (the same helper the Instagram robot uses to renew IG_ACCESS_TOKEN).
- LINKEDIN_PAGE_REFRESH_TOKEN: only if LinkedIn gives this app refresh tokens. Then the robot renews by itself.
- state/linkedin.json "token": only dates (expires_at, checked_at), never the token.
"""
import os
import re
from datetime import datetime, timedelta, timezone

import requests

from reels.common import open_issue, set_repo_secret

from . import api
from .issues import close_issues, finish_issue

CLIENT_ID = "LINKEDIN_PAGE_CLIENT_ID"
CLIENT_SECRET = "LINKEDIN_PAGE_CLIENT_SECRET"
TOKEN = "LINKEDIN_PAGE_TOKEN"
REFRESH = "LINKEDIN_PAGE_REFRESH_TOKEN"
LOGIN_TITLE = "Log in to LinkedIn for the Humiwell Page"
LOGIN_TITLES = (LOGIN_TITLE, "LinkedIn Page login")


def env(name):
    return (os.environ.get(name) or "").replace("﻿", "").strip()


def secrets():
    """Every secret value, so errors can be scrubbed of them."""
    return tuple(v for v in (env(TOKEN), env(REFRESH), env(CLIENT_SECRET)) if v)


def login_link(s):
    return api.login_url(env(CLIENT_ID), s["redirect_url"], s.get("scopes") or "")


def how_to_login(s):
    return (f"**[Click here to log in to LinkedIn]({login_link(s)})**\n\n"
            "1. Click the link above. Log in as a person who is an **admin of the Humiwell LinkedIn Page**, "
            "and press **Allow**.\n"
            "2. You land on a page that sends you back to GitHub with a new issue already filled in "
            "(title: LinkedIn Page login code).\n"
            "3. Press the green **Create** button. Do not change the text.\n\n"
            "About a minute later the robot answers on that new issue and closes this one. "
            "You must be signed in to GitHub as the owner of this repo. See docs/LINKEDIN.md.")


def not_connected(s):
    """Why the robot cannot reach the Page yet (plain English), or None when everything is there."""
    missing = []
    if not str(s.get("org_id") or "").strip():
        missing.append("org_id in config.yml (linkedin: org_id)")
    for n in (CLIENT_ID, CLIENT_SECRET, TOKEN):
        if not env(n):
            missing.append(f"the {n} secret")
    return ", ".join(missing) if missing else None


def _issue_daily(state, now, title, body, log):
    """Opens a login issue at most once a day (it is skipped while one with that title is open)."""
    last = state["issues"].get(title)
    if last and now - datetime.fromisoformat(last) < timedelta(hours=20):
        return
    open_issue(title, body, labels=("robot", "linkedin"))
    state["issues"][title] = now.isoformat()


def check(s, state, now, http=requests, log=print, set_secret=set_repo_secret):
    """The access token if it can be used right now, else None (and a login issue when that helps)."""
    why = not_connected(s)
    if why:
        log(f"LinkedIn not connected yet (missing: {why}). Nothing posted.")
        if env(CLIENT_ID) and env(CLIENT_SECRET) and not env(TOKEN):
            _issue_daily(state, now, LOGIN_TITLE, "The LinkedIn robot has no login for the Humiwell Page yet."
                         "\n\n" + how_to_login(s), log)
        return None
    tok = state.setdefault("token", {})
    token = env(TOKEN)
    last = tok.get("checked_at")
    if not last or not tok.get("expires_at") or now - datetime.fromisoformat(last) >= timedelta(hours=20):
        try:
            info = api.introspect(token, env(CLIENT_ID), env(CLIENT_SECRET), http)
        except api.LinkedInError as e:
            log(f"Login check failed, trying again next run: {api.scrub(e, secrets())}")
            info = None
        if info is not None:
            tok["checked_at"] = now.isoformat()
            if not info.get("active", False) and not env(REFRESH):
                log("LinkedIn says the Page login is not valid any more.")
                _issue_daily(state, now, "LinkedIn Page login is not valid",
                             "LinkedIn cancelled the login (this can happen after a password change, or if the "
                             "person who logged in is no longer a Page admin). Nothing is posted until you log in "
                             "again.\n\n" + how_to_login(s), log)
                return None
            if info.get("expires_at"):
                tok["expires_at"] = datetime.fromtimestamp(int(info["expires_at"]), timezone.utc).isoformat()
            if info.get("scope"):
                tok["scope"] = info["scope"]
    if not tok.get("expires_at"):
        log("LinkedIn did not say when the login ends; trying anyway.")
        return token
    expires = datetime.fromisoformat(tok["expires_at"])
    days_left = (expires - now).total_seconds() / 86400
    warn = int(s.get("warn_days_before_expiry", 10))
    if days_left <= warn and env(REFRESH):
        new = renew(s, state, now, http, log, set_secret)
        if new:
            return new
    if days_left <= 0:
        log("The LinkedIn Page login has run out.")
        _issue_daily(state, now, "LinkedIn Page login has run out",
                     "Nothing can be posted to the Humiwell Page until you log in again.\n\n" + how_to_login(s), log)
        return None
    log(f"LinkedIn Page login: {days_left:.0f} days left (ends {expires.date().isoformat()}).")
    if days_left <= warn:
        _issue_daily(state, now, f"LinkedIn Page login runs out on {expires.date().isoformat()}",
                     f"About {days_left:.0f} days left. Log in again before that date, or posting to the Humiwell "
                     "Page stops.\n\n" + how_to_login(s), log)
    return token


def save_login(answer, state, now, set_secret=set_repo_secret):
    """Saves a new login: tokens as GitHub secrets, only the dates in state. False if the secrets could not be saved."""
    if not set_secret(TOKEN, answer["access_token"]):
        return False
    if answer.get("refresh_token"):
        set_secret(REFRESH, answer["refresh_token"])
    tok = {"saved_at": now.isoformat(), "checked_at": now.isoformat(),
           "expires_at": (now + timedelta(seconds=int(answer.get("expires_in", 5184000)))).isoformat(),
           "scope": answer.get("scope", "")}
    if answer.get("refresh_token_expires_in"):
        tok["refresh_expires_at"] = (now + timedelta(seconds=int(answer["refresh_token_expires_in"]))).isoformat()
    state["token"] = tok
    return True


def renew(s, state, now, http=requests, log=print, set_secret=set_repo_secret):
    """A new access token from the refresh token. Returns it, or None."""
    try:
        answer = api.refresh(env(REFRESH), env(CLIENT_ID), env(CLIENT_SECRET), http)
    except api.LinkedInError as e:
        log(f"Could not renew the LinkedIn login by itself: {api.scrub(e, secrets())}")
        return None
    if not save_login(answer, state, now, set_secret):
        log("Renewed the LinkedIn login but could not save it (GH_SECRETS_TOKEN missing?). Using it for this run.")
    else:
        log(f"LinkedIn Page login renewed until {state['token']['expires_at'][:10]}.")
        close_issues(LOGIN_TITLES, "Done: the robot renewed the login by itself.")
    return answer["access_token"]


def parse_code(issue_body):
    m = re.search(r"code[:=]\s*([A-Za-z0-9_\-]+)", issue_body or "")
    return m.group(1) if m else None


def login(s, state, issue_body, issue_number, now, http=requests, log=print, set_secret=set_repo_secret,
          finish=finish_issue, close=close_issues):
    """Runs when the owner creates the 'LinkedIn Page login code' issue. Swaps the code for a token."""
    def fail(reason):
        log(f"Login failed: {reason}")
        finish(issue_number, f"Login did not work: {reason}\n\nNothing was changed. "
                             f"[Click here to try again]({login_link(s)}).", new_body="(login code removed)")
        return 1

    missing = [n for n in (CLIENT_ID, CLIENT_SECRET, "GH_SECRETS_TOKEN") if not env(n)]
    if missing:
        return fail(f"these secrets are missing: {', '.join(missing)}. See docs/LINKEDIN.md.")
    code = parse_code(issue_body)
    if not code:
        return fail("there was no login code in the issue.")
    try:
        answer = api.exchange_code(code, env(CLIENT_ID), env(CLIENT_SECRET), s["redirect_url"], http)
    except api.LinkedInError as e:
        return fail(f"{api.scrub(e.message, (code,) + secrets())} (codes work once and only for 30 minutes)")
    scope = answer.get("scope") or ""
    if scope and "w_organization_social" not in scope:
        return fail("LinkedIn did not give permission to post as the Page. Check the Community Management API "
                    "product is added to the LinkedIn app and that you pressed Allow (docs/LINKEDIN.md).")
    if not save_login(answer, state, now, set_secret):
        return fail("the new login could not be saved as a GitHub secret (GH_SECRETS_TOKEN missing or not allowed).")
    until = state["token"]["expires_at"][:10]
    log(f"Logged in. Valid until {until}.")
    renew_note = ("LinkedIn also gave a refresh token, so the robot renews the login by itself."
                  if answer.get("refresh_token") else
                  f"The robot opens a reminder issue {s.get('warn_days_before_expiry', 10)} days before.")
    finish(issue_number, f"Logged in. The LinkedIn Page login is valid until **{until}**. {renew_note}",
           new_body="(login code removed)")
    close(LOGIN_TITLES, "Done: a new login was saved.")
    for t in list(state.get("issues", {})):
        if t.startswith(LOGIN_TITLES):
            state["issues"].pop(t, None)
    return 0
