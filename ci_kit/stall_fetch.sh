# stall_fetch.sh -- the stall-bounded download the tool-cache prefetches share. SOURCED, never run:
#
#   . "$kit/ci_kit/stall_fetch.sh"; sf_init <tag>
#
# Used by ci_kit/uv_prefetch.sh, ci_kit/node_prefetch.sh and ci_kit/npm_prefetch.sh (and its words by
# claude_code_install.sh).
# One definition of three things they would otherwise each re-roll:
#
#   sf_get URL OUT     ONE attempt, ONE new curl process: a stalled flow on the house's WAN path
#                      (2026-12-06: ~1 TCP flow in 5 to GitHub's release CDN trickled at 10-50 KB/s
#                      while a NEW flow ran at 30-45 MB/s) is abandoned under SF_LIMIT B/s for
#                      SF_STIME s, and no attempt outlives SF_MAXT s. The caller loops; each try is a
#                      new connection, so a new flow. Returns curl's exit code (28 = the floor/cap).
#   sf_resume URL OUT  the same attempt, resuming the bytes already in OUT (ci_kit/npm_prefetch.sh).
#   sf_warn MSG        a `::warning title=<tag>::` annotation: the run's record of a stalled try.
#   sf_giveup KIND MSG the end of a prefetch that could not fill the cache. FAIL-OPEN by default
#                      (warn, exit 0: the action behind it is the fallback, as before this existed).
#                      STRICT (CI_KIT_PREFETCH_STRICT=1, the sealed review job): exit 1 with an
#                      `::error`, so the job ends HERE, minutes in, instead of handing the same
#                      download to an action with no deadline (setup-node held the one sealed
#                      runner 45 min on 2026-12-11, twice). KIND `network` appends STALL_WORDS --
#                      the phrase ci_kit/redclass.py's NETWORK reads in a failed `setup:` step's log
#                      to call the red MACHINERY (pr_heal reruns it), never a verdict on the PR.
#                      KIND `integrity` (a checksum or an archive that is wrong) does not: that one
#                      needs a person, and a rerun would only fetch the same bytes.
#
# Knobs (tests): SF_LIMIT (bytes/s), SF_STIME / SF_MAXT (s), SF_CONNECT (s); the caller sets defaults.

STALL_WORDS="setup stalled on the network -- infrastructure, not this PR: nothing was judged"

sf_init() {
  SF_TAG="$1"
  SF_LIMIT="${SF_LIMIT:-524288}"   # 512 KB/s: a healthy flow ran 30-45 MB/s, a stalled one 10-50 KB/s
  SF_STIME="${SF_STIME:-10}"
  SF_MAXT="${SF_MAXT:-120}"
  SF_CONNECT="${SF_CONNECT:-10}"
}

sf_get() {
  curl -fsSL --connect-timeout "$SF_CONNECT" --speed-limit "$SF_LIMIT" --speed-time "$SF_STIME" \
    --max-time "$SF_MAXT" -o "$2" "$1"
}

# the same one attempt, RESUMING the bytes an earlier attempt left in OUT (an HTTP Range request): the
# floor can then be high, because a cut flow costs its connection and never its bytes. The caller
# checks a digest after every try.
sf_resume() {
  curl -fsSL --connect-timeout "$SF_CONNECT" --speed-limit "$SF_LIMIT" --speed-time "$SF_STIME" \
    --max-time "$SF_MAXT" -C - -o "$2" "$1"
}

sf_warn() { echo "::warning title=${SF_TAG}::$*"; }

sf_giveup() {
  local kind="$1"; shift
  if [ "${CI_KIT_PREFETCH_STRICT:-}" = "1" ]; then
    if [ "$kind" = network ]; then
      echo "::error title=${SF_TAG}::$* -- ${STALL_WORDS}"
    else
      echo "::error title=${SF_TAG}::$*"
    fi
    exit 1
  fi
  sf_warn "$*"
  exit 0
}
