"""gh_get_batch (sh/supervisor.sh) and the memo_prefetch seam that hands it a tick's reads (sh/runs.sh).

ONE `curl --parallel` per wave of reads (2026-12-01): HTTP/2 streams over one TLS connection, where
v1.83.0 paid one process and one handshake per URL. Each read keeps gh_get's contract: the
conditional GET (If-None-Match from the ETag cache; a 304 answers from it), one API_LOG line, one
named stderr line per failed read, and a missing body file = could not read. Held both ways here,
on the PACKAGED functions, against a stub `curl` that reads the `-K` config the way curl does
(sets split by `next`, quoted values with \\" and \\\\ escapes) and answers from a fixture map.

Real bash, a stub `curl` function. A missing bash FAILS in CI (`$CI` set) and skips only on a
workstation without it.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile

import pytest
from _supervisor_sh import sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
RUNS = SH_DIR / "runs.sh"


def _bash() -> str:
    bash = shutil.which("bash")  # resolved: a bare "bash" on Windows is System32's WSL launcher
    if bash is None:
        if os.environ.get("CI"):
            pytest.fail("bash must be on PATH: the supervisor's reads cannot be run")
        pytest.skip("bash not on PATH (workstation)")
    return bash


# curl as gh_get_batch calls it: `-sS --parallel --parallel-max N --variable %TOKEN -K cfg`. Answers
# each set from FX[url] = "<code> <etag> <body>" ("-" = no ETag); a set whose If-None-Match equals
# the fixture's ETag gets 304 and no body file, as GitHub and curl do. A url in SILENT gets no -w
# line at all (curl died before reporting it). Records argv, and whether TOKEN reached its env.
CURL = r"""
declare -A FX=() SILENT=()
curl() {
  local cfg="" a
  for a in "$@"; do [ "${prev:-}" = -K ] && cfg="$a"; prev="$a"; done
  printf '%s\n' "$*" > "${T}/argv"; printf '%s\n' "${TOKEN:-}" > "${T}/env_token"
  cp "${cfg}" "${T}/cfg.seen"
  local n=0 url="" out="" inm="" w="" key val
  _emit() {
    [ -n "${url}" ] || return 0
    local path="${url#https://api.example}" code etag body
    if [ -n "${SILENT[$path]+set}" ]; then n=$((n + 1)); return 0; fi
    local miss="404 - {}"
    read -r code etag body <<<"${FX[$path]:-$miss}"
    [ "${etag}" = - ] && etag=""
    if [ "${code}" = 200 ] && [ -n "${inm}" ] && [ "${inm}" = "${etag}" ]; then code=304; fi
    [ "${code}" = 200 ] && printf '%s' "${body}" > "${out}"
    local o="${w//\\n/$'\n'}"
    o="${o//%\{urlnum\}/$n}"; o="${o//%\{http_code\}/$code}"; o="${o//%\{num_retries\}/0}"
    o="${o//%header\{etag\}/$etag}"; o="${o//%header\{x-ratelimit-remaining\}/4999}"
    o="${o//%header\{x-ratelimit-limit\}/5000}"
    printf '%s' "${o}"
    n=$((n + 1)); url=""; out=""; inm=""
  }
  while IFS= read -r line; do
    [ "${line}" = next ] && { _emit; continue; }
    key="${line%% = *}"; val="${line#* = }"
    if [[ "${val}" == \"*\" ]]; then val="${val:1:${#val}-2}"; val="${val//\\\"/\"}"; val="${val//\\\\/\\}"; fi
    case "${key}" in
      url) url="${val}" ;; output) out="${val}" ;; write-out) w="${val}" ;;
      header) [[ "${val}" == If-None-Match:* ]] && inm="${val#If-None-Match: }" ;;
    esac
  done < "${cfg}"
  _emit
  return 0
}
gh_auth_fresh() { :; }
CURL_CONNECT=(--connect-timeout 5); CURL_RETRY=(--retry 2 --retry-delay 1 --retry-max-time 30)
TOKEN=s3cr3t-tok; API=https://api.example; MEMO_PAR=8
"""


def _run(body: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        t = td.replace("\\", "/")
        script = (
            "set -uo pipefail\n"
            f"T={shlex.quote(t)}; ETAG_DIR=$T/etag; API_LOG=$ETAG_DIR/tick.log; mkdir -p $ETAG_DIR\n"
            + CURL
            + sh_function("gh_get_batch", SUP)
            + "\n"
            + body
        )
        return _exec(script, td)


def _exec(script: str, td: str) -> subprocess.CompletedProcess:
    # a file, not `bash -c`: Windows argv quoting mangles the stub's \" escapes
    path = os.path.join(td, "t.sh")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(script)
    return subprocess.run([_bash(), path.replace("\\", "/")], capture_output=True, text=True, check=False)


def test_a_wave_reads_every_url_and_a_second_wave_answers_304_from_the_cache():
    r = _run(r"""
FX[/a]='200 W/"e-a" {"a":1}'; FX[/b]='200 - {"b":2}'
d=$(mktemp -d); gh_get_batch "$d" /a /b
echo "w1 $(cat $d/0) $(cat $d/1)"
d2=$(mktemp -d); gh_get_batch "$d2" /a /b
echo "w2 $(cat $d2/0) $(cat $d2/1)"
grep -c 'If-None-Match: W/\\"e-a\\"' "$T/cfg.seen"
grep -c 'If-None-Match' "$T/cfg.seen"
tr '\n' ',' < "$API_LOG"; echo
""")
    assert r.returncode == 0, r.stderr
    out = r.stdout.splitlines()
    assert out[0] == 'w1 {"a":1} {"b":2}'
    # /a carried its ETag (quoted, escaped) and got 304 from the cache; /b had no ETag to send
    assert out[1] == 'w2 {"a":1} {"b":2}'
    assert out[2:4] == ["1", "1"]
    assert out[4] == "200 4999 0 5000,200 4999 0 5000,304 4999 0 5000,200 4999 0 5000,"
    assert r.stderr == ""


def test_a_failed_read_has_no_body_is_named_and_drops_its_etag():
    r = _run(r"""
FX[/ok]='200 E1 {"ok":1}'; FX[/gone]='200 E2 {"g":1}'
d=$(mktemp -d); gh_get_batch "$d" /ok /gone
FX[/gone]='404 - {}'
d=$(mktemp -d); gh_get_batch "$d" /ok /gone
[ -f $d/0 ] && echo ok-read; [ -f $d/1 ] && echo gone-read || echo gone-missing
ls "$ETAG_DIR" | grep -c '\.etag$'
""")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["ok-read", "gone-missing", "1"]
    assert "GET /gone: 404 after 0 retries" in r.stderr


def test_a_read_curl_never_reported_is_a_named_failure():
    r = _run(r"""
FX[/a]='200 - {"a":1}'; FX[/b]='200 - {"b":1}'; SILENT[/b]=1
d=$(mktemp -d); gh_get_batch "$d" /a /b
[ -f $d/1 ] && echo b-read || echo b-missing
grep -c '^000 ' "$API_LOG"
""")
    assert r.stdout.split() == ["b-missing", "1"]
    assert "GET /b: no answer from the batch read" in r.stderr


def test_the_token_reaches_curl_by_env_never_the_config_or_argv():
    r = _run(r"""
FX[/a]='200 - {}'
d=$(mktemp -d); gh_get_batch "$d" /a
grep -c 's3cr3t-tok' "$T/cfg.seen"; grep -c 's3cr3t-tok' "$T/argv"
cat "$T/env_token"; cat "$T/argv"
""")
    out = r.stdout.splitlines()
    assert out[:2] == ["0", "0"]  # neither the config file nor argv holds the token
    assert out[2] == "s3cr3t-tok"  # curl's own environment does
    assert "--parallel" in out[3] and "--parallel-max 8" in out[3] and "--variable %TOKEN" in out[3]


def test_the_token_header_is_expanded_not_written():
    r = _run(r"""
FX[/a]='200 - {}'
d=$(mktemp -d); gh_get_batch "$d" /a
grep -c 'expand-header = "Authorization: Bearer {{TOKEN}}"' "$T/cfg.seen"
""")
    assert r.stdout.split() == ["1"]


# ---- the seam: memo_prefetch hands the wave to gh_get_batch when the caller defines it ----------

_SEAM = r"""
set -uo pipefail
CALLS=$(mktemp); BATCH=$(mktemp)
gh_get() { echo "$1" >> "$CALLS"; printf '{"via":"gh_get"}'; }
gh_get_batch() {
  local dir="$1" i=0 p; shift
  echo "$#" >> "$BATCH"
  for p in "$@"; do [[ "$p" == *bad* ]] || printf '{"via":"batch","p":"%s"}' "$p" > "$dir/$i"; i=$((i + 1)); done
}
"""


def _seam(body: str, par: int = 8) -> str:
    script = f". {shlex.quote(RUNS.as_posix())}\nMEMO_PAR={par}\n" + _SEAM + body
    with tempfile.TemporaryDirectory() as td:
        r = _exec(script, td)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_memo_prefetch_hands_one_deduplicated_wave_to_gh_get_batch():
    out = _seam("""
MEMO[/pre]=held
memo_prefetch /a /b /a /pre /bad
memo_get /b && echo "b=${MEMO[/b]}"
memo_get /bad || echo bad-failed
echo "batches $(wc -l < "$BATCH") urls $(cat "$BATCH") gh_get $(wc -l < "$CALLS")"
""")
    assert out.split() == ['b={"via":"batch","p":"/b"}', "bad-failed", "batches", "1", "urls", "3", "gh_get", "0"]


def test_memo_par_1_still_reads_serially_through_gh_get():
    out = _seam(
        """
memo_prefetch /a /b
echo "batches $(wc -l < "$BATCH") gh_get $(wc -l < "$CALLS")"
""",
        par=1,
    )
    assert out.split() == ["batches", "0", "gh_get", "2"]


def test_each_read_carries_gh_gets_own_options_and_retries_on_any_error():
    """From CURL_CONNECT/CURL_RETRY (never a copy that drifts), plus retry-all-errors: one shared
    HTTP/2 connection reset fails every read in flight with an error --retry alone skips."""
    r = _run(r"""
CURL_RETRY=(--retry 7 --retry-delay 3 --retry-max-time 41)
FX[/a]='200 - {}'; FX[/b]='200 - {}'
d=$(mktemp -d); gh_get_batch "$d" /a /b
for o in 'connect-timeout = 5' 'retry = 7' 'retry-delay = 3' 'retry-max-time = 41' retry-all-errors; do
  printf '%s=%s\n' "$o" "$(grep -cx -- "$o" "$T/cfg.seen")"
done
""")
    assert r.stdout.split("\n")[:5] == [
        "connect-timeout = 5=2",
        "retry = 7=2",
        "retry-delay = 3=2",
        "retry-max-time = 41=2",
        "retry-all-errors=2",
    ]


@pytest.mark.parametrize(
    ("help_text", "par", "batch_left", "says"),
    [
        ("--variable <[%]name=text/@file>", "8", True, False),
        ("--url <url>", "8", False, True),  # curl < 8.3: the per-URL fan-out, said once
        ("--url <url>", "1", True, False),  # serial reads never batch: nothing to check
    ],
)
def test_a_curl_without_variable_unsets_the_batch_and_says_so(help_text, par, batch_left, says):
    script = (
        "set -uo pipefail\n"
        + f"MEMO_PAR={par}\n"
        + f"curl() {{ printf '%s\\n' {shlex.quote(help_text)}; }}\n"
        + sh_function("gh_get_batch", SUP)
        + "\n"
        + sh_function("gh_batch_check", SUP)
        + "\n"
        + "gh_batch_check\ndeclare -F gh_get_batch >/dev/null && echo kept || echo unset\n"
    )
    with tempfile.TemporaryDirectory() as td:
        r = _exec(script, td)
    assert r.stdout.strip() == ("kept" if batch_left else "unset")
    assert ("curl has no --variable" in r.stderr) is says


def test_the_supervisor_runs_the_check_at_start():
    assert "\ngh_batch_check\n" in SUP
