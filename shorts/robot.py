"""One run of the Shorts robot. Safe to run again and again: a batch that has a YouTube video id never uploads again.

Order of a run:
1. Sign in and check it is the right channel.
2. Check Shorts uploaded earlier finished processing (rejected or failed -> issue).
3. Finish any upload a crashed run left half done (find it on the channel by its hidden marker tag).
4. Save numbers for Shorts that are results_days_after days old.
5. Put the Short's link in the Notion row (if the database has a "YouTube" link property).
6. Upload at most ONE due Short, oldest first.

Never-twice protocol for step 6: mark the batch "uploading" and save that to GitHub first (no save, no upload),
upload with a hidden marker tag, then save the video id. A later run that finds "uploading" looks for the
marker on the channel: found = adopt it, not found after 30 minutes = try again, 3 tries then give up with an issue.
"""
import csv
import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from reels.common import key_kind, local_tz, open_issue, video_url

from . import pick, store, text
from .media import pick_track
from .settings import LANE_KEYS, lane_settings
from .youtube import YouTubeError

PACIFIC = ZoneInfo("America/Los_Angeles")
CSV_COLUMNS = ["key", "lane", "variant", "video_id", "url", "uploaded_at", "checked_at", "views", "likes", "comments",
               "music", "title"]


def next_quota_reset(now):
    """YouTube's daily quota resets at midnight Pacific time (08:00 UK most of the year)."""
    local = now.astimezone(PACIFIC)
    nxt = datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=PACIFIC)
    return nxt.astimezone(timezone.utc)


class Robot:
    def __init__(self, cfg, y, yt, manifests, ig_state, ystate, now, media=None, notion_client=None,
                 sync=store.git_sync, save=store.save, log=print, root=None):
        self.cfg, self.y, self.yt = cfg, y, yt
        self.manifests, self.ig_state, self.state = manifests, ig_state, ystate
        self.now, self.media, self.notion = now, media, notion_client
        self._sync, self._save, self.log = sync, save, log
        self.root = root or store.ROOT
        self.dry = bool(y.get("dry_run", True))

    # ---- helpers -------------------------------------------------------------
    def persist(self, message="Shorts robot: update state"):
        """Saves state locally and to GitHub. In dry run nothing is saved."""
        if self.dry:
            return True
        self._save(self.state)
        return self._sync(message)

    def issue_once(self, title, body):
        """Opens an issue the first time only (remembered in state), so it doesn't reopen every hour."""
        if title in self.state["issues"]:
            return
        open_issue(title, body, self.dry, labels=("robot", "youtube"))
        if not self.dry:
            self.state["issues"][title] = self.now.isoformat()

    def recs(self, status=None):
        for key, rec in sorted(self.state["batches"].items()):
            if status is None or rec.get("status") == status:
                yield key, rec

    # ---- 1. sign-in --------------------------------------------------------------
    def check_channel(self):
        try:
            ch = self.yt.my_channel()
        except YouTubeError as e:
            if e.is_auth:
                self.log(f"YouTube sign-in no longer works ({e.reason}). Nothing uploaded.")
                self.issue_once("YouTube sign-in needs redoing",
                                "The Shorts robot could not sign in to YouTube "
                                f"(`{e.reason}`: {e.message}).\n\nThis happens if the access was removed or the "
                                "Google password changed. Redo the sign-in on the laptop: "
                                "`python -m shorts auth <client json>` (see docs/YOUTUBE.md, step 6). "
                                "Then close this issue.")
                self.persist()
            else:
                self.log(f"Could not reach YouTube: {e}. Trying again next run.")
            return False
        self.state["issues"].pop("YouTube sign-in needs redoing", None)
        want = str(self.y.get("channel_id") or "")
        self.log(f"Signed in to YouTube channel {ch['title']!r} ({ch['id']}).")
        if want and ch["id"] != want:
            self.log(f"That is not the channel in config.yml ({want}). Nothing uploaded.")
            self.issue_once("YouTube channel does not match",
                            f"The Shorts robot is signed in to {ch['title']!r} ({ch['id']}), but config.yml says "
                            f"`channel_id: {want}`. Nothing is uploaded until they match. Either fix channel_id "
                            "or redo the sign-in with the right channel (docs/YOUTUBE.md, step 6).")
            self.persist()
            return False
        self.state["channel"] = {"id": ch["id"], "title": ch["title"]}
        return True

    # ---- 2. processing ---------------------------------------------------------
    def check_processing(self):
        todo = [(k, r) for k, r in self.recs("uploaded") if not r.get("processed")]
        if not todo:
            return
        try:
            items = {v["id"]: v for v in self.yt.videos([r["video_id"] for _, r in todo], "status")}
        except YouTubeError as e:
            self.log(f"Could not check processing: {e}")
            return
        for key, rec in todo:
            v = items.get(rec["video_id"])
            if v is None:
                self.log(f"{key}: video {rec['video_id']} is not on YouTube any more (deleted?).")
                rec.update(processed=True, upload_status="missing")
                continue
            st = v.get("status", {})
            rec["upload_status"] = st.get("uploadStatus")
            rec["privacy"] = st.get("privacyStatus")
            if st.get("uploadStatus") == "processed":
                rec["processed"] = True
                self.log(f"{key}: processed, {st.get('privacyStatus')}: {rec.get('url')}")
            elif st.get("uploadStatus") in ("rejected", "failed", "deleted"):
                rec["processed"] = True
                why = st.get("rejectionReason") or st.get("failureReason") or "no reason given"
                self.issue_once(f"YouTube {st['uploadStatus']} the Short for {key}",
                                f"YouTube says the Short for {key} (version {rec.get('variant')}) was "
                                f"**{st['uploadStatus']}**: `{why}`.\n\n{rec.get('url')}\n\n"
                                "The robot does not upload this batch again. Look at it in YouTube Studio.")
            else:
                self.log(f"{key}: still processing on YouTube ({st.get('uploadStatus')}).")

    # ---- 3. crash recovery -------------------------------------------------------
    def recover(self):
        for key, rec in list(self.recs("uploading")):
            try:
                vid = self.yt.find_marker(rec["marker"])
            except YouTubeError as e:
                self.log(f"{key}: could not look for the half-finished upload: {e}")
                continue
            if vid:
                self.log(f"{key}: found the upload from an earlier run on the channel ({vid}). Keeping it.")
                self._uploaded(key, rec, vid, adopted=True)
                self.persist(f"Shorts robot: {key} on YouTube")
                continue
            claimed = datetime.fromisoformat(rec["claimed_at"])
            if self.now - claimed < timedelta(minutes=int(self.y.get("recover_after_minutes", 30))):
                self.log(f"{key}: an upload was started at {rec['claimed_at']} and is not on the channel yet. "
                         "Checking again next run.")
                continue
            if rec.get("attempts", 0) >= int(self.y.get("max_attempts", 3)):
                self._give_up(key, rec, rec.get("error") or "the upload never arrived on the channel")
            else:
                self.log(f"{key}: the upload from {rec['claimed_at']} never arrived. It will be tried again.")
                rec["status"] = "pending"
            self.persist()

    def _give_up(self, key, rec, why):
        rec["status"] = "failed"
        self.log(f"{key}: gave up after {rec.get('attempts')} tries: {why}")
        self.issue_once(f"YouTube upload failed for {key}",
                        f"The Shorts robot tried {rec.get('attempts')} times to upload version {rec.get('variant')} "
                        f"of {key} and gave up. Last problem:\n\n```\n{why}\n```\n\nCheck YouTube Studio first: "
                        f"if a Short with the hidden tag `{rec.get('marker')}` is there, nothing else is needed. "
                        "To try again, delete this batch's entry from state/youtube.json.")

    def _uploaded(self, key, rec, video_id, adopted=False):
        rec.update(status="uploaded", video_id=video_id, url=f"https://youtube.com/shorts/{video_id}",
                   uploaded_at=rec.get("uploaded_at") or self.now.isoformat())
        rec.pop("error", None)
        if adopted:
            rec["adopted"] = True

    # ---- 4. results ------------------------------------------------------------
    def collect_results(self):
        days = int(self.y.get("results_days_after", 2))
        todo = [(k, r) for k, r in self.recs("uploaded") if not r.get("results_done")
                and self.now >= datetime.fromisoformat(r["uploaded_at"]) + timedelta(days=days)]
        if not todo:
            return
        try:
            items = {v["id"]: v for v in self.yt.videos([r["video_id"] for _, r in todo], "statistics")}
        except YouTubeError as e:
            self.log(f"Could not read YouTube numbers: {e}")
            return
        for key, rec in todo:
            stats = (items.get(rec["video_id"]) or {}).get("statistics", {})
            row = {"key": key, "lane": pick.LANE_NAMES.get(key_kind(key)), "variant": rec.get("variant"),
                   "video_id": rec["video_id"], "url": rec.get("url"), "uploaded_at": rec.get("uploaded_at"),
                   "checked_at": self.now.isoformat(), "views": _int(stats.get("viewCount")),
                   "likes": _int(stats.get("likeCount")), "comments": _int(stats.get("commentCount")),
                   "music": (rec.get("music") or {}).get("track"), "title": rec.get("title")}
            self.log(f"{key}: {row['views']} views, {row['likes']} likes, {row['comments']} comments after {days} days.")
            rec["results_done"] = True
            if self.dry:
                continue
            out = self.root / "results" / "youtube"
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{key}.json").write_text(json.dumps({**row, "raw": stats}, indent=2) + "\n", encoding="utf-8")
            csv_path = self.root / "results" / "youtube.csv"
            new = not csv_path.exists()
            with csv_path.open("a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
                if new:
                    w.writeheader()
                w.writerow(row)
        self.persist("Shorts robot: results")

    # ---- 5. Notion --------------------------------------------------------------
    def update_notion(self):
        if self.notion is None:
            return
        from reels import notion as N
        n_cfg = self.cfg.get("notion") or {}
        recent = self.now - timedelta(days=14)
        for key, rec in self.recs("uploaded"):
            if (rec.get("notion") or {}).get("done") or datetime.fromisoformat(rec["uploaded_at"]) < recent:
                continue
            lane_cfg = n_cfg.get(LANE_KEYS.get(key_kind(key), ""), {})
            if not lane_cfg.get("data_source"):
                continue
            try:
                schema = self.notion.schema(lane_cfg["data_source"])
                props = N.props_for(schema, {"YouTube": rec["url"]})
                if "YouTube" not in props:
                    continue        # no "YouTube" link property in that database: skip quietly
                page = (self.ig_state.get("days", {}).get(key, {}).get("notion") or {}).get("page") \
                    or N.find_row(self.notion, lane_cfg, key, self.manifests.get(key))
                if self.dry:
                    self.log(f"Notion (dry run): would add the YouTube link to {key}")
                    continue
                self.notion.update(page, props)
                rec["notion"] = {"done": True, "page": page}
                self.log(f"Notion: YouTube link added to {key}")
            except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
                self.log(f"Notion: could not add the YouTube link to {key}: {e}")

    # ---- 6. upload ----------------------------------------------------------------
    def uploads_today(self):
        tz = local_tz(self.cfg)
        today = self.now.astimezone(tz).date()
        n = 0
        for _, rec in self.recs():
            when = rec.get("uploaded_at") or rec.get("claimed_at")
            if rec.get("backfill"):
                continue                   # catch-up uploads never use up the normal daily allowance
            if when and datetime.fromisoformat(when).astimezone(tz).date() == today and rec.get("status") != "pending":
                n += 1
        return n

    def upload_next(self):
        paused = self.state.get("paused_until")
        if paused and self.now < datetime.fromisoformat(paused):
            self.log(f"YouTube's daily limit was reached. Uploads start again after {paused}.")
            return None
        decisions = pick.plan(self.cfg, self.y, self.manifests, self.ig_state, self.state, self.now, self.root)
        if any(d.status == "uploading" for d in decisions):
            self.log("An earlier upload is still being checked, so nothing new is uploaded this run.")
            return None
        due = [d for d in decisions if d.status == "due"]
        if not due:
            nxt = next((d for d in decisions if d.status == "waiting"), None)
            self.log("No Short is due." + (f" Next: {nxt.key} ({nxt.reason})." if nxt else ""))
            return None
        if self.uploads_today() >= int(self.y.get("max_uploads_per_day", 4)):
            self.log(f"Already {self.uploads_today()} uploads today (max_uploads_per_day). Waiting until tomorrow.")
            return None
        for d in due:
            L = lane_settings(self.y, d.kind)
            mode = L.get("music", "none")
            track = None
            if mode != "none":
                rec = self.state["batches"].get(d.key) or {}
                track = self._track(d.key, rec, L)
                if track is None:
                    why = (getattr(getattr(self.media, "music", None), "problem", None)
                           or (f"its track {L['track']} is not in the music repo" if L.get("track")
                               and self.media and self.media.tracks() else "no music tracks were found"))
                    self.log(f"{d.key}: needs music but {why}. Not uploading it silent; waiting.")
                    if not self.dry:
                        self.issue_once("YouTube music tracks missing",
                                        f"The Shorts robot needs music for {d.lane} Shorts but {why}.\n\n"
                                        "Add 8 to 10 calm instrumentals (marked *Attribution not required* in the "
                                        "YouTube Audio Library) to the private humiwell/humiwell-music repo, and "
                                        "make sure the YT_MUSIC_DEPLOY_KEY secret can read it (docs/YOUTUBE.md). "
                                        "Nothing is uploaded silent; the robot tries again every run. "
                                        "Close this issue once tracks are in.")
                        self.persist()
                    continue
            return self._upload(d, L, mode, track)
        return None

    def _track(self, key, rec, L=None):
        tracks = self.media.tracks() if self.media else []
        return pick_track(tracks, key, (rec.get("music") or {}).get("track"), (L or {}).get("track"))

    def _upload(self, d, L, mode, track):
        m = self.manifests[d.key]
        # Podcasts: Instagram posted the caption from Notion (it may have been edited after the video was sent),
        # and the Notion freebie link replaces the "Comment WORD" line on YouTube.
        ig_day = (self.ig_state.get("days") or {}).get(d.key) or {}
        if ig_day.get("caption"):
            m = dict(m, caption=ig_day["caption"])
        if ig_day.get("freebie_link") and not m.get("freebie_link"):
            m = dict(m, freebie_link=ig_day["freebie_link"])
        meta = text.build(m, d.variant, self.y, d.key)
        v = next(x for x in m["variants"] if x["id"] == d.variant)
        url = video_url(dict(self.cfg, hosting="release"), d.key, v["file"])
        marker = text.marker(d.key, d.variant)
        body = {"snippet": {"title": meta["title"], "description": meta["description"], "tags": meta["tags"],
                            "categoryId": str(self.y.get("category_id", "26")),
                            "defaultLanguage": self.y.get("language", "en-GB"),
                            "defaultAudioLanguage": self.y.get("language", "en-GB")},
                "status": {"privacyStatus": self.y.get("privacy", "private"), "selfDeclaredMadeForKids": False,
                           "containsSyntheticMedia": bool(L.get("synthetic", False))}}
        music = {"track": track.name, "mode": mode} if track else {"mode": "none"}
        self.log(f"{d.key}: {d.lane}, version {d.variant} ({d.reason}). Music: {music.get('track') or 'own sound'}.")
        self.log(f"  title: {meta['title']}")
        if self.dry:
            self.log(f"[DRY RUN] would upload {url} as {self.y.get('privacy')} with tags {meta['tags']}")
            self.log("  description:\n    " + meta["description"].replace("\n", "\n    "))
            return "dry"

        rec = self.state["batches"].setdefault(d.key, {})
        # Belt and braces: if this batch's marker is already on the channel (state lost), adopt it.
        try:
            found = self.yt.find_marker(marker)
        except YouTubeError as e:
            self.log(f"  could not check the channel before uploading ({e}). Trying next run.")
            return "error"
        if found:
            rec.update(variant=d.variant, marker=marker, title=meta["title"])
            self._uploaded(d.key, rec, found, adopted=True)
            self.log(f"  already on the channel as {found}. Not uploading again.")
            self.persist(f"Shorts robot: {d.key} on YouTube")
            return "adopted"
        try:
            path = self.media.prepare(url, d.key, d.variant, mode, L, track)
        except Exception as e:  # noqa: BLE001 - a broken download or ffmpeg run must not stop the robot
            self.log(f"  could not get the video ready: {e}")
            rec["prep_errors"] = rec.get("prep_errors", 0) + 1
            rec["error"] = str(e)[:500]
            if rec["prep_errors"] >= int(self.y.get("max_attempts", 3)):
                rec["attempts"] = max(rec.get("attempts", 0), rec["prep_errors"])
                self._give_up(d.key, rec, str(e))
            self.persist()
            return "error"

        # Claim: saved on GitHub before a single byte goes to YouTube.
        before = dict(rec)
        rec.update(status="uploading", claimed_at=self.now.isoformat(), attempts=rec.get("attempts", 0) + 1,
                   variant=d.variant, reason=d.reason, marker=marker, title=meta["title"], music=music,
                   privacy_requested=self.y.get("privacy"))
        if not self.persist(f"Shorts robot: uploading {d.key}"):
            self.log("  could not save the claim to GitHub, so not uploading (avoids a duplicate).")
            self.state["batches"][d.key] = before
            self._save(self.state)
            return "error"
        try:
            video = self.yt.upload(path, body, bool(self.y.get("notify_subscribers", False)))
        except YouTubeError as e:
            rec["error"] = str(e)[:500]
            if e.is_quota:
                self.state["paused_until"] = next_quota_reset(self.now).isoformat()
                self.log(f"  YouTube limit reached ({e.reason}). Pausing until {self.state['paused_until']}.")
            if e.stage in ("init", "auth"):
                # Nothing reached YouTube, so this is safe to try again.
                rec["status"] = "pending"
                if e.is_quota:
                    rec["attempts"] = max(0, rec["attempts"] - 1)
                elif rec["attempts"] >= int(self.y.get("max_attempts", 3)):
                    self._give_up(d.key, rec, str(e))
                self.log(f"  upload refused before it started: {e}")
            else:
                self.log(f"  upload stopped part way: {e}. The next run checks whether it arrived.")
            self.persist()
            return "error"
        self._uploaded(d.key, rec, video["id"])
        rec["privacy"] = (video.get("status") or {}).get("privacyStatus")
        self.log(f"  uploaded: {rec['url']} ({rec['privacy']})")
        self.persist(f"Shorts robot: {d.key} on YouTube")
        return "uploaded"

    # ---- the whole run --------------------------------------------------------
    def run(self):
        if not self.check_channel():
            return 0
        self.check_processing()
        self.recover()
        self.collect_results()
        self.update_notion()
        self.upload_next()
        self.persist()
        # Problems are reported in the log and in issues; the run itself stays green.
        return 0


def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None
