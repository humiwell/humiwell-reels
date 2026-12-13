"""The LinkedIn caption of a post. LinkedIn is a professional audience, so the caption is calm and plain:
no emojis, no Instagram-only lines, no comment calls to action.

Which caption is used, first match wins:
1. "linkedin": {"caption": "..."} in the batch's manifest (written ahead of time, used exactly as written).
2. A "LinkedIn caption" text property on the batch's Notion row, if the row has one and it is filled in.
3. A clean-up of the Instagram caption (the Notion caption for podcasts, else the manifest caption):
   - emojis taken out;
   - Instagram-only sentences taken out (link in bio, save this, send it to, tag a friend, follow for more, DM us);
   - "Comment WORD for X" goes, and "Free tool: <title> at https://humiwell.co.uk/tools/<slug>/" is added at the
     end of the text, using the keyword list copied from the comment bot (linkedin/keywords.json).
     A keyword not on that list: no free tool line.
   - then "Free wellness tools: https://humiwell.co.uk/tools/" and up to 3 hashtags.
LinkedIn allows 3,000 characters, counted after the little-text backslashes are added.
"""
import json
import re
from pathlib import Path

from shorts import text as T

from .api import MAX_CAPTION, little_text

KEYWORDS_FILE = Path(__file__).resolve().parent / "keywords.json"
NOTION_PROPERTY = "LinkedIn caption"

_LI_ONLY = [
    re.compile(r"\bfollow (?:us |me |@?humiwell )?for (?:more|daily|part)\b", re.I),
    re.compile(r"^follow\b", re.I),
    re.compile(r"\bhit (?:the )?follow\b", re.I),
    re.compile(r"\bcheck (?:your|the) (?:dms?|inbox|message requests)\b", re.I),
    re.compile(r"\bin (?:your|the) (?:dms?|inbox)\b", re.I),
]
_COMMENT = re.compile(r"\b[Cc]omment\s+[\"'“‘]?([A-Z][A-Z0-9]{1,})[\"'”’]?")
# Emojis, pictographs, flags, dingbats, arrows used as bullets, plus the joiners and variation selectors around them.
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0001F1E6-\U0001F1FF"
                    "\U00002190-\U000021FF\U00002300-\U000023FF\u200d\ufe0e\ufe0f\u20e3]")
_GUIDE_WORDS = re.compile(r"\b(guide|ideas|list|meditations?|plan|picks|walk-through|menu|checklist)\b", re.I)


# ---- keyword -> free tool ---------------------------------------------------------
def load_keywords(path=None):
    """{"FIBRE": {"slug": "fibre", "title": "30g fibre counter", "keyword": "FIBRE"}, "FIBER": <same>, ...}"""
    data = json.loads(Path(path or KEYWORDS_FILE).read_text(encoding="utf-8"))
    out = {}
    for word, e in (data.get("keywords") or {}).items():
        if not isinstance(e, dict):
            continue
        e = dict(e, keyword=word.upper())
        out[word.upper()] = e
        for a in e.get("aliases") or []:
            out.setdefault(str(a).upper(), e)
    return out


def tool_link(entry, tools_base):
    if entry.get("url"):
        return entry["url"]
    return f"{str(tools_base).rstrip('/')}/{entry['slug']}/"


def comment_keyword(caption):
    for line in str(caption or "").splitlines():
        m = _COMMENT.search(line)
        if m:
            return m.group(1).upper()
    return None


def freebie(caption, keywords, tools_base):
    """{keyword, title, link} for the caption's "Comment WORD" line when WORD is on the keyword list, else None."""
    word = comment_keyword(caption)
    entry = keywords.get(word) if word else None
    if not entry:
        return None
    title = re.sub(r"\bfree\s+", "", entry.get("title", "")).strip()
    return {"keyword": entry["keyword"], "title": title[:1].upper() + title[1:], "link": tool_link(entry, tools_base)}


def freebie_line(fb, tools_base):
    """ "Free tool: 30g fibre counter at https://humiwell.co.uk/tools/fibre/". None when it is just the tools page
    (the last line of the caption already gives that link)."""
    if not fb or fb["link"].rstrip("/") == str(tools_base).rstrip("/"):
        return None
    kind = "Free guide" if _GUIDE_WORDS.search(fb["title"]) else "Free tool"
    return f"{kind}: {fb['title']} at {fb['link']}"


# ---- caption ------------------------------------------------------------------------
def strip_emojis(text):
    out = _EMOJI.sub("", str(text or ""))
    out = re.sub(r"[ \t]{2,}", " ", out)
    return "\n".join(line.strip() for line in out.splitlines())


def _drop(sentence):
    s = sentence.strip()
    return bool(_COMMENT.search(s)) or T._ig_only(s) or any(p.search(s) for p in _LI_ONLY)


def clean_body(caption, free_line=None):
    """The Instagram caption as plain LinkedIn text, with the free tool line at the end (the first lines stay the
    hook, which is what LinkedIn shows before "see more")."""
    kept = []
    for line in strip_emojis(caption).splitlines():
        if line.strip() and not T._HASHTAG.sub("", line).strip(" .,"):
            continue                        # a hashtag-only line (they go at the end instead)
        if not line.strip():
            kept.append("")
            continue
        if _COMMENT.search(line):
            continue                        # the whole "Comment WORD ..." paragraph is the Instagram call to action
        keep = []
        for s in [x for x in T._SENTENCE_END.split(line.strip()) if x.strip()]:
            if _drop(s):
                continue
            s = T._HASHTAG.sub(lambda m: m.group(0)[1:], s)       # inline #Word becomes Word
            keep.append(s.replace("@humiwell", "Humiwell").strip())
        keep = [k for k in keep if k.strip(" .,-")]
        if keep:
            kept.append(" ".join(keep))
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    if free_line:
        body = f"{body}\n\n{free_line}".strip()
    return body


def _fits(text):
    return len(little_text(text)) <= MAX_CAPTION


def _trim(text):
    while not _fits(text):
        text = text[:-50].rstrip()
    return text


def caption(manifest, s, ig_caption=None, notion_caption=None, keywords=None):
    """(caption text, where it came from). The API adds the little-text backslashes when it posts."""
    li = (manifest or {}).get("linkedin") or {}
    if str(li.get("caption") or "").strip():
        return _trim(str(li["caption"]).strip()), "manifest linkedin.caption"
    if str(notion_caption or "").strip():
        return _trim(str(notion_caption).strip()), f"Notion \"{NOTION_PROPERTY}\""
    cap = ig_caption or (manifest or {}).get("caption", "")
    tools = s.get("link") or "https://humiwell.co.uk/tools/"
    keywords = keywords if keywords is not None else load_keywords()
    body = clean_body(cap, freebie_line(freebie(cap, keywords, tools), tools))
    tail = [f"Free wellness tools: {tools}"]
    tags = T.hashtags(cap)[: int(s.get("hashtags_max", 3))]
    if tags:
        tail.append(" ".join(tags))
    tail_text = "\n\n".join(tail)
    text = "\n\n".join(p for p in (body, tail_text) if p).strip()
    while not _fits(text) and body:
        body = body[:-100]
        body = body[:body.rfind("\n")] if "\n" in body else body
        text = "\n\n".join(p for p in (body.strip(), tail_text) if p).strip()
    return text, "cleaned-up Instagram caption"


def notion_caption(client, page_id):
    """The row's "LinkedIn caption" text property, or None (no such property, or empty)."""
    if client is None or not page_id:
        return None
    prop = ((client.page(page_id) or {}).get("properties") or {}).get(NOTION_PROPERTY) or {}
    parts = prop.get("rich_text") or prop.get("title") or []
    text = "".join(p.get("plain_text", "") for p in parts).strip()
    return text or None


def video_title(hook, keep_caps=("UK", "NHS")):
    return strip_emojis(T.shorten_title(T.sentence_case(str(hook or ""), keep_caps))).strip()
