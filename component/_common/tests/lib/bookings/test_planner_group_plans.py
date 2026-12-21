# SPDX-License-Identifier: AGPL-3.0-or-later

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone

import pytest

from ._fake_rdb import FakeDB, install
from .test_reservables_gpu_group import PAIRS, _catalog, _cid, _dev

PAIR_ID = "NVIDIA-H200NVL-passthrough~nvl2"
SOLO_04 = "NVIDIA-H200NVL-passthrough~hypn0b04"
SOLO_03 = "NVIDIA-H200NVL-passthrough~hypn0b03"
QUAD = ("a0", "a1", "a2", "a3")
ADMIN = {"role_id": "admin", "user_id": "admin", "category_id": "default"}


def _t(hour):
    return datetime(2030, 1, 1, hour, tzinfo=timezone.utc)


def _card(bus, group, enabled):
    return {
        "id": _cid(bus),
        "name": "GPU " + bus,
        "brand": "NVIDIA",
        "model": "H200NVL",
        "category": None,
        "physical_device": _dev(bus),
        "nvlink_group": [_dev(b) for b in group],
        "profiles_enabled": list(enabled),
    }


def _cards():
    cards = {}
    for pair in PAIRS:
        for bus in pair:
            cards[_cid(bus)] = _card(bus, pair, [PAIR_ID])
    cards[_cid("04")]["profiles_enabled"].append(SOLO_04)
    cards[_cid("03")]["profiles_enabled"].append(SOLO_03)
    for bus in QUAD:
        cards[_cid(bus)] = _card(bus, QUAD, [PAIR_ID])
    return cards


@pytest.fixture
def planner(monkeypatch):
    from isardvdi_common.helpers.scheduler import Scheduler
    from isardvdi_common.lib.bookings import reservables as res_mod
    from isardvdi_common.lib.bookings import reservables_planner as mod
    from isardvdi_common.lib.bookings import reservables_planner_compute as comp
    from isardvdi_common.models import planning as plan_mod

    db = FakeDB(
        gpus=_cards(),
        gpu_profiles={"NVIDIA-H200NVL": _catalog(1)},
        reservables_vgpus={
            PAIR_ID: {"id": PAIR_ID, "units": 1, "group_size": 2},
            SOLO_04: {"id": SOLO_04, "units": 1},
            SOLO_03: {"id": SOLO_03, "units": 1},
        },
        resource_planner={},
        bookings={},
    )
    install(monkeypatch, mod, mod.ReservablesPlannerProccess, db)
    for cls in (
        res_mod.ResourceItemsGpus,
        comp.ReservablesPlannerCompute,
        plan_mod.ResourcePlanner,
    ):
        install(monkeypatch, mod, cls, db)
    locks, jobs = [], []

    @contextmanager
    def _lock(*keys, **kw):
        locks.append(sorted(keys))
        yield

    monkeypatch.setattr(mod, "resource_lock", _lock)
    monkeypatch.setattr(
        Scheduler,
        "bookings_schedule_subitem",
        classmethod(lambda cls, *a, **k: jobs.append((a, k))),
    )
    monkeypatch.setattr(
        Scheduler, "remove_scheduler_startswith_id", classmethod(lambda c, i: None)
    )
    db.Cls, db.locks, db.jobs = mod.ReservablesPlannerProccess, locks, jobs
    return db


def _plan(db, card, subitem, start, end, payload=ADMIN, **extra):
    return db.Cls.add_plan(
        payload,
        {
            "item_type": "gpus",
            "item_id": _cid(card),
            "subitem_id": subitem,
            "start": _t(start),
            "end": _t(end),
            **extra,
        },
    )


def _status(exc):
    return getattr(exc.value, "status_code", None)


def test_a_pair_plan_is_one_row_spanning_both_cards(planner):
    plan_id = _plan(planner, "04", PAIR_ID, 10, 12)
    rows = list(planner.rows("resource_planner").values())
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == plan_id
    assert row["item_id"] == _cid("03")
    assert row["item_ids"] == [_cid("03"), _cid("04")]
    assert row["units"] == 1
    assert planner.locks == [
        sorted(f"bookings:planner:gpus:{_cid(b)}" for b in ("03", "04"))
    ]
    assert planner.jobs[0][1] == {"item_ids": [_cid("03"), _cid("04")]}


def test_a_card_plan_on_the_follower_overlapping_a_pair_plan_conflicts(planner):
    _plan(planner, "03", PAIR_ID, 10, 12)
    with pytest.raises(Exception) as exc:
        _plan(planner, "04", SOLO_04, 11, 13)
    assert _status(exc) == 409


def test_a_card_plan_on_the_follower_outside_the_window_fits(planner):
    _plan(planner, "03", PAIR_ID, 10, 12)
    _plan(planner, "04", SOLO_04, 13, 14)
    assert len(planner.rows("resource_planner")) == 2


def test_a_pair_plan_over_a_card_plan_on_either_card_conflicts(planner):
    _plan(planner, "03", SOLO_03, 10, 12)
    with pytest.raises(Exception) as exc:
        _plan(planner, "04", PAIR_ID, 11, 13)
    assert _status(exc) == 409


def test_both_cards_list_the_pair_plan(planner):
    from isardvdi_common.models.planning import ResourcePlanner

    plan_id = _plan(planner, "03", PAIR_ID, 10, 12)
    for bus in ("03", "04"):
        plans = ResourcePlanner.get_plans(_cid(bus), _t(9), _t(13))
        assert [p["id"] for p in plans] == [plan_id]
    assert ResourcePlanner.get_plans(_cid("63"), _t(9), _t(13)) == []


def test_the_follower_finds_the_pair_plan_for_its_profile(planner):
    plan_id = _plan(planner, "03", PAIR_ID, 10, 12)
    found = planner.Cls.list_subitem_plans(
        _cid("04"), PAIR_ID, start="2030-01-01T09:00+0000", end="2030-01-01T13:00+0000"
    )
    assert [p["id"] for p in found] == [plan_id]


def test_disabling_from_the_follower_removes_the_pair_plan(planner):
    _plan(planner, "03", PAIR_ID, 10, 12)
    _plan(planner, "63", PAIR_ID, 10, 12)
    assert planner.Cls.delete_card_subitem_plans(_cid("04"), PAIR_ID) == (1, 0)
    left = list(planner.rows("resource_planner").values())
    assert [p["item_id"] for p in left] == [_cid("63")]


def test_an_adjacent_pair_plan_joins_the_previous_one(planner):
    first = _plan(planner, "03", PAIR_ID, 10, 12)
    assert _plan(planner, "04", PAIR_ID, 12, 14) == first
    assert len(planner.rows("resource_planner")) == 1


def test_a_pair_on_a_four_way_group_needs_the_explicit_cards(planner):
    with pytest.raises(Exception) as exc:
        _plan(planner, "a1", PAIR_ID, 10, 12)
    assert _status(exc) == 400
    _plan(planner, "a1", PAIR_ID, 10, 12, item_ids=[_cid("a1"), _cid("a3")])
    _plan(planner, "a0", PAIR_ID, 10, 12, item_ids=[_cid("a0"), _cid("a2")])
    with pytest.raises(Exception) as exc:
        _plan(planner, "a2", PAIR_ID, 11, 12, item_ids=[_cid("a2"), _cid("a3")])
    assert _status(exc) == 409
    spans = sorted(p["item_ids"] for p in planner.rows("resource_planner").values())
    assert spans == [[_cid("a0"), _cid("a2")], [_cid("a1"), _cid("a3")]]


@pytest.mark.parametrize(
    "card,item_ids",
    [
        ("a1", ["a1"]),
        ("a1", ["a1", "a2", "a3"]),
        ("a1", ["a2", "a3"]),
        ("a1", ["a1", "03"]),
        ("a1", ["a1", "a1"]),
    ],
)
def test_bad_explicit_card_lists_are_refused(planner, card, item_ids):
    with pytest.raises(Exception) as exc:
        _plan(planner, card, PAIR_ID, 10, 12, item_ids=[_cid(b) for b in item_ids])
    assert _status(exc) == 400


def test_card_lists_are_refused_for_a_card_reservable(planner):
    with pytest.raises(Exception) as exc:
        _plan(planner, "04", SOLO_04, 10, 12, item_ids=[_cid("03"), _cid("04")])
    assert _status(exc) == 400


def test_a_manager_needs_every_card_of_the_pair(planner):
    manager = {"role_id": "manager", "user_id": "m", "category_id": "catX"}
    planner.rows("gpus")[_cid("03")]["category"] = "catX"
    with pytest.raises(Exception) as exc:
        _plan(planner, "03", PAIR_ID, 10, 12, payload=manager)
    assert _status(exc) == 403
    planner.rows("gpus")[_cid("04")]["category"] = "catX"
    _plan(planner, "03", PAIR_ID, 10, 12, payload=manager)


def test_the_category_filter_needs_every_card_of_a_plan(monkeypatch):
    from isardvdi_common.lib.bookings import gpu_multitenancy as gm

    monkeypatch.setattr(gm, "visible_gpu_card_ids", lambda payload: {"c3"})
    plans = [
        {"item_type": "gpus", "item_id": "c3", "item_ids": ["c3", "c4"]},
        {"item_type": "gpus", "item_id": "c3"},
    ]
    payload = {"role_id": "user", "category_id": "X"}
    assert gm.filter_gpu_plans_by_category(plans, payload) == [plans[1]]


def test_the_integrity_check_sees_a_card_plan_under_a_pair_plan(planner):
    pair = _plan(planner, "03", PAIR_ID, 10, 12)
    planner.rows("resource_planner")["solo"] = {
        "id": "solo",
        "item_type": "gpus",
        "item_id": _cid("04"),
        "subitem_id": SOLO_04,
        "start": _t(11),
        "end": _t(13),
        "units": 1,
    }
    conflicts = planner.Cls.is_any_plan_item_id_overlapped()
    reported = {
        (c["plan"], c["overlaps"])
        for entry in conflicts.values()
        for c in entry["start"] + entry["end"]
    }
    assert ("solo", pair) in reported or (pair, "solo") in reported


def test_the_current_plan_guard_sees_the_pair_plan_from_the_follower(
    planner, monkeypatch
):
    now = datetime.now(timezone.utc)
    planner.rows("resource_planner")["p"] = {
        "id": "p",
        "item_type": "gpus",
        "item_id": _cid("03"),
        "item_ids": [_cid("03"), _cid("04")],
        "subitem_id": PAIR_ID,
        "start": now - timedelta(hours=1),
        "end": now + timedelta(hours=1),
        "units": 1,
    }
    monkeypatch.setattr(
        planner.Cls,
        "get_plan_bookings",
        classmethod(
            lambda cls, plan_id: [
                {"start": now - timedelta(minutes=5), "end": now + timedelta(minutes=5)}
            ]
        ),
    )
    with pytest.raises(Exception) as exc:
        planner.Cls.check_subitem_current_plan(PAIR_ID, _cid("04"))
    assert _status(exc) == 400


def test_a_booking_that_misses_its_variant_names_the_planned_one(planner):
    _plan(planner, "03", PAIR_ID, 10, 12)
    booking = {
        "reservables": {"vgpus": [SOLO_04]},
        "start": _t(10),
        "end": _t(11),
    }
    hint = planner.Cls.other_variant_plans_hint(booking)
    assert PAIR_ID in hint and SOLO_04 in hint
    booking["reservables"] = {"vgpus": [PAIR_ID]}
    assert planner.Cls.other_variant_plans_hint(booking) == ""


def test_without_a_group_reservable_the_item_ids_index_is_never_read(planner):
    from isardvdi_common.models.planning import ResourcePlanner

    planner.rows("reservables_vgpus").pop(PAIR_ID)
    plans = planner.table("resource_planner")
    plans.missing_indexes.add("item_ids")
    first = _plan(planner, "04", SOLO_04, 10, 12)
    with pytest.raises(Exception) as exc:
        _plan(planner, "04", SOLO_04, 11, 13)
    assert _status(exc) == 409
    second = _plan(planner, "04", SOLO_04, 13, 14)
    found = ResourcePlanner.get_plans(_cid("04"), _t(9), _t(15))
    assert sorted(p["id"] for p in found) == sorted([first, second])
    assert plans.index_reads == []


def test_with_a_group_reservable_the_card_check_reads_the_item_ids_index(planner):
    _plan(planner, "03", PAIR_ID, 10, 12)
    plans = planner.table("resource_planner")
    plans.index_reads.clear()
    with pytest.raises(Exception) as exc:
        _plan(planner, "04", SOLO_04, 11, 13)
    assert _status(exc) == 409
    assert "item_ids" in plans.index_reads


def test_the_group_lookup_is_one_server_side_branch():
    from isardvdi_common.models.planning import group_plans_led_elsewhere
    from rethinkdb import r

    query = group_plans_led_elsewhere("card-a", r)
    text = str(query)
    assert type(query).__name__ == "Branch"
    assert text.index("reservables_vgpus") < text.index("item_ids")
