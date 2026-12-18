# SPDX-License-Identifier: AGPL-3.0-or-later

"""Bookings only take capacity away from plans; they never create availability."""

from datetime import datetime, timedelta

import pytz
from isardvdi_common.lib.bookings.reservables_planner_compute import (
    ReservablesPlannerCompute,
)

T0 = datetime(2026, 11, 17, 10, 0, tzinfo=pytz.UTC)


def _h(hours):
    return T0 + timedelta(hours=hours)


def _compute(plans, nonoverridable=(), overridable=()):
    return ReservablesPlannerCompute.compute_overridable_bookings(
        list(overridable), list(nonoverridable), plans, 1
    )


PLAN = {"id": "plan", "start": _h(0), "end": _h(2), "units": 1}


def test_booking_outside_every_plan_adds_no_window():
    out = _compute(
        [PLAN], nonoverridable=[{"id": "b", "start": _h(3), "end": _h(4), "units": 1}]
    )
    assert [(w["start"], w["end"], w["event_type"]) for w in out] == [
        (_h(0), _h(2), "available")
    ]


def test_no_visible_plan_means_no_availability_whatever_the_bookings():
    booking = {"id": "b", "start": _h(0), "end": _h(1), "units": 1}
    assert _compute([], nonoverridable=[booking]) == []
    assert _compute([], overridable=[booking]) == []


def test_booking_inside_a_plan_still_takes_its_units():
    out = _compute(
        [PLAN], nonoverridable=[{"id": "b", "start": _h(0), "end": _h(1), "units": 1}]
    )
    kinds = {(w["start"], w["end"]): w["event_type"] for w in out}
    assert kinds[(_h(0), _h(1))] == "unavailable"
    assert any(e == "available" for e in kinds.values())
