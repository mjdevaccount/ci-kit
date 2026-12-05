#!/usr/bin/env python3
"""consumer_words -- no tracked file under the given paths names a word on the caller's deny-list.

WHY. A reusable package, collection or library must not know who consumes it: an application,
host, account or domain name in its source, tests or docs ties it to one consumer and leaks that
consumer when the package is public. The rule existed as one repository's test (a workspace of
packages held to one deny-list); every other repository that wanted it would have copied it, so it
lives in the kit and the WORDS stay the caller's.

THE DENY FILE HOLDS DIGESTS, NEVER WORDS. A public repository cannot carry the words it refuses,
so the caller's deny file lists sha256 digests of them (`--digest WORD` prints one), and a
finding prints the digest prefix in place of the word. That is why this is not a gitleaks / semgrep
custom rule: both take their patterns as plain text in a config file the repository has to commit.
Every finding prints its repo-relative path, which can spell a word (a NAME hit always does) --
that path is already public in the tree it names, and the fix is the rename.
`--digest` refuses (exit 2) a word no scanned token can ever produce -- a `.`, a space, a leading
or doubled separator -- because a digest that cannot match is a deny entry that refuses nothing
while the gate reports OK; it hashes the form the matcher checks (lower-case, `_` read as `-`) and
says so when that differs from what was typed. `--digest-exact TOKEN` is the case-sensitive twin.

MATCHING (kept from the source test). A word is checked whole, with its `-`/`_` separators
normalised to `-` and removed, and as every run of up to four of its `-`/`_`/camelCase/digit pieces,
case-folded -- so `ACMEChain`, `acme0x`, `a_acme_b` all hit `acme`, while `acmex` does not. A
two-word name listed as `foo-bar` hits `foo_bar`, `FooBar` and `x_foo_bar`; the fused `foobar` has
no boundary to find, so list it as well.
`denied_exact` digests are matched case-SENSITIVELY on the whole token and its pieces (a word that
is ordinary English in lower case). Also refused, always: an email address outside the RFC 2606 /
6761 reserved names (`.example` `.invalid` `.test` `.localhost`, and example.com/.net/.org) --
an scp-style remote `user@host:path` too, named as one, since it names a host and a repository --
and an IPv4 address outside loopback, the RFC 5737 documentation ranges and the 255.x netmasks,
printed by kind only, so the log does not carry the address either. File NAMES are checked too,
relative to the `--path` that found them (the caller's layout above it is not the package's).

GRANTS. `own_subject` maps a digest to the path prefixes where that word is the package's own
subject (the vendor API it adapts); everywhere else it is still refused. A grant whose word is not
on `denied` is a broken deny file (exit 2); a grant no scanned file under its prefix still uses is
a finding -- the grant list only shrinks. A grant of `.` (or `/`, `./`) is exit 2: a whole-repo grant
is the word off the list, not a grant. So is a grant that covers a whole `--path` (the path or one of
its parents): inside that path the word would be off the list too.

DENY FILE (JSON; keys starting `_` are comments):

  {"denied": ["<sha256 of a lower-case word>", ...],
   "denied_exact": ["<sha256 of a case-sensitive token>", ...],
   "own_subject": {"<sha256 from denied>": ["path/prefix", ...]}}

Every tracked regular file under each `--path` is read (a symlink is judged by its NAME and its
target STRING, which is in the blob; a gitlink by NAME); each path must yield at least one text
file of its own. Keep the deny file outside every `--path`: its own hex digests can contain a short
a-f word. A file
that is not UTF-8 is exit 2 unless its suffix is declared binary (the hidden-Unicode gate's list
plus `--binary-suffix`). Exit 0 clean, 1 findings, 2 could not look (bad deny file, a path with
nothing to read, an unreadable file, a tracked file not on disk, a grant covering a whole
`--path`, a `--path` with a `..` segment, git failed, or a mode flag -- `--selftest`, `--digest` --
mixed with `--deny`/`--path`, which would exit 0 without ruling the tree). With
`CI_KIT_CONSUMER_WORDS_RECEIPT` set, a finished scan writes `read=N findings=N` there; the reusable
workflow requires it, so an exit 0 that never scanned (`-h` in args) is red.

  ci-consumer-words --deny FILE --path DIR [--path DIR ...] [--root DIR] [--binary-suffix .EXT]
  ci-consumer-words --digest WORD [--digest WORD ...] [--digest-exact TOKEN ...]
  ci-consumer-words --selftest
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import ipaddress
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence

from ci_kit import discover, site_lint
from ci_kit import hidden_unicode as hu

GATE = "consumer-words"

_RAW = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
_PIECE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?!\.?\d)")
_RESERVED_TLDS = (".example", ".invalid", ".test", ".localhost")
_RESERVED_DOMAINS = ("example.com", "example.net", "example.org")   # RFC 2606 sec 3
_DOC_NETS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))
# A LAN / tailnet / link-local address names one network: keyed PER ADDRESS (digest prefix), so a
# second one is a second finding key. A public-looking match is usually a four-part version string
# (a lockfile version like 1.7.x.y), so it keeps the one shared kind key: a version bump is not a new key.
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"))
_HEX64 = re.compile(r"[0-9a-f]{64}")
_KEYS = {"denied", "denied_exact", "own_subject"}
_EXACT_WORD = re.compile(r"[A-Za-z0-9]+")
RECEIPT_ENV = "CI_KIT_CONSUMER_WORDS_RECEIPT"
_MAX_RUN = 4


def sha(word: str) -> str:
    return hashlib.sha256(word.encode("utf-8")).hexdigest()


def candidates(raw: str) -> set[str]:
    """Every case-folded form one raw token is checked as (see MATCHING)."""
    pieces = [p.lower() for part in re.split(r"[-_]", raw) for p in _PIECE.findall(part)]
    low = raw.lower()
    out = {low, re.sub(r"[-_]", "-", low), re.sub(r"[-_]", "", low)}
    for i in range(len(pieces)):
        for j in range(i + 1, min(len(pieces), i + _MAX_RUN) + 1):
            out |= {"-".join(pieces[i:j]), "".join(pieces[i:j])}
    return out


def digest_of(word: str, *, exact: bool = False) -> tuple[str, str]:
    """(sha256, the form it is OF) for a deny-file entry -- or ValueError when no scanned token can
    ever produce WORD, because a digest that cannot match is a deny entry that refuses nothing while
    the gate reports OK. `denied` is matched lower-cased with `-`/`_` read as `-`, so that is the
    form hashed; `denied_exact` is one case-sensitive run of letters and digits."""
    if exact:
        if not _EXACT_WORD.fullmatch(word):
            raise ValueError("an exact token is letters and digits only -- a separator splits it, so "
                             "its digest could never match; list each piece")
        return sha(word), word
    if not _RAW.fullmatch(word):
        raise ValueError("holds a character outside A-Z a-z 0-9 and inner -/_ -- a scanned token never "
                         "contains one, so its digest could never match; list the pieces either side")
    form = re.sub(r"[-_]", "-", word.lower())
    assert form in candidates(form)
    return sha(form), form


def digest_reach(word: str, *, exact: bool = False) -> str | None:
    """Where a valid entry for WORD is NARROWER than a reader would assume, the sentence saying so."""
    if exact:
        if len(_PIECE.findall(word)) > 1:
            return ("an exact multi-piece token matches only as a whole `-`/`_` part, never inside a longer "
                    "camelCase token -- list its pieces too, or use --digest")
        return None
    n = len([q for part in re.split(r"[-_]", word) for q in _PIECE.findall(part)])
    if n > _MAX_RUN:
        return (f"{n} pieces > {_MAX_RUN}: it matches only as a whole token, never inside a longer one "
                f"-- list a shorter run of its pieces too")
    return None


@dataclasses.dataclass(frozen=True)
class Deny:
    denied: frozenset[str]
    exact: frozenset[str] = frozenset()
    grants: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)


def word_hits(text: str, deny: Deny) -> set[str]:
    """Digests of every deny-listed word in `text` (lower-case set and the case-sensitive set)."""
    found: set[str] = set()
    for raw in _RAW.findall(text):
        found |= {d for w in candidates(raw) if (d := sha(w)) in deny.denied}
        if deny.exact:
            tokens = {t for part in re.split(r"[-_]", raw) for t in (part, *_PIECE.findall(part))}
            found |= {d for t in tokens if (d := sha(t)) in deny.exact}
    return found


def address_hits(text: str) -> set[str]:
    """Every email outside the reserved TLDs and IPv4 outside the documentation ranges, by KIND
    (the domain, or a private address, only as a digest prefix), so a finding never prints what it
    refuses."""
    found: set[str] = set()
    for m in _EMAIL.finditer(text):
        dom = m.group(1).lower()
        if dom.endswith(_RESERVED_TLDS) or any(dom == d or dom.endswith("." + d) for d in _RESERVED_DOMAINS):
            continue
        # `git@host:owner/repo` is an scp-style remote, not a mailbox -- still refused (it names a
        # host and a repository), but called what it is
        kind = "scp-style remote" if text[m.end():m.end() + 1] == ":" else "email address"
        found.add(f"{kind} (domain sha256:{sha(dom)[:12]})")
    for ip in _IPV4.findall(text):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if any(addr in net for net in _DOC_NETS) or _netmask(addr):
            continue
        if any(addr in net for net in _PRIVATE_NETS):
            found.add(f"private IPv4 address (sha256:{sha(str(addr))[:12]})")
        else:
            found.add("IPv4 address outside loopback and the documentation ranges")
    return found


def _netmask(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """255.x.x.x with contiguous one bits (255.255.255.0) is a mask, not a host."""
    n = int(addr)
    inv = ~n & 0xFFFFFFFF
    return n >> 24 == 0xFF and inv & (inv + 1) == 0


def _granted(rel: str, prefixes: Sequence[str]) -> bool:
    return any(rel == p or rel.startswith(p + "/") for p in prefixes)


def _broken(path: pathlib.Path, why: str) -> SystemExit:
    print(f"{GATE}: DID NOT FINISH LOOKING -- deny file {path}: {why}", file=sys.stderr)
    return SystemExit(2)


def _digests(path: pathlib.Path, key: str, value: object) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and _HEX64.fullmatch(v) for v in value):
        raise _broken(path, f"`{key}` must be a list of lower-case sha256 hex digests (`--digest WORD`)")
    return frozenset(value)


def load_deny(path: pathlib.Path) -> Deny:
    """The caller's deny file, or exit 2 naming what is wrong with it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise _broken(path, f"{type(exc).__name__}: {exc}") from None
    if not isinstance(data, dict):
        raise _broken(path, "must be a JSON object")
    unknown = sorted(k for k in data if not k.startswith("_") and k not in _KEYS)
    if unknown:
        raise _broken(path, f"unknown key(s) {unknown}; known: {sorted(_KEYS)}")
    denied = _digests(path, "denied", data.get("denied", []))
    exact = _digests(path, "denied_exact", data.get("denied_exact", []))
    if not denied and not exact:
        raise _broken(path, "no digest at all -- a deny-list of nothing refuses nothing")
    raw = data.get("own_subject", {})
    if not isinstance(raw, dict):
        raise _broken(path, "`own_subject` must map a digest to a path prefix or a list of them")
    grants: dict[str, tuple[str, ...]] = {}
    for digest, where in raw.items():
        if not _HEX64.fullmatch(digest):
            raise _broken(path, "an own_subject key is not a lower-case sha256 hex digest")
        if digest not in denied:
            raise _broken(path, f"own_subject grant sha256:{digest[:12]} is not on `denied` (stale grant)")
        where = [where] if isinstance(where, str) else where
        if not isinstance(where, list) or not where or not all(isinstance(w, str) and w.strip() for w in where):
            raise _broken(path, f"own_subject sha256:{digest[:12]} needs one or more non-empty path prefixes")
        grants[digest] = tuple(site_lint.norm_dir(w) for w in where)
        if "." in grants[digest]:
            raise _broken(path, f"own_subject sha256:{digest[:12]} grants the whole repository "
                                f"(`.`, `/` or `./`) -- that is not a grant, it is the word off the list")
    return Deny(denied, exact, grants)


@dataclasses.dataclass
class Scan:
    findings: list[str] = dataclasses.field(default_factory=list)
    blind: list[str] = dataclasses.field(default_factory=list)
    text: int = 0
    binary: int = 0


def _judge(rel: str, where: str, text: str, deny: Deny, used: set[tuple[str, str]], out: Scan) -> None:
    for d in sorted(word_hits(text, deny)):
        owners = [p for p in deny.grants.get(d, ()) if _granted(rel, (p,))]
        if owners:
            used.update((d, p) for p in owners)
        else:
            out.findings.append(f"{hu.escaped(rel)}:{where}: word sha256:{d[:12]}")
    out.findings.extend(f"{hu.escaped(rel)}:{where}: {k}" for k in sorted(address_hits(text)))


def scan(root: pathlib.Path, deny: Deny, paths: Sequence[str], binary: frozenset[str]) -> Scan:
    out, used, seen, texts = Scan(), set(), set(), set()
    out.blind.extend(
        f"grant sha256:{digest[:12]} -> {g} covers ALL of --path {d}: inside it the word is off the list, "
        f"not granted -- narrow the grant to the files that are its subject"
        for digest, prefixes in deny.grants.items() for g in prefixes for d in paths
        if d == g or d.startswith(g + "/"))
    for d in paths:
        read = 0
        for rel in discover.tracked((d,), suffix="", root=root):
            if rel in seen:
                read += rel in texts
                continue
            seen.add(rel)
            _judge(rel, "name", rel if d == "." else rel[len(d) + 1:], deny, used, out)
            p = root / rel
            if p.is_symlink():
                with contextlib.suppress(OSError):  # the target STRING is in the blob, wherever it points
                    _judge(rel, "link", os.readlink(p), deny, used, out)
                continue
            if p.is_dir():
                continue
            if not p.is_file():
                out.blind.append(f"{hu.escaped(rel)} is tracked but not on disk")
                continue
            text = hu._read_one(p, rel, hu.escaped(rel), binary, out)  # type: ignore[arg-type]
            if text is None:
                continue
            read += 1
            texts.add(rel)
            out.text += 1
            for ln, line in enumerate(text.split("\n"), start=1):
                _judge(rel, str(ln), line, deny, used, out)
        if not read:
            out.blind.append(f"--path {d} holds no tracked text file -- nothing under it was read")
    for digest, prefixes in deny.grants.items():
        out.findings.extend(
            f"grant sha256:{digest[:12]} -> {p}: no scanned file under it carries the word; drop the grant"
            for p in prefixes if (digest, p) not in used)
    return out


def _checked(root: pathlib.Path, deny_path: pathlib.Path, paths: Sequence[str], binary: frozenset[str],
             seen: Scan) -> list[str]:
    got = scan(root, load_deny(deny_path), paths, binary)
    seen.text, seen.binary = got.text, got.binary
    if got.blind:
        for f in got.findings:
            print(f"CONSUMER {f}")
        print(f"{GATE}: DID NOT FINISH LOOKING -- {len(got.blind)} problem(s):", file=sys.stderr)
        for b in got.blind:
            print(f"  {b}", file=sys.stderr)
        raise SystemExit(2)
    return got.findings


def _report(found: Sequence[str], seen: Scan) -> None:
    for f in found:
        print(f"CONSUMER {f}")
    if found:
        print(f"{GATE}: {len(found)} finding(s). A package names no consumer: use a generic word, an "
              f"RFC 2606 domain (example.com, *.example, *.test), an RFC 5737 address -- or, for the package's own subject, "
              f"an own_subject grant in the deny file.")
    else:
        print(f"{GATE}: OK -- {seen.text} tracked text file(s) clean ({seen.binary} binary)")
    receipt = os.environ.get(RECEIPT_ENV)
    if receipt:
        pathlib.Path(receipt).write_text(f"read={seen.text} findings={len(found)}\n", encoding="utf-8")


def _gate(argv: Sequence[str], root: pathlib.Path | None, deny: pathlib.Path | None, paths: Sequence[str],
          binary: frozenset[str]) -> int:
    seen = Scan()
    if "--selftest" not in argv and (deny is None or not paths):
        print(f"{GATE}: need --deny FILE and at least one --path DIR -- a gate told to rule nothing "
              f"cannot look", file=sys.stderr)
        return 2
    base = site_lint.gate_root(root) if "--selftest" not in argv else pathlib.Path(".")
    return site_lint.check(
        list(argv), gate=GATE, selftest=selftest, scanned=lambda: seen.text, scan_dirs=tuple(paths),
        scan=lambda: _checked(base, site_lint.under(base, deny), paths, binary, seen),  # type: ignore[arg-type]
        report=lambda found: _report(found, seen))


# ---------------------------------------------------------------- selftest (both directions)

def _predicate_fails() -> list[str]:
    word, tok = "zebra", "QZX"
    pair = ("alpha", "beta")
    deny = Deny(frozenset({sha(word), sha("-".join(pair))}), frozenset({sha(tok)}))
    w, p, t = sha(word), sha("-".join(pair)), sha(tok)
    fails: list[str] = []
    for shape in (f"symbol {word.upper()} here", f"{word.upper()}Chain", f"{word}0x", f"a_{word}_b",
                  f"{word.title()}Client"):
        if word_hits(shape, deny) != {w}:
            fails.append(f"MISSED the word in {shape!r}")
    # a FUSED spelling has no piece boundary to find: list it fused too (`alphabeta` below)
    for joined in ("-".join(pair), "_".join(pair), "AlphaBeta", "x_alpha_beta_test"):
        if word_hits(joined, deny) != {p}:
            fails.append(f"MISSED the two-piece word in {joined!r}")
    if word_hits("".join(pair), dataclasses.replace(deny, denied=deny.denied | {sha("".join(pair))})) != {
            sha("".join(pair))}:
        fails.append("MISSED the fused spelling listed fused")
    if word_hits(f"an {tok}_FLAG env", deny) != {t} or word_hits(f"{tok}Host", deny) != {t}:
        fails.append("MISSED the case-sensitive token")
    if word_hits(f"the {tok.lower()} of it, {word}x, {word}ueue, alphabet", deny):
        fails.append("FALSE POSITIVE on a longer word or the lower-cased exact token")
    mail, ip = "@".join(("ops", "corp.io")), ".".join(("10", "1", "2", "3"))
    if len(address_hits(f"{mail} and {ip}.")) != 2:
        fails.append(f"MISSED a real email or private address: {address_hits(mail + ' ' + ip)}")
    if "corp.io" in " ".join(address_hits(mail)):
        fails.append("an email finding printed the domain it refuses")
    lan, lan2 = ".".join(("192", "168", "7", "9")), ".".join(("100", "70", "1", "2"))
    v1, v2 = ".".join(("1", "7", "12", "25")), ".".join(("1", "7", "13", "0"))  # versions, not hosts
    keys = address_hits(f"{lan} {lan2} {v1} {v2}")
    if len(keys) != 3 or lan in " ".join(keys) or "IPv4 address outside loopback and the documentation ranges" not in keys:
        fails.append(f"private addresses not keyed one per address, or a version split / printed: {keys}")
    if address_hits("ops@vendor.example u:pw@db:5432 127.0.0.1 192.0.2.7 300.1.1.1 1.2.3.4.5 "
                    "a@example.com b@mail.example.org mask 255.255.255.0 255.255.0.0"):
        fails.append("FALSE POSITIVE on a reserved domain, documentation address or netmask")
    if address_hits("255.255.1.0 255.0.255.0") != {"IPv4 address outside loopback and the documentation ranges"}:
        fails.append("a non-contiguous 255.x address passed as a netmask")
    if not any(h.startswith("scp-style remote") for h in address_hits("git" + "@" + "corp.io:o/r.git")):
        fails.append("an scp-style remote was not refused as one")
    fails += _digest_fails()
    return fails


def _digest_fails() -> list[str]:
    """--digest must only hand out a digest the gate can MATCH: every accepted shape round-trips
    through word_hits on its own spelling, and every shape no token can produce is refused."""
    fails: list[str] = []
    for word in ("zebra", "Zebra", "ZEBRA", "zebra_crossing", "Alpha-Beta", "x9", "ab_cd-ef"):
        d, _ = digest_of(word)
        camel = "".join(x.title() for x in re.split(r"[-_]", word))   # one entry holds every spelling
        for text in (f"use {word} here", f"use {word.lower()} here", f"use {word.replace('_', '-')} here",
                     f"use {word.replace('-', '_')} here", f"a {camel}Client"):
            if word_hits(text, Deny(frozenset({d}))) != {d}:
                fails.append(f"--digest {word!r} printed a digest {text!r} never matches")
    for tok in ("QZX", "FooBar", "v2"):
        d, _ = digest_of(tok, exact=True)
        if word_hits(f"a {tok} b", Deny(frozenset(), frozenset({d}))) != {d}:
            fails.append(f"--digest-exact {tok!r} printed a digest its own spelling never matches")
    for word in ("corp.io", "a b", "-x", "x-", "x__y", "caf\u00e9", "", "a/b"):
        try:
            digest_of(word)
            fails.append(f"--digest ACCEPTED {word!r}, which no scanned token can produce")
        except ValueError:
            pass
    for tok in ("Q-Z", "Q_Z", "Q.Z", ""):
        try:
            digest_of(tok, exact=True)
            fails.append(f"--digest-exact ACCEPTED {tok!r}, which a separator always splits")
        except ValueError:
            pass
    return fails


def _run_quiet(root: pathlib.Path, paths: Sequence[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = _gate([], root, pathlib.Path("deny.json"), paths, hu.BINARY_SUFFIXES)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 2
    return rc, buf.getvalue()


def _repo_fails(tmp: pathlib.Path) -> list[str]:
    zw = sha("zebra")
    deny = json.dumps({"denied": [zw]})
    grant = json.dumps({"denied": [zw], "own_subject": {zw: "pkg/adapters"}})
    cases = {  # name: (files, paths, want rc, text the output must hold)
        "bad": ({"pkg/a.py": "ok = 1\nZebraClient()\n"}, ["pkg"], 1, f"pkg/a.py:2: word sha256:{zw[:12]}"),
        "good": ({"pkg/a.py": "ok = 1\n", "pkg/logo.png": b"\x89PNG\x00\xff"}, ["pkg"], 0,
                 "1 tracked text file(s) clean (1 binary)"),
        "name": ({"pkg/zebra_rows.md": "rows\n"}, ["pkg"], 1, "zebra_rows.md:name: word"),
        "out-of-scope": ({"pkg/a.py": "x\n", "app/b.py": "zebra\n"}, ["pkg"], 0, "clean"),
        "blind-latin1": ({"pkg/a.md": b"caf\xe9\n"}, ["pkg"], 2, "re-save it as UTF-8"),
        "blind-empty-path": ({"pkg/logo.png": b"\x89PNG\x00\xff"}, ["pkg"], 2, "--path pkg holds no"),
        "granted": ({"pkg/adapters/z.py": "zebra\n", "pkg/core.py": "x\n"}, ["pkg"], 0, "clean"),
        "grant-elsewhere": ({"pkg/adapters/z.py": "zebra\n", "pkg/core.py": "zebra\n"}, ["pkg"], 1,
                            "pkg/core.py:1: word"),
        "grant-unused": ({"pkg/adapters/z.py": "x\n"}, ["pkg"], 1, "-> pkg/adapters: no scanned file"),
        "stale-grant": ({"pkg/a.py": "x\n"}, ["pkg"], 2, "stale grant"),
        "empty-deny": ({"pkg/a.py": "x\n"}, ["pkg"], 2, "refuses nothing"),
        # the caller's own layout ABOVE --path is not the package's name
        "name-above-path": ({"zebra/pkg/a.py": "x\n"}, ["zebra/pkg"], 0, "clean"),
        # a nested --path that holds only binaries read nothing, whatever its parent read
        "blind-nested": ({"pkg/a.py": "x\n", "pkg/sub/logo.png": b"\x89PNG\x00\xff"}, ["pkg", "pkg/sub"], 2,
                         "--path pkg/sub holds no"),
        "grant-root": ({"pkg/a.py": "zebra\n"}, ["pkg"], 2, "grants the whole repository"),
        "grant-bad-key": ({"pkg/a.py": "x\n"}, ["pkg"], 2, "not a lower-case sha256"),
        "grant-covers-path": ({"pkg/a.py": "zebra\n"}, ["pkg"], 2, "covers ALL of --path pkg"),
        # a narrow grant under a whole-repo scan is still a grant, not the word off the list
        "grant-under-root": ({"pkg/adapters/z.py": "zebra\n", "pkg/core.py": "x\n"}, ["."], 0, "clean"),
        # a nested --path whose text was read under its parent is NOT blind
        "nested-read": ({"pkg/a.py": "x\n", "pkg/sub/b.py": "y\n"}, ["pkg", "pkg/sub"], 0, "clean"),
    }
    denies = {"granted": grant, "grant-elsewhere": grant, "grant-unused": grant, "grant-under-root": grant,
              "stale-grant": json.dumps({"denied": [sha("x")], "own_subject": {zw: "pkg"}}),
              "empty-deny": json.dumps({"denied": []}),
              "grant-root": json.dumps({"denied": [zw], "own_subject": {zw: "./"}}),
              "grant-bad-key": json.dumps({"denied": [zw], "own_subject": {"Q" * 64: "pkg"}}),
              "grant-covers-path": json.dumps({"denied": [zw], "own_subject": {zw: "pkg"}})}
    fails: list[str] = []
    for name, (files, paths, want, needle) in cases.items():
        root = tmp / name
        root.mkdir()
        for rel, body in {**files, "deny.json": denies.get(name, deny)}.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
        rc, out = _run_quiet(root, paths)
        if name == "grant-bad-key" and "Q" * 12 in out:
            fails.append("grant-bad-key: printed the malformed key")
        if rc != want or needle not in out:
            fails.append(f"{name}: exit {rc} (want {want}), output lacks {needle!r}: {out.strip()[:300]}")
        if name not in ("name", "name-above-path") and "zebra" in out.lower():  # a NAME hit prints its path
            fails.append(f"{name}: the output spelled the denied word: {out.strip()[:300]}")
    return fails


def selftest() -> list[str]:
    receipt = os.environ.pop(RECEIPT_ENV, None)   # the proof's inner scans must never write a receipt
    try:
        fails = _predicate_fails()
        with tempfile.TemporaryDirectory() as d:
            try:
                fails += _repo_fails(pathlib.Path(d))
            except (OSError, subprocess.CalledProcessError) as exc:
                fails.append(f"could not build the selftest repos: {type(exc).__name__}: {exc}")
        return fails
    finally:
        if receipt is not None:
            os.environ[RECEIPT_ENV] = receipt


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = site_lint.args_parser("ci-consumer-words", __doc__)
    ap.add_argument("--deny", type=pathlib.Path, default=None, metavar="FILE",
                    help="the caller's deny file (JSON of sha256 digests; see the module doc)")
    ap.add_argument("--path", action="append", default=[], metavar="DIR",
                    help="a repo-relative directory to rule (repeatable; each must yield a text file)")
    ap.add_argument("--binary-suffix", type=hu._suffix, action="append", default=[], metavar=".EXT",
                    help="one more suffix to skip unread when its bytes are not UTF-8")
    ap.add_argument("--digest", action="append", default=[], metavar="WORD",
                    help="print the `denied` digest of WORD (of its lower-case, `-`-joined form) and exit")
    ap.add_argument("--digest-exact", action="append", default=[], metavar="TOKEN",
                    help="print the case-sensitive `denied_exact` digest of TOKEN and exit")
    ap.add_argument("--selftest", action="store_true", help="prove the gate fires and stays quiet")
    args = ap.parse_args(argv)
    modes = [f for f, on in (("--digest/--digest-exact", args.digest or args.digest_exact),
                             ("--selftest", args.selftest)) if on]
    if modes and (args.deny is not None or args.path) or len(modes) > 1:
        print(f"{GATE}: {' + '.join(modes)} with {'--deny/--path' if len(modes) == 1 else 'each other'} "
              f"-- a mode flag exits 0 without ruling the tree, so a gate run carrying one would go "
              f"green unscanned; run each on its own", file=sys.stderr)
        return 2
    if args.digest or args.digest_exact:
        rows = [(w, False) for w in args.digest] + [(w, True) for w in args.digest_exact]
        out, bad = [], 0
        for word, exact in rows:
            try:
                digest, form = digest_of(word, exact=exact)
            except ValueError as exc:
                print(f"{GATE}: --digest{'-exact' if exact else ''} entry {len(out) + bad + 1}: {exc}",
                      file=sys.stderr)
                bad += 1
                continue
            if form != word:
                print(f"{GATE}: entry {len(out) + bad + 1} hashed as its matched form (lower-case, `_` "
                      f"read as `-`); for a case-sensitive token use --digest-exact", file=sys.stderr)
            reach = digest_reach(word, exact=exact)
            if reach:
                print(f"{GATE}: entry {len(out) + bad + 1}: {reach}", file=sys.stderr)
            out.append(digest)
        if bad:
            return 2
        print("\n".join(out))
        return 0
    flags = ["--selftest"] if args.selftest else []
    up = [p for p in args.path if ".." in re.split(r"[\\/]", p)]
    if up:
        print(f"{GATE}: --path {up[0]!r} has a `..` segment -- name the directory itself", file=sys.stderr)
        return 2
    paths = [site_lint.norm_dir(p) for p in args.path]
    return _gate(flags, args.root, args.deny, paths, hu.BINARY_SUFFIXES | frozenset(args.binary_suffix))


if __name__ == "__main__":
    sys.exit(main())
