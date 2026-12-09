"""The pools job word-splits the options the repository takes into borg create."""

import os
import pathlib
import stat
import subprocess

JOB = pathlib.Path(__file__).resolve().parents[1] / "backup.d" / "87-pools-borg.sh"


def _exe(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


# the command line borg keeps with the last archive: no chunker option means buzhash
BUZHASH_LAST = "borg create --stats --compression lz4 /backup/pools::x /pools"


def _run(tmp_path, last_command_line=None, extra_env=None):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    pool = tmp_path / "pool"
    pool.mkdir()
    (pool / "disk.qcow2").write_bytes(b"x")

    # one ready pool directory from the resolver
    _exe(bindir / "isardvdi-backup-pool-paths", f'printf "%s\\n" "{pool}"\n')
    # hermetic: no real per-repo lock, so the test is parallelism-safe
    _exe(bindir / "flock", "exit 0\n")
    # fake borg: one argv entry per line, each call framed by a CALL line
    argv = tmp_path / "argv"
    existing = ""
    if last_command_line is not None:
        # an existing repository: init refuses, list reports the last archive
        existing = (
            'case "$1 $2" in "init "*) exit 2;; "list --bypass-lock") '
            f"echo '{last_command_line}'; exit 0;; esac\n"
        )
    _exe(
        bindir / "borg",
        existing
        + f'{{ echo CALL; for a in "$@"; do printf "%s\\n" "$a"; done; }} >> "{argv}"\n'
        "exit 0\n",
    )

    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "BACKUP_POOLS_NICE": "env",  # no-op wrapper so borg is invoked directly
        "BACKUP_POOLS_PRUNE": "",  # empty prune => job skips prune and exits 0
        "LOG_FILE": str(tmp_path / "log"),
        # the recorded chunker choice lives next to the repository
        "BACKUP_POOLS_REPO": str(tmp_path / "pools-repo"),
        **(extra_env or {}),
    }
    proc = subprocess.run(
        ["sh", str(JOB)], env=env, capture_output=True, text=True, check=False
    )
    (tmp_path / "out").write_text(proc.stdout + proc.stderr)

    calls = []
    if argv.exists():
        for chunk in argv.read_text().split("CALL\n"):
            if chunk.strip():
                calls.append(chunk.strip("\n").split("\n"))
    return calls


def _create_argv(calls):
    return next(c for c in calls if c and c[0] == "create")


def test_a_new_repository_gets_sparse_word_split_into_borg_create(tmp_path):
    create = _create_argv(_run(tmp_path))
    # each option is its OWN argv entry (word-split), not one quoted blob
    assert "--sparse" in create
    assert create[create.index("--chunker-params") + 1] == "fixed,4194304"
    # the options precede the archive spec
    archive = next(a for a in create if "::" in a)
    assert create.index("--sparse") < create.index(archive)
    marker = tmp_path / "pools-repo.isardvdi-create-options"
    assert marker.read_text() == "--sparse --chunker-params fixed,4194304\n"


def test_an_existing_buzhash_repository_keeps_its_chunker(tmp_path):
    create = _create_argv(_run(tmp_path, BUZHASH_LAST))
    assert "--sparse" not in create
    assert "--chunker-params" not in create
    assert (tmp_path / "pools-repo.isardvdi-create-options").read_text() == "\n"


def test_the_recorded_choice_is_respected(tmp_path):
    (tmp_path / "pools-repo.isardvdi-create-options").write_text("\n")
    # a new-looking repository, but the record next to it says buzhash
    create = _create_argv(_run(tmp_path))
    assert "--sparse" not in create
    assert "--chunker-params" not in create


def test_the_old_cfg_variable_changes_nothing(tmp_path):
    sparse = "--sparse --chunker-params fixed,4194304"
    new, old = tmp_path / "new", tmp_path / "old"
    new.mkdir()
    old.mkdir()
    create = _create_argv(
        _run(new, extra_env={"BACKUP_POOLS_CREATE_OPTIONS": "--exclude-caches"})
    )
    assert "--exclude-caches" not in create
    assert create[create.index("--chunker-params") + 1] == "fixed,4194304"
    create = _create_argv(
        _run(old, BUZHASH_LAST, {"BACKUP_POOLS_CREATE_OPTIONS": sparse})
    )
    assert "--sparse" not in create
    assert "--chunker-params" not in create
