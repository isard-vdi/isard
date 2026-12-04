# SPDX-License-Identifier: AGPL-3.0-or-later

"""existing_booking_update_fits with a datetime window, through the real provisioning path."""
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest


class _FakeQuery:
    def __init__(self, rows):
        self.rows = rows
        self.result = []

    def get_all(self, *a, index=None, **k):
        if index and index.startswith("reservables_"):
            self.result = self.rows
        return self

    def run(self, *a, **k):
        return list(self.result)

    def __getattr__(self, name):
        return lambda *a, **k: self


@pytest.fixture
def fits(monkeypatch):
    from isardvdi_common.lib.bookings import reservables_planner as pmod
    from isardvdi_common.lib.bookings import reservables_planner_compute as cmod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    compute = cmod.ReservablesPlannerCompute
    others = []
    plans = []
    # Keep booking_provisioning, get_overridable_bookings and
    # _parse_booking_window_bound REAL; stub only what reads the DB.
    monkeypatch.setattr(compute, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(compute),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(cmod.r, "table", lambda *a, **k: _FakeQuery(others))
    monkeypatch.setattr(pmod.r, "table", lambda *a, **k: _FakeQuery(others))
    monkeypatch.setattr(
        compute,
        "payload_priority",
        classmethod(
            lambda cls, payload, reservables: {
                "priority": {"NVIDIA-T4-2Q": 50},
                "forbid_time": 0,
                "max_time": 720,
                "max_items": 10,
            }
        ),
    )
    monkeypatch.setattr(
        compute, "get_subitems_planning", classmethod(lambda cls, subitems: [])
    )
    monkeypatch.setattr(
        compute,
        "intersect_same_subitem_plan",
        classmethod(
            lambda cls, plan, plan_name, keep_non_overlapped=True: [
                dict(p) for p in plans
            ]
        ),
    )
    proc = pmod.ReservablesPlannerProccess
    monkeypatch.setattr(proc, "others", others, raising=False)
    monkeypatch.setattr(proc, "plans", plans, raising=False)
    return proc


_PAYLOAD = {
    "user_id": "u1",
    "role_id": "user",
    "category_id": "default",
    "group_id": "default-default",
}


def _booking(start, end):
    return {
        "id": "bk-1",
        "item_type": "desktop",
        "item_id": "d-1",
        "reservables": {"vgpus": ["NVIDIA-T4-2Q"]},
        "units": 1,
        "start": start,
        "end": end,
    }


def test_update_fits_accepts_a_datetime_window(fits):
    result = fits.existing_booking_update_fits(
        payload=_PAYLOAD,
        booking=_booking("2026-05-01T11:00+0000", "2026-05-01T12:00+0000"),
        new_start=datetime(2026, 5, 1, 11, 30, tzinfo=timezone.utc),
        new_end=datetime(2026, 5, 1, 12, 30, tzinfo=timezone.utc),
    )
    assert isinstance(result, bool)


def _t(hh, mm):
    return datetime(2026, 12, 1, hh, mm, tzinfo=timezone.utc)


def _one_unit_card(fits):
    fits.plans.append(
        {
            "start": _t(8, 0),
            "end": _t(20, 0),
            "units": 1,
            "ids": ["card-1"],
            "id": "NVIDIA-T4-2Q",
            "event_type": "available",
        }
    )


def _other(start, end):
    return {
        "id": "bk-other",
        "item_id": "d-2",
        "units": 1,
        "start": start,
        "end": end,
        "reservables": {"vgpus": ["NVIDIA-T4-2Q"]},
        "plans": [{"plan_id": "plan-1", "priority": 50, "units_booked": 1}],
    }


def _move(fits, start, end):
    return fits.existing_booking_update_fits(
        payload=_PAYLOAD,
        booking=_booking(_t(9, 0), _t(10, 0)),
        new_start=start,
        new_end=end,
    )


def test_update_ending_where_the_next_booking_starts_fits(fits):
    _one_unit_card(fits)
    fits.others.append(_other(_t(12, 0), _t(13, 0)))
    assert _move(fits, _t(11, 0), _t(12, 0)) is True


def test_update_starting_where_the_previous_booking_ends_fits(fits):
    _one_unit_card(fits)
    fits.others.append(_other(_t(12, 0), _t(13, 0)))
    assert _move(fits, _t(13, 0), _t(14, 0)) is True


def test_update_overlapping_the_next_booking_by_one_minute_does_not_fit(fits):
    _one_unit_card(fits)
    fits.others.append(_other(_t(12, 0), _t(13, 0)))
    assert _move(fits, _t(11, 0), _t(12, 1)) is False


def test_update_overlapping_the_previous_booking_by_one_minute_does_not_fit(fits):
    _one_unit_card(fits)
    fits.others.append(_other(_t(12, 0), _t(13, 0)))
    assert _move(fits, _t(12, 59), _t(14, 0)) is False
