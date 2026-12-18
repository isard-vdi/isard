"""Backupninja state and backup destination as node exporter textfile metrics."""

import gzip
from datetime import datetime, timedelta

import pytest
from isardvdi_backupninja import backup_metrics as bm

NOW = datetime(2026, 12, 13, 7, 30)
LOG_TEXT = """\
Dec 12 01:04:39 Info: >>>> starting action /usr/local/etc/backup.d/82-disks-borg.borg (because current time matches everyday at 01)
Dec 12 19:51:25 Warning: <<<< finished action /usr/local/etc/backup.d/82-disks-borg.borg: WARNING
Dec 12 19:51:25 Info: >>>> starting action /usr/local/etc/backup.d/84-disks-compact.sh (because current time matches everyday at 01)
Dec 13 01:03:40 Info: <<<< finished action /usr/local/etc/backup.d/23-db-borg.borg: SUCCESS
Dec 13 01:03:47 Info: >>>> starting action /usr/local/etc/backup.d/82-disks-borg.borg (because current time matches everyday at 01)
Dec 13 01:03:49 Fatal: <<<< finished action /usr/local/etc/backup.d/82-disks-borg.borg: FAILED
Dec 13 01:03:54 Fatal: <<<< finished action /usr/local/etc/backup.d/84-disks-compact.sh: FAILED
Dec 13 01:04:18 Info: <<<< finished action /usr/local/etc/backup.d/90-session-report-0.sh: SUCCESS
"""
LOG = LOG_TEXT.splitlines(keepends=True)

ROOT = "1234 1000 0:128 / / rw,relatime master:1 - overlay overlay rw,lowerdir=/l\n"
LOCAL = "1300 1234 9:127 /opt/isard-local/backup /backup rw - ext4 /dev/md127 rw\n"
NFS = "1400 1234 0:77 / /backup rw,relatime - nfs4 nas:/export/backup rw,vers=4.2\n"


def _state(lines, now=NOW, wanted=None):
    return bm.action_state(bm.finished_newest_first(["log"], lines), now, wanted)


def test_action_name():
    assert bm.action_name("/usr/local/etc/backup.d/82-disks-borg.borg") == "disks-borg"
    assert bm.action_name("/x/90-session-report-0.sh") == "session-report-0"
    assert bm.action_name("/x/87-pools-borg.sh") == "pools-borg"


def test_a_failure_keeps_the_last_good_run_before_it():
    s = _state(LOG)
    assert s["disks-borg"]["result"] == 2
    assert s["disks-borg"]["finished"] == datetime(2026, 12, 13, 1, 3, 49)
    # a warning is a good backup: the archive is written
    assert s["disks-borg"]["good"] == datetime(2026, 12, 12, 19, 51, 25)
    assert s["db-borg"]["result"] == 0
    assert s["disks-compact"]["good"] is None


def test_last_years_line_of_a_later_day_does_not_pass_for_tomorrow():
    s = _state(
        [
            "Dec 14 08:07:58 Info: <<<< finished action /x/82-disks-borg.borg: SUCCESS\n",
            "Dec 13 01:03:49 Fatal: <<<< finished action /x/82-disks-borg.borg: FAILED\n",
        ],
        now=datetime(2026, 12, 13, 10, 58),
    )
    assert s["disks-borg"]["result"] == 2
    assert s["disks-borg"]["good"] == datetime(2025, 12, 14, 8, 7, 58)


def test_last_years_line_of_the_same_day_does_not_hide_todays_failure():
    s = _state(
        [
            "Dec 13 01:05:15 Info: <<<< finished action /x/82-disks-borg.borg: SUCCESS\n",
            "Jan 05 01:10:00 Info: <<<< finished action /x/82-disks-borg.borg: SUCCESS\n",
            "Dec 13 01:03:49 Fatal: <<<< finished action /x/82-disks-borg.borg: FAILED\n",
        ],
        now=datetime(2026, 12, 13, 12, 0),
    )
    assert s["disks-borg"]["finished"] == datetime(2026, 12, 13, 1, 3, 49)
    assert s["disks-borg"]["good"] == datetime(2026, 1, 5, 1, 10)


def test_the_new_year_is_crossed():
    s = _state(
        ["Dec 31 01:10:00 Info: <<<< finished action /x/23-db-borg.borg: SUCCESS\n"],
        now=datetime(2027, 1, 1, 9, 0),
    )
    assert s["db-borg"]["finished"].year == 2026


def test_only_the_installed_jobs_are_reported_and_older_logs_are_not_read():
    def entries():
        yield ("Dec 13 01:03:40", "/x/23-db-borg.borg", "SUCCESS")
        yield ("Dec 12 01:03:40", "/x/33-redis-borg.borg", "SUCCESS")
        raise AssertionError("read past the last good run of every installed job")

    assert set(bm.action_state(entries(), NOW, {"db-borg"})) == {"db-borg"}


def test_mount_point_without_nfs():
    assert bm.destination_ok(ROOT + LOCAL, False, ":", False)
    # the real case: /backup left on the container overlay
    assert not bm.destination_ok(ROOT, False, ":", False)


@pytest.mark.parametrize(
    "mountinfo, in_session, expected",
    [
        (ROOT, False, True),
        (ROOT, True, False),
        (ROOT + NFS, True, True),
        (ROOT + NFS.replace("nas:", "other:"), True, False),
        (ROOT + LOCAL, True, False),
    ],
)
def test_nfs_destination(mountinfo, in_session, expected):
    ok = bm.destination_ok(mountinfo, True, "nas:/export/backup/", in_session)
    assert ok is expected


def test_open_session_tag():
    start = "2026-12-13T01:00:00 Info: BACKUP_SESSION_START: automated db backup initiated by cron session=42-900\n"
    end = "2026-12-13T01:05:00 Info: BACKUP_SESSION_END: automated backup completed session=42-900\n"
    assert bm.open_session_tag([start]) == "session=42-900"
    assert bm.open_session_tag([start, end]) is None
    assert bm.open_session_tag([]) is None


def test_session_alive(tmp_path):
    (tmp_path / "42").mkdir()
    fields = " ".join(["S"] + [str(i) for i in range(1, 19)] + ["900", "0"])
    (tmp_path / "42" / "stat").write_text(f"42 (backup ninja) {fields}\n")
    assert bm.session_alive("session=42-900", str(tmp_path))
    assert not bm.session_alive("session=42-901", str(tmp_path))
    assert not bm.session_alive("session=43-900", str(tmp_path))
    assert not bm.session_alive("", str(tmp_path))


def test_render():
    text = bm.render(_state(LOG), False, 1797150000)
    assert 'isardvdi_copies_accio_darrer_resultat{accio="disks-borg"} 2' in text
    good = int(datetime(2026, 12, 12, 19, 51, 25).timestamp())
    assert (
        f'isardvdi_copies_accio_darrera_bona_timestamp_seconds{{accio="disks-borg"}} {good}'
        in text
    )
    # no good run in the log: 0, so the stale rule fires instead of going silent
    assert (
        'isardvdi_copies_accio_darrera_bona_timestamp_seconds{accio="disks-compact"} 0'
        in text
    )
    assert "isardvdi_copies_desti_correcte 0" in text
    assert "isardvdi_copies_estat_generat_timestamp_seconds 1797150000" in text
    assert "isardvdi_copies_backupninja 1" in text
    for line in text.splitlines():
        assert line.startswith("#") or len(line.split(" ")) == 2, line


def _stamp(when):
    return when.strftime("%b %d %H:%M:%S")


def test_main_reads_the_rotated_logs_and_writes_the_file(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_NFS_ENABLED", raising=False)
    now = datetime.now().replace(microsecond=0)
    good, failed = now - timedelta(days=2), now - timedelta(hours=1)
    log = tmp_path / "backupninja.log"
    log.write_text(
        f"{_stamp(failed)} Fatal: <<<< finished action /x/23-db-borg.borg: FAILED\n"
    )
    with gzip.open(tmp_path / "backupninja.log.2.gz", "wt") as fh:
        fh.write(
            f"{_stamp(good)} Info: <<<< finished action /x/23-db-borg.borg: SUCCESS\n"
        )
    (tmp_path / "backupninja.log.1").write_text(
        f"{_stamp(now - timedelta(days=1))} Info: <<<< finished action /x/43-stats-borg.borg: SUCCESS\n"
    )
    jobs = tmp_path / "backup.d"
    jobs.mkdir()
    (jobs / "23-db-borg.borg").write_text("")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(ROOT + LOCAL)
    out = tmp_path / "node-exporter"
    out.mkdir()

    args = ["--log-path", str(log), "--jobs-dir", str(jobs), "--textfile-dir", str(out)]
    assert bm.main(args + ["--mountinfo", str(mountinfo)]) == 0

    text = (out / bm.FILE_NAME).read_text()
    assert 'isardvdi_copies_accio_darrer_resultat{accio="db-borg"} 2' in text
    assert (
        f'isardvdi_copies_accio_darrera_bona_timestamp_seconds{{accio="db-borg"}} {int(good.timestamp())}'
        in text
    )
    assert "stats-borg" not in text
    assert "isardvdi_copies_desti_correcte 1" in text
    assert [p.name for p in out.iterdir()] == [bm.FILE_NAME]

    mountinfo.write_text(ROOT)
    assert bm.main(args + ["--mountinfo", str(mountinfo)]) == 0
    assert "isardvdi_copies_desti_correcte 0" in (out / bm.FILE_NAME).read_text()


def test_main_without_the_textfile_directory_writes_nothing(tmp_path):
    assert bm.main(["--textfile-dir", str(tmp_path / "missing")]) == 1
    assert not (tmp_path / "missing").exists()
