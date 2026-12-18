from pathlib import Path

import pytest
import yaml

from generate_vault_policies import GENERATED_MARKER, write_fragments
from repos_config import ConfigError, load_apps, load_config


def write_config(tmp_path: Path, text: str) -> Path:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(text)
    return cfg


TEAMS = """
teams:
  platform_admins:
    members: [Admin1, admin1, admin2]
  dev_teams:
    alpha: {description: Alpha, members: [dev1]}
    beta: {}
"""

VALID = TEAMS + """
defaults:
  topics: [idp]
apps:
  - name: hello-node
    description: sample
    language: nodejs
    team: alpha
  - name: api
    description: api
    language: go
    team: beta
    environments: [dev, prod]
    topics: [valkey]
"""


def test_load_apps_merges_defaults_and_derives_names(tmp_path):
    apps = load_apps(write_config(tmp_path, VALID))
    assert [a.repo_name for a in apps] == ["DEV_hello-node", "DEV_api"]
    assert apps[0].environments == ["dev", "test", "prod"]
    assert apps[1].environments == ["dev", "prod"]
    assert apps[1].topics == ["idp", "valkey"]
    assert apps[0].github_team == "dev-team-alpha"
    assert apps[0].vault_secret_path == "secret/data/apps/hello-node"


@pytest.mark.parametrize(
    "bad_entry, expected",
    [
        ("name: Bad_Name\n    description: d\n    language: go\n    team: t", "must match"),
        ("name: ok\n    description: d\n    language: cobol\n    team: t", "language must be one of"),
        ("name: ok\n    description: d\n    language: go\n    team: t\n    environments: [staging]", "environments"),
        ("name: ok\n    language: go\n    team: t", "missing required field 'description'"),
    ],
)
def test_load_apps_rejects_invalid_entries(tmp_path, bad_entry, expected):
    cfg = write_config(tmp_path, TEAMS + f"apps:\n  - {bad_entry}\n")
    with pytest.raises(ConfigError, match=expected):
        load_apps(cfg)


def test_duplicate_names_rejected(tmp_path):
    cfg = write_config(
        tmp_path,
        TEAMS + "apps:\n"
        "  - {name: a, description: d, language: go, team: t}\n"
        "  - {name: a, description: d, language: go, team: t}\n",
    )
    with pytest.raises(ConfigError, match="duplicate name 'a'"):
        load_apps(cfg)


def test_fragment_is_isolated_per_app_and_env(tmp_path):
    apps = load_apps(write_config(tmp_path, VALID))
    out = tmp_path / "apps"
    created, updated, pruned = write_fragments(apps, out, prune=True)
    assert {p.name for p in created} == {"hello-node.yaml", "api.yaml"}
    assert updated == [] and pruned == []

    text = (out / "api.yaml").read_text()
    assert text.startswith(GENERATED_MARKER)
    doc = yaml.safe_load(text)

    assert [p["name"] for p in doc["policies"]] == ["app-api-dev", "app-api-prod"]
    for policy, env in zip(doc["policies"], ["dev", "prod"]):
        rules = policy["rules"]
        assert f'path "secret/data/apps/api/{env}/*"' in rules
        assert 'capabilities = ["read"]' in rules
        assert 'path "secret/data/platform/*"' in rules and '["deny"]' in rules
        # no write capabilities and no access to other apps/envs
        for forbidden in ("create", "update", "delete", "hello-node", "secret/data/apps/*"):
            assert forbidden not in rules

    assert [a["path"] for a in doc["auth"]] == ["kubernetes-dev", "kubernetes-prod"]
    role = doc["auth"][0]["roles"][0]
    assert role["bound_service_account_names"] == ["api"]
    assert role["bound_service_account_namespaces"] == ["api-dev"]
    assert role["policies"] == ["app-api-dev"]


def test_write_fragments_is_idempotent_and_prunes_only_generated(tmp_path):
    apps = load_apps(write_config(tmp_path, VALID))
    out = tmp_path / "apps"
    write_fragments(apps, out, prune=True)

    # second run: nothing changes
    assert write_fragments(apps, out, prune=True) == ([], [], [])

    # orphan generated fragment is pruned, hand-written one survives
    (out / "legacy.yaml").write_text(GENERATED_MARKER + "\npolicies: []\n")
    (out / "manual.yaml").write_text("policies: []\n")
    _, _, pruned = write_fragments(apps, out, prune=True)
    assert [p.name for p in pruned] == ["legacy.yaml"]
    assert (out / "manual.yaml").exists()


@pytest.mark.parametrize(
    "stderr, expected",
    [
        ("gh: Not Found (HTTP 404)", 404),
        ("gh: Resource not accessible by integration (HTTP 403)\n{...}", 403),
        ("HTTP 422: Validation Failed", 422),
        ("connection refused", None),
    ],
)
def test_status_from_gh_error(stderr, expected):
    from gh_api import status_from_error as _status_from_error

    assert _status_from_error(stderr) == expected


def test_load_config_builds_teams(tmp_path):
    config = load_config(write_config(tmp_path, VALID))
    by_slug = {t.slug: t for t in config.teams}
    assert set(by_slug) == {"platform-admins", "dev-team-alpha", "dev-team-beta"}
    assert by_slug["platform-admins"].members == ["Admin1", "admin1", "admin2"]
    assert by_slug["dev-team-alpha"].description == "Alpha"
    assert by_slug["dev-team-beta"].members == []
    assert by_slug["dev-team-beta"].privacy == "closed"


def test_app_referencing_unknown_team_is_rejected(tmp_path):
    cfg = write_config(
        tmp_path,
        TEAMS + "apps:\n  - {name: svc, description: d, language: go, team: gamma}\n",
    )
    with pytest.raises(ConfigError, match="team 'gamma' is not defined in teams.dev_teams"):
        load_config(cfg)


def test_invalid_team_members_rejected(tmp_path):
    cfg = write_config(tmp_path, "teams:\n  platform_admins:\n    members: not-a-list\napps: []\n")
    with pytest.raises(ConfigError, match="teams.platform_admins.members must be a list"):
        load_config(cfg)


def test_gh_api_paginated_parses_one_object_per_line(monkeypatch):
    import subprocess

    import gh_api

    def fake_run(cmd, **kwargs):
        assert "--paginate" in cmd and "--slurp" not in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout='{"login": "a"}\n{"login": "b"}\n\n', stderr="")

    monkeypatch.setattr(gh_api.subprocess, "run", fake_run)
    assert gh_api.gh_api_paginated("/orgs/x/teams/t/members") == [{"login": "a"}, {"login": "b"}]
