"""Create/update DEV_* repositories in the GitHub organization from repos.yaml.

Teams from the `teams` section are reconciled first (see sync_teams.py) so that
permissions can be granted. Idempotent: existing repositories are updated in place
(description, visibility, topics, team permission, branch protection). Repositories are
never deleted here – removal from repos.yaml only removes the Vault policy fragment;
archive repos manually.

Authentication: GH_TOKEN environment variable (GitHub App installation token in CI).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gh_api import gh_api
from repos_config import ORG, PLATFORM_ADMINS_TEAM, App, ConfigError, load_config
from sync_teams import sync_teams

DEFAULT_BRANCH = "main"


def repo_exists(app: App) -> bool:
    return gh_api("GET", f"/repos/{app.full_name}", ok_statuses=(404,)) is not None


def desired_repo_settings(app: App) -> dict:
    return {
        "name": app.repo_name,
        "description": app.description,
        "visibility": app.visibility,
        "has_issues": True,
        "has_projects": False,
        "has_wiki": False,
        "allow_squash_merge": True,
        "allow_merge_commit": False,
        "allow_rebase_merge": True,
        "delete_branch_on_merge": True,
        "allow_auto_merge": True,
    }


def ensure_repo(app: App, dry_run: bool) -> None:
    exists = repo_exists(app)
    settings = desired_repo_settings(app)
    if exists:
        print(f"[update] {app.full_name}")
        if not dry_run:
            gh_api("PATCH", f"/repos/{app.full_name}", settings)
    else:
        print(f"[create] {app.full_name}")
        if not dry_run:
            # auto_init gives Backstage a main branch to push the scaffolded skeleton onto
            gh_api("POST", f"/orgs/{ORG}/repos", {**settings, "auto_init": True})

    if dry_run:
        return
    gh_api("PUT", f"/repos/{app.full_name}/topics", {"names": app.topics + [f"lang-{app.language}", f"team-{app.team}"]})
    ensure_team_permission(app)
    ensure_branch_protection(app)
    ensure_repo_variables(app)


def ensure_team_permission(app: App) -> None:
    """Developer team gets push, platform-admins gets admin. Missing teams are reported, not fatal."""
    for team, permission in ((app.github_team, "push"), (PLATFORM_ADMINS_TEAM, "admin")):
        resp = gh_api("GET", f"/orgs/{ORG}/teams/{team}", ok_statuses=(404,))
        if resp is None:
            print(f"  ! team {ORG}/{team} does not exist – skipping permission grant", file=sys.stderr)
            continue
        gh_api("PUT", f"/orgs/{ORG}/teams/{team}/repos/{app.full_name}", {"permission": permission})


def ensure_branch_protection(app: App) -> None:
    """Protect main: PR required, CI must pass, Kargo bot may push promotion commits via bypass."""
    gh_api(
        "PUT",
        f"/repos/{app.full_name}/branches/{DEFAULT_BRANCH}/protection",
        {
            "required_status_checks": {"strict": True, "contexts": ["ci"]},
            "enforce_admins": False,
            "required_pull_request_reviews": {"required_approving_review_count": 1},
            "restrictions": None,
            "allow_force_pushes": False,
            "allow_deletions": False,
        },
        ok_statuses=(403,),  # branch protection is unavailable on private repos of free orgs
    )


def ensure_repo_variables(app: App) -> None:
    """Non-secret Actions variables consumed by the scaffolded CI workflow."""
    variables = {
        "APP_NAME": app.name,
        "APP_LANGUAGE": app.language,
        "APP_TEAM": app.team,
        "VAULT_APP_PATH": app.vault_secret_path,
        "ENVIRONMENTS": ",".join(app.environments),
    }
    for key, value in variables.items():
        existing = gh_api("GET", f"/repos/{app.full_name}/actions/variables/{key}", ok_statuses=(404,))
        if existing is None:
            gh_api("POST", f"/repos/{app.full_name}/actions/variables", {"name": key, "value": value})
        elif existing.get("value") != value:
            gh_api("PATCH", f"/repos/{app.full_name}/actions/variables/{key}", {"name": key, "value": value})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("repos.yaml"))
    parser.add_argument("--dry-run", action="store_true", help="Only show what would be created/updated")
    parser.add_argument("--skip-teams", action="store_true", help="Do not reconcile organization teams first")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"repos.yaml invalid:\n{exc}", file=sys.stderr)
        return 1

    team_failures = 0 if args.skip_teams else sync_teams(config.teams, args.dry_run)

    apps = config.apps
    repo_failures = 0
    for app in apps:
        try:
            ensure_repo(app, args.dry_run)
        except RuntimeError as exc:
            repo_failures += 1
            print(f"  ! {app.full_name}: {exc}", file=sys.stderr)

    suffix = " (dry-run)" if args.dry_run else ""
    if not args.skip_teams:
        print(f"done: {len(config.teams) - team_failures}/{len(config.teams)} teams reconciled{suffix}")
    print(f"done: {len(apps) - repo_failures}/{len(apps)} repositories reconciled{suffix}")
    return 1 if team_failures or repo_failures else 0


if __name__ == "__main__":
    sys.exit(main())
