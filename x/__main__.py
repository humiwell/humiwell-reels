"""The X robot.  python -m x <command>

  run                 one robot run (what GitHub does on the clock: at most one post, never twice)
  plan [N]            the next N batches: lane, version, reason, time, length, and the X text
  check               the settings, the Zernio key, the X account, the music and this month's post count (posts nothing)
  preview <batch>     make that batch's X video (music, 720x1280) and text into x-preview/ (posts nothing, no Zernio
                      calls: Zernio's dryRun only checks TikTok posts)
  resume              after Zernio billing is fixed: lift the stop a 402 put on X posting

Secret: ZERNIO_API_KEY (the same key as the TikTok robot), YT_MUSIC_DEPLOY_KEY (music).
Settings: the x: block in config.yml (no block = off). See docs/X.md.
"""
import os
import sys
from pathlib import Path

from reels.common import ROOT, batch_kind, load_manifests, load_state, local_tz, now_utc
from zernio.client import Zernio, ZernioError, key_from_env

from . import settings, store
from . import text as X
from .robot import Robot, choose_variant, resume

PREVIEW_DIR = Path(os.environ.get("X_PREVIEW_DIR") or (ROOT / "x-preview"))


def make_zernio():
    key = key_from_env()
    return Zernio(key) if key else None


def make_media(s, log=print):
    from .media import XMedia
    return XMedia(s, ROOT, log=log)


def _when(cfg, dt):
    return dt.astimezone(local_tz(cfg)).strftime("%a %d %b %H:%M") if dt else "-"


def _off(s, log):
    if s.get("missing_block"):
        log("X is not set up yet (there is no x: block in config.yml). Nothing to do. See docs/X.md.")
    else:
        log("X is turned off in config.yml (x: enabled: false). Nothing to do.")


def show_plan(cfg, s, manifests, n=10, log=print):
    now = now_utc()
    st = store.load()
    robot = Robot(cfg, s, None, manifests, load_state(), st, now, log=log)
    if s.get("missing_block"):
        log("Note: there is no x: block in config.yml, so this plan uses the defaults and the robot is off.")
    ds = [d for d in robot.plan() if d.status not in ("skip", "done")][:n]
    log(f"X plan at {_when(cfg, now)} UK | enabled={s.get('enabled')} | dry_run={s.get('dry_run')} | "
        f"start_date={s.get('start_date')} | posts this month {robot.posts_this_month()}/{s.get('monthly_post_cap')}"
        + (f" | STOPPED: {st['blocked'].get('reason')}" if st.get("blocked") else ""))
    log(f"{'batch':<16} {'lane':<13} {'status':<9} {'ver':<4} {'when (UK)':<17} {'len':>5}  reason")
    limit = int(s.get("max_seconds", 140))
    for d in ds:
        secs = robot.seconds(d) if d.variant else None
        flag = f"{secs:>4.0f}s" if secs is not None else "    -"
        reason = d.reason + (f" (TOO LONG for X: over {limit} s, will be skipped)" if secs and secs > limit else "")
        log(f"{d.key:<16} {d.lane:<13} {d.status:<9} {d.variant or '?':<4} {_when(cfg, d.due_at):<17} {flag}  {reason}")
    for d in ds[:3]:
        if d.key in manifests:
            ig_day = (robot.ig_state.get("days") or {}).get(d.key) or {}
            text = X.caption(manifests[d.key], s, ig_day.get("caption"))
            log(f"\n{d.key} X text ({X.x_length(text)} characters):\n  " + text.replace("\n", "\n  "))
    return 0


def run(cfg, s, manifests, problems, log=print):
    now = now_utc()
    log(f"X robot run at {now.isoformat()} | dry_run={s.get('dry_run')}")
    if not s.get("enabled", True):
        _off(s, log)
        return 0
    bad = settings.problems(s)
    for p in problems + bad:
        log(f"Note: {p}")
    if bad:
        log("Fix the x: settings in config.yml first. Nothing posted.")
        return 0
    z = make_zernio()
    if z is None:
        log("X not connected yet (the ZERNIO_API_KEY secret is not set). Nothing posted.")
        return 0
    media = make_media(s, log)
    try:
        from reels.notion import client_for
        return Robot(cfg, s, z, manifests, load_state(), store.load(), now, media=media, log=log,
                     notion_client=client_for(cfg)).run()
    finally:
        media.cleanup()


def check(cfg, s, manifests, problems, log=print):
    ok = True
    if s.get("missing_block"):
        log("PROBLEM: there is no x: block in config.yml, so the X robot is off.")
        ok = False
    for p in list(problems) + settings.problems(s):
        log(f"PROBLEM: {p}")
        ok = False
    log(f"X settings: enabled={s.get('enabled')} dry_run={s.get('dry_run')} max_seconds={s.get('max_seconds')} "
        f"monthly_post_cap={s.get('monthly_post_cap')} allow_links={s.get('allow_links')}")
    st = store.load()
    if st.get("blocked"):
        log(f"PROBLEM: X posting is stopped since {st['blocked'].get('since')}: {st['blocked'].get('reason')}")
        ok = False
    z = make_zernio()
    if z is None:
        log("PROBLEM: ZERNIO_API_KEY is not set.")
        ok = False
    else:
        try:
            accs = z.x_accounts()
            if not accs:
                log("PROBLEM: no X account is connected in Zernio (zernio.com > Connections > X).")
                ok = False
            for a in accs:
                log(f"X @{a.get('username')} | id {a['_id']} | active {a.get('isActive')}")
        except ZernioError as e:
            log(f"PROBLEM: Zernio said: {e}")
            ok = False
    media = make_media(s, log)
    try:
        tracks = media.tracks()
        if tracks:
            log(f"X music ({len(tracks)} track(s)): " + ", ".join(t.name for t in tracks))
        else:
            log(f"PROBLEM: no X music: {media.music.problem or 'no tracks found'}. Nothing posts until it is there.")
            ok = False
    finally:
        media.cleanup()
    show_plan(cfg, s, manifests, n=6, log=log)
    return 0 if ok else 1


def preview(cfg, s, manifests, key, log=print):
    """Makes the X file and text for one batch, outside the robot's state. Posts nothing, calls no Zernio."""
    from shorts.pick import Decision
    from .media import VideoTooLong
    if key not in manifests:
        log(f"No batch called {key!r}.")
        return 1
    m = manifests[key]
    ig = load_state()
    variant, why = choose_variant(s, key, m, (ig.get("days") or {}).get(key))
    if not variant:
        variant, why = m["variants"][0]["id"], "first version (Instagram has not posted it)"
    d = Decision(key, batch_kind(m), "due", variant, why)
    media = make_media(s, log)
    robot = Robot(cfg, dict(s, dry_run=True), None, manifests, ig, store.empty(), now_utc(), media=media, log=log)
    caption, url = robot.build(d)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    (PREVIEW_DIR / f"{key}_{variant}_x.txt").write_text(caption + "\n", encoding="utf-8")
    log(f"PREVIEW of {key} version {variant} ({why}).")
    log(f"text ({X.x_length(caption)} characters):\n  " + caption.replace("\n", "\n  "))
    for p in X.problems(caption, s.get("allow_links")):
        log(f"PROBLEM: the text {p}")
    L = settings.lane_settings(s, d.kind)
    mode = L.get("music", "none")
    try:
        track = robot._track(key, {}, L) if mode != "none" else None
        if mode != "none" and track is None:
            log(f"PROBLEM: no music for this lane ({robot._music_problem(L)}). Only the text was made.")
            return 1
        out = media.prepare(url, key, variant, mode, L, track, max_seconds=int(s.get("max_seconds", 140)))
        dest = PREVIEW_DIR / f"{key}_{variant}_x.mp4"
        dest.write_bytes(Path(out).read_bytes())
        log(f"Video for X ({track.name if track else 'own sound'}, 720x1280): {dest}")
        return 0
    except VideoTooLong as e:
        log(f"SKIP: {e}. The robot would not post this one (it never trims).")
        return 1
    except Exception as e:  # noqa: BLE001
        log(f"PROBLEM: could not make the video: {e}")
        return 1
    finally:
        media.cleanup()


def do_resume(log=print):
    st = store.load()
    resume(st, log)
    store.save(st)
    return 0 if store.git_sync("X robot: resume after billing") else 1


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    arg = argv[2] if len(argv) > 2 else ""
    cfg, s = settings.load()
    if cmd == "resume":
        return do_resume()
    manifests, problems = load_manifests()
    if cmd == "run":
        return run(cfg, s, manifests, problems)
    if cmd == "plan":
        return show_plan(cfg, s, manifests, int(arg) if arg else 10)
    if cmd == "check":
        return check(cfg, s, manifests, problems)
    if cmd == "preview":
        return preview(cfg, s, manifests, arg)
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
