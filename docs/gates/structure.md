# Structural pass/fail gates

These gates have no baseline: a finding is a finding. Each is a `site_lint.check` CLI or its own
small CLI, with the same 0/1/2 contract and a `--selftest`.

| command | module | refuses |
|---|---|---|
| `ci-blind-parse` | `ci_kit/blind_parse.py` | a parse-failure handler that answers with a clean file's value |
| `ci-quarantine` | `ci_kit/quarantine.py` | a quarantined test with no reason, issue, or unexpired date |
| `ci-gate-lint` | `ci_kit/ci_gate.py` | a workflow whose skippable jobs do not funnel into one always-running aggregate; a reusable caller whose `permissions:` lack a read it needs |
| `ci-setup-uv` | `ci_kit/setup_uv.py` | a setup-uv step that resolves `latest`, has no Renovate annotation, uses the mirror, or disagrees with another step's uv |
| `ci-selftests-run` | `ci_kit/selftests_run.py` | a script that declares a selftest no workflow step runs, a step passing the flag to a script that never branches on it, a stale waiver |
| `ci-api-diff` | `ci_kit/api_diff.py` | a breaking change to a committed OpenAPI contract (oasdiff) |
| `ci-mcp-contract` | `ci_kit/mcp_contract.py` | an MCP server whose `tools/list` differs from its committed snapshot, or a tool with no description or annotations (pinned Inspector CLI) |
| `ci-image-pr-filter` | `ci_kit/image_pr_filter.py` | a Dockerfile COPY that the PR build's paths-filter does not list |
| `ci-migration-open-prs` | `ci_kit/migration_open_prs.py` | a migration number already taken on the base or by an older open PR |
| `ci-stage-imports` | `ci_kit/stage_imports.py` | an import a stage's entrypoints can reach that the stage does not install |
| `ci-claude-permissions` | `ci_kit/claude_permissions.py` | a Claude Code deny list that swallows a routine command or misses a destructive one |

## `ci-blind-parse`

The other half of `ci_kit/astread.py` (v1.49.0). Every `except SyntaxError` handler (a tuple
holding it, or its subclasses `IndentationError` / `TabError`) must END in a raise, `sys.exit`, or
a call known never to return (`astread.blind`, plus `--noreturn NAME`). `continue`, `break`,
`pass` and any `return` answer a parse failure with a clean file's value. Structural, on an AST: a
MENTION is not a handler. Waiver `# blind-ok: <why>` (a bare one is a finding). Fewer than
`--min-handlers` handlers is exit 2: the rule cannot fire. ci-kit's own CI runs it on `ci_kit/`.

## `ci-quarantine`

Every `@pytest.mark.quarantine` (`--mark`) carries literal `reason=`, `issue=` (`#N`, `prefix#N`,
`owner/repo#N`, or an issues URL) and `until=YYYY-MM-DD`, not past and at most `--max-days` (60)
out (v1.49.0). `**kwargs`, positional or non-literal arguments are findings. "Today" is `--tz`
(default UTC; an unknown zone is exit 2, never a guessed date) or `--today`. `--summary PATH`
appends the mark table (a nightly's step summary).

Quarantine lets a known-bad test leave the gating run while a non-gating job keeps reporting it;
this gate keeps quarantine from being a quiet delete. An expired mark fails the PR that happens to
run after it, on purpose: extend it or fix the test, with the issue in hand.

## `ci-gate-lint`

**The `workflow` extra** (PyYAML), v1.13.0. **A job that can SKIP must funnel into one
always-running aggregate.** GitHub counts a skipped job as a passing required check and lets
auto-merge through: a consumer PR (2026-11-06) merged with four required jobs skipped after its
paths-filter `detect` job died on runner DNS. The fix is one `if: always()` job running
[re-actors/alls-green](https://github.com/re-actors/alls-green) over `${{ toJSON(needs) }}`,
needing every job, as the ONLY required check. This gate keeps that shape from rotting. It flags:

- a job with `needs:` and no aggregate, or more than one aggregate;
- an aggregate that is not `always()`, or judges something other than `toJSON(needs)`;
- a job outside the aggregate's `needs` (the aggregate does not judge it: protection must name
  it, or it joins `needs`);
- an aggregate on a self-hosted or expression runner with no `setup-python` before it
  (alls-green runs `python -m`; a python3-only image exits 127);
- an `allowed-skips` entry (a JSON list or comma-separated, as alls-green reads it) that is an
  upstream (`detect`), has no `if:`, or names no job.

**Callers (v1.63.0, `caller-perms`).** A called workflow can only narrow its caller's
GITHUB_TOKEN, and one that asks for more than its caller grants does not start. A job calling a
ci-kit reusable must be granted what that reusable declares (`CALLER_READS`, e.g. `pr-autoupdate.yml`:
contents, pull-requests, checks, statuses and actions read; `version-tag.yml`: contents and actions
write) by its own `permissions:` block, else the workflow's. A missing or narrower grant, or no
block at all (the repository default decides), is a finding. The table is each reusable's own
blocks (`required_by`), pinned equal by a test, so a permission added to a reusable fails CI
until the table names it. Every consumer copied a caller block with no
`actions: read`, so the heal's `actions/runs/{id}/jobs` read was refused and a pass ended exit 2
(2026-11-28). `--callers` runs this rule only, over every TRACKED workflow (`git ls-files`; none
tracked is exit 2); the default mode applies it to each `--workflow` file as well. ci-kit's own CI
runs `--callers`; a consumer that wants the check before merge adds the same step.

**Callers (v1.99.0, `caller-event`).** A job calling a ci-kit reusable from a workflow wired to an
event that reusable cannot start under (`CALLER_BLOCKED_EVENTS`) is a finding: `pr-autoupdate.yml` under
`pull_request_target`, which GitHub's default Actions policy blocks on a public repository since
2026-12-02. Every arm then ends `startup_failure` with no job -- no pass, no pr-token record, and no
red check on any PR. ci-kit's own caller moved to the `pull_request` kick in v1.92.1; three public
consumers' copies did not, and only an outside audit saw it. The kick is the one shape, public or private.

`--workflow` is repeatable (default `.github/workflows/ci.yml`); a missing, unparseable or jobless
workflow is exit 2. Branch protection naming the aggregate lives outside the checkout; an audit
that reads the repository settings has to check that half.

## `ci-api-diff`

A committed OpenAPI contract may **grow, never break**. [oasdiff](https://github.com/oasdiff/oasdiff)
1.35.0 (a pinned release binary, like jscpd) classifies the spec at
`git merge-base <--base-ref> HEAD` against the working-tree file (`--path`, default
`docs/api/openapi.json`) as ERR / WARN / INFO. Any ERR (a route removed, a response field
dropped, a request parameter made required) is **exit 1**.

- The verdict is parsed from `oasdiff changelog --format json`, never its exit code.
- No merge base, an unparseable spec or no binary is **exit 2**; a spec NEW at the merge base
  cannot break (0, and it says so).
- A deliberate break is a line in oasdiff's own `--err-ignore FILE`, committed in the breaking PR.
  There is no skip flag.
- `--base A --revision B` compares two files.
- Library: `changes()` (classified) and `structural()` (what moved, by operation and component,
  including description-only edits the changelog does not classify).

## `ci-mcp-contract`

An MCP server's `tools/list` is a **contract**: every client config, agent definition and hook that
names a tool is written against it, and a rename silently disarms whatever named the old tool. The
gate starts the server, asks for its tools through the
[MCP Inspector CLI](https://github.com/modelcontextprotocol/inspector) (`--cli --method
tools/list`; stdio, HTTP or SSE, every page), and holds the answer to a snapshot committed next to
the code.

- `--check SNAPSHOT -- <server command | URL>`: any difference in the served tools (name,
  description, input/output schema, annotations, `_meta`) is **exit 1**, reported as the names
  added and removed (a rename is one of each) above a unified diff. Only the snapshot's `tools` is
  compared, sorted by name: serving order, the server's version and the negotiated protocol are
  not the contract, so an SDK bump alone stays green.
- `--write SNAPSHOT -- ...` regenerates it; an intended change commits the new snapshot in the same
  PR, where a reviewer reads the contract move as a diff.
- Every tool needs a non-empty description and MCP annotations: `readOnlyHint` always,
  `destructiveHint` on every tool that is not read-only. A tool served twice, or none at all, is a
  finding.
- `--forbid-file F`: one Python regex per line that no tool name may match, read in snake_case
  (`placeOrder` is `place_order`), for a server that must never expose a class of verb.
- `--env NAME[=VALUE]`: the Inspector starts a stdio server with a minimal environment (PATH, HOME
  and a few more), not the caller's, so each variable the server needs is passed explicitly; `NAME`
  alone inherits this process's value, `$VAR` in a VALUE is expanded (unset: exit 2; `$$` is a literal `$`). `--cwd`, `--timeout S`
  (default 120, cold imports count). `--served FILE` reads a saved list instead of starting a
  server.
- **The Inspector is pinned by lockfile**: `ci_kit/npm/mcp-inspector/package-lock.json` holds it
  and every transitive package by integrity hash; `npm ci --ignore-scripts` installs that tree once
  into `$CI_KIT_CACHE_DIR` (default `~/.cache/ci-kit`). It needs Node.js on PATH (`engines`:
  `^22.23.4 || ^24.22.1 || >=26.12.1`). `$CI_KIT_MCP_INSPECTOR` names a launcher to use instead.
- **The Inspector must be transparent**: measured on 2.17.0, it returns every field the MCP spec
  defines for a tool unchanged and drops only keys the spec does not define. The selftest serves a
  tool carrying every spec field through the real Inspector and requires it back byte-equal, so a
  version bump that starts rewriting tools is red in the kit's CI before any caller's snapshot is.
- Exit 2: no server, the server never answered (its stderr tail is printed), Node.js or the
  Inspector unavailable, a missing or non-JSON snapshot, an empty or broken forbid file. The
  selftest without Node.js is 2 as well: half a proof is not a pass.
- Not checked (the Inspector's client reads past it): a non-JSON line a stdio server prints on
  stdout. A server that prints a banner there still lists its tools here.

## `ci-image-pr-filter`

**The `workflow` extra**, with `ci_kit/dockerfile.py` (v1.50.0). Every tracked FILE the
`--dockerfile` COPYs or ADDs by name is listed in the `--workflow`'s dorny/paths-filter `--filter`
key, so a PR renaming it cannot get a green "nothing to build". The filter is compared exactly (a
list of paths, not globs: a glob matcher here would be a second picomatch that accepts more than
the real one). A COPY of a path the repo does not hold is a finding; no filter key or no COPY is
exit 2.

## `ci-migration-open-prs`

A numbered migration (`--dir`, `--pattern` with one group) this branch ADDS may not reuse a number
on `--base`, or one an OLDER open, non-draft PR adds (v1.50.0; stdlib HTTP). Each PR's CI compares
against the base only, so two open PRs can both add `387_*.sql` and both go green; merged, a
migrator that skips any file at or below its max version never runs the second one. No error,
no row. A newer PR holding the same number is that PR's finding: whoever opened second renumbers.

- ONE GraphQL call over every open PR (`--repo`, else `$GITHUB_REPOSITORY`; token `GH_TOKEN` /
  `GITHUB_TOKEN` / `gh auth token`). `--prs-json` replays a saved list.
- No token or unreachable is exit 2; so is a pattern that matches nothing on the base or the
  branch (a repo with no migrations yet included: a mistyped `--dir` must not pass).

## `ci-stage-imports`

Every import an image stage's containers can REACH must resolve in that stage's install (v1.73.0).
Moving a package into a dependency group only one stage syncs breaks a FUNCTION-SCOPE import of
it in code another stage runs, and only when that code fires: boot smoke tests stay green. The
walk (`ci_kit/import_closure.py`, stdlib only) follows every `import` / `from ... import` /
literal `import_module(...)` from each `--entry STAGE=MODULE` through every `--first-party`
module it reaches, and reports the chain that reaches each finding.

- Not a requirement, each counted: `if TYPE_CHECKING:`; a `try:` whose handler catches
  `ImportError` without re-raising (`guarded`); a non-root module's `__main__` block.
- A COMPUTED `import_module(var)` widens the walk to the importer's whole package; a string
  constant naming a first-party module (`pkg.x.y:Cls`) is an edge (a registry loads it later).
  `--dynamic GLOB` roots files no AST can find; `--entry-points` roots `[project.entry-points]`;
  `--script-dir DIR` follows bare-name sibling imports a script's own `sys.path[0]` makes work.
- LOCK mode (default, every PR, the `lock` extra): each reached import's providing dist, read
  from the RUNNING venv's metadata, must be in the stage's closure from `ci_kit.lock_closure`
  (the reader `ci-dep-closure` shares, same `--python` / `--arch` / `--glibc` target). Files
  come from `git ls-files`.
- `--installed --stage S` (a RUN in each final image stage): `importlib.util.find_spec` inside
  the built venv. Stdlib only, so it runs with the kit on `PYTHONPATH` beside a `--no-dev` venv;
  files come from the filesystem (an image has no `.git`); the root is the cwd where there is no
  `.git` or no git binary (v1.73.1; `--root` / `$CI_KIT_ROOT` override).
- `--acknowledged FILE`: `STAGE|* MODULE PACKAGE  # reason`, the reason required. Shrink-only:
  in lock mode an entry no finding uses is STALE, exit 1 (a `*` row only once every stage ran).
- Exit 2: no `--first-party` or `--entry`, an entrypoint module that does not exist, an
  unreadable or unparseable input, a reason-less acknowledgement, an unknown `--stage`, lock
  mode without `--python`.

## `ci-claude-permissions`

Moved from a consumer (v1.76.0). Emulates Claude Code's documented permission matcher over a
`.claude/settings.json` `permissions.deny` list (`--settings`): `Bash(prefix:*)` is a raw prefix,
otherwise `*` matches any run of characters (spaces included), and a non-`Bash(...)` rule matches no
shell command. Two command lists the repo keeps (`--routine FILE`, `--destructive FILE`, one command
per line, `#` comments) are the contract: no deny rule may match a routine command, and every
destructive command must meet one. The real matcher is not installable in CI, so this is an
emulation; `prefix:*` is read with no word boundary, which errs toward the routine side (a
destructive entry must not rely on it). Exit 2 when the settings file or either list is missing,
not JSON, or empty.

```
ci-claude-permissions --routine ci/permissions_routine.txt --destructive ci/permissions_destructive.txt
```

## `ci-setup-uv`

With no `version:` input `astral-sh/setup-uv` resolves `latest` by fetching a versions manifest
on every job, before it consults the runner's tool cache, so a slow network hop fails a job that
had nothing to do with uv. An exact `X.Y.Z` skips the manifest and a tool-cache hit skips the
download. The rule set, per setup-uv step in every tracked `.github/**.yml|yaml` and a root
`action.yml`:

- `unpinned`: no exact `version:` (`latest`, a range and an expression are all refused)
- `unannotated`: the pin lacks `# renovate: datasource=github-releases depName=astral-sh/uv`
  directly above it, so the shared preset's annotation manager cannot bump it
- `mirror`: `download-from-astral-mirror` is not `false`
- `split`: two steps pin different versions (Renovate moves one depName in one PR)

Exit 2 when git cannot list the tree, a file is not YAML, or no setup-uv or setup-tools step exists at all (a
repo that runs this gate has one, so zero means it looked in the wrong place).

```
ci-setup-uv            # from the repo root, or --root DIR
```

## `ci-selftests-run`

A script that declares a selftest and is never run by CI is a guard nothing invokes, and a
passing check and an unrun one look the same from outside. Over every tracked `.py` and `.ps1`
(`git ls-files`, never a walk):

- **declared**: python, a module-level `def selftest(` (a declaration, never prose); PowerShell,
  the script's own param block has a `[switch] $SelfTest`, answered by PowerShell's parser.
- **run**: some workflow line EXECUTES the file (by basename) with its flag. Executed means a
  `run:` value (block scalars included, shell comments not) or a kit action step's `tool:` +
  `args:`; a step `name:` quoting the command is never read as running it. Case follows the
  language: python's `"--selftest" in argv` is case-sensitive, PowerShell's binding is not.
- **reached**: the flag reaches the selftest. A step passing `--selftest` to a module that never
  branches on it runs the normal mode and passes forever.
- A callee whose selftest is called from a run caller's `selftest()` is covered (closed forward
  from what CI runs directly; a waiver never propagates).
- `--waivers FILE`: JSON `{"script.py": "why CI cannot run it"}`. A waiver for a file that is
  gone, or that CI now runs, is a finding.
- The gate itself must run in MAIN mode somewhere (`ci-selftests-run` / `ci_kit.selftests_run`,
  or `--gate-name` for a consumer wrapper).

Kit action steps are read from parsed YAML (the `workflow` extra): a step counts only when its
`uses:` is `./` or `<owner>/ci-kit@<ref>`, so another action's `tool:`/`args:` runs nothing. With
no `--workflow`, every tracked workflow counts as coverage, dispatch- and schedule-only ones too;
pass `--workflow` for the merge-gating workflow(s) when that matters.

The main-mode check reads the gate as the COMMAND: first word, or after `python[3] [-flags] -m`,
`uv run`, `uvx --from <unquoted spec>`, optionally path-prefixed. An env prefix (`VAR=1 ...`),
`cd x && ...`, `timeout N ...` or a quoted `--from` spec is not read and reports a missing
main-mode run (a false red, never a false pass): write the step plainly.

Exit 2 when PyYAML is missing (install `ci-kit[workflow]`), git cannot list the tree, no workflow exists, the waiver file is malformed,
PowerShell is missing while `.ps1` files are tracked, or a tracked language declares no selftest
at all (a blind run in that language, not a clean one).

```
ci-selftests-run --waivers ci/selftest-waivers.json      # from the repo root, or --root DIR
```
