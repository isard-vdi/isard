# SPDX-License-Identifier: AGPL-3.0-or-later

"""The GPU booking power-on advance is configurable via the environment."""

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
    r.table("bookings").insert(
        {
            "id": "b1",
            "units": 5,
            "reservables": {"vgpus": ["NVIDIA-A10-2Q"]},
            "start": r.now().add(45 * 60),
            "end": r.now().add(2 * 3600),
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


def _profile(forecast):
    for p in forecast:
        if p["brand"] == "NVIDIA" and p["model"] == "A10" and p["profile"] == "2Q":
            return p
    return None


def test_power_on_advance_is_read_from_the_environment(seeded_db, monkeypatch):
    monkeypatch.setenv("BOOKINGS_GPU_POWER_ON_MINUTES", "60")
    forecast = mod.BookingsProcessed.get_booking_profile_count_within_one_hour()
    profile = _profile(forecast)
    assert profile is not None
    assert profile["to_create"]["units"] == 5
