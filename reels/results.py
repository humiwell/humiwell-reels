"""At 17:00 UK a few days after a trial date (3 for B-roll, 2 for talking head and song), pulls the numbers
and names a winner (or, for a one-version song reel, posts its scorecard)."""
import csv
import json
from datetime import date, datetime, timedelta

from .common import FEED_KINDS, ROOT, key_date, key_kind, lane, local_tz, open_issue, save_state
from .graph import GraphError

METRICS = ["reach", "views", "ig_reels_avg_watch_time", "shares", "saved", "likes",
           "comments", "reels_skip_rate", "total_interactions", "follows"]
CSV_COLUMNS = ["post_date", "reel", "variant", "lever", "hook", "slot", "posted_at",
               "audio_title", "audio_artist", "audio_id", "length_s", "reach", "views",
               "avg_watch_s", "watch_pct", "shares", "saved", "likes", "comments", "follows",
               "skip_rate", "sends_per_1k", "saves_per_1k", "follows_per_1k", "rank", "winner"]


def per_1k(x, reach):
    if x is None or not reach:
        return None
    return round(x * 1000 / reach, 1)


def score(variant, numbers, unit):
    reach = numbers.get("reach") or 0
    avg = numbers.get("ig_reels_avg_watch_time")
    avg_s = None if avg is None else (avg / 1000 if unit == "ms" else float(avg))
    length = float(variant["length_s"])
    return {
        "reach": reach,
        "views": numbers.get("views"),
        "avg_watch_s": None if avg_s is None else round(avg_s, 2),
        "watch_pct": None if avg_s is None else round(100 * avg_s / length, 1),
        "shares": numbers.get("shares"),
        "saved": numbers.get("saved"),
        "likes": numbers.get("likes"),
        "comments": numbers.get("comments"),
        "follows": numbers.get("follows"),
        "skip_rate": numbers.get("reels_skip_rate"),
        "sends_per_1k": per_1k(numbers.get("shares"), reach),
        "saves_per_1k": per_1k(numbers.get("saved"), reach),
        "follows_per_1k": per_1k(numbers.get("follows"), reach),
    }


def rank(rows):
    """Best first: highest watch %, then most sends per 1,000 reach."""
    return sorted(rows, key=lambda r: (r["watch_pct"] if r["watch_pct"] is not None else -1,
                                       r["sends_per_1k"] if r["sends_per_1k"] is not None else -1),
                  reverse=True)


def verdict(ranked, min_reach, min_gap):
    if len(ranked) < 2:
        return False, "Only one version has numbers, so there is nothing to compare."
    a, b = ranked[0], ranked[1]
    if a["reach"] < min_reach or b["reach"] < min_reach:
        return False, (f"Not trusted yet: the top two reached {a['reach']} and {b['reach']} people "
                       f"(both need {min_reach}+).")
    gap = (a["watch_pct"] or 0) - (b["watch_pct"] or 0)
    if gap < min_gap:
        return False, f"Not trusted: the watch % lead is only {gap:.1f} points (needs {min_gap}+)."
    return True, f"Trusted: {gap:.1f} point watch % lead, both with {min_reach}+ reach."


def issue_due(cfg, key):
    """When the winner issue is due: issue_time (UK), issue_days_after days after the trial date.

    key is the batch key, for example 2026-11-16 (B-roll) or th-2026-11-16 (talking head)."""
    r_cfg = cfg["results"]
    day = date.fromisoformat(key_date(key)) + timedelta(days=lane(cfg, key_kind(key))["issue_days_after"])
    h, m = (int(x) for x in str(r_cfg.get("issue_time", "17:00")).split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=local_tz(cfg))


def run(cfg, state, graph, manifests, now, log=print):
    """Writes the results reports that are due. Returns the batch keys it wrote."""
    dry = cfg.get("dry_run", True)
    written = []
    for d, day in sorted(state["days"].items()):
        if day.get("results_done"):
            continue
        if now < issue_due(cfg, d):
            continue
        # Uses whatever has been posted by now; versions still waiting are listed as not posted.
        posted = [v for v in day["variants"].values() if v["status"] == "posted"]
        if not posted:
            day["results_done"] = True
            continue
        log(f"Results for {d}:")
        try:
            report = build_report(cfg, d, day, manifests.get(d), graph)
        except GraphError as e:
            log(f"  could not read insights yet: {e}")
            continue
        write_report(d, report)
        written.append(d)
        if key_kind(d) not in FEED_KINDS:   # podcasts and parables go straight to the feed: nothing to decide, no issue
            title, body = issue_text(report)
            open_issue(title, body, dry, labels=("robot", "results"))
        day["results_done"] = True
        save_state(state)
    return written


def build_report(cfg, d, day, manifest, graph):
    r_cfg = cfg["results"]
    unit = r_cfg.get("avg_watch_time_unit", "ms")
    variants = {v["id"]: v for v in (manifest or {}).get("variants", [])}
    rows = []
    for vid, rec in day["variants"].items():
        if rec["status"] != "posted" or not rec.get("media_id"):
            continue
        v = variants.get(vid, {"id": vid, "lever": "", "hook": "", "length_s": 10})
        numbers = graph.insights(rec["media_id"], METRICS)
        if not rec.get("permalink"):
            try:
                rec["permalink"] = graph.media_info(rec["media_id"]).get("permalink")
            except GraphError:
                pass
        row = {"variant": vid, "lever": v.get("lever", ""), "hook": v.get("hook", ""),
               "length_s": v["length_s"], "slot": rec.get("slot"), "posted_at": rec["posted_at"],
               "media_id": rec["media_id"], "permalink": rec.get("permalink"), "raw": numbers}
        row.update(score(v, numbers, unit))
        rows.append(row)
    ranked = rank(rows)
    for i, row in enumerate(ranked, 1):
        row["rank"] = i
    trusted, why = verdict(ranked, int(r_cfg.get("min_reach", 150)), float(r_cfg.get("min_gap_points", 10)))
    audio = day.get("audio") or {}
    return {"post_date": key_date(d), "key": d, "kind": key_kind(d), "reel": day["reel"], "audio": audio, "winner": ranked[0]["variant"] if ranked else None,
            "trusted": trusted, "why": why, "variants": ranked,
            "not_posted": [k for k, v in day["variants"].items() if v["status"] != "posted"]}


def write_report(d, report):
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / f"{d}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    csv_path = ROOT / "results.csv"
    new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        for row in report["variants"]:
            w.writerow({**row, "post_date": d, "reel": report["reel"],  # d is the batch key (th- for talking head)
                        "audio_title": report["audio"].get("title"),
                        "audio_artist": report["audio"].get("artist"),
                        "audio_id": report["audio"].get("id"),
                        "winner": row["variant"] == report["winner"]})


def _fmt(x, suffix=""):
    return "n/a" if x is None else f"{x}{suffix}"


def song_issue_text(report):
    """A song reel has one version, so the issue is a short scorecard instead of a winner."""
    r = report["variants"][0]
    title = (f"Song results {report['post_date']} ({report['reel']}): "
             f"{r['reach']} reached, {_fmt(r['watch_pct'], '%')} watched")
    link = r.get("permalink") or "(link not available, find it in the app)"
    lines = [f"## Song reel: {link}", "",
             "| Reach | Views | Watch % | Avg watch (s) | Sends/1k | Saves/1k | Likes |",
             "|---|---|---|---|---|---|---|",
             f"| {r['reach']} | {_fmt(r['views'])} | {_fmt(r['watch_pct'], '%')} | {_fmt(r['avg_watch_s'])} | "
             f"{_fmt(r['sends_per_1k'])} | {_fmt(r['saves_per_1k'])} | {_fmt(r['likes'])} |", "",
             "**What to do:** if the numbers look good, open this trial reel in Instagram and tap "
             "*Share to followers*. Then close this issue."]
    return title, "\n".join(lines)


def issue_text(report):
    if report.get("kind") == "song" and len(report["variants"]) == 1:
        return song_issue_text(report)
    w = report["winner"]
    status = "winner" if report["trusted"] else "early leader (not trusted yet)"
    what = {"talking-head": "Talking head results", "song": "Song results"}.get(report.get("kind"), "Results")
    title = f"{what} {report['post_date']} ({report['reel']}): variant {w} is the {status}"
    top = report["variants"][0] if report["variants"] else {}
    # The winner's link comes first so it can be tapped straight from a phone.
    link = top.get("permalink") or "(link not available, find variant " + str(w) + " in the app)"
    lines = [f"## Winner: {link}", "",
             f"**{report['why']}**", "",
             f"Audio: {report['audio'].get('title') or 'none'} by {report['audio'].get('artist') or '-'}", "",
             "| Rank | Variant | Lever | Hook | Reach | Watch % | Sends/1k | Saves/1k | Follows/1k |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in report["variants"]:
        lines.append(f"| {r['rank']} | {r['variant']} | {r['lever']} | {r['hook']} | {r['reach']} | "
                     f"{_fmt(r['watch_pct'], '%')} | {_fmt(r['sends_per_1k'])} | {_fmt(r['saves_per_1k'])} | "
                     f"{_fmt(r['follows_per_1k'])} |")
    if report["not_posted"]:
        lines += ["", f"Not posted: {', '.join(report['not_posted'])}"]
    lines += ["", "**What to do:** open Instagram, find this trial reel"
              + (f" ({top['permalink']})" if top.get("permalink") else "")
              + " and tap *Share to followers* if you are happy with it. Then close this issue."]
    return title, "\n".join(lines)


def snapshot(state, graph, log=print):
    """Read-only: prints today's insights for every posted version as 'SNAP {json}' lines. Saves nothing."""
    for d, day in sorted(state["days"].items()):
        for vid, rec in sorted(day["variants"].items()):
            if not rec.get("media_id") or rec.get("status") != "posted":
                continue
            row = {"day": d, "variant": vid, "media_id": rec["media_id"], "posted_at": rec.get("posted_at"),
                   "permalink": rec.get("permalink")}
            try:
                row["numbers"] = graph.insights(rec["media_id"], METRICS)
            except GraphError as e:
                row["error"] = str(e)
            log("SNAP " + json.dumps(row))
