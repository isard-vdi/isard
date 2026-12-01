#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Give every service its own RethinkDB user, with the permissions of its role and nothing else."""

import os
import sys
import time

from rethinkdb import r

DB = os.environ.get("RETHINKDB_DB", "isard")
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


def provision(conn, users=USERS, database=DB):
    passwords = {
        user: os.environ.get(variable, "") for user, (variable, _, _) in users.items()
    }
    for user, password in passwords.items():
        if not password:
            sys.exit(f"{users[user][0]} is empty: {user} would have no password")
    if database not in r.db_list().run(conn):
        r.db_create(database).run(conn)
    accounts = r.db("rethinkdb").table("users")
    for user, (_, on_database, on_system) in users.items():
        accounts.insert(
            {"id": user, "password": passwords[user]}, conflict="replace"
        ).run(conn)
        r.db(database).grant(user, {**NOTHING, **on_database}).run(conn)
        for table, permissions in on_system.items():
            r.db("rethinkdb").table(table).grant(user, permissions).run(conn)
    for user in accounts.filter(r.row["id"].match("^isard_"))["id"].run(conn):
        if user not in users:
            accounts.get(user).delete().run(conn)


if __name__ == "__main__":
    provision(connect())
    print(f"RethinkDB: {len(USERS)} users provisioned")
