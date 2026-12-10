"""Posts a reel to the Humiwell Facebook Page (Page Reels API), after Instagram has posted it.

Instagram's own "share to Facebook" setting only works in the Instagram app, never for posts made through the API,
so the robot posts to the Page itself. Docs: developers.facebook.com/docs/video-api/guides/reels-publishing
(start session, upload the file to rupload.facebook.com, finish with video_state=PUBLISHED).

Needs the FB_PAGE_TOKEN secret: a never-expiring Page token with pages_manage_posts, pages_read_engagement and
pages_show_list (tools/connect_facebook.py makes it). Tokens are never printed.

Never twice: the claim is saved to GitHub before anything is sent. A run that stops part way never retries by
itself; it opens an issue instead, because Facebook may already show the reel.
"""
import os
from datetime import timedelta

import requests

from .common import key_date, local_tz, open_issue, save_state, video_url

GRAPH = "https://graph.facebook.com"
RUPLOAD = "https://rupload.facebook.com/video-upload"


class FacebookError(Exception):
    def __init__(self, message, sent=False):
        super().__init__(message)
        self.sent = sent          # True once the publish request went out (never retry by itself then)


class FacebookPage:
    def __init__(self, page_id, token, version="v27.0", http=requests):
        self.page_id, self.token, self.version, self.http = str(page_id), token, version, http

    def _scrub(self, text):
        return str(text).replace(self.token, "***") if self.token else str(text)

    def _post(self, url, sent=False, **kw):
        try:
            r = self.http.post(url, timeout=300, **kw)
        except requests.RequestException as e:
            raise FacebookError(self._scrub(e), sent) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if not r.ok or (isinstance(body, dict) and "error" in body):
            err = (body.get("error") or {}) if isinstance(body, dict) else {}
            raise FacebookError(self._scrub(err.get("error_user_msg") or err.get("message") or r.text[:300]), sent)
        return body

    def publish_reel(self, video_bytes, description, log=print):
        """Returns the Facebook video id of the published reel."""
        base = f"{GRAPH}/{self.version}/{self.page_id}/video_reels"
        vid = self._post(base, data={"upload_phase": "start", "access_token": self.token})["video_id"]
        self._post(f"{RUPLOAD}/{self.version}/{vid}", data=video_bytes,
                   headers={"Authorization": f"OAuth {self.token}", "offset": "0",
                            "file_size": str(len(video_bytes))})
        log(f"  Facebook: uploaded {len(video_bytes) // 1_000_000} MB as video {vid}, publishing.")
        self._post(base, sent=True, data={"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
                                          "description": description, "access_token": self.token})
        return vid

    def status(self, vid):
        try:
            r = self.http.get(f"{GRAPH}/{self.version}/{vid}", timeout=60,
                              params={"fields": "status,permalink_url", "access_token": self.token})
            return r.json() if r.ok else {}
        except Exception:  # noqa: BLE001 - a status read is only for the log
            return {}


def make_page(cfg):
    fb = cfg.get("facebook") or {}
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if not token or not fb.get("page_id"):
        return None
    return FacebookPage(fb["page_id"], token, cfg.get("graph_api_version", "v27.0"))


def due_days(cfg, state, manifests, now):
    """Batches Instagram has posted (in a lane listed under facebook: lanes) that are not on Facebook yet."""
    fb = cfg.get("facebook") or {}
    if not fb.get("enabled"):
        return []
    lanes = set(fb.get("lanes") or [])
    today = now.astimezone(local_tz(cfg)).date()
    oldest = (today - timedelta(days=int(fb.get("max_days_after", 1)))).isoformat()
    out = []
    for d, day in sorted((state.get("days") or {}).items()):
        if day.get("kind", "broll") not in lanes or d not in manifests or key_date(d) < oldest:
            continue
        if day.get("facebook"):
            continue
        posted = [i for i, v in day.get("variants", {}).items() if v.get("status") == "posted"]
        if posted:
            out.append((d, posted[0]))
    return out


def instagram_copy_url(graph, media_id):
    """Instagram's finished copy of the reel. It has the Instagram library music mixed in (our own file only has
    the voice), so Facebook gets the same sound as Instagram. None if it can't be read."""
    if graph is None or not media_id:
        return None
    try:
        return graph._call("GET", str(media_id), {"fields": "media_url"}).get("media_url")
    except Exception:  # noqa: BLE001 - fall back to our own file
        return None


def run(cfg, state, manifests, now, log=print, checkpoint=None, page=None, graph=None):
    """Posts every due batch to the Facebook Page. Returns how many went out."""
    dry = cfg.get("dry_run", True)
    todo = due_days(cfg, state, manifests, now)
    if not todo:
        return 0
    page = page if page is not None else make_page(cfg)
    if page is None:
        log("Facebook: not connected yet (FB_PAGE_TOKEN secret missing), so "
            f"{', '.join(d for d, _ in todo)} stays Instagram only for now.")
        return 0
    n = 0
    for d, vid in todo:
        day, m = state["days"][d], manifests[d]
        caption = day.get("caption") or m["caption"]
        v = next(x for x in m["variants"] if x["id"] == vid)
        url = video_url(cfg, d, v["file"])
        ig_copy = instagram_copy_url(graph, day["variants"][vid].get("media_id"))
        if ig_copy:
            url = ig_copy
            log(f"  Facebook: using Instagram's finished copy of {d} (with its music).")
        else:
            log(f"  Facebook: Instagram's copy of {d} could not be read, so the original file goes (no music).")
        if dry:
            log(f"Facebook (dry run): would post {d} version {vid} to the Page.")
            continue
        day["facebook"] = {"status": "uploading", "claimed_at": now.isoformat(), "variant": vid}
        save_state(state)
        if checkpoint and not checkpoint():
            day.pop("facebook", None)
            save_state(state)
            log("Facebook: could not save the claim to GitHub, so not posting now (avoids a duplicate).")
            return n
        try:
            data = requests.get(url, timeout=300)
            data.raise_for_status()
            fid = page.publish_reel(data.content, caption, log)
        except (FacebookError, requests.RequestException) as e:
            sent = getattr(e, "sent", False)
            msg = page._scrub(e) if hasattr(page, "_scrub") else str(e)
            day["facebook"] = {"status": "unsure" if sent else "failed", "error": msg[:500],
                               "at": now.isoformat(), "variant": vid}
            log(f"Facebook: {d} did not go out ({msg}).")
            open_issue(f"Facebook post for {d} {'may not have' if sent else 'did not'} go out",
                       f"The robot posted '{day.get('reel')}' on Instagram but the Facebook Page post "
                       f"{'stopped at the last step, so check the Page before posting it by hand' if sent else 'failed'}"
                       f":\n\n```\n{msg}\n```\n\nIt is not retried by itself. Post it on the Page by hand if it is "
                       "missing.", dry)
            save_state(state)
            if checkpoint:
                checkpoint()
            continue
        st = page.status(fid)
        day["facebook"] = {"status": "posted", "video_id": fid, "posted_at": now.isoformat(), "variant": vid,
                           "url": st.get("permalink_url")}
        log(f"Facebook: {d} posted to the Page (video {fid}).")
        save_state(state)
        if checkpoint:
            checkpoint()
        n += 1
    return n
