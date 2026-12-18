# SPDX-License-Identifier: AGPL-3.0-or-later

"""get_orchestrator_hypervisors carries each GPU card's category delegation."""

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
    db = "test_orchestrator_" + uuid.uuid4().hex
    r.db_create(db).run(conn)
    conn.use(db)
    for table in ("hypervisors", "domains", "vgpus", "gpus"):
        r.table_create(table).run(conn)
    r.table("domains").index_create("hyp_started").run(conn)
    r.table("domains").index_wait("hyp_started").run(conn)
    r.table("hypervisors").insert({"id": "h1", "status": "Online"}).run(conn)
    r.table("gpus").insert(
        {"id": "g1", "physical_device": "card-1", "category": "cat-1"}
    ).run(conn)
    r.table("vgpus").insert(
        {
            "id": "card-1",
            "hyp_id": "h1",
            "vgpu_profile": "2Q",
            "brand": "NVIDIA",
            "model": "A10",
            "mdevs": {"2Q": {"u1": {"domain_started": False}}},
        }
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


def test_delegated_gpu_category_reaches_the_orchestrator(seeded_db):
    out = mod.HypervisorsProcessed.get_orchestrator_hypervisors("h1")
    assert out["gpus"][0]["category"] == "cat-1"
