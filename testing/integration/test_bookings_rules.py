# SPDX-License-Identifier: AGPL-3.0-or-later

"""Booking creation rules the server enforces, against the live stack."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from .helpers.client import IsardClient

pytestmark = pytest.mark.real

VGPU = "NVIDIA-T4-2Q"
DISKLESS_TEMPLATE_ID = "template-s9-seed"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


def _now(minutes: int = 0) -> datetime:
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(
        minutes=minutes
    )


def _login(username: str) -> IsardClient:
    client = IsardClient()
    client.login(username, "IsardTest1!", category_id="default")
    return client


def _make_desktop(client: IsardClient, name: str, vgpu: str) -> str:
    templates = client.get("/api/v4/items/templates/allowed/all")
    usable = [t for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
    assert usable, "no usable template for this account — is the stack seeded?"
    desktop = client.post(
        "/api/v4/item/desktop",
        json_body={
            "template_id": usable[0]["id"],
            "name": name,
            "description": "",
            "persistent": True,
            "reservables": {"vgpus": [vgpu]},
        },
        expected=(200, 201),
    )
    desktop_id = desktop["id"]
    client.poll_desktop_status(desktop_id, want={"Stopped", "Failed"}, max_wait=120)
    return desktop_id


def _refused(resp, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text[:300]
    assert resp.json().get("description_code") == code, resp.text[:300]


def _book(client: IsardClient, desktop_id: str, start, end, **extra):
    body = {
        "item_id": desktop_id,
        "item_type": "desktop",
        "start": _iso(start),
        "end": _iso(end),
        "title": "rules",
    }
    body.update(extra)
    return client.raw("POST", "/api/v4/item/booking/event", json=body)


# Fixtures


@pytest.fixture(scope="module")
def user_client():
    return _login("user_e2e_15")


@pytest.fixture(scope="module")
def user_desktop(user_client, test_namespace):
    desktop_id = _make_desktop(user_client, f"{test_namespace}rules_t4", VGPU)
    yield desktop_id
    user_client.raw("DELETE", f"/api/v4/item/desktop/{desktop_id}")


@pytest.fixture(autouse=True)
def _reset_bookings(user_client):
    # Clear the user's bookings after each test so max_items starts fresh.
    yield
    for booking in user_client.get("/api/v4/items/bookings") or []:
        user_client.raw("DELETE", f"/api/v4/item/booking/event/{booking['id']}")


def test_booking_inside_forbid_time_is_rejected(user_client, user_desktop):
    ok_start = _now(60)  # well outside the 15-min forbid_time
    ok = _book(user_client, user_desktop, ok_start, ok_start + timedelta(minutes=30))
    assert ok.status_code == 201
    user_client.raw("DELETE", f"/api/v4/item/booking/event/{ok.json()['id']}")

    start = _now(5)  # inside the 15-min forbid_time
    resp = _book(user_client, user_desktop, start, start + timedelta(minutes=30))
    _refused(resp, 400, "booking_within_forbid_time")


def test_booking_over_max_time_is_rejected(user_client, user_desktop):
    ok_start = _now(60)
    ok = _book(user_client, user_desktop, ok_start, ok_start + timedelta(minutes=120))
    assert ok.status_code == 201  # 120 min is the inclusive boundary
    user_client.raw("DELETE", f"/api/v4/item/booking/event/{ok.json()['id']}")

    start = _now(60)
    resp = _book(user_client, user_desktop, start, start + timedelta(minutes=150))
    _refused(resp, 400, "booking_exceeds_max_time")


def test_booking_with_end_before_start_is_rejected(user_client, user_desktop):
    ok_start = _now(60)
    ok = _book(user_client, user_desktop, ok_start, ok_start + timedelta(minutes=30))
    assert ok.status_code == 201
    user_client.raw("DELETE", f"/api/v4/item/booking/event/{ok.json()['id']}")

    start = _now(120)
    resp = _book(user_client, user_desktop, start, start - timedelta(minutes=30))
    _refused(resp, 400, "booking_end_before_start")


def test_booking_entirely_in_the_past_is_rejected(user_client, user_desktop):
    ok_start = _now(60)
    ok = _book(user_client, user_desktop, ok_start, ok_start + timedelta(minutes=30))
    assert ok.status_code == 201
    user_client.raw("DELETE", f"/api/v4/item/booking/event/{ok.json()['id']}")

    start = _now(-180)
    resp = _book(user_client, user_desktop, start, start + timedelta(minutes=30))
    _refused(resp, 400, "booking_in_the_past")


def test_booking_shorter_than_minimum_is_rejected(user_client, user_desktop):
    ok_start = _now(60)
    ok = _book(user_client, user_desktop, ok_start, ok_start + timedelta(minutes=30))
    assert ok.status_code == 201
    user_client.raw("DELETE", f"/api/v4/item/booking/event/{ok.json()['id']}")

    start = _now(60)
    resp = _book(user_client, user_desktop, start, start + timedelta(minutes=1))
    _refused(resp, 400, "booking_too_short")


def test_overlapping_bookings_of_the_same_desktop_are_rejected(
    user_client, user_desktop
):
    start = _now(60)
    first = _book(user_client, user_desktop, start, start + timedelta(minutes=60))
    assert first.status_code == 201  # the window the second one collides with
    second = _book(
        user_client,
        user_desktop,
        start + timedelta(minutes=30),
        start + timedelta(minutes=90),
    )
    _refused(second, 409, "booking_overlaps")
