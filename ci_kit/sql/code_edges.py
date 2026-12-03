"""ci_kit.sql.code_edges -- which module reads and which writes each table, from the application's
own SQL. A READER, not a gate: it reports what it found and how much of the SQL it could read.

WHAT IT ANSWERS. A database catalog knows which view reads which table; it cannot know which python
module writes which table, because the application does the writing. This reader walks the python
files under the directories it is given, reads every SQL value with `sqlast` (the parser every SQL
gate here shares: f-strings, `+` chains and named constants folded, docstrings and `re.*` patterns
skipped) and emits one edge per (module, table, kind):

  writes   the table is the TARGET of an INSERT / UPDATE / DELETE / MERGE / TRUNCATE (a CTE's
           data-modifying statement included), a CREATE TABLE .. AS, or a SELECT .. INTO
  reads    the table appears in a statement that does not write it -- the SELECT feeding an
           INSERT, an UPDATE's FROM, a DELETE's USING, a MERGE's source

THE TARGET, NOT EVERY TABLE UNDER THE VERB. A reader that counts every table inside an INSERT node
as written says `INSERT INTO a SELECT .. FROM b` writes `b`: a materialized view then reads as
written by code that only reads it.

A table both written and read in one statement (`INSERT INTO t SELECT .. FROM t`) is `writes` only.

Only schema-qualified names (`schema.table`) are edges: an unqualified name is a CTE alias as often
as it is a table, and a map that guessed would be wrong silently. Names are Postgres-normalised
(unquoted folds to lower case, quoted keeps its case). A name with a hole in it (`s.{t}`, an
f-string the fold could not resolve) is not an edge either, and neither is any name in a value whose
hole is GLUED to a word (`s.t{x}`, `{x}_raw.t`: the fill spaces the hole off, so the name parses as a
different, wrong one). Both are counted in `holes`, so the map says how many table references it
could not name.

COVERAGE IS PART OF THE ANSWER. A value sqlglot cannot parse, or a module python cannot parse, is
counted in `failed` and named in `unparsed`; the rest of the tree is still read. A map that dropped
what it could not read would be indistinguishable from a complete one. A directory that does not
exist, a glob that matches nothing, or a DIR (all of a pattern's matches together) holding no python file is exit 2: the reader
did not look there, and an empty map from it would read as "no edges".

  python -m ci_kit.sql.code_edges ROOT --dirs DIR [DIR ...] --out FILE.json   (or @ARGS_FILE)

`DIR` is relative to ROOT; `*` matches one path segment (`app/plugins/*/repositories`), expanded in
sorted order. Files are `DIR/*.py`, not recursive. Exit 0 written, 2 could not look.
"""

from __future__ import annotations

import ast
import json
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from ci_kit import site_lint
from ci_kit.sql import sqlast

#: statement nodes that WRITE; `targets` names the table(s) each one writes
WRITE_NODES: tuple[type[exp.Expression], ...] = (exp.Insert, exp.Update, exp.Delete, exp.Merge,
                                                 exp.TruncateTable, exp.Create, exp.Into)


class NotLooked(Exception):
    """The scope named nothing readable: no edges were looked for."""


def table_name(tbl: exp.Table) -> str:
    """`schema.table`, or the bare name when unqualified (callers keep only qualified ones)."""
    return ".".join(str(p) for p in (tbl.db, tbl.name) if p)


def targets(node: exp.Expression) -> list[exp.Table]:
    """The table(s) a write node writes: `INSERT INTO t (cols)` and `CREATE TABLE t (cols) AS` wrap
    `t` in a Schema, TRUNCATE lists several, the rest (`SELECT .. INTO t` included) hold it as `this`."""
    if isinstance(node, exp.TruncateTable):
        return [t for t in node.expressions if isinstance(t, exp.Table)]
    this = node.this
    if isinstance(this, exp.Schema):
        this = this.this
    return [this] if isinstance(this, exp.Table) else []


def statement_edges(stmt: exp.Expression, holes: list[str] | None = None) -> list[tuple[str, str]]:
    """[(table, "reads"|"writes")] for one parsed statement, first-seen order, no repeats.

    `holes` collects the qualified names that hold an unresolved fold hole (never edges)."""
    stmt = normalize_identifiers(stmt.copy(), dialect="postgres")   # a Site is shared: never mutate it
    written = {table_name(t) for n in stmt.find_all(*WRITE_NODES) for t in targets(n)}
    out: list[tuple[str, str]] = []
    for tbl in stmt.find_all(exp.Table):
        name = table_name(tbl)
        if "." not in name:
            continue
        if sqlast.INTERP in name.lower():
            if holes is not None:
                holes.append(name)
            continue
        edge = (name, "writes" if name in written else "reads")
        if edge not in out:
            out.append(edge)
    return out


def expand_dirs(root: pathlib.Path, dirs: Sequence[str]) -> list[str]:
    """Each DIR as root-relative posix paths, `*` patterns expanded sorted. Raises NotLooked."""
    out: list[str] = []
    for d in dirs:
        d = d.strip("/")
        if "*" in d:
            hits = sorted(p.relative_to(root).as_posix() for p in root.glob(d) if p.is_dir())
            if not hits:
                raise NotLooked(f"--dirs {d}: the pattern matches no directory under {root}")
        elif not (root / d).is_dir():
            raise NotLooked(f"--dirs {d}: not a directory under {root}")
        else:
            hits = [d]
        if not any(any((root / h).glob("*.py")) for h in hits):
            raise NotLooked(f"--dirs {d}: no python file in it (renamed or emptied?)")
        out.extend(h for h in hits if h not in out)
    return out


def code_edges(root: pathlib.Path | str, dirs: Sequence[str]) -> dict[str, Any]:
    """{edges: [{src, dst, kind}], parsed, failed, files, holes, unparsed: [str]}. Raises NotLooked.

    `parsed`/`failed` count SQL values; a module python cannot parse is one `failed`. `holes` counts
    table references the reader could not name (a hole in a qualified name)."""
    root = pathlib.Path(root)
    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    unparsed: list[str] = []
    holes: list[str] = []
    parsed = files = 0
    for d in expand_dirs(root, dirs):
        for path in sorted((root / d).glob("*.py")):
            files += 1
            rel = f"{d}/{path.name}"
            try:
                source = path.read_text(encoding="utf-8-sig")
                tree = ast.parse(source, filename=rel)
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:  # blind-ok: counted in `failed`
                unparsed.append(f"{rel}: the module could not be read ({type(exc).__name__}: {exc})")
                continue
            for site in sqlast.sites(rel, source, tree, on_unparsed=lambda e: unparsed.append(str(e))):
                parsed += 1
                for stmt in site.statements:
                    if site.glued:   # no name in it can be trusted: every table reference is a hole
                        holes.extend(table_name(t) for t in stmt.find_all(exp.Table))
                        continue
                    for name, kind in statement_edges(stmt, holes):
                        if (rel, name, kind) not in seen:
                            seen.add((rel, name, kind))
                            edges.append({"src": rel, "dst": name, "kind": kind})
    return {"edges": edges, "parsed": parsed, "failed": len(unparsed), "files": files,
            "holes": len(holes), "unparsed": unparsed}


def main(argv: Sequence[str] | None = None) -> int:
    # `@FILE`: one argument per line, `#` comment lines skipped (the kit's args-file shape)
    ap = site_lint._ArgsFileParser(prog="python -m ci_kit.sql.code_edges", fromfile_prefix_chars="@",
                                   description="which module reads and writes which table")
    ap.add_argument("root", help="the tree the --dirs are relative to")
    ap.add_argument("--dirs", nargs="+", required=True, help="directories to read (`*` = one segment)")
    ap.add_argument("--out", required=True, help="where to write the JSON ('-' = stdout)")
    args = ap.parse_args(argv)
    try:
        result = code_edges(args.root, args.dirs)
    except NotLooked as exc:
        print(f"code-edges: DID NOT FINISH LOOKING: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 -- a crash is "did not look", never a written map
        print(f"code-edges: DID NOT FINISH LOOKING: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, indent=1, sort_keys=True) + "\n"
    try:
        if args.out == "-":
            sys.stdout.write(text)
        else:
            pathlib.Path(args.out).write_text(text, encoding="utf-8")
    except OSError as exc:   # 1 is "findings" in the kit's contract; an unwritten map is "did not finish"
        print(f"code-edges: DID NOT FINISH: could not write {args.out}: {exc}", file=sys.stderr)
        return 2
    print(f"code-edges: {len(result['edges'])} edges from {result['files']} files "
          f"({result['parsed']} SQL values parsed, {result['failed']} not; {result['holes']} unnamed "
          f"table references)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
