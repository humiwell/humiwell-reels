"""One run of the TikTok robot. It posts the same videos the YouTube Shorts robot picks (shorts/pick.py), through
Zernio, at the same slot times. Safe to run again and again: a batch with a Zernio post id never posts again.

Order of a run:
1. Find the Humiwell TikTok account in Zernio and read what TikTok allows it (creator info).
2. Check posts sent earlier: published (save the link) or failed (issue).
3. Finish any post a crashed run left half done (same Idempotency-Key, so Zernio never makes a second post).
4. Post or schedule at most ONE due video per run.
5. Put each published post's link in the "TikTok" column of its Notion row (once; older posts back-filled).

Never-twice protocol for step 4: mark the batch "posting" and save that to GitHub first (no save, no post),
then create the post with Idempotency-Key = the batch's marker. A later run that finds "posting" sends the same
request again with the same key: Zernio returns the post it already made instead of a new one (24-hour window).

Music: TikTok only plays sound that is in the video or picked from its own library, and our YouTube tracks are not
cleared for TikTok. So each lane names clip ids from TikTok's Commercial Music Library (cleared for business
use) and the robot attaches one with musicSoundInfo. B-roll is silent, so it never posts without a sound.
"""
import re
from datetime import date, datetime, timedelta

from reels.common import key_date, key_kind, local_tz, open_issue, video_url, with_music_override
from shorts import pick
from shorts import text as T

from . import store
from .settings import lane_settings
from .zernio import ZernioError, post_id, tiktok_entry

CAPTION_MAX = 2200


def marker(key, variant):
    return f"hw-tt-{key}-{variant}"


def pick_sound(sounds, key, remembered=None):
    """One sound per batch, rotating by trial date. A sound already chosen for this batch is kept."""
    sounds = [str(s) for s in (sounds or []) if str(s).strip()]
    if not sounds:
        return None
    if remembered and remembered in sounds:
        return remembered
    return sounds[date.fromisoformat(key_date(key)).toordinal() % len(sounds)]


def caption(manifest, t, ig_caption=None, freebie_link=None):
    """The Instagram caption without the Instagram-only lines ("Comment WORD ...", "Save this ..."), then the
    free tool as plain text (TikTok captions have no links), then up to hashtags_max hashtags."""
    tk = manifest.get("tiktok") or {}
    if tk.get("caption"):
        return T.clean(tk["caption"]).strip()[:CAPTION_MAX]
    cap = ig_caption or manifest.get("caption", "")
    body = T.strip_instagram_lines(cap)
    link = freebie_link or manifest.get("freebie_link")
    tail = []
    if link:
        tail.append(T.freebie_line(cap, re.sub(r"^https?://(www\.)?", "", str(link)).rstrip("/")))
    elif t.get("link"):
        tail.append(f"More free tools: {t['link']}")
    tags = T.hashtags(cap)[: int(t.get("hashtags_max", 5))]
    if tags:
        tail.append(" ".join(tags))
    tail_text = "\n\n".join(tail)
    room = CAPTION_MAX - len(tail_text) - 2
    if len(body) > room:
        body = body[:room]
        body = body[:body.rfind("\n")] if "\n" in body else body
    return "\n\n".join(p for p in (body.strip(), tail_text) if p).strip()


def as_tiktok(reason):
    return reason.replace("on YouTube", "on TikTok").replace("state/youtube.json", "state/tiktok.json")


class Robot:
    def __init__(self, cfg, t, z, manifests, ig_state, tstate, now, sync=store.git_sync, save=store.save,
                 log=print, root=None, notion_client=None):
        self.cfg, self.t, self.z = cfg, t, z
        self.notion = notion_client
        self.manifests, self.ig_state, self.state = manifests, ig_state, tstate
        self.now, self._sync, self._save, self.log = now, sync, save, log
        self.root = root or store.ROOT
        self.dry = bool(t.get("dry_run", True))
        self.account = None
        self.privacy = "PUBLIC_TO_EVERYONE"

    # ---- helpers -------------------------------------------------------------
    def persist(self, message="TikTok robot: update state"):
        if self.dry:
            return True
        self._save(self.state)
        return self._sync(message)

    def issue_once(self, title, body):
        if title in self.state["issues"]:
            return
        open_issue(title, body, self.dry, labels=("robot", "tiktok"))
        if not self.dry:
            self.state["issues"][title] = self.now.isoformat()

    def recs(self, *statuses):
        for key, rec in sorted(self.state["batches"].items()):
            if not statuses or rec.get("status") in statuses:
                yield key, rec

    # ---- 1. account ------------------------------------------------------------
    def check_account(self):
        try:
            accounts = self.z.tiktok_accounts()
        except ZernioError as e:
            if e.is_auth:
                self.issue_once("Zernio key no longer works",
                                f"The TikTok robot could not sign in to Zernio (`{e}`). Make a new key in Zernio "
                                "(API Keys) and save it as the ZERNIO_API_KEY secret. Then close this issue.")
                self.persist()
            self.log(f"Could not reach Zernio: {e}. Trying again next run.")
            return False
        want_id, want_user = str(self.t.get("account_id") or ""), str(self.t.get("username") or "")
        acc = next((a for a in accounts if want_id and a.get("_id") == want_id), None) \
            or next((a for a in accounts if want_user and a.get("username") == want_user), None)
        if acc is None or not acc.get("isActive", True):
            self.log("The Humiwell TikTok account is not connected in Zernio (or needs reconnecting). Nothing posted.")
            self.issue_once("TikTok needs reconnecting in Zernio",
                            "The TikTok robot cannot find an active TikTok account "
                            f"(@{want_user or '?'}) in Zernio. Open zernio.com > Connections and connect TikTok "
                            "again (log in as Humiwell). Then close this issue.")
            self.persist()
            return False
        self.state["issues"].pop("TikTok needs reconnecting in Zernio", None)
        self.state["issues"].pop("Zernio key no longer works", None)
        self.account = acc
        self.state["account"] = {"id": acc["_id"], "username": acc.get("username")}
        try:
            info = self.z.creator_info(acc["_id"])
            levels = [p.get("value") for p in info.get("privacyLevels") or []]
            if levels and "PUBLIC_TO_EVERYONE" not in levels:
                self.privacy = levels[0]
            if (info.get("creator") or {}).get("canPostMore") is False:
                self.log("TikTok says the account cannot post more right now (daily limit). Trying next run.")
                return "limit"
        except ZernioError as e:
            self.log(f"Could not read TikTok's creator info ({e}). Posting with public privacy.")
        self.log(f"TikTok account @{acc.get('username')} ({acc['_id']}) is connected.")
        return True

    # ---- 2. check earlier posts ------------------------------------------------
    def check_posts(self):
        # Posts Zernio said were published before TikTok gave the link are asked again (up to 48 runs).
        todo = list(self.recs("scheduled", "publishing")) + [
            (k, r) for k, r in self.recs("posted")
            if not r.get("url") and r.get("post_id") and int(r.get("link_checks", 0)) < 48]
        for key, rec in todo:
            if rec.get("status") == "posted":
                rec["link_checks"] = int(rec.get("link_checks", 0)) + 1
            try:
                post = self.z.get_post(rec["post_id"])
            except ZernioError as e:
                self.log(f"{key}: could not check its TikTok post ({e}).")
                continue
            self._apply(key, rec, post)
        self.persist()

    def update_notion(self):
        """The post's link in the row's "TikTok" column, once it is published and has a real link (Zernio schedules
        ahead, so this is usually a later run). Older posts in state are back-filled the same way."""
        if self.notion is None:
            return
        from reels import notion as N
        try:
            N.write_lane_links(self.notion, self.cfg, "TikTok", self.state["batches"], ("posted",),
                               self.ig_state, self.manifests, self.dry, self.log)
        except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
            self.log(f"Notion step failed: {e}")

    def _apply(self, key, rec, post):
        """Copies a Zernio post's state into the batch's record."""
        entry = tiktok_entry(post)
        st = entry.get("status") or post.get("status")
        rec["post_id"] = post_id(post) or rec.get("post_id")
        rec["video_id"] = rec["post_id"]
        if st == "published" or post.get("status") == "published":
            rec.update(status="posted", url=entry.get("platformPostUrl") or rec.get("url"),
                       posted_at=entry.get("publishedAt") or rec.get("posted_at") or self.now.isoformat())
            self.log(f"{key}: on TikTok: {rec.get('url') or '(link not ready yet)'}")
        elif st in ("failed", "cancelled") or post.get("status") in ("failed", "cancelled"):
            rec["status"] = "failed"
            why = entry.get("errorMessage") or post.get("status")
            rec["error"] = str(why)[:500]
            self.issue_once(f"TikTok post failed for {key}",
                            f"Zernio could not post version {rec.get('variant')} of {key} to TikTok:\n\n```\n{why}\n```"
                            "\n\nThe robot does not try this batch again. Look at the post in Zernio (Posts), "
                            "fix it there or delete this batch's entry in state/tiktok.json to try again.")
        elif post.get("status") == "scheduled":
            rec["status"] = "scheduled"
        else:
            rec["status"] = "publishing"

    # ---- 3. crash recovery -------------------------------------------------------
    def recover(self):
        for key, rec in list(self.recs("posting")):
            claimed = datetime.fromisoformat(rec["claimed_at"])
            if self.now - claimed > timedelta(hours=23):
                rec["status"] = "failed"
                self.issue_once(f"TikTok post unclear for {key}",
                                f"The robot started posting {key} at {rec['claimed_at']} and never heard back. "
                                "Check TikTok and Zernio (Posts). If it is not there, delete this batch's entry in "
                                "state/tiktok.json and the robot posts it at the next slot.")
                self.persist()
                continue
            if rec.get("attempts", 0) >= int(self.t.get("max_attempts", 3)):
                rec["status"] = "failed"
                self.issue_once(f"TikTok post failed for {key}",
                                f"The robot tried {rec['attempts']} times to post {key} and gave up. Last problem:"
                                f"\n\n```\n{rec.get('error')}\n```")
                self.persist()
                continue
            self.log(f"{key}: a post was started at {rec['claimed_at']} without an answer. Sending it again "
                     "(Zernio returns the first one if it was made).")
            self._send(key, rec, rec["request"])

    # ---- 4. post ------------------------------------------------------------------
    def posts_today(self):
        tz = local_tz(self.cfg)
        today = self.now.astimezone(tz).date()
        n = 0
        for _, rec in self.recs():
            when = rec.get("scheduled_for") or rec.get("claimed_at")
            if when and rec.get("status") != "pending" and datetime.fromisoformat(when).astimezone(tz).date() == today:
                n += 1
        return n

    def plan(self, now=None):
        out = []
        for d in pick.plan(self.cfg, self.t, self.manifests, self.ig_state, self.state, now or self.now, self.root):
            m = self.manifests.get(d.key) or {}
            if (m.get("tiktok") or {}).get("skip") and d.status in ("due", "waiting"):
                d.status, d.reason = "skip", "the manifest says \"tiktok\": {\"skip\": true}"
            lane_start = str(lane_settings(self.t, d.kind).get("start_date") or "")
            if lane_start and key_date(d.key) < lane_start and d.status in ("due", "waiting"):
                d.status, d.reason = "skip", f"trial date is before the {d.lane} lane's start_date {lane_start}"
            d.reason = as_tiktok(d.reason)
            out.append(d)
        return out

    def post_next(self):
        ahead = self.now + timedelta(minutes=int(self.t.get("lookahead_minutes", 120)))
        decisions = self.plan(ahead)
        due = [d for d in decisions if d.status == "due"]
        if any(d.status == "uploading" for d in decisions) or any(True for _ in self.recs("posting")):
            self.log("An earlier post is still being checked, so nothing new is posted this run.")
            return None
        if not due:
            nxt = next((d for d in decisions if d.status == "waiting"), None)
            self.log("No TikTok post is due." + (f" Next: {nxt.key} ({nxt.reason})." if nxt else ""))
            return None
        if self.posts_today() >= int(self.t.get("max_posts_per_day", 4)):
            self.log(f"Already {self.posts_today()} TikTok posts today (max_posts_per_day). Waiting until tomorrow.")
            return None
        for d in due:
            L = with_music_override(lane_settings(self.t, d.kind), self.manifests.get(d.key), "tiktok")
            rec = self.state["batches"].get(d.key) or {}
            sound = None
            if L.get("music", "none") == "sound":
                sound = pick_sound(L.get("sounds"), d.key, (rec.get("music") or {}).get("sound"))
                if not sound:
                    self.log(f"{d.key}: the {d.lane} lane needs a TikTok sound but tiktok.{d.kind}.sounds is empty. "
                             "Not posting it silent; waiting.")
                    self.issue_once(f"TikTok {d.lane} sound not chosen",
                                    f"The TikTok robot needs a sound for {d.lane} videos, but `sounds` under "
                                    f"`tiktok:` in config.yml is empty. Add one or more clip ids from TikTok's "
                                    "Commercial Music Library (`python -m tiktok sounds` lists them). Nothing is "
                                    "posted silent. Close this issue once a sound is set.")
                    continue
            return self._post(d, L, sound)
        return None

    def build_request(self, d, L, sound):
        m = self.manifests[d.key]
        ig_day = (self.ig_state.get("days") or {}).get(d.key) or {}
        v = next(x for x in m["variants"] if x["id"] == d.variant)
        url = video_url(dict(self.cfg, hosting="release"), d.key, v["file"])
        settings = {
            "privacyLevel": self.privacy,
            "allowComment": bool(self.t.get("allow_comment", True)),
            "allowDuet": bool(self.t.get("allow_duet", True)),
            "allowStitch": bool(self.t.get("allow_stitch", True)),
            "commercialContentType": self.t.get("commercial_content", "none"),
            "contentPreviewConfirmed": True,
            "expressConsentGiven": True,
            "videoMadeWithAi": bool(L.get("synthetic", False)),
        }
        if sound:
            settings["musicSoundInfo"] = {"musicSoundId": sound, "musicSoundVolume": int(L.get("sound_volume", 50))}
            if "voice_volume" in L:
                settings["videoOriginalSoundVolume"] = int(L["voice_volume"])
        body = {"content": caption(m, self.t, ig_day.get("caption"), ig_day.get("freebie_link")),
                "mediaItems": [{"url": url, "type": "video"}],
                "platforms": [{"platform": "tiktok", "accountId": self.account["_id"]}],
                "tiktokSettings": settings,
                "externalId": marker(d.key, d.variant)}
        when = d.due_at
        if when and when > self.now + timedelta(minutes=2):
            body["scheduledFor"] = when.isoformat().replace("+00:00", "Z")
        else:
            body["publishNow"] = True
        return body

    def _post(self, d, L, sound):
        body = self.build_request(d, L, sound)
        when = body.get("scheduledFor") or "now"
        self.log(f"{d.key}: {d.lane}, version {d.variant} ({d.reason}). Sound: {sound or 'own sound'}. Posting {when}.")
        self.log("  caption:\n    " + body["content"].replace("\n", "\n    "))
        if self.dry:
            self.log(f"[DRY RUN] would post {body['mediaItems'][0]['url']} to TikTok")
            return "dry"
        rec = self.state["batches"].setdefault(d.key, {})
        before = dict(rec)
        rec.update(status="posting", claimed_at=self.now.isoformat(), attempts=rec.get("attempts", 0), variant=d.variant,
                   reason=d.reason, marker=marker(d.key, d.variant), music={"sound": sound},
                   scheduled_for=body.get("scheduledFor") or self.now.isoformat(), request=body)
        if not self.persist(f"TikTok robot: posting {d.key}"):
            self.log("  could not save the claim to GitHub, so not posting (avoids a duplicate).")
            self.state["batches"][d.key] = before
            self._save(self.state)
            return "error"
        return self._send(d.key, rec, body)

    def _send(self, key, rec, body):
        rec["attempts"] = rec.get("attempts", 0) + 1
        try:
            post = self.z.create_post(body, rec["marker"])
        except ZernioError as e:
            rec["error"] = str(e)[:500]
            if e.nothing_sent:
                rec["status"] = "pending" if rec["attempts"] < int(self.t.get("max_attempts", 3)) else "failed"
                if rec["status"] == "failed":
                    self.issue_once(f"TikTok post failed for {key}",
                                    f"Zernio refused the TikTok post for {key}:\n\n```\n{e}\n```\n\n"
                                    "Delete this batch's entry in state/tiktok.json to try again.")
                self.log(f"  Zernio refused the post: {e}")
            else:
                self.log(f"  no clear answer from Zernio ({e}). The next run sends it again with the same key.")
            self.persist()
            return "error"
        rec.pop("request", None)
        rec.pop("error", None)
        self._apply(key, rec, post)
        if rec["status"] == "scheduled":
            self.log(f"  scheduled in Zernio for {body.get('scheduledFor')} UTC (post {rec['post_id']}).")
        self.persist(f"TikTok robot: {key} sent to TikTok")
        return rec["status"]

    # ---- the whole run --------------------------------------------------------
    def run(self):
        ok = self.check_account()
        if not ok:
            return 0
        self.check_posts()
        self.recover()
        if ok is True:
            self.post_next()
        self.update_notion()
        self.persist()
        return 0


def choose_variant(t, key, manifest, ig_day, root=None):
    """The version the robot would post for this batch: the lane's letter, or the Instagram winner
    (the first posted version when there are no results yet)."""
    from reels.common import batch_kind
    L = lane_settings(t, batch_kind(manifest))
    posted = pick.posted_ids(manifest, ig_day)
    if L.get("pick", "winner") != "winner":
        return L["pick"] if L["pick"] in posted else None, "set in config"
    rep = pick.results_report(key, root or store.ROOT) or {}
    if rep.get("winner") in posted:
        return rep["winner"], "winner from Instagram results"
    return (posted[0], "first version Instagram posted") if posted else (None, "not posted on Instagram")
