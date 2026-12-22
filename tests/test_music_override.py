from reels.common import with_music_override


def test_no_override_keeps_lane():
    L = {"music": "bed", "bed_volume": 0.07, "slot": "11:45"}
    assert with_music_override(L, {"youtube": {"title": "x"}}, "youtube") is L
    assert with_music_override(L, None, "youtube") is L


def test_override_only_music_keys_and_only_its_platform():
    L = {"music": "sound", "sound_volume": 12, "slot": "11:45", "sounds": ["1"]}
    m = {"tiktok": {"music_override": {"sound_volume": 60, "sounds": ["2"], "slot": "03:00"}},
         "youtube": {"music_override": {"track": "02-the-swan-the-soundlings.mp3"}}}
    out = with_music_override(L, m, "tiktok")
    assert out["sound_volume"] == 60 and out["sounds"] == ["2"]
    assert out["slot"] == "11:45"          # not a music key: ignored
    assert L["sound_volume"] == 12          # lane settings untouched
    assert with_music_override(L, m, "x") is L
