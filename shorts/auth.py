"""One-time YouTube sign-in on the laptop:  python -m shorts auth <path to the Desktop client JSON>

1. Opens Google's sign-in page in the browser. Pick the Humiwell channel.
2. Google sends a one-time code back to this program on 127.0.0.1 (your own computer only).
3. The code is swapped for a refresh token.
4. YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN go straight into the GitHub secrets with `gh secret set`
   (through stdin). They are never printed and never written to a file.
"""
import base64
import hashlib
import json
import secrets
import subprocess
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from .youtube import SCOPES, TOKEN_URL, YouTube

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REPO = "humiwell/humiwell-reels"


def read_client(path):
    """client_id and client_secret from the JSON downloaded from Google Cloud (Desktop app)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    block = data.get("installed") or data.get("web") or {}
    if not block.get("client_id") or not block.get("client_secret"):
        raise ValueError("this file has no client_id / client_secret. Download the JSON of a Desktop app client.")
    if "installed" not in data:
        print("Note: this looks like a Web client. A Desktop app client is the one to use.")
    return block["client_id"], block["client_secret"]


def pkce_pair():
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def auth_url(client_id, redirect_uri, state, challenge):
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "include_granted_scopes": "true", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})


class _Catcher(BaseHTTPRequestHandler):
    result = None

    def do_GET(self):  # noqa: N802 - name set by http.server
        q = parse_qs(urlparse(self.path).query)
        if "code" not in q and "error" not in q:
            self.send_response(404)
            self.end_headers()
            return
        type(self).result = {k: v[0] for k, v in q.items()}
        ok = "code" in q
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        msg = ("Signed in. You can close this tab and go back to the terminal." if ok
               else "Sign-in was cancelled or refused. Go back to the terminal.")
        self.wfile.write(f"<html><body style='font-family:sans-serif'><h2>{msg}</h2></body></html>".encode())

    def log_message(self, *args):
        pass


def wait_for_code(server, timeout=300):
    """Serves requests on the local server until Google redirects back with ?code=... (or ?error=...)."""
    _Catcher.result = None
    server.timeout = 1
    waited = 0
    while _Catcher.result is None and waited < timeout:
        server.handle_request()
        waited += 1
    return _Catcher.result


def exchange(client_id, client_secret, code, verifier, redirect_uri, session=requests):
    r = session.post(TOKEN_URL, timeout=30, data={
        "client_id": client_id, "client_secret": client_secret, "code": code, "code_verifier": verifier,
        "grant_type": "authorization_code", "redirect_uri": redirect_uri})
    if r.status_code != 200:
        raise RuntimeError(f"Google refused the code: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


def gh_set_secret(name, value, repo=REPO, run=subprocess.run):
    """Saves one secret with the GitHub CLI. The value goes through stdin only, never the command line."""
    r = run(["gh", "secret", "set", name, "--repo", repo], input=value.encode("utf-8"), capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"gh secret set {name} failed: {(r.stderr or b'').decode(errors='replace')[:200]}")


def main(client_json, repo=REPO, open_browser=webbrowser.open, set_secret=gh_set_secret, log=print):
    client_id, client_secret = read_client(client_json)
    server = HTTPServer(("127.0.0.1", 0), _Catcher)
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    url = auth_url(client_id, redirect_uri, state, challenge)
    log("Opening Google sign-in in your browser. Pick the Google account that owns the Humiwell channel,")
    log("then pick the Humiwell channel. If Google says 'Google hasn't verified this app', click Advanced,")
    log("then 'Go to Humiwell Shorts robot (unsafe)'. That is our own app, so it is fine.")
    log(f"\nIf the browser does not open, copy this link into it:\n{url}\n")
    threading.Thread(target=open_browser, args=(url,), daemon=True).start()
    try:
        got = wait_for_code(server)
    finally:
        server.server_close()
    if not got:
        log("No answer from Google within 5 minutes. Run the command again.")
        return 1
    if got.get("error") or got.get("state") != state:
        log(f"Sign-in did not work: {got.get('error') or 'the answer did not match this sign-in'}. Run it again.")
        return 1
    tokens = exchange(client_id, client_secret, got["code"], verifier, redirect_uri)
    refresh = tokens.get("refresh_token")
    if not refresh:
        log("Google did not give a refresh token. Remove the app's access at myaccount.google.com/permissions "
            "and run this again.")
        return 1
    granted = set((tokens.get("scope") or "").split())
    missing = [s for s in SCOPES if s not in granted]
    if granted and missing:
        log(f"Some permissions were not ticked: {', '.join(missing)}. Run it again and tick every box.")
        return 1
    yt = YouTube(client_id, client_secret, refresh)
    yt.access_token = tokens.get("access_token")
    ch = yt.my_channel()
    log(f"\nSigned in to the YouTube channel: {ch['title']} ({ch['id']})")
    for name, value in (("YT_CLIENT_ID", client_id), ("YT_CLIENT_SECRET", client_secret),
                        ("YT_REFRESH_TOKEN", refresh)):
        set_secret(name, value, repo)
        log(f"Saved GitHub secret {name}.")
    log(f"\nLast step: open config.yml on GitHub and set   channel_id: \"{ch['id']}\"   under youtube:")
    log("so the robot only ever uploads to this channel.")
    return 0
