"""Thin wrapper around the gh CLI for GitHub REST calls (auth via GH_TOKEN)."""

from __future__ import annotations

import json
import re
import subprocess


def gh_api(method: str, endpoint: str, body: dict | None = None, ok_statuses: tuple[int, ...] = ()) -> dict | list | None:
    """Call the GitHub REST API. Returns parsed JSON, {} for empty bodies, or None when the
    response status is listed in ok_statuses (e.g. 404 for "does not exist")."""
    cmd = ["gh", "api", "--method", method, endpoint, "-H", "Accept: application/vnd.github+json"]
    if body is not None:
        cmd += ["--input", "-"]
    result = subprocess.run(
        cmd,
        input=json.dumps(body) if body is not None else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        if status_from_error(result.stderr) in ok_statuses:
            return None
        raise RuntimeError(f"gh api {method} {endpoint} failed: {result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def gh_api_paginated(endpoint: str) -> list:
    """GET all pages of a list endpoint; items are emitted one JSON object per line."""
    result = subprocess.run(
        ["gh", "api", "--paginate", endpoint, "-H", "Accept: application/vnd.github+json", "--jq", ".[]"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh api GET {endpoint} failed: {result.stderr.strip()}")
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def status_from_error(stderr: str) -> int | None:
    """Extract HTTP status code from a gh error message like 'gh: Not Found (HTTP 404)'."""
    match = re.search(r"HTTP (\d{3})", stderr)
    return int(match.group(1)) if match else None
