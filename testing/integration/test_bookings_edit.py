# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a booking against the live stack."""
from __future__ import annotations

from datetime import timedelta

import pytest
from rethinkdb import r

from .helpers import bookings as bk
from .helpers.rethink import db_connect

pytestmark = pytest.mark.real

VGPU = "NVIDIA-T4-2Q"


@pytest.fixture(scope="module")
def owner():
    return bk.login("user_e2e_15")


@pytest.fixture(scope="module")
def desktop(owner, test_namespace):
    desktop_id = bk.make_desktop(owner, f"{test_namespace}edit_t4", VGPU)
    yield desktop_id
    owner.raw("DELETE", f"/api/v4/item/desktop/{desktop_id}")


@pytest.fixture(autouse=True)
def _reset(owner):
    yield
    for booking in owner.get("/api/v4/items/bookings") or []:
        owner.raw("DELETE", f"/api/v4/item/booking/event/{booking['id']}")


def _create(owner, desktop, offset=60, dur=30):
    start = bk.now(offset)
    resp = bk.book(owner, desktop, "desktop", start, start + timedelta(minutes=dur))
    assert resp.status_code == 201, resp.text[:300]
    return resp.json()["id"], start


def _job_times(conn, booking_id):
    out = {}
    for job in (
        r.table("scheduler_jobs")
        .filter(lambda j: j["id"].match("^" + booking_id))
        .pluck("id", "next_run_time")
        .run(conn)
    ):
        out[job["id"].split(".")[-1]] = str(job.get("next_run_time"))
    return out


def test_edit_moves_the_booking(owner, desktop):
    booking_id, start = _create(owner, desktop)
    new_start = start + timedelta(minutes=30)
    resp = owner.raw(
        "PUT",
        f"/api/v4/item/booking/event/{booking_id}/edit",
        json={
            "title": "moved",
            "start": bk.iso(new_start),
            "end": bk.iso(new_start + timedelta(minutes=30)),
        },
    )
    assert resp.status_code == 200, resp.text[:300]


def test_edit_reprograms_scheduler_jobs(owner, desktop):
    conn = db_connect()
    booking_id, start = _create(owner, desktop)
    before = _job_times(conn, booking_id)
    assert before.get("in_reservable"), "booking did not schedule its boundary jobs"
    new_start = start + timedelta(minutes=120)
    owner.raw(
        "PUT",
        f"/api/v4/item/booking/event/{booking_id}/edit",
        json={
            "title": "moved",
            "start": bk.iso(new_start),
            "end": bk.iso(new_start + timedelta(minutes=30)),
        },
    )
    after = _job_times(conn, booking_id)
    assert after.get("in_reservable") != before.get("in_reservable")
