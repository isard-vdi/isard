# SPDX-License-Identifier: AGPL-3.0-or-later

"""A catch-all default priority rule must not shadow a role-specific one."""
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def compute(monkeypatch):
    from isardvdi_common.lib.bookings import reservables_planner_compute as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.ReservablesPlannerCompute, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.ReservablesPlannerCompute),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(mod.r, "table", MagicMock(name="r.table"))
    return mod.ReservablesPlannerCompute


def _admin():
    return {
        "user_id": "u-alice",
        "role_id": "admin",
        "category_id": "default",
        "group_id": "default-default",
    }


def _rule(name, priority, allowed):
    return {
        "id": name,
        "rule_id": "default",
        "name": name,
        "priority": priority,
        "forbid_time": 0,
        "max_time": 60,
        "max_items": 1,
        "allowed": allowed,
    }


def test_seed_wildcard_does_not_shadow_default_admins(compute):
    # Shape of bookings_priority.json: every dimension is an empty list.
    default_admins = _rule(
        "default admins",
        999,
        {"users": [], "groups": [], "categories": [], "roles": ["admin"]},
    )
    default = _rule(
        "default", 1, {"users": [], "groups": [], "categories": [], "roles": []}
    )
    match = compute.user_matches_priority_rule(_admin(), [default_admins, default])
    assert match["name"] == "default admins"
