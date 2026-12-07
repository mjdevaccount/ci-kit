# The GitHub plane (`ci_kit.ghplane`, v1.114.0; merge queue, branches, archive refs v1.115.0)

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
| `merge_queue` | WHO lands a repo (repo variable MERGE_QUEUE: ci-kit's queue or Mergify); `cutover`/`rollback`/`status` CLI with an append-only record; `unserved`: a ready PR green past UNSERVED_MIN that Mergify does not land | `python -m ci_kit.ghplane.merge_queue cutover --repo OWNER/NAME [--apply]`; env `MERGE_QUEUE_RECORD` (the record), `PR_AUTOLAND_QUEUES` (the owners map a PR hook reads) |
| `mergify_shape` | is a tree SHAPED for the MERGE_QUEUE=mergify switch: seven rules over .mergify.yml (and the base it `extends:`), ci.yml, pr-autoupdate, merge-train, review-gate | `python -m ci_kit.ghplane.mergify_shape shape --root . [--base PATH]` |
| `branch_landed` | is a pushed, never-PR'd branch's content already on the default branch (landed share per commit; unknown is never PRUNABLE) | `assess(owner, name, default, tip, gh, gql)` |
| `branch_acks` | a reviewer's 'superseded' verdict on such a branch, pinned to its tip; an invalid file acks nothing | the caller's ack file: `load(path)`, CLI `python -m ci_kit.ghplane.branch_acks ACKS.json` |
| `archived_refs` | a live repo whose workflows or dependency config name a repo its owner archived | `pattern(archived_slugs)` from the caller's registry, then `check(slug, payload, now, pat)` per repo |
| `public_leak_tree` | the consumer-words tree read at a public head: one key per (path, finding) and per email address | `read(cmd, mirror, head, deny, left)` |
| `gh_net` | `gh` over a network that blinks: the ONE retried read (`read`, `whoami`, `ride`), bounded per run, and the ONE namer of why `gh` failed (`classify`, `why`); needs `tenacity` (the `ghplane` extra) | `read(call, argv)` where `call(argv) -> (rc, out[, err])` is the caller's own gh runner; `reset(budget_s=...)` starts a run |
| `registry` | the CLI form of a caller's repo list: one repo a line, `#` comments, `-` = stdin; a bad line, a duplicate or an empty list is a `RegistryError` (exit 2), never a shorter list | `read(path, owner=None)` (a bare NAME needs `owner`), `one_owner(slugs)` |
| `renovate_liveness` | the Renovate App gone quiet: SILENT (updates waiting, no PR in SILENT_D days), STUCK (a branch pending STUCK_D days), unwired/uncovered repos, config errors | `gather(now, run, root, slug_of, archived, *, active, optouts, owner, install_url)` |
| `pr_token_records` | the pr-token records every token job prints, read back per repo: which token acted (App or PAT), why, and every caller job on the path that does not pass the App key (`app-private-key` or its deprecated alias) | `gather(run, slugs, state, now, ..., *, owner)` with the caller's carried state |
| `pr_token_gate` | READY / NOT READY for one repo's switch to `mode=app`: every token job in the window minted the App token, every caller passes the key | `python -m ci_kit.ghplane.pr_token_gate --gate OWNER/NAME --repos-file FILE [--owner O]`; in-process `gate_main(argv, registry=...)` |
| `review_gate_auth` | which credential the review gate spends per repo (repo variable REVIEW_GATE_AUTH: subscription / api / auto), and Renovate gate runs by skip tier | `python -m ci_kit.ghplane.review_gate_auth status\|set MODE\|bumps --repos-file FILE [--owner O]`; `bump_rows(slugs, now, owner)` for a caller's audit |
| `required_checks` | required status checks nothing produces (orphan, not-on-pr, path-filtered, silent), skip-green (skip-on-failure, merged-skipped), queue drift, admin bypass / direct push / env-any-branch, strict with no updater, a gate nothing requires | `python -m ci_kit.ghplane.required_checks --repos-file FILE [--owner O] [--status-file PATH] [--json]`; `run(now, slugs)` |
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
