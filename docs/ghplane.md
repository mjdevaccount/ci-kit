# The GitHub plane (`ci_kit.ghplane`, v1.114.0)

Detectors for one owner's fleet of repositories, read through `gh`. Each module is a PURE
classifier plus a thin `gather` that takes the caller's I/O, so every rule is reachable by its
selftest with no network. The caller (a scheduled audit) owns delivery: it puts the rows in its
report, pages, and writes the status file an outside watcher reads for staleness.

```toml
[project]
dependencies = ["ci-kit[ghplane] @ git+https://github.com/mjdevaccount/ci-kit@v1.114.0"]
```

| module | what it reports | business values the caller passes |
|---|---|---|
| `secret_wiring` | a reusable workflow's secret the caller never passes; a secret read no repo or environment holds; UNCHECKED when a tree or list is unreadable | `gather(run, slugs, owners=None)` -- the owners whose reusable workflows are followed (default: the slugs' owners) |
| `security_alerts` | open secret-scanning and Dependabot alerts per repo, plus an optional leak-scan callback | `gather(now, run, leak_scan=None, *, owner)`; CLI `python -m ci_kit.ghplane.security_alerts OWNER` |
| `hosted_minutes` | hosted-runner minutes per repo per UTC day against budgets; a runner switch naming a pool no render serves (STRANDED) | a `Config`: owner, pools repo, render dir, external pools, budgets, queued ceiling, spend budget. `Config.from_dict` refuses an unknown key |
| `hosted_spend` | the dollar line: page when a UTC day's private GROSS spend passes a budget | `run(rows, state_path, pager, budget_usd=..., hint=...)`; the pager is `pager(title, body) -> (ok, err)` |
| `ci_minutes` | `ci-gh-minutes`: billed minutes per workflow and per JOB from job timings | `--repo OWNER/NAME` (repeatable), `--since/--until/--days` |
| `queue_orphans` | a queued run whose Mergify merge-queue draft branch is gone (cancelled with `act`) | `sweep(slug, read, write, act)` |
| `gh_net` | `gh` over a network that blinks: the ONE retried read (`read`, `whoami`, `ride`), bounded per run, and the ONE namer of why `gh` failed (`classify`, `why`); needs `tenacity` (the `ghplane` extra) | `read(call, argv)` where `call(argv) -> (rc, out[, err])` is the caller's own gh runner; `reset(budget_s=...)` starts a run |
| `ci_kit.merge_train.watch` | the merge train's outside watcher: stuck rider, unfinalized train, unlanded constituent, stray rider | the caller does the I/O and passes the PR lists |

## The contract

- **Unknown is never clean.** A read that failed is a row (UNCHECKED / `why-unread`), never an
  empty list. A blinked read must not cancel a live batch (`queue_orphans` treats only a 404 as
  gone).
- **Exit**, for the CLIs: 0 clean / 1 findings / 2 did not finish looking.
- **Owner-neutral.** No module names an owner, a repo or a host; the values live in the caller's
  config. `hosted_minutes.Config` is the one config schema; the others take parameters.
- `secret_wiring` imports PyYAML lazily (the `ghplane` extra), so a missing PyYAML blinds its rows
  only.

Every selftest runs under pytest (`tests/test_ghplane_must_fire.py`).
