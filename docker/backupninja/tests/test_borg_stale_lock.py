"""A stale borg lock is broken only when no borg process can still hold it."""

import os
import pathlib
import socket
import stat
import subprocess
import time

JOB = pathlib.Path(__file__).resolve().parents[1] / "borg_stale_lock.sh"

OLD_CONTAINER = "0123456789ab"
NODE = "@123456789012345.42-0"


def _fake_borg(bindir, calls):
    borg = bindir / "borg"
    borg.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        'if [ "$1" = break-lock ]; then rm -rf "$2/lock.exclusive" "$2/lock.roster"; fi\n'
    )
    borg.chmod(borg.stat().st_mode | stat.S_IXUSR)
    return borg


def _repo(target, name, owner=None):
    repo = target / name
    (repo / "data").mkdir(parents=True)
    (repo / "config").write_text("[repository]\nversion = 1\n")
    if owner:
        (repo / "lock.exclusive").mkdir()
        (repo / "lock.exclusive" / f"{owner}{NODE}").write_text("")
        (repo / "lock.roster").write_text("{}")
    return repo


def _run(tmp_path, proc_root=None):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    _fake_borg(bindir, calls)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "BACKUP_TARGET": str(tmp_path / "backup"),
        "BORG_CACHE_DIR": str(tmp_path / "backup" / "borg-cache"),
    }
    if proc_root is not None:
        env["BORG_PROC_ROOT"] = str(proc_root)
    r = subprocess.run(
        ["sh", str(JOB)], env=env, capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr
    return r.stdout, calls.read_text().splitlines() if calls.exists() else []


def _no_borg(tmp_path):
    """A process table with no borg in it, so other tests' fake borgs do not interfere."""
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "comm").write_text("init\n")
    return proc


def test_lock_of_a_gone_container_is_broken_when_no_borg_runs(tmp_path):
    repo = _repo(tmp_path / "backup", "disks", OLD_CONTAINER)
    out, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == [f"break-lock {repo}"]
    assert not (repo / "lock.exclusive").exists()
    assert (
        f"Warning: Removed stale borg lock on {repo} left by container {OLD_CONTAINER}"
        in out
    )


def test_lock_is_kept_while_a_borg_process_runs(tmp_path):
    repo = _repo(tmp_path / "backup", "disks", OLD_CONTAINER)
    proc = _no_borg(tmp_path)
    (proc / "4242").mkdir()
    (proc / "4242" / "comm").write_text("borg\n")
    out, calls = _run(tmp_path, proc)
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert "left in place while a borg process is running" in out


def test_real_process_table_sees_a_running_borg(tmp_path):
    repo = _repo(tmp_path / "backup", "disks", OLD_CONTAINER)
    # its own dir: _run rewrites bin/borg while this script is still being read
    holddir = tmp_path / "hold"
    holddir.mkdir()
    borg = holddir / "borg"
    borg.write_text("#!/bin/sh\nsleep 30\n")
    borg.chmod(borg.stat().st_mode | stat.S_IXUSR)
    holder = subprocess.Popen([str(borg)])
    try:
        deadline = time.time() + 5
        while pathlib.Path(f"/proc/{holder.pid}/comm").read_text().strip() != "borg":
            assert time.time() < deadline
            time.sleep(0.05)
        out, calls = _run(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert calls == []
    assert (repo / "lock.exclusive").exists()


def test_lock_of_this_host_is_left_to_borg(tmp_path):
    repo = _repo(tmp_path / "backup", "db", socket.gethostname())
    out, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert out == ""


def test_lock_of_another_named_host_is_only_reported(tmp_path):
    repo = _repo(tmp_path / "backup", "pools", "nas01")
    out, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert out.startswith(f"Warning: borg repository {repo} is locked by nas01")


def test_stale_cache_lock_breaks_its_repository_once(tmp_path):
    target = tmp_path / "backup"
    repo = _repo(target, "db", OLD_CONTAINER)
    cache = target / "borg-cache" / "abc123"
    (cache / "lock.exclusive").mkdir(parents=True)
    (cache / "lock.exclusive" / f"{OLD_CONTAINER}{NODE}").write_text("")
    (cache / "config").write_text(f"[cache]\nversion = 1\nprevious_location = {repo}\n")
    _, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == [f"break-lock {repo}"]


def test_unlocked_repositories_are_untouched(tmp_path):
    _repo(tmp_path / "backup", "db")
    _repo(tmp_path / "backup", "redis")
    out, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == []
    assert out == ""


def test_failed_break_is_an_error_at_col0(tmp_path):
    _repo(tmp_path / "backup", "disks", OLD_CONTAINER)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    borg = bindir / "borg"
    borg.write_text("#!/bin/sh\necho 'repository busy' >&2\nexit 2\n")
    borg.chmod(borg.stat().st_mode | stat.S_IXUSR)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "BACKUP_TARGET": str(tmp_path / "backup"),
        "BORG_CACHE_DIR": str(tmp_path / "backup" / "borg-cache"),
        "BORG_PROC_ROOT": str(_no_borg(tmp_path)),
    }
    r = subprocess.run(
        ["sh", str(JOB)], env=env, capture_output=True, text=True, check=False
    )
    assert r.stdout.startswith("Error: could not remove stale borg lock")
    assert "repository busy" in r.stdout


ME = "c0f99bd0e198"
OTHER_NODE = "@209245837492430.28-0"
DAY = 86400


def _booted_proc(tmp_path, borg=False):
    """A process table whose init started a day ago, at boot (starttime 0)."""
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "comm").write_text("init\n")
    btime = int(time.time()) - DAY
    (proc / "stat").write_text(f"cpu  1 2 3 4\nbtime {btime}\nprocesses 9\n")
    fields = ["S"] + ["0"] * 49
    (proc / "1" / "stat").write_text("1 (tini init) " + " ".join(fields) + "\n")
    if borg:
        (proc / "77").mkdir()
        (proc / "77" / "comm").write_text("borg\n")
    return proc, btime


def _as_host(tmp_path, name):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    h = bindir / "hostname"
    h.write_text(f"#!/bin/sh\necho {name}\n")
    h.chmod(h.stat().st_mode | stat.S_IXUSR)


def _lock(dir_, owner, mtime, node=OTHER_NODE):
    lockdir = dir_ / "lock.exclusive"
    lockdir.mkdir(parents=True, exist_ok=True)
    f = lockdir / f"{owner}{node}"
    f.write_text("")
    os.utime(f, (mtime, mtime))
    os.utime(lockdir, (mtime, mtime))
    (dir_ / "lock.roster").write_text("{}")


def test_own_lock_from_before_a_restart_is_broken(tmp_path):
    proc, btime = _booted_proc(tmp_path)
    _as_host(tmp_path, ME)
    repo = _repo(tmp_path / "backup", "disks")
    _lock(repo, ME, btime - 3600)
    out, calls = _run(tmp_path, proc)
    assert calls == [f"break-lock {repo}"]
    assert not (repo / "lock.exclusive").exists()
    assert out.startswith(f"Warning: Removed stale borg lock on {repo}")


def test_own_lock_from_before_a_restart_is_kept_while_borg_runs(tmp_path):
    proc, btime = _booted_proc(tmp_path, borg=True)
    _as_host(tmp_path, ME)
    repo = _repo(tmp_path / "backup", "disks")
    _lock(repo, ME, btime - 3600)
    out, calls = _run(tmp_path, proc)
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert "left in place while a borg process is running" in out


def test_own_lock_taken_since_this_start_is_left_to_borg(tmp_path):
    proc, _ = _booted_proc(tmp_path)
    _as_host(tmp_path, ME)
    repo = _repo(tmp_path / "backup", "disks")
    _lock(repo, ME, time.time() - 60)
    out, calls = _run(tmp_path, proc)
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert out == ""


def test_own_lock_is_left_when_the_start_time_is_unknown(tmp_path):
    _as_host(tmp_path, ME)
    repo = _repo(tmp_path / "backup", "disks")
    _lock(repo, ME, time.time() - 10 * DAY)
    out, calls = _run(tmp_path, _no_borg(tmp_path))
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert out == ""


def test_old_lock_of_a_fixed_hostname_is_never_broken(tmp_path):
    # a name an operator chose can be shared by another machine on the same target
    proc, btime = _booted_proc(tmp_path)
    _as_host(tmp_path, "backup01")
    repo = _repo(tmp_path / "backup", "disks")
    _lock(repo, "backup01", btime - 3600)
    out, calls = _run(tmp_path, proc)
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert "Removed" not in out


def test_old_lock_of_another_named_host_is_still_only_reported(tmp_path):
    proc, btime = _booted_proc(tmp_path)
    _as_host(tmp_path, ME)
    repo = _repo(tmp_path / "backup", "pools")
    _lock(repo, "nas01", btime - 3600)
    out, calls = _run(tmp_path, proc)
    assert calls == []
    assert (repo / "lock.exclusive").exists()
    assert out.startswith(f"Warning: borg repository {repo} is locked by nas01")


def test_own_cache_lock_from_before_a_restart_breaks_its_repository_once(tmp_path):
    proc, btime = _booted_proc(tmp_path)
    _as_host(tmp_path, ME)
    target = tmp_path / "backup"
    repo = _repo(target, "db")
    _lock(repo, ME, btime - 3600)
    cache = target / "borg-cache" / "abc123"
    _lock(cache, ME, btime - 3600)
    (cache / "config").write_text(f"[cache]\nversion = 1\nprevious_location = {repo}\n")
    _, calls = _run(tmp_path, proc)
    assert calls == [f"break-lock {repo}"]
