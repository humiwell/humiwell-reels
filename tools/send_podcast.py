"""Send one finished podcast reel to the robot (run on the laptop, after the edit is done).

    python tools/send_podcast.py --date 2026-12-11 --video "C:/.../10-humaira-bmi.mp4" \
        --notion https://www.notion.so/42ef663523bd812e839df144e587c00f \
        --topic "BMI was invented almost 200 years ago" --caption-file caption.txt \
        [--freebie-link https://humiwell.co.uk/tools/waist/] [--replace] [--no-push]

It uploads the video to the GitHub Release day-pod-<date>, writes batches/pod-<date>/manifest.json, checks it and
pushes. On the date the robot posts it at 11:45 UK straight to the main feed, ONLY if the Notion row says Approved,
using the caption on the Notion page (the --caption-file text is the fallback). The YouTube Short follows at 12:15.

Sending a podcast is not approving it: Sajjad approves in Notion. A day that has started posting is never changed.

Already posted on Instagram by hand? Add --posted-by-hand: the Instagram robot never touches it and the Shorts robot
copies it to YouTube (catch-up). Use the Instagram caption as the caption file. --kind song for a song reel, and
--key-suffix -2 when two went out on the same date.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reels.common import check_manifest, load_state  # noqa: E402
from shorts.text import strip_labels  # noqa: E402

REPO = "humiwell/humiwell-reels"
FFPROBE_GUESSES = [
    "ffprobe",
    str(Path.home() / "AppData/Local/Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe"
        / "ffmpeg-9.0.2-full_build/bin/ffprobe.exe"),
]


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "podcast"


def probe(video):
    for exe in FFPROBE_GUESSES:
        if shutil.which(exe) or Path(exe).exists():
            out = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration:stream=width,height,codec_type",
                                  "-of", "json", str(video)], capture_output=True, text=True)
            if out.returncode == 0:
                info = json.loads(out.stdout)
                v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
                a = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
                return float(info["format"]["duration"]), v.get("width"), v.get("height"), a
    raise SystemExit("ffprobe not found: install ffmpeg (winget install Gyan.FFmpeg)")


def run(*cmd, check=True):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(cmd[:3])} failed:\n{r.stderr or r.stdout}")
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True, help="the Notion date, YYYY-MM-DD (posted at 11:45 UK that day)")
    ap.add_argument("--video", required=True, help="the full-quality MP4 (with the voice, no music)")
    ap.add_argument("--notion", required=True, help="the Podcasts row link")
    ap.add_argument("--topic", required=True, help="the Notion Topic (becomes the YouTube title)")
    ap.add_argument("--caption-file", required=True, help="text file with the Instagram caption from Notion")
    ap.add_argument("--freebie-link", default="", help="the freebie link, for the YouTube description")
    ap.add_argument("--youtube-title", default="", help="optional: a different YouTube title")
    ap.add_argument("--replace", action="store_true", help="replace a podcast already sent for this date")
    ap.add_argument("--no-push", action="store_true", help="write the manifest only (for a test)")
    ap.add_argument("--posted-by-hand", action="store_true", help="already on Instagram: YouTube only")
    ap.add_argument("--kind", default="podcast", choices=["podcast", "song"], help="song needs --posted-by-hand")
    ap.add_argument("--key-suffix", default="", help="e.g. -2 for a second one on the same date")
    a = ap.parse_args(argv)
    a.topic = strip_labels(a.topic)      # "(podcast style 2)" is our own label, never public
    a.youtube_title = strip_labels(a.youtube_title)

    day = date.fromisoformat(a.date).isoformat()
    if a.kind == "song" and not a.posted_by_hand:
        raise SystemExit("--kind song is only for songs already posted by hand (songs stopped).")
    key = ("song-" if a.kind == "song" else "pod-") + day + a.key_suffix
    video = Path(a.video)
    if not video.exists():
        raise SystemExit(f"video not found: {video}")
    seconds, w, h, has_audio = probe(video)
    problems = []
    if (w, h) != (1080, 1920):
        problems.append(f"video is {w}x{h}, needs 1080x1920")
    top = 180      # up to 3 minutes, posted by the robot or by hand (raised from 90 s, 21 Dec 2026)
    if not 3 <= seconds <= top:
        problems.append(f"video is {seconds:.1f} s, it must be 3 to {top} s")
    if not has_audio:
        problems.append("video has no sound track (the voice is needed)")
    if video.stat().st_size > 100 * 1024 * 1024:
        problems.append("video is over 100 MB")
    if problems:
        raise SystemExit("Not sent:\n- " + "\n- ".join(problems))

    state = load_state()
    started = any(v.get("status") not in ("pending", None)
                  for v in ((state.get("days") or {}).get(key) or {}).get("variants", {}).values())
    if started:
        raise SystemExit(f"{key} has already started posting, so it can't be changed.")
    folder = ROOT / "batches" / key
    if folder.exists() and not a.replace:
        raise SystemExit(f"{key} was already sent. Add --replace to send a new version.")

    caption = Path(a.caption_file).read_text(encoding="utf-8").strip()
    fname = f"{day}_{slug(a.topic)}.mp4"
    manifest = {
        "contract_version": 1,
        "kind": a.kind,
        "reel": slug(a.topic),
        "post_date": day,
        "caption": caption,
        "notion_page": a.notion,
        "variants": [{"id": "A", "lever": a.kind, "hook": a.topic, "file": fname, "length_s": round(seconds, 2)}],
    }
    if a.freebie_link:
        manifest["freebie_link"] = a.freebie_link
    if a.posted_by_hand:
        manifest["instagram"] = "posted_by_hand"
    if a.key_suffix:
        manifest["key_suffix"] = a.key_suffix
    if a.youtube_title:
        manifest["youtube"] = {"title": a.youtube_title}
    check_manifest(manifest, key)

    if a.no_push:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
        return 0

    tag = f"day-{key}"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / fname
        shutil.copyfile(video, copy)
        if run("gh", "release", "view", tag, "--repo", REPO, check=False).returncode == 0:
            run("gh", "release", "upload", tag, str(copy), "--repo", REPO, "--clobber")
        else:
            run("gh", "release", "create", tag, str(copy), "--repo", REPO, "--title", key,
                "--notes", f"Podcast reel for {day}: {a.topic}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    run("git", "pull", "--rebase", "--autostash", "--quiet")
    run("git", "add", str(folder / "manifest.json"))
    run("git", "commit", "-m", f"{'YouTube catch-up' if a.posted_by_hand else 'Podcast batch'} {key}: {a.topic}")
    run("git", "push", "--quiet")
    if a.posted_by_hand:
        print(f"Sent {key}: {fname} ({seconds:.0f} s). YouTube only (already on Instagram).")
    else:
        print(f"Sent {key}: {fname} ({seconds:.0f} s). Posts at 11:45 UK on {day} if Notion says Approved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
