# Pins, releases and runners

Gates and helpers that keep what a repo runs current and fetchable: kit pins that lag, a deploy
branch that only holds green commits, installs that do not resolve from a lock, third-party
binaries pinned by digest, private git dependencies in CI, runner queue time, and the shared
Renovate preset.

| command / file | module | what |
|---|---|---|
| `ci-pin-drift` | `ci_kit/pin_drift.py` | every exact pin of a kit is its newest release tag |
| `ci-green` | `ci_kit/ci_green.py` | fast-forward a `ci-green` branch to the commit CI just passed on the default branch |
| `ci-tf-seed` | `ci_kit/tf_seed.py` | fill terraform's provider cache from the lock file, off GitHub's download path |
| `ci-queue-wait` | `ci_kit/queue_wait.py` | p90 time a workflow's runs waited for a runner |
| `ci-unlocked-installs` | `ci_kit/unlocked_installs.py` | no new package install that does not resolve from a lock (Scorecard Pinned-Dependencies + kit rules) |
| `ci-dep-census` | `ci_kit/dep_census.py` | across a list of repos: who locks a package, at which version, who is on a bad one |
| library | `ci_kit/release_bin.py` | a third-party CLI pinned by version + sha256 per platform |
| shell | `ci_kit/git_ssh.sh`, `ci_kit/ssh_retry.sh` | a private GitHub git dependency in a runner install |
| preset | `renovate/default.json5` | one shared Renovate policy |

## `ci-pin-drift`

Every `<kit>@vX.Y.Z` / `?tag=vX.Y.Z` / `<kit>/releases/download/vX.Y.Z/` / PEP 508
`<kit>[extras]==X.Y.Z` pin (an index pin, PEP 503 name, read as tag `vX.Y.Z`; v1.12.0) in the
given files is the newest release tag on `--remote`, else exit 1. A kit fix that never reaches a
consumer must not fail silently.

- Moving refs (`@v1`) and SHA pins are deliberately NOT pins here: `v1` cannot lag by
  construction, and a SHA says nothing comparable. Neither is a range or a pre-release.
- `--remote` is required (no default), and the kit's name in a pin is the remote's last path
  component (`--name` to override). The newest release is the highest `vX.Y.Z` tag on the remote
  (`git ls-remote --tags`), read with the same credential that installs the package.
- `--grace-hours` (default 24 since v1.21.0, 48 since v1.35.0): a lag whose EVERY missing release
  is dated and younger than that (by DATE, not version) is printed PENDING and exits 0: the bump
  is Renovate's, not yet landed, so a daily cron no longer goes red the day after every kit
  release. An unreadable or future release date, a private kit (no credential in the date fetch)
  and a phantom pin get no grace; `0` = strict.
- A remote read (`ls-remote`, the date fetch) is tried three times at 40 s each (v1.47.0): a
  stalled connection is a printed failed try and, when a later try answers, a `::warning::`, not a
  red "could not look". Each date-fetch try uses its own bare repo.
- A file that pins nothing is exit 2 (ci-kit's own CI runs that blind direction).
- `--package PKG` (v1.108.0): a repo that releases each package on its own tag,
  `<pkg>-vX.Y.Z` (a workspace), is read per package. The pins are `<kit>@<pkg>-vX.Y.Z` /
  `?tag=<pkg>-vX.Y.Z` / a release asset under that tag, and the newest release is the highest
  `<pkg>-vX.Y.Z` tag, so another package's release is never this one's lag. No index pin is read
  in this mode. Renovate's preset bumps the same shapes (`groundwork package pinned by git URL tag`),
  so this is the watcher for that bumper.

```bash
uvx --from git+https://github.com/mjdevaccount/ci-kit@v1.51.0 ci-pin-drift --file uv.lock --remote https://github.com/mjdevaccount/ci-kit.git
ci-pin-drift --file .github/workflows/ci.yml --remote https://github.com/mjdevaccount/groundwork.git --package host-kit
```

## `ci-green`

Fast-forward a `ci-green` branch to the commit CI just PASSED on the default branch (v1.22.0), so a
host that BUILDS from its checkout follows `origin/ci-green` instead of `origin/main` and never
deploys a merge whose push CI failed. The host needs no GitHub credential to read it.

| state | action | exit |
|---|---|---|
| sha not on the default branch's history | nothing | 1 |
| branch absent | create it at the sha | 0 `created` |
| branch == sha | nothing | 0 `current` |
| branch is an ancestor | push the sha, NON-force | 0 `advanced` |
| sha is an ancestor (an older run finished last) | nothing | 0 `older` |
| diverged (someone pushed it by hand, or main was rewritten) | nothing, never forced | 1 |

It refuses the default branch, `main` and `master` as the target; `--dry-run` prints the plan;
exit 2 when it could not look. Reusable workflow: `ci-green.yml`
([reusable-workflows.md](../reusable-workflows.md#ci-greenyml)).

## `ci-tf-seed`

Fill terraform's provider cache from `.terraform.lock.hcl` without GitHub's release-download path.
A cold `terraform init` fetches each provider's SHA256SUMS, `.sig` and zip from wherever the
registry points; for a provider hosted on GitHub releases that endpoint 504'd for over an hour
(2026-11-08) and init failed. A WARM init does not touch it. So this fills the cache first,
through `release_bin.fetch` (retry plus the REST asset fallback).

- For each `provider` block: if `$TF_PLUGIN_CACHE_DIR/<host>/<ns>/<type>/<version>/<os>_<arch>/`
  exists, nothing. Otherwise ask the registry's download endpoint for the zip URL and its sha256,
  fetch, refuse a sha256 mismatch, unpack beside the target and rename in.
- With no `TF_PLUGIN_CACHE_DIR` it uses `$RUNNER_TEMP/tf-plugin-cache` and exports it through
  `$GITHUB_ENV`.
- Trust: the registry's sha256 judges the download; terraform (>= 1.4) then uses a cached provider
  only when its hash is in the committed lock file. The registry signature is not checked here.
- Exit 0 seeded or already cached, 1 a sha256 mismatch, 2 did not finish (no lock file, a fetch
  that failed after the retries, a registry answer it cannot read).

## `ci-queue-wait`

The p90 time one workflow's runs waited for a runner over the last N hours; exit 1 over
`--max-p90` (or the p95 limit).

- `--event pull_request --branch=` (empty = every branch) measures PR runs; the run list is paged
  up to `--max-runs`, newest first, and a capped sample says so.
- A job cancelled while still queued is scored as a wait of AT LEAST its
  `completed_at - created_at` (a lower bound), not as 0 and not dropped.
- `--unit run` (earliest picked-up job vs the run attempt's start) or `--unit job` (every job's own
  wait).
- A read that fails on the network (TLS, DNS, a reset, a gateway 5xx) is retried twice, 5 and 15 s
  apart; a 4xx is an answer and is not (v1.118.1, needs the `ghplane` extra, which the action installs).
- Too few waits in `--hours` doubles the window up to `--widen-to-hours` (default 168) and gates
  the widened sample. NO completed run at the cap is `IDLE`, exit 0, only while the filter's
  newest completed run is under `--stale-days` (30) old. A filter that never matched or went
  stale, runs with nothing to measure, a thin sample within the limits and any exception stay
  exit 2; a thin sample over a limit exits 1 (v1.44.0: a quiet Sunday had read red).

## `ci-unlocked-installs`: every install resolves from a lock

A manifest of direct pins is not a lock: every transitive dependency floats to whatever the index
serves at install time, and an install that never reads a lock never asks Renovate (or its
`minimumReleaseAge`) anything. One such install rebuilt a service's venv hours after a transitive
release and broke every route (2026-12-04). The fix is a lock with hashes, installed with
`--require-hashes`; this gate stops the next unlocked install while the existing ones are fixed.

**The engine is OpenSSF Scorecard**, not a new parser: its `pinsDependencies` probe already judges
pip / npm / go / nuget / choco installs in shell, Dockerfile `RUN` and workflow `run:` steps. The
binary is a `release_bin` pin (version + sha256), run as
`scorecard --local . --probes pinsDependencies --format probe` with no token, over a temp copy of
`git ls-files` only (Scorecard walks the filesystem). hadolint DL3013/DL3016 was rejected: it reads
Dockerfiles only and passes `pip install -r requirements.txt`. **The kit adds only what Scorecard
5.7.0 was seen to miss** on planted fixtures:

| kind | fires on | passes |
|---|---|---|
| `pip`, `npm` (Scorecard) | `pip install -r requirements.txt`, `pip install x`, `pip install x==1` (no hash), `pip install .`, `npm install`, `npm install -g x@1` | `pip install --require-hashes -r lock`, a local `.whl`, `npm ci` |
| `uv-pip` | `uv pip install x`, `uv pip sync reqs.txt` (also after uv global options: `uv -q pip install`) | `--require-hashes` |
| `uv-sync` | `uv sync`, `uv --directory x sync` (re-locks a stale `uv.lock` silently) | `--locked`, `--frozen`, `--check`; `UV_LOCKED=1 uv sync`; an earlier `export UV_LOCKED=1` / `ENV` / `$env:` line in the same file; a workflow's TOP-LEVEL `env:` (a job- or step-level one is not honoured) |
| `tool-install` | `uv tool install x`, `pipx install x` | (none: their transitive deps resolve unlocked) |
| `pip`, `npm` (kit) | the same shapes in files Scorecard never reads: `.ps1` / `.psm1`, Makefiles, justfiles, Containerfiles (`pip3.12` too); a quoted-path pip (`"$venv/bin/pip" install`) anywhere | the same |
| `pip`, `npm` (kit, wrapped) | in the files Scorecard DOES read (shell, Dockerfile, YAML): an installer behind a process wrapper -- `timeout 45 pip install x`, `sudo -E pip install -r r.txt`, `env K=V nice -n 5 npm install` (`timeout` / `sudo` / `doas` / `env` / `nice` / `ionice` / `nohup` / `setsid` / `stdbuf` / `time` / `chronic`, stacked or not). Scorecard 5.7.0 judges an installer only as the command word, so a retry clock around a pip line hid it (planted 2026-12-05). Deduped one for one against a Scorecard finding on the same line | `--require-hashes` / a local `.whl` behind the wrapper; `npm ci` |
| `lock-header` | a `requirements.lock` whose header Renovate's pip-compile manager cannot re-run: no `--generate-hashes`, no `--output-file=`, a `-o`, a `--python-platform`, or no `--hash=` lines | `uv pip compile --universal --generate-hashes --python-version=X.Y --output-file=requirements.lock requirements.in` |
| `unparsed` | a Scorecard parse error on a snippet that names an installer: not judged, so not clean. In a `.sh` / `.bash` (or sh / bash shebang) file that `bash -n` also rejects, the finding carries bash's line and error, `NOT VALID SHELL`: the script itself is broken (1.110.0) | a parse error on SQL / python handed to psql or `python -c` (counted on stderr) |

A kit command word inside a quoted string is data (`echo "uv sync failed"`, `msg="..."`, `git commit -m
"..."`, `grep "..."`) unless it sits at a command position of that string, which is then handed to
a shell: `ssh host "cd x && uv sync"`, `bash -c 'uv sync'`, YAML `run: "uv sync"`, `"$(uv sync)"`. A
Dockerfile exec-form `RUN ["uv", "sync"]` is read as its command; a YAML key other than `run:` (a
step `name:`) is data. The command a string belongs to is the first word of its statement: after the
last `&&` `||` `;` `|` or block bracket `{ } ( )`, past a compound keyword (`then`, `do`, `else`,
`if`, ...). So `if ($rc) { throw "uv sync failed" }` and `...; then echo "uv sync failed"` are data
(1.106.0; before, the statement's `if` / `then` was read as the command and the message counted).
`dotnet restore -p:RestoreLockedMode=true` is a locked restore (Scorecard accepts only
`--locked-mode`), so it does not count.

**Ratchet**: one `path|kind` row per file and kind in `ci/unlocked-installs-baseline.txt`, a count.
A new row or a grown count is exit 1, a looser row is exit 1 until re-frozen (`--write`;
`--slack-ok REASON` waives it), and the file's leading `#` block survives a re-freeze, so each
row's `# OWNER path|kind: who -- the plan` stays. `--exempt-prefix tests/fixtures/` drops a fixture
tree that must hold bad shapes. The prefix is a repo-relative DIRECTORY ending `/` (never empty, `.`
or `/`: that would excuse the whole tree, exit 2), and it expires itself: exit 2 once it holds no
tracked file or excuses nothing.

**Exit 2, never clean**: Windows (Scorecard's Windows build drops every workflow finding and
refuses an absolute `--local` path), a Scorecard that failed, printed something other than probe
JSON, or reported an error with no file, and a workflow file holding a remote `uses:` (a step,
name-first or not, or a job-level reusable workflow) that the probe output does not name
(Scorecard did not read it), checked per file. Scorecard runs at most 10 minutes. Freeze a
baseline on Linux or macOS.

**Not covered**: `uv run` (it also re-locks a stale `uv.lock`: set `UV_LOCKED=1` job-wide),
unversioned `uvx tool`, yarn / pnpm / bun, a command assembled in a string variable, curl-pipe-sh,
Windows `.cmd` / `.bat` files, and a venv rebuilt by hand from an unlocked file. Scorecard 5.7.0
also skips any `testdata/` directory and `Dockerfile.exec`, so pip / npm there are judged by
nobody (the kit's uv / pipx rules still read them). Text the kit reads as shell but is not
(a PowerShell here-string, a folded YAML scalar) can fire a false positive: that fails closed,
baseline it with a reason. No lint sees a command nobody committed; that
one belongs to a runtime probe of the live service.

### Which lock: the fix, per shape

| the install | the lock | installed with |
|---|---|---|
| PyPI-only requirements | `requirements.in` -> `uv pip compile --universal --generate-hashes --python-version=X.Y --output-file=requirements.lock requirements.in` (the header Renovate's pip-compile manager re-runs) | `pip install --require-hashes --no-deps -r requirements.lock` |
| **any VCS / git dependency** (`pkg @ git+https://...@tag`) | a **uv project lock**: `pyproject.toml` (the git source in `[tool.uv.sources]`) + `uv.lock`, which pins the source by **commit SHA** and every PyPI package by hash | `uv sync --locked` (or `--frozen` where the lock is known current) |
| a project already on uv | `uv.lock` | `uv sync --locked` / `--frozen`; `UV_LOCKED=1` job-wide for `uv run` |
| a tool binary in an image (`pip install uv==X`) | none needed: copy it from the tool's own image, **pinned by digest** | `COPY --from=ghcr.io/astral-sh/uv:X.Y.Z@sha256:... /uv /uvx /usr/local/bin/` |
| a global npm CLI (`npm install -g x@1`) | a `package.json` + `package-lock.json` of its own (this kit: `ci_kit/npm/<tool>/`) | `npm ci --prefix <copy>`, its `node_modules/.bin` on `PATH` |
| an npm project | `package-lock.json` | `npm ci` |

**Why the VCS row is not `--require-hashes`**: pip and `uv pip` both refuse a hash for a VCS
requirement (a git checkout has no artifact to hash), so a requirements file that names one cannot
be installed `--require-hashes` at all: the whole file falls back to unhashed. A uv project lock is
the shape that pins both halves: the git source to the commit its tag resolved to (a moved tag does
not move the install) and the PyPI tree by hash. Renovate moves both (its `pep621` manager for the
direct pins, `lockFileMaintenance` for the transitive tree).

Reusable: [`unlocked-installs.yml`](../reusable-workflows.md#unlocked-installsyml).

## `ci-dep-census`: who locks a package, across repos

After a bad release of a transitive dependency, the question is cross-repo: which repos LOCK the
package, at which version, which are on the bad one, and which do not lock it at all (those take
the bad release at their next install). Each repo's own CI cannot answer it.

```
ci-dep-census --package opentelemetry-api --bad 1.46.0 --repos-file repos.txt [--json]
```

**The engine is GitHub's dependency graph**: GraphQL `dependencyGraphManifests` gives each manifest
file's dependencies with their requirement (`= 1.45.2` for a `uv.lock` entry, verified live), so no
lock it reads is re-parsed here. Both levels are paged, and a manifest whose dependency list ends
short of its own `dependenciesCount` is `blind`. The REST SBOM holds the same versions with no file
path, so it is not used. The tree and every file read directly are pinned to the default
branch's head commit; the graph takes no ref, so it is checked against that tree both ways (below).
`--ecosystem` is `pypi` (default) or `npm`, the two checked live; `actions` is not one.

**What the graph does not see** is read directly:

- A hashed `requirements*.lock` (the convention `ci-unlocked-installs` recommends). The graph reads
  the `requirements.in` beside it and never the lock, so the lock's `name==version` lines are read
  and tagged `lock-file`. The same blind spot means Dependabot alerts do not see those locks either.
- `pyproject.toml` `[project.optional-dependencies]` and `[dependency-groups]`: the graph reports
  `[project] dependencies` only. A mention there with no lock in the same directory is `floating`.

**Coverage is checked per file, both ways**: every file in the tree that the asked ecosystem's
graph should parse (`pyproject.toml`, `setup.py`, `Pipfile`, `requirements*.txt`, `requirements*.in`,
`uv.lock`, `poetry.lock`, `Pipfile.lock`; for npm `package.json` and its locks) must be among the
graph's manifests, and every such manifest the graph lists must still be in the tree (else the
graph is behind head). A miss either way, a manifest listed as unparseable or too large, or one with
no `dependenciesCount`, makes the repo `blind`: a partial graph never reads as `ok` or `absent`.
The locks it could see are still collected and shown on the blind row, and a bad one leads the next
action.

**A lock excuses only its own input** (same directory): `uv.lock` / `poetry.lock` /
`pdm.lock` -> `pyproject.toml`, `Pipfile.lock` -> `Pipfile`, an npm lock -> `package.json`,
`requirements-X.lock` or a compiled `requirements-X.txt` -> `requirements-X.in`. A range in any
other file (a `requirements.txt` a Dockerfile installs beside a `uv.lock`) is `floating`.

| verdict | means | exit |
|---|---|---|
| `bad` | a lock entry pins a `--bad` version (`v` stripped; for pypi a light PEP 440 fold: `1.46` == `1.46.0`, `1.46.0-RC.1` == `1.46rc1`; for npm `--bad` must be full semver, else exit 2) | 1 |
| `floating` | a manifest names the package and no lock that resolves THAT file pins it (reported beside an `ok` lock elsewhere in the repo too: a second service is a second install) | 1 |
| `ok` | every mention is locked, none at a bad version | 0 |
| `absent` | in none of the manifests read | 0 |
| `blind` | the API refused or answered oddly, the tree listing was truncated, the graph could not read a manifest, skipped one the tree holds, lists one head no longer holds, or served fewer dependencies than it counts | 2 |

Exit 2 wins over 1, and the findings are still printed. One next action is printed (`next_action`
in `--json`): the first bad repo's relock, else the first floating repo's lock, else the first blind
repo's access fix. The repo list is data the caller passes (`--repo OWNER/NAME`, `--repos-file`);
`gh` must be authenticated with read access to every listed repo, so a PR job's token is not
enough for a cross-repo run. CI runs `--selftest` and the in-process tests only.

NOT COVERED:

- A version changed INSIDE a file the graph has not reprocessed yet (minutes, typically right after
  a relock) reads the old version: the graph exposes no commit to compare.
- A `setup.py` whose `install_requires` is computed comes back parseable with 0 dependencies, so it
  reads `absent`.
- A lock format the graph cannot read and this tool does not parse (`pylock.toml`, a lock under
  another name) reads its manifest's range as `floating`: noisy, never quiet. So does an npm
  workspace member's `package.json` under a root lock.
- A uv workspace member's `pyproject.toml` under a root `uv.lock` reads `floating` too, on
  purpose: the lock pins the workspace's own installs, but the member's published range is what a
  consumer (or a CI job that resolves fresh) gets.

## `release_bin`: third-party CLIs pinned by digest

A third-party CLI pinned by **version + sha256 per platform**, fetched once into
`$CI_KIT_CACHE_DIR` (default `~/.cache/ci-kit`, `<name>-<version>-<asset>/`); `$CI_KIT_<NAME>`
(e.g. `CI_KIT_OASDIFF`) points a gate at a binary you already have. jscpd, oasdiff, gitleaks and
Scorecard each state only a `Pin`.

- A 5xx or network error is retried 3x with backoff (a 4xx is not), and each failed attempt also
  tries the REST asset API path: the two GitHub download paths fail apart. The composite action
  passes the job token as `CI_KIT_GITHUB_TOKEN` for that fallback.
- The binary is written to a temp file and `os.replace`d in, so a cache shared by concurrent
  runners is safe.
- Any failure to obtain it is exit 2: a gate whose tool could not be fetched looked at nothing.
- Each version line carries `# renovate: datasource=github-releases depName=...`, which the
  Renovate preset reads. Renovate moves the VERSION, so its PR fails the selftest on the sha256
  until the hashes move in the same PR: a new binary never runs on an unreviewed digest. The heal
  ladder's tier 2 recomputes the table (`ci_kit/pin_rehash.py`,
  [pr-ops/heal-ladder.md](../pr-ops/heal-ladder.md)).

## `git_ssh.sh`: a private git dependency in CI

A PRIVATE GitHub git dependency in a runner install (the review gate, v1.24.0), in three phases =
three steps:

1. **`load`**, the ONLY step holding `CI_KIT_GIT_SSH_KEY` (no PR code runs there), starts an
   `ssh-agent`, adds the key from stdin, and writes GitHub's published host keys to a file of its
   own.
2. **`. git_ssh.sh route`**, in the install step (no key in its env: a build backend could read it
   from the parent shell's `/proc/<pid>/environ` even after `unset`), rewrites only
   `CI_KIT_GIT_SSH_REPOS` (`owner/name`) from https to ssh through env-scoped `GIT_CONFIG_COUNT`
   with `StrictHostKeyChecking=yes`.
3. **`kill`** (`always()`; a zombie counts as dead) stops the agent before the step that runs the
   PR's tests.

The agent starts without the key in its environment, but the key is in its MEMORY while Install
runs: code with root (a hosted runner's passwordless sudo) can dump it, so the key must be
read-only and scoped to one repo. `webfactory/ssh-agent` was not used because its agent lives to
the job's end.

- **Several private repos, one deploy key each (v1.28.0).** A deploy key reads ONE repo and GitHub
  takes the first key an agent offers, so `CI_KIT_GIT_SSH_KEY` may hold N concatenated keys for
  the N repos of `CI_KIT_GIT_SSH_REPOS`, paired by position (a `|` block of N secrets). Each key
  gets its own agent and a host alias `ci-kit.<owner>.<name>` (HostName github.com, HostKeyAlias
  github.com, IdentityAgent = its agent) in a config `load` writes (`ssh-config=`, which `route`
  reads from `CI_KIT_GIT_SSH_CONFIG`), plus `agents=` (JSON repo to socket, for a BuildKit `ssh:`
  id per repo); `pid=` lists every agent and `kill` stops them all. One key with several repos is
  the old shape, unchanged. Any other count, the same key twice, or a route for a repo `load`
  never named is red.
- Repos named with an EMPTY key (a fork or Dependabot PR, an unmapped secret), a key with no repo,
  a malformed repo, or a key `ssh-add` refuses is an `::error::` and exit 1 before the install
  (`tests/test_git_ssh_must_fire.py`).
- **Stalled and failed connections.** The routed `GIT_SSH_COMMAND` ends a stalled connection
  (v1.47.0: `ConnectTimeout=20`, `ServerAliveInterval=15` x 3). Since v1.50.1 it runs through
  `ci_kit/ssh_retry.sh`, which re-runs ONLY a connection that never came up: an ssh exit 255 whose
  stderr holds one of OpenSSH's connect-phase lines, anchored (`ssh: connect to host ... port N:
  ...`, `ssh: Could not resolve hostname`, `Connection timed out during banner exchange`,
  `kex_exchange_identification:`), before any of git's stdin was read. Each retry and give-up is
  also appended to `$GITHUB_STEP_SUMMARY` (uv drops git's stderr when the fetch then succeeds),
  and a signal to the wrapper reaches ssh with its stderr still printed. `CI_KIT_SSH_TRIES`
  (default 3) bounds the attempts and the pause is n x `CI_KIT_SSH_PAUSE` s (default 2), so a host
  that is really down costs a connection up to 66 s, not 20. Auth, host-key and mid-session
  failures, and the remote command's own exit, are returned on the first try
  (`tests/test_ssh_retry_must_fire.py`). Added after a review-gate run went BLIND on one banner
  timeout (2026-11-28).

## `dependency-review.yml` and `scorecard.yml`: GitHub's free supply-chain checks, reusable

Two thin reusables around first-party actions, pinned by SHA
([reusable-workflows.md](../reusable-workflows.md#dependency-reviewyml)):

- **`dependency-review.yml`**: `actions/dependency-review-action` on a pull request. A PR that
  adds or changes a package with a GitHub advisory at or above `fail-on-severity` (default
  `moderate`) is red. It is the gate on the path Renovate does not own: a package added by hand.
  A vulnerability published after the merge is Dependabot alerts' job, held on by
  [`repo-settings.yml`](../repo-settings.md) and read by the preset's `vulnerabilityAlerts` below.
- **`scorecard.yml`**: `ossf/scorecard-action` on the default branch, its SARIF uploaded to code
  scanning under the categories its SARIF names (`supply-chain/online-scm`, `/local`,
  `/branch-protection`). A failing check is an open alert, counted with CodeQL's. Pinned-Dependencies
  results for the kit's own major-tag channel (`ci-kit@v1`, followed on purpose) are dropped
  before the upload, and listed in the job summary.

Both need a public repository (dependency review and code scanning are GHAS features on private ones).

## `renovate/default.json5`: the shared Renovate preset

ONE Renovate policy for every consumer. A public repo's `renovate.json` is one line:

```json
{ "extends": ["github>mjdevaccount/ci-kit//renovate/default.json5"] }
```

It lives in a public repo because Renovate gives a public repo a token scoped to itself, which
cannot read a preset in a private repo. A private repo may extend a private preset that is
itself one line pointing here, never a second copy. It is read from `main`, so a merge here
changes every consumer; ci-kit's CI runs `renovate-config-validator --strict` on it.

- **Window:** all Saturday plus Sunday until 18:00 ET; a 3-day release age.
- **First-party kits** (`mjdevaccount`) are exempt from both, but since v1.35.0 land in ONE daily
  window, 04:00-07:59 ET, so a day's releases make one PR per kit per repo.
- **Lock-file maintenance** once a week, Saturday 00:00-05:59 ET; its branch is untouched outside it.
- **Auto-merge:** non-major updates, CI-action majors and compose minors auto-merge once EVERY
  check is green (`platformAutomerge` off, so Renovate merges only after every check run, required
  or not). Other majors wait for review; stateful images are held; security updates go at any time.
- **CI-only tooling** (third-party `uses:` pins and `# renovate:` pins in workflows and `ci_kit/`,
  majors included) skips the age wait and the weekend for the daily window (ci-kit#139 -> #144;
  `tests/test_renovate_ci_tooling.py`). Never a workflow's docker `services:` image.
- **Serial-queue repos** (one `matchRepositories` rule): Renovate neither merges
  (`automergeType: pr-comment`) nor rebases on behind (`rebaseWhen: conflicted`); the PR queue
  alone makes a PR current and lands it ([pr-ops/autoupdate.md](../pr-ops/autoupdate.md)).
- **`customManagers`** bump first-party kit pins outside `uses:` (the shapes `ci-pin-drift` reads)
  and `# renovate: datasource=... depName=...` annotated pins
  (`tests/test_renovate_annotation_must_fire.py`).
- **groundwork package pins** (1.107.0): each groundwork package is released by its own tag,
  `<package>-vX.Y.Z`, so a git-URL pin (`groundwork@host-kit-v0.2.0`) and a `host-kit.toml` `pin`
  are read per package and filtered to that package's tags. Both host-kit spots share the depName
  `groundwork/host-kit` and a group of their own (out of the `groundwork` group, which it would hold),
  so they move in ONE PR; it stays red on `host-kit vendor --check` until a
  session re-renders the copies (`tests/test_renovate_groundwork_tags_must_fire.py`).
