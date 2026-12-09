"""The Shorts robot's memory (state/youtube.json) and how it is saved to GitHub mid-run.

Only these paths are ever committed by the Shorts robot, so it never clashes with the Instagram robot,
which commits state/state.json, results/<day>.json and results.csv.
"""
import json
import os
import subprocess
import time
from pathlib import Path

from reels.common import ROOT

STATE_FILE = ROOT / "state" / "youtube.json"
RESULTS_DIR = ROOT / "results" / "youtube"
RESULTS_CSV = ROOT / "results" / "youtube.csv"
SAVE_PATHS = ("state/youtube.json", "results/youtube", "results/youtube.csv")


def empty():
    return {"batches": {}, "paused_until": None, "issues": {}, "channel": {}}


def load(path=None):
    p = Path(path or STATE_FILE)
    if p.exists():
        s = json.loads(p.read_text(encoding="utf-8"))
        for k, v in empty().items():
            s.setdefault(k, v)
        return s
    return empty()


def save(state, path=None):
    p = Path(path or STATE_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def git_sync(message="Shorts robot: update state", root=ROOT, run=subprocess.run, sleep=time.sleep):
    """On GitHub only: commits the Shorts robot's files and pushes them. True when GitHub has them.
    Off GitHub (on a laptop) it does nothing and returns True."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return True

    def git(*args):
        return run(["git", *args], cwd=root, capture_output=True, text=True)

    git("config", "user.name", "shorts-robot")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    for p in SAVE_PATHS:
        if (Path(root) / p).exists():
            git("add", "--", p)
    if git("diff", "--cached", "--quiet").returncode != 0:
        git("commit", "-m", message)
    for _ in range(3):
        if (git("pull", "--rebase", "--autostash", "--quiet").returncode == 0
                and git("push", "--quiet").returncode == 0):
            return True
        git("rebase", "--abort")
        sleep(10)
    print("Could not save the Shorts robot's progress to GitHub.")
    return False
