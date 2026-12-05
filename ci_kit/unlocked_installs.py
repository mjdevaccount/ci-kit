"""ci-unlocked-installs: a package install that does not resolve from a lock may not GROW.

WHY. A manifest of direct pins (`fastapi==X` in a requirements.txt) is not a lock: every
transitive dependency floats to whatever the index serves at install time. On 2026-12-04 a
transitive release published at 17:20Z broke every route of a service whose box venv was rebuilt
that evening from such a file -- with Renovate and its `minimumReleaseAge` in place, because an
unlocked install never asks Renovate anything. A lock (`--generate-hashes`, installed with
`--require-hashes`) is what puts each transitive version behind the update bot and its age gate.

THE ENGINE IS OPENSSF SCORECARD, NOT A NEW PARSER (integrate before writing). Scorecard's
Pinned-Dependencies probe (`pinsDependencies`) already parses shell, Dockerfile RUN and workflow
`run:` steps and judges pip / npm / go / nuget / choco installs: `pip install -r <file>` without
`--require-hashes`, a bare `pip install pkg`, `pip install pkg==v` (no hash), `npm install`,
`npm install -g pkg@v` all fail it; `pip install --require-hashes -r lock`, a local `.whl`, and
`npm ci` pass. Its binary comes through `release_bin` (version AND sha256 pinned, cached,
retried), run as `scorecard --local . --probes pinsDependencies --format probe` -- no token.
hadolint DL3013/DL3016 was checked and rejected: Dockerfile only, and it treats
`pip install -r requirements.txt` as pinned (the shape that broke). zizmor has no install audit.

THE KIT ADDS ONLY WHAT SCORECARD WAS SEEN TO MISS (scorecard 5.7.0, planted fixtures, 2026-12-04):
  uv-pip        `uv pip install` / `uv pip sync` without `--require-hashes` (uv global options
                before the subcommand are read: `uv -q pip install`)
  uv-sync       `uv sync` without `--frozen` / `--locked` / `--check` (it re-locks a stale uv.lock
                silently); covered by `UV_LOCKED=1 uv sync`, by an EARLIER `export UV_LOCKED=1` /
                `ENV` / `$env:` statement in the same file, or a workflow's top-level `env:`
  tool-install  `uv tool install X`, `pipx install X` (transitive deps resolve unlocked)
  pip, npm      the same judgement as Scorecard's, in files Scorecard never reads (`.ps1`,
                `.psm1`, Makefiles, justfiles, Containerfiles), and a quoted-path pip
                (`"$venv/bin/pip" install`) anywhere; and in the files Scorecard DOES read, a pip /
                npm behind a process wrapper (`timeout 45 pip install x`, `sudo -E pip install`,
                `env K=V nice -n 5 npm install`): Scorecard judges an installer only as the
                command word, so behind `timeout` it saw nothing (planted 2026-12-05: wrapping a
                workflow's pip lines in a retry clock dropped the file's count). Deduped against
                Scorecard one for one, so a wrapper it does read is not counted twice.
  lock-header   a tracked `requirements.lock` whose header Renovate's pip-compile manager cannot
                re-run (no `--generate-hashes`, no `--output-file=`, a `-o` short flag, a
                `--python-platform`) or that holds no hashes. Renovate SKIPS such a file with a
                log WARN only, so the lock goes stale while every check stays green.
  unparsed      Scorecard's located "Error" (a string it tried to read as nested shell and could
                not) whose text names an installer: not judged, so not clean. One naming no
                installer (SQL for psql, python -c) is counted on stderr, not a finding. In
                a shell file `bash -n` also rejects, the finding names bash's line and error
                (NOT VALID SHELL): the script is broken, not the tool.
A kit command word INSIDE a quoted string is data (`echo "uv sync failed"`) unless it sits at a
command position of that string (`ssh h "cd x && uv sync"`, `bash -c 'uv sync'`, `"$(uv sync)"`):
see `runs_here`. A Dockerfile exec-form `RUN [...]` is read as its command.
Scorecard's one observed false positive is dropped: `dotnet restore -p:RestoreLockedMode=true` is
a locked restore (5.7.0 accepts only the `--locked-mode` spelling).

SCORECARD ON WINDOWS IS BLIND, so the gate refuses there (exit 2): an absolute `--local` path fails
with "path escapes from parent" and a relative one silently drops every `.github/workflows`
finding. And as a standing guard, per file: a workflow holding a remote `uses:` (any step shape,
or a job-level reusable) that the probe output does not name was not read -- exit 2, not clean.

SCORECARD WALKS THE FILESYSTEM; the gate does not let it. Only `git ls-files` (regular files,
under 2 MB) is copied to a temp dir and scanned, so an untracked file never counts and CI and a
laptop see the same tree.

NOT COVERED (named so nobody assumes otherwise): `uv run` (it also re-locks a stale uv.lock --
set UV_LOCKED=1 job-wide), unversioned `uvx tool`, yarn / pnpm / bun, a command assembled in a
string variable (`$args = "-m pip install x"`), curl-pipe-sh (Scorecard's downloadThenRun, outside
this gate), `.cmd` / `.bat`, pip / npm under `testdata/` or in `Dockerfile.exec` (Scorecard 5.7.0
skips both), and a box venv rebuilt BY HAND from an unlocked file -- no lint sees a command nobody
committed; that one is the runtime check's to catch (an outside probe of the live service).

RATCHET. One `path|kind` row per file and kind, a count (`RatchetCount`): a new row or a grown
count fails, a looser row fails until re-frozen (`--write`), `--slack-ok REASON` waives that.
The baseline's own leading `#` block (owner, fix plan per row) survives a re-freeze.
  ci-unlocked-installs [--baseline ci/unlocked-installs-baseline.txt] [--write] [--slack-ok REASON]
                       [--exempt-prefix PREFIX ...] [--root DIR] [--selftest]
Exit 0 clean, 1 a new or grown unlocked install, 2 could not look (no binary, Windows, Scorecard
failed or read no workflow, a file that will not decode).
"""

from __future__ import annotations

import collections
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass

from ci_kit import declared_literal, discover, release_bin, site_lint
from ci_kit.ratchet import RatchetCount, kept_header

GATE = "unlocked-installs"
# renovate: datasource=github-releases depName=ossf/scorecard
SCORECARD_VERSION = "5.7.0"
#: sha256 of each release tarball, from the release's own scorecard_checksums.txt (2026-12-04).
#: No Windows row on purpose: that build is blind (module doc), so Windows is exit 2 by name.
SCORECARD = release_bin.Pin(
    name="scorecard", version=SCORECARD_VERSION, env="CI_KIT_SCORECARD",
    url="https://github.com/ossf/scorecard/releases/download/v{v}/scorecard_{v}_{asset}.tar.gz",
    assets={"darwin-arm64": "darwin_arm64", "darwin-x64": "darwin_amd64",
            "linux-arm64": "linux_arm64", "linux-x64": "linux_amd64"},
    sha256={
        "darwin-arm64": "5b9d68508787a16edadabc9559743d0ef8388b730dbccaaf3052788947050202",
        "darwin-x64": "d996794804b497d8bb267b8e7c6d5d91416437218cfbae97ecf85c7030c103dc",
        "linux-arm64": "4e1e472e629689aff5877ddf160e3df0d0bc9a94694342d91b17a5f3f83581e2",
        "linux-x64": "3b08ec0a8681806c3e744ec9210742a502c7d66f06f25523b70f7128738235d3",
    },
)
PROBE = "pinsDependencies"
#: Scorecard dependencyType -> the kind this gate reports. GitHubAction / containerImage /
#: downloadThenRun are Scorecard's other pinning questions, not package installs: left out.
SCORECARD_KINDS = {"pipCommand": "pip", "npmCommand": "npm", "goCommand": "go",
                   "nugetCommand": "nuget", "chocoCommand": "choco"}
OUTCOMES = frozenset({"True", "False", "NotApplicable", "NotAvailable"})  # else: did not look
UNPARSED = "unparsed"  # a located Scorecard "Error" whose text names an installer: not judged
_INSTALLER = re.compile(r"\b(?:pip3?|npm|uv|pipx|yarn|pnpm|go|dotnet|nuget|choco)\b.*\b(?:install|add|sync|restore|get)\b")
# Scorecard 5.7.0 accepts only `--locked-mode`; the MSBuild property spelling is the same locked restore.
_NUGET_LOCKED = re.compile(r"RestoreLockedMode=true\b", re.IGNORECASE)
MAX_BYTES = 2_000_000
TIMEOUT_S = 600  # under the reusable job's 25 minutes, so a hang exits 2 here, not as a job kill
HEADER = (
    "# unlocked-installs baseline: per file and kind, installs that do not resolve from a lock.\n"
    "# SHRINK-ONLY (`ci-unlocked-installs`): a new row or a grown count fails CI. Re-freeze: --write.\n"
    "# Each row needs an OWNER and a FIX here (`# OWNER path|kind: who -- the plan`), or a reason it is\n"
    "# intentional (a compatibility matrix that must resolve fresh). The fix: a lock with hashes\n"
    "# (`uv pip compile --universal --generate-hashes --output-file=requirements.lock requirements.in`)\n"
    "# installed with `pip install --require-hashes --no-deps -r requirements.lock`; `npm ci`; `uv sync --locked`.\n"
)
ADVICE = (
    "pip: compile a lock (`uv pip compile --universal --generate-hashes --python-version=X.Y "
    "--output-file=requirements.lock requirements.in`) and install it with "
    "`--require-hashes --no-deps -r requirements.lock`; Renovate's pip-compile manager keeps it fresh.",
    "npm: commit package-lock.json and run `npm ci` (a global tool: give it a package.json + lock of its own).",
    "uv: `uv sync --locked` (or --frozen); `uv pip install --require-hashes -r <lock>`.",
    "Intentional (a lowest-direct or published-wheel matrix)? Baseline it with --write and say why in the header.",
)


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    kind: str
    text: str
    source: str  # "scorecard" or "kit"

    @property
    def key(self) -> str:
        return f"{self.path}|{self.kind}"


# --------------------------------------------------------------------------- kit line rules
_B = r"(?<![\w.$/-])"  # a command word starts the token (not `myuv`, not `$uv`, not `./uv`)
# uv's global options may sit before the subcommand (`uv --directory x sync`, `uv -q pip install`);
# the ones taking a value are named so the value is not read as the subcommand.
_UV = (r"uv(?:\s+(?:(?:--directory|--project|--cache-dir|--config-file|--color|--python|-p|"
       r"--python-preference|--allow-insecure-host|--index-url|--default-index)(?:=\S+|\s+\S+)"
       r"|--?[A-Za-z][\w-]*))*\s+")
UV_PIP = re.compile(_B + _UV + r"pip\s+(?:install|sync)\b")
UV_SYNC = re.compile(_B + _UV + r"sync\b")
UV_SYNC_OK = re.compile(r"--(?:frozen|locked|check)\b")
#: `UV_LOCKED=1` / `export UV_FROZEN=true` / `$env:UV_LOCKED = '1'` / `ENV UV_LOCKED=1` -- as a
#: statement of its own it covers every LATER line of the file; as a prefix it covers its command.
UV_ENV = r"\bUV_(?:FROZEN|LOCKED)\s*[:=]\s*[\"']?(?:1|true)\b[\"']?"
UV_ENV_PREFIX = re.compile(UV_ENV + r"\s+$", re.IGNORECASE)
UV_ENV_STMT = re.compile(r"^\s*(?:export\s+|ENV\s+|\$env:)?" + UV_ENV + r"\s*$", re.IGNORECASE)
#: a workflow's TOP-LEVEL `env:` child (indent 2). A job- or step-level one is not honoured:
#: telling which steps it covers needs a YAML parser this zero-dependency gate does not carry.
UV_ENV_WORKFLOW = re.compile(r"^ {2}UV_(?:FROZEN|LOCKED):\s*[\"']?(?:1|true)\b", re.IGNORECASE)
TOOL = re.compile(_B + r"(?:" + _UV + r"tool\s+install|pipx\s+install)\b")
_PIPV = r"pip(?:3(?:\.\d+)?)?(?:\.exe)?"  # pip, pip3, pip3.12, pip.exe
PIP = re.compile(r"(?<![\w.$-])(?:" + _PIPV + r"|-m\s+pip)\s+install\b")
QUOTED_PIP = re.compile(r"[\"'][^\"'\s]*[/\\]" + _PIPV + r"[\"']\s+install\b")
NPM = re.compile(_B + r"npm(?:\.cmd)?\s+(?:install|i|add)\b")
#: A process wrapper that runs its arguments as the command (`timeout 45 pip install x`), stacked or
#: not, with its options, an option's value, a duration and `VAR=val` words between it and the
#: installer. Scorecard 5.7.0 reads an installer only as the command word, so these hide it there.
#: An option's separate value may NOT itself read as a duration or a `VAR=val`: `-k 5` would
#: otherwise parse two ways (one token, or `-k` + a duration), and a line of n such pairs with no
#: installer backtracked 2^n paths (22 pairs: 4 s; review of v1.105.1).
_WRAP = (r"(?:(?:/\S*/)?(?:timeout|sudo|doas|env|nice|ionice|nohup|setsid|stdbuf|time|chronic)"
         r"(?:\s+(?:-[A-Za-z]\s+(?!\d+(?:\.\d+)?[smhd]?(?:\s|$)|[A-Za-z_]\w*=)[^-\s]\S*"
         r"|-\S+|[A-Za-z_]\w*=\S*|\d+(?:\.\d+)?[smhd]?))*\s+)+")
WRAPPED_PIP = re.compile(_B + _WRAP + r"(?:(?:\S*/)?python[\d.]*(?:\.exe)?\s+-m\s+pip|(?:\S*/)?" + _PIPV
                         + r")\s+install\b")
WRAPPED_NPM = re.compile(_B + _WRAP + r"npm(?:\.cmd)?\s+(?:install|i|add)\b")
UV_BEFORE = re.compile(r"\b" + _UV + r"$")
#: A quoted string handed to one of these is a message or a pattern, not a command.
_DATA_CMDS = re.compile(
    r"^(?:echo|printf|print|say|Write-\w+|throw|die|log\w*|warn\w*|err\w*|fail\w*|info|notice|"
    r"grep|egrep|rg|Select-String|::\w+)$", re.IGNORECASE)
_SEP_END = re.compile(r"(?:&&|\|\||[;|(]|\$\()\s*$")
#: where the statement holding a quoted string starts: a list operator, or a block / group bracket
#: (`if (...) { throw "..."`, `( echo "..." )`, a `case` arm `x) echo "..."`)
_STMT_SPLIT = re.compile(r"&&|\|\||[;|{}()]")
#: a compound-command keyword that heads a statement before its command word (`then echo "..."`)
_STMT_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!"})
_YAML_KEY = re.compile(r"^\s*(?:-\s+)?([A-Za-z_][\w.-]*):(?:\s|$)")
_CMD_END = re.compile(r"&&|\|\||[;|)]")
_VALUE_OPTS = frozenset({
    "-i", "--index-url", "--extra-index-url", "-t", "--target", "--prefix", "--root", "-f",
    "--find-links", "--python-version", "--platform", "--implementation", "--abi", "--progress-bar",
    "--upgrade-strategy", "--cache-dir", "--log", "--proxy", "--retries", "--timeout",
    "--trusted-host", "--cert", "--client-cert", "--src", "--report", "-C", "--config-settings",
    "--global-option", "--python", "-p",
})
_UNLOCKED_OPTS = frozenset({"-r", "--requirement", "-c", "--constraint", "-e", "--editable"})


def pip_unlocked(rest: str) -> bool:
    """Scorecard's pip judgement (observed, 5.7.0): pinned only with `--require-hashes`, or when
    every package argument is a local `.whl`. `-r` / `-c` / `-e` / a name / `.` all resolve fresh."""
    toks = [t.strip("\"'") for t in _CMD_END.split(rest, 1)[0].split()]
    if any(t == "--require-hashes" or t.startswith("--require-hashes=") for t in toks):
        return False
    positional: list[str] = []
    skip = False
    for t in toks:
        if skip:
            skip = False
            continue
        name = t.split("=", 1)[0]
        if name in _UNLOCKED_OPTS:
            return True
        if name in _VALUE_OPTS:
            skip = "=" not in t
            continue
        if not t.startswith("-"):
            positional.append(t)
    return not positional or not all(p.endswith(".whl") for p in positional)


def file_kind(rel: str, head: str = "") -> str | None:
    """Which kit rules a tracked file gets: 'ps' (PowerShell), 'make' (Makefile, justfile),
    'unread' (a shell file Scorecard never opens: Containerfile), 'shell' (sh, Dockerfile, YAML), or
    None (not read). An extensionless file counts as shell when its shebang says so. 'ps', 'make'
    and 'unread' get the pip / npm rules too, because Scorecard judges nothing in them."""
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    ext = "." + low.rsplit(".", 1)[1] if "." in low else ""
    if ext in (".ps1", ".psm1"):
        return "ps"
    if low in ("makefile", "gnumakefile", "justfile", ".justfile") or ext in (".mk", ".just"):
        return "make"
    if low.startswith("containerfile") or ext == ".containerfile":
        return "unread"
    if (low.startswith("dockerfile") or ext in (".dockerfile", ".sh", ".bash", ".zsh", ".ksh",
                                                ".yml", ".yaml")):
        return "shell"
    if not ext and head.startswith("#!") and re.search(r"\b(?:ba|z|k|da)?sh\b", head.splitlines()[0]):
        return "shell"
    return None


def _cut_comment(line: str, escape: str) -> str:
    """Cut a trailing ` # comment` that sits OUTSIDE quotes (`echo "a # b"` keeps its string)."""
    inside = quoted_mask(line, escape)
    for m in re.finditer(r"\s#(?![{>])", line):
        if not inside[m.start() + 1]:
            return line[: m.start()]
    return line


def logical_lines(text: str, cont: str) -> list[tuple[int, str]]:
    """(first physical line, joined text) per command: `cont` continuations joined, comment lines
    and PowerShell `<# #>` blocks dropped, a trailing ` # comment` outside quotes cut."""
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    in_block = False
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        s = line.lstrip()
        if in_block:
            in_block = "#>" not in s
            continue
        if cont == "`" and s.startswith("<#"):
            in_block = "#>" not in s[2:]
            continue
        if s.startswith("#"):
            continue
        line = _cut_comment(line, cont)
        if not buf:
            start = n
        if line.endswith(cont):
            buf.append(line[: -len(cont)])
            continue
        buf.append(line)
        out.append((start, " ".join(buf)))
        buf = []
    if buf:
        out.append((start, " ".join(buf)))
    return out


_EXEC_RUN = re.compile(r"^\s*RUN\s+(\[.*\])\s*$", re.IGNORECASE)


def _command_text(cmd: str, fk: str, rel: str) -> str | None:
    """The command a logical line runs, or None when the line is data: a Dockerfile exec-form
    `RUN ["uv", "sync"]` becomes `uv sync`; a YAML key other than `run:` (a step `name:`, an `env:`
    value) is data; a Makefile / justfile recipe loses its `@` `-` `+` prefixes."""
    low = rel.rsplit("/", 1)[-1].lower()
    if low.startswith(("dockerfile", "containerfile")) or low.endswith((".dockerfile", ".containerfile")):
        if m := _EXEC_RUN.match(cmd):
            try:
                argv = json.loads(m.group(1))
            except ValueError:
                return cmd
            if isinstance(argv, list):
                return " ".join(str(a) for a in argv)
    if low.endswith((".yml", ".yaml")) and (m := _YAML_KEY.match(cmd)):
        if m.group(1) != "run":
            return None
        return cmd[m.end():]
    if fk == "make":
        return re.sub(r"^\s*[@+-]+", "", cmd)
    return cmd


def kit_sites(text: str, rel: str) -> list[Site]:
    """The kit's own findings in one file (module doc: the shapes Scorecard was seen to miss)."""
    fk = file_kind(rel, text[:200])
    if fk is None:
        return []
    yaml = rel.lower().endswith((".yml", ".yaml"))
    env_locked = yaml and any(UV_ENV_WORKFLOW.match(ln) for ln in text.splitlines())
    sites: list[Site] = []
    for line, raw in logical_lines(text, "`" if fk == "ps" else "\\"):
        if not yaml and UV_ENV_STMT.match(raw):
            env_locked = True  # this file's LATER lines run with uv locked
            continue
        cmd = _command_text(raw, fk, rel)
        if cmd is None:
            continue
        sites += [Site(rel, line, k, cmd.strip()[:160], "kit") for k in _cmd_kinds(cmd, fk, env_locked)]
    return sites


def quoted_mask(cmd: str, escape: str) -> list[bool]:
    """Per character: is it INSIDE a quoted string? A command word there is data (an echo, an
    error message), not a command. `'...'` takes no escapes; `"..."` takes `escape`."""
    inside = [False] * len(cmd)
    quote = ""
    i = 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            inside[i] = True
            if c == escape and quote == '"' and i + 1 < len(cmd):
                inside[i + 1] = True
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        i += 1
    return inside


def _quote_start(cmd: str, inside: list[bool], i: int) -> int:
    """Index of the opening quote of the quoted string holding position `i`."""
    j = i
    while j > 0 and inside[j - 1]:
        j -= 1
    return j - 1 if j > 0 else 0


def runs_here(cmd: str, inside: list[bool], i: int) -> bool:
    """Is the command word at `i` RUN? Outside quotes, yes. Inside a quoted string, only at a
    command position of that string (its start, or after `&&` `||` `;` `|` `(` `$(`): the string is
    handed to a shell (`ssh h "cd x && uv sync"`, `bash -c 'uv sync'`, YAML `run: "uv sync"`) --
    unless it is the argument of a message or pattern command (`echo`, `Write-Host`, `grep`, `-m`)
    or an assignment (`msg="uv sync failed"`). A `$(` right before it runs in any string."""
    if not inside[i]:
        return True
    q = _quote_start(cmd, inside, i)
    within = cmd[q + 1: i]
    if re.search(r"\$\(\s*$", within):
        return True
    if within.strip() and not _SEP_END.search(within):
        return False
    before = cmd[:q].rstrip()
    if before.endswith(("=", "-m", "--message")):
        return False
    # the command word of the statement the string belongs to: after its last list operator or
    # block bracket, past any compound keyword (1.106.0: `if ($rc) { throw "uv sync failed" }` read
    # `if` as the command and counted the message; so did `...; then echo "uv sync failed"`)
    segment = _STMT_SPLIT.split(before)[-1].split()
    while segment and segment[0] in _STMT_KEYWORDS:
        segment = segment[1:]
    return not (segment and _DATA_CMDS.match(segment[0].lstrip("@&")))


def _cmd_kinds(cmd: str, fk: str, env_locked: bool) -> list[str]:
    """One kind per unlocked install in one logical command line (`runs_here` decides whether a
    match inside a quoted string is a command; a quoted-path pip starts AT its opening quote)."""
    inside = quoted_mask(cmd, "`" if fk == "ps" else "\\")

    def hits(rx: re.Pattern[str]) -> list[re.Match[str]]:
        return [m for m in rx.finditer(cmd) if runs_here(cmd, inside, m.start())]

    def locked_env(m: re.Match[str]) -> bool:
        return env_locked or bool(UV_ENV_PREFIX.search(cmd[: m.start()]))

    kinds = ["uv-pip" for m in hits(UV_PIP) if pip_unlocked(cmd[m.end():])]
    kinds += ["uv-sync" for m in hits(UV_SYNC)
              if not locked_env(m) and not UV_SYNC_OK.search(_CMD_END.split(cmd[m.end():], 1)[0])]
    kinds += ["tool-install" for _ in hits(TOOL)]
    kinds += ["pip" for m in hits(QUOTED_PIP) if pip_unlocked(cmd[m.end():])]
    if fk == "shell":
        # Scorecard reads these files but not an installer behind a wrapper; in the files it never
        # reads (below) PIP / NPM already match anywhere on the line, so this would count twice there
        kinds += ["pip" for m in hits(WRAPPED_PIP) if pip_unlocked(cmd[m.end():])]
        kinds += ["npm" for _ in hits(WRAPPED_NPM)]
    if fk in ("ps", "make", "unread"):
        # a quoted path never matches PIP: its closing quote sits between `pip` and `install`
        kinds += ["pip" for m in hits(PIP)
                  if not UV_BEFORE.search(cmd[: m.start()]) and pip_unlocked(cmd[m.end():])]
        kinds += ["npm" for _ in hits(NPM)]
    return kinds


# --------------------------------------------------------------------------- lock headers
LOCK_NAME = "requirements.lock"
_COMPILE = re.compile(r"(?:uv\s+pip\s+compile|pip-compile)\b.*")


def lock_header_problems(text: str) -> list[str]:
    """Why Renovate's pip-compile manager cannot re-run this lock (empty = it can)."""
    header = []
    for ln in text.splitlines():
        if not ln.startswith("#"):
            break
        header.append(ln.lstrip("#").strip())
    cmd = next((m.group(0) for h in header if (m := _COMPILE.search(h))), None)
    if cmd is None:
        return ["no `uv pip compile` / `pip-compile` command in the header (Renovate cannot re-run it)"]
    out = []
    if "--generate-hashes" not in cmd:
        out.append("header command lacks --generate-hashes")
    if not re.search(r"--output-file=\S", cmd):
        out.append("header command lacks --output-file=<path> (long form, with `=`)")
    if re.search(r"(?:^|\s)-o(?:\s|=|$)", cmd):
        out.append("header command uses the -o short flag (Renovate skips the file)")
    if "--python-platform" in cmd:
        out.append("header command pins --python-platform (Renovate skips the file; use --universal)")
    body = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "-", "--"))]
    if body and "--hash=" not in text:
        out.append("no --hash= lines: `--require-hashes` cannot install it")
    return out


# --------------------------------------------------------------------------- scorecard
class Blind(Exception):
    """Scorecard ran but its output cannot be trusted as a verdict."""


def _scorecard(tree: pathlib.Path) -> str:
    """Run the pinned Scorecard probe on `tree` (cwd, relative `.`) -> its stdout."""
    if sys.platform.startswith("win"):
        release_bin.blind(GATE, "Scorecard's Windows build drops every .github/workflows finding "
                                "(and refuses an absolute --local path): run this gate on Linux or macOS")
    exe = release_bin.binary(SCORECARD, gate=GATE)
    try:
        r = subprocess.run([str(exe), "--local", ".", "--probes", PROBE, "--format", "probe"],
                           cwd=tree, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        release_bin.blind(GATE, f"scorecard did not run: {exc}")
    if r.returncode != 0:
        tail = "\n".join((r.stderr or "").strip().splitlines()[-5:])
        release_bin.blind(GATE, f"scorecard exited {r.returncode}:\n{tail}")
    return r.stdout


def probe_sites(raw: str) -> tuple[list[Site], set[str], int]:
    """(unpinned package installs, every path any finding names, unparsed snippets that name no
    installer) from `--format probe` JSON."""
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise Blind(f"scorecard output is not JSON ({exc})") from exc
    findings = doc.get("findings") if isinstance(doc, dict) else None
    if not isinstance(findings, list):
        raise Blind("scorecard output has no findings list")
    sites: list[Site] = []
    seen: set[str] = set()
    quiet = 0
    for f in findings:
        if not isinstance(f, dict) or f.get("probe") != PROBE:
            continue
        outcome = f.get("outcome")
        loc = f.get("location") or {}
        path = str(loc.get("path") or "").replace("\\", "/").removeprefix("./")
        # judged on the WHOLE snippet (an installer at character 400 of an unparsed script is
        # still an installer); cut to 160 only for display
        snippet = " ".join(str(loc.get("snippet") or "").split())
        line = int(loc.get("lineStart") or 0)
        if outcome == "Error" and path:
            # A LOCATED parse failure ("Possibly incomplete results: error parsing shell code"): a
            # string Scorecard tried to read as nested shell -- in practice SQL, Python or PowerShell
            # handed to psql / python -c / ssh. Not judged, so when its text names an installer it is
            # a finding of its own (ratcheted, never a silent pass); otherwise it is counted aloud.
            seen.add(path)
            if _INSTALLER.search(snippet):
                sites.append(Site(path, line, UNPARSED, f"{f.get('message', '')}: {snippet}"[:160], "scorecard"))
            else:
                quiet += 1
            continue
        if outcome not in OUTCOMES:
            raise Blind(f"a {PROBE} finding has outcome {outcome!r} and no file: {f.get('message', '')}")
        if path:
            seen.add(path)
        kind = SCORECARD_KINDS.get(str((f.get("values") or {}).get("dependencyType")))
        if outcome == "False" and kind and path and not (kind == "nuget" and _NUGET_LOCKED.search(snippet)):
            sites.append(Site(path, line, kind, snippet[:160], "scorecard"))
    return sites, seen, quiet


#: Any `uses:` Scorecard reports as a GitHubAction finding, pinned or not: a step (`- uses:`, or
#: `uses:` after `- name:`) or a job-level reusable workflow. A local `./` action and a
#: `docker://` image are not GitHubAction rows, so they prove nothing either way.
_REMOTE_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*[\"']?(?!\./|docker://)[\w.-]+/", re.MULTILINE)


def _copy_tracked(root: pathlib.Path, rels: Sequence[str], dest: pathlib.Path) -> list[str]:
    copied = []
    for rel in rels:
        src = root / rel
        if src.is_symlink() or not src.is_file() or src.stat().st_size > MAX_BYTES:
            continue
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
        copied.append(rel)
    return copied


def exempt_prefixes(values: Sequence[str]) -> list[str]:
    """`--exempt-prefix` values, each a repo-relative DIRECTORY ending `/` (the same rule as
    ci-declared-literal's): never empty, never `.` or `/`, never the whole tree. Else exit 2."""
    out = []
    for v in values:
        try:
            out.append(declared_literal._prefix(GATE, v))
        except declared_literal.ConfigError as exc:
            release_bin.blind(GATE, str(exc))
    return out


def _exempt_by(rel: str, exempt: Sequence[str]) -> str | None:
    return next((p for p in exempt if rel.startswith(p)), None)


def _lenient(p: pathlib.Path) -> str:
    """An exempt file is read only to count what its prefix excuses: an undecodable one is not a
    reason to stop looking at the rest of the tree."""
    try:
        return p.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return ""


def scan_tree(root: pathlib.Path, exempt: Sequence[str]) -> tuple[list[Site], int]:
    """Every unlocked install in the tracked tree (Scorecard + kit rules + lock headers), minus the
    ones under an `--exempt-prefix` -- and exit 2 for a prefix that holds no tracked file or
    excuses nothing any more (it expires itself, like ci-declared-literal's)."""
    rels = discover.tracked(["."], suffix="", root=root)
    with tempfile.TemporaryDirectory(prefix="ci-unlocked-") as tmp:
        copied = _copy_tracked(root, rels, pathlib.Path(tmp))
        raw = _scorecard(pathlib.Path(tmp))
    try:
        sc_sites, seen, quiet = probe_sites(raw)
    except Blind as exc:
        release_bin.blind(GATE, str(exc))
    if quiet:
        print(f"{GATE}: note: scorecard could not parse {quiet} embedded snippet(s) (SQL / python / "
              "PowerShell inside a shell string); none names an installer", file=sys.stderr)

    def read(rel: str) -> str:
        if _exempt_by(rel, exempt):
            return _lenient(root / rel)
        return site_lint.read_source(root / rel, rel, gate=GATE)

    workflows = [r for r in copied if r.startswith(".github/workflows/") and r.endswith((".yml", ".yaml"))
                 and not _exempt_by(r, exempt)]
    unread = [r for r in workflows if r not in seen and _REMOTE_USES.search(read(r))]
    if unread:
        release_bin.blind(GATE, f"{len(unread)} workflow file(s) hold a `uses:` but scorecard reported "
                                f"nothing in them (it did not read them): {', '.join(unread[:5])}")
    kit: list[Site] = []
    for rel in copied:
        if rel.rsplit("/", 1)[-1] == LOCK_NAME:
            kit += [Site(rel, 1, "lock-header", p, "kit") for p in lock_header_problems(read(rel))]
        elif file_kind(rel, _head(root / rel)) is not None:
            kit += kit_sites(read(rel), rel)
    sc_sites = [_shell_verdict(root, _true_line(root, s)) for s in sc_sites]
    sites = sc_sites + _dedupe(kit, sc_sites)
    keep = [s for s in sites if not _exempt_by(s.path, exempt)]
    stale = []
    for p in exempt:
        if not any(r.startswith(p) for r in copied):
            stale.append(f"--exempt-prefix {p} holds no tracked file -- a wrong path; delete the flag")
        elif not any(s.path.startswith(p) for s in sites):
            stale.append(f"--exempt-prefix {p} excuses nothing any more -- the debt is paid; delete the flag")
    if stale:
        release_bin.blind(GATE, "; ".join(stale))
    return sorted(keep, key=lambda s: (s.path, s.line, s.kind)), len(copied)


def _head(p: pathlib.Path) -> str:
    try:
        with open(p, "rb") as fh:
            return fh.read(200).decode("utf-8", errors="replace")
    except OSError:
        return ""


_BASH_LINE = re.compile(r"line (\d+): (.*)")


def _shell_verdict(root: pathlib.Path, s: Site) -> Site:
    """An `unparsed` site in a .sh / .bash file (or a sh / bash shebang) gets `bash -n`'s own verdict.
    Scorecard says only "Possibly incomplete results", which reads like a tool fault; when the WHOLE
    file is not valid shell it is a real defect (home-host observer/deploy.sh 2026-12-05: one
    apostrophe in a comment inside a single-quoted `ssh '...'` script closed the quote, and the deploy
    would have died mid-run). bash's line is where the parse broke, usually after the stray quote.
    A file bash parses keeps Scorecard's text: the failure was in a nested string it re-parsed."""
    if s.kind != UNPARSED or not (s.path.endswith((".sh", ".bash")) or (
            "." not in s.path.rsplit("/", 1)[-1] and re.search(r"\b(?:ba)?sh\b", _head(root / s.path)))):
        return s
    bash = shutil.which("bash")
    if bash is None:
        return s
    try:
        r = subprocess.run([bash, "-n", s.path], cwd=root, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return s
    if r.returncode == 0:
        return s
    m = _BASH_LINE.search(r.stderr)
    line, why = (int(m.group(1)), m.group(2).strip()) if m else (s.line, r.stderr.strip()[:120])
    return Site(s.path, line, s.kind, f"NOT VALID SHELL (bash -n): {why} -- an unbalanced quote above this "
                f"line is the usual cause; Scorecard judged no install in the file"[:160], s.source)


def _true_line(root: pathlib.Path, s: Site) -> Site:
    """Scorecard 5.7.0 reports a one-line workflow `run: cmd` one line LATE (a `run: |` block is
    exact): when the snippet's command is not on the reported line but is on the one above, move it."""
    words = " ".join(s.text.split()[:2])
    if s.line < 2 or not words or not s.path.startswith(".github/workflows/"):
        return s
    try:
        lines = (root / s.path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return s
    def has(n: int) -> bool:
        return 0 < n <= len(lines) and words in " ".join(lines[n - 1].split())
    return Site(s.path, s.line - 1, s.kind, s.text, s.source) if not has(s.line) and has(s.line - 1) else s


def _dedupe(kit: list[Site], sc: list[Site]) -> list[Site]:
    """Drop a kit site Scorecard already reported (same file, kind and line), one for one."""
    taken = collections.Counter((s.path, s.kind, s.line) for s in sc)
    out = []
    for s in kit:
        k = (s.path, s.kind, s.line)
        if taken[k]:
            taken[k] -= 1
        else:
            out.append(s)
    return out


# --------------------------------------------------------------------------- selftest
_KIT_BAD = {
    # a block bracket or compound keyword before a string that IS run still counts (1.106.0)
    "block.sh": ('if [ -n "$x" ]; then bash -c "uv sync"; fi\n{ sh -c "uv sync"; }\n', 2),
    "block.ps1": ('if ($x) { uv sync }\nif ($y) { & bash -c "uv sync" }\n', 2),
    "a.ps1": ("& $py -m pip install -q -r $req\n"
              "pip install fastapi\n"
              "npm install -g @x/y@1.2.3\n"
              "uv pip install -r requirements.txt\n"
              "pip install `\n  -r reqs.txt\n"
              "pip3.12 install httpx\n", 6),
    "setup.sh": ('"$venv/bin/pip" install -r requirements.txt\n'
                 "uv sync\n"
                 "uv tool install ruff\n"
                 "pipx install poetry\n"
                 "uv --directory svc sync\n"
                 "uv -q pip install flask\n"
                 "uv pip sync requirements.txt\n"
                 'ssh build-host "cd /srv && uv sync"\n'
                 "bash -c 'uv pip install x'\n"
                 'out="$(uv sync)"\n', 10),
    "Dockerfile": ('FROM x\nRUN uv pip install --system flask\nRUN ["uv", "sync"]\n', 2),
    "Makefile": ("dev:\n\tuv sync --no-dev\n\tpip install -e .\n\t-uv sync\n\t@npm install\n", 4),
    "Containerfile": ("FROM x\nRUN pip install flask\n", 1),
    "ci.yml": ('jobs:\n  a:\n    steps:\n      - run: "uv sync"\n', 1),
    "late.sh": ("uv sync\nexport UV_LOCKED=1\nuv sync\n", 1),
    "wrap.sh": ('timeout --kill-after=5 45 python3 -m pip install --quiet "kit @ git+https://example.invalid/kit@v1.0.0"\n'
                "sudo -u builder pip install flask\n"
                "env PIP_NO_CACHE_DIR=1 nice -n 10 pip3 install httpx\n"
                "timeout 30 npm install -g x@1\n"
                "if timeout 45 /usr/bin/python3 -m pip install -r requirements.txt; then :; fi\n"
                "sudo -E pip install -r requirements.txt\n"
                "timeout 45 .venv/bin/pip install -r requirements.txt\n"
                "/usr/bin/timeout -k 5 -s KILL 45 sudo -u b nice -n 5 pip install x\n", 8),
    "wrap.yml": ("jobs:\n  a:\n    steps:\n      - run: timeout 45 python -m pip install x\n"
                 "      - run: |\n          for i in 1 2; do timeout 45 pip install y && break; done\n", 2),
}
_KIT_GOOD = {
    "b.ps1": ("# pip install fastapi\n<#\nnpm install\n#>\n"
              "& $py -m pip install --require-hashes --no-deps -r $lock\n"
              "pip install ./dist/x-1.0-py3-none-any.whl\nnpm ci\n"
              "uv -q pip install --require-hashes -r requirements.lock\n"),
    "ok.sh": ('"$venv/bin/pip" install --require-hashes -r requirements.lock\n'
              "uv sync --locked\nuv sync --frozen --no-dev\nuv --directory svc sync --locked\n"
              "uv pip install --require-hashes -r requirements.lock\n"
              "UV_LOCKED=1 uv sync\n"
              "pip install -r requirements.txt  # Scorecard's to judge, not the kit's\n"
              'echo "a # b" && uv sync --frozen\n'),
    "env.yml": ("env:\n  UV_LOCKED: 1\njobs:\n  a:\n    steps:\n      - run: uv sync\n"),
    "names.yml": ("jobs:\n  a:\n    steps:\n      - name: uv sync the deps\n        run: uv sync --locked\n"),
    "notes.md": "uv pip install anything\n",
    "msg.sh": ('echo "app: uv sync FAILED in $REPO" >&2\nprintf \'%s\\n\' \'pipx install is not used\'\n'
               'msg="uv sync failed"\ngit commit -m "uv sync"\ngrep -q "uv pip install" log.txt\n'),
    "Makefile": '\t@echo "  install    uv sync (deps + dev)"\n',
    "m.ps1": "Write-Warning ('not installed: uv tool install \"somepkg[extra]\"')\nthrow \"run: uv sync\"\n",
    "throw.ps1": 'if ($LASTEXITCODE -ne 0) { throw "uv sync into $prefix failed (rc $LASTEXITCODE)" }\n',
    "then.sh": ('if [ -n "$x" ]; then echo "uv sync failed"; fi\nfor r in a b; do echo "uv pip install $r"; done\n'
                'case "$1" in sync) printf "%s\\n" "uv sync is the fix" ;; esac\n{ echo "npm install x"; }\n'),
    "env.sh": "export UV_FROZEN=1\nuv sync\n",
    "wrapok.sh": ("timeout 45 python3 -m pip install --require-hashes --no-deps -r requirements.lock\n"
                  "sudo apt-get install -y curl\n"
                  'echo "timeout 45 pip install x"\n'
                  "timeout 45 pip download x\n"
                  "nice -n 5 npm ci\n"
                  "timeout 45 uv pip install --require-hashes -r requirements.lock\n"
                  "sudo pip install ./dist/x-1.0-py3-none-any.whl\n"
                  "pip install -r requirements.txt  # Scorecard's to judge, not the kit's\n"),
}
_LOCK_OK = ("# This file was autogenerated by uv via the following command:\n"
            "#    uv pip compile --universal --generate-hashes --python-version=3.12 "
            "--output-file=requirements.lock requirements.in\n"
            "anyio==4.0.0 \\\n    --hash=sha256:" + "a" * 64 + "\n")
_LOCK_BAD = ("#    uv pip compile --generate-hashes --python-platform=linux -o requirements.lock requirements.in\n"
             "anyio==4.0.0\n")
_PROBE = json.dumps({"findings": [
    {"probe": PROBE, "outcome": "False", "values": {"dependencyType": "pipCommand"},
     "location": {"path": ".github/workflows/ci.yml", "lineStart": 9, "snippet": "pip install -r r.txt"}},
    {"probe": PROBE, "outcome": "True", "values": {"dependencyType": "pipCommand"},
     "location": {"path": ".github/workflows/ci.yml", "lineStart": 10, "snippet": "pip install --require-hashes"}},
    {"probe": PROBE, "outcome": "False", "values": {"dependencyType": "GitHubAction"},
     "location": {"path": ".github/workflows/ci.yml", "lineStart": 4, "snippet": "actions/checkout@v4"}},
    {"probe": PROBE, "outcome": "False", "values": {"dependencyType": "npmCommand"},
     "location": {"path": "Dockerfile", "lineStart": 3, "snippet": "npm install -g x@1"}},
    {"probe": PROBE, "outcome": "Error", "message": "Possibly incomplete results: error parsing shell code",
     "location": {"path": "scripts/build.sh", "lineStart": 7, "snippet": "Invoke-Expression (pip install x)"}},
    {"probe": PROBE, "outcome": "Error", "message": "Possibly incomplete results: error parsing shell code",
     "location": {"path": "scripts/query.sh", "lineStart": 9, "snippet": "SELECT count(*) FROM t"}},
    {"probe": PROBE, "outcome": "False", "values": {"dependencyType": "nugetCommand"},
     "location": {"path": ".github/workflows/ci.yml", "lineStart": 20,
                  "snippet": "dotnet restore x.sln -p:RestoreLockedMode=true"}},
]})


def selftest() -> list[str]:
    fails: list[str] = []
    for rel, (text, want) in _KIT_BAD.items():
        got = kit_sites(text, rel)
        if len(got) != want:
            fails.append(f"{rel}: {len(got)} kit site(s), want {want}: {[(s.line, s.kind) for s in got]}")
    for rel, text in _KIT_GOOD.items():
        if got := kit_sites(text, rel):
            fails.append(f"FALSE POSITIVE in {rel}: {[(s.line, s.kind, s.text) for s in got]}")
    if lock_header_problems(_LOCK_OK):
        fails.append(f"a Renovate-parseable lock was refused: {lock_header_problems(_LOCK_OK)}")
    if len(bad := lock_header_problems(_LOCK_BAD)) != 4:
        fails.append(f"the bad lock header gave {len(bad)} problem(s), want 4: {bad}")
    sites, seen, quiet = probe_sites(_PROBE)
    if quiet != 1:
        fails.append(f"an unparsed SQL snippet counted {quiet} quiet, want 1")
    if sorted((s.path, s.kind) for s in sites) != [(".github/workflows/ci.yml", "pip"), ("Dockerfile", "npm"),
                                                    ("scripts/build.sh", UNPARSED)]:
        fails.append(f"probe parse kept {[(s.path, s.kind) for s in sites]}")
    if ".github/workflows/ci.yml" not in seen:
        fails.append("probe parse lost the workflow path from `seen`")
    for raw in ("not json", json.dumps({"findings": [{"probe": PROBE, "outcome": "Error"}]})):
        try:
            probe_sites(raw)
            fails.append(f"probe output {raw[:30]!r} was trusted, not exit 2")
        except Blind:
            pass
    return fails


# --------------------------------------------------------------------------- CLI
def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.args_parser("ci-unlocked-installs", __doc__)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--baseline", type=pathlib.Path, default=pathlib.Path("ci/unlocked-installs-baseline.txt"))
    ap.add_argument("--write-baseline", "--write", action="store_true", dest="write")
    ap.add_argument("--slack-ok", default=None, metavar="REASON", dest="slack_ok")
    ap.add_argument("--exempt-prefix", action="append", default=[], metavar="PREFIX",
                    help="drop findings under this DIRECTORY (ending /): a fixture tree that must hold "
                         "bad shapes; it expires itself (exit 2 once it holds no file or excuses nothing)")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    root = site_lint.gate_root(a.root)
    baseline = site_lint.under(root, a.baseline)
    exempt = exempt_prefixes(a.exempt_prefix)  # before any scan: a bad prefix never excuses a tree
    state: dict[str, object] = {"n": 0, "sites": []}

    def scan() -> dict[str, int]:
        sites, state["n"] = scan_tree(root, exempt)
        state["sites"] = sites
        return dict(collections.Counter(s.key for s in sites))

    def describe(key: str, now: int, base: int) -> str:
        rows = [s for s in state["sites"] if s.key == key]  # type: ignore[attr-defined]
        where = "; ".join(f"L{s.line} [{s.source}] {s.text}" for s in rows[:5])
        more = f" (+{len(rows) - 5} more)" if len(rows) > 5 else ""
        verb = "NEW" if base == 0 else "GREW"
        return f"{verb}: {key} now {now}, baseline {base} -- {where}{more}"

    return site_lint.run(
        site_lint.ratchet_argv(a), gate=GATE, scan=scan, scanned=lambda: int(state["n"]),  # type: ignore[call-overload]
        scan_dirs=["."], ratchet=RatchetCount(baseline, kept_header(baseline, HEADER)),
        selftest=selftest, floor=1, gained="install(s) that do not resolve from a lock",
        describe=describe, advice=ADVICE)


if __name__ == "__main__":
    sys.exit(main())
