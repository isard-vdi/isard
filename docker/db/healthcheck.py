#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Healthy only once the service users are in place and the server reports no critical issue."""

import os
import sys

from rethinkdb import r

try:
    with open("/tmp/isard-db-provisioned") as flag:
        provisioner = int(flag.read())
    # the provisioner keeps the permissions of every new table in place, so it must still be running
    with open(f"/proc/{provisioner}/stat") as stat:
        if stat.read().rsplit(")", 1)[1].split()[0] == "Z":
            sys.exit(1)
    conn = r.connect(
        "127.0.0.1",
        28015,
        user="admin",
        password=os.environ["RETHINKDB_ADMIN_PASSWORD"],
        timeout=3,
    )
    issues = (
        r.db("rethinkdb")
        .table("current_issues")
        .filter({"critical": True})
        .count()
        .run(conn)
    )
except Exception:
    sys.exit(1)
sys.exit(0 if issues == 0 else 1)
