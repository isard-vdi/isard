# SPDX-License-Identifier: AGPL-3.0-or-later

"""A plan that bridges two plans of the same profile leaves one plan."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Iterator

import pytest

from .helpers.bookings import db_connect
from .helpers.client import IsardClient

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

pytestmark = pytest.mark.real

DISKLESS_TEMPLATE_ID = "template-s9-seed"
CARD_MODEL = "NVIDIA-A40"
PROFILE = "NVIDIA-A40-4Q"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


def _plan(admin: IsardClient, card: str, start: datetime, end: datetime) -> str:
    return admin.post(
        "/api/v4/item/planning",
        json_body={
            "item_type": "gpus",
            "item_id": card,
            "subitem_id": PROFILE,
            "start": _iso(start),
            "end": _iso(end),
        },
    )["id"]


@pytest.fixture
def card_and_desktop(
    admin_client: IsardClient, test_namespace: str
) -> Iterator[tuple[str, str]]:
    card = admin_client.post(
        "/api/v4/item/reservable/gpus",
        json_body={"name": f"{test_namespace}bridge_card", "bookable": CARD_MODEL},
    )["id"]
    desktop_id = None
    try:
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{card}/{PROFILE}",
            json_body={"enabled": True},
        )
        templates = admin_client.get("/api/v4/items/templates/allowed/all")
        usable = [t["id"] for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
        assert usable, f"no derivable template for the admin: {templates!r}"
        desktop_id = admin_client.post(
            "/api/v4/item/desktop",
            json_body={
                "template_id": usable[0],
                "name": f"{test_namespace}bridge_desktop",
                "description": "",
                "persistent": True,
                "reservables": {"vgpus": [PROFILE]},
            },
        )["id"]
        admin_client.poll_desktop_status(
            desktop_id, want={"Stopped", "Failed"}, max_wait=120
        )
        yield card, desktop_id
    finally:
        if desktop_id:
            admin_client.raw(
                "DELETE", f"/api/v4/item/desktop/{desktop_id}?permanent=true"
            )
        admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


def test_a_plan_bridging_two_plans_leaves_one(
    admin_client: IsardClient, card_and_desktop: tuple[str, str]
):
    """On main two overlapping plans remain and the booking stays on the later one."""
    card, desktop_id = card_and_desktop
    base = datetime.now(timezone.utc).replace(
        minute=0, second=0, microsecond=0
    ) + timedelta(hours=2)

    def minutes(m):
        return base + timedelta(minutes=m)

    earlier = _plan(admin_client, card, minutes(60), minutes(120))
    later = _plan(admin_client, card, minutes(180), minutes(300))
    resp = admin_client.raw(
        "POST",
        "/api/v4/item/booking/event",
        json={
            "item_id": desktop_id,
            "item_type": "desktop",
            "start": _iso(minutes(200)),
            "end": _iso(minutes(230)),
            "title": "integration",
        },
    )
    assert (
        resp.status_code == 201
    ), f"booking: wanted 201, got {resp.status_code} {resp.text[:300]}"
    booking_id = resp.json()["id"]

    conn = db_connect()
    try:
        booking = r.table("bookings").get(booking_id).run(conn)
        assert [p["plan_id"] for p in booking["plans"]] == [
            later
        ], f"precondition: wanted the booking on {later}, got {booking['plans']!r}"

        _plan(admin_client, card, minutes(120), minutes(180))

        plans = list(
            r.table("resource_planner").get_all(card, index="item_id").run(conn)
        )
        assert [p["id"] for p in plans] == [earlier], (
            f"wanted only {earlier} left on the card, got "
            f"{[(p['id'], p['start'], p['end']) for p in plans]!r}"
        )
        survivor = plans[0]
        assert survivor["start"] == minutes(60) and survivor["end"] >= minutes(
            300
        ) - timedelta(
            seconds=1
        ), f"survivor spans {survivor['start']}..{survivor['end']}"
        assert r.table("resource_planner").get(later).run(conn) is None

        booking = r.table("bookings").get(booking_id).run(conn)
        assert [p["plan_id"] for p in booking["plans"]] == [
            earlier
        ], f"wanted the booking moved to {earlier}, got {booking['plans']!r}"

        deadline = time.monotonic() + 15
        jobs = None
        while time.monotonic() < deadline:
            jobs = list(
                r.table("scheduler_jobs")
                .filter(lambda job: job["id"].match("^" + later))["id"]
                .run(conn)
            )
            if not jobs:
                break
            time.sleep(1)
        assert not jobs, f"scheduler jobs of the folded plan are still there: {jobs}"
    finally:
        conn.close()
