# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deployment bookings against the live stack."""
from __future__ import annotations

import time
from datetime import timedelta

import pytest
from rethinkdb import r

from .helpers import bookings as bk
from .helpers.rethink import db_connect

pytestmark = pytest.mark.real

VGPU = "NVIDIA-T4-2Q"
CACHE_SETTLE = 6


@pytest.fixture(scope="module")
def admin():
    return bk.login("admin_e2e_14")


@pytest.fixture(scope="module")
def member_ids():
    conn = db_connect()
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
    conn = db_connect()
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


def _user_view(client, dep_id, user_id):
    return client.get(f"/api/v4/item/deployment/{dep_id}/desktops/user/{user_id}")[
        "info"
    ]


def test_user_view_offers_the_booking_only_to_who_can_make_it(
    admin, member_ids, deployment
):
    dep_id, conn = deployment
    r.table("domains").get_all(dep_id, index="tag").update({"tag_visible": True}).run(
        conn
    )
    member = bk.login("user_e2e_15")
    start = bk.now(120)

    for client, can_book, status in ((member, False, 403), (admin, True, 201)):
        info = _user_view(client, dep_id, member_ids[0])
        assert info["needs_booking"] is True
        assert info["can_book"] is can_book
        resp = bk.book(
            client, dep_id, "deployment", start, start + timedelta(minutes=30)
        )
        assert resp.status_code == status, resp.text[:300]


def test_user_view_ignores_the_booking_of_a_single_desktop(
    admin, member_ids, deployment
):
    dep_id, conn = deployment
    start = bk.now(120)
    bookings = []
    for desktop in r.table("domains").get_all(dep_id, index="tag").run(conn):
        resp = bk.book(
            admin, desktop["id"], "desktop", start, start + timedelta(minutes=30)
        )
        assert resp.status_code == 201, resp.text[:300]
        bookings.append(resp.json()["id"])
    try:
        time.sleep(CACHE_SETTLE)
        info = _user_view(admin, dep_id, member_ids[0])
        assert info["needs_booking"] is True
        assert info["next_booking_start"] is None
    finally:
        for booking_id in bookings:
            admin.raw("DELETE", f"/api/v4/item/booking/event/{booking_id}")


def test_user_view_of_a_mixed_deployment_needs_booking(
    admin, member_ids, test_namespace
):
    conn = db_connect()
    template_id = bk.allowed_template(admin)
    dep_id = admin.post(
        "/api/v4/item/deployment",
        json_body={
            "name": f"{test_namespace}mixed",
            "description": "",
            "allowed": {"users": member_ids, "groups": False},
            "create_owner_desktop": False,
            "desktops": [
                {"template_id": template_id, "name": f"{test_namespace}plain"[:40]},
                {
                    "template_id": template_id,
                    "name": f"{test_namespace}gpu"[:40],
                    "reservables": {"vgpus": [VGPU]},
                },
            ],
        },
        expected=(200, 201),
    )["id"]
    try:
        bk.wait_deployment_stopped(conn, dep_id)
        time.sleep(CACHE_SETTLE)
        assert _user_view(admin, dep_id, member_ids[0])["needs_booking"] is True
    finally:
        bk.delete_deployment(admin, conn, dep_id)
