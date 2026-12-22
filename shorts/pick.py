"""Which batch goes to YouTube next, which version of it, and when.

ONE Short per batch, never all the hook versions, and only a version Instagram really posted:
- B-roll: the winner (or early leader) from results/<batch>.json, at youtube.broll.slot (18:00) on the day the
  results are written (trial + 3, 17:00). No results by trial + fallback_after_days: the first posted version.
- Talking head: the same, results at trial + 2 17:00, so it goes at 12:30 on trial + 3.
- Song: version A, at 19:15 on the trial date, once Instagram has posted it.
- Podcast: its only version (A), at 11:45 on its date, as soon as Instagram has posted it (the Instagram robot
  starts this robot right after posting).
A batch is never due before its lane's slot time on the day, so uploads land at the same time each day.
"""
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from reels.common import INSTAGRAM_ONLY_KINDS, ROOT, batch_kind, by_hand, key_date, local_tz
from reels.results import issue_due

from .settings import lane_settings

KIND_ORDER = {"broll": 0, "talking-head": 1, "song": 2, "podcast": 3, "parable": 4}
LANE_NAMES = {"broll": "B-roll", "talking-head": "talking head", "song": "song", "podcast": "podcast",
              "parable": "parable"}


@dataclass
class Decision:
    key: str
    kind: str
    status: str            # done | uploading | failed | due | waiting | skip
    variant: str = None
    reason: str = ""
    due_at: datetime = None

    @property
    def lane(self):
        return LANE_NAMES.get(self.kind, self.kind)


def slot_at(cfg, day, hhmm):
    h, m = (int(x) for x in str(hhmm).split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=local_tz(cfg)).astimezone(timezone.utc)


def first_slot_from(cfg, when, hhmm):
    """The first slot time at or after `when`."""
    day = when.astimezone(local_tz(cfg)).date()
    s = slot_at(cfg, day, hhmm)
    return s if s >= when else slot_at(cfg, day + timedelta(days=1), hhmm)


def results_report(key, root=ROOT):
    p = Path(root) / "results" / f"{key}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except ValueError:
        return None


def posted_ids(manifest, ig_day):
    """Versions Instagram really posted, in manifest order (A first)."""
    if by_hand(manifest):
        return [v["id"] for v in manifest.get("variants", [])]   # Instagram has it already (posted by hand)
    variants = (ig_day or {}).get("variants") or {}
    return [v["id"] for v in manifest.get("variants", []) if (variants.get(v["id"]) or {}).get("status") == "posted"]


def decide(cfg, y, key, manifest, ig_day, rec, now, root=ROOT):
    kind = batch_kind(manifest)
    L = lane_settings(y, kind)
    rec = rec or {}
    tz = local_tz(cfg)
    today = now.astimezone(tz).date()
    trial = date.fromisoformat(key_date(key))
    d = Decision(key, kind, "waiting", rec.get("variant"))

    if rec.get("video_id"):
        d.status, d.reason = "done", f"on YouTube: {rec.get('url')}"
        return d
    if rec.get("status") == "uploading":
        d.status, d.reason = "uploading", "an upload was started; the robot checks whether it arrived"
        return d
    if rec.get("status") == "failed":
        d.status, d.reason = "failed", "gave up after 3 tries (see the issue). Delete its entry in state/youtube.json to try again"
        return d
    if kind in INSTAGRAM_ONLY_KINDS:
        # Parables stay on Instagram for now: YouTube, TikTok, LinkedIn, X and Pinterest all decide here.
        d.status, d.reason = "skip", f"{d.lane}s are Instagram only for now"
        return d
    if ((manifest.get("youtube") or {}).get("skip")):
        d.status, d.reason = "skip", "the manifest says \"youtube\": {\"skip\": true}"
        return d
    if not L.get("enabled", True):
        d.status, d.reason = "skip", f"the {d.lane} lane is turned off in config.yml"
        return d
    if trial.isoformat() < str(y.get("start_date")):
        d.status, d.reason = "skip", f"trial date is before youtube start_date {y.get('start_date')}"
        return d
    if (today - trial).days > int(y.get("max_age_days", 10)):
        d.status, d.reason = "skip", f"older than {y.get('max_age_days')} days"
        return d

    posted = posted_ids(manifest, ig_day)
    ids = [v["id"] for v in manifest.get("variants", [])]
    pick = str(L.get("pick", "winner"))
    # A manifest may carry its own "slot" (HH:MM UK) for one reel, e.g. a hand-posted reel sent out now.
    hhmm = str(manifest.get("slot") or L.get("slot", "18:00"))
    if pick != "winner":
        d.variant = pick
        d.due_at = slot_at(cfg, trial, hhmm)
        if pick not in ids:
            d.status, d.reason = "skip", f"version {pick} is not in this batch"
            return d
        if pick not in posted:
            st = ((ig_day or {}).get("variants", {}).get(pick) or {}).get("status", "not started")
            if st in ("skipped", "failed"):
                d.status, d.reason = "skip", f"version {pick} was not posted on Instagram ({st})"
            else:
                d.reason = f"waiting for Instagram to post version {pick}"
            return d
        d.reason = f"version {pick} (set in config)"
    else:
        results_at = issue_due(cfg, key)
        d.due_at = first_slot_from(cfg, results_at, hhmm)
        fallback_at = max(d.due_at, slot_at(cfg, trial + timedelta(days=int(y.get("fallback_after_days", 5))), hhmm))
        report = results_report(key, root)
        winner = (report or {}).get("winner")
        if report and winner in posted:
            d.variant = winner
            d.reason = ("winner" if report.get("trusted") else "early leader (not trusted yet)") + " from Instagram results"
        elif now >= fallback_at and posted:
            d.variant, d.due_at = posted[0], fallback_at
            d.reason = (f"no usable results by trial + {y.get('fallback_after_days')} days, "
                        f"so the first version Instagram posted")
        else:
            d.variant = None
            if report and not posted:
                d.status, d.reason = "skip", "no version was posted on Instagram"
            elif not posted:
                d.reason = "waiting for Instagram to post this batch"
            else:
                local = results_at.astimezone(tz).strftime("%d %b %H:%M")
                d.reason = f"waiting for Instagram results ({local} UK)"
            return d
    # Due once its first slot has come, and never before the lane's slot time on the day itself.
    # (Catch-up of batches Instagram already has from earlier days: no need to wait for today's slot.)
    if now >= d.due_at and (now >= slot_at(cfg, today, hhmm) or (by_hand(manifest) and trial < today)):
        d.status = "due"
    else:
        d.status = "waiting"
        if now >= d.due_at:
            d.due_at = slot_at(cfg, today, hhmm)
    return d


def plan(cfg, y, manifests, ig_state, ystate, now, root=ROOT):
    """A decision for every batch, oldest first."""
    out = []
    for key, m in manifests.items():
        out.append(decide(cfg, y, key, m, (ig_state.get("days") or {}).get(key),
                          (ystate.get("batches") or {}).get(key), now, root))
    out.sort(key=lambda d: (key_date(d.key), KIND_ORDER.get(d.kind, 9), d.key))
    return out
