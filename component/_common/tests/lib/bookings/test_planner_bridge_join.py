# SPDX-License-Identifier: AGPL-3.0-or-later

"""A plan that touches a same-profile plan on each side leaves one plan, not two."""

import contextlib
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest


def _dt(h):
    return datetime(2027, 1, 1, h, 0, 0, tzinfo=timezone.utc)


SUB = "NVIDIA-H200NVL-passthrough~a"
EARLIER = {
    "id": "p-early",
    "item_type": "gpus",
    "item_id": "card",
    "subitem_id": SUB,
    "start": _dt(16),
    "end": _dt(17) - timedelta(seconds=1),
}
LATER = {
    "id": "p-late",
    "item_type": "gpus",
    "item_id": "card",
    "subitem_id": SUB,
    "start": _dt(18),
    "end": _dt(19) - timedelta(seconds=1),
}


@pytest.fixture
def planner(monkeypatch):
    from isardvdi_common.lib.bookings import reservables_planner as mod

    Cls = mod.ReservablesPlannerProccess
    monkeypatch.setattr(
        Cls, "_rdb_context", classmethod(lambda cls: contextlib.nullcontext())
    )
    monkeypatch.setattr(
        type(Cls), "_rdb_connection", property(lambda self: MagicMock())
    )
    tables = {}
    monkeypatch.setattr(
        mod.r,
        "table",
        MagicMock(side_effect=lambda n: tables.setdefault(n, MagicMock(name=n))),
    )
    monkeypatch.setattr(mod, "resource_lock", lambda *keys: contextlib.nullcontext())
    reservables = MagicMock()
    reservables.get_subitem_units.return_value = 1
    reservables.get_subitem_group_size.return_value = None
    reservables.planning_item_can_overlap.return_value = False
    reservables.planning_subitem_can_overlap.return_value = True
    reservables.planning_subitem_join_before.return_value = True
    reservables.planning_subitem_join_after.return_value = True
    reservables.planning_schedule_subitem.return_value = True
    monkeypatch.setattr(Cls, "reservables", reservables)
    for name in ("check_plan_item_id_overlapped", "_assert_subitem_enabled"):
        if hasattr(Cls, name):
            monkeypatch.setattr(Cls, name, classmethod(lambda cls, *a, **k: None))
    compute = mod.ReservablesPlannerCompute
    monkeypatch.setattr(
        compute,
        "join_existing_plan_after_new_plan_start",
        classmethod(lambda cls, p: dict(LATER)),
    )
    monkeypatch.setattr(
        compute,
        "join_existing_plan_before_new_plan_end",
        classmethod(lambda cls, p: dict(EARLIER)),
    )
    sched = MagicMock()
    for m in ("remove_scheduler_startswith_id", "bookings_schedule_subitem"):
        monkeypatch.setattr(mod.SchedulerHelper, m, getattr(sched, m))
    insert = MagicMock(return_value=True)
    monkeypatch.setattr(mod.ResourcePlanner, "insert_plan", insert)
    return Cls, tables, sched, insert


def _add(Cls):
    return Cls.add_plan(
        {"user_id": "admin"},
        {
            "item_type": "gpus",
            "item_id": "card",
            "subitem_id": SUB,
            "start": _dt(17),
            "end": _dt(18),
        },
    )


def test_bridging_plan_merges_both_neighbours_into_one(planner):
    Cls, tables, sched, insert = planner
    assert _add(Cls) == "p-early"
    insert.assert_not_called()
    rp = tables["resource_planner"]
    rp.get.assert_any_call("p-late")
    rp.get.return_value.delete.assert_called_once()
    ends = [c.args[0].get("end") for c in rp.get.return_value.update.call_args_list]
    assert LATER["end"] in ends
    sched.remove_scheduler_startswith_id.assert_any_call("p-late")


def test_bridging_plan_moves_the_later_plans_bookings(planner):
    Cls, tables, sched, insert = planner
    _add(Cls)
    tables["bookings"].filter.return_value.update.assert_called_once()
