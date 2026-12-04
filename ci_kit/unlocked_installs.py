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
  uv-pip        `uv pip install ...` without `--require-hashes`
  uv-sync       `uv sync` without `--frozen` / `--locked` / `--check` (it re-locks a stale uv.lock
                silently); a file that sets UV_FROZEN or UV_LOCKED to 1/true is exempt
  tool-install  `uv tool install X`, `pipx install X` (transitive deps resolve unlocked)
  pip, npm      the same judgement as Scorecard's, in files Scorecard never reads (`.ps1`,
                `.psm1`, Makefiles), and a quoted-path pip (`"$venv/bin/pip" install`) anywhere
  lock-header   a tracked `requirements.lock` whose header Renovate's pip-compile manager cannot
                re-run (no `--generate-hashes`, no `--output-file=`, a `-o` short flag, a
                `--python-platform`) or that holds no hashes. Renovate SKIPS such a file with a
                log WARN only, so the lock goes stale while every check stays green.
  unparsed      Scorecard's located "Error" (a string it tried to read as nested shell and could
                not) whose text names an installer: not judged, so not clean. One naming no
                installer (SQL for psql, python -c) is counted on stderr, not a finding.
A kit command word INSIDE a quoted string is data, not a command (`echo "uv sync failed"`).
Scorecard's one observed false positive is dropped: `dotnet restore -p:RestoreLockedMode=true` is
a locked restore (5.7.0 accepts only the `--locked-mode` spelling).

SCORECARD ON WINDOWS IS BLIND, so the gate refuses there (exit 2): an absolute `--local` path fails
with "path escapes from parent" and a relative one silently drops every `.github/workflows`
finding. And as a standing guard: a checkout whose workflows hold `- uses:` steps but whose probe
output names no workflow file did not look -- exit 2, not clean.

SCORECARD WALKS THE FILESYSTEM; the gate does not let it. Only `git ls-files` (regular files,
under 2 MB) is copied to a temp dir and scanned, so an untracked file never counts and CI and a
laptop see the same tree.

NOT COVERED (named so nobody assumes otherwise): `uv run` (it also re-locks a stale uv.lock --
set UV_LOCKED=1 job-wide), unversioned `uvx tool`, yarn / pnpm / bun, a command assembled in a
string variable (`$args = "-m pip install x"`), curl-pipe-sh (Scorecard's downloadThenRun, outside
this gate), and a box venv rebuilt BY HAND from an unlocked file -- no lint sees a command nobody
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

from ci_kit import discover, release_bin, site_lint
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
TIMEOUT_S = 900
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
UV_PIP = re.compile(_B + r"uv\s+pip\s+install\b")
UV_SYNC = re.compile(_B + r"uv\s+sync\b")
UV_SYNC_OK = re.compile(r"--(?:frozen|locked|check)\b")
UV_ENV_LOCKED = re.compile(r"\bUV_(?:FROZEN|LOCKED)\b\s*[:=]\s*[\"']?(?:1|true)\b", re.IGNORECASE)
TOOL = re.compile(_B + r"(?:uv\s+tool\s+install|pipx\s+install)\b")
PIP = re.compile(r"(?<![\w.$-])(?:pip3?(?:\.exe)?|-m\s+pip)\s+install\b")
QUOTED_PIP = re.compile(r"[\"'][^\"'\s]*[/\\]pip3?(?:\.exe)?[\"']\s+install\b")
NPM = re.compile(_B + r"npm(?:\.cmd)?\s+(?:install|i|add)\b")
UV_BEFORE = re.compile(r"\buv\s+$")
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
    """Which kit rules a tracked file gets: 'ps' (PowerShell), 'make', 'shell' (sh, Dockerfile,
    YAML), or None (not read). An extensionless file counts as shell when its shebang says so."""
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    ext = "." + low.rsplit(".", 1)[1] if "." in low else ""
    if ext in (".ps1", ".psm1"):
        return "ps"
    if low in ("makefile", "gnumakefile") or ext == ".mk":
        return "make"
    if (low.startswith("dockerfile") or ext in (".dockerfile", ".sh", ".bash", ".zsh", ".ksh",
                                                ".yml", ".yaml")):
        return "shell"
    if not ext and head.startswith("#!") and re.search(r"\b(?:ba|z|k|da)?sh\b", head.splitlines()[0]):
        return "shell"
    return None


def logical_lines(text: str, cont: str) -> list[tuple[int, str]]:
    """(first physical line, joined text) per command: `cont` continuations joined, comment lines
    and PowerShell `<# #>` blocks dropped, a trailing ` # comment` cut."""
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
        line = re.sub(r"\s#(?![{>]).*$", "", line)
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


def kit_sites(text: str, rel: str) -> list[Site]:
    """The kit's own findings in one file (module doc: the shapes Scorecard was seen to miss)."""
    fk = file_kind(rel, text[:200])
    if fk is None:
        return []
    env_locked = bool(UV_ENV_LOCKED.search(text))
    sites: list[Site] = []
    for line, cmd in logical_lines(text, "`" if fk == "ps" else "\\"):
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


def _cmd_kinds(cmd: str, fk: str, env_locked: bool) -> list[str]:
    """One kind per unlocked install in one logical command line (a match inside a quoted string
    is not a command; a quoted-path pip starts AT its opening quote, which is outside)."""
    inside = quoted_mask(cmd, "`" if fk == "ps" else "\\")

    def hits(rx: re.Pattern[str]) -> list[re.Match[str]]:
        return [m for m in rx.finditer(cmd) if not inside[m.start()]]

    kinds = ["uv-pip" for m in hits(UV_PIP) if pip_unlocked(cmd[m.end():])]
    if not env_locked:
        kinds += ["uv-sync" for m in hits(UV_SYNC)
                  if not UV_SYNC_OK.search(_CMD_END.split(cmd[m.end():], 1)[0])]
    kinds += ["tool-install" for _ in hits(TOOL)]
    kinds += ["pip" for m in hits(QUOTED_PIP) if pip_unlocked(cmd[m.end():])]
    if fk in ("ps", "make"):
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
        snippet = " ".join(str(loc.get("snippet") or "").split())[:160]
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
            sites.append(Site(path, line, kind, snippet, "scorecard"))
    return sites, seen, quiet


_STEP_USES = re.compile(r"^\s*-\s*uses:\s*\S", re.MULTILINE)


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


def scan_tree(root: pathlib.Path, exempt: Sequence[str]) -> tuple[list[Site], int]:
    """Every unlocked install in the tracked tree (Scorecard + kit rules + lock headers)."""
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
    workflows = [r for r in copied if r.startswith(".github/workflows/") and r.endswith((".yml", ".yaml"))]
    with_steps = [r for r in workflows if _STEP_USES.search(site_lint.read_source(root / r, r, gate=GATE))]
    if with_steps and not any(p.startswith(".github/workflows/") for p in seen):
        release_bin.blind(GATE, f"{len(with_steps)} workflow file(s) hold `- uses:` steps but scorecard "
                                "reported none of them: it did not read the workflows")
    kit: list[Site] = []
    for rel in copied:
        if rel.rsplit("/", 1)[-1] == LOCK_NAME:
            text = site_lint.read_source(root / rel, rel, gate=GATE)
            kit += [Site(rel, 1, "lock-header", p, "kit") for p in lock_header_problems(text)]
        elif file_kind(rel, _head(root / rel)) is not None:
            kit += kit_sites(site_lint.read_source(root / rel, rel, gate=GATE), rel)
    sc_sites = [_true_line(root, s) for s in sc_sites]
    sites = sc_sites + _dedupe(kit, sc_sites)
    keep = [s for s in sites if not any(s.path.startswith(p) for p in exempt)]
    return sorted(keep, key=lambda s: (s.path, s.line, s.kind)), len(copied)


def _head(p: pathlib.Path) -> str:
    try:
        with open(p, "rb") as fh:
            return fh.read(200).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _true_line(root: pathlib.Path, s: Site) -> Site:
    """Scorecard 5.7.0 reports a one-line workflow `run: cmd` one line LATE (a `run: |` block is
    exact): when the snippet's command is not on the reported line but is on the one above, move it."""
    words = " ".join(s.text.split()[:2])
    if s.line < 2 or not words:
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
    "a.ps1": ("& $py -m pip install -q -r $req\n"
              "pip install fastapi\n"
              "npm install -g @x/y@1.2.3\n"
              "uv pip install -r requirements.txt\n"
              "pip install `\n  -r reqs.txt\n", 5),
    "setup.sh": ('"$venv/bin/pip" install -r requirements.txt\n'
                 "uv sync\n"
                 "uv tool install ruff\n"
                 "pipx install poetry\n", 4),
    "Dockerfile": ("FROM x\nRUN uv pip install --system flask\n", 1),
    "Makefile": ("dev:\n\tuv sync --no-dev\n\tpip install -e .\n", 2),
}
_KIT_GOOD = {
    "b.ps1": ("# pip install fastapi\n<#\nnpm install\n#>\n"
              "& $py -m pip install --require-hashes --no-deps -r $lock\n"
              "pip install ./dist/x-1.0-py3-none-any.whl\nnpm ci\n"),
    "ok.sh": ('"$venv/bin/pip" install --require-hashes -r requirements.lock\n'
              "uv sync --locked\nuv sync --frozen --no-dev\n"
              "uv pip install --require-hashes -r requirements.lock\n"
              "pip install -r requirements.txt  # Scorecard's to judge, not the kit's\n"),
    "env.yml": ("env:\n  UV_LOCKED: 1\njobs:\n  a:\n    steps:\n      - run: uv sync\n"),
    "notes.md": "uv pip install anything\n",
    "msg.sh": 'echo "td: uv sync FAILED in $REPO" >&2\nprintf \'%s\\n\' \'pipx install is not used\'\n',
    "Makefile": '\t@echo "  install    uv sync (deps + dev)"\n',
    "m.ps1": "Write-Status 'error' 0 ('not installed: uv tool install \"memsearch[onnx]\"')\n",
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
     "location": {"path": "host/bake.sh", "lineStart": 7, "snippet": "Invoke-Expression (pip install x)"}},
    {"probe": PROBE, "outcome": "Error", "message": "Possibly incomplete results: error parsing shell code",
     "location": {"path": "host/sql.sh", "lineStart": 9, "snippet": "SELECT count(*) FROM t"}},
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
                                                    ("host/bake.sh", UNPARSED)]:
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
                    help="drop findings under this path prefix (a test fixture tree that must hold bad shapes)")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    root = site_lint.gate_root(a.root)
    baseline = site_lint.under(root, a.baseline)
    state: dict[str, object] = {"n": 0, "sites": []}

    def scan() -> dict[str, int]:
        sites, state["n"] = scan_tree(root, a.exempt_prefix)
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
