#!/usr/bin/env bash
# node_prefetch.sh -- put Node <major> into the runner's tool cache with a STALL BOUND, so the job's
# actions/setup-node step after this one is a tool-cache hit and makes no request.
#
#   CI_KIT_NODE_MAJOR=26 bash "$KIT/ci_kit/node_prefetch.sh"
#
# WHY (v1.117.2). The review gate's sealed `model review` job hung in `Run actions/setup-node` until
# the 45-min JOB timeout cancelled it, twice on 2026-12-11 (a consumer's runs 48729542032, ~39 min;
# 48760002608, 10:06:56-10:51:42Z: "Acquiring 26.15.0 - x64 from https://github.com/actions/
# node-versions/releases/download/..." and nothing after). VM 112 rolls back to a clean disk before
# every job, so its tool cache never holds node and EVERY review downloads it; setup-node has no
# stall timeout (@actions/tool-cache downloadTool), and a step timeout would end in "The action has
# timed out", which reads as a verdict. Each hang held the one sealed runner for 45 minutes, and
# the cancelled job read as the PR's own hang (ci_kit/redclass: a timeout while running steps =
# JUDGMENT), so nothing re-ran it.
#
# WHAT. A cached Node of that major makes NO request (the sealed image bakes one: home-host
# runner/Dockerfile). Otherwise ONE source: nodejs.org/dist (a different CDN from the GitHub release
# CDN whose flows stalled; setup-node falls back to the same tarballs). `latest-v<major>.x/
# SHASUMS256.txt` names the version AND its sha256 in one small read; the tarball is checked against
# it, unpacked, and installed in @actions/tool-cache's layout, which setup-node's tc.find reads for a
# `node-version: <major>` range: <RUNNER_TOOL_CACHE>/node/<ver>/<arch>/bin/node + <arch>.complete.
# Every try is a NEW curl process with a speed floor (ci_kit/stall_fetch.sh).
#
# OUTCOMES. Fail-open by default (setup-node stays the fallback, a `::warning title=node-prefetch::`
# records the stall); CI_KIT_PREFETCH_STRICT=1 (the review job) exits 1 in a `setup:` step whose log
# says the network stalled -- MACHINERY to ci_kit/redclass, rerun by pr_heal -- minutes in, not 45.
# Skips (exit 0, a plain line): not Linux, an arch setup-node would not call x64/arm64, musl, no
# RUNNER_TOOL_CACHE, or the major already cached.
#
# Knobs, for the tests only (tests/test_node_prefetch_must_fire.py): CI_KIT_NODE_DIST (base URL),
# CI_KIT_NODE_SPEED_LIMIT (bytes/s), CI_KIT_NODE_SPEED_TIME / CI_KIT_NODE_MAX_TIME (s),
# CI_KIT_NODE_ATTEMPTS.
set -uo pipefail

kit="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=stall_fetch.sh
. "$kit/ci_kit/stall_fetch.sh"
SF_LIMIT="${CI_KIT_NODE_SPEED_LIMIT:-524288}"
SF_STIME="${CI_KIT_NODE_SPEED_TIME:-10}"
SF_MAXT="${CI_KIT_NODE_MAX_TIME:-120}"   # ~30 MB (.tar.xz) over the floor in under 60 s
sf_init node-prefetch

major="${CI_KIT_NODE_MAJOR:-}"
if ! [[ "$major" =~ ^[0-9]+$ ]]; then
  # a caller error, not the network: loud in both modes
  echo "::error title=node-prefetch::CI_KIT_NODE_MAJOR '$major' is not a major version number (the setup-node node-version it fills)"
  exit 1
fi
[ "${RUNNER_OS:-}" = "Linux" ] || { echo "node-prefetch: skipped on ${RUNNER_OS:-an unknown OS} (Linux only); setup-node installs Node $major"; exit 0; }
case "${RUNNER_ARCH:-}" in
  X64) arch=x64 ;;
  ARM64) arch=arm64 ;;
  *) echo "node-prefetch: skipped on arch '${RUNNER_ARCH:-}'; setup-node installs Node $major"; exit 0 ;;
esac
if compgen -G "/lib/ld-musl-*" >/dev/null || (ldd --version 2>&1 | grep -qi musl); then
  echo "node-prefetch: skipped on musl libc; setup-node installs Node $major"; exit 0
fi
# the binary's name in a variable: the node-tooling detector (tests/_workflow_node.py) reads this
# script's lines, and this script installs Node, it never runs it
exe=node
cache="${RUNNER_TOOL_CACHE:-}"
[ -n "$cache" ] || { echo "node-prefetch: skipped, RUNNER_TOOL_CACHE is unset; setup-node installs Node $major"; exit 0; }
for c in "$cache/node/$major".*/"$arch.complete"; do
  [ -f "$c" ] || continue
  d="${c%.complete}"
  if [ -x "$d/bin/$exe" ]; then
    echo "node-prefetch: Node ${d#"$cache/node/"} already in the tool cache ($d): no request"; exit 0
  fi
done

base="${CI_KIT_NODE_DIST:-https://nodejs.org/dist}"
tries="${CI_KIT_NODE_ATTEMPTS:-3}"
ext=tar.gz
command -v xz >/dev/null 2>&1 && ext=tar.xz   # a third smaller on a slow link
tmp="$(mktemp -d "${RUNNER_TEMP:-/tmp}/node-prefetch.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

ok="" kind=network ver="" file=""
for i in $(seq 1 "$tries"); do
  start=$SECONDS
  rc=0; sf_get "$base/latest-v$major.x/SHASUMS256.txt" "$tmp/sums" || rc=$?
  if [ "$rc" -ne 0 ]; then
    kind=network
    sf_warn "attempt $i of $tries: latest-v$major.x/SHASUMS256.txt stalled or failed after $((SECONDS - start))s (curl $rc); a new connection next"
    continue
  fi
  # the newest v<major> build for this arch, in the format this runner can unpack (gz always can)
  line=$(grep -E "  node-v$major\.[0-9]+\.[0-9]+-linux-$arch\.$ext\$" "$tmp/sums" | head -1)
  [ -n "$line" ] || line=$(grep -E "  node-v$major\.[0-9]+\.[0-9]+-linux-$arch\.tar\.gz\$" "$tmp/sums" | head -1)
  want="${line%% *}" file="${line##* }"
  if ! [[ "$want" =~ ^[0-9a-f]{64}$ ]]; then
    kind=integrity
    sf_warn "attempt $i: latest-v$major.x/SHASUMS256.txt names no linux-$arch tarball"
    continue
  fi
  ver="${file#node-v}"; ver="${ver%%-linux-*}"
  rc=0; sf_get "$base/v$ver/$file" "$tmp/$file" || rc=$?
  if [ "$rc" -ne 0 ]; then
    kind=network
    sf_warn "attempt $i of $tries: $file stalled or failed after $((SECONDS - start))s (curl $rc; 28 = under ${SF_LIMIT} B/s for ${SF_STIME}s or past ${SF_MAXT}s); a new connection next"
    continue
  fi
  got=$(sha256sum "$tmp/$file" | cut -d' ' -f1)
  if [ "$got" = "$want" ]; then ok=1; break; fi
  kind=integrity
  sf_warn "attempt $i: $file sha256 $got is not SHASUMS256.txt's '$want'"
done
if [ -z "$ok" ]; then
  sf_giveup "$kind" "gave up after $tries attempt(s) on Node $major from $base; setup-node fetches it unbounded unless strict"
fi

mkdir -p "$tmp/x"
flag=-xzf; [ "$ext" = tar.xz ] && [ "${file%.tar.xz}" != "$file" ] && flag=-xJf
src="$tmp/x/node-v$ver-linux-$arch"
if ! tar "$flag" - -C "$tmp/x" < "$tmp/$file" || [ ! -x "$src/bin/$exe" ]; then
  sf_giveup integrity "$file did not unpack to node-v$ver-linux-$arch/bin/$exe"
fi
dest="$cache/node/$ver/$arch"
rm -rf "$dest" "$dest.complete"
mkdir -p "$dest"
cp -a "$src/." "$dest/"
touch "$dest.complete"
echo "node-prefetch: Node $ver into the tool cache ($dest) on attempt $i"
