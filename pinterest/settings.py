"""The pinterest: block of config.yml, with safe defaults for anything left out.

No pinterest: block at all = the robot is off (it says so and stops; nothing crashes).
PINTEREST_CONFIG=<file.yml> (for trying things on your own computer) reads the pinterest: block from that file
instead, so config.yml does not have to change to test.
"""
import copy
import os
import re
from pathlib import Path

import yaml

from reels.common import load_config

# Same lanes as YouTube, TikTok and LinkedIn (reels.common.KINDS), each with its own block under pinterest:.
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast"}

SANDBOX = "https://api-sandbox.pinterest.com/v5"
PRODUCTION = "https://api.pinterest.com/v5"
API_BASES = (SANDBOX, PRODUCTION)
AUTHORIZE_URL = "https://www.pinterest.com/oauth/"

# Pins and boards, plus user_accounts:read so `check` can confirm it is the Humiwell business account.
DEFAULT_SCOPES = "boards:read,boards:write,pins:read,pins:write,user_accounts:read"

DEFAULTS = {
    "enabled": True,
    # true = practice mode: shows what it WOULD pin (video, music, title, description, link), uploads nothing.
    "dry_run": True,
    # Sandbox until Pinterest gives the app Standard access. Pinterest's sandbox cannot make VIDEO Pins, so the
    # robot never tries to pin there (practice mode); use `test-upload` to try the upload steps.
    "api_base": SANDBOX,
    # Empty = from the day of the first live run (state/pinterest.json "live_since"): no backfill.
    "start_date": "",
    # The board the Pins go on. board_id wins; else the board called board_name (found once and remembered).
    "board_id": "",
    "board_name": "Healthy habits",
    "board_description": "Simple, food-first habits for everyday wellbeing in the UK, from Humiwell.",
    "max_posts_per_day": 2,
    "max_age_days": 3,
    "fallback_after_days": 5,
    "max_attempts": 3,
    "scopes": DEFAULT_SCOPES,
    # Where Pinterest sends you after you press "Give access". Must match the developer app EXACTLY.
    "redirect_url": "http://localhost:8085/",
    # Trial access allows 1,000 calls a day (300 writes). The robot stops at this many calls per UK day.
    "daily_call_limit": 250,
    # After the upload Pinterest processes the video: checked every 10 seconds, at most 30 times.
    "media_wait_every_seconds": 10,
    "media_wait_tries": 30,
    # The access token lasts 30 days. The robot renews it (and the refresh token) this many days before.
    "warn_days_before_expiry": 7,
    # Cover image: "frame" = a still from the video at cover_seconds (sent as an image), "key_frame" = ask
    # Pinterest to take that frame itself.
    "cover": "frame",
    "cover_seconds": 1.0,
    "link": "https://humiwell.co.uk/tools/",
    "utm": {"source": "pinterest", "medium": "social", "campaign": "humiwell_reels"},
    "hashtags_max": 3,
    "default_hashtags": ["#HealthyHabits", "#UKWellness", "#NutritionTips"],
    "sign_off": "Food-first ideas from Humaira, Nutrition Scientist at Humiwell.",
    "broll": {"enabled": True, "slot": "18:00", "pick": "winner", "music": "add"},
    "talking_head": {"enabled": False, "slot": "12:30", "pick": "winner", "music": "none"},
    "song": {"enabled": False, "slot": "19:15", "pick": "A", "music": "none"},
    "podcast": {"enabled": True, "slot": "11:45", "pick": "A", "music": "bed", "bed_volume": 0.18,
                "track": "linkedin/01-humiwell-new-light.mp3"},
    # Brand-owned Suno tracks only: the linkedin/ folder of the private humiwell/humiwell-music repo (read with
    # the YT_MUSIC_DEPLOY_KEY secret). Never the YouTube Audio Library, Instagram or TikTok sounds.
    "music": {"repo": "humiwell/humiwell-music", "folder": "linkedin", "local_dir": "", "lufs": -14,
              "fade_in": 0.3, "fade_out": 0.8, "settings_name": "pinterest"},
}

MUSIC_MODES = ("add", "bed", "none")
COVERS = ("frame", "key_frame")


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def block(cfg):
    """The raw pinterest: block (PINTEREST_CONFIG file first), or None when there is none."""
    path = os.environ.get("PINTEREST_CONFIG")
    if path and Path(path).is_file():
        extra = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if isinstance(extra, dict) and "pinterest" in extra:
            return extra.get("pinterest")
    return (cfg or {}).get("pinterest")


def pinterest_settings(cfg):
    """The pinterest: block merged over the defaults. No block = enabled False. FORCE_DRY_RUN=true forces practice."""
    raw = block(cfg)
    s = _merge(DEFAULTS, raw if isinstance(raw, dict) else {})
    s["configured"] = isinstance(raw, dict) and bool(raw)
    if not s["configured"]:
        s["enabled"] = False
    s["api_base"] = str(s.get("api_base") or SANDBOX).rstrip("/")
    if os.environ.get("FORCE_DRY_RUN") == "true":
        s["dry_run"] = True
    return s


def load():
    cfg = load_config()
    return cfg, pinterest_settings(cfg)


def lane_settings(s, kind):
    return s.get(LANE_KEYS.get(kind, kind)) or {}


def is_sandbox(s):
    return "api-sandbox." in str(s.get("api_base", ""))


def where(s):
    return "SANDBOX" if is_sandbox(s) else "PRODUCTION"


def problems(s):
    """Mistakes in the pinterest: block, as plain-English lines. Empty list = all good."""
    out = []
    if s.get("api_base") not in API_BASES:
        out.append(f"pinterest: api_base must be {SANDBOX} (testing) or {PRODUCTION} (live)")
    sd = str(s.get("start_date") or "")
    if sd and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd):
        out.append("pinterest: start_date must look like \"2026-12-20\" (or be empty)")
    bid = str(s.get("board_id") or "")
    if bid and not re.fullmatch(r"\d+", bid):
        out.append("pinterest: board_id must be the board's number only, for example \"1234567890123\"")
    if not bid and not str(s.get("board_name") or "").strip():
        out.append("pinterest: set board_id or board_name")
    for name in ("max_posts_per_day", "max_age_days", "fallback_after_days", "daily_call_limit", "max_attempts",
                 "media_wait_tries", "media_wait_every_seconds", "warn_days_before_expiry", "hashtags_max"):
        try:
            if int(s.get(name)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            out.append(f"pinterest: {name} must be a whole number")
    try:
        if int(s.get("daily_call_limit")) > 1000:
            out.append("pinterest: daily_call_limit must stay under 1000 (Pinterest's Trial access limit)")
        if int(s.get("hashtags_max")) > 4:
            out.append("pinterest: hashtags_max must be 4 or fewer")
    except (TypeError, ValueError):
        pass
    if s.get("cover") not in COVERS:
        out.append(f"pinterest: cover must be one of {', '.join(COVERS)}")
    if not str(s.get("link", "")).startswith("https://"):
        out.append("pinterest: link must start with https://")
    if not str(s.get("redirect_url", "")).startswith(("https://", "http://localhost", "http://127.0.0.1")):
        out.append("pinterest: redirect_url must start with https:// (or http://localhost for the login helper)")
    utm = s.get("utm") or {}
    if not isinstance(utm, dict) or str(utm.get("source") or "") != "pinterest":
        out.append("pinterest: utm: source must be pinterest")
    for key in LANE_KEYS.values():
        L = s.get(key) or {}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(L.get("slot", ""))):
            out.append(f"pinterest: {key}: slot must look like \"18:00\"")
        pick = str(L.get("pick", ""))
        if pick != "winner" and not re.fullmatch(r"[A-Z]", pick):
            out.append(f"pinterest: {key}: pick must be winner or one version letter like A")
        if L.get("music") not in MUSIC_MODES:
            out.append(f"pinterest: {key}: music must be one of {', '.join(MUSIC_MODES)}")
        if L.get("music") == "bed":
            try:
                if not 0 < float(L.get("bed_volume", 0.1)) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                out.append(f"pinterest: {key}: bed_volume must be between 0 and 1, for example 0.18")
        lsd = str(L.get("start_date") or "")
        if lsd and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", lsd):
            out.append(f"pinterest: {key}: start_date must look like \"2026-12-20\"")
    folder = str((s.get("music") or {}).get("folder") or "").strip("/")
    if not folder:
        out.append("pinterest: music: folder must name a folder of our own Suno tracks, for example linkedin")
    return out
