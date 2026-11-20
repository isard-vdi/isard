# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deployment bookings against the live stack."""
from __future__ import annotations

from datetime import timedelta

import pytest
from rethinkdb import r

from .helpers import bookings as bk

pytestmark = pytest.mark.real

VGPU = "NVIDIA-T4-2Q"


@pytest.fixture(scope="module")
def admin():
    return bk.login("admin_e2e_14")


@pytest.fixture(scope="module")
def member_ids():
    conn = bk.db_connect()
    ids = []
    for username in ("user_e2e_15", "user_e2e_14"):
        rows = list(
            r.table("users")
            .filter({"username": username, "category": "default"})
            .run(conn)
        )
        assert rows, f"seeded user {username} missing"
        ids.append(rows[0]["id"])
    return ids


@pytest.fixture(scope="module")
def deployment(admin, member_ids, test_namespace):
    conn = bk.db_connect()
    dep_id = bk.make_deployment(admin, f"{test_namespace}dep", member_ids, VGPU)
    bk.wait_deployment_stopped(conn, dep_id)
    yield dep_id, conn
    bk.delete_deployment(admin, conn, dep_id)


@pytest.fixture(autouse=True)
def _reset_deployment_bookings(admin, deployment):
    yield
    dep_id, conn = deployment
    for booking in (
        r.table("bookings").filter({"item_id": dep_id}).pluck("id").run(conn)
    ):
        admin.raw("DELETE", f"/api/v4/item/booking/event/{booking['id']}")


def test_deployment_booking_reserves_one_unit_per_desktop(admin, deployment):
    dep_id, _ = deployment
    start = bk.now(120)
    resp = bk.book(admin, dep_id, "deployment", start, start + timedelta(minutes=30))
    assert resp.status_code == 201, resp.text[:300]  # control: the booking is accepted
    assert resp.json()["units"] == 2  # two members, one desktop each


def test_now_booking_on_a_deployment_leaves_no_row(admin, deployment):
    dep_id, conn = deployment
    start = bk.now(0)
    resp = bk.book(
        admin, dep_id, "deployment", start, start + timedelta(minutes=45), now=True
    )
    assert resp.status_code == 400  # control: start-now on a deployment is refused
    orphans = (
        r.table("bookings")
        .filter({"item_id": dep_id, "item_type": "deployment"})
        .count()
        .run(conn)
    )
    assert orphans == 0
