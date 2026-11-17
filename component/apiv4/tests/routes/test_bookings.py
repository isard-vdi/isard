#
#   Copyright © 2025 IsardVDI
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Route tests for :mod:`api.routes.bookings.bookings`.

Covers the user-facing booking handlers that replace the v3 shims
``/booking/event``, ``/booking/event/{id}``,
``/booking/max_booking_date/{desktop_id}``,
``/booking/reservables_available``, ``/bookings/user``. Every test
monkeypatches the corresponding ``BookingsService`` method and relies
on the default ``MockJWT()`` for ``has_token`` so no DB fixtures are
required.
"""

import pytest
from tests.routes.helpers import MockJWT


def test_get_user_bookings_empty(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_get_user_bookings(start_date, end_date, payload):
        captured["user_id"] = payload["user_id"]
        captured["has_start"] = start_date is not None
        captured["has_end"] = end_date is not None
        return []

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_user_bookings",
        staticmethod(fake_get_user_bookings),
    )

    response = test_client(url="/items/bookings", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == []
    assert captured["user_id"] == jwt.payload["user_id"]
    assert captured["has_start"] is True
    assert captured["has_end"] is True


def test_create_booking_event(monkeypatch, test_client):
    jwt = MockJWT()
    stub = {
        "id": "booking-new",
        "item_id": "desktop-1",
        "item_type": "desktop",
        "units": 1,
        "reservables": {"vgpus": ["NVIDIA-2Q"]},
        "start": "2026-05-01T10:00:00+00:00",
        "end": "2026-05-01T11:00:00+00:00",
        "title": "Lab session",
        "user_id": jwt.payload["user_id"],
        "editable": True,
    }
    captured = {}

    def fake_create(payload, new_event):
        captured["user_id"] = payload["user_id"]
        captured["item_id"] = new_event.item_id
        return stub

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.create_booking_event",
        staticmethod(fake_create),
    )

    response = test_client(
        url="/item/booking/event",
        method="POST",
        body={
            "item_id": "desktop-1",
            "item_type": "desktop",
            "start": "2026-05-01T10:00:00Z",
            "end": "2026-05-01T11:00:00Z",
            "title": "Lab session",
        },
        jwt=jwt,
    )

    assert response.status_code == 201
    assert response.json()["id"] == "booking-new"
    assert captured == {
        "user_id": jwt.payload["user_id"],
        "item_id": "desktop-1",
    }


def test_delete_booking_event(monkeypatch, test_client):
    """DELETE /item/booking/event/{id} now wires to the real
    ``BookingsService.delete_booking_event`` and gates on
    ``Helpers.owns_booking_id``. Replaces the previous mock-only
    regression test that asserted the no-op contract.
    """
    jwt = MockJWT()
    captured = {}

    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Helpers.owns_booking_id",
        staticmethod(lambda payload, booking_id: booking_id),
    )

    def fake_delete(booking_id):
        captured["booking_id"] = booking_id

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.delete_booking_event",
        staticmethod(fake_delete),
    )

    response = test_client(
        url="/item/booking/event/booking-1",
        method="DELETE",
        jwt=jwt,
    )
    assert response.status_code == 200
    assert captured == {"booking_id": "booking-1"}


def test_update_booking_event(monkeypatch, test_client):
    """PUT /item/booking/event/{id}/edit wires to
    ``CommonBookings.update`` via ``BookingsService.update_booking_event``
    and gates on ``Helpers.owns_booking_id``. Replaces the previous
    open_router mock that did nothing."""
    jwt = MockJWT()
    captured = {}

    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Helpers.owns_booking_id",
        staticmethod(lambda payload, booking_id: booking_id),
    )

    def fake_update(payload, booking_id, title, start, end):
        captured["booking_id"] = booking_id
        captured["title"] = title
        captured["start"] = start
        captured["end"] = end
        captured["user_id"] = payload["user_id"]

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.update_booking_event",
        staticmethod(fake_update),
    )

    response = test_client(
        url="/item/booking/event/booking-1/edit",
        method="PUT",
        body={
            "title": "Updated title",
            "start": "2026-01-01T10:00:00+00:00",
            "end": "2026-01-01T11:00:00+00:00",
        },
        jwt=jwt,
    )
    assert response.status_code == 200
    assert captured["booking_id"] == "booking-1"
    assert captured["title"] == "Updated title"
    assert captured["user_id"] == jwt.payload["user_id"]


def test_get_booking_priority_desktop(monkeypatch, test_client):
    """GET /items/bookings/get-priority-desktop/{item_id} now uses
    real ``CommonBookings.get_user_priority`` filtering by ownership
    and merges in the desktop ``name``. Replaces the previous
    hard-coded mock on ``open_router``."""
    jwt = MockJWT()

    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Helpers.owns_domain_id",
        staticmethod(lambda payload, domain_id: domain_id),
    )

    def fake_get_priority(payload, item_type, item_id):
        return {
            "priority": {"NVIDIA-A16-1Q": 5},
            "forbid_time": 60,
            "max_time": 1440,
            "max_items": 3,
            "name": "test-desktop",
        }

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_user_priority",
        staticmethod(fake_get_priority),
    )

    response = test_client(
        url="/items/bookings/get-priority-desktop/desktop-1",
        jwt=jwt,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "test-desktop"
    assert body["priority"] == {"NVIDIA-A16-1Q": 5}
    assert body["forbid_time"] == 60


def test_get_item_availability_returns_full_list(monkeypatch, test_client):
    """GET /item/booking/availability/{item_type}/{item_id} returns the
    *whole* list of availability windows.

    The service returns a list of ``{start, end, event_type, units}``
    windows. The route previously declared ``response_model=Availability
    Response`` (a single window) and collapsed the result — so even once
    the ``strptime(None)`` 500 was fixed, a two-window planning would be
    silently truncated to an empty object. This pins the list contract:
    every window the service produced must reach the caller.
    """
    jwt = MockJWT()
    captured = {}

    def fake_availability(payload, item_type, item_id):
        captured["item_type"] = item_type
        captured["item_id"] = item_id
        return [
            {
                "start": "2026-01-01T09:00+0000",
                "end": "2026-01-01T12:00+0000",
                "event_type": "available",
                "units": 2,
            },
            {
                "start": "2026-01-02T09:00+0000",
                "end": "2026-01-02T12:00+0000",
                "event_type": "overridable",
                "units": "Enough",
            },
        ]

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_item_availability",
        staticmethod(fake_availability),
    )

    response = test_client(url="/item/booking/availability/desktop/desktop-1", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, list)
    assert len(body) == 2
    assert body[0]["event_type"] == "available"
    assert body[0]["units"] == 2
    assert body[1]["event_type"] == "overridable"
    assert body[1]["units"] == "Enough"
    assert captured == {"item_type": "desktop", "item_id": "desktop-1"}


def test_get_max_booking_date(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_max_date(payload, desktop_id):
        captured["desktop_id"] = desktop_id
        return "2026-12-31T23:59:59+00:00"

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_max_booking_date",
        staticmethod(fake_max_date),
    )

    response = test_client(url="/item/booking/max-booking-date/desktop-1", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert body["max_booking_date"] == "2026-12-31T23:59:59+00:00"
    assert captured == {"desktop_id": "desktop-1"}


def test_get_reservables_available(monkeypatch, test_client):
    """AvailableReservablesResponse wraps
    ``reservables_available: Optional[list[AvailableReservable]]`` — i.e.
    a flat list of ``{id, name, description, max_booking_date}`` items,
    not a ``{vgpus: [...]}`` dict."""
    jwt = MockJWT()
    stub = [
        {
            "id": "gpu-1",
            "name": "NVIDIA vGPU 2Q",
            "description": "2 GB vGPU",
            "max_booking_date": "2026-12-31T23:59:59+00:00",
        }
    ]
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_available_reservables",
        staticmethod(lambda payload: stub),
    )

    response = test_client(url="/item/booking/reservables-available", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert body["reservables_available"][0]["id"] == "gpu-1"
    assert body["reservables_available"][0]["name"] == "NVIDIA vGPU 2Q"


# ─── Admin planning & booking plans (T1/admin/* shim replacements) ──────


def test_delete_planning(monkeypatch, test_client):
    """DELETE /item/planning/{id} — replaces
    /admin/reservables_planner/{plan_id} shim."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.planning.PlanningService.delete_planning",
        staticmethod(lambda payload, plan_id: calls.append(plan_id)),
    )

    response = test_client(
        url="/item/planning/plan-1",
        method="DELETE",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json()["message_code"] == "item.deleted"
    assert calls == ["plan-1"]


def test_empty_booking_plan(monkeypatch, test_client):
    """DELETE /item/booking/empty/{plan_id} — replaces
    /admin/booking/empty/{plan_id} shim."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.empty_planning",
        staticmethod(lambda plan_id: calls.append(plan_id)),
    )

    response = test_client(
        url="/item/booking/empty/plan-1",
        method="DELETE",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert calls == ["plan-1"]


def test_get_booking_plans(monkeypatch, test_client):
    """GET /item/booking/{id}/plans — replaces
    /admin/booking/{booking_id}/plans shim. The route validates each
    plan through ``BookingPlanResponse`` which requires
    (id, item_type, item_id, subitem_id, units, start, end, user_id,
    event_type, item)."""
    jwt = MockJWT()
    stub = [
        {
            "id": "plan-1",
            "item_type": "desktop",
            "item_id": "desktop-1",
            "subitem_id": "sub-1",
            "units": 1,
            "start": "2026-05-01T10:00:00+00:00",
            "end": "2026-05-01T11:00:00+00:00",
            "user_id": "user-1",
            "event_type": "booking",
            "item": "Lab A",
        }
    ]
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_booking_plans",
        staticmethod(lambda booking_id: stub),
    )

    response = test_client(url="/item/booking/booking-1/plans", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert body[0]["id"] == "plan-1"
    assert body[0]["item_type"] == "desktop"


# ─── Admin reservables (T1/admin/reservables* shims) ───────────────────


def _stub_reservable_item(item_id: str = "gpu-1") -> dict:
    return {
        "id": item_id,
        "name": f"GPU {item_id}",
        "description": "Test GPU",
        "brand": "NVIDIA",
        "model": "A40",
        "memory": "48GB",
        "architecture": "Ampere",
        "active_profile": None,
        "changing_to_profile": None,
        "physical_device": "0000:01:00.0",
        "profiles_enabled": ["NVIDIA-2Q"],
        "plans": {"current": 0, "active": False, "profile": None},
    }


def test_list_reservables(monkeypatch, test_client):
    """GET /items/reservables — replaces /admin/reservables and
    /admin/reservables/gpus v3 shims (list of types)."""
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.get_reservables",
        staticmethod(lambda: ["gpus", "usbs"]),
    )

    response = test_client(url="/items/reservables", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == {"reservables": ["gpus", "usbs"]}


def test_get_reservable_items(monkeypatch, test_client):
    """GET /items/reservables/{type} — replaces v3
    /admin/reservables/{reservable_type} shim."""
    jwt = MockJWT()
    stub = [_stub_reservable_item("gpu-1"), _stub_reservable_item("gpu-2")]
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.get_reservable_detail",
        staticmethod(lambda reservable_type, payload=None: stub),
    )

    response = test_client(url="/items/reservables/gpus", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 2
    assert body["items"][0]["id"] == "gpu-1"


def test_reservable_items_carry_the_nvlink_group(monkeypatch, test_client):
    from isardvdi_common.lib.bookings.reservables import Reservables

    card = {
        **_stub_reservable_item("auto-hyp-pci_0000_03_00_0"),
        "nvlink_group": ["hyp-pci_0000_03_00_0", "hyp-pci_0000_04_00_0"],
        "nvlink_peers": [{"id": "auto-hyp-pci_0000_04_00_0", "name": "GPU 04"}],
    }
    del card["plans"]
    monkeypatch.setattr(Reservables, "list_items", lambda self, t: [card])
    monkeypatch.setattr(
        "api.services.reservables.ReservableService._get_item_plans",
        staticmethod(lambda r, t, i: {"current": 0, "active": False}),
    )

    response = test_client(url="/items/reservables/gpus", jwt=MockJWT())

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["nvlink_group"] == card["nvlink_group"]
    assert item["nvlink_peers"] == card["nvlink_peers"]
    assert item["nvlink_switch"] is False


def test_list_reservable_profiles(monkeypatch, test_client):
    """GET /items/reservables/profiles/{type} — this route is
    registered BEFORE /items/reservables/{reservable_type}; if the
    order is ever reversed FastAPI will resolve ``profiles`` as the
    path parameter and this test will fail with a not_found body from
    the generic ``get_reservable_items`` handler. That makes this a
    regression test for both the route wiring and the route-order
    invariant."""
    jwt = MockJWT()

    def fake_list_profiles(reservable_type):
        return [
            {
                "id": "NVIDIA-A16",
                "brand": "NVIDIA",
                "model": "A16",
                "description": "NVIDIA A16",
                "memory": "16 GB",
                "architecture": "",
                "profiles": [
                    {"id": "NVIDIA-A16-1Q", "name": "NVIDIA A16 1Q"},
                    {"id": "NVIDIA-A16-2Q", "name": "NVIDIA A16 2Q"},
                ],
            },
        ]

    monkeypatch.setattr(
        "api.services.reservables.ReservableService.list_profiles",
        staticmethod(fake_list_profiles),
    )

    response = test_client(url="/items/reservables/profiles/gpus", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, list)
    assert body[0]["id"] == "NVIDIA-A16"
    assert body[0]["profiles"][0]["id"] == "NVIDIA-A16-1Q"
    assert body[0]["profiles"][1]["id"] == "NVIDIA-A16-2Q"


def test_add_reservable_item(monkeypatch, test_client):
    """POST /item/reservable/{type} — replaces v3
    /admin/reservables/{reservable_type} POST shim."""
    jwt = MockJWT()
    captured = {}

    def fake_add(reservable_type, data):
        captured["type"] = reservable_type
        captured["name"] = data["name"]
        return {"id": "gpu-new"}

    monkeypatch.setattr(
        "api.services.reservables.ReservableService.add_item",
        staticmethod(fake_add),
    )

    response = test_client(
        url="/item/reservable/gpus",
        method="POST",
        body={"name": "A40", "bookable": "yes", "description": "Test"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "gpu-new"}
    assert captured == {"type": "gpus", "name": "A40"}


def test_delete_reservable_item(monkeypatch, test_client):
    """DELETE /item/reservable/{type}/{id} — replaces v3
    /admin/reservables/delete/{reservable_type}/{reservable_id} shim.
    Also pins the ``notify_user`` query-param forwarding (v4 parity)."""
    jwt = MockJWT()
    calls = []

    def fake_delete(reservable_type, item_id, notify_user=False):
        calls.append((reservable_type, item_id, notify_user))

    monkeypatch.setattr(
        "api.services.reservables.ReservableService.delete_item",
        staticmethod(fake_delete),
    )

    response = test_client(
        url="/item/reservable/gpus/gpu-1",
        method="DELETE",
        jwt=jwt,
    )
    assert response.status_code == 200
    assert calls == [("gpus", "gpu-1", False)]

    # Now exercise notify_user=true
    calls.clear()
    response = test_client(
        url="/item/reservable/gpus/gpu-2?notify_user=true",
        method="DELETE",
        jwt=jwt,
    )
    assert response.status_code == 200
    assert calls == [("gpus", "gpu-2", True)]


def test_check_last_subitem(monkeypatch, test_client):
    """GET /item/reservable/check-last/{type}/{subitem}/{item} —
    replaces /admin/reservables/check/last/{reservable_type}/{subitem}/{item}
    shim."""
    jwt = MockJWT()
    stub = {
        "last": [False],
        "desktops": [],
        "plans": [],
        "bookings": [],
        "deployments": [],
    }
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.check_last_subitem",
        staticmethod(lambda reservable_type, subitem_id, item_id: stub),
    )

    response = test_client(
        url="/item/reservable/check-last/gpus/NVIDIA-2Q/gpu-1",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == stub


def test_enable_reservable_subitem(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_enable(
        reservable_type, item_id, subitem_id, enabled, notify_user=False, **kwargs
    ):
        captured["type"] = reservable_type
        captured["item_id"] = item_id
        captured["subitem_id"] = subitem_id
        captured["enabled"] = enabled
        captured["notify_user"] = notify_user
        return {"enabled": enabled}

    monkeypatch.setattr(
        "api.services.reservables.ReservableService.enable_subitem",
        staticmethod(fake_enable),
    )

    response = test_client(
        url="/item/reservable/enable/gpus/gpu-1/NVIDIA-2Q",
        method="PUT",
        body={"enabled": True},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert captured == {
        "type": "gpus",
        "item_id": "gpu-1",
        "subitem_id": "NVIDIA-2Q",
        "enabled": True,
        "notify_user": False,
    }


def test_enable_a_group_reservable_passes_the_group_size(monkeypatch, test_client):
    captured = {}
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.enable_subitem",
        staticmethod(lambda *a, **k: captured.update(k)),
    )
    url = "/item/reservable/enable/gpus/gpu-1/NVIDIA-H200NVL-passthrough~nvl2"

    response = test_client(
        url=url, method="PUT", body={"enabled": True, "group_size": 2}, jwt=MockJWT()
    )
    assert response.status_code == 200
    assert captured["group_size"] == 2

    response = test_client(
        url=url, method="PUT", body={"enabled": True, "group_size": 1}, jwt=MockJWT()
    )
    assert response.status_code in (400, 422)


def test_delete_planner_plan(monkeypatch, test_client):
    """DELETE /item/reservables-planner/{id} — replaces v3
    /admin/reservables_planner/{plan_id} shim."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.delete_plan",
        staticmethod(lambda plan_id, payload=None: calls.append(plan_id)),
    )

    response = test_client(
        url="/item/reservables-planner/plan-1",
        method="DELETE",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert calls == ["plan-1"]


def test_get_users_priorities(monkeypatch, test_client):
    """POST /items/bookings/priorities is on ``admin_router`` and expects
    a body matching ``GetUsersPrioritiesRequest`` (``rule_id``). The
    service receives the rule_id only (no payload kwarg in the route)."""
    jwt = MockJWT()  # default admin role satisfies admin_router
    stub = [
        {
            "id": "user-1",
            "user_id": "user-1",
            "item_type": "desktop",
            "priority": {"default": 0},
        }
    ]
    calls = []

    def fake_get(rule_id):
        calls.append(rule_id)
        return stub

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_users_priorities",
        staticmethod(fake_get),
    )

    response = test_client(
        url="/items/bookings/priorities",
        method="POST",
        body={"rule_id": "default"},
        jwt=jwt,
    )

    # ``response_model=list[BookingPriorityUser]`` declares id/username/
    # name; extra fields like ``user_id`` round-trip via extra="allow"
    # but their order on the wire isn't pinned. Assert on the declared
    # ``id`` field only — that's what the schema documents.
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == "user-1"
    assert calls == ["default"]


# ── Ownership of the booked item ──────────────────────────────────────
#
# Every route below runs the REAL ``Helpers.owns_*`` against the mock DB:
# nothing is monkeypatched away, so a missing guard shows up as a 2xx.
# Each forbidden case is paired with the owner's own request on the same
# route and the same fixture, so a 403 can never come from broken
# plumbing.

_OWNER = "local-cursia-alice-alice"
_OWNER_CATEGORY = "curs_ia_1"


def _owner_jwt():
    return MockJWT(
        user_id=_OWNER,
        role_id="user",
        category_id=_OWNER_CATEGORY,
        group_id="curs_ia_1-default",
        name="Alice",
    )


def _stranger_jwt():
    return MockJWT(
        user_id="local-default-bob-bob",
        role_id="user",
        category_id="default",
        group_id="default-default",
        name="Bob",
    )


def _foreign_items_db():
    return {
        # ``has_token`` reads the caller's category for the maintenance
        # gate, so both categories must exist or every request 500s
        # before any ownership check runs.
        "categories": [
            {"id": "default", "maintenance": False},
            {"id": _OWNER_CATEGORY, "maintenance": False},
        ],
        "users": [
            {
                "id": _OWNER,
                "category": _OWNER_CATEGORY,
                "role": "user",
                "group": "curs_ia_1-default",
                "username": "alice",
                "name": "Alice",
                "active": True,
                "provider": "local",
                "uid": "alice",
                "secondary_groups": [],
            }
        ],
        "domains": [
            {
                "id": "desktop-foreign",
                "user": _OWNER,
                "category": _OWNER_CATEGORY,
                "kind": "desktop",
                "tag": None,
                "status": "Stopped",
                "name": "alice-desktop",
            }
        ],
        "deployments": [
            {
                "id": "deployment-foreign",
                "user": _OWNER,
                "co_owners": [],
                "tag_visible": True,
                "name": "alice-deployment",
            }
        ],
        "bookings": [
            {
                "id": "booking-foreign",
                "user_id": _OWNER,
                "item_id": "desktop-foreign",
                "item_type": "desktop",
                "title": "alice lab",
            }
        ],
    }


def _service_must_not_run(*args, **kwargs):
    raise AssertionError("the ownership guard let the request through")


def _create_body(item_id="desktop-foreign", item_type="desktop"):
    return {
        "item_id": item_id,
        "item_type": item_type,
        "start": "2026-09-01T10:00:00Z",
        "end": "2026-09-01T11:00:00Z",
        "title": "stolen slot",
    }


@pytest.mark.clear_cache
def test_create_booking_event_on_foreign_desktop_is_forbidden(monkeypatch, test_client):
    """POST /item/booking/event booking someone else's desktop.

    Reproduces the reported hole: a Default-category user got 201 on a
    curs_ia_1 desktop because the route carried no ownership guard.
    """
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.create_booking_event",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/event",
        method="POST",
        body=_create_body(),
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_create_booking_event_on_foreign_deployment_is_forbidden(
    monkeypatch, test_client
):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.create_booking_event",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/event",
        method="POST",
        body=_create_body(item_id="deployment-foreign", item_type="deployment"),
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_create_booking_event_by_the_owner_still_works(monkeypatch, test_client):
    """The guard must not cost the owner their own booking, and the
    request body must still arrive un-embedded at the handler."""
    captured = {}

    def fake_create(payload, new_event):
        captured["user_id"] = payload["user_id"]
        captured["item_id"] = new_event.item_id
        captured["title"] = new_event.title
        return {
            "id": "booking-new",
            "item_id": new_event.item_id,
            "item_type": new_event.item_type,
            "units": 1,
            "reservables": {"vgpus": ["NVIDIA-2Q"]},
            "start": "2026-09-01T10:00:00+00:00",
            "end": "2026-09-01T11:00:00+00:00",
            "title": new_event.title,
            "user_id": payload["user_id"],
            "editable": True,
        }

    monkeypatch.setattr(
        "api.services.bookings.BookingsService.create_booking_event",
        staticmethod(fake_create),
    )

    response = test_client(
        url="/item/booking/event",
        method="POST",
        body=_create_body(),
        jwt=_owner_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 201
    assert captured == {
        "user_id": _OWNER,
        "item_id": "desktop-foreign",
        "title": "stolen slot",
    }


@pytest.mark.clear_cache
def test_update_foreign_booking_event_is_forbidden(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.update_booking_event",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/event/booking-foreign/edit",
        method="PUT",
        body={
            "title": "stolen slot",
            "start": "2026-09-01T10:00:00+00:00",
            "end": "2026-09-01T11:00:00+00:00",
        },
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_delete_foreign_booking_event_is_forbidden(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.delete_booking_event",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/event/booking-foreign",
        method="DELETE",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_max_booking_date_of_foreign_desktop_is_forbidden(monkeypatch, test_client):
    """``max-booking-date`` feeds the start-now booking flow, so it
    leaks another category's planner window without this guard."""
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_max_booking_date",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/max-booking-date/desktop-foreign",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_max_booking_date_of_own_desktop_is_allowed(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_max_booking_date",
        staticmethod(lambda payload, desktop_id: "2026-12-31T23:59:59+00:00"),
    )

    response = test_client(
        url="/item/booking/max-booking-date/desktop-foreign",
        jwt=_owner_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 200
    assert response.json()["max_booking_date"] == "2026-12-31T23:59:59+00:00"


@pytest.mark.clear_cache
def test_item_availability_of_foreign_desktop_is_forbidden(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_item_availability",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/availability/desktop/desktop-foreign",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_item_availability_of_foreign_deployment_is_forbidden(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_item_availability",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/availability/deployment/deployment-foreign",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


@pytest.mark.clear_cache
def test_item_availability_of_own_desktop_is_allowed(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_item_availability",
        staticmethod(
            lambda payload, item_type, item_id: [
                {
                    "start": "2026-09-01T09:00+0000",
                    "end": "2026-09-01T12:00+0000",
                    "event_type": "available",
                    "units": 2,
                }
            ]
        ),
    )

    response = test_client(
        url="/item/booking/availability/desktop/desktop-foreign",
        jwt=_owner_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 200
    assert len(response.json()) == 1


@pytest.mark.clear_cache
def test_item_availability_rejects_unknown_item_type(monkeypatch, test_client):
    """The guard dispatches on ``item_type``; an unrecognised value must
    never reach the handler with the check skipped.

    Which 4xx it is depends on whether the Literal (400) or the guard's
    own fail-closed branch (403) rejects first — the invariant is that
    one of them does, so the stub service never runs and turns it 500.
    """
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_item_availability",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/availability/bogus/desktop-foreign",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert 400 <= response.status_code < 500


@pytest.mark.clear_cache
def test_create_booking_event_guard_reads_the_legacy_wire_names(
    monkeypatch, test_client
):
    """Vue 2 posts ``element_id``/``element_type``.

    The guard resolves the same validated model as the handler, so the
    legacy spelling must not be a way past it.
    """
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.create_booking_event",
        staticmethod(_service_must_not_run),
    )

    response = test_client(
        url="/item/booking/event",
        method="POST",
        body={
            "element_id": "desktop-foreign",
            "element_type": "desktop",
            "start": "2026-09-01T10:00:00Z",
            "end": "2026-09-01T11:00:00Z",
            "title": "stolen slot",
        },
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )

    assert response.status_code == 403


def test_reservables_available_keeps_hypervisor_groups_and_numa(
    monkeypatch, test_client
):
    """B11: the service attaches hypervisor_groups / numa_by_group per profile
    (the Vue 2 StartNowModal recovery view groups by server and NUMA with
    them); the AvailableReservable response model must not strip them."""
    jwt = MockJWT()
    stub = [
        {
            "id": "gpu-1",
            "name": "NVIDIA vGPU 2Q",
            "description": "2 GB vGPU",
            "max_booking_date": "2026-12-31T23:59:59+00:00",
            "hypervisor_groups": [1, 2],
            "numa_by_group": {"1": [0, 1]},
        }
    ]
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_available_reservables",
        staticmethod(lambda payload: stub),
    )

    response = test_client(url="/item/booking/reservables-available", jwt=jwt)

    assert response.status_code == 200
    item = response.json()["reservables_available"][0]
    assert item["hypervisor_groups"] == [1, 2]
    assert item["numa_by_group"] == {"1": [0, 1]}


def test_create_plan_returns_the_plan_id(monkeypatch, test_client):
    """B12: add_plan returns the new plan id as a string; the route must hand
    it back as {"id": ...}, not {} (the twin POST /item/planning does)."""
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.add_plan",
        staticmethod(lambda payload, data: "plan-xyz"),
    )

    response = test_client(
        url="/item/reservables-planner",
        method="POST",
        body={
            "item_type": "gpus",
            "item_id": "card-1",
            "subitem_id": "NVIDIA-T4-2Q",
            "start": "2026-05-01T10:00:00Z",
            "end": "2026-05-01T11:00:00Z",
        },
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "plan-xyz"}
