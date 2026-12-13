"""The LinkedIn robot for the Humiwell Company Page.  python -m linkedin <command>

  run                 one robot run (what GitHub does every hour, and right after a podcast posts on Instagram)
  plan [N]            the next N batches: lane, version, reason, time, and which ones still need a LinkedIn caption
  check               settings, secrets, the login, one read of the Page, the LinkedIn music and the plan (posts nothing)
  preview <batch>     make that batch's LinkedIn video (with music) and caption into linkedin-preview/ (posts nothing)
  test-post <batch>   post that batch to the Page NOW (public), through the normal robot path (never twice)
  login               finish a login from the "LinkedIn Page login code" issue (the login workflow runs this)
  login-link          print the login link

Secrets: LINKEDIN_PAGE_CLIENT_ID, LINKEDIN_PAGE_CLIENT_SECRET, LINKEDIN_PAGE_TOKEN (saved by the login),
GH_SECRETS_TOKEN (to save the token), YT_MUSIC_DEPLOY_KEY (music). Settings: the linkedin: block in config.yml.
See docs/LINKEDIN.md.
"""
import json
import os
import sys
from pathlib import Path

from reels.common import ROOT, batch_kind, load_manifests, load_state, local_tz, now_utc

from . import auth, settings, store
from . import text as X
from .api import LinkedInError, LinkedInPage, scrub
from .robot import Robot, choose_variant

PREVIEW_DIR = Path(os.environ.get("LINKEDIN_PREVIEW_DIR") or (ROOT / "linkedin-preview"))


def _when(cfg, dt):
    return dt.astimezone(local_tz(cfg)).strftime("%a %d %b %H:%M") if dt else "-"


def make_page(s, token):
    return LinkedInPage(token, s["org_id"], s.get("api_version", "202611"),
                        wait_every=int(s.get("media_wait_every_seconds", 15)),
                        wait_tries=int(s.get("media_wait_tries", 20)))


def make_media(s, log=print):
    from shorts.media import Media
    return Media(s, ROOT, log=log)


def make_notion():
    try:
        from reels import notion as N
        return N.make_client()
    except Exception:  # noqa: BLE001 - Notion is optional here
        return None


def show_plan(cfg, s, manifests, n=10, log=print, notion=None):
    now = now_utc()
    robot = Robot(cfg, s, None, manifests, load_state(), store.load(), now, log=log, notion_client=notion)
    ds = [d for d in robot.plan() if d.status != "skip"]
    shown = [d for d in ds if d.status != "done"][:n]
    log(f"LinkedIn plan at {_when(cfg, now)} UK | dry_run={s.get('dry_run')} | org_id={s.get('org_id') or '(not set)'} "
        f"| live since {robot.state.get('live_since') or '(not live yet)'}")
    log(f"{'batch':<16} {'lane':<13} {'status':<9} {'ver':<4} {'when (UK)':<17} reason")
    for d in shown:
        log(f"{d.key:<16} {d.lane:<13} {d.status:<9} {d.variant or '?':<4} {_when(cfg, d.due_at):<17} {d.reason}")
    cu = [d for d in robot.catch_up_plan() if d.status == "due"]
    if cu:
        log("")
        why = robot.catch_up_wait()
        log(f"Catch-up: {len(cu)} older video(s) to post, oldest first"
            + (f" (not right now: {why})." if why else " (the next one can go now)."))
        for d in cu[:n]:
            log(f"  {d.key:<16} {d.lane:<13} version {d.variant}")
    missing = robot.missing_captions(shown)
    if missing:
        log("")
        log("No LinkedIn caption written yet for these (the robot cleans up the Instagram caption instead). Add")
        log("\"linkedin\": {\"caption\": \"...\"} to the manifest, or fill in the \"LinkedIn caption\" property in Notion:")
        for d in missing:
            log(f"  {d.key:<16} {d.lane:<13} {_when(cfg, d.due_at)}")
    return 0


def run(cfg, s, manifests, problems, log=print):
    now = now_utc()
    log(f"LinkedIn robot run at {now.isoformat()} | dry_run={s.get('dry_run')}")
    if not s.get("enabled", True):
        log("LinkedIn is turned off in config.yml (linkedin: enabled: false). Nothing to do.")
        return 0
    bad = settings.problems(s)
    for p in problems + bad:
        log(f"Note: {p}")
    if bad:
        log("Fix the linkedin: settings in config.yml first. Nothing posted.")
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
        return Robot(cfg, s, make_page(s, token), manifests, load_state(), state, now, media=media, log=log,
                     notion_client=make_notion()).run()
    finally:
        media.cleanup()


def check(cfg, s, manifests, problems, log=print):
    bad = list(problems) + settings.problems(s)
    for key, m in sorted(manifests.items()):
        li = m.get("linkedin")
        if li is None:
            continue
        if not isinstance(li, dict) or set(li) - {"caption", "skip"}:
            bad.append(f"batches/{key}: \"linkedin\" only takes caption and skip")
        elif len(str(li.get("caption") or "")) > 3000:
            bad.append(f"batches/{key}: linkedin caption is over 3,000 characters")
    for p in bad:
        log(f"PROBLEM: {p}")
    log(f"LinkedIn settings: {'OK' if not settings.problems(s) else 'see PROBLEM lines'}. enabled={s.get('enabled')} "
        f"dry_run={s.get('dry_run')} api_version={s.get('api_version')} scopes={s.get('scopes')!r}")
    log(f"Login redirect URL (add it to the LinkedIn app): {s['redirect_url']}")
    why = auth.not_connected(s)
    ok = not bad
    if why:
        log(f"Not connected yet. Missing: {why}.")
    else:
        state = store.load()
        token = auth.check(s, state, now_utc(), log=log, set_secret=lambda *_: False)
        if token:
            page = make_page(s, token)
            try:
                posts = page.latest_posts(5)
                log(f"The login can read the Humiwell Page ({len(posts)} recent post(s) seen).")
                for x in posts:
                    dist = (x.get("distribution") or {}).get("feedDistribution")
                    log(f"  {x.get('id')} | {x.get('lifecycleState')} | {x.get('visibility')} | feed {dist} | "
                        f"{(x.get('commentary') or '')[:50]!r}")
            except LinkedInError as e:
                log(f"PROBLEM: reading the Page failed: {scrub(e, auth.secrets())}")
                ok = False
    media = make_media(s, log)
    try:
        tracks = media.tracks()
        if tracks:
            log(f"LinkedIn music ({len(tracks)} track(s)): " + ", ".join(t.name for t in tracks))
            fixed = (s.get("podcast") or {}).get("track")
            if fixed and Path(str(fixed)).name not in {t.name for t in tracks}:
                log(f"PROBLEM: the podcast track {fixed} is not in the linkedin/ folder.")
        else:
            log(f"PROBLEM: no LinkedIn music: {media.music.problem or 'no tracks found'}. Nothing posts until it is there.")
    finally:
        media.cleanup()
    show_plan(cfg, s, manifests, n=6, log=log, notion=make_notion())
    return 0 if ok else 1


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


def preview(cfg, s, manifests, key, log=print):
    """Makes the LinkedIn file and caption for one batch, outside the robot's state. Posts nothing."""
    got = _one(cfg, s, manifests, key, log)
    if not got:
        return 1
    d, ig = got
    media = make_media(s, log)
    robot = Robot(cfg, dict(s, dry_run=True), None, manifests, ig, store.empty(), now_utc(), media=media, log=log,
                  notion_client=make_notion())
    caption, source, title, url = robot.build(d)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    (PREVIEW_DIR / f"{key}_{d.variant}_caption.txt").write_text(caption + "\n", encoding="utf-8")
    log(f"PREVIEW of {key} version {d.variant} ({d.reason}). Title: {title}")
    log(f"caption ({source}):\n  " + caption.replace("\n", "\n  "))
    L = settings.lane_settings(s, d.kind)
    mode = L.get("music", "none")
    try:
        track = robot._track(key, {}, L) if mode != "none" else None
        if mode != "none" and track is None:
            log(f"PROBLEM: no LinkedIn music for this lane ({robot._music_problem(L)}). Only the caption was made.")
            return 1
        out = media.prepare(url, key, d.variant, mode, L, track)
        dest = PREVIEW_DIR / f"{key}_{d.variant}_linkedin.mp4"
        dest.write_bytes(Path(out).read_bytes())
        log(f"Video with music ({track.name if track else 'own sound'}): {dest}")
        return 0
    except Exception as e:  # noqa: BLE001
        log(f"PROBLEM: could not make the video: {e}")
        return 1
    finally:
        media.cleanup()


def test_post(cfg, s, manifests, key, log=print):
    """Posts one batch now, public, through the robot (music, claim, never twice). Ignores slot times."""
    st = store.load()
    if (st["batches"].get(key) or {}).get("post_urn"):
        log(f"{key} is already on LinkedIn ({st['batches'][key].get('url')}).")
        return 1
    got = _one(cfg, s, manifests, key, log)
    if not got:
        return 1
    d, ig = got
    d.reason = f"test post by hand ({d.reason})"
    token = auth.check(s, st, now_utc(), log=log)
    if not token:
        return 1
    media = make_media(s, log)
    try:
        robot = Robot(cfg, dict(s, dry_run=False), make_page(s, token), manifests, ig, st, now_utc(), media=media,
                      log=log, notion_client=make_notion())
        L = settings.lane_settings(s, d.kind)
        mode = L.get("music", "none")
        track = robot._track(key, st["batches"].get(key) or {}, L) if mode != "none" else None
        if mode != "none" and track is None:
            log(f"{key}: no LinkedIn music ({robot._music_problem(L)}). Not posting without music.")
            return 1
        result = robot._post(d, L, mode, track)
    finally:
        media.cleanup()
    rec = st["batches"].get(key) or {}
    log(f"Result: {result} | {rec.get('url') or rec.get('error') or ''}")
    return 0 if result == "posted" else 1


def login(s, log=print):
    state = store.load()
    code = auth.login(s, state, os.environ.get("ISSUE_BODY", ""), os.environ.get("ISSUE_NUMBER"), now_utc(), log=log)
    store.save(state)
    return code


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    arg = argv[2] if len(argv) > 2 else ""
    cfg, s = settings.load()
    if cmd == "login":
        return login(s)
    if cmd == "login-link":
        if not auth.env(auth.CLIENT_ID):
            print("LINKEDIN_PAGE_CLIENT_ID is not set.")
            return 1
        print(auth.login_link(s))
        return 0
    manifests, problems = load_manifests()
    if cmd == "run":
        return run(cfg, s, manifests, problems)
    if cmd == "plan":
        return show_plan(cfg, s, manifests, int(arg) if arg else 10, notion=make_notion())
    if cmd == "check":
        return check(cfg, s, manifests, problems)
    if cmd == "preview":
        return preview(cfg, s, manifests, arg)
    if cmd == "test-post":
        return test_post(cfg, s, manifests, arg)
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
