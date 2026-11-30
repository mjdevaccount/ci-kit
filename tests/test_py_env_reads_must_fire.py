"""ci-py-env-reads must fire: a raw read in a file not in the baseline -> 1, a grown count -> 1, a
baselined count / an exempt file / an exempt dir / a write or whole-env copy -> 0; no --dir, a dir
under its floor, or a file that will not parse -> 2."""
from __future__ import annotations

from _pylint_repo import again, pads, run
from conftest import write

ARGS = ("--dir", "app:2", "--exempt", "app/settings.py", "--exempt", "app/flags/")
READ = 'import os\n\nURL = os.environ.get("APP_URL", "http://x")\n'
TWO = READ + 'PORT = int(os.getenv("APP_PORT", "80"))\n'


def _files(**extra: str) -> dict[str, str]:
    return {**pads("app", 2), **extra}


def test_a_raw_read_in_a_new_file_fires_then_a_frozen_baseline_passes(new_repo) -> None:
    repo, r = run(new_repo, "py_env_reads", _files(**{"app/client.py": READ}), *ARGS)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "app/client.py" in r.stdout + r.stderr, r.stdout + r.stderr
    assert again("py_env_reads", repo, *ARGS, "--write-baseline").returncode == 0
    assert again("py_env_reads", repo, *ARGS).returncode == 0


def test_a_grown_count_fires(new_repo) -> None:
    repo, _ = run(new_repo, "py_env_reads", _files(**{"app/client.py": READ}), *ARGS, "--write-baseline")
    write(repo / "app/client.py", TWO)
    r = again("py_env_reads", repo, *ARGS)
    assert r.returncode == 1 and "app/client.py" in r.stdout + r.stderr, r.stdout + r.stderr


def test_the_exempt_file_and_dir_are_the_config_surface(new_repo) -> None:
    files = _files(**{"app/settings.py": TWO, "app/flags/streams.py": TWO, "app/flagsx.py": "x = 1\n"})
    _, r = run(new_repo, "py_env_reads", files, *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr


def test_an_exempt_dir_does_not_cover_a_sibling_sharing_its_prefix(new_repo) -> None:
    _, r = run(new_repo, "py_env_reads", _files(**{"app/flagsx.py": READ}), *ARGS)
    assert r.returncode == 1 and "app/flagsx.py" in r.stdout + r.stderr, r.stdout + r.stderr


def test_a_write_and_a_whole_environment_copy_are_not_reads(new_repo) -> None:
    src = 'import os\nimport subprocess\n\nos.environ["X"] = "1"\nsubprocess.run(["t"], env=dict(os.environ))\n'
    _, r = run(new_repo, "py_env_reads", _files(**{"app/spawn.py": src}), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr


def test_no_dir_a_dir_under_its_floor_and_an_unparseable_file_are_blind(new_repo) -> None:
    repo, r = run(new_repo, "py_env_reads", _files(), "--exempt", "app/settings.py")
    assert r.returncode == 2, r.stdout + r.stderr
    assert again("py_env_reads", repo, "--dir", "app:50").returncode == 2
    write(repo / "app/broken.py", "def f(:\n")
    import subprocess
    subprocess.run(["git", "-C", str(repo), "add", "app/broken.py"], check=True, capture_output=True)
    assert again("py_env_reads", repo, *ARGS).returncode == 2


def test_selftest_proves_both_directions(new_repo) -> None:
    _, r = run(new_repo, "py_env_reads", _files(), "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr
