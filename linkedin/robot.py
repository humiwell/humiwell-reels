"""One run of the LinkedIn robot. It posts the same videos the YouTube Shorts robot picks (shorts/pick.py) to the
Humiwell Company Page: the podcast after Instagram has posted it (11:45 UK) and the winning B-roll (18:00 UK).
Safe to run again and again: a batch with a LinkedIn post never posts again.

Order of a run (the login was already checked by linkedin/auth.py):
1. A post a crashed run left half done ("posting") becomes "unsure" with an issue. It is never sent again.
2. Post at most ONE due video: get the file ready (our own file plus LinkedIn music), upload it (upload steps
   may be tried again), wait until LinkedIn has processed it, then the never-twice part:
   mark the batch "posting" and save that to GitHub first (no save, no post), then send the post ONCE.
   No clear answer = "unsure" and an issue, never a second try.

Every LinkedIn call is counted per UK day in state/linkedin.json ("calls"), and the robot stops at
linkedin: daily_call_limit (80, under the Development tier's 100 a day).
"""
from datetime import datetime
from pathlib import Path

from reels.common import key_date, local_tz, open_issue, video_url, with_music_override
from reels.results import issue_due
from shorts import pick
from shorts.media import pick_track

from . import store
from . import text as X
from .api import BudgetSpent, LinkedInError, Uncertain, post_link
from .settings import lane_settings


def as_linkedin(reason):
    return reason.replace("on YouTube", "on LinkedIn").replace("state/youtube.json", "state/linkedin.json")


class Budget:
    """Counts LinkedIn calls per UK day (state "calls"). The last call of the day is kept for a post, so an
    upload can never use up the call that publishes it."""

    def __init__(self, state, cfg, s, now):
        self.state, self.limit = state, int(s.get("daily_call_limit", 80))
        today = now.astimezone(local_tz(cfg)).date().isoformat()
        calls = state.setdefault("calls", {})
        if calls.get("day") != today:
            calls.clear()
            calls.update(day=today, count=0)
        self.calls = calls

    def left(self):
        return max(0, self.limit - int(self.calls.get("count", 0)))

    def spend(self, n=1, final=False):
        room = self.left() - (0 if final else 1)
        if n > room:
            raise BudgetSpent(f"the robot's limit of {self.limit} LinkedIn calls today is used up")
        self.calls["count"] = int(self.calls.get("count", 0)) + n


class Robot:
    def __init__(self, cfg, s, page, manifests, ig_state, lstate, now, media=None, sync=store.git_sync,
                 save=store.save, log=print, root=None, keywords=None, notion_client=None):
        self.cfg, self.s, self.page = cfg, s, page
        self.manifests, self.ig_state, self.state = manifests, ig_state, lstate
        self.now, self.media, self.notion = now, media, notion_client
        self._sync, self._save, self.log = sync, save, log
        self.root = root or store.ROOT
        self.dry = bool(s.get("dry_run", True))
        self.keywords = keywords if keywords is not None else X.load_keywords()
        self.budget = Budget(self.state, cfg, s, now)
        if page is not None:
            page.spend = lambda n=1, final=False: self.budget.spend(n, final)

    # ---- helpers -------------------------------------------------------------
    def persist(self, message="LinkedIn robot: update state"):
        if self.dry:
            return True
        self._save(self.state)
        return self._sync(message)

    def issue_once(self, title, body):
        if title in self.state["issues"]:
            return
        open_issue(title, body, self.dry, labels=("robot", "linkedin"))
        if not self.dry:
            self.state["issues"][title] = self.now.isoformat()

    def recs(self, *statuses):
        for key, rec in sorted(self.state["batches"].items()):
            if not statuses or rec.get("status") in statuses:
                yield key, rec

    def today(self):
        return self.now.astimezone(local_tz(self.cfg)).date()

    def live_since(self):
        """No backfill: with start_date empty, nothing due before the first live run is posted."""
        return self.state.get("live_since") or self.today().isoformat()

    # ---- 1. crash recovery ---------------------------------------------------------
    def recover(self):
        for key, rec in list(self.recs("posting")):
            rec["status"] = "unsure"
            self.issue_once(f"LinkedIn post unclear for {key}",
                            f"The LinkedIn robot started posting {key} at {rec.get('claimed_at')} and never heard "
                            "back (the run stopped). It may or may not be on the Humiwell Page. Check the Page. "
                            "If it is not there, delete this batch's entry in state/linkedin.json and the robot "
                            "posts it at the next slot (if it is still under max_age_days old). "
                            "The robot never sends it again by itself.")
            self.persist()

    # ---- 2. post ---------------------------------------------------------------------
    def posts_today(self):
        tz = local_tz(self.cfg)
        n = 0
        for _, rec in self.recs():
            when = rec.get("claimed_at")
            if rec.get("catch_up"):
                continue                   # catch-up posts never use up the normal daily allowance
            if when and rec.get("status") != "pending" and datetime.fromisoformat(when).astimezone(tz).date() == self.today():
                n += 1
        return n

    def first_day(self, d):
        """The UK date of the batch's first slot: the trial date for a fixed version (podcast), the day the
        Instagram results arrive for the winner (B-roll). Used for "no backfill"."""
        L = lane_settings(self.s, d.kind)
        hhmm = L.get("slot", "18:00")
        if str(L.get("pick", "winner")) != "winner":
            return key_date(d.key)
        first = pick.first_slot_from(self.cfg, issue_due(self.cfg, d.key), hhmm)
        return first.astimezone(local_tz(self.cfg)).date().isoformat()

    def plan(self, now=None):
        now = now or self.now
        y = dict(self.s, start_date=self.s.get("start_date") or "2000-01-01")
        live = self.live_since()
        out = []
        for d in pick.plan(self.cfg, y, self.manifests, self.ig_state, self.state, now, self.root):
            rec = self.state["batches"].get(d.key) or {}
            m = self.manifests.get(d.key) or {}
            open_ = d.status in ("due", "waiting")
            if rec.get("status") in ("posting", "unsure"):
                d.status = "held"
                d.reason = "a post was sent without a clear answer; see the issue (never sent again by itself)"
            elif (m.get("linkedin") or {}).get("skip") and open_:
                d.status, d.reason = "skip", "the manifest says \"linkedin\": {\"skip\": true}"
            else:
                lane_start = str(lane_settings(self.s, d.kind).get("start_date") or "")
                if lane_start and key_date(d.key) < lane_start and open_:
                    d.status, d.reason = "skip", f"trial date is before the {d.lane} lane's start_date {lane_start}"
                elif not self.s.get("start_date") and open_ and self.first_day(d) < live:
                    d.status, d.reason = "skip", f"its first slot was before LinkedIn went live ({live}), no backfill"
            d.reason = as_linkedin(d.reason)
            out.append(d)
        return out

    def post_next(self):
        decisions = self.plan()
        due = [d for d in decisions if d.status == "due"]
        if not due:
            nxt = next((d for d in decisions if d.status == "waiting"), None)
            self.log("No LinkedIn post is due." + (f" Next: {nxt.key} ({nxt.reason})." if nxt else ""))
            return None
        if self.posts_today() >= int(self.s.get("max_posts_per_day", 2)):
            self.log(f"Already {self.posts_today()} LinkedIn posts today (max_posts_per_day). Waiting until tomorrow.")
            return None
        if self.budget.left() < 2:
            self.log("The LinkedIn call limit for today is used up. Posting waits until tomorrow.")
            return None
        for d in due:
            L = with_music_override(lane_settings(self.s, d.kind), self.manifests.get(d.key), "linkedin")
            mode = L.get("music", "none")
            track = None
            if mode != "none":
                rec = self.state["batches"].get(d.key) or {}
                track = self._track(d.key, rec, L)
                if track is None:
                    why = self._music_problem(L)
                    self.log(f"{d.key}: needs LinkedIn music but {why}. Not posting it without music; waiting.")
                    if not self.dry:
                        self.issue_once("LinkedIn music missing",
                                        f"The LinkedIn robot needs music for {d.lane} videos but {why}.\n\n"
                                        "Add the LinkedIn tracks (our own Suno instrumentals) to the `linkedin/` "
                                        "folder of the private humiwell/humiwell-music repo. The podcast lane "
                                        f"uses `{lane_settings(self.s, 'podcast').get('track')}` (linkedin: podcast: "
                                        "track in config.yml); B-roll rotates through every file in the folder. "
                                        "Nothing is posted without music; the robot tries again every run. "
                                        "Close this issue once the tracks are in.")
                        self.persist()
                    continue
            return self._post(d, L, mode, track)
        return None

    # ---- 3. catch-up of older videos -------------------------------------------------
    def catch_up_settings(self):
        c = self.s.get("catch_up") or {}
        span = str(c.get("span") or "").strip()
        if not span or ".." not in span:
            return None
        lo, hi = (x.strip() for x in span.split("..", 1))
        return dict(c, lo=lo, hi=hi)

    def catch_up_plan(self, now=None):
        """Older B-roll winners and podcasts (already on Instagram and YouTube) inside catch_up.span that are not
        on LinkedIn yet, oldest first. Same winner pick, music and never-twice record as normal posts."""
        c = self.catch_up_settings()
        if not c:
            return []
        lanes = [str(x) for x in (c.get("lanes") or ["broll", "podcast"])]
        from reels.common import batch_kind
        normal = {d.key for d in self.plan(now) if d.status in ("due", "waiting", "held")}
        keys = {k: m for k, m in self.manifests.items()
                if c["lo"] <= key_date(k) <= c["hi"] and batch_kind(m) in lanes and k not in normal}
        y = dict(self.s, start_date=c["lo"], max_age_days=10_000)
        for lane in lanes:              # no waiting for today's slot: an old batch is due at once
            key = {"broll": "broll", "podcast": "podcast", "song": "song", "talking-head": "talking_head"}[lane]
            y[key] = dict(lane_settings(self.s, lane), slot="00:00")
        out = []
        for d in pick.plan(self.cfg, y, keys, self.ig_state, self.state, now or self.now, self.root):
            rec = self.state["batches"].get(d.key) or {}
            m = self.manifests.get(d.key) or {}
            if rec.get("status") in ("posting", "unsure"):
                d.status, d.reason = "held", "a post was sent without a clear answer; see the issue"
            elif (m.get("linkedin") or {}).get("skip") and d.status == "due":
                d.status, d.reason = "skip", "the manifest says \"linkedin\": {\"skip\": true}"
            d.reason = as_linkedin(d.reason)
            out.append(d)
        return out

    def catch_up_wait(self):
        """Why a catch-up post can't go now (None = it can). Spread out so the Page never gets a burst."""
        c = self.catch_up_settings()
        if not c:
            return "catch-up is off"
        tz = local_tz(self.cfg)
        local = self.now.astimezone(tz)
        start, end = (str(c.get("hours") or "08:00-21:00")).split("-")
        hm = local.strftime("%H:%M")
        if not (start <= hm < end):
            return f"catch-up posts only go out between {start} and {end} UK"
        done_today = sum(1 for _, r in self.recs() if r.get("catch_up") and r.get("claimed_at")
                         and datetime.fromisoformat(r["claimed_at"]).astimezone(tz).date() == self.today())
        if done_today >= int(c.get("per_day", 5)):
            return f"already {done_today} catch-up posts today (catch_up.per_day)"
        gap = int(c.get("gap_minutes", 120))
        last = max((datetime.fromisoformat(r["claimed_at"]) for _, r in self.recs() if r.get("claimed_at")),
                   default=None)
        if last and (self.now - last).total_seconds() < gap * 60:
            return f"the last LinkedIn post was under {gap} minutes ago"
        for lane in ("podcast", "broll"):   # leave the normal slots clear
            L = lane_settings(self.s, lane)
            if not L.get("enabled", True):
                continue
            hh, mm = (int(x) for x in str(L.get("slot", "18:00")).split(":"))
            slot = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if 0 <= (slot - local).total_seconds() < int(c.get("clear_before_slot_minutes", 60)) * 60:
                return f"the normal {lane} post is due at {L.get('slot')}"
        if self.budget.left() < int(c.get("keep_calls", 30)):
            return f"fewer than {c.get('keep_calls', 30)} LinkedIn calls left today (kept for the normal posts)"
        return None

    def catch_up_next(self):
        due = [d for d in self.catch_up_plan() if d.status == "due"]
        if not due:
            return None
        why = self.catch_up_wait()
        if why:
            self.log(f"Catch-up: {len(due)} older video(s) still to post. Not now: {why}.")
            return None
        for d in due:
            L = with_music_override(lane_settings(self.s, d.kind), self.manifests.get(d.key), "linkedin")
            mode, track = L.get("music", "none"), None
            if mode != "none":
                track = self._track(d.key, self.state["batches"].get(d.key) or {}, L)
                if track is None:
                    self.log(f"Catch-up: {d.key} needs LinkedIn music but {self._music_problem(L)}. Skipped for now.")
                    continue
            self.log(f"Catch-up: posting older {d.lane} {d.key} ({len(due)} left before this one).")
            self.state["batches"].setdefault(d.key, {})["catch_up"] = True
            return self._post(d, L, mode, track)
        return None

    def _track(self, key, rec, L):
        tracks = self.media.tracks() if self.media else []
        if not L.get("track"):
            # A rotating lane (B-roll) never uses another lane's fixed track (the podcast bed stays the podcast's).
            fixed = {Path(str(x.get("track"))).name for x in (lane_settings(self.s, k) for k in ("podcast", "broll", "talking_head", "song"))
                     if isinstance(x, dict) and x.get("track")}
            tracks = [t for t in tracks if t.name not in fixed]
        return pick_track(tracks, key, (rec.get("music") or {}).get("track"), L.get("track"))

    def _music_problem(self, L):
        problem = getattr(getattr(self.media, "music", None), "problem", None)
        if problem:
            return problem
        if L.get("track") and self.media and self.media.tracks():
            return f"its track {L['track']} is not in the music repo's linkedin/ folder"
        return "no LinkedIn music tracks were found"

    def notion_caption(self, key):
        """The "LinkedIn caption" property of the batch's Notion row, if there is one (never stops the robot)."""
        if self.notion is None:
            return None
        from reels import notion as N
        m = self.manifests.get(key) or {}
        page = ((self.ig_state.get("days") or {}).get(key, {}).get("notion") or {}).get("page") \
            or N.page_id(m.get("notion_page") or "")
        try:
            return X.notion_caption(self.notion, page)
        except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
            self.log(f"  {key}: could not read the Notion row for a LinkedIn caption ({e}).")
            return None

    def build(self, d):
        """(caption, where the caption came from, video title, video url) for one decision."""
        m = self.manifests[d.key]
        ig_day = (self.ig_state.get("days") or {}).get(d.key) or {}
        caption, source = X.caption(m, self.s, ig_day.get("caption"), self.notion_caption(d.key), self.keywords)
        v = next(x for x in m["variants"] if x["id"] == d.variant)
        url = video_url(dict(self.cfg, hosting="release"), d.key, v["file"])
        return caption, source, X.video_title(v.get("hook", "")), url

    def missing_captions(self, decisions=None):
        """Coming batches (due or waiting) with no manifest linkedin.caption and no Notion "LinkedIn caption",
        so a LinkedIn caption can be written ahead of time."""
        out = []
        for d in decisions if decisions is not None else self.plan():
            if d.status not in ("due", "waiting"):
                continue
            if str(((self.manifests.get(d.key) or {}).get("linkedin") or {}).get("caption") or "").strip():
                continue
            if self.notion_caption(d.key):
                continue
            out.append(d)
        return out

    def _post(self, d, L, mode, track):
        caption, source, title, url = self.build(d)
        music = {"track": track.name, "mode": mode} if track else {"mode": "none"}
        self.log(f"{d.key}: {d.lane}, version {d.variant} ({d.reason}). Music: {music.get('track') or 'own sound'}.")
        self.log(f"  caption ({source}):\n    " + caption.replace("\n", "\n    "))
        if self.dry:
            self.log(f"[DRY RUN] would post {url} to the LinkedIn Page")
            return "dry"
        rec = self.state["batches"].setdefault(d.key, {})
        rec.setdefault("status", "pending")
        try:
            path = self.media.prepare(url, d.key, d.variant, mode, L, track)
            data = path.read_bytes()
        except Exception as e:  # noqa: BLE001 - a broken download or ffmpeg run must not stop the robot
            return self._upload_problem(d.key, rec, f"could not get the video ready: {e}")
        try:
            video_urn = self.page.upload_video(data, self.log)
            self.page.wait_available(video_urn, self.log)
        except BudgetSpent as e:
            self.log(f"  {e.message}. The upload is tried again tomorrow (nothing was posted).")
            self.persist()
            return "budget"
        except LinkedInError as e:
            if e.login_problem:
                self.log("  LinkedIn says the login does not work any more. The login check opens an issue.")
                self.state.setdefault("token", {})["checked_at"] = None
            return self._upload_problem(d.key, rec, str(e))

        # Claim: saved on GitHub before the post call goes out.
        before = dict(rec)
        rec.update(status="posting", claimed_at=self.now.isoformat(), variant=d.variant, reason=d.reason,
                   video_urn=video_urn, music=music, title=title, caption_source=source)
        if not self.persist(f"LinkedIn robot: posting {d.key}"):
            self.log("  could not save the claim to GitHub, so not posting (avoids a duplicate).")
            self.state["batches"][d.key] = before
            self._save(self.state)
            return "error"
        try:
            urn = self.page.create_post(caption, video_urn, title)
        except Uncertain as e:
            rec.update(status="unsure", error=str(e)[:500])
            self.log(f"  no clear answer from LinkedIn ({e}). Not sending it again.")
            self.issue_once(f"LinkedIn post unclear for {d.key}",
                            f"The LinkedIn robot sent the post for {d.key} (version {d.variant}) but got no clear "
                            f"answer:\n\n```\n{e}\n```\n\nIt may or may not be on the Humiwell Page. Check the Page. "
                            "If it is not there, delete this batch's entry in state/linkedin.json and the robot "
                            "posts it at the next slot. The robot never sends it again by itself.")
            self.persist()
            return "unsure"
        except BudgetSpent as e:
            rec.update(status="pending", error=e.message)       # nothing was sent
            rec.pop("claimed_at", None)
            self.persist()
            return "budget"
        except LinkedInError as e:
            rec.update(status="failed", error=str(e)[:500])
            self.log(f"  LinkedIn refused the post: {e}")
            self.issue_once(f"LinkedIn post failed for {d.key}",
                            f"LinkedIn refused the post for {d.key} (version {d.variant}), so nothing was posted:"
                            f"\n\n```\n{e}\n```\n\nThe robot does not try this batch again. Fix the cause, then delete "
                            "this batch's entry in state/linkedin.json to try again.")
            self.persist()
            return "failed"
        rec.update(status="posted", post_urn=urn, video_id=urn, url=post_link(urn), posted_at=self.now.isoformat())
        rec.pop("error", None)
        self.log(f"  posted: {rec['url']}")
        self.persist(f"LinkedIn robot: {d.key} on LinkedIn")
        return "posted"

    def _upload_problem(self, key, rec, why):
        rec["upload_errors"] = rec.get("upload_errors", 0) + 1
        rec["error"] = str(why)[:500]
        self.log(f"  {key}: {why}")
        if rec["upload_errors"] >= int(self.s.get("max_attempts", 3)):
            rec["status"] = "failed"
            self.issue_once(f"LinkedIn upload failed for {key}",
                            f"The LinkedIn robot tried {rec['upload_errors']} times to get {key} ready and uploaded, "
                            f"and gave up. Nothing was posted. Last problem:\n\n```\n{why}\n```\n\n"
                            "To try again, delete this batch's entry in state/linkedin.json.")
        self.persist()
        return "error"

    def update_notion(self):
        """The post's link in the row's "LinkedIn" column, once (older posts in state are back-filled the same way).
        Rows without the column or that can't be found are skipped; Notion never stops the robot."""
        if self.notion is None:
            return
        from reels import notion as N
        try:
            N.write_lane_links(self.notion, self.cfg, "LinkedIn", self.state["batches"], ("posted",),
                               self.ig_state, self.manifests, self.dry, self.log)
        except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
            self.log(f"Notion step failed: {e}")

    # ---- the whole run --------------------------------------------------------
    def run(self):
        if not self.dry and not self.state.get("live_since"):
            self.state["live_since"] = self.today().isoformat()
            self.log(f"LinkedIn goes live today ({self.state['live_since']}): nothing older is posted.")
        self.recover()
        posted = self.post_next()
        if not posted and not self.dry:
            self.catch_up_next()
        self.update_notion()
        self.persist()
        return 0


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
