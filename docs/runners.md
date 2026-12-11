# Self-hosted runner capacity (`ci-runners`, `runners` extra)

`ci_kit/runners/` (v1.51.0, `renders` v1.52.0, `supervisor` v1.54.0, scripts v1.56.0, `supervisor.sh` + `--verify-prom` v1.57.0, `runner_impl_info` + `--scripts-sha256` v1.58.0, Python twins `ci_kit.runners.tick` v1.59.0, all-or-`unknown` impl hash v1.60.0; **the `runners` extra**, `ci-kit[runners]`: pyyaml). Self-hosted GitHub
runner CAPACITY as a library: the capacity file's schema, the host / guest / runner-VM budget
invariants (measured `peak_mb` against real RAM, floors, ceilings, the live room), one JSON render
per runner block for a supervisor to read with jq, and the runtime admission rule (`alloc.jq`,
shipped as package data, plus its Python twin `allocate()`, pinned equal by a parity test).

It sizes self-hosted GitHub Actions runners that run as ephemeral containers inside runner VMs on
one host (Proxmox or similar), shared by per-repo POOLS. The kit owns the mechanism; a domain
supplies two files.

## The capacity file (`runners.yml`)

- `host`: threads, RAM, `cpu_overcommit`, `reserves_mb`.
- `guests`: vmid, cores, RAM; `state: running|stopped|on_demand`, `planned`, `budgeted: false`,
  `shares: <reserve>`.
- one block per runner tier: `vm`, `max_total`, overcommits, `vm_reserve_mb`, `mem_book_ratio` +
  `live_floor_mb` (+ `young_coincidence_pct`), `backfill`, `redecide`, `defaults`, `pools`.

Each pool has `min_idle`, optional `max_runners` (absent = derived from admission), a MEASURED
`peak_mb`, optional `young_mb` / `starve_s` / `drain_next_s`, and, for a second pool of one repo by job class,
`repo` + its own `labels` + its own `variable`.

A pool in a `one_job_per_boot` block may also declare `head_start_s` (0..3600, default 0): seconds
added to its oldest job's wait when that block's supervisor picks which pool's job takes the one
VM. Pure oldest-wait is the default; a head start lets a serial lane (a PR queue's head) go first.
Declared on any other block it is refused: nothing there picks between pools, so the number would
fire nowhere.

`priority` (0..9, default 0, `one_job_per_boot` blocks only) is a PICK TIER ABOVE STARVED: a pool
with a queued job and a higher priority goes first, whatever any rival has waited. For a lane a
deploy blocks on (2026-12-01: after an hour-long hold, every pool was starved and an image job lost
six picks to an older backlog; the deploy timed out). It does not bound a stream of same-priority
jobs -- give it to one lane.

A head start alone bounds the DIFFERENCE between two waits, not the wait: a stream of fresh jobs
in the favoured pool holds a rival `head_start_s` behind the favoured pool's OLDEST job, every time
(a measured 20+ min hold behind a 1200 s head start). So on a `one_job_per_boot` block `starve_s`
means the PICK TIER: a pool whose oldest job has waited its `starve_s` is STARVED and outranks
every un-starved pool; head starts order pools only within a tier. `starve_s: 0` puts a pool in the
top tier the moment it queues (a deploy lane). Undeclared, the default is the one-job supervisor's
own, not the allocator's 300 below -- the same key, read by a different consumer per block kind.

## The kit (`runners-kit.yml`)

What the domain decides once. These are its extension points:

| kit key | what it extends |
|---|---|
| `blocks.<key>` | a runner block the capacity file may hold: `instance`, `prefix` (unique, or two supervisors reap each other's runners), `isolation` (passed to the supervisor), `label` (the trust tier: a pool carries `label` or `label-<class>` and no other block's), `variable` (the `runs-on` kill switch), `output`, `required`, `one_job_per_boot` (max_total 1 on an `on_demand` VM) |
| `share_duties.<reserve>` | a guest that `shares` a host reserve runs inside it, so the reserve's other owner must yield: `--check` requires `doc` to carry `text` |
| `share_locks.<reserve>` | an absolute `.lock` path: the ONE thing that lets two or more `on_demand` guests share that reserve (without it `--check` refuses a second sharer). Each such guest's block render carries it as `slice_lock` plus `slice_peers` (the vmids of the reserve's other sharers), and its supervisor -- and anything else that boots the guest, a bake -- holds it while the guest runs AND refuses to boot unless every peer reads stopped (the lock covers a job's life, not the VM's: a supervisor that dies after a failed `qm stop` drops it), so the sharers never run at once. A key naming no reserve, or a reserve no guest shares, is a finding |
| `out_dir`, `generated`, `write_command` | where renders go (relative to `--root`), the banner they carry, the command a stale finding names |
| `alloc_jq` | a path: `--write` copies ci-kit's `alloc.jq` there, `--check` flags a copy that drifted |
| `scripts_dir` (v1.56.0) | a directory: `--write` copies the supervisor's packaged scripts there (`ci_kit/runners/sh/`: `runs.sh`, the demand reader; `github-auth.sh`, the App-token credential), `--check` flags a missing or drifted copy and any file the package does not ship (the directory is the package's alone). See [The scripts](#the-scripts) |
| `renders.<name>` (v1.52.0) | an extra GENERATED file keyed on the same hash as the JSONs: `output` (relative to `--root`) and a `template` ([`string.Template`](https://docs.python.org/3/library/string.html#template-strings): `${source_sha256}`, `${config}`, `${scripts_sha256}` (v1.56.0); `$$` is a literal `$`). For a consumer of the hash that is not a supervisor, such as an alert rule that holds every installed supervisor's published hash to main's. `--check` holds it to a fresh render; an unknown placeholder or a bare `$` is a malformed kit (exit 2). With `--out-dir` it is written under its file name there, so a shadow run can diff it too |
| `supervisor` + `blocks.<key>.supervisor` (v1.54.0) | a supervisor's own WIRING, so the host script holds no domain constants: the GitHub `owner`, `metric_prefix`, `conf_dir` / `run_dir` / `prom_dir`, the installed `alloc_jq`, the container `labels` (`repo`, `keep`, `canary`), `work_root`, `runner_env`, bounded shared `caches` and an optional pull-through `registry_cache`; per block its `state_dir`, `dockerfile`, `image`, `prom_file`, `busy_limit_s` / `idle_limit_s` / `stray_limit_s`, `network`, the `caches` it mounts and whether it runs the `registry_cache`. A wired block's render gains ONE key, `supervisor`, with every path resolved and `foreign_vmids` (every other block's VM: an instance that finds its own VM there must refuse). A kit without it renders byte-identically to before. Shapes are checked as FULL matches, no looser than the supervisor's own run-time check (absolute paths other than `/`, docker label keys, env names with one-line values, `ip:port`, an https upstream of host, port and path) and two instances may not share a state dir, metrics file or image tag. Full shape: `ci_kit/runners/supervisor.py` |
| `source_hash` | `raw` (default) or `canonical`, below |
| `Kit(rules=...)` (Python) | callables `(cfg, kit) -> [finding]` run after every built-in check passes |

## The CLI

```bash
ci-runners --check --config ci/runners.yml --kit ci/runners-kit.yml   # CI: schema + budgets + fresh renders
ci-runners --write --config ci/runners.yml --kit ci/runners-kit.yml   # regenerate the renders
ci-runners --write ... --out-dir "$RUNNER_TEMP/r"                     # render elsewhere, e.g. to diff against another renderer
ci-runners --alloc < tick.json                                        # one admission verdict (alloc.jq's twin)
ci-runners --verify-prom ci_runner.prom --render ci-runners.json [--scripts-sha256 X]  # every series its alerts read
ci-runners --selftest
```

Exit 0 clean, 1 findings or a stale / orphaned render, 2 could not look (unreadable or unparsable
file, malformed kit, no pyyaml).

`--verify-prom` (v1.57.0) checks a supervisor's file is COMPLETE: it reads one `.prom` file
against the RENDER that supervisor was installed with, so every requirement comes from what shipped.
It does not prove WHEN the file was written (a crashed tick leaves its file): freshness stays with
the installer (a tick that began after the move, ended 0, and wrote a file newer than its begin).
WHICH script wrote it is provable with `--scripts-sha256 <pin>`: `supervisor.sh` publishes
`<prefix>runner_impl_info{scripts_sha256}` hashed from the directory it runs from (the same value
`scripts_sha256` computes; every entry, hidden ones included, and `unknown` when any entry cannot be
hashed, never a hash of the readable part, v1.60.0), and the flag requires it at the pin; without
the flag, the script being replaced passes too when it publishes the same series (one older than
1.118.0 does not: it lacks `runner_mem_unreclaimable_max_bytes`, so verify after a fresh tick). A file the textfile
collector would reject (an unparsable line or label block, a series twice) is a finding.
Only samples labelled `supervisor="<instance>"` count. Required: `runner_collect_ok 1`, the
render's `source_sha256` in `runner_config_info`, its `max_total`, every gauge an alert or a
per-tick sweep reads, each pool's target / hold / declared peak, the working-set and unreclaimable maxima of each pool
with a floor (`min >= 1`; none is a NOTE), the secure conditions exactly on a `secure` render (and
at least one container inspected), and the registry cache's gauges plus the daemon's mirror on a
`socket` render that declares one (the cache off or not answering is a NOTE). Exit 0 / 1 / 2 as
above; a `sealed` render is 2 (`supervisor.sh` does not run it).

The Python API (`ci_kit.runners`): `validate` returns every way the capacity file is wrong;
`render` writes one JSON per block; `extras` renders the kit's `renders`; `freshness` says whether
the committed renders are current;
`allocate` is the admission rule. pyyaml is needed only to READ the YAML files; every function
takes parsed data.

## The scripts

A runner host runs bash, jq and curl, not ci-kit, so the supervisor's shell ships as package data
and is COPIED into the consumer's tree (`scripts_dir`), then installed from there.
`supervisor.sh` (v1.57.0) is the one that RUNS: `supervisor.sh INSTANCE RENDER ISOLATION:PREFIX`
from a systemd oneshot and timer, reading every path, label, limit and cache from its render (the
kit's `supervisor` section) and holding no domain constant of its own. It sources the other two
from beside itself, and sets their inputs from the render (`CI_RUNNER_CONF`, `CI_RUNNER_RUN`,
`CI_RUNNER_METRIC_PREFIX`). Exit 0 looked, 2 could not look; every sample carries
`supervisor="<instance>"`. A run that did not finish looking SAYS WHY (v1.63.4): `fail_note` is the only writer of
`collect_ok 0`, prints each miss as it happens (a pool booked blind, a run's jobs unread, a failed
start, each failed GET by path and status) and the closing line names them all before exit 2 --
`tests/test_runners_supervisor_misses_must_fire.py` refuses an `ok=0` anywhere else. A GitHub
write (the runner mint) is retried, twice, only when curl reports no TLS session
(`%{time_appconnect}` 0: nothing was sent); one that reached TLS is never resent.

UPKEEP IS OFF THE DECISION PATH (v1.88.0). Every step in the VM is a `qm guest exec` (~0.9 s on the
host before the command itself runs), and the socket tick's disk and cache upkeep -- the reaper's
witness, the volume / image / builder prunes, the `du` of overlay2 and of every bounded cache, the
registry's upkeep -- was ~22 s of serial execs between the first GitHub reads and the first start
decision (`<prefix>runner_decide_seconds` p90 75 s against a 50 s tick, traced 2026-12-01). The
socket instance now runs it as two background streams (`maint_bg disk maint_disk`, `maint_bg cache
maint_cache`) beside the reads, the allocator and the starts; `publish()` joins them first, so every
published file still carries their gauges. `<prefix>runner_maint_ok` 0 = a stream died before writing
its samples; `<prefix>runner_maint_wait_seconds` = how long publish waited for upkeep that outlasted
the decision. The secure instance runs the disk upkeep in line: a concurrent guest call there reads
as an isolation violation. The three boot facts (OOM kills, boot time, kernel) are one exec.
`tests/test_runners_supervisor_maint.py` holds the join both ways.

SUPERSEDED RUNNER IMAGES GO (v1.113.3). The supervisor labels the runner image it builds with the
keep label, so the per-tick `image prune --filter label!=<keep>` never takes the pinned one -- but
the label outlived the next rebuild's retag, and every superseded image (dangling, still labelled)
was kept forever: a consumer's VM held eight, 3.3 GB each, and its overlay2-size alert fired. Each
tick the disk upkeep now removes every dangling keep-labelled image that is not the pinned ID, by
plain `docker rmi` (never `-f`: one a running runner still uses is refused and goes on a later
tick), and skips the step while the pin is not a `sha256:` ID.
`<prefix>runner_vm_superseded_images_removed_total` counts them (persisted in STATE, like the
volume sweep's counter; `--verify-prom` requires it).
`tests/test_runners_supervisor_superseded_must_fire.py` holds it both ways.

THE DECISION, TIMED APART FROM WHAT IT SERVES (v1.92.0). `<prefix>runner_decide_seconds` runs from
the lock to the first publish, so it carries every reclaim and start the plan granted (a mint and a
guest exec each) -- a busy tick that starts ten runners reads as a slow reader there
(2026-12-02: p90 53 s under load against 18 s idle, reads already 8-wide). `<prefix>runner_plan_seconds`
stops at the allocator's answer: every GitHub read plus the allocator, nothing served. A bar on how
long a tick spends READING before it can decide reads `plan`; `decide` stays as decide-plus-serve.

A FAILED READ SAYS WHOSE FAILURE IT WAS (v1.94.0). `<prefix>github_requests{result}` buckets a
read that did not end 200/304 as `server_error` (GitHub answered 5xx), `no_answer` (000: connect,
TLS or timeout -- the link) or `error` (anything else, 4xx). `<prefix>github_request_retries` stays
the tick's total; `<prefix>github_request_server_error_retries` is the part spent on reads whose
last answer was 5xx (curl reports only the final code, so a 502-then-200 counts as the link's). A
retry-rate alert about the LINK reads `total - server_error` (2026-12-04: a GitHub Actions incident
502'd one run's /jobs read every tick for 50 min and the link alert fired while the egress probe
was clean). `tests/test_runners_github_failure_kinds.py` runs publish()'s own awk.

The other two are SOURCED, never run, and read their inputs from the
environment they are sourced in:

| script | the caller provides | it provides |
|---|---|---|
| `runs.sh` | `OWNER`, `gh_get <path>` (body on stdout); optional `gh_get_batch DIR <path>...` (DIR/<i> = body of path i; the supervisor's is ONE `curl --parallel`, HTTP/2 over one TLS session, curl >= 8.3) | `open_runs`, `runs_read`, `recent_merge`, `job_demand`, `memo_get`, `memo_prefetch` + `open_run_urls` (the tick's reads fan out `MEMO_PAR`, default 8, at a time; `MEMO_PAR=1` = serial): every non-terminal run, every page up to `RUN_PAGES`, what lies past it counted (`UNREAD`), runs a status filter dropped merged back (`LAG`) |
| `github-auth.sh` | `CI_RUNNER_CONF`, `CI_RUNNER_RUN`, `OWNER`, `CI_RUNNER_METRIC_PREFIX`, optional `CI_RUNNER_AUTH_HINT`, an `emit` function | `gh_auth` (a GitHub App installation token, cached and minted under flock; the PAT on any failure, LOUDLY), `gh_auth_fresh`, `gh_auth_emit` (`<prefix>github_auth{mode}`, `<prefix>github_app_configured`, the token's expiry) |

`scripts_sha256` (`ci_kit.runners.scripts`) names the set: sha256 over the `sha256sum` manifest
of every script sorted by name, 12 hex characters. A host recomputes it from the installed copies
with `LC_ALL=C sha256sum -t -- <names, sorted> | sha256sum | cut -c1-12`, so a supervisor can publish
what it runs and a `renders` template holds that to what the kit pins.

The scripts ship mode 644, and that is deliberate: the package copy is DATA (`scripts()` reads its
bytes), `write_scripts` copies bytes, so the consumer's copy takes its own umask, and the mode a host
runs with is the installer's to set -- `chmod 755` where a unit's ExecStart runs `supervisor.sh`
directly, read-only where a consumer's shim SOURCES it. A mode is not in `scripts_sha256` (bytes
only), so it is never drift either way.

### Python twins (`ci_kit.runners.tick`, v1.59.0)

The tick's PURE decisions have Python twins, for replaying a trace or testing a policy without a
host: `carry_head` (the drain head carried over a blind run, bounded), `young_table` /
`young_charge` / `young_of` (the room young runners will still take), `since_start`, `refill_more`
(does the refill window stretch), `redecide_entry` / `redecide_state` / `redecide_live_free` (what a
refill-pass re-decide hands the allocator), `secure_violations`, `registry_probe_lines`,
`stray_age` and `job_demand`. The bash is the implementation and the twins are pinned to it:
`tests/test_runners_tick_parity.py` cuts each function out of the shipped `supervisor.sh` (or
sources `runs.sh`) and runs it in real bash and jq under the supervisor's `set -uo pipefail`, on
hand-built cases for every branch plus a seeded random matrix, and requires the same output. jq's
semantics are kept where they decide a case: only null and false are false, `//` takes the right
side for both, and `>` orders across types (a string `Memory` is "> 0").

## Admission

`alloc.jq`, run by the supervisor with no Python: a start needs a free slot AND its pool's
`peak_mb` free inside `mem_budget_mb`, capped each tick by the VM's live MemAvailable less
`live_floor_mb`. A pool that does not fit is held, and after `starve_s` it reserves its room and
the run drains for it, with bounded backfill. Only a pool at ZERO runners does that (FIRST RUNNER
ONLY), unless it declares `drain_next_s` (0..7200, needs `max_runners` >= 2): then, once its oldest
job has waited that long, a pool already running may reserve its NEXT runner too -- still ranked
after every pool at zero. For a big pool whose `max_runners` is a sized promise that light starts
would otherwise keep out of reach; the supervisor publishes it as `runner_drain_next_seconds`.

Runners younger than 300s are charged inside that live room for growth MemAvailable cannot see yet:
each its pool's `young_mb` (else `peak_mb`) less its measured UNRECLAIMABLE memory (anon + shmem + file_mapped + kernel + sock: MemAvailable already counts page cache as free, so subtracting the working set double-credited it). `runner_mem_unreclaimable_max_bytes` is what `peak_mb` is judged on; `runner_mem_working_set_max_bytes` (incl. active_file) stays published. `young_coincidence_pct`
(1..100, needs `live_floor_mb`, absent = 100 = off) charges that SUM at pct% -- young runners rarely
reach their p95 together -- but never below the largest single runner's charge, and never at all
unless MemAvailable less `live_floor_mb` still covers the whole sum (the hard guard: the young
runners alone never take the VM under its floor, and a discount only widens a room already >= 0;
the worst case it buys -- every young runner at its charge and a new start at its peak at once --
dips under the floor by at most the discount, (100-pct)% of the sum, inside `live_floor_mb`). Measure it before you set it: the realized drop in
MemAvailable over 300s windows with no start and no runner ending, over the charged sum (p95).
Gauges: `<prefix>runner_live_young_bytes` (charged) beside `<prefix>runner_live_young_raw_bytes`
(the sum) and `<prefix>runner_young_coincidence_pct`; the trace carries `young_raw_mb`.

## `source_sha256` and the reinstall it causes

A supervisor reinstalls whenever its render's `source_sha256` changes. In `raw` mode (the default,
and what existing renders carry) the hash covers the capacity file's TEXT, so a comment-only edit
reinstalls every supervisor. `canonical` hashes the parsed data instead, so comments and formatting
reinstall nothing. It is opt-in and OFF by default because switching modes changes every render's
hash once: turning it on is ONE deliberate reinstall of every supervisor, done when the operator
chooses, not as a side effect of upgrading ci-kit.

## Proof

The golden test (`tests/test_runners_must_fire.py`) holds the render BYTE-IDENTICAL to the
hand-rolled renderer this replaced, on a fixture rendered by that renderer.
