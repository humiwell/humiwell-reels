"""One run of the X robot. It posts the same videos as the TikTok robot (picked by shorts/pick.py) to Humiwell's X
account through Zernio: the podcast after Instagram has posted it (11:45 UK) and the B-roll winner (18:00 UK).
Safe to run again and again: a batch with a Zernio post id never posts again.

Order of a run:
1. Stop at once if an earlier run hit Zernio's billing wall (state "blocked"; `python -m x resume` clears it).
2. Find the Humiwell X account in Zernio.
3. Check posts sent earlier: published (save the link) or failed (issue).
4. Finish any post a crashed run left half done (same Idempotency-Key, so Zernio never makes a second post).
5. Post or schedule at most ONE due video: length check (never trimmed: too long = skipped with an issue), our own
   Suno music, the X file (720x1280), upload to Zernio, then the never-twice part: mark the batch "posting" and
   save that to GitHub first (no save, no post), then create the post with Idempotency-Key "hw-x-<batch>-<version>".
6. Put each published post's link in the "X" column of its Notion row (once; older posts back-filled).

Money: Zernio bills each X post ($0.015, $0.20 with a link). The robot stops at x: monthly_post_cap posts a UK month,
and a 402 from Zernio (billing not set up, or the balance is empty) stops the robot with one issue; nothing is
tried again until someone runs `python -m x resume`.
"""
from datetime import datetime, timedelta
from pathlib import Path

from reels.common import key_date, local_tz, open_issue, video_url, with_music_override
from shorts import pick
from shorts.media import pick_track

from zernio.client import ZernioError, platform_entry, post_id

from . import store
from . import text as X
from .media import VideoTooLong
from .settings import lane_settings

PLATFORM = "twitter"
BILLING_ISSUE = "X posting needs Zernio billing"
# Records that never reached X: they do not count towards the daily or monthly limits.
NOT_SENT = ("pending", "billing", "too_long")


def marker(key, variant):
    return f"hw-x-{key}-{variant}"


def as_x(reason):
    return reason.replace("on YouTube", "on X").replace("state/youtube.json", "state/x.json")


class Robot:
    def __init__(self, cfg, s, z, manifests, ig_state, xstate, now, media=None, sync=store.git_sync,
                 save=store.save, log=print, root=None, notion_client=None):
        self.cfg, self.s, self.z = cfg, s, z
        self.notion = notion_client
        self.manifests, self.ig_state, self.state = manifests, ig_state, xstate
        self.now, self.media = now, media
        self._sync, self._save, self.log = sync, save, log
        self.root = root or store.ROOT
        self.dry = bool(s.get("dry_run", True))
        self.account = None

    # ---- helpers -------------------------------------------------------------
    def persist(self, message="X robot: update state"):
        if self.dry:
            return True
        self._save(self.state)
        return self._sync(message)

    def issue_once(self, title, body):
        if title in self.state["issues"]:
            return
        open_issue(title, body, self.dry, labels=("robot", "x"))
        if not self.dry:
            self.state["issues"][title] = self.now.isoformat()

    def recs(self, *statuses):
        for key, rec in sorted(self.state["batches"].items()):
            if not statuses or rec.get("status") in statuses:
                yield key, rec

    def local(self, dt=None):
        return (dt or self.now).astimezone(local_tz(self.cfg))

    # ---- 1. billing wall ----------------------------------------------------------
    def block(self, why, err=None):
        """Stops all new X posts until `python -m x resume`, with one issue."""
        if not self.state.get("blocked"):
            self.state["blocked"] = {"reason": why, "since": self.now.isoformat()}
        link = ""
        body = (err.body if isinstance(err, ZernioError) else {}) or {}
        for k in ("funding_url", "dashboard_url"):
            if body.get(k):
                link = f"\n\nZernio's link for this: {body[k]}"
        self.issue_once(BILLING_ISSUE,
                        f"Zernio refused to post to X: {why}.{link}\n\n"
                        "Every X post through Zernio is paid ($0.015 a post, $0.20 with a link). Open zernio.com > "
                        "Billing and add a card (monthly billing) or top up the balance (prepaid). The X robot posts "
                        "nothing until then and does not try again by itself.\n\nWhen billing works, run the X robot "
                        "workflow with step **resume** (or `python -m x resume`), then close this issue.")

    # ---- 2. account ------------------------------------------------------------
    def check_account(self):
        try:
            accounts = self.z.x_accounts()
        except ZernioError as e:
            if e.is_auth:
                self.issue_once("Zernio key no longer works",
                                f"The X robot could not sign in to Zernio (`{e}`). Make a new key in Zernio "
                                "(API Keys) and save it as the ZERNIO_API_KEY secret. Then close this issue.")
                self.persist()
            elif e.is_billing:
                self.block(f"{e}", e)
                self.persist()
            self.log(f"Could not reach Zernio: {e}. Trying again next run.")
            return False
        want_id, want_user = str(self.s.get("account_id") or ""), str(self.s.get("username") or "").lstrip("@")
        acc = next((a for a in accounts if want_id and a.get("_id") == want_id), None) \
            or next((a for a in accounts if want_user
                     and str(a.get("username") or "").lstrip("@").lower() == want_user.lower()), None)
        if acc is None or not acc.get("isActive", True):
            self.log("The Humiwell X account is not connected in Zernio (or needs reconnecting). Nothing posted.")
            self.issue_once("X needs reconnecting in Zernio",
                            "The X robot cannot find an active X account "
                            f"(@{want_user or '?'}) in Zernio. Open zernio.com > Connections and connect X "
                            "again (log in as Humiwell). Then close this issue.")
            self.persist()
            return False
        self.state["issues"].pop("X needs reconnecting in Zernio", None)
        self.account = acc
        self.state["account"] = {"id": acc["_id"], "username": acc.get("username")}
        self.log(f"X account @{acc.get('username')} ({acc['_id']}) is connected.")
        return True

    # ---- 3. check earlier posts ------------------------------------------------
    def check_posts(self):
        # Posts Zernio said were published before X gave the link are asked again (up to 48 runs).
        todo = list(self.recs("scheduled", "publishing")) + [
            (k, r) for k, r in self.recs("posted")
            if not r.get("url") and r.get("post_id") and int(r.get("link_checks", 0)) < 48]
        for key, rec in todo:
            if rec.get("status") == "posted":
                rec["link_checks"] = int(rec.get("link_checks", 0)) + 1
            try:
                post = self.z.get_post(rec["post_id"])
            except ZernioError as e:
                self.log(f"{key}: could not check its X post ({e}).")
                continue
            self._apply(key, rec, post)
        self.persist()

    def update_notion(self):
        """The post's link in the row's "X" column, once it is published and has a real link (Zernio schedules
        ahead, so this is usually a later run). Older posts in state are back-filled the same way."""
        if self.notion is None:
            return
        from reels import notion as N
        try:
            N.write_lane_links(self.notion, self.cfg, "X", self.state["batches"], ("posted",),
                               self.ig_state, self.manifests, self.dry, self.log)
        except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
            self.log(f"Notion step failed: {e}")

    def _apply(self, key, rec, post):
        """Copies a Zernio post's state into the batch's record."""
        entry = platform_entry(post, PLATFORM)
        st = entry.get("status") or post.get("status")
        rec["post_id"] = post_id(post) or rec.get("post_id")
        rec["video_id"] = rec["post_id"]
        if st == "published" or post.get("status") == "published":
            rec.update(status="posted", url=entry.get("platformPostUrl") or rec.get("url"),
                       posted_at=entry.get("publishedAt") or rec.get("posted_at") or self.now.isoformat())
            self.log(f"{key}: on X: {rec.get('url') or '(link not ready yet)'}")
        elif st in ("failed", "cancelled") or post.get("status") in ("failed", "cancelled"):
            rec["status"] = "failed"
            why = entry.get("errorMessage") or post.get("status")
            rec["error"] = str(why)[:500]
            self.issue_once(f"X post failed for {key}",
                            f"Zernio could not post version {rec.get('variant')} of {key} to X:\n\n```\n{why}\n```"
                            "\n\nThe robot does not try this batch again. Look at the post in Zernio (Posts), "
                            "fix it there or delete this batch's entry in state/x.json to try again.")
        elif post.get("status") == "scheduled":
            rec["status"] = "scheduled"
        else:
            rec["status"] = "publishing"

    # ---- 4. crash recovery -------------------------------------------------------
    def recover(self):
        for key, rec in list(self.recs("posting")):
            claimed = datetime.fromisoformat(rec["claimed_at"])
            if self.now - claimed > timedelta(hours=23):
                rec["status"] = "failed"
                self.issue_once(f"X post unclear for {key}",
                                f"The robot started posting {key} at {rec['claimed_at']} and never heard back. "
                                "Check X and Zernio (Posts). If it is not there, delete this batch's entry in "
                                "state/x.json and the robot posts it at the next slot.")
                self.persist()
                continue
            if rec.get("attempts", 0) >= int(self.s.get("max_attempts", 3)):
                rec["status"] = "failed"
                self.issue_once(f"X post failed for {key}",
                                f"The robot tried {rec['attempts']} times to post {key} and gave up. Last problem:"
                                f"\n\n```\n{rec.get('error')}\n```")
                self.persist()
                continue
            self.log(f"{key}: a post was started at {rec['claimed_at']} without an answer. Sending it again "
                     "(Zernio returns the first one if it was made).")
            self._send(key, rec, rec["request"])

    # ---- 5. post ------------------------------------------------------------------
    def _sent(self, rec):
        return rec.get("claimed_at") and rec.get("status") not in NOT_SENT

    def posts_today(self):
        today = self.local().date()
        return sum(1 for _, r in self.recs() if self._sent(r)
                   and self.local(datetime.fromisoformat(r.get("scheduled_for") or r["claimed_at"])).date() == today)

    def posts_this_month(self):
        month = self.local().strftime("%Y-%m")
        return sum(1 for _, r in self.recs() if self._sent(r)
                   and self.local(datetime.fromisoformat(r["claimed_at"])).strftime("%Y-%m") == month)

    def plan(self, now=None):
        out = []
        for d in pick.plan(self.cfg, self.s, self.manifests, self.ig_state, self.state, now or self.now, self.root):
            rec = self.state["batches"].get(d.key) or {}
            m = self.manifests.get(d.key) or {}
            open_ = d.status in ("due", "waiting")
            if rec.get("status") == "too_long":
                d.status, d.reason = "skip", f"too long for X ({rec.get('error')})"
            elif rec.get("status") == "billing":
                d.status, d.reason = "held", "Zernio billing stopped it (see the issue; python -m x resume)"
            elif (m.get("x") or {}).get("skip") and open_:
                d.status, d.reason = "skip", "the manifest says \"x\": {\"skip\": true}"
            else:
                lane_start = str(lane_settings(self.s, d.kind).get("start_date") or "")
                if lane_start and key_date(d.key) < lane_start and open_:
                    d.status, d.reason = "skip", f"trial date is before the {d.lane} lane's start_date {lane_start}"
            d.reason = as_x(d.reason)
            out.append(d)
        return out

    def seconds(self, d):
        """The chosen version's length from the manifest (None if not written down)."""
        v = next((x for x in (self.manifests.get(d.key) or {}).get("variants", []) if x["id"] == d.variant), {})
        try:
            return float(v.get("length_s"))
        except (TypeError, ValueError):
            return None

    def post_next(self):
        if self.state.get("blocked"):
            self.log(f"X posting is stopped: {self.state['blocked'].get('reason')} (since "
                     f"{self.state['blocked'].get('since')}). Fix billing, then run: python -m x resume.")
            return None
        ahead = self.now + timedelta(minutes=int(self.s.get("lookahead_minutes", 60)))
        decisions = self.plan(ahead)
        due = [d for d in decisions if d.status == "due"]
        if any(True for _ in self.recs("posting")):
            self.log("An earlier post is still being checked, so nothing new is posted this run.")
            return None
        if not due:
            nxt = next((d for d in decisions if d.status == "waiting"), None)
            self.log("No X post is due." + (f" Next: {nxt.key} ({nxt.reason})." if nxt else ""))
            return None
        if self.posts_today() >= int(self.s.get("max_posts_per_day", 2)):
            self.log(f"Already {self.posts_today()} X posts today (max_posts_per_day). Waiting until tomorrow.")
            return None
        cap = int(self.s.get("monthly_post_cap", 70))
        if self.posts_this_month() >= cap:
            month = self.local().strftime("%B %Y")
            self.log(f"Already {self.posts_this_month()} X posts in {month} (monthly_post_cap {cap}). "
                     "Nothing more this month.")
            self.issue_once(f"X monthly post cap reached ({month})",
                            f"The X robot has made {cap} posts in {month}, the most x: monthly_post_cap allows "
                            "(each one is billed by Zernio). It starts again on the 1st. To post more, raise "
                            "monthly_post_cap in config.yml.")
            self.persist()
            return None
        for d in due:
            L = with_music_override(lane_settings(self.s, d.kind), self.manifests.get(d.key), "x")
            secs, limit = self.seconds(d), int(self.s.get("max_seconds", 140))
            if secs is not None and secs > limit:
                self._too_long(d, VideoTooLong(secs, limit))
                continue
            mode, track = L.get("music", "none"), None
            if mode != "none":
                track = self._track(d.key, self.state["batches"].get(d.key) or {}, L)
                if track is None:
                    why = self._music_problem(L)
                    self.log(f"{d.key}: needs music but {why}. Not posting it without music; waiting.")
                    if not self.dry:
                        self.issue_once("X music missing",
                                        f"The X robot needs music for {d.lane} videos but {why}.\n\n"
                                        "It uses our own Suno tracks from the private humiwell/humiwell-music repo "
                                        f"(folder `{(self.s.get('music') or {}).get('folder')}/`), the same as "
                                        "LinkedIn. Nothing is posted without music; the robot tries again every "
                                        "run. Close this issue once the tracks are in.")
                        self.persist()
                    continue
            return self._post(d, L, mode, track)
        return None

    def _too_long(self, d, e):
        """Over x: max_seconds: skipped for good (never trimmed), one issue."""
        self.log(f"{d.key}: {e}. Skipped on X (never trimmed).")
        if self.dry:
            return "too_long"
        rec = self.state["batches"].setdefault(d.key, {})
        rec.update(status="too_long", variant=d.variant, error=f"{e.seconds:.0f} s, limit {e.limit} s")
        self.issue_once(f"X skipped {d.key}: video too long",
                        f"Version {d.variant} of {d.key} is {e.seconds:.0f} seconds long. X allows {e.limit} seconds "
                        "on this account (x: max_seconds), so the robot did not post it and never trims a video.\n\n"
                        "To post it anyway, upload a shorter cut by hand. If the X account can now post longer videos, "
                        "raise max_seconds in config.yml and delete this batch's entry in state/x.json.")
        self.persist()
        return "too_long"

    def _track(self, key, rec, L):
        tracks = self.media.tracks() if self.media else []
        if not L.get("track"):
            # A rotating lane (B-roll) never uses another lane's fixed track (the podcast bed stays the podcast's).
            fixed = {Path(str(x.get("track"))).name for x in (lane_settings(self.s, k) for k in
                                                               ("podcast", "broll", "talking_head", "song"))
                     if isinstance(x, dict) and x.get("track")}
            tracks = [t for t in tracks if t.name not in fixed]
        return pick_track(tracks, key, (rec.get("music") or {}).get("track"), L.get("track"))

    def _music_problem(self, L):
        problem = getattr(getattr(self.media, "music", None), "problem", None)
        if problem:
            return problem
        if L.get("track") and self.media and self.media.tracks():
            return f"its track {L['track']} is not in the music repo"
        return "no music tracks were found"

    def build(self, d):
        """(caption, release url of the Instagram file) for one decision."""
        m = self.manifests[d.key]
        ig_day = (self.ig_state.get("days") or {}).get(d.key) or {}
        v = next(x for x in m["variants"] if x["id"] == d.variant)
        url = video_url(dict(self.cfg, hosting="release"), d.key, v["file"])
        return X.caption(m, self.s, ig_day.get("caption")), url

    def request(self, d, caption, media_url):
        body = {"content": caption,
                "mediaItems": [{"type": "video", "url": media_url}],
                "platforms": [{"platform": PLATFORM, "accountId": self.account["_id"]}],
                "externalId": marker(d.key, d.variant)}
        when = d.due_at
        if when and when > self.now + timedelta(minutes=2):
            body["scheduledFor"] = when.isoformat().replace("+00:00", "Z")
        else:
            body["publishNow"] = True
        return body

    def _post(self, d, L, mode, track):
        caption, url = self.build(d)
        bad = X.problems(caption, self.s.get("allow_links"))
        self.log(f"{d.key}: {d.lane}, version {d.variant} ({d.reason}). "
                 f"Music: {track.name if track else 'own sound'}. {X.x_length(caption)} characters.")
        self.log("  text:\n    " + caption.replace("\n", "\n    "))
        if bad:
            self.log(f"  the text is not ready for X: {'; '.join(bad)}. Not posting.")
            return "error"
        if self.dry:
            self.log(f"[DRY RUN] would post {url} to X ({'at ' + d.due_at.isoformat() if d.due_at else 'now'})")
            return "dry"
        rec = self.state["batches"].setdefault(d.key, {})
        rec.setdefault("status", "pending")
        try:
            path = self.media.prepare(url, d.key, d.variant, mode, L, track,
                                      max_seconds=int(self.s.get("max_seconds", 140)))
        except VideoTooLong as e:
            return self._too_long(d, e)
        except Exception as e:  # noqa: BLE001 - a broken download or ffmpeg run must not stop the robot
            return self._upload_problem(d.key, rec, f"could not get the video ready: {e}")
        try:
            media_url = self.z.upload_media(path, "video/mp4")
        except ZernioError as e:
            if e.is_billing:
                rec.update(status="billing", error=str(e)[:500])
                self.block(str(e), e)
                self.persist()
                return "billing"
            return self._upload_problem(d.key, rec, f"could not upload the video to Zernio: {e}")
        body = self.request(d, caption, media_url)

        # Claim: saved on GitHub before the post call goes out.
        before = dict(rec)
        rec.update(status="posting", claimed_at=self.now.isoformat(), attempts=rec.get("attempts", 0),
                   variant=d.variant, reason=d.reason, marker=marker(d.key, d.variant),
                   music={"track": track.name, "mode": mode} if track else {"mode": "none"},
                   scheduled_for=body.get("scheduledFor") or self.now.isoformat(), request=body)
        if not self.persist(f"X robot: posting {d.key}"):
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
            if e.is_billing:
                # Nothing was made. Never sent again by itself: one issue, then `python -m x resume`.
                rec["status"] = "billing"
                rec.pop("request", None)
                self.block(str(e), e)
                self.log(f"  Zernio billing refused the post: {e}. X posting stops until it is fixed.")
            elif e.status == 409 and e.code == "duplicate_content":
                rec["status"] = "failed"
                self.issue_once(f"X post failed for {key}",
                                f"Zernio says this text was already posted, so {key} was not posted again:"
                                f"\n\n```\n{e}\n```\n\nX refuses repeated text. Give the batch its own text with "
                                "\"x\": {\"caption\": \"...\"} in its manifest and delete its entry in state/x.json.")
                self.log(f"  Zernio refused a repeated text: {e}")
            elif e.nothing_sent:
                rec["status"] = "pending" if rec["attempts"] < int(self.s.get("max_attempts", 3)) else "failed"
                if rec["status"] == "failed":
                    self.issue_once(f"X post failed for {key}",
                                    f"Zernio refused the X post for {key}:\n\n```\n{e}\n```\n\n"
                                    "Delete this batch's entry in state/x.json to try again.")
                self.log(f"  Zernio refused the post: {e}")
            else:
                self.log(f"  no clear answer from Zernio ({e}). The next run sends it again with the same key.")
            self.persist()
            return "error"
        waiting_funds = getattr(self.z, "last_status", None) == 202
        rec.pop("request", None)
        rec.pop("error", None)
        self._apply(key, rec, post)
        if waiting_funds:
            self.block("the post was saved but waits for funds in the Zernio balance")
            self.log("  Zernio saved the post but is waiting for funds in the balance before it goes to X.")
        if rec["status"] == "scheduled":
            self.log(f"  scheduled in Zernio for {body.get('scheduledFor')} UTC (post {rec['post_id']}).")
        self.persist(f"X robot: {key} sent to X")
        return rec["status"]

    def _upload_problem(self, key, rec, why):
        rec["upload_errors"] = rec.get("upload_errors", 0) + 1
        rec["error"] = str(why)[:500]
        self.log(f"  {key}: {why}")
        if rec["upload_errors"] >= int(self.s.get("max_attempts", 3)):
            rec["status"] = "failed"
            self.issue_once(f"X upload failed for {key}",
                            f"The X robot tried {rec['upload_errors']} times to get {key} ready and uploaded, "
                            f"and gave up. Nothing was posted. Last problem:\n\n```\n{why}\n```\n\n"
                            "To try again, delete this batch's entry in state/x.json.")
        self.persist()
        return "error"

    # ---- the whole run --------------------------------------------------------
    def run(self):
        if not self.check_account():
            return 0
        self.check_posts()
        if not self.state.get("blocked"):
            self.recover()
        self.post_next()                   # when blocked it only says why
        self.update_notion()
        self.persist()
        return 0


def resume(state, log=print):
    """After billing is fixed: lifts the stop and lets the batches it held post again (if still due)."""
    was = state.get("blocked")
    state["blocked"] = None
    state["issues"].pop(BILLING_ISSUE, None)
    freed = [k for k, r in state["batches"].items() if r.get("status") == "billing"]
    for k in freed:
        del state["batches"][k]
    log(f"X posting {'resumed (was: ' + str(was.get('reason')) + ')' if was else 'was not stopped'}."
        + (f" These can post again if still due: {', '.join(freed)}." if freed else ""))
    return freed


def choose_variant(s, key, manifest, ig_day, root=None):
    """The version the robot would post for this batch: the lane's letter, or the Instagram winner
    (the first posted version when there are no results yet)."""
    from reels.common import batch_kind
    L = lane_settings(s, batch_kind(manifest))
    posted = pick.posted_ids(manifest, ig_day)
    if L.get("pick", "winner") != "winner":
        return (L["pick"], "set in config") if L["pick"] in posted else (None, "not posted on Instagram")
    rep = pick.results_report(key, root or store.ROOT) or {}
    if rep.get("winner") in posted:
        return rep["winner"], "winner from Instagram results"
    return (posted[0], "first version Instagram posted") if posted else (None, "not posted on Instagram")
