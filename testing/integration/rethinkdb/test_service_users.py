# SPDX-License-Identifier: AGPL-3.0-or-later

"""docker/db/provision.py, role mode, against a real server: each service user can do its job and nothing more."""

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
# The read-only account for people (Development querying a production), not for a service
CONSULTA = "isard_consulta"
CONSULTA_VARIABLE = "RETHINKDB_CONSULTA_PASSWORD"
CONSULTA_PASSWORD = "isard_consulta-password"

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
    monkeypatch.setenv(CONSULTA_VARIABLE, CONSULTA_PASSWORD)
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
        provision["provision"](conn, database=database, mode="role")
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
    server["provision"]["provision"](conn, database=server["database"], mode="role")

    assert (
        sorted(permissions.filter(r.row["user"].match("^isard_")).run(conn), key=str)
        == before
    )


def test_a_user_no_longer_listed_is_removed(server):
    conn = server["conn"]
    accounts = r.db("rethinkdb").table("users")
    accounts.insert({"id": "isard_retired", "password": "x"}).run(conn)

    server["provision"]["provision"](conn, database=server["database"], mode="role")

    assert accounts.get("isard_retired").run(conn) is None


def test_a_new_password_replaces_the_old_one(server, monkeypatch):
    old = server["password"]("isard_apiv4")
    monkeypatch.setenv("RETHINKDB_APIV4_PASSWORD", "rotated-password")

    server["provision"]["provision"](
        server["conn"], database=server["database"], mode="role"
    )

    _connect("isard_apiv4", "rotated-password").close()
    with pytest.raises(ReqlAuthError):
        _connect("isard_apiv4", old)


def test_an_empty_service_password_stops_before_touching_anything(server, monkeypatch):
    monkeypatch.setenv("RETHINKDB_BASTION_PASSWORD", "")
    monkeypatch.setenv("RETHINKDB_APIV4_PASSWORD", "would-be-rotated")

    with pytest.raises(SystemExit, match="RETHINKDB_BASTION_PASSWORD"):
        server["provision"]["provision"](
            server["conn"], database=server["database"], mode="role"
        )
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


def _as_consulta(server):
    """Connect as isard_consulta, after checking the provisioner created it."""
    assert (
        r.db("rethinkdb").table("users").get(CONSULTA).run(server["conn"]) is not None
    ), f"provision.py does not create {CONSULTA}"
    return _connect(CONSULTA, CONSULTA_PASSWORD), r.db(server["database"])


def test_consulta_reads_every_table_of_the_database(server):
    conn, db = _as_consulta(server)
    tables = db.table_list().run(server["conn"])

    assert sorted(tables) == ["config", "domains", "users"]
    for table in tables:
        assert db.table(table).count().run(conn) == 3, table


def test_consulta_holds_read_on_the_database_and_nothing_else(server):
    _as_consulta(server)

    granted = list(
        r.db("rethinkdb")
        .table("permissions")
        .filter({"user": CONSULTA})
        .run(server["conn"])
    )

    assert len(granted) == 1, granted
    assert granted[0]["database"] == server["database"]
    assert "table" not in granted[0]
    assert granted[0]["permissions"] == {"read": True}


def test_consulta_cannot_write(server):
    conn, db = _as_consulta(server)

    with pytest.raises(ReqlPermissionError, match="write"):
        db.table("domains").insert({"id": "by-consulta"}).run(conn)
    with pytest.raises(ReqlPermissionError, match="write"):
        db.table("domains").get("domains-0").update({"n": 99}).run(conn)
    with pytest.raises(ReqlPermissionError, match="write"):
        db.table("users").get("users-0").delete().run(conn)
    assert db.table("domains").get("domains-0")["n"].run(server["conn"]) == 0
    assert db.table("users").count().run(server["conn"]) == 3


def test_consulta_cannot_change_the_schema(server):
    conn, db = _as_consulta(server)

    with pytest.raises(ReqlPermissionError, match="config"):
        db.table_create("by_consulta").run(conn)
    with pytest.raises(ReqlPermissionError, match="config"):
        db.table_drop("users").run(conn)
    with pytest.raises(ReqlPermissionError, match="config"):
        db.table("domains").index_create("by_consulta").run(conn)
    assert "by_consulta" not in db.table_list().run(server["conn"])
    assert "by_consulta" not in db.table("domains").index_list().run(server["conn"])


@pytest.mark.parametrize("table", ["users", "permissions", "server_status"])
def test_consulta_reads_no_system_table(server, table):
    conn, _ = _as_consulta(server)

    with pytest.raises(ReqlPermissionError, match="read"):
        r.db("rethinkdb").table(table).count().run(conn)


def test_consulta_cannot_reach_out_with_http(server):
    conn, _ = _as_consulta(server)

    # Refused for the missing global connect permission, before any network
    with pytest.raises(ReqlPermissionError, match="connect"):
        r.http("https://example.com").run(conn)


def test_consulta_does_not_connect_without_its_password(server):
    _as_consulta(server)[0].close()

    with pytest.raises(ReqlAuthError):
        _connect(CONSULTA, "")
    with pytest.raises(ReqlAuthError):
        _connect(CONSULTA, "not-its-password")


def test_consulta_cannot_grant_itself_more(server):
    conn, db = _as_consulta(server)
    permissions = r.db("rethinkdb").table("permissions").filter({"user": CONSULTA})
    before = list(permissions.run(server["conn"]))

    with pytest.raises(ReqlPermissionError):
        db.grant(CONSULTA, {"read": True, "write": True, "config": True}).run(conn)
    with pytest.raises(ReqlPermissionError):
        r.grant(CONSULTA, {"read": True, "connect": True}).run(conn)
    assert list(permissions.run(server["conn"])) == before


def test_provisioning_again_keeps_consulta_and_its_password(server):
    _as_consulta(server)[0].close()

    server["provision"]["provision"](
        server["conn"], database=server["database"], mode="role"
    )

    conn, db = _as_consulta(server)
    assert db.table("users").count().run(conn) == 3
