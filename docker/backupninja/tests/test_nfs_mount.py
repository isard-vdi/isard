"""nfs_mount.sh must leave /backup alone when NFS is disabled."""

import os
import pathlib
import stat
import subprocess

JOB = pathlib.Path(__file__).resolve().parents[1] / "nfs_mount.sh"


def _exe(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run(tmp_path, *, nfs_enabled):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    called = tmp_path / "mount-called"
    _exe(bindir / "mount", f'echo called >> "{called}"\nexit 32\n')
    _exe(bindir / "mkdir", "exit 0\n")
    _exe(bindir / "sleep", "exit 0\n")
    r = subprocess.run(
        ["sh", str(JOB)],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "BACKUP_NFS_SERVER": "nfs.invalid",
            "BACKUP_NFS_FOLDER": "/export/none",
            "BACKUP_NFS_ENABLED": "true" if nfs_enabled else "false",
            "BACKUP_NFS_MOUNT_RETRIES": "2",
            "BACKUP_NFS_MOUNT_BACKOFF_SECONDS": "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, called.exists()


def test_does_not_mount_over_local_bind_when_nfs_disabled(tmp_path):
    r, called = _run(tmp_path, nfs_enabled=False)
    assert not called
    assert r.returncode == 0
    assert r.stdout.startswith("Info: ")


def test_mounts_when_nfs_enabled(tmp_path):
    r, called = _run(tmp_path, nfs_enabled=True)
    assert called
    assert r.returncode == 1
