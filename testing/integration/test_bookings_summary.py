# SPDX-License-Identifier: AGPL-3.0-or-later

"""The bookings summary against the live stack."""

from __future__ import annotations

from datetime import timedelta

import pytest

from .helpers import bookings as bk
from .helpers.rethink import db_connect

pytestmark = pytest.mark.real

VGPU = "NVIDIA-T4-2Q"
WIDE = {"startDate": "2020-01-01T00:00:00+0000", "endDate": "2130-01-01T00:00:00+0000"}


@pytest.fixture(scope="module")
def admin():
    return bk.login("admin_e2e_14")


@pytest.fixture(scope="module")
def member():
    return bk.login("user_e2e_15")


def _summary_ids(client):
    return {b["id"] for b in client.get("/api/v4/items/bookings", params=WIDE) or []}


def test_deployment_owner_sees_its_booking_in_the_summary(
    admin, member, test_namespace
):
    conn = db_connect()
    dep_id = bk.make_deployment(
        admin, f"{test_namespace}summary_dep", [member.user_id], VGPU
    )
    try:
        bk.wait_deployment_stopped(conn, dep_id)
        start = bk.now(120)
        resp = bk.book(
            admin, dep_id, "deployment", start, start + timedelta(minutes=30)
        )
        assert resp.status_code == 201, resp.text[:300]
        booking_id = resp.json()["id"]
        assert booking_id in _summary_ids(member)  # control: the member sees it
        assert booking_id in _summary_ids(admin)
    finally:
        bk.delete_deployment(admin, conn, dep_id)
