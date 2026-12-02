#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Give every service its own RethinkDB user, with the permissions of its role and nothing else."""

import os
import sys
import time

from rethinkdb import r

DB = os.environ.get("RETHINKDB_DB", "isard")
MODE = os.environ.get("RETHINKDB_PERMISSIONS", "table")
PROVISIONED = "/tmp/isard-db-provisioned"
READ = {"read": True}
# RethinkDB refuses a write to whoever cannot read
WRITE = {"read": True, "write": True}
OWNER = {"read": True, "write": True, "config": True}
NOTHING = {"read": None, "write": None, "config": None}

# user: (variable holding its password, permissions on the application database, on system tables)
USERS = {
    "isard_engine": ("RETHINKDB_ENGINE_PASSWORD", OWNER, {}),
    "isard_apiv4": ("RETHINKDB_APIV4_PASSWORD", WRITE, {}),
    "isard_webapp": ("RETHINKDB_WEBAPP_PASSWORD", WRITE, {}),
    "isard_scheduler": ("RETHINKDB_SCHEDULER_PASSWORD", WRITE, {}),
    "isard_socketio": ("RETHINKDB_SOCKETIO_PASSWORD", WRITE, {}),
    "isard_change_handler": ("RETHINKDB_CHANGE_HANDLER_PASSWORD", WRITE, {}),
    "isard_vpn": ("RETHINKDB_VPN_PASSWORD", WRITE, {}),
    "isard_authentication": ("RETHINKDB_AUTHENTICATION_PASSWORD", WRITE, {}),
    "isard_storage": ("RETHINKDB_STORAGE_PASSWORD", WRITE, {}),
    "isard_changefeed": ("RETHINKDB_CHANGEFEED_PASSWORD", READ, {}),
    "isard_bastion": ("RETHINKDB_BASTION_PASSWORD", READ, {}),
    "isard_orchestrator": ("RETHINKDB_ORCHESTRATOR_PASSWORD", READ, {}),
    # rethinkdb-dump reads the write hooks of every table, and that asks for config
    "isard_backup": (
        "RETHINKDB_BACKUP_PASSWORD",
        {"read": True, "config": True},
        {"server_status": READ, "table_config": READ},
    ),
    "isard_stats": ("RETHINKDB_STATS_PASSWORD", {}, {"stats": READ, "jobs": READ}),
    # for people: read on the application database, no global connect (so no r.http)
    "isard_consulta": ("RETHINKDB_CONSULTA_PASSWORD", READ, {}),
}

# Table mode: these users reach only the tables their code names (docker/storage/tests checks it)
TABLES = {
    "isard_authentication": {
        "categories": "rw",
        "config": "rw",
        "groups": "r",
        "secrets": "r",
        "users": "rw",
    },
    "isard_bastion": {
        "categories": "r",
        "config": "r",
        "deployments": "r",
        "domains": "r",
        "targets": "r",
        "users": "r",
    },
    "isard_orchestrator": {"config": "r"},
    "isard_vpn": {
        "config": "rw",
        "domains": "r",
        "hypervisors": "rw",
        "remotevpn": "rw",
        "users": "rw",
    },
    "isard_storage": {
        "domains": "r",
        "media": "rw",
        "recycle_bin": "r",
        "storage": "rw",
        "storage_pool": "rw",
    },
}


def connect(timeout=120):
    password = os.environ.get("RETHINKDB_ADMIN_PASSWORD", "")
    if not password:
        sys.exit("RETHINKDB_ADMIN_PASSWORD is empty: nothing can be provisioned")
    deadline = time.monotonic() + timeout
    while True:
        try:
            return r.connect("127.0.0.1", 28015, user="admin", password=password)
        except r.errors.ReqlAuthError:
            sys.exit(
                "The admin password of this database is not RETHINKDB_ADMIN_PASSWORD: "
                "set it in the database first (see sysadm/README.md)"
            )
        except r.errors.ReqlDriverError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _wanted(user, mode, tables):
    """Permissions of the user on the database and on each existing table of it."""
    on_database = USERS[user][1]
    if mode != "table":
        return on_database, {}
    if user in TABLES:
        return {}, {
            table: WRITE if permission == "rw" else READ
            for table, permission in TABLES[user].items()
            if table in tables
        }
    if user == "isard_backup":
        # config per table keeps it from creating tables; rethinkdb-dump still reads the write hooks
        return READ, {table: {"config": True} for table in tables}
    return on_database, {}


def provision(conn, users=USERS, database=DB, mode=MODE):
    passwords = {
        user: os.environ.get(variable, "") for user, (variable, _, _) in users.items()
    }
    for user, password in passwords.items():
        if not password:
            sys.exit(f"{users[user][0]} is empty: {user} would have no password")
    if database not in r.db_list().run(conn):
        r.db_create(database).run(conn)
    accounts = r.db("rethinkdb").table("users")
    for user in users:
        accounts.insert(
            {"id": user, "password": passwords[user]}, conflict="replace"
        ).run(conn)
    reconcile(conn, users, database, mode)
    for user in accounts.filter(r.row["id"].match("^isard_"))["id"].run(conn):
        if user not in users:
            accounts.get(user).delete().run(conn)


def reconcile(conn, users=USERS, database=DB, mode=MODE):
    """Grant what differs from rethinkdb.permissions, so a pass with nothing to change only reads."""
    tables = set(r.db(database).table_list().run(conn))
    wanted = {}
    for user, (_, _, on_system) in users.items():
        on_database, on_tables = _wanted(user, mode, tables)
        wanted[(user, database, None)] = on_database
        for table, permissions in on_tables.items():
            wanted[(user, database, table)] = permissions
        for table, permissions in on_system.items():
            wanted[(user, "rethinkdb", table)] = permissions
    granted = {
        (row["user"], row.get("database"), row.get("table")): row["permissions"]
        for row in r.db("rethinkdb").table("permissions").run(conn)
        if row["user"] in users
    }
    for user, db, table in set(wanted) | set(granted):
        if db not in (database, "rethinkdb") or (
            db == database and table not in tables | {None}
        ):
            continue
        want = wanted.get((user, db, table), {})
        if granted.get((user, db, table), {}) == want:
            continue
        scope = r.db(db) if table is None else r.db(db).table(table)
        scope.grant(user, {**NOTHING, **want}).run(conn)


def watch(conn, database=DB, mode=MODE, interval=60, stop=None):
    """Reconcile whenever a table of the database appears or goes, and every interval anyway."""
    while stop is None or not stop.is_set():
        try:
            feed = (
                r.db("rethinkdb")
                .table("table_config")
                .filter({"db": database})
                .changes()
                .run(conn)
            )
            while stop is None or not stop.is_set():
                try:
                    feed.next(wait=interval)
                except r.errors.ReqlTimeoutError:
                    pass
                reconcile(conn, database=database, mode=mode)
        except r.errors.ReqlDriverError:
            if stop is not None and stop.is_set():
                return
            time.sleep(1)
            conn = connect()


if __name__ == "__main__":
    conn = connect()
    provision(conn)
    with open(PROVISIONED, "w") as flag:
        flag.write(str(os.getpid()))
    print(f"RethinkDB: {len(USERS)} users provisioned, {MODE} permissions")
    watch(conn)
