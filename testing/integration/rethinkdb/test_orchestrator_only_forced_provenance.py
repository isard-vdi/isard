# SPDX-License-Identifier: AGPL-3.0-or-later

"""The orchestrator only clears an only_forced flag it set itself."""

import os
import uuid

import pytest
from isardvdi_common.lib.hypervisors import hypervisors as mod
from rethinkdb import r

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")

pytestmark = pytest.mark.skipif(
    not RETHINKDB_ADDRESS, reason="ISARD_TEST_RETHINKDB is unset"
)


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def seeded_db(monkeypatch):
    host, _, port = RETHINKDB_ADDRESS.partition(":")
    conn = r.connect(host=host, port=int(port or 28015))
    db = "test_only_forced_" + uuid.uuid4().hex
    r.db_create(db).run(conn)
    conn.use(db)
    r.table_create("hypervisors").run(conn)
    r.table("hypervisors").insert(
        [
            {"id": "manual", "status": "Online", "only_forced": True},
            {"id": "h", "status": "Online"},
        ]
    ).run(conn)

    monkeypatch.setattr(
        mod.HypervisorsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.HypervisorsProcessed),
        "_rdb_connection",
        property(lambda self: conn),
    )
    yield conn
    r.db_drop(db).run(conn)
    conn.close()


def test_a_manual_only_forced_is_not_cleared_by_the_orchestrator(seeded_db):
    mod.HypervisorsProcessed.set_hyper_only_forced("manual", False)
    assert r.table("hypervisors").get("manual").run(seeded_db)["only_forced"] is True


def test_an_orchestrator_only_forced_round_trips(seeded_db):
    mod.HypervisorsProcessed.set_hyper_only_forced("h", True)
    row = r.table("hypervisors").get("h").run(seeded_db)
    assert row["only_forced"] is True
    assert row["only_forced_by_orchestrator"] is True

    mod.HypervisorsProcessed.set_hyper_only_forced("h", False)
    assert r.table("hypervisors").get("h").run(seeded_db)["only_forced"] is False
