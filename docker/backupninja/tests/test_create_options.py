"""The repository, not the cfg, decides the chunker of ``borg create``."""

import json
import os
import shutil
import subprocess
import time

import pytest
from isardvdi_backupninja import create_options as co

SPARSE = co.SPARSE
BORG = shutil.which("borg")
needs_borg = pytest.mark.skipif(
    BORG is None and not os.environ.get("CI"), reason="borg not installed"
)


BUZHASH_LAST = (
    "borg create --stats --compression lz4 /backup/disks::a /opt/isard/groups"
)
FIXED_LAST = f"borg create {SPARSE} /backup/disks::b /opt/isard/groups"


def _decide(tmp_path, created=False, found=None):
    return co.decide(str(tmp_path / "repo"), created, lambda repo: found)


def _marker(tmp_path):
    return tmp_path / ("repo" + co.MARKER_SUFFIX)


class TestOptionsOf:
    def test_no_chunker_option_is_buzhash(self):
        assert co.options_of(BUZHASH_LAST) == ""

    def test_the_fixed_chunker_keeps_sparse(self):
        assert co.options_of(FIXED_LAST) == SPARSE

    def test_its_own_fixed_size_is_kept(self):
        line = "borg create --chunker-params=fixed,1048576 /r::a /d"
        assert co.options_of(line) == "--sparse --chunker-params fixed,1048576"

    def test_its_own_buzhash_parameters_are_kept(self):
        line = "borg create --chunker-params 'buzhash,19,23,21,4095' /r::a /d"
        assert co.options_of(line) == "--chunker-params buzhash,19,23,21,4095"


class TestDecide:
    def test_a_new_repository_gets_the_sparse_fixed_chunker(self, tmp_path):
        assert _decide(tmp_path, created=True) == (SPARSE, True)

    def test_an_empty_existing_repository_counts_as_new(self, tmp_path):
        assert _decide(tmp_path, found=None) == (SPARSE, True)

    def test_a_buzhash_repository_stays_buzhash(self, tmp_path):
        assert _decide(tmp_path, found=BUZHASH_LAST) == ("", True)

    def test_a_fixed_repository_keeps_sparse(self, tmp_path):
        assert _decide(tmp_path, found=FIXED_LAST) == (SPARSE, True)

    def test_a_recorded_choice_wins_over_the_repository(self, tmp_path):
        _marker(tmp_path).write_text("\n")

        def never(repo):
            raise AssertionError("borg asked although a choice is recorded")

        assert co.decide(str(tmp_path / "repo"), True, never) == ("", False)

    def test_a_recorded_sparse_choice_is_kept(self, tmp_path):
        _marker(tmp_path).write_text(SPARSE + "\n")
        assert _decide(tmp_path, found=BUZHASH_LAST) == (SPARSE, False)


class TestMain:
    def test_the_choice_is_recorded_once(self, tmp_path, capsys, monkeypatch):
        repo = str(tmp_path / "repo")
        monkeypatch.setattr(co, "last_archive_command_line", lambda r: BUZHASH_LAST)
        assert co.main([repo]) == 0
        assert capsys.readouterr().out.strip() == ""
        assert _marker(tmp_path).read_text() == "\n"
        monkeypatch.setattr(co, "last_archive_command_line", lambda r: FIXED_LAST)
        assert co.main([repo]) == 0
        assert capsys.readouterr().out.strip() == ""

    def test_a_created_repository_is_not_read(self, tmp_path, capsys, monkeypatch):
        def never(repo):
            raise AssertionError("borg asked about a repository just created")

        monkeypatch.setattr(co, "last_archive_command_line", never)
        assert co.main([str(tmp_path / "repo"), "--created"]) == 0
        assert capsys.readouterr().out.strip() == SPARSE
        assert _marker(tmp_path).read_text() == SPARSE + "\n"

    def test_an_unreadable_repository_gets_no_chunker_and_records_nothing(
        self, tmp_path, capsys, monkeypatch
    ):
        def broken(repo, *a, **k):
            raise RuntimeError("repository not readable")

        monkeypatch.setattr(co, "last_archive_command_line", broken)
        assert co.main([str(tmp_path / "repo")]) == 0
        out = capsys.readouterr()
        assert out.out.strip() == ""
        assert "Warning:" in out.err
        assert not _marker(tmp_path).exists()

    def test_options_on_the_command_line_are_refused(self, tmp_path, capsys):
        assert co.main([str(tmp_path / "repo"), SPARSE]) == 2
        assert not _marker(tmp_path).exists()

    @pytest.mark.parametrize(
        "variable", ["BACKUP_DISKS_CREATE_OPTIONS", "BACKUP_POOLS_CREATE_OPTIONS"]
    )
    @pytest.mark.parametrize(
        "found, expected", [(None, SPARSE), (BUZHASH_LAST, ""), (FIXED_LAST, SPARSE)]
    )
    def test_the_old_cfg_variables_change_nothing(
        self, tmp_path, capsys, monkeypatch, variable, found, expected
    ):
        monkeypatch.setattr(co, "last_archive_command_line", lambda r: found)
        value = "--exclude-caches" if expected else SPARSE
        monkeypatch.setenv(variable, value)
        assert co.main([str(tmp_path / "repo")]) == 0
        assert capsys.readouterr().out.strip() == expected


def _borg(*args, env):
    return subprocess.run(
        ["borg", *args], env=env, capture_output=True, text=True, check=True
    )


@pytest.fixture
def borg_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BORG_BASE_DIR", str(tmp_path / "borg-home"))
    monkeypatch.setenv("BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK", "yes")
    monkeypatch.setenv("BORG_RELOCATED_REPO_ACCESS_IS_OK", "yes")
    return dict(os.environ)


@pytest.fixture
def disk(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    with open(src / "disk.qcow2", "wb") as fh:
        fh.write(os.urandom(6 * 1024 * 1024))
        fh.truncate(64 * 1024 * 1024)
    return src


@needs_borg
class TestRealBorg:
    def test_the_chunker_is_read_from_the_last_archive(self, tmp_path, borg_env, disk):
        repo = str(tmp_path / "repo")
        _borg("init", "-e", "none", repo, env=borg_env)
        assert co.last_archive_command_line(repo) is None
        _borg("create", f"{repo}::a", str(disk), env=borg_env)
        assert co.options_of(co.last_archive_command_line(repo)) == ""
        _borg("create", *SPARSE.split(), f"{repo}::b", str(disk), env=borg_env)
        assert co.options_of(co.last_archive_command_line(repo)) == SPARSE

    def test_a_held_lock_does_not_hide_the_chunker(self, tmp_path, borg_env, disk):
        repo = str(tmp_path / "repo")
        _borg("init", "-e", "none", repo, env=borg_env)
        _borg("create", f"{repo}::a", str(disk), env=borg_env)
        holder = subprocess.Popen(
            ["borg", "with-lock", repo, "sleep", "60"],
            env=borg_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 20
            while not os.path.exists(os.path.join(repo, "lock.exclusive")):
                assert time.monotonic() < deadline, "the lock was never taken"
                time.sleep(0.2)
            started = time.monotonic()
            assert co.options_of(co.last_archive_command_line(repo)) == ""
            assert time.monotonic() - started < 30
        finally:
            holder.terminate()
            holder.wait(timeout=20)

    def test_a_buzhash_repository_is_not_stored_again(
        self, tmp_path, borg_env, disk, monkeypatch
    ):
        repo = str(tmp_path / "repo")
        _borg("init", "-e", "none", repo, env=borg_env)
        _borg("create", f"{repo}::first", str(disk), env=borg_env)

        monkeypatch.setenv("BACKUP_DISKS_CREATE_OPTIONS", SPARSE)
        options, _ = co.decide(repo, False)
        assert options == ""
        out = _borg(
            "create",
            "--json",
            *options.split(),
            f"{repo}::second",
            str(disk),
            env=borg_env,
        )
        stats = json.loads(out.stdout)["archive"]["stats"]
        # the same disk again: nothing new may be stored
        assert stats["deduplicated_size"] < 64 * 1024
