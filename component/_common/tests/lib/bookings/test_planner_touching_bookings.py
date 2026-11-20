# SPDX-License-Identifier: AGPL-3.0-or-later

"""Bookings that only touch at a boundary do not share capacity."""

from contextlib import nullcontext
from datetime import datetime, timezone

import pytest
from isardvdi_common.lib.bookings import reservables_planner_compute as cmod
from rethinkdb import ast

PLAN = "plan-1"
SUBITEM = "NVIDIA-T4-2Q"


def _t(hh, mm):
    return datetime(2026, 12, 1, hh, mm, tzinfo=timezone.utc)


def _booking(bid, start, end, units=1, priority=50):
    return {
        "id": bid,
        "reservables": {"vgpus": [SUBITEM]},
        "start": start,
        "end": end,
        "units": units,
        "plans": [
            {
                "plan_id": PLAN,
                "subitem_id": SUBITEM,
                "priority": priority,
                "units_booked": units,
            }
        ],
    }


def _eval(term, scope):
    """Tiny ReQL evaluator for the terms the planner filters with."""
    args = [a for a in term._args]
    if isinstance(term, ast.Datum):
        return term.data
    if isinstance(term, ast.ISO8601):
        return datetime.fromisoformat(args[0].data)
    if isinstance(term, ast.MakeArray):
        return [_eval(a, scope) for a in args]
    if isinstance(term, ast.ImplicitVar):
        return scope["__row__"]
    if isinstance(term, ast.Var):
        return scope[args[0].data]
    if isinstance(term, ast.Bracket):
        return _eval(args[0], scope)[_eval(args[1], scope)]
    ops = {
        ast.Eq: lambda a, b: a == b,
        ast.Ne: lambda a, b: a != b,
        ast.Lt: lambda a, b: a < b,
        ast.Le: lambda a, b: a <= b,
        ast.Gt: lambda a, b: a > b,
        ast.Ge: lambda a, b: a >= b,
        ast.And: lambda a, b: a and b,
    }
    if type(term) in ops:
        return ops[type(term)](_eval(args[0], scope), _eval(args[1], scope))
    if isinstance(term, ast.Contains):
        seq = _eval(args[0], scope)
        pred = args[1]
        if isinstance(pred, ast.Func):
            return any(_call(pred, item, scope) for item in seq)
        return _eval(pred, scope) in seq
    raise NotImplementedError(type(term).__name__)


def _call(func, value, scope):
    var_ids = [v.data for v in func._args[0]._args]
    inner = dict(scope, __row__=value)
    inner.update({vid: value for vid in var_ids})
    return _eval(func._args[1], inner)


def _run(term, rows):
    if isinstance(term, ast.Table):
        return list(rows)
    if isinstance(term, ast.Filter):
        pred = term._args[1]
        return [
            row
            for row in _run(term._args[0], rows)
            if (
                _call(pred, row, {})
                if isinstance(pred, ast.Func)
                else _eval(pred, {"__row__": row})
            )
        ]
    raise NotImplementedError(type(term).__name__)


@pytest.fixture
def db(monkeypatch):
    rows = []
    compute = cmod.ReservablesPlannerCompute
    monkeypatch.setattr(compute, "_rdb_context", classmethod(lambda cls: nullcontext()))
    monkeypatch.setattr(
        type(compute), "_rdb_connection", property(lambda self: None), raising=False
    )
    monkeypatch.setattr(ast.RqlQuery, "run", lambda self, *a, **k: _run(self, rows))
    return rows


def test_the_evaluator_counts_a_real_overlap(db):
    db.append(_booking("a", _t(10, 0), _t(10, 30)))
    count = cmod.ReservablesPlannerCompute.count_non_overridable_bookings(
        PLAN, SUBITEM, 50, _t(10, 15), _t(10, 45)
    )
    assert count == 1


def test_the_evaluator_skips_a_disjoint_booking(db):
    db.append(_booking("a", _t(11, 0), _t(11, 30)))
    count = cmod.ReservablesPlannerCompute.count_non_overridable_bookings(
        PLAN, SUBITEM, 50, _t(10, 0), _t(10, 30)
    )
    assert count == 0


def test_two_touching_bookings_are_not_summed(db):
    db.append(_booking("a", _t(10, 0), _t(10, 25)))
    db.append(_booking("b", _t(10, 25), _t(11, 0)))
    count = cmod.ReservablesPlannerCompute.count_non_overridable_bookings(
        PLAN, SUBITEM, 50, _t(10, 0), _t(11, 0)
    )
    assert count == 1


def test_a_booking_ending_where_the_next_starts_is_not_counted(db):
    db.append(_booking("full", _t(10, 30), _t(11, 0)))
    count = cmod.ReservablesPlannerCompute.count_non_overridable_bookings(
        PLAN, SUBITEM, 50, _t(10, 0), _t(10, 30)
    )
    assert count == 0


def test_a_booking_starting_where_the_previous_ends_is_not_counted(db):
    db.append(_booking("own", _t(10, 0), _t(10, 25)))
    count = cmod.ReservablesPlannerCompute.count_non_overridable_bookings(
        PLAN, SUBITEM, 50, _t(9, 30), _t(10, 0)
    )
    assert count == 0


def test_a_desktop_booking_touching_a_full_slot_fits(db):
    db.append(_booking("full", _t(10, 30), _t(11, 0)))
    plan = {
        "id": PLAN,
        "item_id": "card-1",
        "subitem_id": SUBITEM,
        "units": 1,
        "start": _t(9, 0),
        "end": _t(11, 0),
    }
    fits = cmod.ReservablesPlannerCompute.get_same_plans_for_booking(
        [plan], SUBITEM, 50, _t(10, 0), _t(10, 30), units=1
    )
    assert [p["id"] for p in fits] == [PLAN]


def test_a_desktop_booking_overlapping_a_full_slot_does_not_fit(db):
    db.append(_booking("full", _t(10, 30), _t(11, 0)))
    plan = {
        "id": PLAN,
        "item_id": "card-1",
        "subitem_id": SUBITEM,
        "units": 1,
        "start": _t(9, 0),
        "end": _t(11, 0),
    }
    fits = cmod.ReservablesPlannerCompute.get_same_plans_for_booking(
        [plan], SUBITEM, 50, _t(10, 0), _t(10, 35), units=1
    )
    assert fits == []
