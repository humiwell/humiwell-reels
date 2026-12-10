"""Connects the robot to the Humiwell Facebook Page (run once on the laptop). Never prints a token.

1. developers.facebook.com/tools/explorer : Meta App "Humiwell Publisher", "Get User Access Token", tick
   pages_show_list, pages_read_engagement, pages_manage_posts, Generate Access Token, allow it for the Humiwell Page.
2. Copy the token, then in PowerShell:
       Get-Clipboard | python C:\\Users\\h\\humiwell-reels\\tools\\connect_facebook.py

It swaps the short-lived token for a never-expiring Page token (using APP_SECRET from humiwell-dm/.dev.vars),
checks it can post to the Page, and saves it as the FB_PAGE_TOKEN secret on GitHub. The DM bot's token is untouched.
"""
import re
import subprocess
import sys
from pathlib import Path

import requests

APP_ID = "1123564243647376"
PAGE_ID = "1236642302860040"
REPO = "humiwell/humiwell-reels"
V = "https://graph.facebook.com/v27.0"
NEEDED = {"pages_manage_posts", "pages_read_engagement", "pages_show_list"}
DM_VARS = Path.home() / "humiwell-dm" / ".dev.vars"


def app_secret():
    if DM_VARS.exists():
        for line in DM_VARS.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*APP_SECRET\s*=\s*\"?([^\"\s]+)", line)
            if m:
                return m.group(1)
    raise SystemExit(f"APP_SECRET not found in {DM_VARS}.")


def get(path, secrets, **params):
    r = requests.get(f"{V}/{path}", params=params, timeout=60)
    body = r.json() if r.content else {}
    if not r.ok or "error" in body:
        msg = str((body.get("error") or {}).get("message") or r.text[:200])
        for s in secrets:
            msg = msg.replace(s, "***") if s else msg
        raise SystemExit(f"Facebook said: {msg}")
    return body


def main():
    short = sys.stdin.read().lstrip("\ufeff").strip()
    if not short or " " in short:
        raise SystemExit("No token on the clipboard. Copy the token from Graph API Explorer first.")
    secret = app_secret()
    hide = [short, secret]
    long_user = get("oauth/access_token", hide, grant_type="fb_exchange_token", client_id=APP_ID,
                    client_secret=secret, fb_exchange_token=short)["access_token"]
    hide.append(long_user)
    pages = get("me/accounts", hide, access_token=long_user, fields="id,name,access_token,tasks")["data"]
    page = next((p for p in pages if p["id"] == PAGE_ID), None)
    if not page:
        raise SystemExit("The Humiwell Page was not in the list. In the Explorer pop-up, allow the Humiwell Page.")
    token = page["access_token"]
    hide.append(token)
    info = get("debug_token", hide, input_token=token, access_token=token)["data"]
    missing = NEEDED - set(info.get("scopes") or [])
    if missing:
        raise SystemExit(f"The token is missing {', '.join(sorted(missing))}. Tick them in the Explorer and try again.")
    if "CREATE_CONTENT" not in (page.get("tasks") or []):
        raise SystemExit("Your Facebook account can't create content on the Page (needs Page admin or editor).")
    expires = info.get("expires_at", 0)
    r = subprocess.run(["gh", "secret", "set", "FB_PAGE_TOKEN", "--repo", REPO], input=token, text=True,
                       capture_output=True)
    if r.returncode != 0:
        raise SystemExit("Could not save the GitHub secret (is gh signed in?).")
    print(f"Done: FB_PAGE_TOKEN saved for the '{page['name']}' Page "
          f"({'never expires' if not expires else 'expires ' + str(expires)}). The robot can post podcasts to Facebook.")


if __name__ == "__main__":
    main()
