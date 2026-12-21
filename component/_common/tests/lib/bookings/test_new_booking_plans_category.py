# SPDX-License-Identifier: AGPL-3.0-or-later

"""A booking may only land on a GPU card the requester's category can use."""

from datetime import datetime, timedelta

import pytest
import pytz
from isardvdi_common.lib.bookings import gpu_multitenancy
from isardvdi_common.lib.bookings.reservables_planner import ReservablesPlannerProccess
from isardvdi_common.lib.bookings.reservables_planner_compute import (
    ReservablesPlannerCompute,
)

RES = "NVIDIA-H200NVL-passthrough"
NOW = datetime.now(pytz.UTC).replace(microsecond=0)


def _plan(card):
    return {
        "id": "plan-" + card,
        "item_type": "gpus",
        "item_id": card,
        "subitem_id": RES,
        "units": 1,
        "start": NOW - timedelta(hours=1),
        "end": NOW + timedelta(hours=5),
    }


@pytest.fixture
def planner(monkeypatch):
    def setup(cards, visible, owners=None):
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "get_subitems_planning",
            classmethod(lambda cls, subitems, *a, **k: [_plan(c) for c in cards]),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "payload_priority",
            classmethod(lambda cls, payload, res: {"priority": {RES: 10}}),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "count_non_overridable_bookings",
            classmethod(lambda cls, *a, **k: 0),
        )
        monkeypatch.setattr(
            gpu_multitenancy, "visible_gpu_card_ids", lambda payload: visible
        )
        monkeypatch.setattr(
            gpu_multitenancy, "gpu_card_owners", lambda: owners or {}, raising=False
        )

    return setup


def _book(payload):
    booking = {
        "reservables": {"vgpus": [RES]},
        "units": 1,
        "start": NOW + timedelta(minutes=5),
        "end": NOW + timedelta(hours=1),
    }
    plans = ReservablesPlannerProccess.new_booking_plans(payload, booking)
    return [p["item_id"] for v in plans.values() for p in v]


USER_B = {"role_id": "user", "category_id": "catB", "user_id": "u"}


def test_card_of_another_category_is_not_bookable(planner):
    planner(["cardA"], visible={"cardG"})
    assert _book(USER_B) == []


def test_booking_skips_other_category_card_for_a_visible_one(planner):
    planner(["cardA", "cardG"], visible={"cardG"})
    assert _book(USER_B) == ["cardG"]


def test_admin_books_any_card(planner):
    planner(["cardA"], visible=set())
    assert _book({"role_id": "admin", "category_id": "default"}) == ["cardA"]


def test_owner_category_books_its_own_card_before_the_shared_one(planner):
    planner(["cardG", "cardA"], visible={"cardG", "cardA"}, owners={"cardA": "catA"})
    assert _book({"role_id": "user", "category_id": "catA", "user_id": "u"}) == [
        "cardA"
    ]


def test_category_without_a_card_still_books_the_shared_one(planner):
    planner(["cardG", "cardA"], visible={"cardG"}, owners={"cardA": "catA"})
    assert _book(USER_B) == ["cardG"]


def test_a_group_plan_is_the_category_own_only_when_every_card_is(planner, monkeypatch):
    planner(
        [],
        visible={"g1", "a1", "a2", "a3"},
        owners={c: "catA" for c in "a1 a2 a3".split()},
    )
    plans = [
        dict(_plan("a3"), id="plan-mixed", item_ids=["a3", "g1"]),
        dict(_plan("a1"), id="plan-own", item_ids=["a1", "a2"]),
    ]
    monkeypatch.setattr(
        ReservablesPlannerCompute,
        "get_subitems_planning",
        classmethod(lambda cls, subitems, *a, **k: [dict(p) for p in plans]),
    )
    assert _book({"role_id": "user", "category_id": "catA", "user_id": "u"}) == ["a1"]
