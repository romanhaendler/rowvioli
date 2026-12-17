import os
import resource
import signal
import stat
import subprocess

import pytest
from conftest import ROWVIOLI


def test_key_new_writes_a_private_key_with_mode_600_and_a_public_key(rv):
    r = rv.run("key", "new")
    assert r.returncode == 0, r.stderr
    private, public = rv.dir / "worker.key", rv.dir / "worker.pub"
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    assert private.read_text().strip() and public.read_text().strip()
    assert private.read_text() != public.read_text()


def test_key_new_never_overwrites_an_existing_key(rv):
    assert rv.run("key", "new").returncode == 0
    before = (rv.dir / "worker.key").read_text()
    assert rv.run("key", "new").returncode != 0
    assert (rv.dir / "worker.key").read_text() == before


def test_key_new_after_the_private_key_was_lost_names_the_way_out(rv):
    assert rv.run("key", "new").returncode == 0
    (rv.dir / "worker.key").unlink()
    r = rv.run("key", "new")
    assert r.returncode == 1 and "worker.pub exists, not overwriting it" in r.stderr, r.stderr
    assert "remove worker.pub" in r.stderr and "apply" in r.stderr, r.stderr


def test_key_new_that_cannot_write_worker_pub_leaves_no_worker_key_behind(rv):
    (rv.dir / "worker.pub").symlink_to(rv.dir / "nowhere")  # a dangling link: not there, and not to be created
    for _ in range(2):  # the second call fails as the first, not at a worker.key the first left behind
        r = rv.run("key", "new")
        assert r.returncode == 1 and r.stderr.strip() == f"{rv.dir / 'worker.pub'}: File exists", r.stderr
        assert not (rv.dir / "worker.key").exists()


def test_key_new_that_cannot_write_worker_key_whole_leaves_no_part_of_it(rv):
    def limit():  # files of at most 10 bytes: the write fails, past its creation
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (10, 10))
    r = subprocess.run([ROWVIOLI, "key", "new"], cwd=rv.dir, env=rv._env(None), capture_output=True, text=True,
                       timeout=60, preexec_fn=limit)
    assert r.returncode == 1 and r.stderr.strip() == f"{rv.dir / 'worker.key'}: File too large", r.stderr
    assert not (rv.dir / "worker.key").exists() and not (rv.dir / "worker.pub").exists()


def test_key_new_twice_gives_different_pairs(rv):
    assert rv.run("key", "new").returncode == 0
    first = (rv.dir / "worker.pub").read_text()
    (rv.dir / "worker.key").unlink()
    (rv.dir / "worker.pub").unlink()
    assert rv.run("key", "new").returncode == 0
    assert (rv.dir / "worker.pub").read_text() != first


def test_version_prints_the_installed_version(rv):
    from importlib.metadata import version
    r = rv.run("--version")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == version("rowvioli")


def test_key_new_help_names_new_and_what_it_writes(rv):
    r = rv.run("key", "new", "--help")
    assert r.returncode == 0 and "new" in r.stdout and "worker.key" in r.stdout and "worker.pub" in r.stdout
    assert r.stdout.startswith("usage: rowvioli key new [-h]"), r.stdout  # its own, not that of `key`


def test_key_new_says_that_the_private_key_is_not_to_be_committed_and_writes_no_gitignore(rv):
    r = rv.run("key", "new")
    assert "not to be committed" in r.stdout and "worker.key" in r.stdout, r.stdout
    assert not (rv.dir / ".gitignore").exists()


def test_key_new_in_a_folder_it_cannot_write_names_the_file_and_the_cause(rv):
    if os.geteuid() == 0:
        pytest.skip("root writes where nobody may")
    folder = rv.dir / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        r = rv.run("key", "new", cwd=folder)
    finally:
        folder.chmod(0o700)
    assert r.returncode == 1 and "worker.key" in r.stderr and "Permission denied" in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


@pytest.mark.parametrize("mode", [0o640, 0o604])
def test_a_private_key_that_others_may_read_is_used_with_a_warning(rv, mode):
    assert rv.run("init").returncode == 0 and rv.run("key", "new").returncode == 0
    key = rv.dir / "worker.key"
    assert rv.run("run").stderr == ""  # mode 600: nothing said
    key.chmod(mode)
    r = rv.run("run")
    assert r.returncode == 0 and r.stderr == (
        f"the key file {key} may be read by its group or others (mode {mode:o}): chmod 600 {key}, or for a mounted "
        "secret, which chmod cannot change, give the mount that mode (Kubernetes: defaultMode: 0400)\n"), r.stderr
