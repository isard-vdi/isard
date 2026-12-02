# SPDX-License-Identifier: AGPL-3.0-or-later

"""docker/db/provision.py, table mode: the narrow services reach their own tables and no other."""

import os
import runpy
import threading
import time
import uuid
from pathlib import Path

import pytest
from rethinkdb import r
from rethinkdb.errors import ReqlPermissionError

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")
HOST, _, PORT = RETHINKDB_ADDRESS.partition(":")
PROVISION = Path(__file__).resolve().parents[3] / "docker" / "db" / "provision.py"
ADMIN_PASSWORD = "admin-password-for-the-test"
UNLISTED = "logs_users"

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
    database = f"isard_tables_{uuid.uuid4().hex[:8]}"
    conn = _connect()
    tables = {table for entry in provision["TABLES"].values() for table in entry} | {
        UNLISTED
    }
    try:
        r.db_create(database).run(conn)
        for table in sorted(tables):
            r.db(database).table_create(table).run(conn)
            r.db(database).table(table).insert({"id": f"{table}-0"}).run(conn)
        provision["provision"](conn, database=database, mode="table")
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
    return _connect(user, server["password"](user)), r.db(server["database"])


def _can_read(server, user, table):
    conn, db = _as(server, user)
    try:
        db.table(table).count().run(conn)
        return True
    except ReqlPermissionError:
        return False


def _can_write(server, user, table):
    conn, db = _as(server, user)
    try:
        db.table(table).insert({"id": f"by-{user}-{uuid.uuid4().hex[:6]}"}).run(conn)
        return True
    except ReqlPermissionError:
        return False


@pytest.mark.parametrize(
    "user",
    [
        "isard_authentication",
        "isard_bastion",
        "isard_orchestrator",
        "isard_vpn",
        "isard_storage",
    ],
)
def test_a_narrow_service_reaches_its_tables_as_listed_and_no_other(server, user):
    entry = server["provision"]["TABLES"][user]

    for table, permission in entry.items():
        assert _can_read(server, user, table), (user, table)
        assert _can_write(server, user, table) == (permission == "rw"), (user, table)
    assert not _can_read(server, user, UNLISTED)


def test_the_bastion_cannot_read_the_secrets(server):
    assert not _can_read(server, "isard_bastion", "secrets")


def test_authentication_cannot_write_desktops(server):
    assert not _can_write(server, "isard_authentication", "domains")


def test_the_central_services_keep_their_role(server):
    assert _can_write(server, "isard_apiv4", UNLISTED)
    assert _can_read(server, "isard_changefeed", UNLISTED)
    assert not _can_write(server, "isard_changefeed", UNLISTED)


def test_consulta_reads_every_table_and_writes_none(server):
    tables = r.db(server["database"]).table_list().run(server["conn"])

    assert "secrets" in tables and UNLISTED in tables
    for table in tables:
        assert _can_read(server, "isard_consulta", table), table
        assert not _can_write(server, "isard_consulta", table), table


@pytest.mark.parametrize("mode", ["table", "role"])
def test_consulta_holds_read_on_the_whole_database_in_both_modes(server, mode):
    conn, database = server["conn"], server["database"]
    server["provision"]["provision"](conn, database=database, mode=mode)

    granted = list(
        r.db("rethinkdb")
        .table("permissions")
        .filter({"user": "isard_consulta"})
        .run(conn)
    )

    assert len(granted) == 1, granted
    assert granted[0]["database"] == database
    assert "table" not in granted[0]
    assert granted[0]["permissions"] == {"read": True}


def test_the_backup_user_reads_every_table_and_cannot_create_one(server):
    conn, db = _as(server, "isard_backup")

    assert db.table(UNLISTED).count().run(conn) == 1
    assert db.table("users").config().run(conn)["name"] == "users"
    with pytest.raises(ReqlPermissionError):
        db.table_create("made_by_the_backup").run(conn)


def test_a_table_created_later_gets_its_permissions_from_the_watcher(server):
    conn, database = server["conn"], server["database"]
    r.db(database).table_drop("storage_pool").run(conn)
    server["provision"]["provision"](conn, database=database, mode="table")
    stop = threading.Event()
    watcher = threading.Thread(
        target=server["provision"]["watch"],
        args=(_connect(), database, "table", 1, stop),
        daemon=True,
    )
    watcher.start()
    try:
        r.db(database).table_create("storage_pool").run(conn)
        deadline = time.monotonic() + 10
        while not _can_write(server, "isard_storage", "storage_pool"):
            assert (
                time.monotonic() < deadline
            ), "the new table never got its permissions"
            time.sleep(0.2)
    finally:
        stop.set()
        watcher.join(timeout=10)


def test_role_mode_gives_back_the_database_wide_permissions_and_no_table_leftovers(
    server,
):
    conn, database = server["conn"], server["database"]

    server["provision"]["provision"](conn, database=database, mode="role")

    assert _can_read(server, "isard_bastion", "secrets")
    assert not _can_write(server, "isard_bastion", "secrets")
    assert _can_write(server, "isard_authentication", "domains")
    leftovers = (
        r.db("rethinkdb")
        .table("permissions")
        .filter(lambda row: row["user"].match("^isard_") & row.has_fields("table"))
        .filter({"database": database})
        .count()
        .run(conn)
    )
    assert leftovers == 0


def test_going_back_to_table_mode_closes_everything_again(server):
    conn, database = server["conn"], server["database"]
    server["provision"]["provision"](conn, database=database, mode="role")

    server["provision"]["provision"](conn, database=database, mode="table")

    assert not _can_read(server, "isard_bastion", "secrets")
    assert not _can_write(server, "isard_authentication", "domains")
