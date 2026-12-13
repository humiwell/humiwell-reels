"""The TikTok robot.  python -m tiktok <command>

  run                 one robot run (what GitHub does every hour, and right after a podcast posts on Instagram)
  plan [N]            the next N batches: lane, version, reason, time
  check               the Zernio key, the TikTok account and what TikTok allows it (read-only)
  sounds [GB]         calm-looking tracks from TikTok's Commercial Music Library (clip ids for config.yml)
  preview <batch>     ask TikTok (through Zernio's dryRun) whether that batch could post now; posts nothing
  draft <batch>       send that batch's video to the Humiwell TikTok inbox as a DRAFT (nothing is published)
  post-now <batch>    post that batch to TikTok NOW (public), through the normal robot path (state, never twice)

Secret: ZERNIO_API_KEY. Settings: the tiktok: block in config.yml. See docs/TIKTOK.md.
"""
import sys

from reels.common import load_manifests, load_state, local_tz, now_utc

from . import settings, store
from .robot import Robot
from .zernio import Zernio, ZernioError, key_from_env

CALM = ("EASY_LISTENING", "NEW_AGE", "CHILL_BEATS", "JAZZ", "ALL", "CLASSICAL", "AMBIENT", "PIANO")


def make_zernio():
    key = key_from_env()
    return Zernio(key) if key else None


def _when(cfg, dt):
    return dt.astimezone(local_tz(cfg)).strftime("%a %d %b %H:%M") if dt else "-"


def show_plan(cfg, t, manifests, n=10, log=print):
    now = now_utc()
    robot = Robot(cfg, t, None, manifests, load_state(), store.load(), now, log=log)
    ds = [d for d in robot.plan() if d.status != "skip"][:n]
    log(f"TikTok plan at {_when(cfg, now)} UK | dry_run={t.get('dry_run')} | start_date={t.get('start_date')}")
    log(f"{'batch':<16} {'lane':<13} {'status':<9} {'ver':<4} {'when (UK)':<17} reason")
    for d in ds:
        log(f"{d.key:<16} {d.lane:<13} {d.status:<9} {d.variant or '?':<4} {_when(cfg, d.due_at):<17} {d.reason}")
    return 0


def run(cfg, t, manifests, problems, log=print):
    now = now_utc()
    log(f"TikTok robot run at {now.isoformat()} | dry_run={t.get('dry_run')}")
    if not t.get("enabled", True):
        log("TikTok is turned off in config.yml (tiktok: enabled: false). Nothing to do.")
        return 0
    bad = settings.problems(t)
    for p in problems + bad:
        log(f"Note: {p}")
    if bad:
        log("Fix the tiktok: settings in config.yml first. Nothing posted.")
        return 0
    z = make_zernio()
    if z is None:
        log("TikTok not connected yet (the ZERNIO_API_KEY secret is not set). Nothing posted.")
        return 0
    from reels.notion import client_for
    return Robot(cfg, t, z, manifests, load_state(), store.load(), now, log=log,
                 notion_client=client_for(cfg)).run()


def check(t, log=print):
    z = make_zernio()
    if z is None:
        log("ZERNIO_API_KEY is not set.")
        return 1
    try:
        for a in z.tiktok_accounts():
            log(f"TikTok @{a.get('username')} | id {a['_id']} | active {a.get('isActive')} | "
                f"{(a.get('metadata') or {}).get('apiFlavor', '?')} connection")
            info = z.creator_info(a["_id"])
            log(f"  privacy levels: {[p['value'] for p in info.get('privacyLevels', [])]} | "
                f"can post more: {(info.get('creator') or {}).get('canPostMore')}")
    except ZernioError as e:
        log(f"Zernio said: {e}")
        return 1
    return 0


def sounds(t, country="GB", log=print):
    z = make_zernio()
    acc = next((a for a in z.tiktok_accounts() if a.get("username") == t.get("username")), None)
    for tr in z.commercial_music(acc["_id"], country):
        if set(tr.get("genres") or []) & set(CALM):
            clip = tr.get("clip") or {}
            log(f"{clip.get('id') or tr['id']:<21} {clip.get('durationSec') or tr.get('durationSec'):>4}s  "
                f"{tr['name'][:45]} | {tr.get('artist', '')[:25]} | {', '.join(tr.get('genres') or [])}")
    return 0


def one_batch(cfg, t, manifests, key, mode, log=print):
    """preview (dryRun) or draft (TikTok inbox) for one batch, outside the robot's state."""
    if key not in manifests:
        log(f"No batch called {key!r}.")
        return 1
    z = make_zernio()
    m = manifests[key]
    robot = Robot(cfg, dict(t, start_date="2000-01-01", max_age_days=100000), z, {key: m}, load_state(),
                  store.empty(), now_utc(), log=log)
    if robot.check_account() is False:
        return 1
    from shorts.pick import Decision
    from reels.common import batch_kind
    from .robot import pick_sound
    from .settings import lane_settings
    kind = batch_kind(m)
    L = lane_settings(t, kind)
    variant = str(L.get("pick", "A")) if L.get("pick") != "winner" else m["variants"][0]["id"]
    d = Decision(key, kind, "due", variant, "test")
    sound = pick_sound(L.get("sounds"), key) if L.get("music") == "sound" else None
    body = robot.build_request(d, L, sound)
    body.pop("scheduledFor", None)
    body.pop("publishNow", None)
    if mode == "preview":
        body["dryRun"] = True
    else:
        body["publishNow"] = True
        body["tiktokSettings"] = dict(body["tiktokSettings"], draft=True)
    log(f"{mode.upper()} of {key} version {variant}: {body['mediaItems'][0]['url']}")
    log("caption:\n  " + body["content"].replace("\n", "\n  "))
    try:
        out = z.create_post(body, f"hw-tt-{mode}-{key}-{variant}-{now_utc().strftime('%Y%m%d%H%M')}")
    except ZernioError as e:
        log(f"Zernio said: {e}")
        return 1
    log(f"Zernio answered: {out}")
    return 0


def post_now(cfg, t, manifests, key, log=print):
    """Posts one batch now, public, through the robot (claim, Idempotency-Key, state). Ignores slot times."""
    from reels.common import batch_kind
    from shorts.pick import Decision
    from .robot import choose_variant, pick_sound
    from .settings import lane_settings
    if key not in manifests:
        log(f"No batch called {key!r}.")
        return 1
    st = store.load()
    if (st["batches"].get(key) or {}).get("post_id"):
        log(f"{key} is already on TikTok ({st['batches'][key].get('url') or st['batches'][key]['post_id']}).")
        return 1
    m = manifests[key]
    ig = load_state()
    variant, why = choose_variant(t, key, m, (ig.get("days") or {}).get(key))
    if not variant:
        log(f"{key}: nothing to post ({why}).")
        return 1
    robot = Robot(cfg, dict(t, dry_run=False), make_zernio(), manifests, ig, st, now_utc(), log=log)
    if robot.check_account() is False:
        return 1
    kind = batch_kind(m)
    L = lane_settings(t, kind)
    sound = pick_sound(L.get("sounds"), key) if L.get("music") == "sound" else None
    if L.get("music") == "sound" and not sound:
        log(f"{key}: no sound set for this lane. Not posting silent.")
        return 1
    result = robot._post(Decision(key, kind, "due", variant, f"posted by hand ({why})"), L, sound)
    rec = st["batches"].get(key) or {}
    log(f"Result: {result} | {rec.get('url') or rec.get('post_id')}")
    return 0 if result in ("posted", "publishing", "scheduled") else 1


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    cfg, t = settings.load()
    manifests, problems = load_manifests()
    if cmd == "run":
        return run(cfg, t, manifests, problems)
    if cmd == "plan":
        return show_plan(cfg, t, manifests, int(argv[2]) if len(argv) > 2 else 10)
    if cmd == "check":
        return check(t)
    if cmd == "sounds":
        return sounds(t, argv[2] if len(argv) > 2 else "GB")
    if cmd == "post-now":
        return post_now(cfg, t, manifests, argv[2] if len(argv) > 2 else "")
    if cmd in ("preview", "draft"):
        return one_batch(cfg, t, manifests, argv[2] if len(argv) > 2 else "", cmd)
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
