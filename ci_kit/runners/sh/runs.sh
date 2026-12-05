# shellcheck shell=bash disable=SC2034  # RUNS UNREAD LAG queued_runs active_runs are outputs the callers read
# runs.sh -- ci-kit runners: the ONE reader of CI DEMAND for a self-hosted runner supervisor: which
# workflow runs are open, and which of their jobs wait for a runner a pool can serve. SOURCED, never
# run. Ships as ci-kit package data (ci_kit/runners/sh/); `ci-runners --write` copies it into a
# kit's scripts_dir.
#
# The caller provides OWNER and gh_get <path> (body on stdout; nonzero = could not read). Each
# supervisor keeps its own gh_get (its ETag dir, its rate-limit log); everything that decides what
# demand IS lives here, so two pools can never read it two ways.
#
# WHY ONE READER. A run can sit in `pending` for an hour while one of its jobs is `queued` for a
# runner: a concurrency-group wait whose predecessor finished the moment the job was created, after
# which GitHub never moves the RUN off `pending`. A reader of only ?status=queued and
# ?status=in_progress sees demand 0, starts nothing, and every wait gauge reads 0, so no queued-job
# alert can fire: a guard where it cannot fire. A run's status is not demand; its JOBS are. Every
# non-terminal run status is read, and the job filter (status queued + label match) decides. The
# callers run under `set -uo pipefail`.

# Every status a run holds before it completes (GitHub REST "list workflow runs", `status` filter).
# The filter takes ONE value per request, so each is its own conditional GET (a 304 is free against
# the PAT's rate limit). in_progress goes to active_runs; the rest are runs nothing has started yet.
OPEN_STATUSES="queued in_progress pending waiting requested"

# ONE READ PER URL PER TICK. Sibling pools of one repository (a default pool and its heavy or
# main-branch class) read the same run lists and the same per-run jobs: each was a request, and a
# 304 is free against the rate limit but not against the tick's clock (~0.3s each). memo_get keeps
# the body in MEMO for the rest of the tick. Never call it in a $( ): a subshell's MEMO dies with it.
declare -A MEMO=() MEMO_FAIL=() RECENT_SLIM=()
memo_get() { # path -> MEMO[path]; nonzero = could not read (nothing memoized)
  local b
  [ -n "${MEMO[$1]+set}" ] && return 0
  [ -n "${MEMO_FAIL[$1]+set}" ] && return 1
  b="$(gh_get "$1")" || return 1
  MEMO[$1]="${b}"
}

# READS IN PARALLEL, NOT IN A ROW (2026-12-01). A busy tick read ~103 URLs ONE AT A TIME, each its
# own curl and its own TLS handshake: at a normal ~1.3 s a read the tick took a median 169 s (p90
# 306 s, 12 h of a consumer's journal) BEFORE its first start, and on a day the path to the API
# ran 180-630 ms a round trip, one tick read for 4 min 9 s -- a job queued just after a tick's
# read waited the whole next tick for a decision, longer than the 300 s a job-wait alert allows.
# memo_prefetch reads a set of URLs MEMO_PAR at a time into MEMO; memo_get then answers from it.
# A read that fails here is remembered as failed (MEMO_FAIL) for the rest of the tick, exactly
# what the serial memo_get did with it: one gh_get, its own retries, no second attempt. gh_get
# appends one short line to its log per call (O_APPEND, atomic) and keys its ETag files by URL, so
# parallel calls for DIFFERENT URLs share nothing else; the list is de-duplicated first. The
# caller's credential is refreshed ONCE before the fan-out, so a token near expiry is not
# re-minted by every reader at once. MEMO_PAR=1 restores the serial reads. v1.84.0: a caller that
# defines gh_get_batch takes the whole wave in one process instead (below; the supervisor does).
MEMO_PAR="${MEMO_PAR:-8}"
memo_prefetch() { # path... -> MEMO / MEMO_FAIL for each path not already read this tick
  local dir p i=0 n=0
  local -a todo=()
  declare -A seen=()
  for p in "$@"; do
    [ -n "${MEMO[$p]+set}" ] || [ -n "${MEMO_FAIL[$p]+set}" ] || [ -n "${seen[$p]+set}" ] && continue
    seen[$p]=1; todo+=("$p")
  done
  [ "${#todo[@]}" -gt 0 ] || return 0
  if ! [[ "${MEMO_PAR}" =~ ^[1-9][0-9]*$ ]] || [ "${MEMO_PAR}" = 1 ] \
     || ! dir="$(mktemp -d "${TMPDIR:-/tmp}/memo.XXXXXX")"; then
    for p in "${todo[@]}"; do memo_get "$p" || MEMO_FAIL[$p]=1; done
    return 0
  fi
  # ONE PROCESS, ONE CONNECTION: a caller that defines gh_get_batch DIR path... (DIR/<i> = the body
  # of path i, absent = could not read) reads the whole wave itself -- the supervisor's is one
  # `curl --parallel`, HTTP/2 streams over one TLS session. Without it, a subshell per URL below.
  if declare -F gh_get_batch >/dev/null; then
    gh_get_batch "${dir}" "${todo[@]}"
  else
    if declare -F gh_auth_fresh >/dev/null; then gh_auth_fresh; fi
    # wait ONLY on these readers, by pid: the caller has other children (the socket supervisor's
    # memory sampler runs the whole tick), and a bare `wait` would sit on them forever, holding the
    # supervisor lock (review of v1.83.0, reproduced). wait -n with pids needs bash >= 5.1.
    local -a pids=()
    for p in "${todo[@]}"; do
      # a body file exists only for a read that succeeded: mv is the commit
      ( gh_get "$p" > "${dir}/${i}.part" && mv -f "${dir}/${i}.part" "${dir}/${i}" ) &
      pids+=("$!"); i=$((i + 1)); n=$((n + 1))
      if [ "${n}" -ge "${MEMO_PAR}" ]; then wait -n "${pids[@]}" 2>/dev/null; n=$((n - 1)); fi
    done
    wait "${pids[@]}" 2>/dev/null
  fi
  i=0
  for p in "${todo[@]}"; do
    if [ -f "${dir}/${i}" ]; then MEMO[$p]="$(cat "${dir}/${i}")"; else MEMO_FAIL[$p]=1; fi
    i=$((i + 1))
  done
  rm -rf "${dir}"
  return 0
}

# open_run_urls: the list URLs open_runs + recent_merge read FIRST for a repository (page 1 of each
# status, and the unfiltered newest page) -- what a caller hands memo_prefetch before its pool loop.
open_run_urls() { # ghrepo -> one path per line
  local s
  for s in ${OPEN_STATUSES}; do printf '%s\n' "/repos/${OWNER}/$1/actions/runs?status=${s}&per_page=100"; done
  printf '%s\n' "/repos/${OWNER}/$1/actions/runs?per_page=100"
}

# EVERY RUN, NOT THE OLDEST 20. Reading demand from the 20 OLDEST queued+active runs per pool means
# that with 70 runs queued, a young run (a required gate on a fresh PR) is never seen, so its pool
# reads queued 0 and nothing starts for it -- a guard that could not see. runs_read follows the
# list's pages (GitHub returns newest first, 100 a page) up to RUN_PAGES and leaves ONE object
# {total_count, workflow_runs} in RUNS; UNREAD = runs the list holds past the pages read, for the
# caller to publish per repository, never a silent cap.
RUN_PAGES=3
runs_read() { # ghrepo status -> RUNS, UNREAD; nonzero = a page could not be read
  local p=1 path all="" total=0 n=0 got=0
  while :; do
    path="/repos/${OWNER}/$1/actions/runs?status=$2&per_page=100"
    [ "${p}" -gt 1 ] && path="${path}&page=${p}"
    memo_get "${path}" || return 1
    read -r total n < <(jq -r '"\(.total_count // 0) \(.workflow_runs | length)"' <<<"${MEMO[${path}]}") || return 1
    [ -n "${n}" ] || return 1
    all="${all}${MEMO[${path}]}"
    got=$((got + n))
    # a short page is the list's end, whatever total_count says: only the RUN_PAGES cap leaves
    # runs unread
    [ "${n}" -lt 100 ] && { total=${got}; break; }
    [ "${got}" -ge "${total}" ] || [ "${p}" -ge "${RUN_PAGES}" ] && break
    p=$((p + 1))
  done
  # a run that moved between pages mid-read shows twice: one id, one entry
  RUNS="$(jq -cs '{total_count: (.[0].total_count // 0), workflow_runs: ([.[].workflow_runs[]] | unique_by(.id))}' <<<"${all}")" || return 1
  UNREAD=$(( total > got ? total - got : 0 ))
}

# THE STATUS FILTER CAN DROP A RUN. A run can read `queued` in the plain list and in its own GET
# while every ?status= filter returns total_count 0: its pool reads demand 0, starts no runner, and
# a serial PR queue stalls behind it -- and the queued-job alerts read the same blind demand, so
# none fires. recent_merge reads one more list, the newest page UNFILTERED (a conditional GET,
# memo'd), and adds each OPEN run there (any of OPEN_STATUSES) that NO filtered list holds --
# in_progress to active_runs, the rest to queued_runs -- never a run a filter already holds, so an
# oldest-queued gauge sees exactly what it saw before plus the dropped runs. LAG = runs merged;
# -1 = the page could not be read or parsed, never 0, and demand is left as the filters read it.
# The page (over 1 MB for a busy repository) is cut to {id,status,created_at} of open runs ONCE per
# URL per tick in RECENT_SLIM, so sibling pools share the parse too.
recent_merge() { # ghrepo; reads/updates queued_runs + active_runs -> LAG
  local path="/repos/${OWNER}/$1/actions/runs?per_page=100" out n q a
  LAG=-1
  if [ -z "${RECENT_SLIM[${path}]+set}" ]; then
    memo_get "${path}" || return 0
    RECENT_SLIM[${path}]="$(jq -c --arg open "${OPEN_STATUSES}" '($open | split(" ")) as $o
      | [.workflow_runs[] | select(.status as $s | $o | index($s)) | {id, status, created_at}]' \
      <<<"${MEMO[${path}]}")" || { unset "RECENT_SLIM[${path}]"; return 0; }
  fi
  out="$(jq -cs '(.[1].workflow_runs + .[2].workflow_runs | map(.id)) as $have
    | [.[0][] | select(.id as $i | $have | index($i) | not)] as $add
    | [($add | length),
       (.[1] + {workflow_runs: (.[1].workflow_runs + [$add[] | select(.status != "in_progress")])}),
       (.[2] + {workflow_runs: (.[2].workflow_runs + [$add[] | select(.status == "in_progress")])})]' \
    <<<"${RECENT_SLIM[${path}]}${queued_runs}${active_runs}")" || return 0
  { read -r n && read -r q && read -r a; } < <(jq -c '.[]' <<<"${out}") || return 0
  queued_runs="${q}"; active_runs="${a}"; LAG="${n}"
}

# open_runs: every open run of a repository, each ONCE. queued_runs = runs not started (queued,
# pending, waiting, requested); active_runs = in_progress. A run read in two lists (it changed
# status between the reads) is kept in ONE: active wins, the newer truth. UNREAD sums every list's
# pages left unread; LAG is recent_merge's. Nonzero = some list could not be read: the lists still
# hold what WAS read, and the caller decides whether a partial view is blind (book the pool blind,
# or publish collect_ok 0 and still serve what it saw).
# ONE PARSE PER REPOSITORY PER TICK (2026-12-05). memo_get made every list ONE READ, but each caller
# still re-parsed it: the supervisor calls open_runs once per repository in its wave-2 fan-out and
# again for every pool of that repository, ~13 jq forks each (a page count and a slice per status,
# the merge, recent_merge's two). One traced tick of a consumer with 16 pools on 12 repositories ran
# open_runs 28 times -- 280 of the 787 jq forks before its first start, ~25 ms each on a loaded host.
# The answer is a pure function of MEMO, so the first SUCCESSFUL one is kept (OPEN_*) and handed back;
# a call that could not read a list (rc 1) is not kept, so a later call retries the unprefetched
# pages exactly as before. OPEN_CACHE=0 recomputes every call (the must-fire test's other half).
declare -A OPEN_Q=() OPEN_A=() OPEN_U=() OPEN_L=()
open_runs() { # ghrepo -> queued_runs, active_runs, UNREAD, LAG; nonzero = a list could not be read
  if [ "${OPEN_CACHE:-1}" != 0 ] && [ -n "${OPEN_Q[$1]+set}" ]; then
    queued_runs="${OPEN_Q[$1]}"; active_runs="${OPEN_A[$1]}"; UNREAD="${OPEN_U[$1]}"; LAG="${OPEN_L[$1]}"
    return 0
  fi
  open_runs_read "$1" || return 1
  OPEN_Q[$1]="${queued_runs}"; OPEN_A[$1]="${active_runs}"; OPEN_U[$1]="${UNREAD}"; OPEN_L[$1]="${LAG}"
}
open_runs_read() { # open_runs, uncached
  local s rc=0 unread=0 notyet=""
  queued_runs='{"total_count":0,"workflow_runs":[]}'; active_runs="${queued_runs}"
  for s in ${OPEN_STATUSES}; do
    if ! runs_read "$1" "${s}"; then rc=1; continue; fi
    unread=$((unread + UNREAD))
    if [ "${s}" = in_progress ]; then active_runs="${RUNS}"; else notyet="${notyet}${RUNS}"; fi
  done
  if [ -n "${notyet}" ]; then
    queued_runs="$(jq -cs '(.[0].workflow_runs | map(.id)) as $act | .[1:]
      | {total_count: (map(.total_count) | add),
         workflow_runs: ([.[].workflow_runs[]] | unique_by(.id) | map(select(.id as $i | $act | index($i) | not)))}' \
      <<<"${active_runs}${notyet}")" || { queued_runs='{"total_count":0,"workflow_runs":[]}'; rc=1; }
  fi
  UNREAD=${unread}
  recent_merge "$1"
  return ${rc}
}

# job_demand: a run's jobs list -> "<n> <wait>": n = jobs `queued` that carry NEED and whose every
# label the pool's set covers (a job asking for a label no pool carries is a workflow bug, not a
# slow pool), wait = seconds the oldest of them has waited (0 when none). Nonzero = unparseable.
# A job created AFTER `now` has waited 0, never a negative: a supervisor takes `now` once at the
# tick's start and reads jobs for seconds after it, so a job born mid-tick read as -15 / -2 s and
# the sealed supervisor's integer check turned its first sight of new demand into a blind exit-2
# tick (a consumer, 2026-11-30 06:00/06:01Z, runs 46363217090 and 46363474729).
job_demand() { # jobs-json pool-labels-json need now
  jq -r --argjson pl "$2" --arg need "$3" --argjson now "$4" \
    '[.jobs[] | select(.status == "queued" and (.labels | index($need)) and ((.labels - $pl) == [])) | .created_at | fromdate]
     | "\(length) \(if length == 0 then 0 else ([$now - min, 0] | max) end)"' <<<"$1"
}
