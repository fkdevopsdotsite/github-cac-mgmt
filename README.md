# github-cac-mgmt

GitHub **Configuration-as-Code** for the `fkdevopsdotsite` organization. A single file –
[`repos.yaml`](./repos.yaml) – is the source of truth for every application repository and its
isolated Vault access.

```text
repos.yaml ──push to main──▶ apply.yaml
                               ├─ job repos ............ org teams platform-admins, dev-team-<key>  (create / update / members)
                               │                         fkdevopsdotsite/DEV_<name>                 (create / update)
                               └─ job vault-policies ... PR to iam-keycloak-gitops/vault-policies/apps/<name>.yaml
```

## Teams

The `teams` section is authoritative for the organization teams the platform relies on:

| Key | GitHub team | Role |
|-----|-------------|------|
| `teams.platform_admins` | `platform-admins` | `admin` on every `DEV_*` repo; mirrors the Keycloak `platform-admins` group that owns `secret/data/platform/*` |
| `teams.dev_teams.<key>` | `dev-team-<key>` | `push` on repos whose `team: <key>`; mirrors Keycloak `dev-team-<key>` |

- Every `apps[].team` must reference a key in `teams.dev_teams` – validation fails otherwise.
- Membership is reconciled both ways (add + remove). Logins must already be organization members;
  non-members are reported and skipped, invitations are never sent automatically.
- `platform-admins` members are added as team *maintainers*, developers as *members*.

## What a `repos.yaml` entry produces

| Artefact | Detail |
|----------|--------|
| Repository `fkdevopsdotsite/DEV_<name>` | private by default, `main` auto-initialised so Backstage can push the skeleton, squash/rebase only, auto-delete branches |
| Topics | `defaults.topics` ∪ `topics` ∪ `lang-<language>` ∪ `team-<team>` |
| Team access | `dev-team-<team>` → `push`, `platform-admins` → `admin` (teams are created first by `sync_teams.py`) |
| Branch protection on `main` | PR + 1 approval, required check `ci` (Kargo promotion commits land via PR/auto-merge) |
| Actions variables | `APP_NAME`, `APP_LANGUAGE`, `APP_TEAM`, `VAULT_APP_PATH`, `ENVIRONMENTS` – consumed by the scaffolded `ci.yaml` |
| Vault policy fragment | `vault-policies/apps/<name>.yaml` in `iam-keycloak-gitops` (see below) |

Repositories are **never deleted** by this automation. Removing an entry only prunes its Vault
fragment; archive the repository manually.

## Vault isolation contract

For each app and each environment in `environments` (default `dev`, `test`, `prod`) the generated
Bank-Vaults `externalConfig` fragment contains:

```yaml
policies:
  - name: app-<name>-<env>
    rules: |
      path "secret/data/apps/<name>/<env>/*"     { capabilities = ["read"] }
      path "secret/metadata/apps/<name>/<env>/*" { capabilities = ["read", "list"] }
      path "secret/data/platform/*"              { capabilities = ["deny"] }
      path "secret/metadata/platform/*"          { capabilities = ["deny"] }
auth:
  - type: kubernetes
    path: kubernetes-<env>          # one Kubernetes auth mount per spoke/env cluster
    roles:
      - name: app-<name>
        bound_service_account_names: [<name>]
        bound_service_account_namespaces: [<name>-<env>]
        policies: [app-<name>-<env>]
        ttl: 1h
```

- Workloads get **read-only** access and only to their own `<name>/<env>` subtree.
- `secret/data/platform/*` is explicitly denied (defence in depth on top of Vault's default deny).
- Writing application secrets (Crossplane-generated DB/S3 credentials, developer-supplied values)
  is handled by platform-side policies in `iam-keycloak-gitops`, not here.
- `iam-keycloak-gitops` merges all `vault-policies/apps/*.yaml` fragments into the Vault CR's
  `spec.externalConfig`; files starting with the `# GENERATED …` marker are owned by this repo.

## Workflows

| Workflow | Trigger | Purpose |
|----------|---------|---------|
| [`validate.yaml`](./.github/workflows/validate.yaml) | pull request | schema validation, unit tests, rendered fragments in the job summary |
| [`apply.yaml`](./.github/workflows/apply.yaml) | push to `main`, manual (`dry_run` option) | reconcile repositories, open/update PR `cac/vault-app-policies` in `iam-keycloak-gitops` |

### Required GitHub App

Create an organization GitHub App and install it on `fkdevopsdotsite` with:

| Permission | Level | Used for |
|------------|-------|----------|
| Repository → Administration | Read & write | create repos, topics, branch protection |
| Repository → Contents | Read & write | push policy branch to `iam-keycloak-gitops` |
| Repository → Pull requests | Read & write | open the policy PR |
| Repository → Variables | Read & write | Actions variables |
| Organization → Members | Read & write | create teams, manage membership |

Store in this repository: variable `CAC_APP_ID`, secret `CAC_APP_PRIVATE_KEY` (PEM).
No tokens or keys are ever committed.

## Local usage

```bash
pip install -r requirements.txt
python scripts/repos_config.py repos.yaml                       # validate
python -m pytest -q                                              # tests
python scripts/generate_vault_policies.py --output-dir /tmp/apps # preview fragments
GH_TOKEN=$(gh auth token) python scripts/sync_repos.py --dry-run # teams + repos: what would change
GH_TOKEN=$(gh auth token) python scripts/sync_teams.py --dry-run # teams only
```

Team management needs a token with `admin:org` (`gh auth refresh -s admin:org`); repositories alone
work with `repo`. Use `--skip-teams` to reconcile repositories without touching teams.

## Adding an application

1. Add an entry to `repos.yaml` (see field documentation at the top of the file).
2. Open a PR – `validate` shows the resulting Vault fragment.
3. Merge – `apply` creates `DEV_<name>` and opens the policy PR in `iam-keycloak-gitops`.
4. Review/merge that PR; ArgoCD (sync wave `1`) applies the policies to Vault.
5. Scaffold the code with the matching Backstage template; it pushes into the prepared repository.
