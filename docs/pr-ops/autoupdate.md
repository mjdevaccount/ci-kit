# The armed-PR updater (`ci-pr-autoupdate`)

`ci_kit/pr_autoupdate.py`, run by the reusable `pr-autoupdate.yml`
([inputs](../reusable-workflows.md#pr-autoupdateyml)). It merges main into every open PR with
auto-merge **armed**, so "require branches up to date" is affordable; a conflict gets one label
and one page, never more. Output `relock` (lockfile-only conflicts, for a caller relock job) and
`heal` (the rows for the caller's `pr-heal.yml` matrix, [heal-ladder.md](heal-ladder.md)).

```yaml
# on push to main
jobs:
  update:
    uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1
    # the PR list (with check results) is read with GITHUB_TOKEN via one narrow GraphQL query
    # (ci_kit/pr_list.py): a fine-grained PAT cannot read check runs. actions: read is the heal's
    # read of a red check's run jobs (actions/runs/{id}/jobs, v1.63.0); `ci-gate-lint --callers` reads it
    permissions: { contents: read, pull-requests: read, checks: read, statuses: read, actions: read }
    secrets:
      token: ${{ secrets.YOUR_PR_UPDATE_TOKEN }}   # fine-grained PAT; GITHUB_TOKEN fires no CI
      ntfy-url: ${{ secrets.YOUR_NTFY_URL }}       # optional
```

The secret **names are yours**: the workflow declares `token` and `ntfy-url` and you map onto
them; `--label` renames the conflict label. The full caller template (triggers, concurrency, the
job's `if:`) is the header of `.github/workflows/pr-autoupdate.yml`. That `if:` decides the
event-only skips in the update job itself, with **no separate gate job**: on a single-use pool a
gate costs a whole runner, as much as the pass it debounces (measured on a consumer, one day: 289
gates, 142 said go). List `synchronize` beside `auto_merge_enabled` in the caller's
`pull_request` types, or a new head on an armed PR starts no pass. Those events run the caller's
`kick` job only (GITHUB_TOKEN, `actions: write`, no secret), which dispatches the caller on the
default branch (v1.92.1): `pull_request_target` is BLOCKED by GitHub's default Actions policy on a
public repository since 2026-12-02 (every arm ended `startup_failure`).

The job runs on the caller's SECURE pool (`secure-runner`, else the `CI_SECURE_RUNNER` switch for
the fixed labels `[self-hosted, home-secure]`, a pool with no docker socket), reading the token
from its `ci-secure` environment; hosted otherwise ([push-token.md](push-token.md#pools)).

## The serial queue

`--max-in-flight N` makes it a **serial queue** (`ci_kit/pr_queue.py`): at most N armed PRs tested
against current main at once, lowest PR number first, skipping a PR whose own checks are red or
still running. Under strict protection only one PR merges per main sha, so updating all of them
threw away 70% of PR CI runs (measured on a consumer repo, 2026-10-24). A PR skipped for a running
review hands its slot to the next in line, and a `conflict` label comes off any PR GitHub reports
mergeable again (v1.26.1).

### The copy of protection (queue drift)

`required-checks` is a hand copy of branch protection's required contexts, and the queue ignores a
check it does not list. On 2026-11-30 three consumers' copies had drifted the same way: a gate was
added to protection by an admin op, which has no PR to edit the copy in. Since v1.82.0 every pass
with a non-empty `required-checks` reads the base branch's protection summary
(`repos/{repo}/branches/{branch}`, `contents: read`, plus `rules/branches/{branch}` for ruleset
checks) and compares (`ci_kit/queue_drift.py`). `queue/position` is dropped from both sides.
In step = one summary line. Drift = `::error::` naming what is missing and what is extra, and the
pass ends red after the update has run. Unreadable = `::warning::` UNCHECKED, never clean and
never red.

**`required-checks: auto` (v1.113.0): no copy at all.** On 2026-12-04 one rollout added a required
context to protection in eight repos and edited none of their callers; every queue went red on drift
and armed PRs sat BEHIND for a day. With `auto` the list is read from the default branch's
protection on every run, through the same two reads (`queue_drift.resolve`), so a newly required
check is in the queue's list on the next pass and there is nothing to drift. The summary prints the
list it read. Unreadable is NOT a warning here: with no list the queue cannot judge a PR, so the pass
updates nothing and exits 2 (`DID NOT FINISH`), never a silent fall back to `''`. A protection that
requires no checks reads as `''` (every check) with a `::warning::`. An explicit list works exactly
as before. `merge-train.yml` takes `auto` too and reads its `base` branch.

### The PR list (`ci_kit/pr_list.py`)

The updater's open-PR list is ONE narrow GraphQL query (check-run name/status/conclusion, status
context/state, nothing more), returned in `gh pr list --json` shape. `gh pr list --json
statusCheckRollup` also selects each check's workflow run, which a token without `actions: read`
is refused (v1.7.0 still was, live 2026-10-24).

`settle()` (v1.43.0): an ARMED same-repo PR whose `mergeStateStatus` reads UNKNOWN (GitHub
computes it lazily; the updater fires right after a base push) is re-read up to
`CI_KIT_UNKNOWN_TRIES` (2) times `CI_KIT_UNKNOWN_WAIT_S` (5s) apart before `pr_queue` plans it as
behind. A non-strict base never reports BEHIND (seen live: behind_by=2, green, CLEAN), so planning
UNKNOWN as behind merged main into PRs that could land. Still UNKNOWN after that = planned as
before and named in the summary; a failed re-read keeps the last good rows, named; a garbage knob
falls back to its default.

## Renovate arming

With a queue, every pass first ARMS each Renovate PR whose own body says `**Automerge**: Enabled.`
(`ci_kit/pr_renovate.py`, v1.32.0): the GraphQL arm, never `gh pr merge --auto`. `autoland-off`,
a hand disarm, and Automerge Disabled (the database group, majors, `fails-green`) stay out; a
conflicting one gets its Renovate rebase box ticked; a refused arm or tick is a red run.

**An idle queue LANDS a CLEAN one** (v1.61.0, `pr_renovate.land_idle`). GitHub refuses to arm a PR
that is already CLEAN, and Renovate never merges in a queue repo (`pr-comment`), so a CLEAN
Enabled PR used to wait for a push to main that a quiet repo never gets (infra-repo#977/#978,
2026-11-28, `queue: 0/1 in flight, 0 to attempt` on every pass until a hand merge). Now, with
nothing in flight, nothing to attempt but DIRTY PRs, no armed held PR that is still waiting its turn
(not failing) and no train open, the pass MERGES the lowest-numbered one: squash, `expectedHeadOid` =
the head it read, only when GitHub says CLEAN (every check green, required or not), every check on
the head PASSED here too (a non-empty rollup, none cancelled or pending, every `--required-checks`
name present), and no workflow run on that head is still going. A head BEHIND its base is updated
(PUT update-branch) instead of merged: a non-strict base never reports BEHIND, so CLEAN there is no
proof the head was tested on today's main; while its fresh REQUIRED checks run it reads BLOCKED, so the
next pass usually ARMS it and GitHub merges it on the required checks (the queue's standard). One per pass. A PR held only by
`renovate/stability-days` reads **HELD BY POLICY** (the minimumReleaseAge gate, not stuck) and is
never armed or landed until it passes. A refused merge is a red run; a moved head or base, or a PR
someone merged first, is a race, decided next pass.

## Smart auto-merge

`--rerun-limit` (v1.27.0, default 2, 0 = off). An armed PR red at its head is classified by its
JOBS (`ci_kit/redclass.py`):

- **MACHINERY** (a lost runner, a log GitHub no longer has, a cancelled run, a setup step's
  network error, an alls-green aggregator red only because of those) is rerun
  (`rerun-failed-jobs`, needs the token's Actions: Read and write) at most N times per head, or
  simply updated when BEHIND.
- **JUDGMENT** (any of the PR's own steps failed) gets ONE PR comment naming the class and
  nothing else (with the heal ladder on, the ladder instead, [heal-ladder.md](heal-ladder.md)).

Every action is a PR-comment marker (`<!-- smart-merge:rerun|exhausted|judgment head=... -->`,
the budget and the record); a refused rerun or a spent budget turns the run red. The comment and
rerun logic is `ci_kit/pr_heal.py`.

## Base-driven retry

`ci_kit/pr_baseretry.py` (v1.36.0, input `base-retry-cap`). **On by default since v1.43.0** at cap
1 with `base-retry-bot-authors: renovate` (ci-kit#114/#120 sat red + BEHIND overnight with nobody
to push); `base-retry-cap: 0` turns it off, and off it reads nothing.

An armed PR held BEHIND and red on a required check that is not machinery ("the author's fix
re-queues it") is updated from main only on a **RED -> GREEN TRANSITION ON MAIN** for every
failing check, matched by (app, workflow file, name): a finished failing run on the PR's merge
base or the 3 commits before it, AND SUCCESS as the newest finished result on the main commits the
PR lacks (neutral, skipped, cancelled are neither). Main never red there = the old hold:
green-on-main alone is true of every judgment red under strict protection.

- **NOT COVERED by the transition:** a check red only on the PR's run while main's own runs stayed
  green (a time-dependent test that broke after main's last run): main recorded no red, so the PR
  is held as before -- unless the shared-red or the no-author case below holds.
- **The shared-red case** (v1.101.0, on with the cap, no input of its own): an OUTSIDE release (a
  dependency CI installs unlocked starts warning, and the suite errors on warnings) turns the same
  check red on every open PR while main records no red; the fix lands as a PR of its own and the
  rest wait for author pushes they do not need. A PR is retried when EVERY failing check also FAILED
  (a cancel is the queue's own, never evidence; nor a run that started no step) on another PR that
  is itself a candidate here (armed, BEHIND, not a train, rider, parked, opted-out, conflicted or
  machinery-red PR; a PR current with main and still red never counts: that is evidence main did
  not fix it) with a different head and a run of known finish time, matched by name, main is
  green on each since, and main moved after both red runs. A red on one PR alone reads nothing
  extra and holds as before. Two PRs that broke the same check each in their own way read as
  shared: each gets ONE retry per head under the same cap, then holds or is spent.
- **Once per head**; queued AFTER every green eligible PR (`pr_queue.plan` `base_retry`), never
  the queue head. Never an unarmed, draft, fork, train, rider, parked, `conflict`,
  `autoland-off`, DIRTY or CONFLICTING PR, nor a head the heal ladder took; a PR it retries goes
  to neither the ladder nor `pr_heal` that pass (one actor per head).
- **The cap** counts retries since the last NON-UPDATER commit (first parents through 2-parent
  merges; a plain update does not reset it); at the cap, ONE comment per head and a red pass.
- **Markers** count only when the push token's own login wrote them
  (`merge_train.ops.comments_by`, the one comment reader, now with authors; `comments_of` is
  unchanged) and are counted along the head's ancestry: `<!-- smart-merge:base-retry head= base= -->`
  written BEFORE the PUT (no record, no update), `<!-- smart-merge:base-retry-spent head= -->`.
- An unreadable cap, or one above 30 (the most merges the count walks; a walk that runs out
  counts as spent), refuses only this feature (named, red pass). A failed or raced update still
  SPENDS that head's retry: the marker is written before the PUT by design, so a retry is never
  repeated unrecorded.
- **Reads are bounded:** `base-retry-max-per-pass` (default 3) candidates get main's runs read per
  pass, lowest PR number first, the rest named in the summary; one the record settles reads only
  its comments.
- **The no-author case** (`base-retry-bot-authors`, exact logins of Bot accounts; the reusable
  workflow passes `renovate` since v1.43.0 when cap > 0 and a queue runs, the library default
  stays empty = off; set while the cap or max-in-flight is 0 = a `::warning::`): a PR by a listed
  author (nobody will push its fix) is retried WITHOUT red-at-base evidence when main is green on
  every failing check now and moved after the PR's red run finished (the date-dependent test
  main's runs predate); a check main never runs (a review verdict) still holds it; same markers
  and cap.

Not covered elsewhere: GitHub's merge queue needs an org, Renovate is `rebaseWhen: conflicted` in
queue repos, and the heal ladder fixes the PR's own code.

## The PR scheduler

`ci_kit/pr_sched.py` (v1.29.0; policy `ci_kit/pr_queue.py` `head`/`schedule`/`admit`, pure). The
queue HEAD (lowest-numbered armed PR) goes first on the caller's one-runner pools: ORDER and
TIMING only. Nothing is skipped; a parked run is red until re-run. Inputs `scarce-pools`,
`preempt-after-minutes`, `head-stall-minutes` turn it on. With
`--scarce-pools '{"home-sealed":1,"home-heavy":1}'` each run:

- **parks** (label `queue:parked`, then cancel) a non-head run queued on a pool the head waits
  for, or one that started there under `--preempt-after-min` (3) ago;
- **re-runs** parked work in landing order (the head's at once, a non-head's one per pass when no
  scarce pool has a queued job);
- **updates** a BEHIND head as soon as its review verdict is recorded;
- **pages** a later PR merged past an in-flight head;
- **goes red** (`queue-head-starved`) when the head waited `--head-stall-min` (15) while a
  non-head held its pool. The next parked non-head waiting past twice that is named
  `PARKED STARVED` in every pass and paged ONCE per head (marker
  `<!-- queue:parked-starved sha=... -->`, ntfy's `recent()` when the marker is unreadable), never
  red (v1.35.0: on a busy day every red pass was one standing park).

**A merge train waiting on a pool is the head there** (v1.79.0). The train is no queue member, so
while it ran the member head -- riding it, its own runs parked -- read "needs nothing" and every
other PR was admitted and never preempted: a consumer's train `unit tests` (home-heavy, 2 runners)
sat queued behind six non-head PRs' heavy jobs (2026-11-30 20:13Z). Now the train's queued job on a
pool parks (admission) and preempts (the pass) every NON-HEAD PR's job there; every open train
counts, in both. The member head is never parked or preempted for a train, nor counted as a holder:
it rides the train or lands next, a park would spend its no-starving attempts, and its stall would
page on a normal overlap. Summary line: `merge train #T waiting on <pool>: N min`; a stall reads
`merge train #T has waited ...`.

**A parked review refills on its OWN pool's room** (v1.79.0, input `review-pool`). A non-head's
refill waited until EVERY scarce pool had no queued job. Admission is work-conserving on the heavy
pool, so it is rarely empty, and the reviews of BEHIND PRs sat parked while the review pool was
idle: `review gate` pending on each, so `train_kick` counted one candidate ("not woken, 1
candidate(s), fewer than 2") and the queue landed one PR per head cycle (a consumer, 2026-11-30
19:36-20:11Z, 7 armed PRs BEHIND). With `review-pool` naming the review gate's scarce pool, a
review park (`queue wait` / `review deferred`) is re-run when that pool has no queued job and no
head or train demand; any other parked run of the PR keeps waiting for every pool, and the label
stays until it has run. Still one non-head refill per pass. A `review-pool` that is no key of
`scarce-pools` is refused (exit 2): misspelt, it would silently restore the old wait. Unset beside
`scarce-pools` and `review-workflow`, every pass prints a `::notice` that reviews wait on every pool.

The review gate's `queue-priority` admission (`python -m ci_kit.pr_admit`) parks a later PR's full
review while the head needs the sealed runner; it fails OPEN (a failed look reviews) and never
parks a 4th attempt. `redclass` reads `review deferred` (a job until v1.35.0, a step of `verdict`
since) as PARKED: `pr_heal` leaves it to the scheduler. Since v1.70.0 a park WAITS PENDING in the
gate's `queue wait` job instead of ending red (docs/review-gate.md): `parked_runs` finds the active
run as `waiting`, `rerun` releases it through `ci_kit/pr_parkwait.resume` (cancel, wait for the
end, re-run WHOLE), and `review_settled` / `review_young` read a waiting run as owing no verdict, so
a BEHIND parked head is updated rather than held.

**CI admission** (v1.75.0). A preemption CANCELLED a non-head's CI run, and `gh pr checks` prints a
cancelled job as `fail`: every PR behind the head showed red `unit tests` (and whatever else was
running) until the refill. A CI workflow opts in with a job named `queue admit` that runs
`python -m ci_kit.pr_admit --pool <the scarce job's runs-on> --attempt $GITHUB_RUN_ATTEMPT`, and
gives the scarce job `runs-on: <the wait label>` while `defer == 'true' && attempt ==
github.run_attempt` (else its real pool), plus a first step that fails if it ever runs deferred.
Deferred, that job sits QUEUED on a label no runner serves: pending, holding nothing, the other
jobs running as ever. THE ATTEMPT RULE makes every re-run that did not re-run `queue admit`
(`rerun-failed-jobs` from the refill, pr_heal, a button) ignore the stale park, so nothing strands.
The scheduler resumes a waiting CI park by cancel + `rerun-failed-jobs` (finished jobs kept), and
preempts an ADMITTED run by cancel + re-running its `queue admit` JOB (`pr_parkwait.readmit`):
admission decides again, and deferred, the job waits pending instead of reading red. A cancel that
also caught a light job still running (`lint`, an image build) re-runs the run WHOLE instead, so no
job is left cancelled; only a run at the PR's CURRENT head is re-admitted (a superseded run re-run
would cancel the new head's run through the caller's concurrency group). A preempted REVIEW
run (cancelled before `queue wait` was skipped: `held`) has no admission job: once it has ENDED
the refill re-runs it WHOLE at once, pool or no pool (`pr_sched.reparkable`) -- `decide` defers it
into `queue wait` or admits it to queue on the pool, pending either way (a whole re-run hides the
earlier attempt's checks from the rollup, measured on scratch runs 2026-11-30), where left cancelled
the caller's always-run `review gate` read red until the pools had room. Never inside the
preempting pass: that run took 175 s to end, its `review gate` waiting for a runner. COST, accepted:
a re-park and its later resume are TWO attempts of the no-starving budget (MAX_ATTEMPT), so a
non-head can now be preempted fewer times before it can no longer be parked, and a preemption at
attempt MAX_ATTEMPT-1 still reads red until room, as before -- its re-run would be attempt
MAX_ATTEMPT, which admission never parks, so it would race the head for the runner it freed. Each re-park is
one `decide` boot on the caller's secure pool, at most two per head. A push landing mid-pass can
make a superseded run look re-parkable; its re-run then cancels the new head's run once, and the
next pass recovers it. Admission never parks a merge train. `ci-queue-wait` does not score a
parked job (it waited for its turn, not a runner). GitHub behaviour measured on scratch run 46361676129: `ci_kit/pr_parkwait.py`.

X=3 / N=15 come from one consumer repo's 2026-11-07..11-14 runs: sealed wait p90 12.7 min, run p50
1.7; heavy wait p90 36.5, run p50 6.1; 85/90 sealed and 196/245 heavy inversions were inside 5 min
of the holder starting.

### Head fail-fast

`head-fail-fast` (v1.45.0, default on; with `scarce-pools`; `pr_sched.review_young`):

- A BEHIND head whose review has spent under `preempt-after-minutes` of model time is updated at
  once instead of when the verdict records, so its one full CI run is at a head that can merge.
- **The head holds a slot** (`pr_queue.reserve`, with the queue hold): a stale head that can land
  takes a `max-in-flight` slot, so the next PR is not updated beside it.
- **The head's verdict is waited for** (`pr_autoupdate._await_head`): past that bound the pass's
  tail re-reads the review every 15 s, up to `head-verdict-wait-seconds` (240, 0 = off, clamped to
  300: the job is `timeout-minutes: 10`), and updates the head itself when the verdict is on
  record, on a fresh read of the PR (`tests/test_pr_head_fail_fast.py`). A pass that hands on a
  relock or a heal does NOT wait (a job's outputs reach the job that needs them only when this job
  ends), and a new head pushed during the wait ends it at once.
- **What the wait holds:** the updater's `secure-runner`, and the review gate's `verdict` job it
  waits for runs on the same pool. A pool that gives the repo ONE runner blocks its own verdict for
  the whole wait, so set `head-verdict-wait-seconds: 0` there or give the pool a second runner
  (nothing refuses that configuration).

## The queue hold

`ci_kit/pr_hold.py` (v1.30.0, `queue-hold: true`). Commit status `queue/position`: success on the
queue HEAD and a merge train's PR, pending on every other same-repo open PR (Renovate's included:
it lands in number order once armed, and `ci_kit/pr_renovate.py` arms each automerge one), posted
FIRST in every pass. Branch protection requiring it makes an out-of-turn auto-merge impossible (a
consumer once landed PR N+1 past head N, 2026-11-14).

- The head is the lowest armed PR that CAN land (`pr_queue.blocked`: not DIRTY, not stacked, no
  required check failing or cancelled unless parked/machinery and behind main): the same head for
  the updater and the scheduler, so a red head never freezes main. A CURRENT parked PR whose every
  red required check is CANCELLED (the queue's own preemption, `redclass.cancelled_only`) is not
  skipped either (v1.72.0): it is the head and the pass re-runs it at once -- before, it waited for
  main to move. A parked PR with a required check FAILURE is still skipped.
- Order only: no check removed.
- A refused post on the head, or a head holding success unmerged twice `head-stall-minutes` after
  its last check (a required check that never reported), is red: a marker comment on the first
  pass, ONE ntfy page on the second.
- Token: Commit statuses RW. Turn it on BEFORE requiring the context, and keep `queue/position`
  out of `required-checks`.
- **The train owns the lane** (v1.35.0): while a LIVE merge train is open the head is held too
  (pending, `held for merge train #M`), so main cannot move under the train (measured: every
  unlanded train in a day closed `stale: main moved`, the head having landed beside them). A red,
  BEHIND/DIRTY or older-than-`train-stale-minutes` train releases the lane AND the update hold,
  each named in the summary (`hold: lane HELD/RELEASED ...`). The train never waits on the head,
  so no deadlock.

## Cancel what cannot merge

`ci_kit/doomed_runs.py` (v1.34.0, `cancel-doomed-runs`, default on): cancels the queued/running
`pull_request` runs at

- (a) the head the queue just replaced,
- (b) an armed DIRTY head on a STRICT base,
- (c) an armed BEHIND head on a strict base ONLY in a repo with no merge train (a train takes
  BEHIND PRs green at their head; v1.48.0: a `merge-train` workflow that has NEVER RUN, such as a
  reusable `workflow_call` definition like ci-kit's own, is no train), and only after `compare`
  proves it behind.

Strict is read (classic or ruleset), never assumed. Never the review workflow, never a non-PR
event, never an unarmed/train/riding/parked PR. A cancelled check blocks the merge like a missing
one: nothing reads passed. Each cancel is a summary line; a refused cancel or read is a red pass;
no Actions RW or no Administration read is one warning naming the grant.

## Waking the merge train

`train-workflow` / `train-min-batch` (v1.34.0, `ci_kit/train_kick.py`): each pass dispatches the
caller's merge-train workflow only when a pass would find work ([merge-train.md](merge-train.md#woken-by-the-queue)).

## Keeping held PRs current (`update-held`)

The update pass merges the base into ARMED PRs only. A PR you hold for review (open, auto-merge not
enabled, often labelled `autoland-off`) is never updated, so under "require branches to be up to
date" it falls BEHIND and stays there. `update-held: true` (default `false`: nothing changes for a
caller that does not set it; `ci_kit/pr_held.py`) keeps those current too, under a cost guard,
because every update re-runs the PR's CI. The input is available from v1.41.0:

- only on a `schedule` or `workflow_dispatch` pass, never on push, `workflow_run` or arming, so
  add a cron to the caller's `on:` (e.g. `schedule: [{cron: "17 * * * *"}]`);
- LAST in that pass, after the armed pass has written its outputs (`relock`, `heal`) and its
  summary, and only when no armed PR is still on its way to current: none the queue picked to
  update this pass, none BEHIND waiting only on its own running checks, none whose merge state is
  not computed yet. An armed PR held for a FAILING check does not block it (nothing updates that
  PR until its author pushes). No merge train may be open. The skip line names each blocking PR
  and its reason;
- only in the free `max-in-flight` slots (a held PR whose own checks are running holds one too, so
  armed plus held never exceed it; armed PRs never wait on held ones), lowest PR number first;
  with no queue, every eligible one. The skip line names every slot holder.

Worst case, plainly: on each tick (one scheduled or dispatched pass) every eligible held PR can be
re-merged with the base and its CI re-run, at most once per PR per tick. The update gives it a new
head, so the same PR is not eligible again until that head is 10 minutes old AND its CI has
finished, i.e. one update per PR per max(10 min, CI time), rounded up to your next tick. A day
costs at most (held PRs) x (ticks per day) CI runs, and fewer in practice: a PR already current
with the base is never touched. With `max-in-flight: 0` (no queue) ALL eligible held PRs are
updated in the same tick; with a queue, at most the free slots are.

Eligible: same-repo, not a draft, BEHIND, cleanly mergeable, a head commit at least 10 minutes old
(younger, or of unreadable age: someone may still be pushing), and no check of ANY name running or
failing on its head (`required-checks` narrows the armed queue, not this). Never touched: forks,
drafts, conflicting PRs, any bot's PR (a Bot account or a `[bot]` login, Renovate included: a bot
rebases its own branch) and merge-train branches. A held PR is never labelled, paged or relocked:
a conflict or an error on its update is one summary line, `#N: held, not updated: <why>`.
`autoland-off` opts a PR out of auto-LANDING only; it is still kept current. A failure of the held
pass never turns the run red: it is one `update-held: FAILED` line and a warning annotation. The
summary names every held PR it skipped and why, and ends
`update-held: N held PR(s) updated of M eligible, K skipped, E error(s)`.

## ci-kit's own updater

`.github/workflows/pr-autoupdate-self.yml` (2026-11-14) is not reusable: it calls
`pr-autoupdate.yml` from this checkout on push to main and `ci` completing, serial
(`max-in-flight: 1`, required `test`, `gitleaks (secret scan) / scan`). Before it, ci-kit's armed
PRs were updated by nothing.

Since 2026-12-11 it also runs the [heal ladder](heal-ladder.md) on itself: `heal: true`, a `heal` job
calling `pr-heal.yml` from this checkout once per row, and a hand heal
(`gh workflow run pr-autoupdate-self.yml -f heal-pr=N -f heal-mode=red`). Tiers 1-2 only
(`heal-claude-per-pass: 0`: the repo holds no Claude credential). Before that date the ladder could
not fire in the repo that owns it; `tests/test_heal_workflow_must_fire.py` now fails on a caller
without the wiring.
