#!/usr/bin/env bash
# npm_prefetch.sh -- put a lockfile's tarballs into npm's cache with a STALL BOUND, so the `npm ci`
# after this one makes no request for them.
#
#   bash "$KIT/ci_kit/npm_prefetch.sh" <package-lock.json>
#
# WHY (v1.118.1). npm has no speed floor and cannot resume: a trickling flow is ridden out to whatever
# cap the caller puts on the process, and the kill throws the bytes away. ci_kit/claude_code_install.sh
# installs one ~196 MB platform tarball, and on 2026-12-12 spent 2 x 190 s that way before a new flow
# did it in 5 s. npm's own knobs do not cover it: --fetch-timeout is an idle timeout (a trickle is not
# idle) and --fetch-retries restarts from byte 0.
#
# WHAT. Every registry tarball in the lock that THIS platform installs (os / cpu / libc, as npm reads
# them) is fetched by curl: under SF_LIMIT B/s for SF_STIME s the connection is dropped and a NEW one
# RESUMES the file, until the deadline. The bytes must match the lock's sha512, then `npm cache add`
# files them in npm's content-addressed cache; `npm ci` looks a tarball up there by that same hash
# before it asks the registry. npm still judges the lock and does the install.
#
# EXIT 0 = every tarball is in the cache; 1 = not filled, said in a `::warning title=npm-prefetch::`.
# Never fatal by itself: the caller's `npm ci` fetches whatever is missing. A package this script did
# not pick costs only that fetch.
#
# Knobs: CI_KIT_NPM_PREFETCH_SECONDS (the whole run's deadline, 150), CI_KIT_NPM_REGISTRY (base URL in
# place of the lock's own host; tests), CI_KIT_NPM_SPEED_LIMIT (bytes/s), CI_KIT_NPM_SPEED_TIME (s).
set -uo pipefail

# shellcheck source=stall_fetch.sh
. "$(dirname "${BASH_SOURCE[0]}")/stall_fetch.sh"
SF_LIMIT="${CI_KIT_NPM_SPEED_LIMIT:-4194304}"   # 4 MB/s: healthy ran 30-45 MB/s; resuming makes a cut cheap
SF_STIME="${CI_KIT_NPM_SPEED_TIME:-5}"
sf_init npm-prefetch
lock="${1:?usage: npm_prefetch.sh <package-lock.json>}"
deadline=$((SECONDS + ${CI_KIT_NPM_PREFETCH_SECONDS:-150}))
tmp="$(mktemp -d "${RUNNER_TEMP:-/tmp}/npm-prefetch.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

# "<url> <sha512 hex>", one line per tarball npm would install here
pick='
const [, file, base] = process.argv;
const lock = JSON.parse(require("fs").readFileSync(file, "utf8"));
const linux = process.platform === "linux";
const libc = linux ? (process.report.getReport().header.glibcVersionRuntime ? "glibc" : "musl") : "";
const fits = (want, have) => !want || (!want.includes("!" + have)
  && (want.every((w) => w.startsWith("!")) || want.includes(have)));
for (const p of Object.values(lock.packages)) {
  const sri = (p.integrity || "").split(" ").find((x) => x.startsWith("sha512-"));
  if (!sri || !(p.resolved || "").startsWith("https:")) continue;
  if (!fits(p.os, process.platform) || !fits(p.cpu, process.arch) || !fits(p.libc, libc)) continue;
  const u = new URL(p.resolved);
  console.log((base || u.origin) + u.pathname, Buffer.from(sri.slice(7), "base64").toString("hex"));
}'
if ! node -e "$pick" "$lock" "${CI_KIT_NPM_REGISTRY:-}" >"$tmp/want"; then
  sf_warn "could not read the tarballs out of $lock; npm ci fetches them itself"
  exit 1
fi

n=0 cuts=0
while read -r url want <&3; do
  n=$((n + 1)); out="$tmp/$n.tgz"; wrong=0
  while :; do
    left=$((deadline - SECONDS))
    if [ "$left" -le 0 ]; then
      sf_warn "gave up on ${url##*/} at the deadline after $cuts cut connection(s); npm ci fetches it itself"
      exit 1
    fi
    # shellcheck disable=SC2034  # read by sf_resume
    SF_MAXT=$left
    rc=0; sf_resume "$url" "$out" || rc=$?
    # judged on the BYTES, not on rc: resuming a file that is already whole answers 416 (curl 22)
    if [ -f "$out" ] && [ "$(sha512sum <"$out" | cut -d' ' -f1)" = "$want" ]; then break; fi
    if [ "$rc" -eq 0 ]; then
      wrong=$((wrong + 1)); rm -f "$out"
      if [ "$wrong" -ge 2 ]; then
        sf_warn "${url##*/} does not match the lock's sha512, twice; npm ci judges it"
        exit 1
      fi
      continue
    fi
    cuts=$((cuts + 1))
    sf_warn "${url##*/}: connection $cuts stalled or failed (curl $rc; 28 = under ${SF_LIMIT} B/s for ${SF_STIME}s); a new one next"
    # 28 = the floor, 18 / 56 / 92 = dropped mid-body: keep the bytes, the next try resumes them. Any
    # other code may be a server that cannot resume (33) or a bad range (22): start clean, not at once.
    case "$rc" in 18 | 28 | 56 | 92) ;; *) rm -f "$out"; sleep 1 ;; esac
  done
  if ! (cd "$tmp" && npm cache add "./$n.tgz" >npm.log 2>&1); then
    cat "$tmp/npm.log"
    sf_warn "npm cache add refused ${url##*/}; npm ci fetches it itself"
    exit 1
  fi
  rm -f "$out"
done 3<"$tmp/want"
echo "npm-prefetch: $n tarball(s) in npm's cache after $cuts cut connection(s), ${SECONDS}s"
