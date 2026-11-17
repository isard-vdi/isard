# SPDX-License-Identifier: AGPL-3.0-or-later

from datetime import datetime, timezone

import pytest

PAIR_ID = "NVIDIA-H200NVL-passthrough~nvl2"


def _t(hour):
    return datetime(2030, 1, 1, hour, tzinfo=timezone.utc)


def _pair_plan(plan_id, cards):
    return {
        "id": plan_id,
        "item_type": "gpus",
        "item_id": cards[0],
        "item_ids": list(cards),
        "subitem_id": PAIR_ID,
        "units": 1,
        "start": _t(10),
        "end": _t(14),
    }


@pytest.fixture
def book(monkeypatch):
    from isardvdi_common.lib.bookings.reservables_planner_compute import (
        ReservablesPlannerCompute as Compute,
    )

    def _run(plans, units, booked=None):
        monkeypatch.setattr(
            Compute,
            "count_non_overridable_bookings",
            classmethod(lambda cls, plan_id, *a: (booked or {}).get(plan_id, 0)),
        )
        return Compute.get_same_plans_for_booking(
            [dict(p) for p in plans], PAIR_ID, 50, _t(11), _t(12), units
        )

    return _run


def test_a_desktop_booking_takes_one_pair_plan_and_one_unit(book):
    plans = [_pair_plan("A", ["c03", "c04"]), _pair_plan("B", ["c63", "c64"])]
    got = book(plans, 1)
    assert len(got) == 1
    assert got[0]["units_booked"] == 1
    assert got[0]["item_ids"] in (["c03", "c04"], ["c63", "c64"])


def test_a_second_desktop_does_not_fit_a_single_booked_pair(book):
    assert book([_pair_plan("A", ["c03", "c04"])], 1, booked={"A": 1}) == []


def test_a_deployment_of_two_takes_two_whole_pairs(book):
    plans = [_pair_plan("A", ["c03", "c04"]), _pair_plan("B", ["c63", "c64"])]
    got = book(plans, 2)
    assert sorted(p["id"] for p in got) == ["A", "B"]
    assert all(p["units_booked"] == 1 for p in got)
