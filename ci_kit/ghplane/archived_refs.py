"""archived_refs -- does a live repository still lean on a repository its owner ARCHIVED?

WHY. Archiving fails nothing on the day: a reusable workflow, composite action, Renovate preset or
git dependency pinned to an archived repository keeps RESOLVING -- its tags simply never move
again, and its own workflows never run again. So a caller left behind reads green forever while
its gate freezes at the archive's commit, and a dispatch to a workflow there fails only when
someone needs it. A retirement's "zero live references" check is usually a one-off `git grep`
over every clone; this makes it a standing check, for every archived repository the caller names.

WHAT. The caller's per-repo GraphQL query also reads (QUERY_FIELDS), on each repository's DEFAULT
branch (`HEAD:`, what GitHub runs), every `.github/workflows/*` file and the config files a
dependency is declared in (FILES). A non-comment line naming `<owner>/<archived repo>` as a whole
name is an `archived-ref` finding, one per file (first line + count). A file GitHub returns
truncated, or as no text, is a finding too ("could not read"): a file this cannot read is not a
clean file.

NOT SEEN: composite actions under `.github/actions/` and scripts that build the name at run time;
prose (docs are history, not callers).

Pure: `pattern(archived_slugs)` builds the matcher from the CALLER's list (its registry);
`check(slug, payload, now, pat)` is one per-repo check; `selftest_into(check)` runs the must-fire
cases through the caller's own check callback.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable

# alias -> path. A GraphQL alias must be a name, so the paths get stable short ones.
FILES = {
    "ar_reno": "renovate.json", "ar_reno5": "renovate.json5", "ar_ghreno": ".github/renovate.json",
    "ar_ghreno5": ".github/renovate.json5", "ar_preset": "renovate/default.json5",
    "ar_py": "pyproject.toml", "ar_precommit": ".pre-commit-config.yaml",
}
_BLOB = "...on Blob{text isTruncated}"
QUERY_FIELDS = (" ar_wf:object(expression:\"HEAD:.github/workflows\"){...on Tree{entries{name object{%s}}}}" % _BLOB
                + "".join(f" {a}:object(expression:\"HEAD:{p}\"){{{_BLOB}}}" for a, p in FILES.items()))


def pattern(archived_slugs: Iterable[str]) -> re.Pattern[str] | None:
    """The matcher for `owner/name` of every archived repository; None when there are none."""
    names = sorted({s.strip() for s in archived_slugs if s and s.strip()})
    if not names:
        return None
    return re.compile(r"(?<![\w.-])(" + "|".join(re.escape(n) for n in names) + r")(?![\w-])", re.I)


def _strip_comment(path: str, line: str) -> str:
    s = line.strip()
    if s.startswith(("#", "//")):
        return ""
    # a trailing comment: YAML/TOML ` #`, JSON5 ` //` (a URL's `://` has no space before it)
    cut = re.search(r"\s//" if path.endswith((".json", ".json5")) else r"\s#", line)
    return line[:cut.start()] if cut else line


def scan_text(path: str, text: str, pat: re.Pattern[str]) -> tuple[int, str, int] | None:
    """(first line number, the archived name, how many lines) -- or None when no live line names one."""
    hits = [(n, m.group(1)) for n, raw in enumerate(text.splitlines(), 1)
            if (m := pat.search(_strip_comment(path, raw)))]
    return (hits[0][0], hits[0][1].lower(), len(hits)) if hits else None


def files_of(payload: dict) -> list[tuple[str, dict]]:
    """(path, blob) for every file the query read. An absent key or null object = no such file."""
    out = [(f".github/workflows/{e.get('name')}", e.get("object") or {})
           for e in ((payload.get("ar_wf") or {}).get("entries") or [])
           if str(e.get("name", "")).endswith((".yml", ".yaml"))]
    out += [(p, payload[a]) for a, p in FILES.items() if payload.get(a)]
    return out


def check(slug: str, payload: dict, now: dt.datetime, pat: re.Pattern[str] | None) -> list[dict]:
    """One repository's findings. `pat` None (nothing archived) = nothing to find."""
    if pat is None:
        return []
    short, out = slug.split("/")[-1], []
    for path, blob in files_of(payload):
        row = {"kind": "archived-ref", "repo": slug, "ref": f"{short}:{path}"}
        if blob.get("isTruncated") or not isinstance(blob.get("text"), str):
            out.append({**row, "detail": "could not read this file (truncated or no text) -- archived refs UNCHECKED"})
            continue
        hit = scan_text(path, blob["text"], pat)
        if hit:
            line, name, count = hit
            out.append({**row, "ref": f"{short}:{path}:{line}",
                        "detail": f"names ARCHIVED {name} on {count} live line(s) -- repoint it: an archived "
                                  "repo's tags never move and its workflows never run"})
    return out


def selftest_into(chk: Callable[[str, bool], None]) -> None:
    """Both directions, against a pattern built by `pattern()` from a fixture archive list."""
    pat = pattern(["acme/old-ci", " "])
    chk("archived_refs: a non-empty archive list yields a pattern, an empty one none",
        pat is not None and pattern([]) is None and pattern(["", " "]) is None)
    if pat is None:
        return
    now = dt.datetime(2026, 11, 27, tzinfo=dt.timezone.utc)

    def wf(**files: str) -> dict:
        return {"ar_wf": {"entries": [{"name": n, "object": {"text": t, "isTruncated": False}} for n, t in files.items()]}}

    bad = wf(**{"ci.yml": "jobs:\n  a:\n    uses: acme/old-ci/.github/workflows/x.yml@v1\n"
                          "  b:\n    uses: ACME/old-ci@v1\n"})
    got = check("o/r", bad, now, pat)
    chk(f"archived_refs: a reusable-workflow uses: of an archived repo fires, one row per file {got}",
        [(f["ref"], "2 live line" in f["detail"]) for f in got] == [("r:.github/workflows/ci.yml:3", True)])
    reno = {"ar_reno": {"text": '{"extends": ["github>acme/old-ci//renovate/x.json5"]}', "isTruncated": False}}
    chk("archived_refs: a Renovate extends of an archived preset fires",
        [f["ref"] for f in check("o/r", reno, now, pat)] == ["r:renovate.json:1"])
    git = {"ar_py": {"text": 'deps = ["x @ git+https://github.com/acme/old-ci.git@v1"]', "isTruncated": False}}
    chk("archived_refs: a git dependency on an archived repo fires", len(check("o/r", git, now, pat)) == 1)
    quiet = wf(**{"ci.yml": "# moved off acme/old-ci 2026-11-12\n"
                            "    uses: acme/kit/.github/workflows/x.yml@v1  # was acme/old-ci\n"
                            "    uses: acme/old-cix@v1\n",
                  "notes.txt": "uses: acme/old-ci@v1\n"})
    chk(f"archived_refs: comments, a live repo, a longer name and a non-workflow file stay quiet {check('o/r', quiet, now, pat)}",
        check("o/r", quiet, now, pat) == [])
    url = {"ar_reno5": {"text": '  "x": "https://github.com/acme/kit", // was acme/old-ci', "isTruncated": False}}
    chk("archived_refs: a JSON5 trailing comment is cut, a URL's :// is not", check("o/r", url, now, pat) == [])
    blind = {"ar_wf": {"entries": [{"name": "big.yml", "object": {"text": None, "isTruncated": True}}]}}
    chk("archived_refs: a truncated file is a could-not-read finding, never clean",
        ["UNCHECKED" in f["detail"] for f in check("o/r", blind, now, pat)] == [True])
    chk("archived_refs: a repo with none of the files is quiet", check("o/r", {"ar_wf": None}, now, pat) == [])
    chk("archived_refs: no pattern (nothing archived) finds nothing", check("o/r", bad, now, None) == [])


def selftest() -> list[str]:
    """selftest_into() collected as a list of failures ([] = pass)."""
    bad: list[str] = []
    selftest_into(lambda what, ok: None if ok else bad.append(what))
    return bad
