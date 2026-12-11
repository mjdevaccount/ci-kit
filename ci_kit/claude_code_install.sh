#!/usr/bin/env bash
# claude_code_install.sh -- the Claude Code CLI from ci_kit/npm/claude-code's lockfile (`npm ci`).
#
#   bash "$KIT/ci_kit/claude_code_install.sh" [<claude-code-version input>]
#
# review-gate.yml and pr-heal.yml ran `npm install -g @anthropic-ai/claude-code@$VER`: the CLI
# pinned, its tree not (ci-unlocked-installs rows .github/workflows/{pr-heal,review-gate}.yml|npm).
# Now package-lock.json pins the CLI and every platform package by version AND integrity hash, and
# Renovate moves it (npm manager, behind the preset's minimumReleaseAge) -- the mcp-inspector shape.
#
# The install goes to a copy under $RUNNER_TEMP, never into the kit checkout, and its .bin onto
# $GITHUB_PATH for the steps after this one. Scripts run (not --ignore-scripts): the package's
# postinstall links the per-platform binary its optionalDependencies carry.
#
# THE INPUT NO LONGER PICKS A VERSION. Empty = the locked one. A value that is not the locked
# version fails here, loudly, instead of quietly installing an unlocked tree: the callers'
# `continue-on-error` + Review then name the BLIND's cause. (No caller passed it, 2026-12-05.)
set -euo pipefail
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/npm/claude-code"
locked=$(node -e 'const l = require(process.argv[1]); process.stdout.write(l.packages["node_modules/@anthropic-ai/claude-code"].version)' "$src/package-lock.json")
want="${1:-}"
if [ -n "$want" ] && [ "$want" != "$locked" ]; then
  echo "::error::claude-code-version '$want' is not the locked $locked (ci_kit/npm/claude-code/package-lock.json): drop the input -- the lock is the version, and Renovate moves it" >&2
  exit 1
fi
dst="${RUNNER_TEMP:?RUNNER_TEMP is unset}/ci-kit-claude-code"
mkdir -p "$dst"
cp "$src/package.json" "$src/package-lock.json" "$dst/"
# STALL-BOUNDED (v1.117.2). `npm ci` has no speed floor and its default fetch-timeout is 5 min PER
# REQUEST, retried twice -- a stalled registry flow on a degraded WAN outlives the review job's own
# deadline, as setup-node's did (ci_kit/node_prefetch.sh). Each attempt is a NEW npm process (new
# connections, so new flows) under a hard `timeout`, npm's own retries off; a failure that is not the
# network (a lockfile error) ends at once. Giving up prints ci_kit/stall_fetch.sh's STALL_WORDS, so
# the failed `setup:` step reads as MACHINERY to ci_kit/redclass, never a verdict on the PR.
# shellcheck source=stall_fetch.sh
. "$(dirname "${BASH_SOURCE[0]}")/stall_fetch.sh"
tries="${CI_KIT_NPM_ATTEMPTS:-3}"
cap="${CI_KIT_NPM_ATTEMPT_SECONDS:-180}"   # a healthy install of the locked tree took under 30 s
net='ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|ERR_SOCKET_TIMEOUT|socket hang up|network|timed out'
log="${RUNNER_TEMP}/ci-kit-claude-code-npm.log"
for i in $(seq 1 "$tries"); do
  rc=0
  timeout --kill-after=10 "$cap" npm ci --prefix "$dst" --no-fund --no-audit \
    --fetch-retries=0 --fetch-timeout=60000 >"$log" 2>&1 || rc=$?
  cat "$log"
  [ "$rc" -eq 0 ] && break
  if [ "$rc" -ne 124 ] && [ "$rc" -ne 137 ] && ! grep -Eqi "$net" "$log"; then
    echo "::error title=claude-code-install::npm ci failed (exit $rc) on something other than the network: see above" >&2
    exit "$rc"
  fi
  echo "::warning title=claude-code-install::attempt $i of $tries: npm ci stalled or lost the network (exit $rc; 124 = past ${cap}s); a new npm process next"
  if [ "$i" -eq "$tries" ]; then
    echo "::error title=claude-code-install::gave up after $tries attempt(s) on the locked Claude Code CLI -- ${STALL_WORDS}"
    exit 1
  fi
done
"$dst/node_modules/.bin/claude" --version
echo "$dst/node_modules/.bin" >> "${GITHUB_PATH:?GITHUB_PATH is unset}"
