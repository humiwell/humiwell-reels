"""The x: block of config.yml, with safe defaults for anything left out.

No x: block at all = the X robot is off (it logs that and stops), so the lane can ship before it is set up.
"""
import copy
import os
import re

from reels.common import load_config

# Same lanes as YouTube, TikTok and LinkedIn (reels.common.KINDS), each with its own block under x:.
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast"}

DEFAULTS = {
    "enabled": True,
    "dry_run": True,
    "start_date": "2026-12-14",
    "username": "humiwell",
    "account_id": "",
    "max_posts_per_day": 2,
    "max_age_days": 3,
    "fallback_after_days": 5,
    # X decides each account's longest video (free accounts: 140 seconds). A longer video is skipped, never trimmed.
    "max_seconds": 140,
    # Zernio bills every X post ($0.015, or $0.20 with a link). The robot stops at this many posts a UK month.
    "monthly_post_cap": 70,
    # false = no web links in the text (keeps each post at $0.015); "Free tools: link in bio" instead.
    "allow_links": False,
    "hashtags_max": 2,
    # Each run also schedules (in Zernio) anything due within this many minutes, at its exact slot time.
    "lookahead_minutes": 60,
    "max_attempts": 3,
    "broll": {"enabled": True, "slot": "18:00", "pick": "winner", "music": "add"},
    "talking_head": {"enabled": False, "slot": "12:30", "pick": "winner", "music": "none"},
    "song": {"enabled": False, "slot": "19:15", "pick": "A", "music": "none"},
    "podcast": {"enabled": True, "slot": "11:45", "pick": "A", "music": "bed", "bed_volume": 0.18,
                "track": "linkedin/01-humiwell-new-light.mp3"},
    # Our own Suno tracks only, from the same private music repo and folder as the LinkedIn robot.
    # Never the YouTube Audio Library, Instagram or TikTok sounds.
    "music": {"repo": "humiwell/humiwell-music", "folder": "linkedin", "local_dir": "", "lufs": -14,
              "fade_in": 0.3, "fade_out": 0.8, "settings_name": "x"},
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


def x_settings(cfg):
    """The x: block merged over the defaults. No x: block = enabled false. FORCE_DRY_RUN=true forces practice mode."""
    block = (cfg or {}).get("x")
    s = _merge(DEFAULTS, block if isinstance(block, dict) else {})
    if not isinstance(block, dict):
        s["enabled"] = False
        s["missing_block"] = True
    if os.environ.get("FORCE_DRY_RUN") == "true":
        s["dry_run"] = True
    return s


def load():
    cfg = load_config()
    return cfg, x_settings(cfg)


def lane_settings(s, kind):
    return s.get(LANE_KEYS.get(kind, kind)) or {}


def problems(s):
    """Mistakes in the x: block, as plain-English lines. Empty list = all good."""
    out = []
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s.get("start_date", ""))):
        out.append("x: start_date must look like \"2026-12-14\"")
    for name in ("max_posts_per_day", "max_age_days", "fallback_after_days", "lookahead_minutes", "hashtags_max",
                 "max_seconds", "monthly_post_cap", "max_attempts"):
        try:
            if int(s.get(name)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            out.append(f"x: {name} must be a whole number")
    aid = str(s.get("account_id") or "")
    if aid and not re.fullmatch(r"[0-9a-fA-F]{24}", aid):
        out.append("x: account_id must be the Zernio account id (24 letters and numbers), from python -m x check")
    for key in LANE_KEYS.values():
        L = s.get(key) or {}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(L.get("slot", ""))):
            out.append(f"x: {key}: slot must look like \"18:00\"")
        pick = str(L.get("pick", ""))
        if pick != "winner" and not re.fullmatch(r"[A-Z]", pick):
            out.append(f"x: {key}: pick must be winner or one version letter like A")
        if L.get("music") not in MUSIC_MODES:
            out.append(f"x: {key}: music must be one of {', '.join(MUSIC_MODES)}")
        if L.get("music") == "bed":
            try:
                if not 0 < float(L.get("bed_volume", 0.18)) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                out.append(f"x: {key}: bed_volume must be between 0 and 1, for example 0.18")
        lsd = str(L.get("start_date") or "")
        if lsd and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", lsd):
            out.append(f"x: {key}: start_date must look like \"2026-12-20\"")
    if not str((s.get("music") or {}).get("folder") or "").strip("/"):
        out.append("x: music: folder must name the folder of our own tracks in the music repo, for example linkedin")
    return out
