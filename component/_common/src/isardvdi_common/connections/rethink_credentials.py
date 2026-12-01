# SPDX-License-Identifier: AGPL-3.0-or-later

import os


def rethink_connect_kwargs(**overrides):
    """Arguments of ``r.connect`` that every RethinkDB client of the stack shares."""
    kwargs = {
        "host": os.environ.get("RETHINKDB_HOST", "isard-db"),
        "port": int(os.environ.get("RETHINKDB_PORT", "28015")),
        "db": os.environ.get("RETHINKDB_DB", "isard"),
        "user": os.environ.get("RETHINKDB_USER", "admin"),
        # RETHINKDB_AUTH is the name the pool read when the database had no users
        "password": os.environ.get("RETHINKDB_PASSWORD")
        or os.environ.get("RETHINKDB_AUTH", ""),
    }
    return {**kwargs, **overrides}
