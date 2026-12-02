"""mcp_contract_selftest -- `ci-mcp-contract --selftest`: every check fails on a planted defect.

Two halves. The PURE half drives lint() and snapshot_diff() on hand-built tool lists (no Node.js).
The END-TO-END half runs the real pinned Inspector against a stdio fake server written here, so the
pass is the path a caller gets: pagination, the `--env` hand-off, a rename through run() exiting 1,
a dead server exiting 2 -- and THE INSPECTOR IS TRANSPARENT: every spec field the fake serves
(`title`, `outputSchema`, all four hints, `icons`, `execution`, `_meta`) comes back byte-equal, so an Inspector upgrade
that starts rewriting tools turns this red in the kit before any caller's snapshot does. Without
Node.js the end-to-end half cannot run, and the selftest exits 2: half a proof is not a pass.
"""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import shutil
import sys
import tempfile

from ci_kit import mcp_contract as mc

#: A stdio MCP server serving the tools in the JSON file argv[1], two per page; `$FAKE_SUFFIX`
#: (if the gate passed it) is appended to every name, which proves `--env` reaches the server.
FAKE_SERVER = """\
import json, os, sys
tools = json.load(open(sys.argv[1], encoding="utf-8"))
suffix = os.environ.get("FAKE_SUFFIX", "")
tools = [dict(t, name=t["name"] + suffix) for t in tools]
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        out = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
               "serverInfo": {"name": "fake", "version": os.environ.get("FAKE_VER", "0")}}
    elif method == "tools/list":
        at = int((msg.get("params") or {}).get("cursor") or 0)
        out = {"tools": tools[at:at + 2]}
        if at + 2 < len(tools):
            out["nextCursor"] = str(at + 2)
    elif "id" in msg:
        out = {}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}) + chr(10))
    sys.stdout.flush()
"""


def tool(name: str, ro: bool | None = True, destructive: bool | None = None, desc: str = "Use when testing.") -> dict:
    ann: dict = {}
    if ro is not None:
        ann["readOnlyHint"] = ro
    if destructive is not None:
        ann["destructiveHint"] = destructive
    return {"name": name, "description": desc, "inputSchema": {"type": "object"}, "annotations": ann}


BASE = [tool("get_apple"), tool("list_birch"), tool("log_cedar", False, False), tool("delete_dune", False, True),
        tool("get_ember")]
RICH = {"name": "rich_tool", "title": "Rich tool", "description": "Every spec field a tool may carry.",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "string", "description": "an input"}},
                        "required": ["x"]},
        "outputSchema": {"type": "object", "properties": {"y": {"type": "number"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "icons": [{"src": "https://example.org/tool.png", "mimeType": "image/png", "sizes": ["48x48"]}],
        "execution": {"taskSupport": "optional"},
        "_meta": {"example.org/toolset": "core"}}


def _pure_fails(forbid: list) -> list[str]:
    fails: list[str] = []
    if mc.lint(BASE, forbid):
        fails.append(f"a clean list produced findings: {mc.lint(BASE, forbid)}")
    if mc.snapshot_diff(BASE, list(reversed(BASE))):
        fails.append("serving order alone turned the snapshot red")
    diff = mc.snapshot_diff(BASE, [tool("get_apple_v2"), *BASE[1:]])
    if not any("added" in d and "get_apple_v2" in d for d in diff) or not any(
            "removed" in d and "'get_apple'" in d for d in diff):
        fails.append(f"a rename did not name both sides: {diff[:2]}")
    if not mc.snapshot_diff(BASE, [tool("get_apple", desc="Something else."), *BASE[1:]]):
        fails.append("a reworded description did not turn the diff red")
    if not mc.snapshot_diff(BASE, [*BASE[:3], tool("delete_dune", False, False), *BASE[4:]]):
        fails.append("a flipped destructiveHint did not turn the diff red")
    one, true = (dict(BASE[0], inputSchema={"type": "object", "default": v}) for v in (1, True))
    if not mc.snapshot_diff([one, *BASE[1:]], [true, *BASE[1:]]):
        fails.append("a schema value moving from 1 to true did not turn the diff red (dict equality says 1 == True)")
    found = " ".join(mc.lint([tool("a_tool", ro=None), tool("b_tool", False, None), tool("c_tool", desc=" "),
                              tool("d_tool"), tool("d_tool")], []))
    for want in ("a_tool: no readOnlyHint", "b_tool: not read-only and no destructiveHint",
                 "c_tool: empty description", "d_tool: served more than once"):
        if want not in found:
            fails.append(f"missed finding {want!r}: {found}")
    if not mc.lint([], []):
        fails.append("an empty tools/list was not a finding")
    hits = mc.lint([tool("Shop_placeSimpleOrder"), tool("submit_thing"), tool("replacement_cost")], forbid)
    if len(hits) != 2 or "replacement_cost" in " ".join(hits):
        fails.append(f"forbidden-name matching is wrong (camelCase must hit, a near-miss must not): {hits}")
    return fails


def _quiet(fn, *args, **kw) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*args, **kw)
    return rc, buf.getvalue()


def _e2e_fails(tmp: pathlib.Path, forbid_path: pathlib.Path) -> list[str]:
    fails: list[str] = []
    server = tmp / "fake_server.py"
    server.write_text(FAKE_SERVER, encoding="utf-8")
    tools_file = tmp / "tools.json"

    def target(tools: list[dict]) -> list[str]:
        tools_file.write_text(json.dumps(tools), encoding="utf-8")
        return [sys.executable, str(server), str(tools_file)]

    served = mc.mcp_inspector.list_tools(target([*BASE, RICH]), timeout_s=60)
    if len(served) != 6:
        fails.append(f"pagination: the Inspector returned {len(served)} of 6 tools served over 3 pages")
    by_name = {t.get("name"): t for t in served}
    if mc.render(by_name.get("rich_tool") or {}) != mc.render(RICH):  # JSON text: True never equals 1
        fails.append(f"the Inspector did not pass a tool through unchanged: served {RICH} got {by_name.get('rich_tool')}")
    suffixed = mc.mcp_inspector.list_tools(target(BASE[:1]), env=["FAKE_SUFFIX=_x"], timeout_s=60)
    if [t.get("name") for t in suffixed] != ["get_apple_x"]:
        fails.append(f"--env did not reach the server: {[t.get('name') for t in suffixed]}")
    snap = tmp / "snap.json"
    runs = {
        "write": _quiet(mc.run, "write", snap, forbid_file=forbid_path, target=target(BASE), timeout_s=60),
        "check": _quiet(mc.run, "check", snap, forbid_file=forbid_path, target=target(BASE), timeout_s=60),
        "version bump": _quiet(mc.run, "check", snap, target=target(BASE), env=["FAKE_VER=9"], timeout_s=60),
        "rename": _quiet(mc.run, "check", snap, target=target([tool("get_apple_v2"), *BASE[1:]]), timeout_s=60),
        "missing snapshot": _quiet(mc.run, "check", tmp / "missing.json", target=target(BASE), timeout_s=60),
        "dead server": _quiet(mc.run, "check", snap, target=[sys.executable, "-c", "pass"], timeout_s=20),
    }
    want = {"write": 0, "check": 0, "version bump": 0, "rename": 1, "missing snapshot": 2, "dead server": 2}
    for case, (rc, out) in runs.items():
        if rc != want[case]:
            fails.append(f"run() {case}: exit {rc}, want {want[case]}: {out.strip()[-400:]}")
    if "get_apple_v2" not in runs["rename"][1]:
        fails.append("the rename's finding does not name the new tool")
    return fails


def selftest() -> int:
    fails: list[str] = []
    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = pathlib.Path(tmp_s)
        forbid_path = tmp / "forbid.txt"
        forbid_path.write_text("# comment\n(^|_)(place|submit)(_|$)\n", encoding="utf-8")
        fails += _pure_fails(mc.load_patterns(forbid_path))
        # a broken pure check is a finding (1) whether or not the Inspector half can run
        if not fails and shutil.which("node") is None:
            print(f"{mc.GATE}: selftest DID NOT FINISH -- node is not on PATH, so the Inspector half is unproved")
            return 2
        if not fails:
            try:
                fails += _e2e_fails(tmp, forbid_path)
            except mc.CouldNotLook as exc:
                print(f"{mc.GATE}: selftest DID NOT FINISH -- the Inspector half could not run: {exc}")
                return 2
    for f in fails:
        print(f"selftest: {f}")
    print(f"{mc.GATE}: selftest OK" if not fails else f"{mc.GATE}: SELFTEST FAILED")
    return 1 if fails else 0
