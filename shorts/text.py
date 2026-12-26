"""Title, description and tags for a Short, made from the Instagram hook and caption.

- Title: the manifest's "youtube": {"title": ...} if set, otherwise the chosen version's hook.
  An ALL CAPS hook becomes sentence case (acronyms like UK and NHS, and names like Christmas, stay as they are).
- Description: the manifest's "youtube": {"description": ...} if set, otherwise the caption without the lines
  that only work on Instagram ("Comment WORD ...", "Save this ...", "Tag them", "link in bio" ...), then
  the free tools link, then the first 3 hashtags (YouTube shows those above the title).
- Tags: a hidden marker (hw-<batch>-<version>) the robot uses to find its own uploads after a crash,
  then all hashtags, then youtube.extra_tags.
"""
import re

TITLE_MAX = 100          # YouTube's hard limit
TITLE_AIM = 70           # what we aim for, so the title is not cut off on phones
TITLE_MIN_CUT = 40       # never cut down to a first sentence shorter than this
DESCRIPTION_MAX = 5000
TAGS_MAX = 500

# Names that keep their capital letter when an ALL CAPS hook is turned into sentence case.
# youtube.proper_nouns in config.yml adds more.
PROPER_NOUNS = [
    "Christmas", "Christmas Day", "Christmas Eve", "Boxing Day", "New Year", "New Year's", "New Year's Day", "New Year's Eve",
    "Black Friday", "Twixmas", "Movember", "Veganuary", "Easter", "Halloween", "Ramadan", "Eid", "Diwali",
    "Valentine's", "Valentine's Day", "Pancake Day", "Bonfire Night",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "June", "July", "August", "September", "October", "November", "December",
    "Britain", "British", "Brit", "Brits", "England", "English", "Scotland", "Scottish", "Wales", "Welsh", "Ireland",
    "Irish", "London", "Japanese", "Mediterranean", "Nordic",
    "Instagram", "TikTok", "YouTube", "Google", "Tesco", "Wordle", "Humiwell",
]

# Sentences that only make sense on Instagram. Each is checked against one sentence of the caption.
_IG_ONLY = [
    re.compile(r"^[Cc]omment\s+[\"'“‘]?[A-Z0-9]{2,}\b"),                          # Comment GLOW for your free ...
    re.compile(r"\b(?:link|links) in (?:my |our |the )?bio\b", re.I),
    re.compile(r"\b(?:dm|message) (?:me|us)\b", re.I),
    re.compile(r"^tag\b", re.I),                                                # Tag them.
    re.compile(r"\btag (?:them|a friend|someone|a mate|your|the friend|the person|a person)\b", re.I),
    re.compile(r"^save (?:this|it)\b", re.I),                                   # Save this for ..., and send it to ...
    re.compile(r"\bsend (?:this|it) to\b", re.I),
    re.compile(r"\bshare (?:this|it) with\b", re.I),
    re.compile(r"\bdouble[- ]tap\b", re.I),
    re.compile(r"\bswipe (?:up|left|right)\b", re.I),
    re.compile(r"\b(?:in|on) (?:my|our) stor(?:y|ies)\b", re.I),
    re.compile(r"\bturn on (?:post )?notifications\b", re.I),
]
_COMMENT_KEYWORD = re.compile(r"\bcomment\s+[\"'“‘]?[A-Z]{3,}[\"'”’]?\s+(?:for|to)\b")   # "... comment FIBRE for ..."
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'“‘(£#0-9A-Z])")
_HASHTAG = re.compile(r"#\w+", re.UNICODE)


def clean(text):
    """YouTube refuses < and > in titles and descriptions."""
    return str(text or "").replace("<", "").replace(">", "")


def _is_shouty(text):
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 4 and sum(c.isupper() for c in letters) / len(letters) >= 0.7


def sentence_case(text, keep_caps=(), proper_nouns=()):
    """'EXPENSIVE SKINCARE WON'T FIX A TIRED FACE IN THE UK' -> 'Expensive skincare won't fix a tired face in the UK'.
    Text that is not mostly capitals is returned as it is."""
    if not _is_shouty(text):
        return text
    keep = {str(k).upper() for k in keep_caps}
    out = text.lower()

    def word(m):
        w = m.group(0)
        base, sep, rest = w.partition("'")
        if base.upper() in keep:
            return base.upper() + sep + rest
        if base == "i" and (not sep or rest in ("m", "d", "ve", "ll")):
            return "I" + sep + rest
        return w
    out = re.sub(r"[0-9A-Za-z£']+", word, out)
    # Names: longest first, so "Christmas Day" wins over "Christmas".
    for name in sorted(set(PROPER_NOUNS) | set(proper_nouns or ()), key=len, reverse=True):
        out = re.sub(r"(?<![\w'])" + re.escape(name.lower()) + r"(?![\w])", name, out)
    # First letter of each sentence.
    out = re.sub(r"(^|[.!?]\s+)([\"'“‘(]*)([a-z])", lambda m: m.group(1) + m.group(2) + m.group(3).upper(), out)
    return out


# Our own names for how a reel was edited. They sit in the Notion Topic, e.g. "(podcast style 2)", "(vlog style)",
# and must never be public (26 Dec 2026). Other brackets, like "(Dune 3)" or "(60+ free tools)", stay.
_FORMAT = r"(?:podcasts?|vlogs?|welly|talking[ -]?heads?|cutaway|b-?roll)"
_LABEL = rf"(?:{_FORMAT}(?:[ -]+{_FORMAT})*(?:[ -]+style)?(?:[ -]*v?\d+)?|style[ -]*\d+)"
_LABEL_IN_BRACKETS = re.compile(rf"\s*[(\[]\s*{_LABEL}\s*[)\]]", re.I)
_LABEL_AT_END = re.compile(rf"\s*(?:\s[-\u2013\u2014|]|[,:])\s*(?:(?:{_FORMAT}[ -]+)+style(?:[ -]*\d+)?|style[ -]*\d+)\s*$", re.I)


def strip_labels(title):
    """The title without our internal format labels."""
    t = _LABEL_AT_END.sub("", _LABEL_IN_BRACKETS.sub("", str(title or "")))
    return re.sub(r"\s+", " ", t).strip()


def shorten_title(title):
    """At most 100 characters (YouTube's limit), aiming for 70, cut only at a sentence end or a word end.
    YouTube, LinkedIn and Pinterest titles all pass through here, so internal labels are removed here."""
    title = strip_labels(clean(title))
    if len(title) <= TITLE_AIM:
        return _tidy_end(title)
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", title)]
    short = [e for e in ends if TITLE_MIN_CUT <= e <= TITLE_AIM]
    if short:
        return _tidy_end(title[:short[-1]])
    if len(title) <= TITLE_MAX:
        return _tidy_end(title)
    fits = [e for e in ends if TITLE_MIN_CUT <= e <= TITLE_MAX]
    if fits:
        return _tidy_end(title[:fits[-1]])
    cut = title[:TITLE_MAX - 1]
    cut = cut[:cut.rfind(" ")] if " " in cut else cut
    return cut.rstrip(" ,;:-") + "…"


def _tidy_end(t):
    t = t.strip()
    return t[:-1] if t.endswith(".") and not t.endswith("..") else t


def make_title(hook, y, manifest=None):
    yt = (manifest or {}).get("youtube") or {}
    if yt.get("title"):
        return shorten_title(yt["title"])
    return shorten_title(sentence_case(hook, y.get("keep_caps", ()), y.get("proper_nouns", ())))


def _ig_only(sentence):
    s = sentence.strip()
    return any(p.search(s) for p in _IG_ONLY) or bool(_COMMENT_KEYWORD.search(s))


def strip_instagram_lines(caption):
    """The caption without sentences that only work on Instagram, and without the hashtag line."""
    kept_lines = []
    for line in str(caption or "").splitlines():
        if line.strip() and not _HASHTAG.sub("", line).strip(" .,"):
            continue                       # a hashtag-only line (they go at the end instead)
        if not line.strip():
            kept_lines.append("")
            continue
        sentences = [s for s in _SENTENCE_END.split(line.strip()) if s.strip()]
        keep = [s for s in sentences if not _ig_only(s)]
        if keep:
            kept_lines.append(" ".join(keep))
    text = "\n".join(kept_lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def hashtags(caption):
    seen, out = set(), []
    for h in _HASHTAG.findall(str(caption or "")):
        if h.lower() not in seen:
            seen.add(h.lower())
            out.append(h)
    return out


_FREEBIE = re.compile(r"[Cc]omment\s+[\"'“‘]?[A-Z0-9]{2,}[\"'”’]?\s+(?:and I'll send you|for|to get)\s+(.+)")


def freebie_line(caption, link):
    """On YouTube the comment-to-DM bot doesn't work, so "Comment WAIST for your free waist check" becomes
    "Get your free waist check: <link>" (the freebie link from the manifest or Notion)."""
    if not link:
        return None
    for line in str(caption or "").splitlines():
        m = _FREEBIE.search(line)
        if m:
            what = re.sub(r"\s*:\s*", ", ", m.group(1))        # "free guide: easy ways" -> "free guide, easy ways"
            what = re.sub(r"[^\w\s'&,()+-]+", "", what).strip(" .,")
            what = re.split(r"\s*\(", what)[0].strip()
            what = re.sub(r"^my\b", "our", what)
            if what:
                return f"Get {what}: {link}"
    return f"Free tool from this video: {link}"


def make_description(caption, y, manifest=None):
    yt = (manifest or {}).get("youtube") or {}
    if yt.get("description"):
        return clean(yt["description"]).strip()[:DESCRIPTION_MAX]
    body = strip_instagram_lines(caption)
    tail = []
    free = freebie_line(caption, (manifest or {}).get("freebie_link"))
    if free:
        tail.append(free)
    link = (manifest or {}).get("freebie_link") or ""
    if y.get("link") and link.rstrip("/") != str(y["link"]).rstrip("/"):     # not twice when the freebie IS that page
        tail.append(f"Free tools and guides: {y['link']}")
    tags = hashtags(caption)[:3]
    if tags:
        tail.append(" ".join(tags))
    tail_text = "\n\n".join(tail)
    room = DESCRIPTION_MAX - len(tail_text) - 2
    if len(body) > room:
        body = body[:room]
        body = body[:body.rfind("\n")] if "\n" in body else body
    return clean("\n\n".join(p for p in (body.strip(), tail_text) if p)).strip()


def marker(key, variant):
    """The hidden tag that lets the robot find its own upload again: hw-2026-12-12-F, hw-th-2026-11-21-D."""
    return f"hw-{key}-{variant}"


def tags_length(tags):
    """How YouTube counts the 500 characters: a space between tags, and quotes around tags with spaces."""
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def make_tags(caption, y, key, variant):
    out, seen = [], set()
    for t in [marker(key, variant)] + [h.lstrip("#") for h in hashtags(caption)] + list(y.get("extra_tags") or []):
        t = clean(t).strip()
        if len(t) < 2 or len(t) > 100 or t.lower() in seen:
            continue
        if tags_length(out + [t]) > TAGS_MAX:
            break
        seen.add(t.lower())
        out.append(t)
    return out


def build(manifest, variant_id, y, key):
    """{title, description, tags} for one version of a batch."""
    v = next(x for x in manifest["variants"] if x["id"] == variant_id)
    return {"title": make_title(v["hook"], y, manifest),
            "description": make_description(manifest.get("caption", ""), y, manifest),
            "tags": make_tags(manifest.get("caption", ""), y, key, variant_id)}
