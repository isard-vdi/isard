# SPDX-License-Identifier: AGPL-3.0-or-later

"""A booking on a card the requester cannot see takes no capacity from the rest."""

from datetime import datetime, timedelta

import pytest
import pytz
from isardvdi_common.lib.bookings import gpu_multitenancy
from isardvdi_common.lib.bookings.reservables_planner_compute import (
    ReservablesPlannerCompute,
)

RES = "NVIDIA-H200NVL-passthrough"
T0 = datetime(2026, 12, 18, 10, 0, tzinfo=pytz.UTC)
USER_B = {"role_id": "user", "category_id": "catB", "user_id": "u"}


def _h(hours):
    return T0 + timedelta(hours=hours)


def _plan(card):
    return {
        "id": "plan-" + card,
        "item_type": "gpus",
        "item_id": card,
        "subitem_id": RES,
        "units": 1,
        "start": _h(0),
        "end": _h(4),
    }


def _booking(card, start=1, end=2):
    return {
        "id": "booking-" + card,
        "start": _h(start),
        "end": _h(end),
        "units": 1,
        "plans": [{"plan_id": "plan-" + card, "units_booked": 1, "priority": 10}],
    }


@pytest.fixture
def provision(monkeypatch):
    def run(payload, cards, visible, bookings):
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "get_subitems_planning",
            classmethod(lambda cls, subitems, *a, **k: [_plan(c) for c in cards]),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "get_nonoverridable_bookings",
            classmethod(lambda cls, *a, **k: [dict(b) for b in bookings]),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "get_overridable_bookings",
            classmethod(lambda cls, *a, **k: []),
        )
        monkeypatch.setattr(
            gpu_multitenancy, "visible_gpu_card_ids", lambda payload: visible
        )
        out = ReservablesPlannerCompute.booking_provisioning(
            payload, None, None, {"vgpus": [RES]}, 1, {"priority": {RES: 10}}
        )
        return {(w["start"], w["end"]): w["event_type"] for w in out}

    return run


def test_booking_on_a_hidden_card_leaves_the_shared_card_free(provision):
    windows = provision(USER_B, ["cardA", "cardG"], {"cardG"}, [_booking("cardA")])
    assert windows == {(_h(0), _h(4)): "available"}


def test_booking_on_the_shared_card_still_takes_it(provision):
    windows = provision(USER_B, ["cardA", "cardG"], {"cardG"}, [_booking("cardG")])
    assert windows[(_h(1), _h(2))] == "unavailable"


def test_admin_counts_every_booking(provision):
    admin = {"role_id": "admin", "category_id": "default"}
    windows = provision(admin, ["cardA"], set(), [_booking("cardA")])
    assert windows[(_h(1), _h(2))] == "unavailable"


def test_a_booking_split_over_a_hidden_plan_keeps_only_its_visible_units():
    booking = {
        "id": "b",
        "units": 3,
        "plans": [
            {"plan_id": "plan-A", "units_booked": 2},
            {"plan_id": "plan-G", "units_booked": 1},
        ],
    }
    keep = gpu_multitenancy.bookings_on_visible_plans
    assert [b["units"] for b in keep([booking], {"plan-A"})] == [1]
    assert keep([booking], {"plan-A", "plan-G"}) == []
    assert keep([booking], set()) == [booking]
