"""One run of the Pinterest robot. It pins the same videos the YouTube Shorts robot picks (shorts/pick.py) as video
Pins on the Humiwell business account: the podcast after Instagram has posted it (11:45 UK) and the winning B-roll
(18:00 UK). Safe to run again and again: a batch with a Pin never pins again.

Order of a run (the login was already checked by pinterest/auth.py):
1. A Pin a crashed run left half done ("posting") becomes "unsure" with an issue. It is never sent again.
2. Pin at most ONE due video: get the file ready (our own file plus our own Suno music), upload it (upload steps
   may be tried again), wait until Pinterest has processed it, then the never-twice part:
   mark the batch "posting" and save that to GitHub first (no save, no Pin), then send the Pin ONCE.
   No clear answer = "unsure" and an issue, never a second try.

Pinterest's sandbox cannot make video Pins, so with api_base on the sandbox the robot always runs in practice mode.
Every Pinterest call is counted per UK day in state/pinterest.json ("calls").
"""
import base64
import subprocess
from datetime import datetime
from pathlib import Path

from reels.common import key_date, local_tz, open_issue, video_url, with_music_override
from reels.results import issue_due
from shorts import pick
from shorts.media import ffmpeg_bin, pick_track

from . import store
from . import text as X
from .api import BudgetSpent, PinterestError, RateLimited, Uncertain, pin_link
from .settings import is_sandbox, lane_settings


def as_pinterest(reason):
    return reason.replace("on YouTube", "on Pinterest").replace("state/youtube.json", "state/pinterest.json")


def cover_frame(video, seconds=1.0, run=subprocess.run):
    """A JPEG still from the video (for the Pin's cover), as base64. None if ffmpeg could not make one."""
    out = Path(video).with_suffix(".cover.jpg")
    r = run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-ss", f"{float(seconds):.2f}", "-i", str(video),
             "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        return None
    return base64.b64encode(out.read_bytes()).decode()


class Budget:
    """Counts Pinterest calls per UK day (state "calls"). The last call of the day is kept for a Pin."""

    def __init__(self, state, cfg, s, now):
        self.limit = int(s.get("daily_call_limit", 250))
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
            raise BudgetSpent(f"the robot's limit of {self.limit} Pinterest calls today is used up")
        self.calls["count"] = int(self.calls.get("count", 0)) + n


class Robot:
    def __init__(self, cfg, s, account, manifests, ig_state, pstate, now, media=None, sync=store.git_sync,
                 save=store.save, log=print, root=None, keywords=None, cover=cover_frame, notion_client=None):
        self.cfg, self.s, self.account = cfg, s, account
        self.notion = notion_client
        self.manifests, self.ig_state, self.state = manifests, ig_state, pstate
        self.now, self.media = now, media
        self._sync, self._save, self.log = sync, save, log
        self.root = root or store.ROOT
        self.cover = cover
        self.dry = bool(s.get("dry_run", True))
        self.sandbox_practice = is_sandbox(s) and not self.dry
        if self.sandbox_practice:
            self.dry = True             # Pinterest's sandbox cannot make video Pins (docs: Sandbox)
        self.keywords = keywords if keywords is not None else X.LX.load_keywords()
        self.budget = Budget(self.state, cfg, s, now)
        if account is not None:
            account.spend = lambda n=1, final=False: self.budget.spend(n, final)

    # ---- helpers -------------------------------------------------------------
    def persist(self, message="Pinterest robot: update state"):
        if self.dry:
            return True
        self._save(self.state)
        return self._sync(message)

    def issue_once(self, title, body):
        if title in self.state["issues"]:
            return
        open_issue(title, body, self.dry, labels=("robot", "pinterest"))
        if not self.dry:
            self.state["issues"][title] = self.now.isoformat()

    def recs(self, *statuses):
        for key, rec in sorted(self.state["batches"].items()):
            if not statuses or rec.get("status") in statuses:
                yield key, rec

    def today(self):
        return self.now.astimezone(local_tz(self.cfg)).date()

    def live_since(self):
        """No backfill: with start_date empty, nothing due before the first live run is pinned."""
        return self.state.get("live_since") or self.today().isoformat()

    # ---- 1. crash recovery ---------------------------------------------------------
    def recover(self):
        for key, rec in list(self.recs("posting")):
            rec["status"] = "unsure"
            self.issue_once(f"Pinterest Pin unclear for {key}",
                            f"The Pinterest robot started pinning {key} at {rec.get('claimed_at')} and never heard "
                            "back (the run stopped). It may or may not be on the Humiwell Pinterest. Check the board. "
                            "If it is not there, delete this batch's entry in state/pinterest.json and the robot "
                            "pins it at the next slot (if it is still under max_age_days old). "
                            "The robot never sends it again by itself.")
            self.persist()

    # ---- 2. plan and post ------------------------------------------------------------
    def posts_today(self):
        tz = local_tz(self.cfg)
        n = 0
        for _, rec in self.recs():
            when = rec.get("claimed_at")
            if when and rec.get("status") != "pending" and datetime.fromisoformat(when).astimezone(tz).date() == self.today():
                n += 1
        return n

    def first_day(self, d):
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
                d.reason = "a Pin was sent without a clear answer; see the issue (never sent again by itself)"
            elif (m.get("pinterest") or {}).get("skip") and open_:
                d.status, d.reason = "skip", "the manifest says \"pinterest\": {\"skip\": true}"
            else:
                lane_start = str(lane_settings(self.s, d.kind).get("start_date") or "")
                if lane_start and key_date(d.key) < lane_start and open_:
                    d.status, d.reason = "skip", f"trial date is before the {d.lane} lane's start_date {lane_start}"
                elif not self.s.get("start_date") and open_ and self.first_day(d) < live:
                    d.status, d.reason = "skip", f"its first slot was before Pinterest went live ({live}), no backfill"
            d.reason = as_pinterest(d.reason)
            out.append(d)
        return out

    def post_next(self):
        decisions = self.plan()
        due = [d for d in decisions if d.status == "due"]
        if not due:
            nxt = next((d for d in decisions if d.status == "waiting"), None)
            self.log("No Pin is due." + (f" Next: {nxt.key} ({nxt.reason})." if nxt else ""))
            return None
        if self.posts_today() >= int(self.s.get("max_posts_per_day", 2)):
            self.log(f"Already {self.posts_today()} Pins today (max_posts_per_day). Waiting until tomorrow.")
            return None
        if self.budget.left() < 2:
            self.log("The Pinterest call limit for today is used up. Pinning waits until tomorrow.")
            return None
        for d in due:
            L = with_music_override(lane_settings(self.s, d.kind), self.manifests.get(d.key), "pinterest")
            mode = L.get("music", "none")
            track = None
            if mode != "none":
                track = self._track(d.key, self.state["batches"].get(d.key) or {}, L)
                if track is None:
                    why = self._music_problem(L)
                    self.log(f"{d.key}: needs our own music but {why}. Not pinning it without music; waiting.")
                    if not self.dry:
                        self.issue_once("Pinterest music missing",
                                        f"The Pinterest robot needs music for {d.lane} videos but {why}.\n\n"
                                        "It uses only our own Suno tracks from the music repo folder set in "
                                        "pinterest: music: folder (config.yml). Nothing is pinned without music; "
                                        "the robot tries again every run. Close this issue once the tracks are in.")
                        self.persist()
                    continue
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
            return f"its track {L['track']} is not in the music folder"
        return "no music tracks were found"

    def build(self, d):
        """{title, description, source, link, alt_text, url, hook} for one decision."""
        m = self.manifests[d.key]
        ig_day = (self.ig_state.get("days") or {}).get(d.key) or {}
        v = next(x for x in m["variants"] if x["id"] == d.variant)
        hook = v.get("hook", "")
        desc, source = X.description(m, self.s, ig_day.get("caption"), self.keywords)
        title = X.title(hook, m)
        return {"title": title, "description": desc, "source": source, "hook": hook,
                "link": X.link(m, self.s, d.key, ig_day.get("caption"), self.keywords),
                "alt_text": X.alt_text(title, d.kind),
                "url": video_url(dict(self.cfg, hosting="release"), d.key, v["file"])}

    def board_id(self):
        """The board to pin to: pinterest: board_id, else the board called board_name (found once, remembered)."""
        if str(self.s.get("board_id") or "").strip():
            return str(self.s["board_id"]).strip()
        b = self.state.get("board") or {}
        if b.get("id") and b.get("name") == self.s.get("board_name") and b.get("api_base") == self.s.get("api_base"):
            return b["id"]
        found = self.account.find_board(self.s.get("board_name"))
        if not found:
            return None
        self.state["board"] = {"id": str(found["id"]), "name": self.s.get("board_name"),
                               "api_base": self.s.get("api_base")}
        return str(found["id"])

    def cover_source(self, path):
        if self.s.get("cover", "frame") == "frame":
            data = self.cover(path, self.s.get("cover_seconds", 1.0))
            if data:
                return {"cover_image_data": data, "cover_image_content_type": "image/jpeg"}
            self.log("  could not make a cover still, so Pinterest takes the frame itself.")
        return {"cover_image_key_frame_time": int(float(self.s.get("cover_seconds", 1.0)))}

    def _post(self, d, L, mode, track):
        pin = self.build(d)
        music = {"track": track.name, "mode": mode} if track else {"mode": "none"}
        self.log(f"{d.key}: {d.lane}, version {d.variant} ({d.reason}). Music: {music.get('track') or 'own sound'}.")
        self.log(f"  title: {pin['title']}")
        self.log(f"  description ({pin['source']}):\n    {pin['description']}")
        self.log(f"  link: {pin['link']}")
        if self.dry:
            why = " (sandbox: Pinterest's sandbox cannot make video Pins)" if self.sandbox_practice else ""
            self.log(f"[DRY RUN{why}] would pin {pin['url']} to the Humiwell Pinterest board")
            return "dry"
        rec = self.state["batches"].setdefault(d.key, {})
        rec.setdefault("status", "pending")
        try:
            board = self.board_id()
        except BudgetSpent as e:
            self.log(f"  {e.message}. Tried again tomorrow (nothing was pinned).")
            return "budget"
        except PinterestError as e:
            return self._upload_problem(d.key, rec, f"could not read the boards: {e}")
        if not board:
            self.log(f"  no board called {self.s.get('board_name')!r}. Nothing pinned.")
            self.issue_once("Pinterest board missing",
                            f"The Pinterest robot could not find the board {self.s.get('board_name')!r} on the "
                            "Humiwell account. Run the Pinterest workflow with step **boards** (it lists the boards "
                            "and makes this one if it is missing), or set pinterest: board_id in config.yml.")
            self.persist()
            return "error"
        try:
            path = self.media.prepare(pin["url"], d.key, d.variant, mode, L, track)
            data = path.read_bytes()
            cover = self.cover_source(path)
        except Exception as e:  # noqa: BLE001 - a broken download or ffmpeg run must not stop the robot
            return self._upload_problem(d.key, rec, f"could not get the video ready: {e}")
        try:
            media_id = self.account.upload_video(data, self.log)
            self.account.wait_ready(media_id, self.log)
        except BudgetSpent as e:
            self.log(f"  {e.message}. The upload is tried again tomorrow (nothing was pinned).")
            self.persist()
            return "budget"
        except RateLimited as e:
            self.log(f"  Pinterest says too many calls ({e.message}). Tried again next run (nothing was pinned).")
            self.persist()
            return "budget"
        except PinterestError as e:
            if e.login_problem:
                self.log("  Pinterest says the login does not work. The login is renewed next run.")
                self.state.setdefault("token", {})["expires_at"] = None
            return self._upload_problem(d.key, rec, str(e))

        # Claim: saved on GitHub before the Pin call goes out.
        before = dict(rec)
        rec.update(status="posting", claimed_at=self.now.isoformat(), variant=d.variant, reason=d.reason,
                   media_id=media_id, board_id=board, music=music, title=pin["title"], link=pin["link"],
                   description_source=pin["source"])
        if not self.persist(f"Pinterest robot: pinning {d.key}"):
            self.log("  could not save the claim to GitHub, so not pinning (avoids a duplicate).")
            self.state["batches"][d.key] = before
            self._save(self.state)
            return "error"
        try:
            pin_id = self.account.create_pin(board, pin["title"], pin["description"], pin["link"],
                                             pin["alt_text"], media_id, cover)
        except Uncertain as e:
            rec.update(status="unsure", error=str(e)[:500])
            self.log(f"  no clear answer from Pinterest ({e}). Not sending it again.")
            self.issue_once(f"Pinterest Pin unclear for {d.key}",
                            f"The Pinterest robot sent the Pin for {d.key} (version {d.variant}) but got no clear "
                            f"answer:\n\n```\n{e}\n```\n\nIt may or may not be on the Humiwell board. Check it. If "
                            "it is not there, delete this batch's entry in state/pinterest.json and the robot pins "
                            "it at the next slot. The robot never sends it again by itself.")
            self.persist()
            return "unsure"
        except (BudgetSpent, RateLimited) as e:
            rec.update(status="pending", error=e.message)       # nothing was made
            rec.pop("claimed_at", None)
            self.persist()
            return "budget"
        except PinterestError as e:
            rec.update(status="failed", error=str(e)[:500])
            self.log(f"  Pinterest refused the Pin: {e}")
            if e.login_problem:
                self.state.setdefault("token", {})["expires_at"] = None
            self.issue_once(f"Pinterest Pin failed for {d.key}",
                            f"Pinterest refused the Pin for {d.key} (version {d.variant}), so nothing was pinned:"
                            f"\n\n```\n{e}\n```\n\nThe robot does not try this batch again. Fix the cause, then delete "
                            "this batch's entry in state/pinterest.json to try again.")
            self.persist()
            return "failed"
        rec.update(status="posted", pin_id=pin_id, video_id=pin_id, url=pin_link(pin_id), posted_at=self.now.isoformat())
        rec.pop("error", None)
        self.log(f"  pinned: {rec['url']}")
        self.persist(f"Pinterest robot: {d.key} on Pinterest")
        return "posted"

    def _upload_problem(self, key, rec, why):
        rec["upload_errors"] = rec.get("upload_errors", 0) + 1
        rec["error"] = str(why)[:500]
        self.log(f"  {key}: {why}")
        if rec["upload_errors"] >= int(self.s.get("max_attempts", 3)):
            rec["status"] = "failed"
            self.issue_once(f"Pinterest upload failed for {key}",
                            f"The Pinterest robot tried {rec['upload_errors']} times to get {key} ready and uploaded, "
                            f"and gave up. Nothing was pinned. Last problem:\n\n```\n{why}\n```\n\n"
                            "To try again, delete this batch's entry in state/pinterest.json.")
        self.persist()
        return "error"

    def update_notion(self):
        """The post's link in the row's "Pinterest" column, once (older posts in state are back-filled the same way).
        Rows without the column or that can't be found are skipped; Notion never stops the robot."""
        if self.notion is None:
            return
        from reels import notion as N
        try:
            N.write_lane_links(self.notion, self.cfg, "Pinterest", self.state["batches"], ("posted",),
                               self.ig_state, self.manifests, self.dry, self.log)
        except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
            self.log(f"Notion step failed: {e}")

    # ---- the whole run --------------------------------------------------------
    def run(self):
        if self.sandbox_practice:
            self.log("api_base is Pinterest's SANDBOX, which cannot make video Pins: practice mode for this run. "
                     "Switch to production after Standard access (docs/PINTEREST.md).")
        if not self.dry and not self.state.get("live_since"):
            self.state["live_since"] = self.today().isoformat()
            self.log(f"Pinterest goes live today ({self.state['live_since']}): nothing older is pinned.")
        self.recover()
        self.post_next()
        self.update_notion()
        self.persist()
        return 0


def choose_variant(s, key, manifest, ig_day, root=None):
    """The version the robot would pin for this batch: the lane's letter, or the Instagram winner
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
