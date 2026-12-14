"""The Shorts robot.  python -m shorts <command>

  run                 one robot run (what GitHub does every hour)
  validate            check the youtube: settings, show what goes next and its title
  plan [N] [--from YYYY-MM-DD]
                      table of the next N batches: lane, version, reason, time, title
                      (--from previews as if youtube.start_date were that date)
  titles              title and description for every batch (to read them over)
  token-check         sign in to YouTube, show the channel and the music tracks (read-only)
  auth <client.json>  one-time sign-in on the laptop; saves the 3 secrets to GitHub
  test-upload <batch> upload that one batch now as PRIVATE (checking the set-up)
  backfill <from>..<to>  upload past batches (any lane that is on) in that span now (privacy from config.yml)
  test-copy <batch>   upload a PRIVATE test copy of that batch, outside the robot (no state, no marker tag);
                      the real Short still goes up as normal. Delete the test copy in YouTube Studio.
"""
import os
import sys

from reels.common import key_date, load_manifests, load_state, local_tz, now_utc

from . import pick, settings, store, text
from .youtube import YouTube, YouTubeError, credentials_from_env


def make_youtube():
    creds = credentials_from_env()
    return YouTube(*creds) if creds else None


def _when(cfg, dt):
    return dt.astimezone(local_tz(cfg)).strftime("%a %d %b %H:%M") if dt else "-"


def _title_for(y, manifests, d):
    m = manifests[d.key]
    if d.variant and any(v["id"] == d.variant for v in m["variants"]):
        return text.build(m, d.variant, y, d.key)["title"]
    return "(the winner's hook, known after the results)"


def show_plan(cfg, y, manifests, n=10, include_done=False, log=print):
    now = now_utc()
    ds = pick.plan(cfg, y, manifests, load_state(), store.load(), now)
    shown = [d for d in ds if d.status not in ("skip",) and (include_done or d.status != "done")][:n]
    log(f"Shorts plan at {_when(cfg, now)} UK | dry_run={y.get('dry_run')} | privacy={y.get('privacy')} "
        f"| start_date={y.get('start_date')}")
    if not shown:
        log("Nothing to upload yet.")
    log(f"{'batch':<16} {'lane':<13} {'status':<9} {'ver':<4} {'when (UK)':<17} reason / title")
    for d in shown:
        log(f"{d.key:<16} {d.lane:<13} {d.status:<9} {d.variant or '?':<4} {_when(cfg, d.due_at):<17} {d.reason}")
        log(f"{'':<61} title: {_title_for(y, manifests, d)}")
    return ds


def validate(cfg, y, manifests, problems, log=print):
    bad = list(problems) + settings.problems(y)
    for key, m in sorted(manifests.items()):
        ym = m.get("youtube")
        if ym is None:
            continue
        if not isinstance(ym, dict):
            bad.append(f"batches/{key}: \"youtube\" must be a block like {{\"title\": \"...\"}}")
            continue
        unknown = set(ym) - {"title", "description", "skip", "synthetic"}
        if unknown:
            bad.append(f"batches/{key}: youtube block only takes title, description, skip and synthetic, "
                       f"not {', '.join(sorted(unknown))}")
        t = str(ym.get("title") or "")
        if len(t) > 100:
            bad.append(f"batches/{key}: youtube title is over 100 characters")
        if len(str(ym.get("description") or "")) > 5000:
            bad.append(f"batches/{key}: youtube description is over 5,000 characters")
    for p in bad:
        log(f"PROBLEM: {p}")
    log(f"YouTube settings: {'OK' if not settings.problems(y) else 'see PROBLEM lines'}. "
        f"enabled={y.get('enabled')} dry_run={y.get('dry_run')} privacy={y.get('privacy')} "
        f"connected={'yes' if credentials_from_env() else 'no (secrets not set here)'}")
    show_plan(cfg, y, manifests, n=5, log=log)
    return 1 if bad else 0


def show_titles(y, manifests, log=print):
    for key, m in sorted(manifests.items()):
        for v in m["variants"]:
            b = text.build(m, v["id"], y, key)
            log(f"{key} {v['id']} ({len(b['title'])}): {b['title']}")
        b = text.build(m, m["variants"][0]["id"], y, key)
        log("  description:\n    " + b["description"].replace("\n", "\n    "))
        log(f"  tags: {', '.join(b['tags'][1:])}\n")


def token_check(cfg, y, log=print):
    yt = make_youtube()
    if yt is None:
        log("YouTube not connected yet: the YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN secrets are not set.")
        return 0
    try:
        ch = yt.my_channel()
    except YouTubeError as e:
        log(f"PROBLEM: could not sign in to YouTube: {e}")
        return 1
    log(f"Signed in to {ch['title']!r} ({ch['id']}).")
    want = y.get("channel_id")
    if want and want != ch["id"]:
        log(f"PROBLEM: config.yml channel_id is {want}, which is a different channel.")
        return 1
    if not want:
        log(f"Tip: put  channel_id: \"{ch['id']}\"  under youtube: in config.yml.")
    return music_check(y, log)


def music_check(y, log=print):
    """Downloads the music folder the same way a run does and lists the tracks (read-only)."""
    from pathlib import Path

    from . import media
    m = media.Music(y, Path.cwd(), log=log)
    try:
        tracks = m.tracks()
        if not tracks:
            log(f"PROBLEM: music: {m.problem or 'no tracks found'}")
            return 1
        log(f"Music: {len(tracks)} tracks ready: " + ", ".join(t.name for t in tracks))
        return 0
    finally:
        if m.cloned:
            import shutil
            shutil.rmtree(m.cloned, ignore_errors=True)


def run(cfg, y, manifests, problems, log=print):
    now = now_utc()
    log(f"Shorts robot run at {now.isoformat()} | dry_run={y.get('dry_run')} | privacy={y.get('privacy')}")
    if not y.get("enabled", True):
        log("YouTube is turned off in config.yml (youtube: enabled: false). Nothing to do.")
        return 0
    for p in problems + settings.problems(y):
        log(f"Note: {p}")
    if settings.problems(y):
        log("Fix the youtube: settings in config.yml first. Nothing uploaded.")
        return 0
    yt = make_youtube()
    if yt is None:
        log("YouTube not connected yet (the YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN secrets are "
            "not set). Nothing uploaded. See docs/YOUTUBE.md.")
        show_plan(cfg, y, manifests, n=3, log=log)
        return 0
    from reels import notion
    from .media import Media
    from .robot import Robot
    nc = notion.make_client() if (cfg.get("notion") or {}).get("enabled") else None
    media = Media(y, store.ROOT, log)
    robot = Robot(cfg, y, yt, manifests, load_state(), store.load(), now, media=media, notion_client=nc, log=log)
    try:
        return robot.run()
    finally:
        media.cleanup()


def test_upload(cfg, y, manifests, problems, key, log=print):
    """One real upload of ONE batch, always private, through the normal robot path (music, marker,
    never-twice, state). Ignores dry_run and start_date for that batch only. For checking the set-up."""
    if key not in manifests:
        log(f"PROBLEM: test-upload needs a batch folder name that exists, e.g. 2026-12-01 (got {key!r}).")
        return 1
    if store.load().get("batches", {}).get(key, {}).get("video_id"):
        log(f"{key} is already on YouTube, so it is not uploaded again. Pick another batch.")
        return 1
    y = dict(y, dry_run=False, privacy="private", start_date=key_date(key), max_age_days=10_000)
    log(f"TEST UPLOAD of {key} as PRIVATE (only this batch; dry_run and start_date ignored for it).")
    return run(cfg, y, {key: manifests[key]}, problems, log=log)


def backfill(cfg, y, manifests, problems, span, max_n=30, gap_s=20, log=print, sleep=None):
    """Uploads past B-roll batches in a date span ("2026-11-12..2026-12-06") one after another, through the
    normal robot path (winner pick, music, marker, never-twice). Privacy comes from config.yml.
    Stops early when nothing is due any more or YouTube's daily limit is hit (run it again the next day)."""
    import re
    import time
    sleep = sleep or time.sleep
    mm = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", (span or "").strip())
    if not mm:
        log(f"PROBLEM: backfill needs a span like 2026-11-12..2026-12-06 (got {span!r}).")
        return 1
    lo, hi = mm.groups()
    keys = {k: m for k, m in manifests.items() if lo <= key_date(k) <= hi}
    cap = int(y.get("backfill_daily_cap", 10))
    y = dict(y, dry_run=False, start_date=lo, max_age_days=10_000, max_uploads_per_day=10_000)
    log(f"BACKFILL {lo} to {hi}: {len(keys)} batches, privacy={y.get('privacy')}, at most {max_n} uploads, "
        f"at most {cap} uploads per YouTube day (the rest of the quota stays free for new Shorts).")
    done = 0
    for i in range(max_n):
        if quota_day_uploads(store.load(), now_utc()) >= cap:
            log(f"BACKFILL: {cap} uploads already this YouTube day. The rest go after the 08:00 UK reset.")
            break
        before = {k for k, r in store.load().get("batches", {}).items() if r.get("video_id")}
        rc = run(cfg, y, keys, problems, log=log)
        after_state = store.load()
        after = {k for k, r in after_state.get("batches", {}).items() if r.get("video_id")}
        new = after - before
        for k in new:                      # mark them so they never count towards max_uploads_per_day
            after_state["batches"][k]["backfill"] = True
        if new:
            store.save(after_state)
        if rc != 0 or not new:
            if after_state.get("paused_until"):
                log(f"YouTube's daily upload limit was reached. Run the backfill again after {after_state['paused_until']}.")
            break
        done += len(new)
        left = [d for d in pick.plan(cfg, y, keys, load_state(), after_state, now_utc()) if d.status == "due"]
        if not left:
            break
        sleep(gap_s)
    left = [d.key for d in pick.plan(cfg, y, keys, load_state(), store.load(), now_utc()) if d.status == "due"]
    log(f"BACKFILL finished: {done} uploaded this time. Still to do: {', '.join(left) or 'nothing'}.")
    return 0


def quota_day_uploads(ystate, now):
    """Uploads since YouTube's last daily quota reset (midnight Pacific)."""
    from datetime import datetime, timedelta
    from .robot import next_quota_reset
    start = next_quota_reset(now) - timedelta(days=1)
    n = 0
    for rec in (ystate.get("batches") or {}).values():
        when = rec.get("uploaded_at") or rec.get("claimed_at")
        if when and rec.get("status") != "pending" and datetime.fromisoformat(when) >= start:
            n += 1
    return n


def test_copy(cfg, y, manifests, key, log=print):
    """A PRIVATE test copy of one batch, made exactly like the real Short (title, description, music) but outside
    the robot: no state, no hidden marker tag, so the robot still uploads the real Short later as normal."""
    from reels.common import key_kind, video_url
    from .media import Media, pick_track
    if key not in manifests:
        log(f"PROBLEM: test-copy needs a batch folder name that exists (got {key!r}).")
        return 1
    yt = make_youtube()
    if yt is None:
        log("YouTube not connected (secrets missing).")
        return 1
    m, kind = manifests[key], key_kind(key)
    L = settings.lane_settings(y, kind)
    pick_id = str(L.get("pick", "A"))
    ids = [v["id"] for v in m["variants"]]
    variant = pick_id if pick_id in ids else ids[0]
    meta = text.build(m, variant, y, key)
    tags = [t for t in meta["tags"] if t != text.marker(key, variant)]
    v = next(x for x in m["variants"] if x["id"] == variant)
    url = video_url(dict(cfg, hosting="release"), key, v["file"])
    media = Media(y, store.ROOT, log)
    try:
        mode = L.get("music", "none")
        track = pick_track(media.tracks(), key, None, L.get("track")) if mode != "none" else None
        if mode != "none" and track is None:
            log("PROBLEM: no music tracks found.")
            return 1
        path = media.prepare(url, key, variant, mode, L, track)
        body = {"snippet": {"title": ("TEST " + meta["title"])[:100], "description": meta["description"],
                            "tags": tags, "categoryId": str(y.get("category_id", "26")),
                            "defaultLanguage": y.get("language", "en-GB"),
                            "defaultAudioLanguage": y.get("language", "en-GB")},
                "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                           "containsSyntheticMedia": bool(L.get("synthetic", False))}}
        log(f"TEST COPY of {key} version {variant}, music: {getattr(track, 'name', None) or 'own sound'} "
            f"(mode {mode}, bed volume {L.get('bed_volume')})")
        log(f"  title: {body['snippet']['title']}")
        log("  description:" + chr(10) + "    " + meta["description"].replace(chr(10), chr(10) + "    "))
        video = yt.upload(path, body, False)
        log(f"  uploaded PRIVATE: https://youtube.com/shorts/{video['id']} (delete it in YouTube Studio when done)")
        return 0
    finally:
        media.cleanup()


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    if cmd == "auth":
        if len(argv) < 3:
            print("Usage: python -m shorts auth <path to the client JSON from Google Cloud>")
            return 1
        from . import auth
        return auth.main(argv[2])
    cfg, y = settings.load()
    manifests, problems = load_manifests()
    if cmd == "run":
        rc = run(cfg, y, manifests, problems)
        span = str(y.get("backfill") or "").strip()
        if rc == 0 and span and not y.get("dry_run") and credentials_from_env():
            # Past batches still waiting (YouTube's daily limit stopped the first backfill). Normal Shorts
            # went first above; this only uses what is left of today's limit.
            backfill(cfg, y, manifests, problems, span, max_n=int(y.get("backfill_per_run", 12)))
        return rc
    if cmd == "validate":
        return validate(cfg, y, manifests, problems)
    if cmd == "plan":
        rest = argv[2:]
        if "--from" in rest:
            i = rest.index("--from")
            y["start_date"] = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
        n = int(rest[0]) if rest else 10
        show_plan(cfg, y, manifests, n=n, include_done=True)
        return 0
    if cmd == "titles":
        show_titles(y, manifests)
        return 0
    if cmd == "token-check":
        return token_check(cfg, y)
    if cmd == "backfill":
        return backfill(cfg, y, manifests, problems, argv[2] if len(argv) > 2 else "")
    if cmd == "test-copy":
        return test_copy(cfg, y, manifests, argv[2] if len(argv) > 2 else "")
    if cmd == "test-upload":
        return test_upload(cfg, y, manifests, problems, argv[2] if len(argv) > 2 else "")
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
