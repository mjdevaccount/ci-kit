"""The GitHub plane: detectors for one owner's fleet of repositories, read through `gh`.

Each module is a PURE classifier plus a thin `gather` that takes the caller's I/O (`run(argv) ->
(rc, out)`, a retried `gh` read), so the selftests reach every rule with no network:

  * `secret_wiring`   -- a reusable workflow's secret the caller never passes, a secret read that
                         no repo/environment holds; UNCHECKED when a tree or list is unreadable.
  * `security_alerts` -- open secret-scanning and Dependabot alerts per repo, plus an optional
                         leak-scan callback; an unreadable alert list is UNCHECKED, never clean.
  * `hosted_minutes`  -- hosted-runner minutes per repo per UTC day against budgets, and a runner
                         switch that names a pool no render serves (STRANDED). Business values
                         (owner, budgets, pool files) are a `Config` the caller supplies.
  * `hosted_spend`    -- the dollar line: page when a UTC day's private gross spend passes a budget.
  * `ci_minutes`      -- `ci-gh-minutes`: the per-JOB billed-minute decomposition for a manual dig.
  * `queue_orphans`   -- cancel a queued run whose Mergify merge-queue draft branch is gone.
  * `merge_queue`     -- WHO lands a repo (MERGE_QUEUE: ci-kit's queue or Mergify): the switch's
                         cutover/rollback CLI, and `unserved` (a green PR Mergify does not land).
  * `mergify_shape`   -- is a tree SHAPED for that switch (both halves, read from its files).
  * `branch_landed`   -- is a pushed, never-PR'd branch's content already on the default branch.
  * `branch_acks`     -- a reviewer's 'superseded' verdict on such a branch, pinned to its tip.
  * `archived_refs`   -- a live repo still naming a repo its owner archived (pattern from the caller).
  * `public_leak_tree` -- the consumer-words TREE read at a public head: per-path and per-address keys.

The merge train's outside watcher is `ci_kit.merge_train.watch` (same contract).

ROWS: every detector returns plain dicts (`repo`, `workflow`, `kinds`, ...) for the caller's
report; the caller owns delivery (pager, status file) and the staleness watch on it. EXIT, for the
CLIs: 0 clean / 1 findings / 2 did not finish looking. `secret_wiring` needs the `ghplane` extra
(pyyaml) only to read workflow YAML, imported lazily so a missing PyYAML blinds those rows only.
"""
