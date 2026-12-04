"""ci-dep-census: across a LIST of repos, who locks a package, at which version, and who is on a bad one.

WHY. A bad release of a transitive dependency (a minor version that changed a signature) is one
fact with many locations: every repo that resolves the package. Each repo's own CI answers only for
itself, and only when something re-resolves. The question after such a release is cross-repo --
which repos LOCK it, at what version, which are on the bad one, and which do not lock it at all
(those float, and pick the bad release up at their next install) -- and nothing answered it.

INTEGRATE FIRST (checked 2026-12-04). GitHub's dependency graph already parses the lock formats of
the ecosystems it supports (`uv.lock` and `package-lock.json` verified live: `= 1.45.2` per entry)
and serves them per manifest file through GraphQL `dependencyGraphManifests` (each dependency's
`requirements`, and the manifest's `dependenciesCount` / `parseable` / `exceedsMaxSize`). The REST
SBOM holds the same versions but NO file path, so it is not used. The graph is the engine here.
  What the graph does NOT see, read directly instead (stdlib only):
  - a hashed pip lock named `requirements*.lock` (the `uv pip compile --generate-hashes
    --output-file=requirements.lock` convention `ci-unlocked-installs` recommends): the graph reads
    the `requirements.in` beside it and never the lock. Read as `name==version` lines, tagged
    `lock-file`. (The same blind spot means Dependabot alerts do not see those locks either.)
  - a `pyproject.toml`'s `[project.optional-dependencies]` and `[dependency-groups]`: the graph
    reports `[project] dependencies` only. Read with `tomllib`; a mention there with no lock in the
    same directory is `floating`.
ci-kit's `pin_drift` (kit-tag pins in one repo) and `lock_closure` (one image stage's uv.lock
closure) answer different questions and are not reused.

VERDICT, per repo (names compared PEP 503-normalised for pypi; versions compared after a leading
`v` is stripped and, for pypi, trailing `.0` release segments are dropped: `1.46` == `1.46.0`):
  bad       a lock entry pins a `--bad` version                                         finding
  floating  a manifest names the package and no lock IN ITS DIRECTORY pins it:
            that install takes whatever the index serves (reported beside an ok lock
            elsewhere in the repo too: a second service is a second install)            finding
  ok        every mention is locked, none at a bad version
  absent    the package is in none of the manifests read
  blind     could not look: an API refusal or odd answer, a truncated tree listing, a
            manifest the graph could not parse or found too large, a dependency list
            shorter than its `dependenciesCount`, or a manifest file in the tree (for
            the ecosystem asked) that the graph does not list at all                    could-not-look
Exit 0 = every repo ok/absent, 1 = a finding, 2 = a repo could not be looked at (its findings are
still printed: 2 is never quieter than 1). `--json` prints the whole census as one object.
ONE next action is printed (`next_action` in the JSON): the first bad repo's relock, else the
first floating repo's lock, else the first blind repo's access fix.

  ci-dep-census --package NAME [--ecosystem pypi|npm] [--bad VERSION ...]
                (--repo OWNER/NAME ... | --repos-file FILE) [--json]
The repo list is data the caller passes; nothing here names a repo. `gh` must be authenticated
with read access to every listed repo (GH_TOKEN); a private repo it cannot read is `blind`.
The tree and every file read directly are pinned to the default branch's head COMMIT. The graph
has no ref: it is GitHub's latest processed snapshot, so it is checked against that tree BOTH ways
(a manifest file the graph does not list, or a listed one the tree no longer holds, is `blind`).
NOT COVERED: a version changed INSIDE a file the graph has not reprocessed yet (minutes, right
after a relock) reads the old version; a `setup.py` whose `install_requires` is computed reads 0
dependencies (`absent`); an npm workspace member's `package.json` under a root lock reads
`floating` (noisy, never quiet).
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import subprocess
import sys
import tomllib
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field

GATE = "dep-census"
Run = Callable[[Sequence[str]], str]


@dataclass(frozen=True)
class Ecosystem:
    manager: str  # the graph's packageManager value
    graph_files: re.Pattern[str]  # files the graph must list when the tree holds them (and only those)


#: Only ecosystems whose graph answers were checked live. Another one is added with its patterns,
#: never by passing an unknown name through: its off-graph check would be empty (exit 0 blind).
ECOSYSTEMS = {
    "pypi": Ecosystem("PIP", re.compile(
        r"(?:^|/)(?:uv\.lock|poetry\.lock|Pipfile|Pipfile\.lock|pyproject\.toml|setup\.py|"
        r"requirements[^/]*\.(?:txt|in))$")),
    "npm": Ecosystem("NPM", re.compile(
        r"(?:^|/)(?:package\.json|package-lock\.json|yarn\.lock|pnpm-lock\.yaml)$")),
}
#: lock file name -> the input file (same directory) it resolves; a range there is the lock's input
_LOCK_INPUT = {"uv.lock": "pyproject.toml", "poetry.lock": "pyproject.toml", "pdm.lock": "pyproject.toml",
               "Pipfile.lock": "Pipfile", "package-lock.json": "package.json", "yarn.lock": "package.json",
               "pnpm-lock.yaml": "package.json"}
_SEMVER = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?$")
LOCK_FILE = re.compile(r"(?:^|/)requirements[^/]*\.lock$")
PYPROJECT = re.compile(r"(?:^|/)pyproject\.toml$")
_EXACT = re.compile(r"^\s*==?\s*v?([0-9][\w.+!-]*)\s*$")
_LOCK_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([^\s;\\]+)")
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
TIMEOUT_S = 120

MANIFESTS = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name target { oid } }
    dependencyGraphManifests(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id filename parseable exceedsMaxSize dependenciesCount
        dependencies(first: 100) { pageInfo { hasNextPage endCursor }
          nodes { packageName packageManager requirements } } }
    }
  }
}"""
MORE_DEPS = """
query($id: ID!, $after: String) {
  node(id: $id) { ... on DependencyGraphManifest {
    dependencies(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { packageName packageManager requirements } } } }
}"""


class Blind(Exception):
    """This repo could not be looked at; the message says why."""


@dataclass
class Lock:
    file: str
    version: str
    source: str  # "graph" or "lock-file"


@dataclass
class RepoCensus:
    repo: str
    verdict: str = "absent"
    locks: list[Lock] = field(default_factory=list)
    floating: list[str] = field(default_factory=list)  # manifests naming it that no lock of theirs pins
    reason: str = ""


def norm(name: str, ecosystem: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "pypi" else name.lower()


def norm_version(v: str, ecosystem: str) -> str:
    """`v1.2.0` -> `1.2.0`; for pypi (PEP 440, light) also trailing-zero release segments dropped and
    the suffix's separators and spelling folded: `1.46.0` == `1.46`, `1.46.0-RC.1` == `1.46rc1`."""
    v = v.strip().lower().removeprefix("v")
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(.*)", v) if ecosystem == "pypi" else None
    if m:
        parts = m.group(1).split(".")
        while len(parts) > 1 and parts[-1] == "0":
            parts.pop()
        suffix = re.sub(r"[-_.]", "", m.group(2))
        for long, short in (("alpha", "a"), ("beta", "b"), ("preview", "rc"), ("pre", "rc"), ("c", "rc")):
            suffix = re.sub(rf"^{long}(?=\d|$)", short, suffix)
        v = ".".join(parts) + suffix
    return v


def lock_inputs(lock: str) -> set[str]:
    """The input file(s) a lock in the same directory resolves: `uv.lock` -> `pyproject.toml`,
    `requirements-dev.lock` / a compiled `requirements-dev.txt` -> `requirements-dev.in`."""
    d, base = posixpath.split(lock)
    if base in _LOCK_INPUT:
        return {posixpath.join(d, _LOCK_INPUT[base])}
    stem, ext = posixpath.splitext(base)
    if stem.startswith("requirements") and ext in (".lock", ".txt"):
        return {posixpath.join(d, stem + ".in")}
    return set()


# --------------------------------------------------------------------------- GitHub reads
def gh(args: Sequence[str]) -> str:
    """`gh <args>` -> stdout; any failure (a nonzero exit, no output, bytes that are not UTF-8) is
    Blind -- the repo was not looked at."""
    try:
        r = subprocess.run(["gh", *args], capture_output=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Blind(f"gh did not run: {exc}") from exc
    if r.returncode != 0:
        tail = " ".join((r.stderr or r.stdout or b"").decode("utf-8", "replace").split())[-240:]
        raise Blind(f"gh {' '.join(args[:2])} exited {r.returncode}: {tail}")
    if r.stdout is None:
        raise Blind(f"gh {' '.join(args[:2])} returned no output")
    try:
        return r.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Blind(f"gh {' '.join(args[:2])}: the answer is not UTF-8 ({exc.reason})") from exc


def _graphql(run: Run, query: str, **vars_: str | None) -> dict:
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in vars_.items():
        if v is not None:
            args += ["-f", f"{k}={v}"]
    try:
        doc = json.loads(run(args))
    except ValueError as exc:
        raise Blind(f"graphql answer is not JSON ({exc})") from exc
    if not isinstance(doc, dict):
        raise Blind("graphql answer is not an object")
    if doc.get("errors"):
        raise Blind(f"graphql: {doc['errors'][0].get('message', doc['errors'][0])}")
    return doc.get("data") or {}


def _next_cursor(page: dict, what: str) -> str | None:
    """The cursor to read the next page with; None when done. A page that says there is more but
    gives no cursor would re-read page 1 forever: Blind."""
    if not page.get("hasNextPage"):
        return None
    if not page.get("endCursor"):
        raise Blind(f"{what}: hasNextPage with no endCursor")
    return str(page["endCursor"])


def manifests(run: Run, repo: str) -> tuple[str, list[dict]]:
    """(default branch head commit, every manifest with ALL its dependencies), paging both levels;
    a dependency list that ends short of the manifest's own `dependenciesCount` is Blind."""
    owner, name = repo.split("/", 1)
    out: list[dict] = []
    after: str | None = None
    commit = ""
    while True:
        data = _graphql(run, MANIFESTS, owner=owner, name=name, after=after)
        r = data.get("repository")
        if not r:
            raise Blind("repository not found or not readable with this token")
        commit = (((r.get("defaultBranchRef") or {}).get("target")) or {}).get("oid") or ""
        conn = r.get("dependencyGraphManifests")
        if not isinstance(conn, dict):
            raise Blind("the answer holds no dependencyGraphManifests")
        for m in conn.get("nodes") or []:
            fname = m.get("filename", "")
            deps = m.get("dependencies") or {}
            nodes = list(deps.get("nodes") or [])
            cursor = _next_cursor(deps.get("pageInfo") or {}, fname)
            while cursor:
                d = _graphql(run, MORE_DEPS, id=m["id"], after=cursor)
                more = (d.get("node") or {}).get("dependencies")
                if not isinstance(more, dict):
                    raise Blind(f"{fname}: a further dependency page came back empty")
                nodes += more.get("nodes") or []
                cursor = _next_cursor(more.get("pageInfo") or {}, fname)
            want = m.get("dependenciesCount")
            if not isinstance(want, int):
                raise Blind(f"{fname}: the graph gave no dependenciesCount ({want!r}): completeness unknown")
            if len(nodes) != want:
                raise Blind(f"{fname}: read {len(nodes)} dependencies, the graph counts {want}")
            out.append({"filename": fname, "parseable": m.get("parseable", True),
                        "too_large": bool(m.get("exceedsMaxSize")), "dependencies": nodes})
        after = _next_cursor(conn.get("pageInfo") or {}, "manifests")
        if after is None:
            return commit, out


def tree(run: Run, repo: str, commit: str) -> list[str]:
    try:
        doc = json.loads(run(["api", f"repos/{repo}/git/trees/{commit}?recursive=1"]))
    except ValueError as exc:
        raise Blind(f"tree listing is not JSON ({exc})") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("tree"), list):
        raise Blind("tree listing holds no tree")
    if doc.get("truncated"):
        raise Blind("the tree listing was truncated: a manifest may be missing from it")
    return [e["path"] for e in doc["tree"] if e.get("type") == "blob"]


def raw_file(run: Run, repo: str, path: str, commit: str) -> str:
    text = run(["api", "-H", "Accept: application/vnd.github.raw",
                f"repos/{repo}/contents/{urllib.parse.quote(path)}?ref={commit}"])
    if "\0" in text:
        raise Blind(f"{path} holds NUL bytes (UTF-16?): it cannot be read as a lock")
    return text.lstrip("\ufeff")


# --------------------------------------------------------------------------- one repo
def exact(requirement: str) -> str | None:
    """The single version a manifest entry pins (`= 1.2.3`, `== 1.2.3`), or None (a range / none)."""
    m = _EXACT.match(requirement or "")
    return m.group(1) if m else None


def lock_file_versions(text: str, package: str) -> list[str]:
    want = norm(package, "pypi")
    return [m.group(2) for ln in text.splitlines() if (m := _LOCK_LINE.match(ln.strip().lstrip("\ufeff")))
            and norm(m.group(1), "pypi") == want]


def pyproject_mentions(text: str, package: str) -> bool:
    """Does a pyproject's optional-dependencies or dependency-groups name the package? (The graph
    reports `[project] dependencies` only.) An unparseable file is Blind."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise Blind(f"pyproject.toml does not parse ({exc})") from exc
    want = norm(package, "pypi")
    reqs: list[object] = []
    for extra in ((doc.get("project") or {}).get("optional-dependencies") or {}).values():
        reqs += list(extra or [])
    for group in (doc.get("dependency-groups") or {}).values():
        reqs += list(group or [])
    return any(isinstance(r, str) and (m := _REQ_NAME.match(r)) and norm(m.group(1), "pypi") == want
               for r in reqs)


def census_repo(run: Run, repo: str, package: str, ecosystem: str, bad: set[str]) -> RepoCensus:
    rc = RepoCensus(repo)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        rc.verdict, rc.reason = "blind", f"{repo!r} is not OWNER/NAME"
        return rc
    try:
        _look(run, rc, package, ecosystem)
    except Blind as exc:
        rc.verdict, rc.reason = "blind", str(exc)
        return rc
    except Exception as exc:  # noqa: BLE001 -- one repo's surprise is that repo's blind, never the run's crash
        rc.verdict, rc.reason = "blind", f"{type(exc).__name__}: {exc}"
        return rc
    bad_n = {norm_version(b, ecosystem) for b in bad}
    if any(norm_version(lk.version, ecosystem) in bad_n for lk in rc.locks):
        rc.verdict = "bad"
    elif rc.floating:
        rc.verdict = "floating"
    elif rc.locks:
        rc.verdict = "ok"
    return rc


def _look(run: Run, rc: RepoCensus, package: str, ecosystem: str) -> None:
    """Collects every lock it CAN see first, then raises Blind for what it could not: a known bad
    lock is kept on a blind row, never hidden behind the access fix."""
    eco = ECOSYSTEMS[ecosystem]
    commit, mans = manifests(run, rc.repo)
    if not commit:
        raise Blind("no default branch head (an empty repository?)")
    paths = tree(run, rc.repo, commit)
    in_tree, listed = set(paths), {m["filename"] for m in mans}
    problems = []
    if missing := sorted(p for p in in_tree - listed if eco.graph_files.search(p)):
        problems.append(f"the dependency graph does not list {missing[0]} (+{len(missing) - 1} more): "
                        f"the graph is off, has not processed it, or skipped it")
    if stale := sorted(f for f in listed - in_tree if eco.graph_files.search(f)):
        problems.append(f"the dependency graph lists {stale[0]} (+{len(stale) - 1} more), which the head "
                        f"commit no longer holds: the graph is behind head")
    problems += [f"the dependency graph could not read {m['filename']} "
                 f"({'too large' if m['too_large'] else 'unparseable'})"
                 for m in mans if not m["parseable"] or m["too_large"]]
    want = norm(package, ecosystem)
    mentions: list[str] = []
    for m in mans:
        if m["filename"] not in in_tree:
            continue
        for d in m["dependencies"]:
            if d.get("packageManager") != eco.manager or norm(d.get("packageName", ""), ecosystem) != want:
                continue
            if v := exact(d.get("requirements", "")):
                rc.locks.append(Lock(m["filename"], v, "graph"))
            else:
                mentions.append(m["filename"])
    if ecosystem == "pypi":
        for p in paths:
            try:
                if LOCK_FILE.search(p):
                    text = raw_file(run, rc.repo, p, commit)
                    rc.locks += [Lock(p, v, "lock-file") for v in lock_file_versions(text, package)]
                elif PYPROJECT.search(p) and pyproject_mentions(raw_file(run, rc.repo, p, commit), package):
                    mentions.append(p)
            except Blind as exc:  # one unreadable file: keep reading the rest, then report it
                problems.append(f"{p}: {exc}")
    # a range is a lock's INPUT only when a lock that resolves THAT file pins the package
    covered = set().union(*(lock_inputs(lk.file) for lk in rc.locks))
    rc.floating = sorted({f for f in mentions if f not in covered})
    if problems:
        raise Blind("; ".join(problems))


# --------------------------------------------------------------------------- report
def next_action(rows: Sequence[RepoCensus], package: str, ecosystem: str, bad: set[str]) -> str:
    bad_n = {norm_version(b, ecosystem) for b in bad}
    for r in rows:  # a bad lock seen on a BLIND row is still the first thing to fix
        if lk := next((lk for lk in r.locks if norm_version(lk.version, ecosystem) in bad_n), None):
            how = (f"recompile it with the bad version excluded (`{package}!={lk.version}` in the .in)"
                   if lk.source == "lock-file" else
                   f"relock it off that version (e.g. `uv lock --upgrade-package {package}`, or the ecosystem's equivalent)")
            return f"{r.repo}: {lk.file} locks {package} {lk.version}: {how}"
    for r in rows:
        if r.verdict == "floating":
            return (f"{r.repo}: {r.floating[0]} names {package} with no lock beside it: commit a lock "
                    f"(`ci-unlocked-installs` names the shape) so its version moves only through review")
    for r in rows:
        if r.verdict == "blind":
            return f"{r.repo}: could not look ({r.reason}): fix that, then re-run the census"
    return "none"


def render(rows: Sequence[RepoCensus], package: str, bad: Sequence[str]) -> str:
    out = []
    for r in rows:
        parts = [f"{lk.file}={lk.version} [{lk.source}]" for lk in r.locks]
        if r.floating:
            parts.append("unlocked in " + ", ".join(r.floating))
        where = "; ".join(([r.reason] if r.verdict == "blind" else []) + parts)
        out.append(f"  {r.verdict.upper():8} {r.repo}{' -- ' + where if where else ''}")
    counts = {v: sum(r.verdict == v for r in rows) for v in ("bad", "floating", "ok", "absent", "blind")}
    head = (f"{GATE}: {package} (bad: {', '.join(bad) or 'none given'}) across {len(rows)} repo(s): "
            + ", ".join(f"{n} {v}" for v, n in counts.items() if n))
    return "\n".join([head, *out])


def exit_code(rows: Sequence[RepoCensus]) -> int:
    if any(r.verdict == "blind" for r in rows):
        return 2
    return 1 if any(r.verdict in ("bad", "floating") for r in rows) else 0


def read_repos(values: Sequence[str], files: Sequence[str]) -> list[str]:
    repos = list(values)
    for f in files:
        with open(f, encoding="utf-8-sig") as fh:
            repos += [ln.split("#", 1)[0].strip() for ln in fh if ln.split("#", 1)[0].strip()]
    return list(dict.fromkeys(repos))


# --------------------------------------------------------------------------- selftest
def _fake(answers: dict[str, str]) -> Run:
    """A `gh` stand-in: the first answer whose key appears in the joined argv."""
    def run(args: Sequence[str]) -> str:
        joined = " ".join(args)
        for key, val in answers.items():
            if key in joined:
                if val.startswith("!"):
                    raise Blind(val[1:])
                return val
        raise Blind(f"no canned answer for {joined[:80]}")
    return run


def _graph(*mans: tuple[str, list[tuple[str, str]]]) -> str:
    return json.dumps({"data": {"repository": {"defaultBranchRef": {"name": "main", "target": {"oid": "abc"}},
        "dependencyGraphManifests": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"id": f"M{i}", "filename": f, "parseable": True, "exceedsMaxSize": False,
             "dependenciesCount": len(deps), "dependencies": {
                "pageInfo": {"hasNextPage": False},
                "nodes": [{"packageName": n, "packageManager": "PIP", "requirements": r} for n, r in deps]}}
            for i, (f, deps) in enumerate(mans)]}}}})


def _tree(*paths: str, truncated: bool = False) -> str:
    return json.dumps({"truncated": truncated, "tree": [{"path": p, "type": "blob"} for p in paths]})


def selftest() -> list[str]:
    pkg, bad = "Opentelemetry_API", {"1.46"}  # `1.46` must match a lock's `1.46.0`
    cases = {
        "o/ok": ({"graphql": _graph(("uv.lock", [("opentelemetry-api", "= 1.45.2")])), "git/trees": _tree("uv.lock")}, "ok"),
        "o/bad": ({"graphql": _graph(("uv.lock", [("opentelemetry-api", "= 1.46.0")])), "git/trees": _tree("uv.lock")}, "bad"),
        "o/lockfile": ({"graphql": _graph(("svc/requirements.in", [("opentelemetry-api", "< 1.47")])),
                        "git/trees": _tree("svc/requirements.in", "svc/requirements.lock"),
                        "contents/svc/requirements.lock": "\ufeffopentelemetry-api == 1.46.0 \\\n    --hash=sha256:aa\n"}, "bad"),
        "o/float": ({"graphql": _graph(("requirements.txt", [("opentelemetry-api", ">= 1.30")])),
                     "git/trees": _tree("requirements.txt")}, "floating"),
        "o/two": ({"graphql": _graph(("a/uv.lock", [("opentelemetry-api", "= 1.45.2")]),
                                     ("b/requirements.txt", [("opentelemetry-api", ">= 1.30")])),
                   "git/trees": _tree("a/uv.lock", "b/requirements.txt")}, "floating"),
        "o/none": ({"graphql": _graph(("package.json", [])), "git/trees": _tree("package.json")}, "absent"),
        "o/partial": ({"graphql": _graph(("package.json", [])), "git/trees": _tree("package.json", "uv.lock")}, "blind"),
        "o/trunc": ({"graphql": _graph(("uv.lock", [])), "git/trees": _tree("uv.lock", truncated=True)}, "blind"),
        "o/denied": ({"graphql": "!HTTP 404"}, "blind"),
    }
    fails = []
    for repo, (answers, want) in cases.items():
        got = census_repo(_fake(answers), repo, pkg, "pypi", bad)
        if got.verdict != want:
            fails.append(f"{repo}: verdict {got.verdict} ({got.reason}), want {want}")
    rows = [census_repo(_fake(a), r, pkg, "pypi", bad) for r, (a, _) in cases.items()]
    if exit_code(rows) != 2 or exit_code([r for r in rows if r.verdict != "blind"]) != 1:
        fails.append("exit code: blind must be 2, a finding without blind 1")
    if exit_code([r for r in rows if r.verdict in ("ok", "absent")]) != 0:
        fails.append("exit code: ok/absent only must be 0")
    if not (act := next_action(rows, pkg, "pypi", bad)).startswith("o/bad: uv.lock locks"):
        fails.append(f"next action is not the first bad repo's relock: {act}")
    return fails


# --------------------------------------------------------------------------- CLI
def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ci-dep-census", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--package")
    ap.add_argument("--ecosystem", default="pypi", choices=sorted(ECOSYSTEMS))
    ap.add_argument("--bad", action="append", default=[], metavar="VERSION")
    ap.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME")
    ap.add_argument("--repos-file", action="append", default=[], metavar="FILE")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        fails = selftest()
        for f in fails:
            print(f"{GATE}: SELFTEST FAIL: {f}", file=sys.stderr)
        print(f"{GATE}: selftest {'FAILED' if fails else 'OK'}")
        return 1 if fails else 0
    if not a.package:
        ap.error("--package is required")
    try:
        repos = read_repos(a.repo, a.repos_file)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"{GATE}: DID NOT FINISH LOOKING -- {exc}", file=sys.stderr)
        return 2
    if not repos:
        print(f"{GATE}: DID NOT FINISH LOOKING -- no repos given (--repo / --repos-file)", file=sys.stderr)
        return 2
    if a.ecosystem == "npm" and (odd := [b for b in a.bad if not _SEMVER.match(b.strip())]):
        ap.error(f"--bad {odd[0]!r}: an npm version is full semver (1.46.0), or it never matches a lock")
    bad = set(a.bad)
    rows = [census_repo(gh, r, a.package, a.ecosystem, bad) for r in repos]
    action = next_action(rows, a.package, a.ecosystem, bad)
    code = exit_code(rows)
    if a.json:
        print(json.dumps({"package": a.package, "ecosystem": a.ecosystem, "bad": a.bad,
                          "verdict": {0: "ok", 1: "finding", 2: "could-not-look"}[code],
                          "repos": [asdict(r) for r in rows], "next_action": action}, indent=2))
    else:
        print(render(rows, a.package, a.bad))
        print(f"{GATE}: next action: {action}")
    return code


if __name__ == "__main__":
    sys.exit(main())
