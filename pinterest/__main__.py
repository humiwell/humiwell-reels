"""The Pinterest robot for the Humiwell business account.  python -m pinterest <command>

  run                  one robot run (what GitHub does twice an hour): pins at most ONE due video
  plan [N]             the next N batches: lane, version, reason, time (pins nothing)
  check                settings, secrets, the login, the account, the board and the music (pins nothing)
  boards [--create]    list the account's boards; --create makes the pinterest: board_name board if it is missing
  auth [--code X]      the owner's login, once, on their own computer: opens Pinterest, catches the code on the
                       redirect URI, and saves the tokens as GitHub secrets (never shown)
  login-link           print the login link only
  preview <batch>      make that batch's Pin video (with music), cover, title, description and link into
                       pinterest-preview/ (uploads nothing)
  test-upload <batch>  upload that batch's video to Pinterest and wait until it is processed, but make NO Pin
                       (proves the upload works; works on the sandbox too)

Secrets: PINTEREST_APP_ID, PINTEREST_APP_SECRET, PINTEREST_ACCESS_TOKEN and PINTEREST_REFRESH_TOKEN (saved by
`auth`), GH_SECRETS_TOKEN (to save renewed tokens), YT_MUSIC_DEPLOY_KEY (music). Settings: the pinterest: block in
config.yml (no block = off). See docs/PINTEREST.md.
"""
import json
import os
import sys
from pathlib import Path

from reels.common import ROOT, batch_kind, load_manifests, load_state, local_tz, now_utc

from . import auth, settings, store
from .api import PinterestAccount, PinterestError, login_url, scrub
from .robot import Robot, choose_variant

PREVIEW_DIR = Path(os.environ.get("PINTEREST_PREVIEW_DIR") or (ROOT / "pinterest-preview"))


def _when(cfg, dt):
    return dt.astimezone(local_tz(cfg)).strftime("%a %d %b %H:%M") if dt else "-"


def make_account(s, token):
    return PinterestAccount(token, s["api_base"], wait_every=int(s.get("media_wait_every_seconds", 10)),
                            wait_tries=int(s.get("media_wait_tries", 30)))


def make_media(s, log=print):
    from shorts.media import Media
    return Media(s, ROOT, log=log)


def _off(s, log):
    if not s.get("configured"):
        log("Pinterest is off: there is no pinterest: block in config.yml (docs/PINTEREST.md has the block).")
        return True
    if not s.get("enabled", True):
        log("Pinterest is turned off in config.yml (pinterest: enabled: false).")
        return True
    return False


def show_plan(cfg, s, manifests, n=10, log=print):
    now = now_utc()
    robot = Robot(cfg, s, None, manifests, load_state(), store.load(), now, log=log)
    ds = [d for d in robot.plan() if d.status not in ("skip", "done")][:n]
    log(f"Pinterest plan at {_when(cfg, now)} UK | {settings.where(s)} | dry_run={s.get('dry_run')} "
        f"| enabled={s.get('enabled')} | board={s.get('board_id') or s.get('board_name')} "
        f"| live since {robot.state.get('live_since') or '(not live yet)'}")
    if not s.get("configured") or not s.get("enabled", True):
        log("(Pinterest is OFF: no pinterest: block in config.yml, or enabled: false. This is what it would do.)")
    if robot.sandbox_practice:
        log("(Sandbox: Pinterest's sandbox cannot make video Pins, so runs are practice runs until api_base is live.)")
    log(f"{'batch':<16} {'lane':<13} {'status':<9} {'ver':<4} {'when (UK)':<17} reason")
    for d in ds:
        log(f"{d.key:<16} {d.lane:<13} {d.status:<9} {d.variant or '?':<4} {_when(cfg, d.due_at):<17} {d.reason}")
    if not ds:
        log("(nothing coming up)")
    return 0


def run(cfg, s, manifests, problems, log=print):
    now = now_utc()
    log(f"Pinterest robot run at {now.isoformat()} | {settings.where(s)} | dry_run={s.get('dry_run')}")
    if _off(s, log):
        return 0
    bad = settings.problems(s)
    for p in problems + bad:
        log(f"Note: {p}")
    if bad:
        log("Fix the pinterest: settings in config.yml first. Nothing pinned.")
        return 0
    state = store.load()
    before = json.dumps(state, sort_keys=True)
    token = auth.check(s, state, now, log=log)
    if json.dumps(state, sort_keys=True) != before:
        store.save(state)           # login dates and issue times only, never a token
    if not token:
        return 0
    media = make_media(s, log)
    try:
        from reels.notion import client_for
        return Robot(cfg, s, make_account(s, token), manifests, load_state(), state, now, media=media, log=log,
                     notion_client=client_for(cfg)).run()
    finally:
        media.cleanup()


def check(cfg, s, manifests, problems, log=print):
    bad = list(problems) + settings.problems(s)
    for key, m in sorted(manifests.items()):
        p = m.get("pinterest")
        if p is None:
            continue
        if not isinstance(p, dict) or set(p) - {"title", "description", "link", "skip"}:
            bad.append(f"batches/{key}: \"pinterest\" only takes title, description, link and skip")
    for p in bad:
        log(f"PROBLEM: {p}")
    log(f"Pinterest settings: {'OK' if not settings.problems(s) else 'see PROBLEM lines'}. "
        f"configured={s.get('configured')} enabled={s.get('enabled')} dry_run={s.get('dry_run')} "
        f"api_base={s.get('api_base')} ({settings.where(s)}) scopes={s.get('scopes')!r}")
    log(f"OAuth redirect URI (register it in the Pinterest developer app, exactly): {s['redirect_url']}")
    ok = not bad
    why = auth.not_connected(s)
    if why:
        log(f"Not connected yet. Missing: {why}.")
    else:
        state = store.load()
        token = auth.check(s, state, now_utc(), log=log, set_secret=lambda *_: False, saver_ok=lambda: False)
        if token:
            acct = make_account(s, token)
            try:
                me = acct.user_account()
                log(f"Logged in as @{me.get('username')} ({me.get('account_type')}).")
                if me.get("account_type") != "BUSINESS":
                    log("PROBLEM: this is not a business account. Video Pins through the API need a business account.")
                    ok = False
                if s.get("board_id"):
                    log(f"Board: board_id {s['board_id']} (from config.yml).")
                else:
                    b = acct.find_board(s.get("board_name"))
                    log(f"Board {s.get('board_name')!r}: " + (f"found, id {b['id']}." if b else
                                                              "NOT found. Run `python -m pinterest boards --create`."))
                    ok = ok and bool(b)
            except PinterestError as e:
                log(f"PROBLEM: reading the account failed: {scrub(e, auth.secrets())}")
                ok = False
    media = make_media(s, log)
    try:
        tracks = media.tracks()
        if tracks:
            log(f"Our own music ({len(tracks)} track(s)): " + ", ".join(t.name for t in tracks))
            fixed = (s.get("podcast") or {}).get("track")
            if fixed and Path(str(fixed)).name not in {t.name for t in tracks}:
                log(f"PROBLEM: the podcast track {fixed} is not in the music folder.")
        else:
            log(f"PROBLEM: no music: {media.music.problem or 'no tracks found'}. Nothing pins until it is there.")
    finally:
        media.cleanup()
    show_plan(cfg, s, manifests, n=6, log=log)
    return 0 if ok else 1


def boards(s, create=False, log=print):
    why = auth.not_connected(s)
    if why:
        log(f"Not connected yet. Missing: {why}.")
        return 1
    state = store.load()
    token = auth.check(s, state, now_utc(), log=log)
    store.save(state)
    if not token:
        return 1
    acct = make_account(s, token)
    try:
        found = acct.boards()
        log(f"{len(found)} board(s) on the account ({settings.where(s)}):")
        for b in found:
            log(f"  {b.get('id'):<22} {b.get('privacy', ''):<8} {b.get('name')}")
        name = s.get("board_name")
        mine = next((b for b in found if str(b.get("name", "")).strip().lower() == str(name).strip().lower()), None)
        if mine:
            log(f"The robot pins to {name!r} (id {mine['id']}). To be exact, set pinterest: board_id: \"{mine['id']}\".")
        elif create:
            made = acct.create_board(name, s.get("board_description", ""))
            log(f"Made the board {name!r} (id {made.get('id')}). Set pinterest: board_id: \"{made.get('id')}\".")
        else:
            log(f"No board called {name!r}. Run `python -m pinterest boards --create` to make it.")
    except PinterestError as e:
        log(f"PROBLEM: {scrub(e, auth.secrets())}")
        return 1
    return 0


def _one(cfg, s, manifests, key, log):
    from shorts.pick import Decision
    if key not in manifests:
        log(f"No batch called {key!r}.")
        return None
    m = manifests[key]
    ig = load_state()
    variant, why = choose_variant(s, key, m, (ig.get("days") or {}).get(key))
    if not variant:
        variant, why = m["variants"][0]["id"], "first version (Instagram has not posted it)"
    return Decision(key, batch_kind(m), "due", variant, why), ig


def _ready_video(robot, d, s, media, log):
    L = settings.lane_settings(s, d.kind)
    mode = L.get("music", "none")
    track = robot._track(d.key, {}, L) if mode != "none" else None
    if mode != "none" and track is None:
        log(f"PROBLEM: no music for this lane ({robot._music_problem(L)}).")
        return None, None
    pin = robot.build(d)
    return media.prepare(pin["url"], d.key, d.variant, mode, L, track), track


def preview(cfg, s, manifests, key, log=print):
    """Makes the Pin's video, cover and words for one batch, outside the robot's state. Uploads nothing."""
    import base64
    got = _one(cfg, s, manifests, key, log)
    if not got:
        return 1
    d, ig = got
    media = make_media(s, log)
    robot = Robot(cfg, dict(s, dry_run=True), None, manifests, ig, store.empty(), now_utc(), media=media, log=log)
    pin = robot.build(d)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    words = (f"TITLE ({len(pin['title'])}/100):\n{pin['title']}\n\nDESCRIPTION ({len(pin['description'])}/500, "
             f"{pin['source']}):\n{pin['description']}\n\nLINK:\n{pin['link']}\n\nALT TEXT:\n{pin['alt_text']}\n")
    (PREVIEW_DIR / f"{key}_{d.variant}_pin.txt").write_text(words, encoding="utf-8")
    log(f"PREVIEW of {key} version {d.variant} ({d.reason}).\n{words}")
    try:
        out, track = _ready_video(robot, d, s, media, log)
        if out is None:
            return 1
        dest = PREVIEW_DIR / f"{key}_{d.variant}_pinterest.mp4"
        dest.write_bytes(Path(out).read_bytes())
        log(f"Video ({track.name if track else 'own sound'}): {dest}")
        cover = robot.cover_source(out)
        if cover.get("cover_image_data"):
            (PREVIEW_DIR / f"{key}_{d.variant}_cover.jpg").write_bytes(base64.b64decode(cover["cover_image_data"]))
            log(f"Cover still at {s.get('cover_seconds')} s: {PREVIEW_DIR / f'{key}_{d.variant}_cover.jpg'}")
        return 0
    except Exception as e:  # noqa: BLE001
        log(f"PROBLEM: could not make the video: {e}")
        return 1
    finally:
        media.cleanup()


def test_upload(cfg, s, manifests, key, log=print):
    """Uploads one batch's video and waits for Pinterest to process it. Makes no Pin."""
    got = _one(cfg, s, manifests, key, log)
    if not got:
        return 1
    d, ig = got
    state = store.load()
    token = auth.check(s, state, now_utc(), log=log)
    store.save(state)
    if not token:
        return 1
    media = make_media(s, log)
    acct = make_account(s, token)
    robot = Robot(cfg, dict(s, dry_run=True), acct, manifests, ig, state, now_utc(), media=media, log=log)
    try:
        out, _ = _ready_video(robot, d, s, media, log)
        if out is None:
            return 1
        media_id = acct.upload_video(Path(out).read_bytes(), log)
        acct.wait_ready(media_id, log)
        log(f"Upload works: media {media_id} is processed on {settings.where(s)}. No Pin was made.")
        return 0
    except PinterestError as e:
        log(f"PROBLEM: {scrub(e, auth.secrets())}")
        return 1
    finally:
        store.save(state)
        media.cleanup()


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    rest = argv[2:]
    arg = rest[0] if rest else ""
    cfg, s = settings.load()
    if cmd == "auth":
        code = rest[rest.index("--code") + 1] if "--code" in rest and rest.index("--code") + 1 < len(rest) else None
        return auth.local_login(s, code=code)
    if cmd == "login-link":
        if not auth.env(auth.APP_ID):
            print("PINTEREST_APP_ID is not set.")
            return 1
        print(login_url(auth.env(auth.APP_ID), s["redirect_url"], s.get("scopes") or "", "humiwell-reels"))
        return 0
    if cmd == "boards":
        return boards(s, create="--create" in rest)
    manifests, problems = load_manifests()
    if cmd == "run":
        return run(cfg, s, manifests, problems)
    if cmd == "plan":
        return show_plan(cfg, s, manifests, int(arg) if arg else 10)
    if cmd == "check":
        return check(cfg, s, manifests, problems)
    if cmd == "preview":
        return preview(cfg, s, manifests, arg)
    if cmd == "test-upload":
        return test_upload(cfg, s, manifests, arg)
    if cmd == "demo":
        from .demo import demo
        return demo(cfg, s, manifests, arg)
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
