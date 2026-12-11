"""peak_mb is judged on the memory a runner HOLDS, not on page cache -- both ways, on the PACKAGED script.

list_runners prints each runner as "<repo> <name> <working set> <held>". held = anon + shmem +
file_mapped + kernel + sock from the container's memory.stat ('kernel' on 5.18+, else the sum of its
parts); the working set (memory.current - inactive_file) also counts active_file, page cache the kernel
drops before any OOM kill. note_peaks folds held into UNRECPEAK (<prefix>runner_mem_unreclaimable_max_bytes, what
the observer's CIRunnerPeakOverDeclared compares to peak_mb) and the working set into MEMPEAK, as before.

The case that made this: a consumer's unit job, 2026-12-11: working set
4524 MiB against peak_mb 4352 -- a red -- with held 3804 and active_file 986. Real bash runs the shipped
functions; `guest` is stubbed to run the in-VM script locally with /sys/fs/cgroup pointed at a fake tree,
and `docker` is a stub on PATH. A missing bash FAILS in CI and skips only on a workstation without it.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from _supervisor_sh import bash_path, sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
MIB = 1048576
PEAK_MB = 4352

# (container id, repo label or "" for a sibling, name, memory.current MiB or None = no cgroup, memory.stat MiB)
CACHE_HEAVY = {"anon": 3182, "kernel": 308, "slab": 292, "shmem": 45, "file_mapped": 269, "sock": 0,
               "active_file": 986, "inactive_file": 1300}
ANON_HEAVY = {"anon": 4100, "kernel": 300, "slab": 280, "shmem": 45, "file_mapped": 270, "sock": 0,
              "active_file": 0, "inactive_file": 0}
OLD_KERNEL = {"anon": 100, "shmem": 7, "file_mapped": 11, "sock": 5,  # distinct: dropping any one shows
              "slab": 10, "kernel_stack": 2, "pagetables": 3, "percpu": 1, "vmalloc": 4,
              "active_file": 50, "inactive_file": 20}
CONTAINERS = [
    ("c1", "big", "r-big-1-a", 5824, CACHE_HEAVY),
    ("c2", "app", "r-app-1-b", 4715, ANON_HEAVY),
    ("c3", "old", "r-old-1-c", 190, OLD_KERNEL),
    ("c4", "gone", "r-gone-1-d", None, None),
    ("c5", "", "buildx_buildkit_0", 600, {"anon": 500, "inactive_file": 100}),
]


def _posix(p: Path) -> str:
    """A PATH entry bash can split: Git Bash reads C:/x as two entries at the colon, so /c/x."""
    s = p.as_posix()
    return f"/{s[0].lower()}{s[2:]}" if len(s) > 1 and s[1] == ":" else s


def _listing_and_peaks(tmp: Path) -> tuple[list[str], dict[str, str]]:
    cg = tmp / "cg"
    for cid, _repo, _name, cur, stat in CONTAINERS:
        if cur is None:
            continue
        d = cg / "system.slice" / f"docker-{cid}.scope"
        d.mkdir(parents=True)
        (d / "memory.current").write_text(f"{cur * MIB}\n", encoding="utf-8")
        (d / "memory.stat").write_text("".join(f"{k} {v * MIB}\n" for k, v in stat.items()), encoding="utf-8",
                                       newline="\n")
    bindir = tmp / "bin"
    bindir.mkdir()
    rows = "".join(f"{cid} x{repo} {name}\\n" for cid, repo, name, _c, _s in CONTAINERS)
    (bindir / "docker").write_text(f"#!/usr/bin/env bash\nprintf '{rows}'\n", encoding="utf-8", newline="\n")
    os.chmod(bindir / "docker", 0o755)
    script = "\n".join([
        f"export PATH={_posix(bindir)!r}:$PATH",
        f"CG={cg.as_posix()!r}",
        "L_REPO=ci.repo",
        # the in-VM script, run here, reading the fake tree for /sys/fs/cgroup
        'guest() { shift; [ "$1" = bash ] && [ "$2" = -c ] || return 9; bash -c "${3//\\/sys\\/fs\\/cgroup/$CG}"; }',
        "declare -A MEMPEAK=() UNRECPEAK=()",
        'REPOS="big app old gone"',
        sh_function("list_runners", SUP),
        sh_function("runners_of", SUP),
        sh_function("note_peaks", SUP),
        'raw="$(list_runners)" || exit 7',
        'printf "%s\\n" "${raw}"',
        'note_peaks "$(runners_of "${raw}")"',
        'for r in "${!MEMPEAK[@]}"; do echo "WS ${r} ${MEMPEAK[${r}]}"; done',
        'for r in "${!UNRECPEAK[@]}"; do echo "HELD ${r} ${UNRECPEAK[${r}]}"; done',
    ])
    fd, path = tempfile.mkstemp(suffix=".sh")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("set -uo pipefail\n" + script + "\n")
    try:
        out = subprocess.run([bash_path(), path], capture_output=True, text=True, check=False)
    finally:
        os.unlink(path)
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    peaks = {" ".join(ln.split()[:2]): ln.split()[2] for ln in lines if ln.startswith(("WS ", "HELD "))}
    return [ln for ln in lines if not ln.startswith(("WS ", "HELD "))], peaks


def test_list_runners_prints_working_set_and_held_per_runner(tmp_path: Path) -> None:
    listing, _ = _listing_and_peaks(tmp_path)
    assert listing == [
        f"big r-big-1-a {4524 * MIB} {3804 * MIB}",  # 3182 + 45 + 269 + 308 (kernel holds slab)
        f"app r-app-1-b {4715 * MIB} {4715 * MIB}",
        f"old r-old-1-c {170 * MIB} {143 * MIB}",  # no kernel line: 100 + 7 + 11 + 5 (sock) + parts 20
        "gone r-gone-1-d - -",  # no cgroup: unmeasured, never 0
        f"@sib {500 * MIB}",  # siblings still sum their working set
    ]


def test_a_cache_heavy_runner_is_under_peak_and_an_anon_heavy_one_is_over(tmp_path: Path) -> None:
    _, peaks = _listing_and_peaks(tmp_path)
    budget = PEAK_MB * MIB
    # the 2026-12-11 job: the working set beats peak_mb on page cache alone; held does not
    assert int(peaks["WS big"]) > budget >= int(peaks["HELD big"])
    # no cache to blame: held beats peak_mb, so CIRunnerPeakOverDeclared still fires
    assert int(peaks["HELD app"]) > budget
    assert "HELD gone" not in peaks and "WS gone" not in peaks  # unmeasured publishes nothing (CIRunnerMemUnmeasured)


def test_the_held_gauge_is_published() -> None:
    publish = sh_function("publish", SUP)
    assert 'runner_mem_unreclaimable_max_bytes{repo=\\"${r}\\"} ${UNRECPEAK[${r}]}' in publish
