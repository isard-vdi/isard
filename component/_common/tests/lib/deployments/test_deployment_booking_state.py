# SPDX-License-Identifier: AGPL-3.0-or-later

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed
GPU = {"vgpus": ["NVIDIA-A16-2Q"]}
NO_BOOKING = {"next_booking_start": None, "next_booking_end": None, "booking_id": False}


def _desktop(desktop_id, reservables, booking_id=False):
    return {
        "id": desktop_id,
        "tag": "dep-1",
        "booking_id": booking_id,
        "create_dict": {"reservables": reservables},
    }


def _booking(booking_id, hour, units=1):
    return {
        "id": booking_id,
        "start": datetime(2030, 1, 1, hour, tzinfo=timezone.utc),
        "end": datetime(2030, 1, 1, hour + 1, tzinfo=timezone.utc),
        "units": units,
    }


@pytest.fixture
def state(monkeypatch):
    state = {"desktops": [], "deployment_bookings": [], "desktop_bookings": {}}
    bookings = "isardvdi_common.lib.bookings.bookings.BookingsProcessed"
    monkeypatch.setattr(
        mod.Caches,
        "get_cached_deployment_desktops",
        classmethod(lambda cls, deployment_id: state["desktops"]),
    )
    monkeypatch.setattr(
        f"{bookings}.get_cached_deployment_bookings",
        classmethod(lambda cls, deployment_id: state["deployment_bookings"]),
    )
    monkeypatch.setattr(
        f"{bookings}.get_cached_desktop_bookings",
        classmethod(lambda cls, item_id: state["desktop_bookings"].get(item_id, [])),
    )
    return state


@pytest.mark.parametrize(
    "reservables, needs_booking",
    [
        ([], False),
        ([None], False),
        ([{"vgpus": None}], False),
        ([GPU], True),
        ([None, GPU], True),
        ([GPU, None], True),
    ],
)
def test_any_desktop_with_a_reservable_makes_the_deployment_need_booking(
    state, reservables, needs_booking
):
    state["desktops"] = [_desktop(f"d{i}", res) for i, res in enumerate(reservables)]

    assert DP._parse_booking("dep-1") == {"needs_booking": needs_booking, **NO_BOOKING}


def test_a_booking_of_one_desktop_is_not_the_deployment_booking(state):
    state["desktops"] = [_desktop("d0", GPU, booking_id="own"), _desktop("d1", GPU)]
    state["desktop_bookings"] = {"d0": [_booking("own", 8)]}

    assert DP._parse_booking("dep-1") == {"needs_booking": True, **NO_BOOKING}


def test_the_deployment_booking_wins_over_the_booking_of_one_desktop(state):
    state["desktops"] = [
        _desktop("d0", GPU, booking_id="own"),
        _desktop("d1", GPU, booking_id="class"),
    ]
    state["desktop_bookings"] = {"d0": [_booking("own", 8)]}
    state["deployment_bookings"] = [_booking("class", 10)]

    assert DP._parse_booking("dep-1") == {
        "needs_booking": True,
        "next_booking_start": "2030-01-01T10:00+0000",
        "next_booking_end": "2030-01-01T11:00+0000",
        "booking_id": "class",
    }


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def booked_mixed_deployment(state, monkeypatch):
    """Two users, a plain desktop listed before the GPU one, and a booking."""
    recipe = {
        "name": "plain",
        "template": "t-1",
        "tag_desktop_id": "tdi-1",
        "hardware": {"memory": 2097152, "interfaces": ["default"]},
    }
    deployment = {
        "id": "dep-1",
        "name": "dep",
        "tag_visible": True,
        "allowed": {},
        "create_dict": [recipe, {**recipe, "name": "gpu", "reservables": GPU}],
    }
    booking = _booking("class", 10)
    state["desktops"] = [_desktop("d0", None), _desktop("d1", GPU)]
    state["deployment_bookings"] = [booking]

    deployments, bookings = MagicMock(), MagicMock()
    deployments.get.return_value.run.return_value = deployment
    bookings.get_all.return_value.filter.return_value.run.return_value = [booking]
    tables = {"deployments": deployments, "bookings": bookings}
    monkeypatch.setattr(mod.r, "table", lambda name: tables[name])
    monkeypatch.setattr(DP, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(type(DP), "_rdb_connection", property(lambda self: MagicMock()))
    monkeypatch.setattr(
        mod.Caches,
        "get_document",
        classmethod(lambda cls, table, item_id, keys=None: {"id": item_id}),
    )
    monkeypatch.setattr(
        mod.DeploymentUsers,
        "get_selected_users",
        classmethod(lambda cls, *a, **k: ["u-1", "u-2"]),
    )
    return booking


def test_recreating_a_booked_mixed_deployment_goes_on_with_enough_units(
    booked_mixed_deployment,
):
    booked_mixed_deployment["units"] = 2

    _, plan = DP._prepare_recreate({"user_id": "u-1"}, "dep-1")

    assert len(plan) == 2


def test_recreating_a_booked_mixed_deployment_is_refused_without_enough_units(
    booked_mixed_deployment,
):
    booked_mixed_deployment["units"] = 1

    with pytest.raises(Error) as exc:
        DP._prepare_recreate({"user_id": "u-1"}, "dep-1")

    assert (
        exc.value.error["description_code"]
        == "deployment_recreate_booking_not_enough_units"
    )
