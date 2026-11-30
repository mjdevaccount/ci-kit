"""ci-unread-fields must fire: a field nothing reads -> 1 (named), a frozen baseline -> 0, a read by
attribute / getattr in another module -> 0, a read only inside the defining file -> 1; no --dir /
--define / --base, a --define matching no tracked file, too few fields, a dir under its floor, or an
unparseable file -> 2. The clean line carries `N unread` for a probe to extract."""
from __future__ import annotations

import re
import subprocess

from _pylint_repo import again, pads, run
from conftest import write

ARGS = ("--dir", "app:2", "--define", "app/conf.py", "--define", "app/flags/", "--base", "Domain")
CONF = "from lib import Domain\n\n\nclass Conf(Domain):\n    url: str = 'x'\n    port: int = 80\n"
FLAGS = "from lib import Domain\n\n\nclass Streams(Domain):\n    enabled: bool = False\n"
READS_ALL = 'def f(c, s):\n    return c.url, getattr(c, "port"), s.enabled\n'


def _files(**extra: str) -> dict[str, str]:
    return {**pads("app", 2), "app/conf.py": CONF, "app/flags/streams.py": FLAGS, **extra}


def test_every_field_read_somewhere_is_clean_and_prints_the_count(new_repo) -> None:
    _, r = run(new_repo, "unread_fields", _files(**{"app/use.py": READS_ALL}), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"\b3 field\(s\).* 0 unread", r.stdout), r.stdout


def test_a_field_nobody_reads_fires_and_is_named_then_a_frozen_baseline_passes(new_repo) -> None:
    use = 'def f(c, s):\n    return c.url, s.enabled\n'
    repo, r = run(new_repo, "unread_fields", _files(**{"app/use.py": use}), *ARGS)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Conf.port" in r.stdout and "app/conf.py:6" in r.stdout, r.stdout
    assert again("unread_fields", repo, *ARGS, "--write-baseline").returncode == 0
    r = again("unread_fields", repo, *ARGS)
    assert r.returncode == 0 and "1 unread (all baselined)" in r.stdout, r.stdout + r.stderr


def test_a_field_added_to_a_defining_dir_fires(new_repo) -> None:
    repo, r = run(new_repo, "unread_fields", _files(**{"app/use.py": READS_ALL}), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr
    write(repo / "app/flags/more.py", "from lib import Domain\n\n\nclass More(Domain):\n    knob: int = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "app/flags/more.py"], check=True, capture_output=True)
    r = again("unread_fields", repo, *ARGS)
    assert r.returncode == 1 and "More.knob" in r.stdout, r.stdout + r.stderr


def test_a_read_inside_the_defining_file_is_not_a_read(new_repo) -> None:
    conf = CONF + "\n    def show(self):\n        return self.port\n"
    use = 'def f(c, s):\n    return c.url, s.enabled\n'
    _, r = run(new_repo, "unread_fields", _files(**{"app/conf.py": conf, "app/use.py": use}), *ARGS)
    assert r.returncode == 1 and "Conf.port" in r.stdout, r.stdout + r.stderr


def test_report_lists_each_unread_field_and_exits_0(new_repo) -> None:
    _, r = run(new_repo, "unread_fields", _files(), *ARGS, "--report")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 of 3 field(s) unread" in r.stdout and "Streams.enabled" in r.stdout, r.stdout


def test_missing_flags_a_vanished_surface_and_too_few_fields_are_blind(new_repo) -> None:
    repo, r = run(new_repo, "unread_fields", _files(**{"app/use.py": READS_ALL}),
                  "--dir", "app:2", "--base", "Domain")
    assert r.returncode == 2, r.stdout + r.stderr                       # no --define
    assert again("unread_fields", repo, "--dir", "app:2", "--define", "app/conf.py").returncode == 2  # no --base
    assert again("unread_fields", repo, "--define", "app/conf.py", "--base", "Domain").returncode == 2  # no --dir
    gone = again("unread_fields", repo, *ARGS, "--define", "app/settings_old.py")
    assert gone.returncode == 2 and "settings_old.py" in gone.stderr, gone.stdout + gone.stderr
    assert again("unread_fields", repo, *ARGS, "--field-floor", "10").returncode == 2
    wrong_base = again("unread_fields", repo, "--dir", "app:2", "--define", "app/conf.py", "--base", "Nope")
    assert wrong_base.returncode == 2, wrong_base.stdout + wrong_base.stderr   # zero fields = blind
    assert again("unread_fields", repo, *ARGS[:1], "app:50", *ARGS[2:]).returncode == 2


def test_an_unparseable_file_is_blind(new_repo) -> None:
    repo, _ = run(new_repo, "unread_fields", _files(**{"app/use.py": READS_ALL}), *ARGS)
    write(repo / "app/broken.py", "def f(:\n")
    subprocess.run(["git", "-C", str(repo), "add", "app/broken.py"], check=True, capture_output=True)
    assert again("unread_fields", repo, *ARGS).returncode == 2


def test_selftest_proves_both_directions(new_repo) -> None:
    _, r = run(new_repo, "unread_fields", _files(), "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr
