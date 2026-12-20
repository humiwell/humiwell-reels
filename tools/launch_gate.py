"""Queues the app launch films once Apple has the new iOS version live (launch/plan.json).

Sajjad asked (20 Dec 2026) to wait for Apple before posting the Workout and Calorie camera films, because every film
shows Workout and the App Store still had 1.1.0. The "Launch gate" workflow runs this every 2 hours:

- It reads the live App Store version (Apple's public lookup). Older than requires_ios_version: nothing happens.
- Once it is live, it queues one film a day from the next day (UK):
    batches/song-<date>/       the comment version, an Instagram trial reel with its own sound (the song lane).
                               Off every other platform ("skip"), no Notion row ("notion": false).
    batches/song-<date>-ad/    the ad version for YouTube, TikTok, X and LinkedIn (their song lanes, own sound),
                               marked "posted_by_hand" so the Instagram robot leaves it alone.
  Each gets its own release (day-song-<date>, day-song-<date>-ad), copied from the launch-staging release.
- It writes queued_from into launch/plan.json, commits, pushes and opens an issue with the dates.

Facebook and moving the trial reels to the main feed stay with Sajjad.

python tools/launch_gate.py                 check Apple, queue if live (needs GH_TOKEN and git push rights)
python tools/launch_gate.py --dry-run       print what it would do; changes nothing
python tools/launch_gate.py --pretend-version 1.2.0 --dry-run    test the queueing without Apple
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PLAN = ROOT / "launch" / "plan.json"
REPO = os.environ.get("GITHUB_REPOSITORY", "humiwell/humiwell-reels")


def version_tuple(v):
    return tuple(int(p) for p in str(v).split(".") if p.isdigit())


def live_version(plan):
    url = f"https://itunes.apple.com/lookup?id={plan['app_store_id']}&country={plan.get('country', 'gb')}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "humiwell-launch-gate"}), timeout=30) as r:
        res = json.load(r).get("results") or []
    if not res:
        raise RuntimeError("Apple's lookup returned no app")
    return res[0]["version"]


def manifests_for(film, day):
    d = day.isoformat()
    comment = {
        "contract_version": 1,
        "kind": "song",
        "reel": f"launch-{film['slug']}",
        "post_date": d,
        "caption": film["instagram"],
        "notion": False,
        "youtube": {"skip": True}, "tiktok": {"skip": True}, "x": {"skip": True}, "linkedin": {"skip": True},
        "variants": [{"id": "A", "lever": "app launch", "hook": film["hook"],
                      "file": f"{d}_launch-{film['slug']}.mp4", "length_s": film["length_comment"]}],
    }
    ad = {
        "contract_version": 1,
        "kind": "song",
        "key_suffix": "-ad",
        "reel": f"launch-{film['slug']}-ad",
        "post_date": d,
        "instagram": "posted_by_hand",
        "caption": film["yt_desc"],
        "notion": False,
        "youtube": {"title": film["yt_title"], "description": film["yt_desc"]},
        "tiktok": {"caption": film["tiktok"]},
        "x": {"caption": film["x"]},
        "linkedin": {"caption": film["linkedin"]},
        "variants": [{"id": "A", "lever": "app launch", "hook": film["hook"],
                      "file": f"{d}_launch-{film['slug']}-ad.mp4", "length_s": film["length_ad"]}],
    }
    return [(f"song-{d}", comment, film["comment_file"]), (f"song-{d}-ad", ad, film["ad_file"])]


def gh(*args, check=True):
    return subprocess.run(["gh", *args, "--repo", REPO], check=check, capture_output=True, text=True)


def git(*args):
    subprocess.run(["git", *args], cwd=ROOT, check=True)


def make_release(key, staged_name, final_name, tmp, dry):
    tag = f"day-{key}"
    if dry:
        print(f"  would create release {tag} with {final_name} (from {staged_name})")
        return
    src = Path(tmp) / staged_name
    if not src.exists():
        gh("release", "download", "launch-staging", "-p", staged_name, "-D", tmp)
    dst = Path(tmp) / final_name
    shutil.copyfile(src, dst)
    if gh("release", "view", tag, check=False).returncode == 0:
        gh("release", "upload", tag, str(dst), "--clobber")
    else:
        gh("release", "create", tag, str(dst), "--title", key, "--notes", f"App launch film for {key}")
    print(f"  release {tag}: {final_name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pretend-version", default="")
    a = ap.parse_args()
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    if plan.get("queued_from"):
        print(f"Already queued from {plan['queued_from']}. Nothing to do.")
        return 0
    need = plan["requires_ios_version"]
    have = a.pretend_version or live_version(plan)
    print(f"App Store (gb) has {have}; the films wait for {need}.")
    if version_tuple(have) < version_tuple(need):
        print("Not live yet. Checking again on the next run.")
        return 0

    start = datetime.now(ZoneInfo("Europe/London")).date() + timedelta(days=1)
    batch_dir = ROOT / "batches"
    days = [start + timedelta(days=i) for i in range(len(plan["films"]))]
    clash = [d for d in days if (batch_dir / f"song-{d.isoformat()}").exists()
             or (batch_dir / f"song-{d.isoformat()}-ad").exists()]
    if clash:
        print(f"PROBLEM: song batches already exist on {', '.join(map(str, clash))}. Not queueing.")
        return 1

    from reels.common import check_manifest
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for film, day in zip(plan["films"], days):
            for key, m, staged in manifests_for(film, day):
                check_manifest(m, key)
                make_release(key, staged, m["variants"][0]["file"], tmp, a.dry_run)
                path = batch_dir / key / "manifest.json"
                if a.dry_run:
                    print(f"  would write {path.relative_to(ROOT)}")
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            rows.append(f"| {day.strftime('%a %d %b')} | {film['hook']} | trial reel 18:30 | YouTube, TikTok, X, LinkedIn 19:15 |")
    if a.dry_run:
        print("\n".join(rows))
        return 0

    check = subprocess.run([sys.executable, "-m", "reels", "validate", "--online"], cwd=ROOT, capture_output=True, text=True)
    print(check.stdout[-3000:])
    if check.returncode != 0 or "PROBLEM" in check.stdout:
        print("PROBLEM: the new batches did not pass the check, so nothing is committed. They will be retried next run.")
        for d in days:
            for key in (f"song-{d.isoformat()}", f"song-{d.isoformat()}-ad"):
                shutil.rmtree(batch_dir / key, ignore_errors=True)
        return 1
    plan["queued_from"] = start.isoformat()
    plan["queued_because"] = f"App Store had {have} on {date.today().isoformat()}"
    PLAN.write_text(json.dumps(plan, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    git("config", "user.name", "Launch gate")
    git("config", "user.email", "actions@users.noreply.github.com")
    git("add", "batches", "launch/plan.json")
    git("commit", "-m", f"Launch gate: iOS {have} is live, app launch films queued from {start.isoformat()}")
    for attempt in range(4):
        try:
            git("pull", "--rebase", "-q", "origin", "main")
            git("push", "-q", "origin", "HEAD:main")
            break
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
    from reels.common import open_issue
    body = (f"Apple has iOS {have} live, so the Workout and Calorie camera launch films are queued, one a day:\n\n"
            "| Date | Film | Instagram | Other platforms |\n|---|---|---|---|\n" + "\n".join(rows) +
            "\n\nInstagram gets the version ending \"Comment APP for the link\" as a trial reel with its own sound, "
            "and the DM bot answers APP. YouTube, TikTok, X and LinkedIn get the ad version.\n\n"
            "Your part: share each trial reel to followers when you're happy with it, and post it to Facebook by hand.\n"
            "To stop one: delete its batches/song-<date> and batches/song-<date>-ad folders before 18:30 that day.")
    open_issue(f"App launch films queued from {start.strftime('%d %b')}", body, False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
