# SPDX-License-Identifier: AGPL-3.0-or-later

"""An open plan is not GPU demand; only near-term bookings are."""

import os
import uuid

import pytest
from isardvdi_common.lib.bookings import bookings as mod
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
    db = "test_bookings_" + uuid.uuid4().hex
    r.db_create(db).run(conn)
    conn.use(db)
    r.table_create("bookings").run(conn)
    r.table_create("resource_planner").run(conn)
    r.table("resource_planner").insert(
        {
            "id": "p1",
            "item_type": "gpus",
            "item_id": "card-1",
            "subitem_id": "NVIDIA-A10-2Q",
            "units": 5,
            "event_type": "available",
            "start": r.now(),
            "end": r.time(2027, 1, 1, "Z"),
        }
    ).run(conn)
    r.table("bookings").insert(
        {
            "id": "b-future",
            "units": 5,
            "reservables": {"vgpus": ["NVIDIA-A10-2Q"]},
            "start": r.time(2027, 6, 1, "Z"),
            "end": r.time(2027, 6, 2, "Z"),
        }
    ).run(conn)

    monkeypatch.setattr(
        mod.BookingsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.BookingsProcessed),
        "_rdb_connection",
        property(lambda self: conn),
    )
    yield conn
    r.db_drop(db).run(conn)
    conn.close()


def test_an_open_plan_and_a_far_future_booking_are_not_current_demand(seeded_db):
    forecast = mod.BookingsProcessed.get_booking_profile_count_within_one_hour()
    assert forecast == []
