"""share_locks: two on-demand guests may book ONE host reserve only when the kit names the lock that
keeps them apart -- and the render hands that lock to each guest's supervisor, so the rule and the
code that honours it name the same file. Both directions of every rule, and the render key absent
for a kit that declares nothing (the golden renders stay byte-identical: test_runners_must_fire.py).
"""

from __future__ import annotations

import copy
import json
import pathlib

import pytest

from ci_kit.runners import KitError, kit_from_dict, render, validate

yaml = pytest.importorskip("yaml")

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "runners" / "golden"
LOCK = "/run/ci/slice-drill.lock"


def _kit_dict() -> dict:
    return yaml.safe_load((GOLDEN / "kit.yml").read_text(encoding="utf-8"))


def _cfg() -> tuple[dict, str]:
    text = (GOLDEN / "runners.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text), text


def _two_sharers(cfg: dict) -> dict:
    """A second on-demand guest inside the drill reserve, beside pool-c."""
    cfg = copy.deepcopy(cfg)
    cfg["host"]["cpu_overcommit"] = 1.5  # its 2 cores are overcommit, as a stopped guest's are
    cfg["guests"]["pool-d"] = {"vmid": 207, "cores": 2, "ram_mb": 2500, "state": "on_demand", "shares": "drill"}
    return cfg


def test_two_sharers_without_a_lock_are_refused():
    cfg, _ = _cfg()
    f = validate(_two_sharers(cfg), kit_from_dict(_kit_dict()))
    assert any("reserve drill is shared by 2 guests" in x and "share_locks" in x for x in f), f


def test_two_sharers_with_a_declared_lock_are_accepted():
    cfg, _ = _cfg()
    d = _kit_dict()
    d["share_locks"] = {"drill": LOCK}
    assert validate(_two_sharers(cfg), kit_from_dict(d)) == []


def test_a_lock_for_another_reserve_does_not_excuse_two_sharers():
    cfg, _ = _cfg()
    d = _kit_dict()
    d["share_locks"] = {"slack": LOCK}
    assert validate(_two_sharers(cfg), kit_from_dict(d))


def test_each_sharer_must_still_fit_the_reserve_alone():
    cfg, _ = _cfg()
    cfg = _two_sharers(cfg)
    cfg["guests"]["pool-d"]["ram_mb"] = 3001
    d = _kit_dict()
    d["share_locks"] = {"drill": LOCK}
    assert any("exceeds reserve drill" in x for x in validate(cfg, kit_from_dict(d)))


def test_the_render_carries_the_lock_only_for_a_vm_in_a_locked_reserve():
    cfg, text = _cfg()
    d = _kit_dict()
    d["share_locks"] = {"drill": LOCK}
    kit = kit_from_dict(d)
    sealed = json.loads(render(cfg, text, "sealed_runners", kit))
    assert sealed["slice_lock"] == LOCK
    socket = json.loads(render(cfg, text, "runners", kit))
    assert "slice_lock" not in socket
    # no share_locks declared: no key at all, so an existing render is unchanged byte for byte
    assert "slice_lock" not in json.loads(render(cfg, text, "sealed_runners", kit_from_dict(_kit_dict())))


@pytest.mark.parametrize("locks", [
    {"drill": "run/ci/x.lock"},                                  # relative
    {"drill": "/run/ci/x"},                                      # not a .lock
    {"drill": 5},
    {"drill": LOCK, "slack": LOCK},                              # two reserves, one lock
    ["x"],
])
def test_a_malformed_share_lock_is_refused(locks):
    d = _kit_dict()
    d["share_locks"] = locks
    with pytest.raises(KitError):
        kit_from_dict(d)
