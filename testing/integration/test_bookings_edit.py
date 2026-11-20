# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a booking against the live stack."""
from __future__ import annotations

from datetime import timedelta

import pytest

from .helpers import bookings as bk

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
