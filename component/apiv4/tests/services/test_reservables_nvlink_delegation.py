# SPDX-License-Identifier: AGPL-3.0-or-later

"""Delegating a card of an NVLink group: whole group, or a confirmed split."""

import pytest
from api.services import reservables as svc
from isardvdi_common.helpers.error_factory import Error

PAIR = "NVIDIA-H200NVL-passthrough~nvl2"


@pytest.fixture
def delegation(monkeypatch):
    calls = {"set": [], "disable": []}
    state = {"plan": None}

    class _Reservables:
        def delegation_plan(self, item_type, item_id, category, whole_group=False):
            return state["plan"](item_id, category, whole_group)

        def set_item_category(self, item_type, item_id, category):
            calls["set"].append((item_id, category))

    monkeypatch.setattr(svc, "Reservables", _Reservables)
    monkeypatch.setattr(
        svc.ReservableService,
        "enable_subitem",
        staticmethod(lambda t, i, s, e, **k: calls["disable"].append((i, s, e))),
    )
    return calls, state


def _plan(splits, group_reservables=(), cards=None):
    def build(item_id, category, whole_group):
        return {
            "cards": cards or ([item_id, "peer"] if whole_group else [item_id]),
            "peers": ["peer"],
            "splits": splits,
            "group_reservables": list(group_reservables),
        }

    return build


def test_a_split_without_confirmation_changes_nothing(delegation):
    calls, state = delegation
    state["plan"] = _plan(True, [PAIR])
    with pytest.raises(Error) as exc:
        svc.ReservableService._delegate("gpus", "card", "catX", False, False)
    assert (
        exc.value.error["description_code"] == "nvlink_group_split_needs_confirmation"
    )
    assert calls == {"set": [], "disable": []}


def test_a_confirmed_split_drops_the_pair_then_delegates_the_card(delegation):
    calls, state = delegation
    state["plan"] = _plan(True, [PAIR])
    svc.ReservableService._delegate("gpus", "card", "catX", False, True)
    assert calls["disable"] == [("card", PAIR, False)]
    assert calls["set"] == [("card", "catX")]


def test_delegating_the_whole_group_keeps_the_pair(delegation):
    calls, state = delegation
    state["plan"] = _plan(False)
    svc.ReservableService._delegate("gpus", "card", "catX", True, False)
    assert calls["disable"] == []
    assert calls["set"] == [("card", "catX"), ("peer", "catX")]


def test_an_ongoing_booking_refuses_the_split_before_any_delegation(
    delegation, monkeypatch
):
    calls, state = delegation
    state["plan"] = _plan(True, [PAIR])

    def _guard(*a, **k):
        raise Error("bad_request", "There's currently an ongoing booking")

    monkeypatch.setattr(svc.ReservableService, "enable_subitem", staticmethod(_guard))
    with pytest.raises(Error):
        svc.ReservableService._delegate("gpus", "card", "catX", False, True)
    assert calls["set"] == []
