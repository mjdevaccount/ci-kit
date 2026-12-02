# Repository settings (`ci-repo-settings-audit`, `apps` extra)

`ci-app-audit`'s sibling ([github-apps.md](github-apps.md)), for the repositories instead of the
Apps: an account's repository security settings declared in a reviewed manifest, and any
difference from live a red scheduled run.

## Why a setting needs a declaration

Secret scanning, push protection, Dependabot alerts, private vulnerability reporting, immutable
releases, CodeQL default setup and visibility all change on settings pages. None of them leaves a
commit, a failed run or a log line, and every one fails **open**: a push-protection switch turned
off blocks nothing and says nothing; a repository created last week starts with every switch off,
so a dependency bot that reads Dependabot alerts there reads an empty list and reports it as clean.

## The manifest

YAML or JSON.

```yaml
owner: example-user                 # the account whose repositories are audited
every_repo:                         # held on every declared repository
  vulnerability_alerts: true
  dependabot_security_updates: false   # a dependency bot owns updates; GitHub's PRs stay off
public_repos:                       # added for every repository DECLARED public
  secret_scanning: true
  secret_scanning_push_protection: true
repos:                              # EVERY non-archived repository, each with its visibility
  lib-a: {visibility: public, immutable_releases: true, private_vulnerability_reporting: true,
          code_scanning: [actions, python]}
  app-b: {visibility: private}
```

- A repository's own keys win over `public_repos`, which wins over `every_repo`.
- `visibility` is required per repository and cannot sit in a shared block: a repository flipped
  public is drift, and it is also what turns `public_repos` on for it.
- Coverage is the account, not the list: a live repository the manifest does not name is drift,
  and so is a declared one that is gone or archived. Archived repositories are skipped (read-only).
- Only declared settings are read. An unknown key, a wrong type or a repository declared twice is
  an invalid manifest.

| setting | type | read from |
|---|---|---|
| `visibility` | `public` / `private` / `internal` | `GET /repos/O/R` |
| `vulnerability_alerts` | bool | `GET .../vulnerability-alerts` (204 on, 404 off) |
| `secret_scanning`, `secret_scanning_push_protection`, `secret_scanning_non_provider_patterns`, `secret_scanning_validity_checks` | bool | `GET /repos/O/R` `.security_and_analysis.<key>.status` |
| `dependabot_security_updates` | bool | `GET .../automated-security-fixes` `.enabled` |
| `private_vulnerability_reporting` | bool | `GET .../private-vulnerability-reporting` `.enabled` |
| `immutable_releases` | bool | `GET .../immutable-releases` `.enabled` |
| `code_scanning` | `false` or a language list | `GET .../code-scanning/default-setup` (`not-configured` = false) |

GitHub returns `security_and_analysis: null` for a private repository without paid GHAS, so the
secret-scanning keys belong on public repositories only; declared on such a private one they are
exit 2 (unreadable), never a silent "off". `dependabot_security_updates` is read from its own
endpoint for that reason; its 404 (GitHub's answer when Dependabot alerts are off) reads as off,
any other flag endpoint's 404 stays unreadable.

## The token

`--token-env VAR` (default `GH_TOKEN`, then `GITHUB_TOKEN`), never argv, never printed. It needs
**Administration read** on every audited repository: an App installation token (the repository
list is `GET /installation/repositories`), or the owner's own token (`GET /user/repos?affiliation=owner`
when the installation list answers 401/403/404). An installation whose `repository_selection` is
not `all` is exit 2: a new repository outside it would never be flagged as undeclared. (The owner
list has no such field: a fine-grained token narrowed to some repositories narrows the check too.)

## Exit codes

| exit | meaning |
|---|---|
| 0 | every declared setting matches live, every live repository is declared |
| 1 | drift, one line each: `lib-a: vulnerability_alerts declared on, live off`; an undeclared live repository; a declared one gone. Under `--validate`: the manifest is invalid |
| 2 | could not look: the manifest unreadable (or invalid, outside `--validate`), no token, a list or setting read that failed, a declared key GitHub did not return. Reads are per setting: one unreadable setting never hides another's drift, on the same repository or another |

## CLI

```bash
ci-repo-settings-audit --manifest ci/github-repo-settings.yml            # GH_TOKEN from the env
ci-repo-settings-audit --manifest ci/github-repo-settings.yml --validate # no network: the pre-merge check
ci-repo-settings-audit --selftest  # synthetic repositories on an in-process fake GitHub: bad = 1, good = 0, blind = 2
```

## Scheduled, as a reusable workflow

[`repo-settings.yml`](reusable-workflows.md#repo-settingsyml) mints an `administration:read`
installation token from the caller's App (revoked at job end by `actions/create-github-app-token`)
and runs the audit, then its selftest. As with `app-audit.yml`, the red is the deliverable: run it
on a `schedule:` and let whatever watches your scheduled workflows watch this one too.

```yaml
on:
  schedule: [{cron: "17 6 * * *"}]
  workflow_dispatch:
jobs:
  repos:
    uses: mjdevaccount/ci-kit/.github/workflows/repo-settings.yml@v1
    with:
      manifest: ci/github-repo-settings.yml
      client-id: Iv23liEXAMPLE
    secrets:
      app-private-key: ${{ secrets.EXAMPLE_BOT_PRIVATE_KEY }}
```

## What it does not do

It never writes a setting. Turning a switch back on is a person's (or a session's) decision, made
with the red run in front of them; a tool that silently re-enabled what someone turned off would
hide why it was turned off.
