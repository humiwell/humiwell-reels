"""The tiktok: block of config.yml, with safe defaults for anything left out."""
import copy
import os
import re

from reels.common import load_config

# Same lanes as YouTube (reels.common.KINDS), each with its own block under tiktok:.
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast"}

DEFAULTS = {
    "enabled": True,
    "dry_run": True,
    "start_date": "2026-12-13",
    "account_id": "",
    "username": "humiwell",
    "max_posts_per_day": 4,
    "max_age_days": 3,
    "fallback_after_days": 5,
    # Each run also schedules (in Zernio) anything due within this many minutes, at its exact slot time,
    # so a late or skipped GitHub run does not make the post late.
    "lookahead_minutes": 120,
    "link": "humiwell.co.uk/tools",
    "hashtags_max": 5,
    "allow_comment": True,
    "allow_duet": True,
    "allow_stitch": True,
    "commercial_content": "none",
    "keep_caps": ["UK", "NHS"],
    # A post the robot started but never heard back about is retried (same Idempotency-Key) this many times.
    "max_attempts": 3,
    # music: sound = attach a track from TikTok's Commercial Music Library (cleared for business accounts);
    # none = the video's own sound only. sounds: clip ids, rotated by date. sound_volume / voice_volume: 0 to 100.
    "broll": {"enabled": True, "slot": "18:00", "pick": "winner", "music": "sound", "sounds": [], "sound_volume": 50},
    "talking_head": {"enabled": False, "slot": "12:30", "pick": "winner", "music": "none"},
    "song": {"enabled": False, "slot": "19:15", "pick": "A", "music": "none"},
    "podcast": {"enabled": True, "slot": "11:45", "pick": "A", "music": "sound", "sounds": [], "sound_volume": 12,
                "voice_volume": 100},
}

MUSIC_MODES = ("sound", "none")
COMMERCIAL = ("none", "brand_organic", "brand_content")


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def tiktok_settings(cfg):
    """The tiktok: block merged over the defaults. FORCE_DRY_RUN=true (the workflow's tick box) forces practice mode."""
    t = _merge(DEFAULTS, (cfg or {}).get("tiktok") or {})
    if os.environ.get("FORCE_DRY_RUN") == "true":
        t["dry_run"] = True
    return t


def load():
    cfg = load_config()
    return cfg, tiktok_settings(cfg)


def lane_settings(t, kind):
    return t.get(LANE_KEYS.get(kind, kind)) or {}


def problems(t):
    """Mistakes in the tiktok: block, as plain-English lines. Empty list = all good."""
    out = []
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(t.get("start_date", ""))):
        out.append("tiktok: start_date must look like \"2026-12-13\"")
    for name in ("max_posts_per_day", "max_age_days", "fallback_after_days", "lookahead_minutes", "hashtags_max"):
        try:
            if int(t.get(name)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            out.append(f"tiktok: {name} must be a whole number")
    if t.get("commercial_content") not in COMMERCIAL:
        out.append(f"tiktok: commercial_content must be one of {', '.join(COMMERCIAL)}")
    for key in LANE_KEYS.values():
        L = t.get(key) or {}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(L.get("slot", ""))):
            out.append(f"tiktok: {key}: slot must look like \"18:00\"")
        pick = str(L.get("pick", ""))
        if pick != "winner" and not re.fullmatch(r"[A-Z]", pick):
            out.append(f"tiktok: {key}: pick must be winner or one version letter like A")
        if L.get("music") not in MUSIC_MODES:
            out.append(f"tiktok: {key}: music must be sound or none")
        if not isinstance(L.get("sounds", []), list):
            out.append(f"tiktok: {key}: sounds must be a list of clip ids, for example [\"7584037896080918529\"]")
        for vol in ("sound_volume", "voice_volume"):
            if vol in L:
                try:
                    if not 0 <= int(L[vol]) <= 100:
                        raise ValueError
                except (TypeError, ValueError):
                    out.append(f"tiktok: {key}: {vol} must be a whole number from 0 to 100")
    return out
