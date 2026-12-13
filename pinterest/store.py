"""The Pinterest robot's memory (state/pinterest.json) and how it is saved to GitHub mid-run.
Only state/pinterest.json is ever committed by this robot, so it never clashes with the other robots.
No token is ever written here: tokens live only in GitHub secrets (only their dates are kept)."""
import json
import os
import subprocess
import time
from pathlib import Path

from reels.common import ROOT

STATE_FILE = ROOT / "state" / "pinterest.json"
SAVE_PATHS = ("state/pinterest.json",)


def empty():
    return {"batches": {}, "issues": {}, "token": {}, "calls": {}, "board": {}, "live_since": None}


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


def git_sync(message="Pinterest robot: update state", root=ROOT, run=subprocess.run, sleep=time.sleep):
    """On GitHub only: commits state/pinterest.json and pushes it. True when GitHub has it. Off GitHub: True."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return True

    def git(*args):
        return run(["git", *args], cwd=root, capture_output=True, text=True)

    git("config", "user.name", "pinterest-robot")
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
    print("Could not save the Pinterest robot's progress to GitHub.")
    return False
