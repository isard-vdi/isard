# SPDX-License-Identifier: AGPL-3.0-or-later

"""docker/db/provision.py against a real server: each service user can do its job and nothing more."""

import json
import os
import runpy
import shutil
import subprocess
import tarfile
import uuid
from pathlib import Path

import pytest
from rethinkdb import r
from rethinkdb.errors import ReqlAuthError, ReqlPermissionError

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")
HOST, _, PORT = RETHINKDB_ADDRESS.partition(":")
PROVISION = Path(__file__).resolve().parents[3] / "docker" / "db" / "provision.py"
ADMIN_PASSWORD = "admin-password-for-the-test"

pytestmark = pytest.mark.skipif(
    not RETHINKDB_ADDRESS,
    reason="ISARD_TEST_RETHINKDB is unset; no server to provision",
)


def _connect(user="admin", password=ADMIN_PASSWORD):
    return r.connect(host=HOST, port=int(PORT or 28015), user=user, password=password)


@pytest.fixture(scope="module")
def provision():
    return runpy.run_path(str(PROVISION), run_name="provision_under_test")


@pytest.fixture
def server(provision, monkeypatch):
    """A server whose admin has a password, a database with data, and the service users provisioned."""
    passwords = {
        variable: f"{user}-password"
        for user, (variable, _, _) in provision["USERS"].items()
    }
    for variable, password in passwords.items():
        monkeypatch.setenv(variable, password)
    open_conn = r.connect(host=HOST, port=int(PORT or 28015))
    r.db("rethinkdb").table("users").get("admin").update(
        {"password": ADMIN_PASSWORD}
    ).run(open_conn)
    database = f"isard_users_{uuid.uuid4().hex[:8]}"
    conn = _connect()
    try:
        r.db_create(database).run(conn)
        for table in ("users", "domains", "config"):
            r.db(database).table_create(table).run(conn)
            r.db(database).table(table).insert(
                [{"id": f"{table}-{i}", "n": i} for i in range(3)]
            ).run(conn)
        provision["provision"](conn, database=database)
        yield {
            "conn": conn,
            "database": database,
            "provision": provision,
            "password": lambda user: passwords[provision["USERS"][user][0]],
        }
    finally:
        accounts = r.db("rethinkdb").table("users")
        accounts.filter(r.row["id"].match("^isard_")).delete().run(conn)
        if database in r.db_list().run(conn):
            r.db_drop(database).run(conn)
        accounts.get("admin").update({"password": False}).run(conn)
        conn.close()
        open_conn.close()


def _as(server, user):
    conn = _connect(user, server["password"](user))
    return conn, r.db(server["database"])


@pytest.mark.parametrize(
    "user", ["isard_bastion", "isard_changefeed", "isard_orchestrator"]
)
def test_a_reader_reads_and_cannot_write(server, user):
    conn, db = _as(server, user)

    assert db.table("users").count().run(conn) == 3
    with pytest.raises(ReqlPermissionError, match="write"):
        db.table("domains").insert({"id": "new"}).run(conn)
    with pytest.raises(ReqlPermissionError):
        db.table("users").get("users-0").delete().run(conn)


@pytest.mark.parametrize(
    "user",
    [
        "isard_apiv4",
        "isard_webapp",
        "isard_scheduler",
        "isard_socketio",
        "isard_change_handler",
        "isard_vpn",
        "isard_authentication",
        "isard_storage",
    ],
)
def test_a_writer_writes_and_cannot_change_the_schema(server, user):
    conn, db = _as(server, user)

    assert db.table("domains").insert({"id": f"by-{user}"}).run(conn)["inserted"] == 1
    with pytest.raises(ReqlPermissionError, match="config"):
        db.table("domains").index_create("by_writer").run(conn)
    with pytest.raises(ReqlPermissionError, match="config"):
        db.table_drop("users").run(conn)


def test_the_engine_owns_the_schema(server):
    conn, db = _as(server, "isard_engine")

    db.table_create("created_by_the_engine").run(conn)
    db.table("domains").index_create("by_engine").run(conn)
    assert "by_engine" in db.table("domains").index_list().run(conn)


def test_the_exporter_reads_only_the_system_stats(server):
    conn, db = _as(server, "isard_stats")

    assert r.db("rethinkdb").table("stats").count().run(conn) > 0
    r.db("rethinkdb").table("jobs").count().run(conn)
    with pytest.raises(ReqlPermissionError, match="read"):
        db.table("users").count().run(conn)


def test_the_backup_user_reads_and_cannot_write(server):
    conn, db = _as(server, "isard_backup")

    assert db.table("users").count().run(conn) == 3
    with pytest.raises(ReqlPermissionError, match="write"):
        db.table("users").insert({"id": "new"}).run(conn)


@pytest.mark.parametrize("user", ["isard_apiv4", "isard_engine", "isard_backup"])
def test_no_service_user_reads_the_accounts_or_grants_itself_more(server, user):
    conn, db = _as(server, user)

    with pytest.raises(ReqlPermissionError):
        r.db("rethinkdb").table("users").count().run(conn)
    with pytest.raises(ReqlPermissionError):
        r.grant(user, {"read": True, "write": True, "config": True}).run(conn)


def test_nobody_connects_without_a_password(server):
    with pytest.raises(ReqlAuthError):
        r.connect(host=HOST, port=int(PORT or 28015))
    with pytest.raises(ReqlAuthError):
        _connect("isard_apiv4", "not-its-password")


def test_provisioning_twice_changes_nothing(server):
    conn = server["conn"]
    permissions = r.db("rethinkdb").table("permissions")

    before = sorted(
        permissions.filter(r.row["user"].match("^isard_")).run(conn), key=str
    )
    server["provision"]["provision"](conn, database=server["database"])

    assert (
        sorted(permissions.filter(r.row["user"].match("^isard_")).run(conn), key=str)
        == before
    )


def test_a_user_no_longer_listed_is_removed(server):
    conn = server["conn"]
    accounts = r.db("rethinkdb").table("users")
    accounts.insert({"id": "isard_retired", "password": "x"}).run(conn)

    server["provision"]["provision"](conn, database=server["database"])

    assert accounts.get("isard_retired").run(conn) is None


def test_a_new_password_replaces_the_old_one(server, monkeypatch):
    old = server["password"]("isard_apiv4")
    monkeypatch.setenv("RETHINKDB_APIV4_PASSWORD", "rotated-password")

    server["provision"]["provision"](server["conn"], database=server["database"])

    _connect("isard_apiv4", "rotated-password").close()
    with pytest.raises(ReqlAuthError):
        _connect("isard_apiv4", old)


def test_an_empty_service_password_stops_before_touching_anything(server, monkeypatch):
    monkeypatch.setenv("RETHINKDB_BASTION_PASSWORD", "")
    monkeypatch.setenv("RETHINKDB_APIV4_PASSWORD", "would-be-rotated")

    with pytest.raises(SystemExit, match="RETHINKDB_BASTION_PASSWORD"):
        server["provision"]["provision"](server["conn"], database=server["database"])
    _connect("isard_apiv4", server["password"]("isard_apiv4")).close()


def _archive_rows(archive):
    with tarfile.open(archive) as tar:
        return {
            Path(member.name).stem: len(json.load(tar.extractfile(member)))
            for member in tar.getmembers()
            if member.name.endswith(".json") and not member.name.endswith("info.json")
        }


def _dump(server, tmp_path, user, password):
    password_file = tmp_path / f"{user}.password"
    password_file.write_text(password)
    archive = tmp_path / f"{user}.tar.gz"
    done = subprocess.run(
        [
            shutil.which("rethinkdb-dump"),
            "-c",
            RETHINKDB_ADDRESS,
            "--user",
            user,
            "--password-file",
            str(password_file),
            "-e",
            server["database"],
            "-f",
            str(archive),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return _archive_rows(archive), done.stdout


def test_the_backup_user_dumps_every_row_the_admin_dumps(server, tmp_path):
    as_admin, _ = _dump(server, tmp_path, "admin", ADMIN_PASSWORD)
    as_backup, output = _dump(
        server, tmp_path, "isard_backup", server["password"]("isard_backup")
    )

    assert as_backup == as_admin == {"users": 3, "domains": 3, "config": 3}
    assert " 9 rows exported" in output
