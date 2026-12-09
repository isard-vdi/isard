"""The orphaned-session detector must pair each SESSION_START with its own END.

Passes overlap (a pass of several nights is still running when the next one
starts), so a long pass that dies after a shorter one has finished leaves the
last START already closed. Comparing only the last START with the last END
reports nothing; the detector has to pair markers by session.
"""

import os
import pathlib
import stat
import subprocess

HERE = pathlib.Path(__file__).resolve().parents[1]
JOB = HERE / "detect_orphaned_session.sh"
LIB = HERE / "backup_session.sh"

D = "/usr/local/etc/backup.d"
DEAD = "999999999-1"  # above any pid_max: never a live process


def _starttime(pid):
    raw = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return raw.rsplit(") ", 1)[1].split()[19]


def _alive_id():
    pid = os.getpid()
    return f"{pid}-{_starttime(pid)}"


def _start(ts, sid=None, scope="full"):
    tag = f" session={sid}" if sid else ""
    return (
        f"{ts} Info: BACKUP_SESSION_START: automated {scope} backup initiated "
        f"by cron (schedule: everyday at 01){tag}"
    )


def _end(ts, sid=None):
    tag = f" session={sid}" if sid else ""
    return f"{ts} Info: BACKUP_SESSION_END: automated backup completed{tag}"


def _action(ts, name):
    return [
        f"{ts} Info: >>>> starting action {D}/{name}",
        f"{ts} Info: <<<< finished action {D}/{name}: SUCCESS",
    ]


def _run(tmp_path, lines):
    log = tmp_path / "backupninja.log"
    if not log.exists():
        log.write_text("".join(f"{line}\n" for line in lines))
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    reports = tmp_path / "reports"
    fake = bindir / "isardvdi-backupninja-report"
    fake.write_text(f'#!/bin/sh\necho "$BACKUP_TYPE" >> "{reports}"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "LOG_FILE": str(log),
        "BACKUP_SESSION_LIB": str(LIB),
    }
    r = subprocess.run(
        ["sh", str(JOB)], env=env, capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr
    sent = reports.read_text().split() if reports.exists() else []
    return log.read_text(), sent


def _overlap(long_id, short_id):
    """Night 1 starts a long disks pass; night 2 starts and finishes; night 1 dies."""
    return [
        _start("2026-10-08T01:00:00", long_id, "disks"),
        *_action("2026-10-08T01:00:05", "82-disks-borg.borg"),
        _start("2026-10-09T01:00:00", short_id),
        *_action("2026-10-09T01:00:05", "22-db-dump.sh"),
        _end("2026-10-09T01:30:00", short_id),
    ]


def test_long_pass_that_died_under_a_finished_one_is_reported(tmp_path):
    log, sent = _run(tmp_path, _overlap(DEAD, "999999998-1"))
    assert sent == ["automated"]
    assert f"session={DEAD}" in log
    assert "Backup session started 2026-10-08T01:00:00 was interrupted" in log
    assert "finished action /virtual/aborted-session: FATAL" in log
    assert log.rstrip().endswith(
        f"BACKUP_SESSION_END: automated full backup aborted session={DEAD}"
    )


def test_long_pass_still_running_is_not_reported(tmp_path):
    log, sent = _run(tmp_path, _overlap(_alive_id(), DEAD))
    assert sent == []
    assert "aborted-session" not in log


def test_reused_pid_with_another_start_time_counts_as_dead(tmp_path):
    reused = f"{os.getpid()}-1"
    _, sent = _run(tmp_path, _overlap(reused, DEAD + "0"))
    assert sent == ["automated"]


def test_every_session_closed_reports_nothing(tmp_path):
    lines = [
        _start("2026-10-08T01:00:00", DEAD),
        _start("2026-10-09T01:00:00", "999999998-1"),
        _end("2026-10-09T01:30:00", "999999998-1"),
        _end("2026-10-09T02:00:00", DEAD),
    ]
    _, sent = _run(tmp_path, lines)
    assert sent == []


def test_two_schedules_in_one_pass_need_both_ends(tmp_path):
    # Same pass, two schedules firing together: two STARTs with one tag.
    lines = [
        _start("2026-11-18T01:00:00", DEAD),
        _start("2026-11-18T01:00:01", DEAD, "pools"),
        _end("2026-11-18T01:05:00", DEAD),
    ]
    (tmp_path / "one").mkdir()
    (tmp_path / "both").mkdir()
    _, sent = _run(tmp_path / "one", lines)
    assert sent == ["automated"]
    _, sent = _run(tmp_path / "both", [*lines, _end("2026-11-18T01:05:02", DEAD)])
    assert sent == []


def test_a_reported_session_is_not_reported_again(tmp_path):
    lines = _overlap(DEAD, "999999998-1")
    _, first = _run(tmp_path, lines)
    _, second = _run(tmp_path, lines)  # same log, now with the aborted END
    assert first == ["automated"]
    assert second == ["automated"], "the second start must not post another report"


def test_untagged_markers_keep_the_old_rule(tmp_path):
    lines = [
        _start("2026-10-08T01:00:00"),
        _end("2026-10-08T02:00:00"),
        _start("2026-10-09T01:00:00"),
    ]
    log, sent = _run(tmp_path, lines)
    assert sent == ["automated"]
    assert "Previous backup session was interrupted" in log
    assert log.rstrip().endswith("BACKUP_SESSION_END: automated full backup aborted")


def test_untagged_closed_and_tagged_closed_report_nothing(tmp_path):
    lines = [
        _start("2026-10-08T01:00:00"),
        _end("2026-10-08T02:00:00"),
        _start("2026-10-09T01:00:00", DEAD),
        _end("2026-10-09T02:00:00", DEAD),
    ]
    _, sent = _run(tmp_path, lines)
    assert sent == []


def test_no_log_or_no_sessions_is_a_no_op(tmp_path):
    _, sent = _run(tmp_path, ["2026-10-08T01:00:00 Info: nothing here"])
    assert sent == []


def _tag_from(tmp_path, script_body):
    """Run a shell tree and collect the session tags its leaves print."""
    out = tmp_path / "tags"
    env = {**os.environ, "LIB": str(LIB), "OUT": str(out)}
    subprocess.run(["sh", "-c", script_body], env=env, check=True)
    return out.read_text().split()


def test_start_and_end_actions_of_one_pass_share_a_tag(tmp_path):
    # A fake `backupninja` runs two actions as separate processes, one of
    # them from a nested backupninja fork: both must name the outermost one.
    ninja = tmp_path / "backupninja"
    ninja.write_text(
        "#!/bin/sh\n"
        'if [ "${1:-}" = nested ]; then sh -c \'. "$LIB"; backup_session_tag >> "$OUT"\'; exit; fi\n'
        'sh -c \'. "$LIB"; backup_session_tag >> "$OUT"\'\n'
        f'"{ninja}" nested\n'
        'sh -c \'. "$LIB"; backup_session_tag >> "$OUT"\'\n'
    )
    ninja.chmod(ninja.stat().st_mode | stat.S_IXUSR)
    tags = _tag_from(tmp_path, f'"{ninja}"')
    assert len(tags) == 3
    assert len(set(tags)) == 1, tags
    assert tags[0].startswith("session=")
    # The owner is gone once the pass has finished.
    sid = tags[0].split("=", 1)[1]
    r = subprocess.run(
        ["sh", "-c", f'. "{LIB}"; backup_session_alive {sid}'], check=False
    )
    assert r.returncode != 0


def test_manual_run_tags_its_own_shell_and_is_alive_meanwhile(tmp_path):
    r = subprocess.run(
        [
            "sh",
            "-c",
            f'. "{LIB}"; t=$(backup_session_tag); backup_session_alive "${{t#session=}}" && echo "$t $$"',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    tag, shell_pid = r.stdout.split()
    assert tag.startswith(f"session={shell_pid}-")
