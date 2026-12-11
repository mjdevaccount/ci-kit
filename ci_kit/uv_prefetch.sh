#!/usr/bin/env bash
# uv_prefetch.sh -- put action.yml's pinned uv into the runner's tool cache with a STALL BOUND, so
# the composite's setup-uv step after this one is a tool-cache hit and makes no request.
#
#   bash "$GITHUB_ACTION_PATH/ci_kit/uv_prefetch.sh"
#
# WHY. A runner whose tool cache starts empty every job (the secure pool) downloads uv in every job,
# and neither setup-uv (no stall timeout: src/download/download-version.ts, tc.downloadTool) nor a
# composite step (no `timeout-minutes`) can bound that download. A stalled flow is not an error,
# only slow: on 2026-12-06 about one TCP flow in five to GitHub's release CDN trickled at 10-50 KB/s
# on the house's WAN path (3/16 from a box off the pool; PyPI's Fastly 2/12; Google's CDN 0/12),
# while a NEW flow ran at 30-45 MB/s. 17 MB at that rate outlasted ci-green's job, which was
# cancelled inside setup-uv on two attempts of one run (a consumer's 47618755429), and nothing
# re-fires a workflow_run job: its ci-green sat ~6.5 h behind a green main.
#
# WHAT. curl does the bounding (checked first: setup-uv has no timeout input, uv's own installer
# downloads with no speed floor either): `--speed-limit/--speed-time` abandons a flow that stays
# under the floor, `--max-time` caps one attempt, and every attempt is a NEW curl process -- a new
# connection, so a new flow. The archive is checked against the release's own `.sha256` (the same
# GitHub origin setup-uv's manifest checksum comes from for a version its bundled table lacks, as
# 0.13.13 is absent from v10.4.2's), then installed in @actions/tool-cache's layout, which setup-uv's
# tryGetFromToolCache reads: <RUNNER_TOOL_CACHE>/uv/<ver>/<arch>/{uv,uvx} plus the sibling marker
# <arch>.complete (tc.find needs both; tc.cacheDir writes the same).
#
# FAIL-OPEN, LOUDLY -- unless STRICT. Every outcome exits 0: setup-uv runs next either way and is the
# fallback, exactly as before this step. CI_KIT_PREFETCH_STRICT=1 (the sealed review job, v1.117.2)
# turns giving up into exit 1 there, so setup-uv never gets the unbounded fetch (ci_kit/stall_fetch.sh). A skip prints a plain line; a stalled or failed attempt, a checksum mismatch,
# or giving up prints a `::warning title=uv-prefetch::` annotation -- the run's record that the WAN
# path stalled. Skips: not Linux, an arch setup-uv would not call x86_64/aarch64, a musl libc (setup-uv
# would fetch the musl build, and the cache key does not carry libc), no RUNNER_TOOL_CACHE, or the
# version already cached (the shared pool's uv-tool mount).
#
# Knobs, for the tests only (tests/test_uv_prefetch_must_fire.py): CI_KIT_UV_RELEASES (base URL),
# CI_KIT_UV_SPEED_LIMIT (bytes/s), CI_KIT_UV_SPEED_TIME / CI_KIT_UV_MAX_TIME (s), CI_KIT_UV_ATTEMPTS.
set -uo pipefail

kit="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=stall_fetch.sh
. "$kit/ci_kit/stall_fetch.sh"
SF_LIMIT="${CI_KIT_UV_SPEED_LIMIT:-524288}"   # 512 KB/s: a healthy flow ran 30-45 MB/s, a stalled one 10-50 KB/s
SF_STIME="${CI_KIT_UV_SPEED_TIME:-10}"
SF_MAXT="${CI_KIT_UV_MAX_TIME:-60}"           # a flow over the floor moves 17 MB in under 35 s
sf_init uv-prefetch
warn() { sf_warn "$@"; }
# THE ONE PIN: the `version:` under the Renovate annotation in action.yml (ci-setup-uv keeps every
# setup-uv step on one version, so this is the one setup-uv will look up)
ver=$(sed -n '/# renovate: datasource=github-releases depName=astral-sh\/uv/{n;s/^ *version: *"\([0-9][0-9.]*\)".*/\1/p;q;}' "$kit/action.yml")
if ! [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  warn "no exact uv version under the Renovate annotation in $kit/action.yml ('$ver'); setup-uv fetches it unbounded"
  exit 0
fi

[ "${RUNNER_OS:-}" = "Linux" ] || { echo "uv-prefetch: skipped on ${RUNNER_OS:-an unknown OS} (Linux only); setup-uv installs uv $ver"; exit 0; }
case "${RUNNER_ARCH:-}" in
  X64) arch=x86_64 ;;
  ARM64) arch=aarch64 ;;
  *) echo "uv-prefetch: skipped on arch '${RUNNER_ARCH:-}'; setup-uv installs uv $ver"; exit 0 ;;
esac
if compgen -G "/lib/ld-musl-*" >/dev/null || (ldd --version 2>&1 | grep -qi musl); then
  echo "uv-prefetch: skipped on musl libc; setup-uv installs uv $ver"; exit 0
fi
cache="${RUNNER_TOOL_CACHE:-}"
[ -n "$cache" ] || { echo "uv-prefetch: skipped, RUNNER_TOOL_CACHE is unset; setup-uv installs uv $ver"; exit 0; }
dest="$cache/uv/$ver/$arch"
if [ -f "$dest.complete" ] && [ -x "$dest/uv" ]; then
  echo "uv-prefetch: uv $ver already in the tool cache ($dest)"; exit 0
fi

name="uv-$arch-unknown-linux-gnu"
url="${CI_KIT_UV_RELEASES:-https://github.com/astral-sh/uv/releases/download}/$ver/$name.tar.gz"
limit=$SF_LIMIT stime=$SF_STIME maxt=$SF_MAXT
tries="${CI_KIT_UV_ATTEMPTS:-3}"
tmp="$(mktemp -d "${RUNNER_TEMP:-/tmp}/uv-prefetch.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

fetch() { sf_get "$@"; }  # one attempt, one fresh connection, bounded

ok="" kind=network
for i in $(seq 1 "$tries"); do
  start=$SECONDS
  if fetch "$url" "$tmp/uv.tar.gz"; then
    if fetch "$url.sha256" "$tmp/uv.sha256"; then
      want=$(cut -d' ' -f1 < "$tmp/uv.sha256")
      got=$(sha256sum "$tmp/uv.tar.gz" | cut -d' ' -f1)
      if [[ "$want" =~ ^[0-9a-f]{64}$ ]] && [ "$want" = "$got" ]; then ok=1; break; fi
      kind=integrity
      warn "attempt $i: $name.tar.gz sha256 $got is not the release's '$want'"
    else
      warn "attempt $i: the release's $name.tar.gz.sha256 did not download (curl $?)"
      kind=network
    fi
  else
    rc=$?
    kind=network
    warn "attempt $i of $tries: $name.tar.gz stalled or failed after $((SECONDS - start))s (curl $rc; 28 = under ${limit} B/s for ${stime}s or past ${maxt}s); a new connection next"
  fi
done
if [ -z "$ok" ]; then
  sf_giveup "$kind" "gave up after $tries attempt(s) on uv $ver; setup-uv fetches it unbounded unless strict"
fi

mkdir -p "$tmp/x"
if ! tar -xzf - -C "$tmp/x" < "$tmp/uv.tar.gz" || [ ! -x "$tmp/x/$name/uv" ]; then
  sf_giveup integrity "$name.tar.gz did not unpack to $name/uv; setup-uv fetches uv $ver unless strict"
fi
rm -rf "$dest" "$dest.complete"
mkdir -p "$dest"
cp -p "$tmp/x/$name/"* "$dest/"
touch "$dest.complete"
echo "uv-prefetch: uv $ver into the tool cache ($dest) on attempt $i"
