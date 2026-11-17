# SPDX-License-Identifier: AGPL-3.0-or-later

"""A gpu card delegated to one category sells no capacity to another."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Iterator

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402
from rethinkdb.errors import ReqlAuthError  # noqa: E402

pytestmark = pytest.mark.real

PASSWORD = "IsardTest1!"
SHARED_TEMPLATE_ID = "template-test-001"
CARD_MODEL = "NVIDIA-A40"
PROFILE = "NVIDIA-A40-24Q"
OTHER_USER = ("user_e2e_14", PASSWORD, "default")
OWNER_CATEGORY = "07962917-9649-436e-b103-559c36c04afd"
OWNER_USER = ("user02", "xu[CN_Fv", OWNER_CATEGORY)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


def _now(minutes: int = 0) -> datetime:
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(
        minutes=minutes
    )


def _login(username: str, password: str, category: str) -> IsardClient:
    client = IsardClient()
    client.login(username, password, category_id=category)
    return client


def _connect():
    host = os.environ.get("RETHINKDB_HOST", "isard-db")
    port = int(os.environ.get("RETHINKDB_PORT", "28015"))
    try:
        return r.connect(
            **rethink_connect_kwargs(
                host=host, port=port, db=os.environ.get("RETHINKDB_DB", "isard")
            )
        )
    except ReqlAuthError:
        raise
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"RethinkDB not reachable at {host}:{port}: {exc}")


def _set_template_allowed(admin_client: IsardClient, allowed: dict) -> None:
    admin_client.post(
        "/api/v4/item/allowed/update/domains",
        json_body={"id": SHARED_TEMPLATE_ID, "allowed": allowed},
        expected=(200, 204),
    )


def _template_allowed() -> dict:
    conn = _connect()
    try:
        return r.table("domains").get(SHARED_TEMPLATE_ID)["allowed"].run(conn)
    finally:
        conn.close()


def _swap_global_pool(category: str, value):
    conn = _connect()
    try:
        table = r.table("categories").get(category)
        previous = table["gpu_use_global_pool"].default(None).run(conn)
        if value is None:
            table.replace(r.row.without("gpu_use_global_pool")).run(conn)
        else:
            table.update({"gpu_use_global_pool": value}).run(conn)
        return previous
    finally:
        conn.close()


def _make_desktop(client: IsardClient, name: str, vgpu: str) -> str:
    templates = client.get("/api/v4/items/templates/allowed/all")
    usable = [t["id"] for t in templates if t["id"] == SHARED_TEMPLATE_ID]
    assert usable, f"{SHARED_TEMPLATE_ID} not shared with this account: {templates!r}"
    desktop = client.post(
        "/api/v4/item/desktop",
        json_body={
            "template_id": usable[0],
            "name": name,
            "description": "",
            "persistent": True,
            "reservables": {"vgpus": [vgpu]},
        },
    )
    client.poll_desktop_status(desktop["id"], want={"Stopped", "Failed"}, max_wait=120)
    return desktop["id"]


def _book(client: IsardClient, desktop_id: str, start: datetime, end: datetime):
    return client.raw(
        "POST",
        "/api/v4/item/booking/event",
        json={
            "item_id": desktop_id,
            "item_type": "desktop",
            "start": _iso(start),
            "end": _iso(end),
            "title": "integration",
        },
    )


@pytest.fixture(scope="module")
def world(admin_client: IsardClient, test_namespace: str) -> Iterator[dict]:
    rule = f"{test_namespace}category_rule"
    admin_client.post(
        "/api/v4/admin/item/table/add/bookings_priority",
        json_body={
            "id": rule,
            "rule_id": rule,
            "name": rule,
            "description": "",
            "allowed": {
                "roles": ["user", "advanced"],
                "categories": False,
                "groups": False,
                "users": False,
            },
            "priority": 500,
            "forbid_time": 60,
            "max_time": 240,
            "max_items": 20,
        },
        expected=(200, 201, 204),
    )
    card = None
    desktops: list[str] = []
    template_allowed = _template_allowed()
    global_pool = _swap_global_pool(OTHER_USER[2], True)
    try:
        _set_template_allowed(
            admin_client,
            {
                "roles": False,
                "categories": ["default", OWNER_CATEGORY],
                "groups": False,
                "users": False,
            },
        )
        card = admin_client.post(
            "/api/v4/item/reservable/gpus",
            json_body={
                "name": f"{test_namespace}category_card",
                "bookable": CARD_MODEL,
            },
        )["id"]
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{card}/{PROFILE}",
            json_body={"enabled": True},
        )
        admin_client.post(
            "/api/v4/item/allowed/update/reservables_vgpus",
            json_body={
                "id": PROFILE,
                "allowed": {
                    "roles": ["user", "advanced"],
                    "categories": False,
                    "groups": False,
                    "users": False,
                },
            },
            expected=(200, 204),
        )
        admin_client.put(
            "/api/v4/admin/item/table/update/reservables_vgpus",
            json_body={"id": PROFILE, "priority_id": rule},
        )
        admin_client.post(
            "/api/v4/item/planning",
            json_body={
                "item_type": "gpus",
                "item_id": card,
                "subitem_id": PROFILE,
                "start": _iso(_now(30)),
                "end": _iso(_now(300)),
            },
        )
        other = _login(*OTHER_USER)
        owner = _login(*OWNER_USER)
        d_other = _make_desktop(other, f"{test_namespace}category_other", PROFILE)
        desktops.append(d_other)
        d_owner = _make_desktop(owner, f"{test_namespace}category_owner", PROFILE)
        desktops.append(d_owner)
        # After the desktops: creation only offers profiles of cards the user can see.
        admin_client.put(
            f"/api/v4/admin/items/reservables/gpus/{card}",
            json_body={"category": OWNER_CATEGORY},
        )
        yield {
            "card": card,
            "other": other,
            "owner": owner,
            "d_other": d_other,
            "d_owner": d_owner,
        }
    finally:
        for desktop_id in desktops:
            admin_client.raw(
                "DELETE", f"/api/v4/item/desktop/{desktop_id}?permanent=true"
            )
        if card:
            admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")
        _set_template_allowed(admin_client, template_allowed)
        _swap_global_pool(OTHER_USER[2], global_pool)
        admin_client.raw("DELETE", f"/api/v4/admin/item/table/bookings_priority/{rule}")


def test_another_category_cannot_book_a_delegated_card(world: dict):
    """On main a user of another category gets 201 on the delegated card."""
    resp = _book(world["other"], world["d_other"], _now(240), _now(270))
    assert resp.status_code == 409, (
        f"wanted 409 booking_does_not_fit_date, got {resp.status_code} "
        f"{resp.text[:300]}"
    )
    assert (
        resp.json().get("description_code") == "booking_does_not_fit_date"
    ), resp.text[:300]
    conn = _connect()
    try:
        rows = list(r.table("bookings").filter({"item_id": world["d_other"]}).run(conn))
    finally:
        conn.close()
    assert rows == [], f"wanted no booking for the other category, got {rows!r}"


def test_another_category_sees_no_availability_on_a_delegated_card(world: dict):
    """On main the owner category's booking shows up as a free slot."""
    owner = world["owner"]
    booked = _book(owner, world["d_owner"], _now(120), _now(150))
    assert (
        booked.status_code == 201
    ), f"owner booking: wanted 201, got {booked.status_code} {booked.text[:300]}"
    try:
        resp = world["other"].raw(
            "GET", f"/api/v4/item/booking/availability/desktop/{world['d_other']}"
        )
        assert (
            resp.status_code == 200
        ), f"availability: wanted 200, got {resp.status_code} {resp.text[:300]}"
        assert (
            resp.json() == []
        ), f"wanted no availability for the other category, got {resp.text[:500]}"
    finally:
        owner.raw("DELETE", f"/api/v4/item/booking/event/{booked.json()['id']}")


def test_owner_category_books_its_delegated_card(world: dict):
    """Positive twin: the owner category books and the booking lands on the card."""
    owner = world["owner"]
    resp = _book(owner, world["d_owner"], _now(180), _now(210))
    assert (
        resp.status_code == 201
    ), f"owner booking: wanted 201, got {resp.status_code} {resp.text[:300]}"
    try:
        plans = resp.json().get("plans") or []
        if not plans:
            conn = _connect()
            try:
                plans = (
                    r.table("bookings").get(resp.json()["id"]).run(conn) or {}
                ).get("plans") or []
            finally:
                conn.close()
        assert [p.get("item_id") for p in plans] == [
            world["card"]
        ], f"wanted the booking on {world['card']}, got plans={plans!r}"
    finally:
        owner.raw("DELETE", f"/api/v4/item/booking/event/{resp.json()['id']}")


def _booking_cards(booking_id: str) -> list:
    conn = _connect()
    try:
        row = r.table("bookings").get(booking_id).run(conn) or {}
    finally:
        conn.close()
    return [p.get("item_id") for p in row.get("plans") or []]


@pytest.fixture
def shared_card(admin_client: IsardClient, test_namespace: str) -> Iterator[str]:
    card = admin_client.post(
        "/api/v4/item/reservable/gpus",
        json_body={"name": f"{test_namespace}shared_card", "bookable": CARD_MODEL},
    )["id"]
    try:
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{card}/{PROFILE}",
            json_body={"enabled": True},
        )
        admin_client.post(
            "/api/v4/item/planning",
            json_body={
                "item_type": "gpus",
                "item_id": card,
                "subitem_id": PROFILE,
                "start": _iso(_now(30)),
                "end": _iso(_now(300)),
            },
        )
        yield card
    finally:
        admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


def test_owner_category_leaves_the_shared_card_to_the_others(
    world: dict, shared_card: str
):
    """On main the owner takes the shared card and the other category gets 409."""
    start, end = _now(75), _now(105)
    bookings = []
    try:
        owner_booking = _book(world["owner"], world["d_owner"], start, end)
        assert owner_booking.status_code == 201, owner_booking.text[:300]
        bookings.append((world["owner"], owner_booking.json()["id"]))
        assert _booking_cards(bookings[-1][1]) == [world["card"]]
        other_booking = _book(world["other"], world["d_other"], start, end)
        assert other_booking.status_code == 201, other_booking.text[:300]
        bookings.append((world["other"], other_booking.json()["id"]))
        assert _booking_cards(bookings[-1][1]) == [shared_card]
    finally:
        for client, booking_id in bookings:
            client.raw("DELETE", f"/api/v4/item/booking/event/{booking_id}")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_a_booking_on_the_owner_card_leaves_the_shared_card_free(
    world: dict, shared_card: str
):
    """On main the shared card shows as full and moving a booking there gets 409."""
    start, end = _now(75), _now(105)
    bookings = []
    try:
        owner_booking = _book(world["owner"], world["d_owner"], start, end)
        assert owner_booking.status_code == 201, owner_booking.text[:300]
        bookings.append((world["owner"], owner_booking.json()["id"]))
        assert _booking_cards(bookings[-1][1]) == [world["card"]]

        resp = world["other"].raw(
            "GET", f"/api/v4/item/booking/availability/desktop/{world['d_other']}"
        )
        assert resp.status_code == 200, resp.text[:300]
        free = [
            w
            for w in resp.json()
            if w.get("event_type") == "available"
            and _parse(w["start"]) <= start
            and _parse(w["end"]) >= end
        ]
        assert free, f"wanted the shared card free, got {resp.text[:500]}"

        other_booking = _book(world["other"], world["d_other"], _now(120), _now(150))
        assert other_booking.status_code == 201, other_booking.text[:300]
        bookings.append((world["other"], other_booking.json()["id"]))
        moved = world["other"].raw(
            "PUT",
            f"/api/v4/item/booking/event/{bookings[-1][1]}/edit",
            json={"title": "moved", "start": _iso(start), "end": _iso(end)},
        )
        assert moved.status_code == 200, moved.text[:300]
    finally:
        for client, booking_id in bookings:
            client.raw("DELETE", f"/api/v4/item/booking/event/{booking_id}")
