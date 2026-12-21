# SPDX-License-Identifier: AGPL-3.0-or-later

"""Planning creation rules against the live stack."""
from __future__ import annotations

from datetime import timedelta

import pytest

from .helpers import bookings as bk
from .helpers.rethink import db_connect

pytestmark = pytest.mark.real

CARD = "e2e-gpu-planning"
PROFILE = "NVIDIA-T4-2Q"


@pytest.fixture(scope="module")
def admin():
    return bk.login("admin_e2e_14")


@pytest.fixture(autouse=True)
def _reset(admin):
    conn = db_connect()
    yield
    from rethinkdb import r

    for plan in r.table("resource_planner").filter({"item_id": CARD}).run(conn):
        bk.delete_plan(admin, plan["id"])


def test_plan_entirely_in_the_past_is_rejected(admin):
    start = bk.now(-180)
    resp = admin.raw(
        "POST",
        "/api/v4/item/planning",
        json={
            "item_type": "gpus",
            "item_id": CARD,
            "subitem_id": PROFILE,
            "start": bk.iso(start),
            "end": bk.iso(start + timedelta(minutes=60)),
        },
    )
    assert resp.status_code >= 400
