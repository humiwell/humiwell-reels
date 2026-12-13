"""The words on a Humiwell video Pin. Pinterest is a search engine, so the words are what people search for:
plain English, benefit-led, proud (never doubt-casting), no emojis, no em dashes, a few hashtags only.

- Title (max 100): the reel's hook, in sentence case (or "pinterest": {"title": ...} in the manifest).
- Description (max 500, Pinterest allows 800): "pinterest": {"description": ...} in the manifest if written, else
  the Instagram caption made into one plain paragraph (Instagram-only lines like "Comment WORD", "Save this",
  "link in bio" and emojis taken out), then the free tool line when the caption has a known keyword, then the
  sign-off naming Humaira as Nutrition Scientist, then 2 to 4 hashtags.
- Link: the matching humiwell.co.uk free tool (keyword list linkedin/keywords.json, the same one the comment
  bot uses), else "pinterest": {"link": ...}, else pinterest: link. UTM tags are added (utm_source=pinterest).
- Alt text (max 500): what the video shows, for people using screen readers.
"""
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from linkedin import text as LX
from shorts import text as T

from .api import MAX_ALT, MAX_DESCRIPTION, MAX_LINK, MAX_TITLE

_DASH = re.compile(r"\s*[—–]\s*")         # em dash and en dash
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def plain(text):
    """No emojis, no em or en dashes, single spaces."""
    out = LX.strip_emojis(text)
    out = _DASH.sub(", ", out)
    out = re.sub(r",\s*,", ",", out)
    return re.sub(r"[ \t]+", " ", out).strip()


def title(hook, manifest=None):
    pin = (manifest or {}).get("pinterest") or {}
    raw = pin.get("title") or T.sentence_case(str(hook or ""), ("UK", "NHS"))
    t = plain(T.shorten_title(plain(raw)))
    if len(t) > MAX_TITLE:
        t = t[:MAX_TITLE - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return t


def _paragraph(text):
    lines = [x.strip() for x in str(text or "").splitlines() if x.strip()]
    joined = " ".join(x if x[-1] in ".!?:" else x + "." for x in lines)
    return plain(joined)


def _tags(caption, s):
    want = max(2, min(4, int(s.get("hashtags_max", 3))))
    tags = T.hashtags(caption)[:want]
    for t in s.get("default_hashtags") or []:
        if len(tags) >= 2:
            break
        if t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    return tags[:want]


def _fit(body, tail, limit=MAX_DESCRIPTION):
    """body + tail within the limit, cutting whole sentences off the end of body (then words, if one is huge)."""
    def join(b):
        return " ".join(p for p in (b, tail) if p).strip()
    if len(join(body)) <= limit:
        return join(body)
    parts = _SENTENCE.split(body)
    while len(parts) > 1 and len(join(" ".join(parts))) > limit:
        parts.pop()
    b = " ".join(parts)
    if len(join(b)) > limit:
        room = max(0, limit - len(tail) - 2)
        b = b[:room].rsplit(" ", 1)[0].rstrip(" ,;:") + "."
    return join(b)[:limit]


def free_tool(caption, s, keywords=None):
    keywords = keywords if keywords is not None else LX.load_keywords()
    return LX.freebie(caption, keywords, s.get("link") or "https://humiwell.co.uk/tools/")


def description(manifest, s, ig_caption=None, keywords=None):
    """(description, where it came from)."""
    pin = (manifest or {}).get("pinterest") or {}
    cap = ig_caption or (manifest or {}).get("caption", "")
    tags = " ".join(_tags(cap, s))
    if str(pin.get("description") or "").strip():
        text = plain(" ".join(str(pin["description"]).split()))
        return _fit(text, "", MAX_DESCRIPTION), "manifest pinterest.description"
    body = _paragraph(LX.clean_body(cap))
    fb = free_tool(cap, s, keywords)
    extra = []
    if fb and fb["link"].rstrip("/") != str(s.get("link", "")).rstrip("/"):
        kind = "guide" if LX._GUIDE_WORDS.search(fb["title"]) else "tool"
        extra.append(f"Get the free {fb['title'][:1].lower() + fb['title'][1:]} {kind} on humiwell.co.uk.")
    if s.get("sign_off"):
        extra.append(plain(s["sign_off"]))
    tail = " ".join(extra + ([tags] if tags else []))
    return _fit(body, tail), "cleaned-up Instagram caption"


def with_utm(url, s, key):
    utm = s.get("utm") or {}
    u = urlparse(url)
    q = dict(parse_qsl(u.query))
    q.update({"utm_source": utm.get("source") or "pinterest", "utm_medium": utm.get("medium") or "social",
              "utm_campaign": utm.get("campaign") or "humiwell_reels", "utm_content": key})
    return urlunparse(u._replace(query=urlencode(q)))[:MAX_LINK]


def link(manifest, s, key, ig_caption=None, keywords=None):
    """The humiwell.co.uk page for this Pin, with UTM tags."""
    pin = (manifest or {}).get("pinterest") or {}
    cap = ig_caption or (manifest or {}).get("caption", "")
    fb = free_tool(cap, s, keywords)
    url = pin.get("link") or (fb["link"] if fb else None) or s.get("link") or "https://humiwell.co.uk/tools/"
    return with_utm(url, s, key)


def alt_text(hook, lane):
    what = "A short Humiwell podcast clip" if lane == "podcast" else "A short Humiwell video"
    return plain(f"{what}. On screen: {plain(hook)}")[:MAX_ALT]
