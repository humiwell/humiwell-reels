"""The launch gate (tools/launch_gate.py) waits for Apple, then writes valid batches the right robots pick up."""
import json
import sys
from datetime import date
from pathlib import Path

from reels.common import by_hand, check_manifest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import launch_gate as G  # noqa: E402

PLAN = json.loads(G.PLAN.read_text(encoding="utf-8"))


def test_versions_compare_as_numbers():
    assert G.version_tuple("1.10.0") > G.version_tuple("1.2.0") >= G.version_tuple("1.2")
    assert G.version_tuple("1.1.0") < G.version_tuple(PLAN["requires_ios_version"])


def test_every_film_makes_an_instagram_batch_and_an_ad_batch():
    for film in PLAN["films"]:
        (ck, comment, cfile), (ak, ad, afile) = G.manifests_for(film, date(2026, 12, 21))
        check_manifest(comment, ck)
        check_manifest(ad, ak)
        assert ck == "song-2026-12-21" and ak == "song-2026-12-21-ad"
        assert "Comment APP" in comment["caption"] and not by_hand(comment)
        assert all(comment[p] == {"skip": True} for p in ("youtube", "tiktok", "x", "linkedin"))
        assert by_hand(ad) and "Comment" not in ad["caption"]
        assert ad["youtube"]["title"] and ad["tiktok"]["caption"] and ad["x"]["caption"] and ad["linkedin"]["caption"]
        assert comment["notion"] is False and ad["notion"] is False
        assert cfile.endswith("-comment.mp4") and afile.endswith("-ad.mp4")


def test_not_live_yet_does_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(G, "live_version", lambda plan: "1.1.0")
    monkeypatch.setattr(sys, "argv", ["launch_gate.py"])
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(dict(PLAN, queued_from=None)), encoding="utf-8")
    monkeypatch.setattr(G, "PLAN", plan)
    assert G.main() == 0
    assert "Not live yet" in capsys.readouterr().out
