"""Send one finished parable reel to the robot (run on the laptop, after the edit is done).

    python tools/send_parable.py --date 2026-12-29 \
        --video "C:/Users/h/Downloads/humiwell insta/Parables/episodes/02-the-lost-key/02-the-lost-key.mp4" \
        [--notion https://www.notion.so/<Parables row>] [--story "The lost key"] [--caption-file caption.txt] \
        [--replace] [--no-push]

It uploads the video to the GitHub Release day-par-<date>, writes batches/par-<date>/manifest.json, checks it and
pushes, the same way tools/send_podcast.py sends a podcast. On the date the robot posts it at the parable slot
(config.yml parable: slots, 19:30 UK) straight to the main feed, ONLY if the parable lane is switched on
(parable: enabled: true) and the Parables row in Notion says Approved, using the caption on the Notion page.

Defaults, so usually only --date and --video are needed:
  --caption-file  NN-slug-caption.txt beside the video (the fallback caption if the Notion page has none)
  --story         the video's file name without the number, e.g. "02-the-lost-key" -> "The lost key"
  --notion        left out = the robot finds the Parables row by its Date

Sending a parable is not approving it: Sajjad approves in Notion. A day that has started posting is never changed.
Parables must be under 90 s (Instagram's music stops at 90 s).
"""
import argparse
import json
import re
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reels.common import PAR_PREFIX, check_manifest, load_state  # noqa: E402
from send_podcast import REPO, probe, run, slug  # noqa: E402  (same video checks and git/gh steps as podcasts)

MAX_SECONDS = 90


def story_from_file(video):
    """'02-the-lost-key.mp4' -> 'The lost key'."""
    words = re.sub(r"^\d+[-_ ]*", "", Path(video).stem).replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else "Parable"


def default_caption_file(video):
    """'.../02-the-lost-key.mp4' -> '.../02-the-lost-key-caption.txt'."""
    video = Path(video)
    return video.with_name(f"{video.stem}-caption.txt")


def build_manifest(day, story, caption, seconds, notion=""):
    """The batch manifest for one parable. Checked with the robot's own rules before it is returned."""
    key = PAR_PREFIX + day
    manifest = {
        "contract_version": 1,
        "kind": "parable",
        "reel": slug(story),
        "post_date": day,
        "caption": caption,
        "variants": [{"id": "A", "lever": "parable", "hook": story, "file": f"{day}_{slug(story)}.mp4",
                      "length_s": round(seconds, 2)}],
    }
    if notion:
        manifest["notion_page"] = notion
    check_manifest(manifest, key)
    return key, manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True, help="the Notion date, YYYY-MM-DD (posted at the parable slot that day)")
    ap.add_argument("--video", required=True, help="the finished MP4 (narration, no music)")
    ap.add_argument("--notion", default="", help="optional: the Parables row link (else found by Date)")
    ap.add_argument("--story", default="", help="optional: the story's name (default: from the file name)")
    ap.add_argument("--caption-file", default="", help="optional: caption text file (default: NN-slug-caption.txt)")
    ap.add_argument("--replace", action="store_true", help="replace a parable already sent for this date")
    ap.add_argument("--no-push", action="store_true", help="check and print the manifest only (for a test)")
    a = ap.parse_args(argv)

    day = date.fromisoformat(a.date).isoformat()
    video = Path(a.video)
    if not video.exists():
        raise SystemExit(f"video not found: {video}")
    cap_file = Path(a.caption_file) if a.caption_file else default_caption_file(video)
    if not cap_file.exists():
        raise SystemExit(f"caption file not found: {cap_file} (give one with --caption-file)")
    caption = cap_file.read_text(encoding="utf-8").strip()
    story = a.story or story_from_file(video)

    seconds, w, h, has_audio = probe(video)
    problems = []
    if (w, h) != (1080, 1920):
        problems.append(f"video is {w}x{h}, needs 1080x1920")
    if not 3 <= seconds < MAX_SECONDS:
        problems.append(f"video is {seconds:.1f} s, a parable must be under {MAX_SECONDS} s")
    if not has_audio:
        problems.append("video has no sound track (the narration is needed)")
    if video.stat().st_size > 100 * 1024 * 1024:
        problems.append("video is over 100 MB")
    if not caption:
        problems.append(f"caption file is empty: {cap_file}")
    if problems:
        raise SystemExit("Not sent:\n- " + "\n- ".join(problems))

    key, manifest = build_manifest(day, story, caption, seconds, a.notion)
    state = load_state()
    started = any(v.get("status") not in ("pending", None)
                  for v in ((state.get("days") or {}).get(key) or {}).get("variants", {}).values())
    if started:
        raise SystemExit(f"{key} has already started posting, so it can't be changed.")
    folder = ROOT / "batches" / key
    if folder.exists() and not a.replace:
        raise SystemExit(f"{key} was already sent. Add --replace to send a new version.")

    if a.no_push:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
        return 0

    fname = manifest["variants"][0]["file"]
    tag = f"day-{key}"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / fname
        shutil.copyfile(video, copy)
        if run("gh", "release", "view", tag, "--repo", REPO, check=False).returncode == 0:
            run("gh", "release", "upload", tag, str(copy), "--repo", REPO, "--clobber")
        else:
            run("gh", "release", "create", tag, str(copy), "--repo", REPO, "--title", key,
                "--notes", f"Parable reel for {day}: {story}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    run("git", "pull", "--rebase", "--autostash", "--quiet")
    run("git", "add", str(folder / "manifest.json"))
    run("git", "commit", "-m", f"Parable batch {key}: {story}")
    run("git", "push", "--quiet")
    print(f"Sent {key}: {fname} ({seconds:.0f} s). Posts on {day} at the parable slot if the parable lane is on "
          "and Notion says Approved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
