# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moving a booking over its own old window does not count the booking itself."""

from contextlib import nullcontext

import pytest
from isardvdi_common.lib.bookings import reservables_planner as pmod
from isardvdi_common.lib.bookings import reservables_planner_compute as cmod
from rethinkdb import ast

from .test_planner_touching_bookings import PLAN, SUBITEM, _booking, _run, _t

OWN = "own"
# The booking being edited holds 10:00-11:00.
OWN_START, OWN_END = _t(10, 0), _t(11, 0)

MOVES = {
    "extend": (_t(10, 0), _t(11, 30)),
    "advance": (_t(9, 30), _t(11, 0)),
    "shorten": (_t(10, 15), _t(10, 45)),
    "move": (_t(10, 30), _t(11, 30)),
}


@pytest.fixture
def planner(monkeypatch):
    db = []
    compute = cmod.ReservablesPlannerCompute
    monkeypatch.setattr(compute, "_rdb_context", classmethod(lambda cls: nullcontext()))
    monkeypatch.setattr(
        type(compute), "_rdb_connection", property(lambda self: None), raising=False
    )
    monkeypatch.setattr(ast.RqlQuery, "run", lambda self, *a, **k: _run(self, db))

    def _plans(units):
        monkeypatch.setattr(
            compute,
            "get_subitems_planning",
            classmethod(
                lambda cls, subitems: [
                    {
                        "id": PLAN,
                        "item_id": "card-1",
                        "subitem_id": SUBITEM,
                        "units": units,
                        "start": _t(8, 0),
                        "end": _t(13, 0),
                    }
                ]
            ),
        )

    monkeypatch.setattr(
        compute,
        "payload_priority",
        classmethod(lambda cls, payload, reservables: {"priority": {SUBITEM: 50}}),
    )
    return db, _plans


def _moved(units, start, end):
    return {
        "id": OWN,
        "reservables": {"vgpus": [SUBITEM]},
        "units": units,
        "start": start,
        "end": end,
    }


def _units_booked(result):
    return sum(p["units_booked"] for v in result.values() for p in v)


@pytest.mark.parametrize("units", [1, 3])
@pytest.mark.parametrize("move", sorted(MOVES))
def test_a_booking_that_fills_its_plan_can_move_over_its_own_window(
    planner, move, units
):
    db, plans = planner
    plans(units)
    db.append(_booking(OWN, OWN_START, OWN_END, units=units))
    start, end = MOVES[move]

    result = pmod.ReservablesPlannerProccess.new_booking_plans(
        {}, _moved(units, start, end), skip_booking_id=OWN
    )

    assert _units_booked(result) == units


@pytest.mark.parametrize("units", [1, 3])
@pytest.mark.parametrize("move", sorted(MOVES))
def test_another_booking_overlapping_the_new_window_still_blocks(planner, move, units):
    db, plans = planner
    plans(units)
    db.append(_booking(OWN, OWN_START, OWN_END, units=units))
    start, end = MOVES[move]
    db.append(_booking("other", start, end, units=1))

    result = pmod.ReservablesPlannerProccess.new_booking_plans(
        {}, _moved(units, start, end), skip_booking_id=OWN
    )

    assert result == {}


def test_without_the_skip_the_own_booking_is_counted(planner):
    db, plans = planner
    plans(1)
    db.append(_booking(OWN, OWN_START, OWN_END))
    start, end = MOVES["extend"]

    moved = _moved(1, start, end)

    result = pmod.ReservablesPlannerProccess.new_booking_plans({}, moved)

    assert result == {}
