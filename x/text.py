"""The text of an X post, made from the Instagram caption.

X allows 280 characters on a free account, and links make a post cost $0.20 instead of $0.015, so the text is short:
- "x": {"caption": "..."} in the batch's manifest wins (still checked: no links unless allowed, cut to fit);
- otherwise the Instagram caption without the Instagram-only lines ("Comment WORD ...", "Save this ..."), emojis,
  links and long dashes, cut at a sentence end so the hook and the first benefit stay;
- then 1 or 2 hashtags, and last "Free tools: link in bio".
Length is counted the way X counts it: a link is 23 characters, an emoji 2.
"""
import re

from linkedin.text import strip_emojis
from shorts import text as T

LIMIT = 280
AIM = 275                      # a little room under X's 280
CLOSING = "Free tools: link in bio"

_URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:co\.uk|com|org|net|uk|io|ly|me)(?:/\S*)?",
                  re.I)
_DASHES = re.compile(r"\s*[—–‒―]\s*")
# twitter-text v3: these code points count 1, everything else 2.
_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))


def _char_weight(ch):
    o = ord(ch)
    return 1 if any(lo <= o <= hi for lo, hi in _LIGHT) else 2


def x_length(text):
    """How X counts the text: every link is 23, characters outside the common ranges (emojis, CJK) are 2."""
    text = str(text or "")
    n, last = 0, 0
    for m in re.finditer(r"https?://\S+", text):
        n += sum(_char_weight(c) for c in text[last:m.start()]) + 23
        last = m.end()
    return n + sum(_char_weight(c) for c in text[last:])


def strip_links(text):
    out = _URL.sub("", str(text or ""))
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    out = re.sub(r"(?m)^[ \t]*[:\-][ \t]*$", "", out)
    return "\n".join(line.strip() for line in out.splitlines())


def plain(text):
    """No long dashes (a comma instead), no emojis, tidy spaces."""
    out = _DASHES.sub(", ", strip_emojis(text))
    out = re.sub(r",\s*,", ",", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return "\n".join(line.strip() for line in out.splitlines())


def sentences(body):
    """[(sentence, starts a new paragraph)] in order."""
    out = []
    for para in re.split(r"\n\s*\n", str(body or "")):
        para = " ".join(para.split())
        first = True
        for s in T._SENTENCE_END.split(para):
            s = s.strip()
            if s:
                out.append((s, first))
                first = False
    return out


def fit_body(body, room):
    """Whole sentences from the start (the hook, then the benefit) while they fit in room."""
    parts, text = [], ""
    for s, new_para in sentences(body):
        cand = (text + ("\n\n" if new_para else " ") + s) if text else s
        if x_length(cand) > room:
            break
        text = cand
        parts.append(s)
    if text:
        return text
    # Not even the first sentence fits: cut it at a word end.
    first = sentences(body)[0][0] if sentences(body) else ""
    while first and x_length(first + "…") > room:
        first = first[:first.rfind(" ")] if " " in first else first[:-1]
    return (first.rstrip(" ,;:-") + "…") if first else ""


def caption(manifest, s, ig_caption=None):
    """The X post text. Always ends with "Free tools: link in bio" and fits in 280 (aims for 275)."""
    allow_links = bool(s.get("allow_links", False))
    own = str(((manifest or {}).get("x") or {}).get("caption") or "").strip()
    cap = ig_caption or (manifest or {}).get("caption", "")
    if own:
        body = plain(own)
        tags = []
    else:
        body = plain(T.strip_instagram_lines(cap))
        body = T._HASHTAG.sub(lambda m: m.group(0)[1:], body)          # inline #Word becomes Word
        tags = T.hashtags(cap)[: max(0, min(2, int(s.get("hashtags_max", 2))))]
    if not allow_links:
        body = strip_links(body)
    body = body.replace("@humiwell", "Humiwell").strip()
    if own and body.endswith(CLOSING):
        body = body[: -len(CLOSING)].strip()
    tail = (" ".join(tags) + "\n" if tags else "") + CLOSING
    room = AIM - x_length(tail) - 2
    text = fit_body(body, room)
    return f"{text}\n\n{tail}".strip() if text else tail


def problems(text, allow_links=False):
    """Why a text could not go to X as it is (empty list = fine)."""
    out = []
    if x_length(text) >= LIMIT:
        out.append(f"{x_length(text)} characters (X allows {LIMIT - 1} here)")
    if not allow_links and _URL.search(text):
        out.append("has a link (links are off: x: allow_links false)")
    if "—" in text or "–" in text:
        out.append("has a long dash")
    if not text.rstrip().endswith(CLOSING):
        out.append(f"does not end with \"{CLOSING}\"")
    return out
