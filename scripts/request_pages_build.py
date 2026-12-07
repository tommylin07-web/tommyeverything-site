#!/usr/bin/env python3
"""Request a GitHub Pages build when a GITHUB_TOKEN push will not start one.

Publishing this site from the main branch does not run for commits pushed by
a workflow using the default GITHUB_TOKEN. See scripts/BLACKBEAR_RSS.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

IN_PROGRESS_OR_DONE = {"queued", "building", "built"}
API_VERSION = "2022-11-28"


def needs_build(status_code: int, payload: dict | None, head: str) -> bool:
    if status_code != 200 or not payload:
        return True
    commit = str(payload.get("commit") or "")
    status = str(payload.get("status") or "")
    return not (commit == head and status in IN_PROGRESS_OR_DONE)


def _request(method: str, url: str, token: str) -> tuple[int, dict | None, str]:
    request = urllib.request.Request(
        url,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "tommyeverything-blackbear-sync",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        status = error.code
    payload = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
    return status, payload, raw


def main() -> int:
    if os.environ.get("PAT_PUSH") == "true" and os.environ.get("PUSHED") == "true":
        print("Push used PAGES_DEPLOY_TOKEN; the branch Pages build will run on its own.")
        return 0
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    head = os.environ.get("HEAD_SHA", "").strip()
    if not head:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    pushed = os.environ.get("PUSHED") == "true"
    if not token or not repo or not head:
        print("missing GH_TOKEN, GITHUB_REPOSITORY, or HEAD_SHA", file=sys.stderr)
        return 1
    base = f"https://api.github.com/repos/{repo}/pages/builds"
    status, payload, raw = _request("GET", f"{base}/latest", token)
    if status in {401, 403} and not pushed:
        print(f"Pages API HTTP {status} on a run with no new commit; not failing the no-op.")
        return 0
    if not needs_build(status, payload, head):
        print(f"Pages already matches {head[:7]} ({payload.get('status') if payload else status}).")
        return 0
    print(f"latest Pages build HTTP {status}; requesting a build of {head[:7]}.")
    if status not in {200, 201} and raw.strip():
        print(raw[:500])
    post_status, _post_payload, post_raw = _request("POST", base, token)
    print(f"pages build request HTTP {post_status}")
    if post_raw.strip():
        print(post_raw[:500])
    if post_status in {200, 201, 202, 409}:
        return 0
    print(
        "GitHub did not start a Pages build for this GITHUB_TOKEN commit. "
        "The episode commit is still on main. See scripts/BLACKBEAR_RSS.md.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
