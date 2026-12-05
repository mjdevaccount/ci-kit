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
npm ci --prefix "$dst" --no-fund --no-audit
"$dst/node_modules/.bin/claude" --version
echo "$dst/node_modules/.bin" >> "${GITHUB_PATH:?GITHUB_PATH is unset}"
