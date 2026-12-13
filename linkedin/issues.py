"""Closing and answering GitHub issues (the login flow). Opening one is reels.common.open_issue."""
import requests

from reels.common import REPO, _gh_headers


def _api(path=""):
    return f"https://api.github.com/repos/{REPO}/issues{path}"


def close_issues(title_starts, comment):
    """Closes every open issue whose title starts with one of the given texts."""
    headers = _gh_headers()
    if not headers:
        return
    r = requests.get(_api(), headers=headers, params={"state": "open", "per_page": 100}, timeout=30)
    r.raise_for_status()
    for i in r.json():
        if "pull_request" in i or not i["title"].startswith(tuple(title_starts)):
            continue
        requests.post(_api(f"/{i['number']}/comments"), headers=headers, json={"body": comment}, timeout=30)
        requests.patch(_api(f"/{i['number']}"), headers=headers, json={"state": "closed"}, timeout=30)
        print(f"[issue closed] {i['title']}")


def finish_issue(number, comment, new_body=None):
    """Comments on one issue, optionally replaces its text (to remove the login code), and closes it."""
    headers = _gh_headers()
    if not headers or not number:
        print(f"[issue {number}] {comment}")
        return
    requests.post(_api(f"/{number}/comments"), headers=headers, json={"body": comment}, timeout=30)
    patch = {"state": "closed"}
    if new_body is not None:
        patch["body"] = new_body
    requests.patch(_api(f"/{number}"), headers=headers, json=patch, timeout=30)
