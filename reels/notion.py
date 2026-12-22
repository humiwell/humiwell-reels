"""Keeps the Notion calendars in step with the robot.

- As soon as the first version of a day has been posted, the day's Notion row gets Status "Posted".
- When the results issue for a day with several versions is written (B-roll and talking head), the row
  gets the winner: whichever of "Winner", "Winner hook", "Winner link" and "Winner note" the database has.
- Every lane writes its own post link into its own link column on the row ("Instagram", "YouTube", "TikTok",
  "LinkedIn", "X", "Pinterest") with write_link() below: once per link, remembered in that lane's state, tried again
  on later runs if Notion failed, and skipped quietly where the database has no such column (talking heads, songs).

Notion never holds up posting: any problem is logged, kept in the state and tried again next run.
The row is found by the manifest's optional "notion_page" (a page id or link), otherwise by its Date:
trial date + notion.<lane>.days_after_trial (B-roll reels go on the feed 3 days after the trial).
Needs the NOTION_TOKEN secret, from a Notion integration that is connected to the three databases.
"""
import json
import os
import re
from datetime import date, timedelta

import requests

from . import results
from .common import FEED_KINDS, key_date, key_kind, open_issue

API = "https://api.notion.com/v1"
VERSION = "2025-09-03"
# When a date has more than one row, these statuses mark the one the robot is posting.
LIVE_STATUSES = ("Approved", "Scheduled", "Posted", "Hooks approved")
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast",
             "parable": "parable"}


class NotionError(Exception):
    pass


class Notion:
    def __init__(self, token, session=None):
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Notion-Version": VERSION,
                               "Content-Type": "application/json"})
        self._schemas = {}

    def _call(self, method, path, body=None):
        r = self.s.request(method, f"{API}/{path}", data=None if body is None else json.dumps(body), timeout=30)
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = r.text[:200]
            raise NotionError(f"HTTP {r.status_code}: {msg}")
        return r.json()

    def schema(self, data_source):
        if data_source not in self._schemas:
            self._schemas[data_source] = self._call("GET", f"data_sources/{data_source}").get("properties", {})
        return self._schemas[data_source]

    def rows_on(self, data_source, day):
        body = {"filter": {"property": "Date", "date": {"equals": day}}, "page_size": 20}
        return self._call("POST", f"data_sources/{data_source}/query", body).get("results", [])

    def page(self, page_id):
        return self._call("GET", f"pages/{page_id}")

    def blocks(self, block_id):
        out, cursor = [], None
        for _ in range(5):
            q = f"blocks/{block_id}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            body = self._call("GET", q)
            out += body.get("results", [])
            cursor = body.get("next_cursor")
            if not body.get("has_more") or not cursor:
                break
        return out

    def update(self, page_id, properties):
        return self._call("PATCH", f"pages/{page_id}", {"properties": properties})

    def set_url(self, page_id, prop, url):
        return set_url(self, page_id, prop, url)


def make_client():
    # strip() also drops the invisible BOM Windows PowerShell adds when a secret is piped to gh.
    token = os.environ.get("NOTION_TOKEN", "").replace("\ufeff", "").strip()
    return Notion(token) if token else None


def client_for(cfg):
    """A client for the follower robots' link write-back, or None (Notion off, or no NOTION_TOKEN). Never raises."""
    try:
        return make_client() if (cfg.get("notion") or {}).get("enabled") else None
    except Exception:  # noqa: BLE001 - Notion is optional for the follower robots
        return None


def page_id(text):
    """A page id from an id or a Notion link (the last 32 hex characters)."""
    found = re.findall(r"(?<![0-9a-fA-F])([0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?"
                       r"[0-9a-fA-F]{12})(?![0-9a-fA-F])", str(text or ""))
    return found[-1].replace("-", "").lower() if found else None


def _plain(block):
    data = block.get(block.get("type", ""), {}) or {}
    return "".join(t.get("plain_text", "") for t in data.get("rich_text", []))


def page_caption(client, page_id):
    """The Instagram caption written on a podcast or parable page: the first code block under a "Caption" heading."""
    seen_heading = False
    for b in client.blocks(page_id):
        t = b.get("type", "")
        if t.startswith("heading_"):
            if seen_heading:
                return None
            seen_heading = "caption" in _plain(b).lower() and "youtube" not in _plain(b).lower()
        elif seen_heading and t == "code":
            return _plain(b).strip() or None
    return None


def _status_of(page):
    prop = (page.get("properties") or {}).get("Status") or {}
    val = prop.get("select") or prop.get("status") or {}
    return val.get("name")


def find_row(client, lane_cfg, key, manifest):
    """The Notion page id for a batch, or raises NotionError saying why it can't be found."""
    if manifest and manifest.get("notion_page"):
        pid = page_id(manifest["notion_page"])
        if pid:
            return pid
    day = (date.fromisoformat(key_date(key)) + timedelta(days=int(lane_cfg.get("days_after_trial", 0)))).isoformat()
    rows = client.rows_on(lane_cfg["data_source"], day)
    if len(rows) > 1:
        rows = [r for r in rows if _status_of(r) in LIVE_STATUSES] or rows
    if len(rows) != 1:
        raise NotionError(f"{len(rows)} rows dated {day}, so the robot can't tell which one is {key}")
    return rows[0]["id"].replace("-", "")


def _value(prop_type, value):
    if prop_type in ("select", "status"):
        return {prop_type: {"name": str(value)[:100]}}
    if prop_type == "url":
        return {"url": value or None}
    if prop_type == "rich_text":
        return {"rich_text": [{"type": "text", "text": {"content": str(value)[:2000]}}]}
    return None


def props_for(schema, wanted):
    """Only the properties the database actually has, written in the right shape for their type."""
    out = {}
    for name, value in wanted.items():
        if value is None or name not in schema:
            continue
        v = _value(schema[name].get("type"), value)
        if v is not None:
            out[name] = v
    return out


def winner_fields(report):
    top = next((r for r in report.get("variants", []) if r.get("variant") == report.get("winner")), {})
    note = ("Winner. " if report.get("trusted") else "Early leader, not trusted yet. ") + str(report.get("why", ""))
    if top.get("watch_pct") is not None:
        note += f" Watch {top['watch_pct']}%, reach {top.get('reach')}."
    return {"Winner": report.get("winner"), "Winner hook": top.get("hook"),
            "Winner link": top.get("permalink"), "Winner note": note.strip()}


def _started_posting(day):
    """True once any version of the day is live (Sajjad, 28 Nov 2026: Posted from the first version)."""
    return any(v.get("status") == "posted" for v in day.get("variants", {}).values())


def _report(key):
    path = results.ROOT / "results" / f"{key}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def check(cfg, manifests, client=None, log=print):
    """Read-only: for each lane, opens the database and finds the row for its first trial day from today."""
    client = client or make_client()
    if client is None:
        log("NOTION_TOKEN is not set.")
        return 1
    n_cfg = cfg.get("notion") or {}
    today = date.today().isoformat()
    bad = 0
    for kind, lane in LANE_KEYS.items():
        lane_cfg = n_cfg.get(lane) or {}
        if not lane_cfg.get("data_source"):
            continue
        try:
            schema = client.schema(lane_cfg["data_source"])
            missing = [p for p in ("Status", "Date") if p not in schema]
            log(f"{lane}: database OK ({len(schema)} properties){'; missing ' + str(missing) if missing else ''}")
            keys = sorted(k for k in manifests if key_kind(k) == kind and key_date(k) >= today)
            if keys:
                pid = find_row(client, lane_cfg, keys[0], manifests.get(keys[0]))
                log(f"  next day {keys[0]} -> row {pid}")
                if kind in FEED_KINDS:
                    cap = page_caption(client, pid)
                    log(f"  status {_status_of(client.page(pid))!r}; caption on the page: "
                        + (f"{len(cap)} characters, starts {cap.splitlines()[0][:60]!r}" if cap else "NONE FOUND"))
            else:
                log("  no upcoming batch to look up")
        except (NotionError, requests.RequestException) as e:
            bad += 1
            log(f"{lane}: PROBLEM {e}")
    return 1 if bad else 0


def run(cfg, state, manifests, client=None, log=print):
    n_cfg = cfg.get("notion") or {}
    if not n_cfg.get("enabled", False):
        return
    if client is None:
        client = make_client()
    if client is None:
        log("Notion: NOTION_TOKEN is not set, so Notion is not updated.")
        return
    dry = cfg.get("dry_run", True)
    start = str(n_cfg.get("start_date", "2000-01-01"))
    posted_name = n_cfg.get("posted_status", "Posted")
    for key, day in sorted(state.get("days", {}).items()):
        lane_cfg = n_cfg.get(LANE_KEYS.get(key_kind(key), ""), {})
        if key_date(key) < start or not lane_cfg.get("data_source"):
            continue
        if (manifests.get(key) or {}).get("notion") is False:
            continue        # a batch with no Notion row on purpose (the app launch films), so no issue either
        rec = day.setdefault("notion", {})
        want_posted = not rec.get("posted") and _started_posting(day)
        report = _report(key) if day.get("results_done") and not rec.get("winner") else None
        want_winner = bool(report and report.get("winner") and len(report.get("variants", [])) > 1)
        if not (want_posted or want_winner):
            continue
        try:
            schema = client.schema(lane_cfg["data_source"])
            if not rec.get("page"):
                rec["page"] = find_row(client, lane_cfg, key, manifests.get(key))
            if want_posted:
                props = props_for(schema, {"Status": posted_name})
                if dry:
                    log(f"Notion (dry run): would set {key} to {posted_name}")
                else:
                    client.update(rec["page"], props)
                    rec["posted"] = True
                    log(f"Notion: {key} set to {posted_name}")
            if want_winner:
                props = props_for(schema, winner_fields(report))
                if dry:
                    log(f"Notion (dry run): would add winner {report['winner']} to {key}")
                else:
                    if props:
                        client.update(rec["page"], props)
                    rec["winner"] = report["winner"]
                    log(f"Notion: {key} winner {report['winner']}")
            rec.pop("error", None)
        except (NotionError, requests.RequestException) as e:
            msg = str(e)
            log(f"Notion: could not update {key}: {msg}")
            if rec.get("error") != msg:
                rec["error"] = msg
                open_issue(f"Notion not updated for {key}",
                           f"The robot could not update the Notion row for {key}: {msg}\n\n"
                           "Posting is not affected. The robot tries again every run. If the row can't be found, "
                           "add \"notion_page\" (the row's link) to the day's manifest. If it says the page or "
                           "database is not shared, connect the Humiwell robot integration to the database "
                           "(... menu, Connections).", dry)
    instagram_links(cfg, state, manifests, client, dry, log)


# ---- post links (every lane) ----------------------------------------------------
LINK_MAX_TRIES = 12             # a link Notion keeps refusing is tried this many runs, then left alone
INSTAGRAM_PROP = "Instagram"
INSTAGRAM_KINDS = ("broll", "podcast", "parable")


def set_url(client, page_id, prop, url):
    """Puts url into the page's URL property prop. False (nothing written) when the page has no URL property of
    that name, so databases without the column never break. No call is made when the value is already there."""
    current = ((client.page(page_id).get("properties") or {}).get(prop)) or {}
    if current.get("type") != "url":
        return False
    if current.get("url") != url:
        client.update(page_id, {prop: {"url": url}})
    return True


def lane_config(cfg, key):
    return ((cfg.get("notion") or {}).get(LANE_KEYS.get(key_kind(key), "")) or {})


def resolve_page(client, cfg, key, ig_state=None, manifests=None):
    """The batch's Notion row: the page the Instagram robot found (state days[key].notion.page), else the
    manifest's notion_page, else the row with the right Date in the lane's database."""
    pid = ((((ig_state or {}).get("days") or {}).get(key) or {}).get("notion") or {}).get("page")
    if pid:
        return pid
    m = (manifests or {}).get(key) or {}
    pid = page_id(m.get("notion_page") or "")
    if pid:
        return pid
    lane_cfg = lane_config(cfg, key)
    if not lane_cfg.get("data_source"):
        raise NotionError(f"no Notion database is set for {key_kind(key)} batches")
    return find_row(client, lane_cfg, key, m)


def write_link(client, cfg, key, prop, url, mem, ig_state=None, manifests=None, dry=False, log=print):
    """Writes one post link into the batch's Notion row, once.

    mem is a dict kept in the lane's own state (the batch record's "notion"): it remembers the page, the link
    written ("link") and failed tries. Returns written | done | missing | skipped | dry | error | gave_up | off.
    Never raises: Notion must never stop a robot from posting."""
    if client is None or not url:
        return "off"
    if ((manifests or {}).get(key) or {}).get("notion") is False:
        return "off"            # "notion": false = no row of its own; never write into another batch's row
    if mem.get("link") == url or (mem.get("done") and "link" not in mem):
        return "done"           # "done" without "link": written by the Shorts robot before 13 Dec 2026
    if mem.get("link_skipped") == url:
        return "skipped"
    if mem.get("link_for") == url and int(mem.get("link_tries", 0)) >= LINK_MAX_TRIES:
        return "gave_up"
    try:
        ds = lane_config(cfg, key).get("data_source")
        if ds and (client.schema(ds).get(prop) or {}).get("type") != "url":
            return "missing"    # no such link column in that database: quiet, and checked again next run
        page = mem.get("page") or resolve_page(client, cfg, key, ig_state, manifests)
        if dry:
            log(f"Notion (dry run): would add the {prop} link to {key}")
            return "dry"
        mem["page"] = page
        if not set_url(client, page, prop, url):
            mem["link_skipped"] = url
            log(f"Notion: {key}'s row has no {prop} link property, skipped")
            return "skipped"
        mem["link"] = url
        for k in ("link_tries", "link_for", "link_error", "link_skipped"):
            mem.pop(k, None)
        log(f"Notion: {prop} link added to {key}")
        return "written"
    except Exception as e:  # noqa: BLE001 - Notion must never stop the robot
        if mem.get("link_for") != url:
            mem["link_for"], mem["link_tries"] = url, 0
        mem["link_tries"] = int(mem.get("link_tries", 0)) + 1
        mem["link_error"] = str(e)[:300]
        log(f"Notion: could not add the {prop} link to {key} ({e}). Trying again next run.")
        return "error"


def write_lane_links(client, cfg, prop, batches, statuses=("posted",), ig_state=None, manifests=None, dry=False,
                     log=print):
    """write_link for every batch record in a follower lane's state that has a status in statuses and a "url".
    Covers new posts and the back-fill of older ones alike. Returns {result: count}."""
    counts = {}
    if client is None:
        return counts
    for key, rec in sorted((batches or {}).items()):
        if rec.get("status") not in statuses or not rec.get("url"):
            continue
        mem = rec.setdefault("notion", {})
        r = write_link(client, cfg, key, prop, rec["url"], mem, ig_state, manifests, dry, log)
        if not mem:
            rec.pop("notion", None)
        counts[r] = counts.get(r, 0) + 1
    return counts


def instagram_link(key, day):
    """The Instagram link for a batch's row: the post for a one-version batch (podcast), the winner's post for a
    B-roll day once its results are written (the same link as "Winner link"). None until there is one."""
    variants = day.get("variants") or {}
    posted = {v: r.get("permalink") for v, r in variants.items() if r.get("status") == "posted" and r.get("permalink")}
    if key_kind(key) in FEED_KINDS or (len(variants) == 1 and posted):
        return next(iter(posted.values()), None)
    if not day.get("results_done"):
        return None
    report = _report(key) or {}
    if not report.get("winner"):
        return None
    return winner_fields(report).get("Winner link") or posted.get(report["winner"])


def instagram_links(cfg, state, manifests, client, dry=False, log=print):
    """The Instagram robot's part: the "Instagram" link on every podcast, parable and B-roll row it can find."""
    counts = {}
    for key, day in sorted(state.get("days", {}).items()):
        if key_kind(key) not in INSTAGRAM_KINDS:
            continue
        url = instagram_link(key, day)
        if not url:
            continue
        mem = day.setdefault("notion", {})
        r = write_link(client, cfg, key, INSTAGRAM_PROP, url, mem, state, manifests, dry, log)
        if not mem:
            day.pop("notion", None)
        counts[r] = counts.get(r, 0) + 1
    return counts
