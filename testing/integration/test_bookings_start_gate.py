# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop booked for now passes the start gate."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator

import pytest

from .helpers.client import IsardClient

pytestmark = pytest.mark.real

PASSWORD = "IsardTest1!"
DISKLESS_TEMPLATE_ID = "template-s9-seed"
CARD_MODEL = "NVIDIA-A40"
MANY_UNITS_PROFILE = "NVIDIA-A40-3Q"
ONE_UNIT_PROFILE = "NVIDIA-A40-48Q"
DOMAIN_CACHE_TTL = 10


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


def _now(minutes: int = 0) -> datetime:
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(
        minutes=minutes
    )


def _login(username: str) -> IsardClient:
    client = IsardClient()
    client.login(username, PASSWORD, category_id="default")
    return client


def _make_desktop(client: IsardClient, name: str, vgpu: str) -> str:
    templates = client.get("/api/v4/items/templates/allowed/all")
    usable = [t["id"] for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
    assert usable, f"no derivable template for this account: {templates!r}"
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


def _book_now(
    client: IsardClient, desktop_id: str, minutes: int, start: datetime | None = None
):
    start = start or _now(0)
    return client.raw(
        "POST",
        "/api/v4/item/booking/event",
        json={
            "item_id": desktop_id,
            "item_type": "desktop",
            "start": _iso(start),
            "end": _iso(start + timedelta(minutes=minutes)),
            "title": "integration",
            "now": True,
        },
    )


def _start(client: IsardClient, desktop_id: str):
    return client.raw("PUT", f"/api/v4/item/desktop/{desktop_id}/start")


@pytest.fixture(scope="module")
def start_now_rule(admin_client: IsardClient, test_namespace: str) -> Iterator[str]:
    rule = f"{test_namespace}start_now_rule"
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
    yield rule
    admin_client.raw("DELETE", f"/api/v4/admin/item/table/bookings_priority/{rule}")


@pytest.fixture(scope="module", autouse=True)
def global_gpu_pool(admin_client: IsardClient) -> Iterator[None]:
    api = "/api/v4/admin/item/category/default"
    category = admin_client.get(api)
    previous = category.get("gpu_use_global_pool")
    body = {"id": "default", "name": category["name"]}
    admin_client.put(api, json_body={**body, "gpu_use_global_pool": True})
    yield
    admin_client.put(
        api, json_body={**body, "gpu_use_global_pool": previous is not False}
    )


@pytest.fixture
def bookable_card(
    admin_client: IsardClient, test_namespace: str, start_now_rule: str
) -> Iterator[Callable[..., str]]:
    cards: list[str] = []

    def make(suffix: str, profile: str, plan_start: datetime | None = None) -> str:
        card = admin_client.post(
            "/api/v4/item/reservable/gpus",
            json_body={"name": f"{test_namespace}{suffix}", "bookable": CARD_MODEL},
        )["id"]
        cards.append(card)
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{card}/{profile}",
            json_body={"enabled": True},
        )
        admin_client.post(
            "/api/v4/item/allowed/update/reservables_vgpus",
            json_body={
                "id": profile,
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
            json_body={"id": profile, "priority_id": start_now_rule},
        )
        admin_client.post(
            "/api/v4/item/planning",
            json_body={
                "item_type": "gpus",
                "item_id": card,
                "subitem_id": profile,
                "start": _iso(plan_start or _now(-60)),
                "end": _iso(_now(240)),
            },
        )
        return card

    yield make
    for card in cards:
        admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


@pytest.fixture
def desktops(admin_client: IsardClient) -> Iterator[list[str]]:
    created: list[str] = []
    yield created
    for desktop_id in created:
        try:
            admin_client.poll_desktop_status(
                desktop_id, want={"Stopped", "Failed"}, max_wait=120
            )
        except Exception:
            admin_client.raw("PUT", f"/api/v4/item/desktop/{desktop_id}/stop")
        admin_client.raw("DELETE", f"/api/v4/item/desktop/{desktop_id}?permanent=true")


def test_book_now_then_start_at_once(
    bookable_card, desktops: list[str], test_namespace: str
):
    """On main this is 428 desktop_not_booked: the domain cache does not see the booking."""
    bookable_card("start_now_card", MANY_UNITS_PROFILE)
    user = _login("user_e2e_15")
    desktop_id = _make_desktop(user, f"{test_namespace}start_now", MANY_UNITS_PROFILE)
    desktops.append(desktop_id)

    warm = _start(user, desktop_id)
    assert (
        warm.status_code == 428
    ), f"unbooked start: wanted 428, got {warm.status_code} {warm.text[:300]}"

    booked = _book_now(user, desktop_id, 30)
    assert (
        booked.status_code == 201
    ), f"start-now booking: wanted 201, got {booked.status_code} {booked.text[:300]}"

    resp = _start(user, desktop_id)
    assert (
        resp.status_code == 200
    ), f"start right after booking: wanted 200, got {resp.status_code} {resp.text[:300]}"


def test_a_booking_holding_the_last_unit_can_start(
    bookable_card, desktops: list[str], test_namespace: str
):
    """On main this is 428 current_plan_doesnt_match: the booking took the only unit."""
    # The booking must begin with the plan, whose start the planner rounds up to 5 minutes.
    now = _now()
    start = now - timedelta(minutes=now.minute % 5)
    bookable_card("last_unit_card", ONE_UNIT_PROFILE, plan_start=start)
    user = _login("user_e2e_13")
    booked_desktop = _make_desktop(user, f"{test_namespace}last_unit", ONE_UNIT_PROFILE)
    desktops.append(booked_desktop)
    unbooked_desktop = _make_desktop(
        user, f"{test_namespace}last_unit_control", ONE_UNIT_PROFILE
    )
    desktops.append(unbooked_desktop)

    booked = _book_now(user, booked_desktop, 30, start=start)
    assert (
        booked.status_code == 201
    ), f"start-now booking: wanted 201, got {booked.status_code} {booked.text[:300]}"
    time.sleep(DOMAIN_CACHE_TTL + 1)

    control = _start(user, unbooked_desktop)
    assert control.status_code == 428, (
        f"unbooked desktop on a full plan: wanted 428, got {control.status_code} "
        f"{control.text[:300]}"
    )

    resp = _start(user, booked_desktop)
    assert (
        resp.status_code == 200
    ), f"start inside its booking: wanted 200, got {resp.status_code} {resp.text[:300]}"
