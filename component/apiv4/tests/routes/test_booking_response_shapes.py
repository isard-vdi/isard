# SPDX-License-Identifier: AGPL-3.0-or-later

"""Response-shape contracts of the reservable routes."""

from tests.routes.helpers import MockJWT

_FULL_RESERVABLE = {
    "id": "NVIDIA-T4-2Q",
    "name": "GPU NVIDIA T4",
    "description": "",
    "max_booking_date": "2026-12-01T00:00+0000",
    "hypervisor_groups": [0, 1],
    "numa_by_group": {"0": [0]},
}


def test_reservables_available_keeps_group_and_numa(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_available_reservables",
        staticmethod(lambda payload: [dict(_FULL_RESERVABLE)]),
    )
    response = test_client(url="/item/booking/reservables-available", jwt=MockJWT())
    assert response.status_code == 200
    item = response.json()["reservables_available"][0]
    assert "hypervisor_groups" in item
    assert "numa_by_group" in item


_PLAN_BODY = {
    "item_type": "gpus",
    "item_id": "e2e-gpu-planning",
    "subitem_id": "NVIDIA-T4-2Q",
    "start": "2027-01-01T10:00:00+00:00",
    "end": "2027-01-01T11:00:00+00:00",
}


def test_create_reservables_planner_returns_the_id(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.reservables.ReservableService.add_plan",
        staticmethod(lambda payload, plan_data: "plan-123"),
    )
    response = test_client(
        url="/item/reservables-planner", method="POST", body=_PLAN_BODY, jwt=MockJWT()
    )
    assert response.status_code in (200, 201)
    assert response.json().get("id") == "plan-123"
