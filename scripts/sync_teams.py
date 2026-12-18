"""Reconcile GitHub organization teams from repos.yaml (teams section).

For every team: create if missing, update description/privacy, and make membership
authoritative (add missing logins, remove logins not listed). Logins that are not
organization members are reported and skipped – invitations are never sent from here.

Authentication: GH_TOKEN with admin:org (GitHub App: Organization → Members RW).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gh_api import gh_api, gh_api_paginated
from repos_config import ORG, PLATFORM_ADMINS_TEAM, ConfigError, Team, load_config


def ensure_team(team: Team, dry_run: bool) -> None:
    existing = gh_api("GET", f"/orgs/{ORG}/teams/{team.slug}", ok_statuses=(404,))
    payload = {"name": team.slug, "description": team.description, "privacy": team.privacy}

    if existing is None:
        print(f"[create] team {ORG}/{team.slug}")
        if not dry_run:
            # GitHub adds the creating identity as maintainer automatically; the membership
            # sync below treats it like any other unlisted login and removes it.
            gh_api("POST", f"/orgs/{ORG}/teams", payload)
            existing = {}
    else:
        changed = existing.get("description") != team.description or existing.get("privacy") != team.privacy
        print(f"[{'update' if changed else 'ok'}] team {ORG}/{team.slug}")
        if changed and not dry_run:
            gh_api("PATCH", f"/orgs/{ORG}/teams/{team.slug}", payload)

    sync_members(team, dry_run, team_exists=existing is not None)


def sync_members(team: Team, dry_run: bool, team_exists: bool) -> None:
    current: set[str] = set()
    if team_exists:
        current = {m["login"].lower() for m in gh_api_paginated(f"/orgs/{ORG}/teams/{team.slug}/members")}
    desired = {m.lower() for m in team.members}

    # platform-admins are team maintainers so they can manage membership from the UI too
    role = "maintainer" if team.slug == PLATFORM_ADMINS_TEAM else "member"

    for login in sorted(desired - current):
        print(f"  + {login} ({role})")
        if dry_run:
            continue
        if gh_api("GET", f"/orgs/{ORG}/members/{login}", ok_statuses=(404, 302)) is None:
            print(f"  ! {login} is not a member of {ORG} – invite them first", file=sys.stderr)
            continue
        gh_api("PUT", f"/orgs/{ORG}/teams/{team.slug}/memberships/{login}", {"role": role})

    for login in sorted(current - desired):
        print(f"  - {login}")
        if not dry_run:
            gh_api("DELETE", f"/orgs/{ORG}/teams/{team.slug}/memberships/{login}")


def sync_teams(teams: list[Team], dry_run: bool) -> int:
    """Reconcile all teams; returns the number of failures."""
    failures = 0
    for team in teams:
        try:
            ensure_team(team, dry_run)
        except RuntimeError as exc:
            failures += 1
            print(f"  ! team {team.slug}: {exc}", file=sys.stderr)
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("repos.yaml"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"repos.yaml invalid:\n{exc}", file=sys.stderr)
        return 1

    failures = sync_teams(config.teams, args.dry_run)
    print(f"done: {len(config.teams) - failures}/{len(config.teams)} teams reconciled" + (" (dry-run)" if args.dry_run else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
