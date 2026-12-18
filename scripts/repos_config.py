"""Load and validate repos.yaml – shared by all CaC scripts."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ORG = "fkdevopsdotsite"
REPO_PREFIX = "DEV_"
VALID_LANGUAGES = {"nodejs", "go", "java", "rust"}
VALID_VISIBILITY = {"private", "internal", "public"}
VALID_ENVIRONMENTS = ["dev", "test", "prod"]
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
PLATFORM_ADMINS_TEAM = "platform-admins"
DEV_TEAM_PREFIX = "dev-team-"


class ConfigError(Exception):
    """Raised when repos.yaml is invalid."""


@dataclass
class Team:
    slug: str
    description: str
    members: list[str] = field(default_factory=list)
    # closed = visible to all org members; secret = visible to members only
    privacy: str = "closed"


@dataclass
class Config:
    teams: list[Team]
    apps: list[App]


@dataclass
class App:
    name: str
    description: str
    language: str
    team: str
    visibility: str = "private"
    environments: list[str] = field(default_factory=lambda: list(VALID_ENVIRONMENTS))
    topics: list[str] = field(default_factory=list)

    @property
    def repo_name(self) -> str:
        return f"{REPO_PREFIX}{self.name}"

    @property
    def full_name(self) -> str:
        return f"{ORG}/{self.repo_name}"

    @property
    def github_team(self) -> str:
        return f"{DEV_TEAM_PREFIX}{self.team}"

    @property
    def vault_secret_path(self) -> str:
        return f"secret/data/apps/{self.name}"


def _parse_teams(raw: dict, errors: list[str]) -> list[Team]:
    """Build the platform-admins team plus one dev-team-<key> per entry in teams.dev_teams."""
    section = raw.get("teams") or {}
    if not isinstance(section, dict):
        errors.append("'teams' must be a mapping")
        return []

    teams: list[Team] = []

    admins = section.get("platform_admins") or {}
    if not isinstance(admins, dict):
        errors.append("teams.platform_admins must be a mapping")
    else:
        teams.append(
            Team(
                slug=PLATFORM_ADMINS_TEAM,
                description=str(admins.get("description", "Platform administrators")),
                members=_parse_members("teams.platform_admins", admins, errors),
                privacy=str(admins.get("privacy", "closed")),
            )
        )

    dev_teams = section.get("dev_teams") or {}
    if not isinstance(dev_teams, dict):
        errors.append("teams.dev_teams must be a mapping")
        return teams

    for key, spec in dev_teams.items():
        ctx = f"teams.dev_teams.{key}"
        if not NAME_RE.match(str(key)):
            errors.append(f"{ctx}: key must match {NAME_RE.pattern}")
            continue
        spec = spec or {}
        if not isinstance(spec, dict):
            errors.append(f"{ctx}: must be a mapping")
            continue
        teams.append(
            Team(
                slug=f"{DEV_TEAM_PREFIX}{key}",
                description=str(spec.get("description", f"Development team {key}")),
                members=_parse_members(ctx, spec, errors),
                privacy=str(spec.get("privacy", "closed")),
            )
        )
    return teams


def _parse_members(ctx: str, spec: dict, errors: list[str]) -> list[str]:
    members = spec.get("members") or []
    if not isinstance(members, list) or any(not isinstance(m, str) or not m for m in members):
        errors.append(f"{ctx}.members must be a list of GitHub logins")
        return []
    return sorted(set(members))


def _parse_apps(raw: dict, errors: list[str]) -> list[App]:
    """Merge defaults into every app entry and validate it."""
    defaults = raw.get("defaults") or {}
    entries = raw.get("apps") or []
    if not isinstance(entries, list):
        errors.append("'apps' must be a list")
        return []

    apps: list[App] = []
    seen: set[str] = set()

    for idx, entry in enumerate(entries):
        ctx = f"apps[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{ctx}: must be a mapping")
            continue
        merged = {**defaults, **entry}
        # topics are additive: defaults + per-app
        merged["topics"] = sorted(set(defaults.get("topics", [])) | set(entry.get("topics", [])))

        for required in ("name", "description", "language", "team"):
            if not merged.get(required):
                errors.append(f"{ctx}: missing required field '{required}'")

        name = str(merged.get("name", ""))
        if name and not NAME_RE.match(name):
            errors.append(f"{ctx}: name '{name}' must match {NAME_RE.pattern}")
        if name in seen:
            errors.append(f"{ctx}: duplicate name '{name}'")
        seen.add(name)

        if merged.get("language") not in VALID_LANGUAGES:
            errors.append(f"{ctx}: language must be one of {sorted(VALID_LANGUAGES)}")
        if merged.get("visibility", "private") not in VALID_VISIBILITY:
            errors.append(f"{ctx}: visibility must be one of {sorted(VALID_VISIBILITY)}")

        envs = merged.get("environments", VALID_ENVIRONMENTS)
        if not envs or any(e not in VALID_ENVIRONMENTS for e in envs):
            errors.append(f"{ctx}: environments must be a non-empty subset of {VALID_ENVIRONMENTS}")

        if any(err.startswith(ctx) for err in errors):
            continue
        apps.append(
            App(
                name=name,
                description=str(merged["description"]),
                language=merged["language"],
                team=str(merged["team"]),
                visibility=merged.get("visibility", "private"),
                environments=list(envs),
                topics=merged["topics"],
            )
        )
    return apps


def load_config(path: Path) -> Config:
    """Parse repos.yaml into teams + apps and validate cross references."""
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ConfigError("repos.yaml must be a mapping")

    errors: list[str] = []
    teams = _parse_teams(raw, errors)
    apps = _parse_apps(raw, errors)

    known = {t.slug for t in teams}
    for app in apps:
        if app.github_team not in known:
            errors.append(
                f"apps[{app.name}]: team '{app.team}' is not defined in teams.dev_teams "
                f"(expected GitHub team {app.github_team})"
            )

    if errors:
        raise ConfigError("\n".join(errors))
    return Config(teams=teams, apps=apps)


def load_apps(path: Path) -> list[App]:
    """Convenience wrapper returning only the validated applications."""
    return load_config(path).apps


def main() -> int:
    """CLI: validate repos.yaml and print a summary."""
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "repos.yaml")
    try:
        config = load_config(path)
    except ConfigError as exc:
        print(f"::error file={path}::repos.yaml is invalid\n{exc}", file=sys.stderr)
        return 1
    print(f"{path}: {len(config.teams)} team(s), {len(config.apps)} app(s) valid")
    for team in config.teams:
        print(f"  - team {ORG}/{team.slug:<30} members={','.join(team.members) or '-'}")
    for app in config.apps:
        print(f"  - repo {app.full_name:<40} {app.language:<6} team={app.github_team} envs={','.join(app.environments)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
