"""The stats dump logs in to the monitor gate without ever writing or logging the password."""

import os
import pathlib
import subprocess

JOB = pathlib.Path(__file__).resolve().parents[1] / "backup.d" / "42-stats-dump.sh"
PASSWORD = "backup-password-not-for-files"
SNAPSHOT = "20261126153935-18EBA22141EF6CF2"

FAKE_CURL = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG.curl"
cat >> "$FAKE_LOG.curl.stdin"
case "$*" in
    *snapshot/create*)
        [ "$FAKE_CREATE" = ok ] || exit 22
        printf '{"status":"ok","snapshot":"%s"}' "$FAKE_SNAPSHOT" ;;
    *flush*)
        [ "$FAKE_FLUSH" = ok ] || exit 7 ;;
esac
exit 0
"""

FAKE_VMBACKUP = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG.vmbackup"
exit "$FAKE_VMBACKUP_RC"
"""

SETUP_ENV = {
    "my_empty_variable": "",
    "BACKUP_STATS_WHEN": "everyday at 01:00",
    "VICTORIAMETRICS_ADDRESS": "http://isard-monitor-gate:8427",
    "LOKI_ADDRESS": "http://isard-monitor-gate:8427",
    "MONITOR_BACKUP_USER": "isard-backup",
    "MONITOR_BACKUP_PASSWORD": PASSWORD,
}


def _render(envsubst):
    return envsubst(JOB.read_text(), SETUP_ENV)


def _run(tmp_path, envsubst, *, create="ok", flush="ok", vmbackup_rc=0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("curl", FAKE_CURL), ("vmbackup", FAKE_VMBACKUP)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    rendered = tmp_path / "42.sh"
    rendered.write_text(_render(envsubst))
    log = tmp_path / "log"
    done = subprocess.run(
        ["sh", str(rendered)],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "MONITOR_BACKUP_USER": "isard-backup",
            "MONITOR_BACKUP_PASSWORD": PASSWORD,
            "FAKE_LOG": str(log),
            "FAKE_CREATE": create,
            "FAKE_FLUSH": flush,
            "FAKE_SNAPSHOT": SNAPSHOT,
            "FAKE_VMBACKUP_RC": str(vmbackup_rc),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    def read(suffix):
        path = pathlib.Path(f"{log}.{suffix}")
        return path.read_text() if path.exists() else ""

    return done, read("curl"), read("curl.stdin"), read("vmbackup")


def test_the_job_file_never_holds_the_password(envsubst):
    assert PASSWORD not in _render(envsubst)


def test_the_password_reaches_curl_on_stdin_only(tmp_path, envsubst):
    done, argv, stdin, vmbackup = _run(tmp_path, envsubst)

    assert done.returncode == 0, done.stderr
    assert PASSWORD not in argv + vmbackup + done.stdout + done.stderr
    assert f"isard-backup:{PASSWORD}" in stdin


def test_vmbackup_is_handed_the_snapshot_by_name(tmp_path, envsubst):
    _, argv, _, vmbackup = _run(tmp_path, envsubst)

    assert f"-snapshotName={SNAPSHOT}" in vmbackup
    assert "snapshot.createURL" not in vmbackup
    assert "-X POST http://isard-monitor-gate:8427/snapshot/create" in argv
    assert f"snapshot/delete?snapshot={SNAPSHOT}" in argv
    assert "-X POST" in argv.split("flush")[0].splitlines()[-1]


def test_a_failed_vmbackup_still_deletes_the_snapshot_and_fails(tmp_path, envsubst):
    done, argv, _, _ = _run(tmp_path, envsubst, vmbackup_rc=1)

    assert done.returncode != 0
    assert "Fatal: vmbackup failed" in done.stderr
    assert f"snapshot/delete?snapshot={SNAPSHOT}" in argv
    assert "flush" not in argv


def test_no_snapshot_means_no_vmbackup(tmp_path, envsubst):
    done, _, _, vmbackup = _run(tmp_path, envsubst, create="refused")

    assert done.returncode != 0
    assert "Fatal: could not create the VictoriaMetrics snapshot" in done.stderr
    assert vmbackup == ""


def test_a_failed_loki_flush_is_fatal(tmp_path, envsubst):
    done, _, _, _ = _run(tmp_path, envsubst, flush="refused")

    assert done.returncode != 0
    assert "Fatal: Loki flush failed" in done.stderr
