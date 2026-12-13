"""The linkedin: block of config.yml, with safe defaults for anything left out."""
import copy
import os
import re

from reels.common import REPO, load_config

# Same lanes as YouTube and TikTok (reels.common.KINDS), each with its own block under linkedin:.
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast"}

DEFAULT_SCOPES = "r_organization_social w_organization_social"


def default_redirect_url():
    """The small login page LinkedIn sends you back to after you press Allow (GitHub Pages of this repo)."""
    owner, name = REPO.split("/")
    return f"https://{owner}.github.io/{name}/linkedin-login/"


DEFAULTS = {
    "enabled": True,
    "dry_run": True,
    # The Humiwell Company Page's number (from linkedin.com/company/<number>/admin). Empty = not connected yet.
    "org_id": "",
    # Empty = from the day of the first live run (state/linkedin.json "live_since"), so nothing older is
    # posted when the robot is switched on. A date like "2026-12-20" works too (trial dates before it are skipped).
    "start_date": "",
    "max_posts_per_day": 2,
    "max_age_days": 3,
    "fallback_after_days": 5,
    "max_attempts": 3,
    "api_version": "202611",
    "scopes": DEFAULT_SCOPES,
    "redirect_url": "",
    # LinkedIn's Development tier allows 100 calls a day per member (500 per app). The robot stops at this many
    # calls per UK day.
    "daily_call_limit": 80,
    # After the upload LinkedIn needs a moment to process the video: checked every 15 seconds, at most 20 times.
    "media_wait_every_seconds": 15,
    "media_wait_tries": 20,
    # Open a reminder issue this many days before the LinkedIn login runs out (logins last about 60 days).
    "warn_days_before_expiry": 10,
    "link": "https://humiwell.co.uk/tools/",
    "hashtags_max": 3,
    "broll": {"enabled": True, "slot": "18:00", "pick": "winner", "music": "add"},
    "talking_head": {"enabled": False, "slot": "12:30", "pick": "winner", "music": "none"},
    "song": {"enabled": False, "slot": "19:15", "pick": "A", "music": "none"},
    "podcast": {"enabled": True, "slot": "11:45", "pick": "A", "music": "bed", "bed_volume": 0.07,
                "track": "linkedin/01-humiwell-new-light.mp3"},
    # LinkedIn's own tracks only: the linkedin/ folder of the private humiwell/humiwell-music repo
    # (read with the YT_MUSIC_DEPLOY_KEY secret). Never Instagram audio, never the YouTube tracks.
    "music": {"repo": "humiwell/humiwell-music", "folder": "linkedin", "local_dir": "", "lufs": -14,
              "fade_in": 0.3, "fade_out": 0.8, "settings_name": "linkedin"},
}

MUSIC_MODES = ("add", "bed", "none")


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def linkedin_settings(cfg):
    """The linkedin: block merged over the defaults. FORCE_DRY_RUN=true (the workflow's tick box) forces practice mode."""
    s = _merge(DEFAULTS, (cfg or {}).get("linkedin") or {})
    if not s.get("redirect_url"):
        s["redirect_url"] = default_redirect_url()
    if os.environ.get("FORCE_DRY_RUN") == "true":
        s["dry_run"] = True
    return s


def load():
    cfg = load_config()
    return cfg, linkedin_settings(cfg)


def lane_settings(s, kind):
    return s.get(LANE_KEYS.get(kind, kind)) or {}


def org_urn(s):
    oid = str(s.get("org_id") or "").strip()
    return f"urn:li:organization:{oid}" if oid else None


def problems(s):
    """Mistakes in the linkedin: block, as plain-English lines. Empty list = all good."""
    out = []
    sd = str(s.get("start_date") or "")
    if sd and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd):
        out.append("linkedin: start_date must look like \"2026-12-20\" (or be empty)")
    oid = str(s.get("org_id") or "")
    if oid and not re.fullmatch(r"\d+", oid):
        out.append("linkedin: org_id must be the Page's number only, for example \"105512345\"")
    if not re.fullmatch(r"20\d{4}", str(s.get("api_version", ""))):
        out.append("linkedin: api_version must be year and month, for example \"202611\"")
    for name in ("max_posts_per_day", "max_age_days", "fallback_after_days", "daily_call_limit",
                 "max_attempts", "media_wait_tries", "media_wait_every_seconds", "warn_days_before_expiry",
                 "hashtags_max"):
        try:
            if int(s.get(name)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            out.append(f"linkedin: {name} must be a whole number")
    try:
        if int(s.get("daily_call_limit")) > 100:
            out.append("linkedin: daily_call_limit must stay under 100 (LinkedIn's Development tier limit)")
    except (TypeError, ValueError):
        pass
    if not str(s.get("link", "")).startswith("http"):
        out.append("linkedin: link must start with http")
    if not str(s.get("redirect_url", "")).startswith("https://"):
        out.append("linkedin: redirect_url must start with https://")
    for key in LANE_KEYS.values():
        L = s.get(key) or {}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(L.get("slot", ""))):
            out.append(f"linkedin: {key}: slot must look like \"18:00\"")
        pick = str(L.get("pick", ""))
        if pick != "winner" and not re.fullmatch(r"[A-Z]", pick):
            out.append(f"linkedin: {key}: pick must be winner or one version letter like A")
        if L.get("music") not in MUSIC_MODES:
            out.append(f"linkedin: {key}: music must be one of {', '.join(MUSIC_MODES)}")
        if L.get("music") == "bed":
            try:
                if not 0 < float(L.get("bed_volume", 0.07)) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                out.append(f"linkedin: {key}: bed_volume must be between 0 and 1, for example 0.07")
        lsd = str(L.get("start_date") or "")
        if lsd and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", lsd):
            out.append(f"linkedin: {key}: start_date must look like \"2026-12-20\"")
    if not str((s.get("music") or {}).get("folder") or "").strip("/"):
        out.append("linkedin: music: folder must name the LinkedIn folder in the music repo, for example linkedin")
    return out
