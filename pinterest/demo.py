"""`python -m pinterest demo <batch>`: the live walk-through recorded for Pinterest's Standard access review.

It runs the robot's real login and real API calls, one step at a time, with plain-English headings so a reviewer
can follow the screen recording:

1. Log in with Pinterest (OAuth 2): the browser opens Pinterest's own consent page, the owner presses Give access,
   Pinterest sends the browser back to http://localhost:8085/ and the one-time code is swapped for a token.
2. Read the connected account (GET /user_account).
3. Find or make the board (GET /boards, POST /boards).
4. Make a Pin from one of our own reels (POST /pins) and read it back (GET /pins/{id}).
5. Open the new Pin on pinterest.com.

With Trial access every call goes to the Sandbox (https://api-sandbox.pinterest.com/v5), where Pins are only
visible to the account that made them and video Pins are not supported, so the demo Pin is the reel's cover image.
Tokens are kept in memory only: never printed, never written to a file.
"""
import base64
import secrets as pysecrets
import subprocess
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from . import api, auth
from .api import PinterestAccount, PinterestError, scrub

SANDBOX = "https://api-sandbox.pinterest.com/v5"
PAUSE = 1.2

DONE_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Humiwell Pin Publisher</title>
<style>body{font-family:Segoe UI,Arial,sans-serif;background:#f6f1e7;color:#24382c;display:flex;align-items:center;
justify-content:center;height:100vh;margin:0}.c{background:#fff;border-radius:18px;padding:48px 56px;max-width:560px;
box-shadow:0 8px 30px rgba(0,0,0,.08)}h1{margin:0 0 12px;font-size:30px}p{font-size:19px;line-height:1.5;margin:0}
</style></head><body><div class="c"><h1>Connected to Pinterest</h1><p>Humiwell Pin Publisher received the login
from Pinterest. You can close this tab and go back to the terminal.</p></div></body></html>"""


def say(text=""):
    print(text, flush=True)


def step(n, title, why):
    say()
    say("=" * 60)
    say(f" STEP {n}: {title}")
    say(f" {why}")
    say("=" * 60)
    time.sleep(PAUSE)


class _Back(BaseHTTPRequestHandler):
    got = None

    def do_GET(self):  # noqa: N802
        q = parse_qs(urlparse(self.path).query)
        if "code" in q or "error" in q:
            type(self).got = {k: v[0] for k, v in q.items()}
            # Send the browser on to a clean address so the one-time code does not stay in the address bar.
            self.send_response(303)
            self.send_header("Location", "/connected")
            self.end_headers()
            return
        body = DONE_PAGE.encode() if self.path.startswith("/connected") else b"Waiting for Pinterest..."
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def wait_for_login(port, timeout=300):
    _Back.got = None
    server = HTTPServer(("127.0.0.1", port), _Back)
    server.timeout = 2
    end = time.time() + timeout
    try:
        while _Back.got is None and time.time() < end:
            server.handle_request()
        # serve the /connected page the browser is sent on to
        for _ in range(3):
            server.handle_request()
    finally:
        server.server_close()
    return _Back.got


def cover_image(video_url):
    """The reel's frame at 1 s, as base64 JPEG (our own reel, hosted on our GitHub release)."""
    from shorts.media import ffmpeg_bin
    tmp = Path(tempfile.mkdtemp())
    video = tmp / "reel.mp4"
    with requests.get(video_url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(video, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    out = tmp / "cover.jpg"
    subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-ss", "1", "-i",
                    str(video), "-frames:v", "1", "-q:v", "2", str(out)], check=True)
    return base64.b64encode(out.read_bytes()).decode()


def demo(cfg, s, manifests, key, log=print):
    from .__main__ import _one
    from .robot import Robot

    app_id, app_secret = auth.env(auth.APP_ID), auth.env(auth.APP_SECRET)
    if not app_id or not app_secret:
        say("Set PINTEREST_APP_ID and PINTEREST_APP_SECRET first.")
        return 1
    got = _one(cfg, s, manifests, key, log)
    if not got:
        return 1
    d, ig = got
    hide = (app_secret,)

    say("Humiwell Pin Publisher: how our robot connects to Pinterest and makes a Pin")
    say(f"App ID {app_id}. Access level: Trial, so every call below goes to the Pinterest API Sandbox:")
    say(f"  {SANDBOX}")
    say("Tokens are kept in memory only. They are never printed and never written to a file.")
    time.sleep(PAUSE * 2)

    # 1. OAuth
    step(1, "Log in with Pinterest (OAuth 2)",
         "Pinterest's own consent page opens in the browser. The Humiwell account owner presses Give access.")
    redirect = s["redirect_url"]
    state_word = pysecrets.token_urlsafe(16)
    link = api.login_url(app_id, redirect, s.get("scopes") or "", state_word)
    say(f"Scopes asked for: {s.get('scopes')}")
    say(f"Redirect URI: {redirect}")
    say("Opening Pinterest's consent page ...")
    webbrowser.open(link)
    back = wait_for_login(urlparse(redirect).port or 80) or {}
    if back.get("error") or not back.get("code"):
        say(f"No login came back ({back.get('error') or 'timed out'}). Nothing changed.")
        return 1
    if back.get("state") != state_word:
        say("The login answer did not match this login (state check). Stopping.")
        return 1
    say("Pinterest sent the browser back to localhost with a one-time code (state check passed).")
    try:
        answer = api.exchange_code(back["code"], app_id, app_secret, redirect, SANDBOX)
    except PinterestError as e:
        say(f"Token exchange failed: {scrub(e, hide + (back['code'],))}")
        return 1
    token = answer["access_token"]
    hide = hide + (token, answer.get("refresh_token") or "")
    say("POST /v5/oauth/token  ->  access token received (not shown).")
    say(f"Scopes granted: {answer.get('scope')}")
    acct = PinterestAccount(token, SANDBOX)

    try:
        # 2. account
        step(2, "Read the connected account", "GET /v5/user_account")
        me = acct.user_account()
        say(f"Connected as @{me.get('username')} ({me.get('account_type')} account)")

        # 3. board
        name = (s.get("board_name") or "Healthy habits") + " (Sandbox)"   # the live board keeps the plain name
        step(3, f"Find or make the board '{name}'", "GET /v5/boards, then POST /v5/boards if it is missing")
        board = acct.find_board(name)
        if board:
            say(f"Board found: {board.get('name')} (id {board.get('id')})")
        else:
            board = acct.create_board(name, "Easy food-first wellbeing ideas from Humiwell.")
            say(f"Board made: {board.get('name')} (id {board.get('id')})")

        # 4. the Pin
        from reels.common import now_utc
        robot = Robot(cfg, dict(s, dry_run=True), acct, manifests, ig, {"issues": {}}, now_utc(),
                      log=lambda *_: None)
        pin = robot.build(d)
        step(4, "Make a Pin from one of our own reels", "POST /v5/pins, then GET /v5/pins/{id} to check it")
        say(f"Reel: {d.key} ({d.lane}), version {d.variant}")
        say(f"Title: {pin['title']}")
        say(f"Link:  {pin['link']}")
        say("Description:")
        say("  " + pin["description"])
        say("Image: the reel's cover frame (the Sandbox cannot make video Pins; with Standard access the robot "
            "uploads the reel itself through POST /v5/media).")
        image = cover_image(pin["url"])
        body = {"board_id": str(board["id"]), "title": pin["title"][:api.MAX_TITLE],
                "description": pin["description"][:api.MAX_DESCRIPTION], "link": pin["link"][:api.MAX_LINK],
                "alt_text": pin["alt_text"][:api.MAX_ALT],
                "media_source": {"source_type": "image_base64", "content_type": "image/jpeg", "data": image}}
        made = acct._call("POST", "/pins", json=body)
        pin_id = str(made.get("id"))
        say(f"Pin made: id {pin_id}")
        check = acct._call("GET", f"/pins/{pin_id}")
        say(f"Checked on Pinterest: '{check.get('title')}' on board {check.get('board_id')}")

        # 5. show it
        url = api.pin_link(pin_id)
        step(5, "See the Pin on Pinterest", url)
        webbrowser.open(url)
        time.sleep(PAUSE * 6)

        # 6. how the real robot runs and keeps the login safe
        step(6, "How the daily robot uses this",
             "Same calls, run on GitHub Actions for Humiwell's own account only. No other users.")
        say("Every reel is approved by the Humiwell owner in our content calendar before the robot may pin it.")
        say("The live login (from this same OAuth flow) is stored only as encrypted GitHub Actions secrets.")
        say("We never ask for a Pinterest password or cookies, and we keep no Pinterest data.")
        say("Secret names only (values can never be read back, not even by us):")
        r = subprocess.run(["gh", "secret", "list", "--repo", "humiwell/humiwell-reels"], capture_output=True,
                           text=True)
        for line in r.stdout.splitlines():
            if line.startswith("PINTEREST_"):
                say("  " + line.split()[0])
        webbrowser.open("https://github.com/humiwell/humiwell-reels/actions/workflows/pinterest.yml")
        say("Done.")
        return 0
    except PinterestError as e:
        say(f"PROBLEM: {scrub(e, hide)}")
        return 1
