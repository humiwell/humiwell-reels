"""Shorts titles, descriptions and tags, checked on made-up and on every real caption in batches/."""
import pytest

from reels.common import key_date, load_manifests
from shorts import settings, text

Y = settings.youtube_settings({})


@pytest.mark.parametrize("hook,want", [
    ("EXPENSIVE SKINCARE WON'T FIX A TIRED FACE. 5 FREE HABITS THAT HELP",
     "Expensive skincare won't fix a tired face. 5 free habits that help"),
    ("HALF OF BRITS DON'T KNOW THIS NHS WINTER ADVICE", "Half of Brits don't know this NHS winter advice"),
    ("7 THINGS I STOPPED DOING THAT FIXED MY FOCUS AT WORK", "7 things I stopped doing that fixed my focus at work"),
    ("BLOATED BY 3PM EVERY DAY? 7 HABITS TO TRY THIS WEEK", "Bloated by 3pm every day? 7 habits to try this week"),
    ("7 HABITS FOR A SHARPER BRAIN IN YOUR 30S", "7 habits for a sharper brain in your 30s"),
    ("JAPANESE WALKING: THE 30-MINUTE WALK EVERYONE'S TALKING ABOUT",
     "Japanese walking: the 30-minute walk everyone's talking about"),
    ("LOW B12 AND D3 WITH IBS OR PCOS? ASK YOUR GP ABOUT HRT", "Low B12 and D3 with IBS or PCOS? Ask your GP about HRT"),
    ("SLEPT BADLY SINCE CHRISTMAS? 7 WAYS TO RESET BY NEW YEAR", "Slept badly since Christmas? 7 ways to reset by New Year"),
    ("I'M DONE WITH 'MAXXING'", "I'm done with 'maxxing'"),
    ("THE UK'S FAVOURITE MEAL DEAL", "The UK's favourite meal deal"),
])
def test_sentence_case(hook, want):
    assert text.sentence_case(hook, Y["keep_caps"]) == want


def test_normal_case_hooks_are_left_alone():
    hook = "That jacket potato you have for lunch? Keep the skin on. It's doing more than you think."
    assert text.sentence_case(hook, Y["keep_caps"]) == hook


def test_keep_caps_and_proper_nouns_come_from_config():
    y = dict(Y, keep_caps=["UK", "SAD"], proper_nouns=["Lidl"])
    assert text.make_title("SAD IN A UK WINTER? TRY LIDL", y) == "SAD in a UK winter? Try Lidl"


def test_title_length_rules():
    # <= 70: kept whole (a trailing full stop is dropped)
    assert text.shorten_title("Short and sweet.") == "Short and sweet"
    # > 70 with a sentence end between 40 and 70: cut there
    long = "Over 65? Protein is the one you might be missing. 6 easy ways to add it"
    assert text.shorten_title(long) == "Over 65? Protein is the one you might be missing"
    # > 70 but the only sentence end would leave under 40 characters: keep the whole title (<= 100)
    t = "Christmas party season starts now. 7 habits so you don't feel wrecked by December"
    assert text.shorten_title(t) == t
    # over 100 with no good sentence end: cut at a word, never mid-word, with an ellipsis
    words = "word " * 40
    out = text.shorten_title(words)
    assert len(out) <= 100 and out.endswith("…") and "wor…" not in out
    # < and > are stripped
    assert text.shorten_title("Fibre <30g> a day") == "Fibre 30g a day"


def test_manifest_youtube_block_wins():
    m = {"caption": "Comment FIBRE for x\n\nReal text.\n\n#A #B", "variants": [{"id": "A", "hook": "HOOK"}],
         "youtube": {"title": "My own title", "description": "My own description"}}
    b = text.build(m, "A", Y, "2026-12-12")
    assert b["title"] == "My own title" and b["description"] == "My own description"
    assert b["tags"][0] == "hw-2026-12-12-A"


CAPTION = """Comment GLOW for your free look-less-tired picks ✨

The most expensive thing in most bathroom cabinets is doing the least work.

Who's the healthier one in your relationship? Tag them.

Find the full list via the link in bio. It's free.

DM me "PLAN" and I'll send it. Or just try number 3 tonight.

Save this for date night, and send it to your other half. Pick one to start together.

Save this for your next "I look exhausted" morning, and share it with the group chat.

#WomensWellnessUK #SkincareUK #BeautySleep #HealthyHabitsUK #UKWellness"""


def test_instagram_only_sentences_are_removed():
    d = text.make_description(CAPTION, Y)
    assert "Comment GLOW" not in d and "Tag them" not in d and "link in bio" not in d
    assert "DM me" not in d and "Save this" not in d and "send it to" not in d and "share it with" not in d
    # the good parts of mixed lines stay
    assert "Who's the healthier one in your relationship?" in d
    assert "It's free." in d and "Or just try number 3 tonight." in d and "Pick one to start together." in d
    assert "The most expensive thing in most bathroom cabinets is doing the least work." in d
    # link line, then only the first 3 hashtags
    assert d.endswith("Free tools and guides: https://humiwell.co.uk/tools/\n\n#WomensWellnessUK #SkincareUK #BeautySleep")
    assert "#HealthyHabitsUK" not in d


def test_hashtags_after_the_first_three_become_tags_and_tags_fit_500():
    tags = text.make_tags(CAPTION, Y, "2026-12-12", "F")
    assert tags[0] == "hw-2026-12-12-F"
    assert {"HealthyHabitsUK", "UKWellness", "Humiwell"} <= set(tags)
    many = " ".join(f"#Tag{i:03d}LongerWordsHere" for i in range(60))
    t = text.make_tags(many, Y, "th-2026-12-12", "A")
    assert t[0] == "hw-th-2026-12-12-A" and text.tags_length(t) <= 500


def test_tags_length_counts_like_youtube():
    assert text.tags_length(["ab", "c d"]) == 2 + 1 + 3 + 2


def test_every_real_manifest(capsys):
    """Builds the title and description for every version of every batch, checks the rules, and prints them
    (pytest -s tests/test_shorts_text.py::test_every_real_manifest to read them)."""
    manifests, problems = load_manifests()
    assert manifests and not problems
    for key, m in sorted(manifests.items()):
        for v in m["variants"]:
            b = text.build(m, v["id"], Y, key)
            assert 0 < len(b["title"]) <= 100, b["title"]
            assert "<" not in b["title"] + b["description"] and ">" not in b["title"] + b["description"]
            assert len(b["description"]) <= 5000
            assert text.tags_length(b["tags"]) <= 500
            assert not b["title"].isupper()
            print(f"{key} {v['id']}: {b['title']}")
        d = text.build(m, m["variants"][0]["id"], Y, key)["description"]
        # The Instagram-only checks cover the captions that existed when this was written (up to 27 Dec 2026),
        # so a future caption with a harmless "Comment below" never turns the Check run red.
        if key_date(key) <= "2026-12-27":
            for gone in ("Comment ", "Save this", "send it to", "Tag them", "link in bio"):
                assert gone not in d, (key, gone)
        # The tools page is always linked (as the freebie line itself when the freebie IS the tools page).
        # The app launch films (reel "launch-...") link to the app instead.
        assert ("Free tools and guides: https://humiwell.co.uk/tools/" in d or "tools: https://humiwell.co.uk/tools/" in d
                or (str(m.get("reel", "")).startswith("launch-") and "https://humiwell.co.uk/app/" in d)
                or m.get("tools_link") is False)   # a reel Sajjad wanted with no link (Just thoughts, 21 Dec 2026)
        assert d.splitlines()[-1].count("#") <= 3
        print("  " + d.replace("\n", "\n  "))


@pytest.mark.parametrize("raw, want", [
    ("Sajjad: put that thought on trial (style 2)", "Sajjad: put that thought on trial"),
    ("Humaira: osteoporosis starts in your 30s (podcast style 2)", "Humaira: osteoporosis starts in your 30s"),
    ("Humaira: Calorie Camera at my favourite restaurant (vlog style)",
     "Humaira: Calorie Camera at my favourite restaurant"),
    ("Still bloated? [Podcast Welly style]", "Still bloated?"),
    ("Still bloated? - podcast style 2", "Still bloated?"),
    ("Our cinema snack swap (Dune 3)", "Our cinema snack swap (Dune 3)"),
    ("We are shutting down (60+ free tools)", "We are shutting down (60+ free tools)"),
    ("Eat Mediterranean style", "Eat Mediterranean style"),
    ("My favourite podcast", "My favourite podcast"),
])
def test_internal_format_labels_never_reach_a_public_title(raw, want):
    from linkedin import text as LX
    from pinterest import text as PX
    m = {"youtube": {"title": raw}}
    assert text.make_title(raw, {}) == want
    assert text.make_title("x", {}, m) == want
    assert LX.video_title(raw) == want
    assert PX.title(raw) == want
