"""Posts every trial reel that is due and not yet posted. Safe to run again and again."""
from datetime import date, datetime, timedelta

from .common import (trigger_linkedin, trigger_pinterest, trigger_shorts, trigger_tiktok, trigger_x, FEED_KINDS, KINDS, batch_kind, key_date, key_kind, lane, lane_slot_times, local_tz, open_issue,
                     save_state, video_url)
from .graph import GraphError

OPEN = ("pending", "container")


def rotation(variant_ids, day):
    """Which variant goes in which slot. Shifts by one every day so no hook always gets the best time."""
    k = day.toordinal() % len(variant_ids)
    return variant_ids[k:] + variant_ids[:k]


def register_day(state, manifest, key=None):
    """key is the batch key (folder name). Defaults to post_date, the B-roll key."""
    d = key or manifest["post_date"]
    if d in state["days"]:
        return
    ids = [v["id"] for v in manifest["variants"]]
    state["days"][d] = {
        "reel": manifest["reel"],
        "kind": batch_kind(manifest),
        "order": rotation(ids, date.fromisoformat(key_date(d))),
        "audio": None,
        "variants": {i: {"status": "pending"} for i in ids},
        "results_done": False,
    }


def _rotation_start(post_date, n):
    """Where to start in the approved list for this day, so consecutive days get different tracks."""
    try:
        return date.fromisoformat(str(post_date)[-10:]).toordinal() % n
    except ValueError:
        return 0


def choose_audio(cfg, graph, post_date, log=print, refused=(), manifest=None, kind="broll"):
    """Picks ONE track for all versions of a reel, so the test stays fair.

    Order: config pin for this date, the manifest's audio_id, config pin for every reel, then trending.
    Tracks Instagram already refused for this reel are skipped.
    B-roll reels with an approved list (audio.approved_ids, set by Sajjad on 28 Nov 2026) only ever use
    tracks from that list: pins outside it are skipped, and instead of trending the robot rotates
    through the list by date. It never falls back to trending.
    """
    a = cfg["audio"]
    if not a.get("enabled", True):
        return {"id": None, "note": "audio turned off in config"}
    manifest = manifest or {}
    if kind == "broll":
        approved = [str(x) for x in (a.get("approved_ids") or []) if str(x).strip()]
    elif kind in FEED_KINDS:
        # Podcasts only ever use podcast.audio_ids (Pearl of Wisdom, picked by Sajjad on 10 Dec 2026), parables
        # only parable.audio_ids. Never trending.
        approved = lane(cfg, kind)["audio_ids"]
        if not approved:
            return {"id": None, "note": f"no track set in {kind}: audio_ids"}
    else:
        approved = []
    by_date = {str(k): str(v) for k, v in (a.get("pin_by_date") or {}).items()}
    pins = [(by_date.get(post_date), "pinned for this day in config", ""),
            (str(manifest.get("audio_id") or ""), "set in manifest", manifest.get("audio_title") or ""),
            (str(a.get("pin_audio_id") or ""), "pinned in config", "")]
    if approved:
        n = len(approved)
        start = _rotation_start(post_date, n)
        pins += [(approved[(start + i) % n], "approved list", "") for i in range(n)]
    for pin, note, title in pins:
        if not pin or pin in refused:
            continue
        if approved and pin not in approved:
            log(f"  track {pin} ({note}) is not on the approved list, skipped")
            continue
        try:
            info = graph.audio_info(pin)
        except GraphError as e:
            log(f"  could not look up chosen track {pin}: {e}")
            info = {"title": "", "artist": "", "type": ""}
        info.update(id=pin, note=note, pinned=True)
        info["title"] = info.get("title") or title or "(unknown)"
        if title:
            info["manifest_title"] = title
        return info
    if approved:
        return {"id": None, "note": "every track on the approved list was refused or skipped"}
    blocked_ids = {str(x) for x in a.get("block_ids") or []} | set(refused)
    blocked_words = [w.lower() for w in a.get("block_words") or []]
    first = a.get("prefer", "music")
    kinds = [first]
    if a.get("fallback_to_other_type", True):
        kinds.append("original_sound" if first == "music" else "music")
    for kind in kinds:
        try:
            tracks = graph.trending_audio(kind)
        except GraphError as e:
            log(f"  could not get trending {kind}: {e}")
            continue
        for rank, t in enumerate(tracks, 1):
            text = f"{t['title']} {t['artist']}".lower()
            if not t["id"] or t["id"] in blocked_ids or any(w in text for w in blocked_words):
                continue
            t["note"] = f"trending {kind}, rank {rank}"
            return t
    return {"id": None, "note": "no usable trending audio found"}


def audio_config(cfg, audio, kind="broll"):
    """Talking head keeps the voice (video_volume 100) under a quiet track (audio_volume 12)."""
    if not audio or not audio.get("id"):
        return None
    L = lane(cfg, kind)
    return {"audio_id": audio["id"],
            "audio_volume": L["audio_volume"],
            "video_volume": L["video_volume"]}


def _retry_key(kind):
    return {"broll": "audio_retry_after", "talking-head": "th_audio_retry_after"}.get(kind, f"{kind}_audio_retry_after")


LANE_TAGS = {"broll": "", "talking-head": "[talking head] ", "song": "[song] ", "podcast": "[podcast] ",
             "parable": "[parable] "}
APPROVED = ("Approved", "Scheduled")


# Words for each feed lane's messages: (name, Notion database name).
FEED_NAMES = {"podcast": ("podcast", "Podcasts"), "parable": ("parable", "Parables")}


def feed_gate(cfg, state, day, d, now, log=print, client=None, manifest=None):
    """A podcast or parable goes out only on its own date and only if its Notion row says Approved (or Scheduled).

    Returns "ok" (post it) or "waiting" (not now). On "ok" the day keeps the Notion caption (so edits made in
    Notion after the video was sent still count) and the freebie link, for the YouTube description too.
    A row already set to Posted means it went out by hand, so the robot never posts it again."""
    from . import notion as N
    dry = cfg.get("dry_run", True)
    kind = key_kind(d)
    name, db = FEED_NAMES.get(kind, (kind, kind))
    Name = name.capitalize()
    at = (lane(cfg, kind)["slots"] or ["its slot"])[0]
    today = now.astimezone(local_tz(cfg)).date().isoformat()
    open_ids = [i for i, v in day["variants"].items() if v["status"] in OPEN]
    if key_date(d) < today:
        for i in open_ids:
            day["variants"][i].update(status="skipped", skip_reason="not approved on its date")
        open_issue(f"{Name} {key_date(d)} was not posted",
                   f"The {name} '{day['reel']}' was due at {at} on {key_date(d)} but its Notion row was not "
                   "Approved that day, so the robot did not post it. To post it on another day, send it to the "
                   "robot again with the new date.", dry)
        return "waiting"
    lane_cfg = (cfg.get("notion") or {}).get(kind) or {}
    client = client if client is not None else N.make_client()
    if client is None or not lane_cfg.get("data_source"):
        if dry:
            log(f"[{kind}] (dry run) would check that the Notion row for {d} is Approved")
            return "ok"
        log(f"[{kind}] {d}: can't read Notion (NOTION_TOKEN or notion: {kind} missing), so not posting.")
        open_issue(f"{Name} robot can't read Notion",
                   f"The {name} lane only posts a {name} whose Notion row says Approved, and the robot could not "
                   f"read the {db} database (NOTION_TOKEN secret or notion: {kind}: data_source missing).", dry)
        return "waiting"
    try:
        rec = day.setdefault("notion", {})
        if not rec.get("page"):
            rec["page"] = N.find_row(client, lane_cfg, d, manifest)
        page = client.page(rec["page"])
        status = N._status_of(page)
        if status == (cfg.get("notion") or {}).get("posted_status", "Posted"):
            for i in open_ids:
                day["variants"][i].update(status="skipped", skip_reason="already posted (Notion says Posted)")
            log(f"[{kind}] {d}: Notion says Posted already (posted by hand?), so the robot leaves it.")
            return "waiting"
        if status not in APPROVED:
            log(f"[{kind}] {d}: Notion status is {status!r}, not Approved. Not posting.")
            open_issue(f"{Name} {key_date(d)} is waiting for approval",
                       f"'{day['reel']}' is due at {at} today but its Notion row says **{status}**. Set it to "
                       "**Approved** and the robot posts it within about 5 minutes (today only). "
                       f"Row: https://www.notion.so/{rec['page']}", dry)
            return "waiting"
        caption = N.page_caption(client, rec["page"])
        if caption and len(caption) <= 2200:
            day["caption"] = caption
        link = ((page.get("properties") or {}).get("Freebie link") or {}).get("url")
        if link:
            day["freebie_link"] = link
        log(f"[{kind}] {d}: Notion says {status}. Caption from "
            f"{'Notion' if day.get('caption') else 'the manifest'}.")
        return "ok"
    except Exception as e:  # noqa: BLE001 - never post on a failed check
        log(f"[{kind}] {d}: could not check Notion ({e}), so not posting. Trying again next run.")
        return "waiting"


def wake_time(nxt, now, nap_minutes):
    """When an awake run should look again: the next slot, or sooner (nap), whichever comes first.

    Short naps mean a batch, a config edit or a post-now request pushed while the robot waits
    is picked up within a few minutes instead of at the next slot."""
    return min(nxt, now + timedelta(minutes=nap_minutes))


def run(cfg, state, graph, manifests, now, log=print, checkpoint=None, post_now=()):
    dry = cfg.get("dry_run", True)
    tz = local_tz(cfg)
    today = now.astimezone(tz).date()
    if cfg.get("paused"):
        log("Paused in config.yml. Nothing posted.")
        return
    if state.get("paused_until") and today.isoformat() < state["paused_until"]:
        log(f"Daily limit was reached. Posting resumes on {state['paused_until']}.")
        return

    if not dry and not state.get("started_on"):
        state["started_on"] = today.isoformat()
    start = state.get("started_on") or today.isoformat()
    oldest = (today - timedelta(days=cfg.get("max_carry_days", 2))).isoformat()

    # 1. Add today's batches (and any recent ones) to the queue.
    for key, m in sorted(manifests.items()):
        if not lane(cfg, batch_kind(m)).get("enabled", True):
            continue
        if max(start, oldest) <= key_date(key) <= today.isoformat():
            register_day(state, m, key)

    # 2. Drop versions that waited too long.
    for d, day in state["days"].items():
        if key_date(d) < oldest:
            late = [i for i, v in day["variants"].items() if v["status"] in OPEN]
            for i in late:
                day["variants"][i]["status"] = "skipped"
            if late:
                open_issue(f"Skipped {len(late)} version(s) of {d}",
                           f"Versions {', '.join(late)} of '{day['reel']}' were not posted within "
                           f"{cfg.get('max_carry_days', 2)} days and were dropped. Results for this "
                           "day will compare only the versions that went out.", dry)

    # 3. Post-now requests: one version of the named batch goes out straight away, outside its slots.
    #    It counts towards that day, so the remaining versions keep their usual slots (nothing doubles).
    if _post_now(cfg, state, graph, manifests, now, today, log, checkpoint, post_now) == "stop":
        return

    # 4. Each kind of batch posts in its own slots. A problem in one lane never stops the other.
    for kind in KINDS:
        if _run_lane(cfg, state, graph, manifests, now, today, kind, log, checkpoint) == "stop":
            return


def _post_now(cfg, state, graph, manifests, now, today, log, checkpoint, requests):
    dry = cfg.get("dry_run", True)
    done = state.setdefault("post_now_done", [])
    for req in requests:
        rid, key = req["id"], req["batch"]
        if rid in done:
            continue
        day = state["days"].get(key)
        if day is None:
            if key in manifests and key_date(key) > today.isoformat():
                log(f"Post-now {rid}: {key} is a future day, waiting until its date.")
            else:
                log(f"Post-now {rid}: no batch {key} in the queue (missing manifest or too old). Ignored.")
                if not dry:
                    done.append(rid)
            continue
        open_ids = [i for i in day["order"] if day["variants"][i]["status"] in OPEN]
        # a half-finished upload goes first
        open_ids.sort(key=lambda i: day["variants"][i]["status"] != "container")
        if not open_ids:
            log(f"Post-now {rid}: every version of {key} is already posted or closed.")
            if not dry:
                done.append(rid)
            continue
        retry = state.get(_retry_key(day.get("kind", "broll")))
        if retry and now < datetime.fromisoformat(retry):
            log(f"Post-now {rid}: waiting for audio to work again (after {retry}).")
            continue
        if not dry:
            try:
                used, total = graph.publishing_limit()
                if used is not None and total and used >= total:
                    _limit_reached(state, today, "content_publishing_limit says the quota is used up", dry)
                    return "stop"
            except GraphError as e:
                log(f"  could not read the publishing allowance: {e}")
        log(f"Post-now {rid}: posting {key} variant {open_ids[0]} straight away.")
        result = post_one(cfg, state, graph, manifests, key, open_ids[0], now, log, checkpoint)
        if result == "limit":
            _limit_reached(state, today, day["variants"][open_ids[0]].get("error", ""), dry)
            return "stop"
        if result == "ok" and not dry:
            done.append(rid)
            save_state(state)
            if checkpoint and not checkpoint():
                return "stop"
    return None


def _run_lane(cfg, state, graph, manifests, now, today, kind, log, checkpoint):
    dry = cfg.get("dry_run", True)
    tz = local_tz(cfg)
    L = lane(cfg, kind)
    if not L.get("enabled", True) or not L["slots"]:
        return None
    tag = LANE_TAGS.get(kind, f"[{kind}] ")
    days = [d for d in sorted(state["days"]) if state["days"][d].get("kind", "broll") == kind]

    # How many posts are due right now in this lane?
    slots = lane_slot_times(cfg, kind, today, manifests)
    due = sum(1 for t in slots if t <= now)
    posted_today = sum(
        1 for d in days for v in state["days"][d]["variants"].values()
        if v.get("posted_at") and _local_date(v["posted_at"], tz) == today)
    todo = min(due - posted_today, int(cfg.get("max_posts_per_run", 2)))
    if todo <= 0:
        upcoming = [t for t in slots if t > now]
        when = upcoming[0].astimezone(tz).strftime("%H:%M") if upcoming else "tomorrow"
        log(f"{tag}Nothing due. {posted_today} posted today. Next slot: {when}.")
        return None

    queue = [(d, i) for d in days for i in state["days"][d]["order"]
             if state["days"][d]["variants"][i]["status"] in OPEN]
    # A half-finished upload from an earlier run goes first.
    queue.sort(key=lambda q: state["days"][q[0]]["variants"][q[1]]["status"] != "container")
    if not queue:
        if kind != "broll":
            # Talking-head and song days depend on filming, so an empty day is normal: no issue.
            log(f"{tag}Slot is due but there is no {kind} batch waiting.")
            return None
        log("Slot is due but the queue is empty. Has this week's batch been pushed?")
        if due and not any(key_date(d) == today.isoformat() for d in days):
            open_issue(f"No batch for {today}",
                       f"A slot was due on {today} but batches/{today}/manifest.json is missing. "
                       "See docs/BATCH_CONTRACT.md.", dry)
        return None

    # Audio is required and was refused recently: wait before trying again.
    retry = state.get(_retry_key(kind))
    if retry and now < datetime.fromisoformat(retry):
        log(f"{tag}Waiting for audio to work again. Next try after {retry}. Nothing posted.")
        return None

    # 4. Check the official daily allowance before posting.
    if not dry:
        try:
            used, total = graph.publishing_limit()
            log(f"Publishing allowance: {used} of {total} used in the last 24 h.")
            if used is not None and total and used >= total:
                _limit_reached(state, today, "content_publishing_limit says the quota is used up", dry)
                return "stop"
        except GraphError as e:
            log(f"  could not read the publishing allowance: {e}")

    for d, vid in queue[:todo]:
        result = post_one(cfg, state, graph, manifests, d, vid, now, log, checkpoint)
        if result == "limit":
            _limit_reached(state, today, state["days"][d]["variants"][vid].get("error", ""), dry)
            return "stop"
        if result in ("busy", "error", "audio", "waiting"):
            return None
        if not dry:
            save_state(state)
            if checkpoint and not checkpoint():
                log("  could not save this post to GitHub. Posting nothing more this run.")
                return "stop"
            if (kind == "podcast" and result == "ok"
                    and state["days"][d]["variants"][vid].get("status") == "posted"):
                # Saved to GitHub above, so the Shorts, TikTok, LinkedIn, X and Pinterest robots see the post:
                # start them now.
                if lane_cfg_trigger(cfg):
                    trigger_shorts(log)
                if tiktok_trigger(cfg):
                    trigger_tiktok(log)
                if linkedin_trigger(cfg):
                    trigger_linkedin(log)
                if x_trigger(cfg):
                    trigger_x(log)
                if pinterest_trigger(cfg):
                    trigger_pinterest(log)
    return None


def lane_cfg_trigger(cfg):
    return (bool(((cfg.get("youtube") or {}).get("podcast") or {}).get("enabled", True))
            and bool((cfg.get("youtube") or {}).get("enabled", True)))


def post_one(cfg, state, graph, manifests, d, vid, now, log=print, checkpoint=None):
    dry = cfg.get("dry_run", True)
    day = state["days"][d]
    rec = day["variants"][vid]
    manifest = manifests.get(d)
    if manifest is None:
        rec["status"], rec["error"] = "failed", "manifest removed"
        return "error"
    v = next(x for x in manifest["variants"] if x["id"] == vid)
    url = video_url(cfg, d, v["file"])
    slot_no = day["order"].index(vid) + 1

    if (day.get("kind") in FEED_KINDS and rec["status"] == "pending"
            and lane(cfg, day["kind"]).get("needs_approval", True)):
        gate = feed_gate(cfg, state, day, d, now, log, manifest=manifest)
        if not dry:
            save_state(state)
        if gate != "ok":
            return "waiting"
    caption = day.get("caption") or manifest["caption"]
    L = lane(cfg, day.get("kind", "broll"))
    adds_audio = L.get("audio", True)
    # strict_audio (parables): never posted without one of the lane's own tracks, whatever audio: says.
    required = adds_audio and ((cfg["audio"].get("required", True) and cfg["audio"].get("enabled", True))
                               or bool(L.get("strict_audio")))
    if day["audio"] is None and not adds_audio:
        # Song reels: the song in the video is the only sound, so no track is added.
        day["audio"] = {"id": None, "note": "own sound (song reel), no track added"}
        log(f"Audio for {d}: the video's own sound (song reel)")
        if not dry:
            save_state(state)
    if day["audio"] is None:
        audio = (choose_audio(cfg, graph, d, log, day.get("audio_refused", []), manifest, day.get("kind", "broll")) if graph
                 else {"id": manifest.get("audio_id"), "title": manifest.get("audio_title"),
                       "note": "set in manifest" if manifest.get("audio_id") else "no API in dry run"})
        log(f"Audio for {d}: {audio.get('title') or '-'} by {audio.get('artist') or '-'} "
            f"(id {audio.get('id')}, {audio['note']})")
        if required and not audio.get("id") and not dry:
            why = (f"No track to use ({audio['note']})." if L.get("strict_audio")
                   else f"No usable trending audio was found ({audio['note']}).")
            return _audio_blocked(state, now, d, why, dry)
        if not dry:
            day["audio"] = audio
            save_state(state)
    if dry:
        log(f"[DRY RUN] would post {d} variant {vid} (slot {slot_no}): {v['hook']!r} from {url}")
        return "ok"

    log(f"Posting {d} variant {vid} (slot {slot_no}): {v['hook']!r}")
    try:
        if rec["status"] == "container":
            code, _ = graph.container_status(rec["container_id"])
            if code in ("ERROR", "EXPIRED"):
                log(f"  old upload {code.lower()}, starting again")
                rec["status"] = "pending"
        if rec["status"] == "pending":
            status = None
            while status is None:
                try:
                    status = _upload(cfg, state, graph, rec, url, caption, day["audio"],
                                     day.get("kind", "broll"))
                except GraphError as e:
                    nobody_posted = all(x["status"] != "posted" for x in day["variants"].values())
                    track = day["audio"] or {}
                    if e.is_limit or not track.get("id"):
                        raise
                    if track.get("pinned") and nobody_posted:
                        # The chosen track (manifest or config) was refused: switch to trending now.
                        day.setdefault("audio_refused", []).append(track["id"])
                        new = choose_audio(cfg, graph, d, log, day["audio_refused"], manifest, day.get("kind", "broll"))
                        log(f"  chosen track {track['id']} was refused ({e}). "
                            f"Falling back to {new.get('title') or 'nothing'} ({new['note']}).")
                        open_issue(f"Chosen audio failed for {d}",
                                   f"Instagram refused the chosen track {track.get('title')!r} "
                                   + (f"(manifest calls it {track['manifest_title']!r}) "
                                      if track.get("manifest_title") else "")
                                   + f"(id {track['id']}, {track['note']}):\n\n```\n{e.message}\n```\n\n"
                                   f"Fell back to {new.get('title') or 'no track'} by {new.get('artist') or '-'} "
                                   f"(id {new.get('id')}, {new['note']}) for all versions of this reel.", dry)
                        if new.get("id"):
                            day["audio"] = new
                            save_state(state)
                            continue
                        if not required:
                            day["audio"] = new
                            continue
                        rec.update(status="pending", error=str(e))
                        rec.pop("container_id", None)
                        day["audio"] = None
                        return _audio_blocked(state, now, d, f"No usable trending audio was found ({new['note']}).",
                                              dry)
                    if required:
                        # Never post without audio. If nothing went out yet, try the next trending track
                        # later; otherwise keep the same track so every version still matches.
                        rec.update(status="pending", error=str(e))
                        rec.pop("container_id", None)
                        if nobody_posted:
                            day.setdefault("audio_refused", []).append(track["id"])
                            day["audio"] = None
                        return _audio_blocked(state, now, d, f"Instagram refused the upload with track "
                                              f"{track.get('title')!r} (id {track['id']}):\n\n```\n{e.message}\n```",
                                              dry)
                    if not nobody_posted:
                        raise
                    # Keep the test fair: the whole reel switches to no audio, not just this version.
                    log(f"  Instagram refused the upload with audio ({e}). This reel goes out without audio.")
                    open_issue("Trending audio is not attaching",
                               f"On {d} Instagram refused the upload with track {track.get('title')!r} "
                               f"(id {track['id']}):\n\n```\n{e.message}\n```\n\nAll versions of that reel "
                               "post without audio so the test stays fair. Each new reel tries audio again. "
                               "Close this issue once you have looked; it reopens if it happens again.", dry)
                    day["audio"] = {"id": None, "note": f"audio refused: {e.message}", "tried": track}
        else:
            status = graph.wait_for_container(rec["container_id"])
        if status == "IN_PROGRESS":
            log("  Instagram is still processing the video. Will finish on the next run.")
            return "busy"
        if status == "PUBLISHED":
            media_id = None  # posted by an earlier run that stopped before saving
        else:
            # Claim first: record the upload on GitHub before publishing, so any later run sees it and
            # finishes this same upload instead of making a second post.
            if checkpoint and not checkpoint():
                log("  could not save the upload to GitHub, so not publishing it now (avoids a duplicate).")
                return "busy"
            media_id = graph.publish(rec["container_id"])
    except GraphError as e:
        rec["error"] = str(e)
        if e.is_limit:
            return "limit"
        rec["attempts"] = rec.get("attempts", 0) + 1
        log(f"  failed (attempt {rec['attempts']}): {e}")
        if rec["attempts"] >= 3:
            rec["status"] = "failed"
            open_issue(f"Could not post {d} variant {vid}",
                       f"Tried 3 times. Last error:\n\n```\n{e}\n```\n\nThe robot moved on to the next "
                       f"version. Video link used: {url}", dry)
        save_state(state)
        return "error"

    rec.update(status="posted", media_id=media_id, posted_at=now.isoformat(), slot=slot_no)
    rec.pop("error", None)
    try:
        if media_id:
            rec["permalink"] = graph.media_info(media_id).get("permalink")
    except GraphError:
        pass
    log(f"  posted. media id {media_id}")
    return "ok"


def next_slot_with_work(cfg, state, manifests, now):
    """The next slot time (any lane), if something will be waiting to post then. Otherwise None."""
    tz = local_tz(cfg)
    today = now.astimezone(tz).date()
    upcoming = sorted(t for d in (today, today + timedelta(days=1)) for kind in KINDS
                      if lane(cfg, kind).get("enabled", True)
                      for t in lane_slot_times(cfg, kind, d, manifests) if t > now)
    if not upcoming:
        return None
    nxt = upcoming[0]
    slot_day = nxt.astimezone(tz).date().isoformat()
    queued = any(v["status"] in OPEN for day in state["days"].values() for v in day["variants"].values())
    new_batch = (any(key_date(k) == slot_day for k in manifests)
                 and slot_day >= (state.get("started_on") or slot_day))
    return nxt if queued or new_batch else None


def _audio_blocked(state, now, d, why, dry):
    """Audio is required but did not work: post nothing in this lane, try again in an hour."""
    kind = key_kind(d)
    state[_retry_key(kind)] = (now + timedelta(hours=1)).isoformat()
    if kind == "broll":
        open_issue("Trending audio is not attaching",
                   f"{why}\n\nOn {d} nothing was posted, because posting without audio is turned off "
                   "(`audio: required: true`). The robot tries again every hour, and the queue waits. "
                   "See 'Audio problems' in the README.", dry)
    elif kind == "podcast":
        open_issue("Podcast audio is not attaching",
                   f"{why}\n\nThe podcast {d} was not posted. Podcasts keep the voice on (video_volume 100) under "
                   "a quiet track from podcast: audio_ids in config.yml, and Instagram refused it. The robot tries "
                   "again every hour (today only). To post it by hand, download the video from its GitHub Release.",
                   dry)
    elif kind == "parable":
        open_issue("Parable audio is not attaching",
                   f"{why}\n\nThe parable {d} was not posted. A parable is only ever posted with a calm track from "
                   "parable: audio_ids in config.yml, quiet under the narration (never trending audio). If that list "
                   "is empty, add the track id Sajjad picked. The robot tries again every hour (today only). To post "
                   "it by hand, download the video from its GitHub Release.", dry)
    else:
        open_issue("Talking-head audio is not attaching",
                   f"{why}\n\nNothing from talking-head batch {d} was posted. Talking-head reels keep the "
                   "voice on (video_volume 100) under a quiet trending track (audio_volume 12), and Instagram "
                   "refused that. The robot tries again every hour and B-roll posting carries on as normal. "
                   "To post this day by hand instead, download its videos from the GitHub Release, post them "
                   "as trial reels in the app with one track at a low volume, and delete the batch folder.", dry)
    save_state(state)
    return "audio"


def _upload(cfg, state, graph, rec, url, caption, audio, kind="broll"):
    """Hands the video to Instagram and waits for it to be processed."""
    # Only "url" keeps the trial setting. Resumable uploads drop trial and audio (tested 2026-11-10).
    trial = None if lane(cfg, kind).get("feed") else cfg.get("graduation_strategy", "MANUAL")
    cid = graph.create_reel_container(url, caption, trial,
                                      audio_config(cfg, audio, kind), upload="url")
    rec.update(status="container", container_id=cid)
    save_state(state)
    return graph.wait_for_container(cid)


def _limit_reached(state, today, why, dry):
    """Stop for today and drop everything still waiting from today or earlier.
    Nothing carries over, so tomorrow's schedule starts clean on its own batches (rule set 18 Nov 2026)."""
    tomorrow = (today + timedelta(days=1)).isoformat()
    state["paused_until"] = tomorrow
    dropped = []
    for d, day in sorted(state["days"].items()):
        if key_date(d) > today.isoformat():
            continue
        for i, v in day["variants"].items():
            if v["status"] in OPEN:
                v["status"] = "skipped"
                v["skip_reason"] = "daily limit"
                dropped.append(f"{d} {i}")
    left = (f"These versions were dropped, not moved to tomorrow: {', '.join(dropped)}."
            if dropped else "Nothing else was waiting today.")
    open_issue(f"Daily limit reached on {today}",
               f"Instagram said the posting limit is reached ({why}).\n\nThe robot stopped for today. "
               f"{left} Tomorrow posts its own batches on the usual schedule. Instagram allows 10 trial "
               "reels a day, including ones posted by hand, so if this keeps happening, remove a slot "
               "in config.yml.", dry)
    if not dry:
        save_state(state)


def _local_date(iso, tz):
    return datetime.fromisoformat(iso).astimezone(tz).date()


def linkedin_trigger(cfg):
    li = cfg.get("linkedin") or {}
    return bool(li.get("enabled", False)) and bool((li.get("podcast") or {}).get("enabled", True))


def tiktok_trigger(cfg):
    t = cfg.get("tiktok") or {}
    return bool(t.get("enabled", False)) and bool((t.get("podcast") or {}).get("enabled", True))


def x_trigger(cfg):
    x = cfg.get("x") or {}
    return bool(x.get("enabled", False)) and bool((x.get("podcast") or {}).get("enabled", True))


def pinterest_trigger(cfg):
    p = cfg.get("pinterest") or {}
    return bool(p.get("enabled", False)) and bool((p.get("podcast") or {}).get("enabled", True))
