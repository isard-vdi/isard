"""The db dump must keep the previous dump and refuse an empty one."""

import os
import pathlib
import subprocess
from pathlib import Path

JOB = pathlib.Path(__file__).resolve().parents[1] / "backup.d" / "22-db-dump.sh"

FAKE = """#!/bin/sh
printf '%s\\n' "$*" > "$FAKE_ARGV"
t=""; pw=""; prev=""
for a in "$@"; do
    [ "$prev" = "-f" ] && t="$a"
    [ "$prev" = "--password-file" ] && pw="$a"
    prev="$a"
done
[ -n "$pw" ] && cat "$pw" > "$FAKE_PASSWORD_SEEN" && printf '%s' "$pw" > "$FAKE_PASSWORD_FILE"
if [ "$FAKE_RC" -eq 0 ] && [ -n "$t" ]; then
    case "$FAKE_PRODUCES" in
        full) printf 'DBDATA' > "$t"; echo "  120 rows exported from 60 tables, with 9 secondary indexes, and 0 hook functions" ;;
        no-rows) printf 'EMPTYDUMP' > "$t"; echo "    0 rows exported from 0 tables, with 0 secondary indexes, and 0 hook functions" ;;
        empty) : > "$t" ;;
    esac
fi
exit "$FAKE_RC"
"""
PASSWORD = "backup-password-not-for-files"

SETUP_ENV = {
    "my_empty_variable": "",
    "RETHINKDB_HOST": "isard-db",
    "RETHINKDB_PORT": "28015",
    "BACKUP_DB_WHEN": "everyday at 01:00",
    # what the setup-time envsubst sees too, and must never write into the job
    "RETHINKDB_USER": "isard_backup",
    "RETHINKDB_PASSWORD": PASSWORD,
    # PATH is a runtime ref in the job and must survive envsubst
}


def _run(tmp_path, envsubst, *, rc, produces, preexisting=False):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "rethinkdb-dump").write_text(FAKE)
    (bindir / "rethinkdb-dump").chmod(0o755)

    dumpdir = tmp_path / "dbdump"
    dumpdir.mkdir()
    if preexisting:
        (dumpdir / "isard-db-OLD.tar.gz").write_text("previous-good-dump")

    rendered = tmp_path / "22.sh"
    rendered.write_text(envsubst(JOB.read_text(), SETUP_ENV))

    r = subprocess.run(
        ["sh", str(rendered)],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "DBDUMP_DIR": str(dumpdir),
            "RETHINKDB_USER": "isard_backup",
            "RETHINKDB_PASSWORD": PASSWORD,
            "FAKE_RC": str(rc),
            "FAKE_PRODUCES": produces,
            "FAKE_ARGV": str(tmp_path / "argv"),
            "FAKE_PASSWORD_SEEN": str(tmp_path / "password-seen"),
            "FAKE_PASSWORD_FILE": str(tmp_path / "password-file"),
            "LOG_FILE": str(tmp_path / "log"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    dumps = sorted(p.name for p in dumpdir.glob("isard-db*.tar.gz"))
    return r, dumps


def _fatal(stdout):
    return any(line.startswith("Fatal: ") for line in stdout.splitlines())


def test_success_keeps_only_the_new_dump(tmp_path, envsubst):
    r, dumps = _run(tmp_path, envsubst, rc=0, produces="full", preexisting=True)
    assert r.returncode == 0
    assert not _fatal(r.stdout)
    assert dumps and "isard-db-OLD.tar.gz" not in dumps
    assert len(dumps) == 1


def test_failure_keeps_previous_dump_and_is_fatal(tmp_path, envsubst):
    r, dumps = _run(tmp_path, envsubst, rc=1, produces="full", preexisting=True)
    assert _fatal(r.stdout)
    assert r.returncode != 0
    assert dumps == ["isard-db-OLD.tar.gz"]


def test_empty_dump_is_fatal_and_keeps_previous(tmp_path, envsubst):
    r, dumps = _run(tmp_path, envsubst, rc=0, produces="empty", preexisting=True)
    assert _fatal(r.stdout)
    assert r.returncode != 0
    assert dumps == ["isard-db-OLD.tar.gz"]


def test_the_job_file_never_holds_the_password(envsubst):
    assert PASSWORD not in envsubst(JOB.read_text(), SETUP_ENV)


def test_the_dump_logs_in_as_the_backup_user_from_a_password_file(tmp_path, envsubst):
    r, _ = _run(tmp_path, envsubst, rc=0, produces="full")

    argv = (tmp_path / "argv").read_text()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--user isard_backup" in argv
    assert PASSWORD not in argv + r.stdout + r.stderr
    assert (tmp_path / "password-seen").read_text() == PASSWORD
    assert not Path((tmp_path / "password-file").read_text()).exists()


def test_a_dump_without_a_single_row_is_fatal_and_keeps_the_previous_one(
    tmp_path, envsubst
):
    r, dumps = _run(tmp_path, envsubst, rc=0, produces="no-rows", preexisting=True)

    assert _fatal(r.stdout)
    assert r.returncode != 0
    assert dumps == ["isard-db-OLD.tar.gz"]
