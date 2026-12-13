"""The youtube: block of config.yml, with safe defaults for anything left out."""
import copy
import os
import re

from reels.common import load_config

# Each kind of batch (reels.common.KINDS) has its own block under youtube:.
LANE_KEYS = {"broll": "broll", "talking-head": "talking_head", "song": "song", "podcast": "podcast"}

DEFAULTS = {
    "enabled": True,
    "dry_run": True,
    "privacy": "private",
    "start_date": "2026-12-12",
    "channel_id": "",
    "max_uploads_per_day": 4,
    "max_age_days": 10,
    "fallback_after_days": 5,
    "category_id": "26",
    "language": "en-GB",
    "notify_subscribers": False,
    "results_days_after": 2,
    "link": "https://humiwell.co.uk/tools/",
    "keep_caps": ["UK", "NHS", "UCL", "GP", "B12", "D3", "IBS", "HRT", "ADHD", "PCOS", "IVF"],
    "proper_nouns": [],
    "extra_tags": ["Humiwell"],
    # A claimed upload that is not on the channel after this many minutes is tried again.
    "recover_after_minutes": 30,
    "max_attempts": 3,
    "broll": {"enabled": True, "slot": "18:00", "pick": "winner", "music": "add"},
    "talking_head": {"enabled": True, "slot": "12:30", "pick": "winner", "music": "bed", "bed_volume": 0.10},
    "song": {"enabled": True, "slot": "19:15", "pick": "A", "music": "none", "synthetic": True},
    "podcast": {"enabled": True, "slot": "11:45", "track": "06-akatsuki-rising-the-mini-vandals.mp3", "pick": "A", "music": "bed", "bed_volume": 0.07},
    # exclude: folders in the music repo YouTube never uses (linkedin/ holds the LinkedIn robot's own tracks).
    "music": {"repo": "humiwell/humiwell-music", "local_dir": "", "lufs": -14, "fade_in": 0.3, "fade_out": 0.8,
              "exclude": ["linkedin"]},
}

PRIVACY = ("private", "unlisted", "public")
MUSIC_MODES = ("add", "bed", "none")


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def youtube_settings(cfg):
    """The youtube: block merged over the defaults. FORCE_DRY_RUN=true (the workflow's tick box) forces practice mode."""
    y = _merge(DEFAULTS, (cfg or {}).get("youtube") or {})
    if os.environ.get("FORCE_DRY_RUN") == "true":
        y["dry_run"] = True
    return y


def load():
    """(whole config, youtube settings)."""
    cfg = load_config()
    return cfg, youtube_settings(cfg)


def lane_settings(y, kind):
    return y.get(LANE_KEYS.get(kind, kind)) or {}


def problems(y):
    """Mistakes in the youtube: block, as plain-English lines. Empty list = all good."""
    out = []
    if y.get("privacy") not in PRIVACY:
        out.append(f"youtube: privacy must be one of {', '.join(PRIVACY)}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(y.get("start_date", ""))):
        out.append("youtube: start_date must look like \"2026-12-12\"")
    cid = str(y.get("channel_id") or "")
    if cid and not re.fullmatch(r"UC[0-9A-Za-z_-]{22}", cid):
        out.append("youtube: channel_id should start with UC and be 24 characters (or leave it empty)")
    for name in ("max_uploads_per_day", "max_age_days", "fallback_after_days", "results_days_after"):
        try:
            if int(y.get(name)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            out.append(f"youtube: {name} must be a whole number")
    if not str(y.get("link", "")).startswith("http"):
        out.append("youtube: link must start with http")
    for kind, key in LANE_KEYS.items():
        L = y.get(key) or {}
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(L.get("slot", ""))):
            out.append(f"youtube: {key}: slot must look like \"18:00\"")
        pick = str(L.get("pick", ""))
        if pick != "winner" and not re.fullmatch(r"[A-Z]", pick):
            out.append(f"youtube: {key}: pick must be winner or one version letter like A")
        if L.get("music") not in MUSIC_MODES:
            out.append(f"youtube: {key}: music must be one of {', '.join(MUSIC_MODES)}")
        if L.get("music") == "bed":
            try:
                if not 0 < float(L.get("bed_volume", 0.1)) <= 1:
                    raise ValueError
            except (TypeError, ValueError):
                out.append(f"youtube: {key}: bed_volume must be between 0 and 1, for example 0.10")
    if not isinstance(y.get("keep_caps"), list):
        out.append("youtube: keep_caps must be a list, for example [UK, NHS]")
    return out
