"""The superseded runner image sweep: a rebuild's OLD image (dangling, still keep-labelled) goes; the
pinned image and one a container still uses stay.

sh/supervisor.sh labels every runner image it builds with the keep label, so the per-tick
`image prune --filter label!=<keep>` never takes the pinned one. The label stays on the image after
the next rebuild retags the runner tag, so every superseded image was kept forever (a consumer's VM:
eight of them, 3.3 GB each). superseded_sweep removes them by plain `docker rmi` -- never -f, so an
image a running runner pins is refused and stays.

Held on the PACKAGED function in real bash: `guest` runs the guest's command locally, and a fake
`docker` on PATH models the VM's images (one "id tagged keep inuse" line each), applies the listing's
filters, refuses an in-use image as dockerd does, and fails the run on any forced remove.

A missing bash FAILS in CI (`$CI` set) and skips only on a workstation without it.
"""

from __future__ import annotations

import os
import subprocess

from _supervisor_sh import bash_path, sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
PIN = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64
BUSY = "sha256:" + "c" * 64
FOREIGN = "sha256:" + "d" * 64
METRIC = "kit_runner_vm_superseded_images_removed_total"

# images: one "id tagged(0/1) keep(0/1) inuse(0/1)" line each; every argv is appended to calls
FAKE_DOCKER = r"""#!/usr/bin/env bash
D="$(dirname "$0")"
printf '%s\n' "$*" >> "${D}/calls"
case "$1" in
  images)
    [ -e "${D}/images_fail" ] && exit 1
    shift; dangling=""; label=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -f) case "$2" in dangling=true) dangling=1 ;; label=*) label="${2#label=}" ;; *) exit 9 ;; esac; shift 2 ;;
        -q|--no-trunc) shift ;;
        *) exit 9 ;;
      esac
    done
    while read -r id tagged keep _; do
      [ -n "${dangling}" ] && [ "${tagged}" != 0 ] && continue
      if [ -n "${label}" ]; then { [ "${label}" = "kit.keep=1" ] && [ "${keep}" = 1 ]; } || continue; fi
      echo "${id}"
    done < "${D}/images" ;;
  rmi)
    shift
    for a in "$@"; do case "$a" in -f|--force) echo FORCED >> "${D}/forced"; exit 1 ;; esac; done
    rc=0
    for id in "$@"; do
      line="$(grep "^${id} " "${D}/images")" || { echo "Error: No such image: ${id}" >&2; rc=1; continue; }
      if [ "$(cut -d' ' -f4 <<<"${line}")" = 1 ]; then
        echo "Error response from daemon: conflict: unable to delete ${id:7:12} - image is being used by running container" >&2
        rc=1; continue
      fi
      grep -v "^${id} " "${D}/images" > "${D}/images.new"; mv -f "${D}/images.new" "${D}/images"
      echo "Deleted: ${id}"
    done
    exit "${rc}" ;;
  *) exit 9 ;;
esac
"""


def _run(tmp_path, images: list[str], image_id: str, *, prior: str | None = None, images_fail: bool = False):
    vm = tmp_path / "vm"
    state = tmp_path / "state"
    vm.mkdir()
    state.mkdir()
    (vm / "docker").write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
    os.chmod(vm / "docker", 0o755)
    (vm / "images").write_text("".join(f"{x}\n" for x in images), encoding="utf-8", newline="\n")
    if images_fail:
        (vm / "images_fail").write_text("", encoding="utf-8")
    if prior is not None:
        (state / "superseded_images_removed_total").write_text(prior, encoding="utf-8")
    p = lambda x: str(x).replace(os.sep, "/")  # noqa: E731
    script = (
        "set -uo pipefail\n"
        # a function, exported into the guest's `bash -c` (a Windows path in PATH would split on its colon)
        f"docker() {{ bash '{p(vm)}/docker' \"$@\"; }}\nexport -f docker\n"
        f"STATE='{p(state)}'\nMP=kit_\nL_KEEP=kit.keep\nimage_id='{image_id}'\nmetrics=()\n"
        f"guest() {{ echo guest >> '{p(vm)}/guest_calls'; shift; \"$@\"; }}\n"
        + sh_function("emit", SUP) + "\n" + sh_function("superseded_sweep", SUP) + "\n"
        "superseded_sweep\nprintf '%s\\n' \"${metrics[@]}\"\n"
    )
    sh = tmp_path / "run.sh"
    sh.write_text(script, encoding="utf-8", newline="\n")
    r = subprocess.run([bash_path(), str(sh)], capture_output=True, text=True, check=False, timeout=60)
    assert r.returncode == 0, r.stderr
    assert not (vm / "forced").exists(), "docker rmi was called with -f: an in-use image would be taken"
    left = {line.split()[0] for line in (vm / "images").read_text(encoding="utf-8").splitlines() if line.strip()}
    persisted = state / "superseded_images_removed_total"
    return r, left, (persisted.read_text(encoding="utf-8") if persisted.exists() else None), vm


def _counter(r) -> list[str]:
    return [x for x in r.stdout.splitlines() if x.startswith(METRIC + " ")]


def test_must_fire_a_superseded_image_is_removed_and_counted(tmp_path):
    r, left, persisted, _ = _run(tmp_path, [f"{PIN} 1 1 1", f"{OLD} 0 1 0"], PIN, prior="5")
    assert OLD not in left, "the superseded (dangling, keep-labelled, unused) image must go"
    assert PIN in left
    assert _counter(r) == [f"{METRIC} 6"], r.stdout
    assert persisted == "6", "the counter is persisted in STATE, like the volume sweep's"


def test_must_not_fire_the_pinned_and_an_in_use_image_stay(tmp_path):
    # the pinned image dangling (a job untagged it) and the old one a running runner still uses:
    # both keep-labelled and dangling, neither may go; an unlabelled dangling one is the prune's
    r, left, persisted, vm = _run(
        tmp_path, [f"{PIN} 0 1 0", f"{BUSY} 0 1 1", f"{FOREIGN} 0 0 0"], PIN, prior="3"
    )
    assert left == {PIN, BUSY, FOREIGN}, left
    calls = (vm / "calls").read_text(encoding="utf-8")
    assert f"rmi {PIN}" not in calls, "the pinned image must never even be tried"
    assert f"rmi {BUSY}" in calls, "the in-use image is tried and REFUSED by dockerd, not skipped blind"
    assert _counter(r) == [f"{METRIC} 3"], r.stdout
    assert persisted == "3"


def test_must_not_fire_no_pin_no_sweep_and_the_counter_still_publishes(tmp_path):
    for i, pin in enumerate(("", "deadbeef")):
        d = tmp_path / str(i)
        d.mkdir()
        r, left, _, vm = _run(d, [f"{OLD} 0 1 0"], pin, prior="2")
        assert OLD in left, f"pin {pin!r}: without a sha256 pin nothing tells superseded from current"
        assert not (vm / "guest_calls").exists(), f"pin {pin!r}: no guest exec at all"
        assert _counter(r) == [f"{METRIC} 2"], r.stdout


def test_a_failed_listing_says_so_and_never_counts(tmp_path):
    r, left, persisted, _ = _run(tmp_path, [f"{OLD} 0 1 0"], PIN, prior="4", images_fail=True)
    assert OLD in left
    assert "superseded image sweep failed" in r.stderr, r.stderr
    assert _counter(r) == [f"{METRIC} 4"], r.stdout
    assert persisted == "4"


def test_a_lost_counter_file_restarts_at_zero(tmp_path):
    r, _, persisted, _ = _run(tmp_path, [f"{OLD} 0 1 0"], PIN, prior="not a number")
    assert _counter(r) == [f"{METRIC} 1"], r.stdout
    assert persisted == "1"


def test_the_disk_upkeep_runs_the_sweep_after_the_prune():
    disk = sh_function("maint_disk", SUP)
    assert disk.count("\n  superseded_sweep\n") == 1, "maint_disk must call superseded_sweep once"
    assert disk.index("docker image prune") < disk.index("\n  superseded_sweep\n") < disk.index("du_settled")
    fn = sh_function("superseded_sweep", SUP)
    assert "rmi -f" not in fn and "--force" not in fn and "fail_note" not in fn
