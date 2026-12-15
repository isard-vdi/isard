#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a deployment's alloweds creates desktops only for the added users.

Desktop creation is fire-and-forget, so a second creation pass right after the
first still sees the new users without desktops and creates them again.
``edit_deployment_data`` therefore leaves creating them to its caller, which
creates them once the whole edit is applied, while the alloweds route keeps
creating them straight away. A desktop the owner deleted is not brought back
by either, and alloweds sent back unchanged are no edit at all. A real
alloweds edit waits for the deployment's scheduled booking to end.
"""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.deployments import deployment_users as users_mod
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed
DU = users_mod.DeploymentUsers

STORED = {"users": ["u-1"], "groups": False}
ALLOWED = {"users": ["u-1", "u-2"], "groups": False}


@pytest.fixture
def create_added(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(DP, "create_added_desktops", mock)
    return mock


@pytest.fixture
def recreate(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(DP, "recreate", mock)
    return mock


class TestEditDeploymentDataAlloweds:
    @pytest.fixture(autouse=True)
    def _deployment(self, monkeypatch):
        monkeypatch.setattr(
            mod.Caches,
            "get_document",
            classmethod(lambda cls, *a, **k: {"id": "dep-1"}),
        )
        monkeypatch.setattr(mod.Caches, "invalidate_cache", MagicMock())
        monkeypatch.setattr(DP, "_rdb_context", MagicMock())
        monkeypatch.setattr(mod, "r", MagicMock())

    def test_saves_alloweds_without_creating_desktops(
        self, monkeypatch, create_added, recreate
    ):
        edit_users = MagicMock(return_value=["u-2"])
        monkeypatch.setattr(mod.DeploymentUsers, "edit_deployment_users", edit_users)

        added = DP.edit_deployment_data(
            {"user_id": "owner"}, "dep-1", {"allowed": ALLOWED}
        )

        edit_users.assert_called_once_with(
            payload={"user_id": "owner"},
            deployment_id="dep-1",
            allowed=ALLOWED,
            create_desktops=False,
        )
        assert added == ["u-2"]
        create_added.assert_not_called()
        recreate.assert_not_called()

    def test_adds_no_users_without_alloweds(self, monkeypatch):
        edit_users = MagicMock()
        monkeypatch.setattr(mod.DeploymentUsers, "edit_deployment_users", edit_users)

        assert (
            DP.edit_deployment_data({"user_id": "owner"}, "dep-1", {"name": "x"}) == []
        )
        edit_users.assert_not_called()


class TestEditDeploymentUsersCreatesAddedDesktops:
    @pytest.fixture(autouse=True)
    def rdb(self, monkeypatch):
        monkeypatch.setattr(
            users_mod.Caches,
            "get_document",
            classmethod(lambda cls, *a, **k: {"id": "dep-1"}),
        )
        monkeypatch.setattr(users_mod.Caches, "invalidate_cache", MagicMock())
        monkeypatch.setattr(DU, "_rdb_context", MagicMock())
        rdb = MagicMock()
        rdb.table.return_value.get.return_value.run.return_value = {
            "id": "dep-1",
            "allowed": STORED,
        }
        # No desktops of removed users to delete
        domains = rdb.table.return_value.get_all.return_value
        domains.pluck.return_value.__getitem__.return_value.run.return_value = []
        monkeypatch.setattr(users_mod, "r", rdb)
        monkeypatch.setattr(
            users_mod.BookingsProcessed,
            "get_cached_deployment_bookings",
            MagicMock(return_value=[]),
        )
        # The stored alloweds resolve to u-1, the edited ones to u-1 and u-2
        monkeypatch.setattr(
            DU,
            "get_selected_users",
            MagicMock(side_effect=[[{"id": "u-1"}], [{"id": "u-1"}, {"id": "u-2"}]]),
        )
        return rdb

    def test_creates_the_added_users_desktops_by_default(self, create_added, recreate):
        added = DU.edit_deployment_users({"user_id": "owner"}, "dep-1", ALLOWED)

        assert added == ["u-2"]
        create_added.assert_called_once_with(
            {"user_id": "owner"}, "dep-1", user_ids=["u-2"]
        )
        recreate.assert_not_called()

    def test_leaves_creating_them_to_the_caller(self, create_added):
        added = DU.edit_deployment_users(
            {"user_id": "owner"}, "dep-1", ALLOWED, create_desktops=False
        )

        assert added == ["u-2"]
        create_added.assert_not_called()

    def test_unchanged_alloweds_write_and_create_nothing(self, rdb, create_added):
        # Same users in another order, as the edit form sends them back
        added = DU.edit_deployment_users(
            {"user_id": "owner"}, "dep-1", {"groups": False, "users": ["u-1"]}
        )

        assert added == []
        rdb.table.return_value.get.return_value.update.assert_not_called()
        create_added.assert_not_called()

    def test_a_scheduled_booking_refuses_new_users(
        self, monkeypatch, rdb, create_added
    ):
        # The first desktop is of a desktop type without vGPUs and shows no
        # booking: the deployment's own bookings are what counts
        monkeypatch.setattr(
            DP, "_parse_booking", MagicMock(return_value={"next_booking_end": None})
        )
        monkeypatch.setattr(
            users_mod.BookingsProcessed,
            "get_cached_deployment_bookings",
            MagicMock(return_value=[{"id": "booking-1"}]),
        )

        with pytest.raises(Error) as exc:
            DU.edit_deployment_users({"user_id": "owner"}, "dep-1", ALLOWED)

        assert exc.value.error["description_code"] == "cant_edit_booked_deployment"
        rdb.table.return_value.get.return_value.update.assert_not_called()
        create_added.assert_not_called()


class TestSameAllowed:
    def test_ignores_list_order(self):
        assert DU.same_allowed(
            {"users": ["u-1", "u-2"], "groups": ["g-1"]},
            {"users": ["u-2", "u-1"], "groups": ["g-1"]},
        )

    def test_compares_only_users_and_groups(self):
        assert DU.same_allowed(
            {"users": ["u-1"], "groups": False, "roles": False, "categories": False},
            {"users": ["u-1"], "groups": False},
        )

    def test_disabled_is_not_an_empty_list(self):
        assert not DU.same_allowed(
            {"users": False, "groups": False}, {"users": [], "groups": False}
        )

    def test_a_new_user_is_a_change(self):
        assert not DU.same_allowed(STORED, ALLOWED)
