"""The CLI form of a consumer's repo registry: which repos a GitHub-plane command reads.

A library caller passes its own list (`registry=` callables, `slugs` arguments); a CLI reads a FILE:
one repo per line, `OWNER/NAME`, or a bare `NAME` when `--owner` is given; `#` starts a comment;
blank lines are skipped; `-` is stdin (so `my-registry --list | python -m ... --owner o --repos-file -`
needs no file). Anything else is a RegistryError -- bad arguments, exit 2 at the CLI -- never a
shorter list: a registry line the reader drops is a repo nothing reads.

Libraries checked (2026-12-06): argparse's `fromfile_prefix_chars` reads ARGUMENTS from a file, not a
list of values with comments; the repo list's schema is the consumer's (JSON, YAML, a database), so
this reads the one shape every consumer can print.
"""
from __future__ import annotations

import pathlib
import re
import sys

_SLUG = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
_NAME = re.compile(r"[A-Za-z0-9][\w.-]*")


class RegistryError(ValueError):
    """The registry cannot be read as a list of repos (bad arguments: exit 2 at a CLI)."""


def read(path: str, owner: str | None = None) -> list[str]:
    """`path` ('-' = stdin) -> [OWNER/NAME], in file order, duplicates refused. A bare NAME needs `owner`."""
    if owner is not None and not _NAME.fullmatch(owner):
        raise RegistryError(f"--owner {owner!r} is not a GitHub account name")
    try:
        text = sys.stdin.read() if path == "-" else pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        raise RegistryError(f"{path}: unreadable ({type(e).__name__}: {e})") from e
    out: list[str] = []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.split("#", 1)[0].strip()
        if not s:
            continue
        if owner is not None and _NAME.fullmatch(s) and "/" not in s:
            s = f"{owner}/{s}"
        if not _SLUG.fullmatch(s) or ".." in s:
            raise RegistryError(f"{path}:{n}: {s!r} is not OWNER/NAME" + ("" if owner else " (a bare NAME needs --owner)"))
        if s.lower() in {x.lower() for x in out}:
            raise RegistryError(f"{path}:{n}: {s} is listed twice")
        out.append(s)
    if not out:
        raise RegistryError(f"{path}: lists no repo")
    return out


def one_owner(slugs: list[str]) -> tuple[str, list[str]]:
    """[OWNER/NAME] -> (OWNER, [NAME]) when every repo shares one owner, else RegistryError."""
    owners = {s.split("/")[0].lower() for s in slugs}
    if len(owners) != 1:
        raise RegistryError(f"the registry spans {len(owners)} owners ({', '.join(sorted(owners))}): one owner per run")
    return slugs[0].split("/")[0], [s.split("/")[1] for s in slugs]


def selftest() -> list[str]:
    import tempfile

    f: list[str] = []
    with tempfile.TemporaryDirectory() as d:
        def put(name: str, body: str) -> str:
            p = pathlib.Path(d) / name
            p.write_text(body, encoding="utf-8")
            return str(p)
        good = put("good.txt", "# repos\n\nacme/app  # the app\ntools\n")
        if read(good, owner="acme") != ["acme/app", "acme/tools"]:
            f.append(f"a registry with comments, blanks and a bare name was misread: {read(good, owner='acme')}")
        if one_owner(read(good, owner="acme")) != ("acme", ["app", "tools"]):
            f.append("one_owner did not split one owner's repos")
        for why, path, owner in (("a bare name with no --owner", good, None),
                                 ("a bad slug", put("bad.txt", "acme/app\nnot a repo\n"), None),
                                 ("a dotted escape", put("dots.txt", "acme/..\n"), None),
                                 ("a duplicate (case-blind)", put("dup.txt", "acme/app\nACME/App\n"), None),
                                 ("an empty registry", put("empty.txt", "# nothing\n"), None),
                                 ("a missing file", str(pathlib.Path(d) / "none.txt"), None),
                                 ("a bad --owner", good, "no/slash")):
            try:
                got = read(path, owner)
            except RegistryError:
                continue
            f.append(f"{why} was read as a list, not refused: {got}")
        try:
            one_owner(["acme/app", "other/app"])
            f.append("two owners were taken as one")
        except RegistryError:
            pass
    return f


if __name__ == "__main__":
    fails = selftest()
    for x in fails:
        print(f"  SELFTEST FAIL: {x}")
    print(f"registry: selftest {'FAILED' if fails else 'OK'}")
    sys.exit(1 if fails else 0)
