#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regression tests for the recreate plan: the desktop count shown before
confirming, and the desktops an edit creates from it."""

from unittest.mock import patch

from isardvdi_common.lib.deployments import deployments as mod

PAYLOAD = {"user_id": "u1", "role_id": "admin", "category_id": "default"}


def _plan(*user_lists):
    return [
        ({"tag": "d1"}, {"name": f"r{i}"}, users) for i, users in enumerate(user_lists)
    ]


def test_counts_only_the_users_the_plan_would_create_for():
    # The plan already dropped disabled users and those owning the desktop.
    with patch.object(
        mod.DeploymentsProcessed,
        "_prepare_recreate",
        return_value=(
            {"id": "d1"},
            _plan([{"id": "u2"}, {"id": "u3"}], [{"id": "u2"}]),
        ),
    ):
        assert mod.DeploymentsProcessed.count_recreate_desktops(PAYLOAD, "d1") == 3


def test_counts_zero_when_nothing_is_missing():
    with patch.object(
        mod.DeploymentsProcessed,
        "_prepare_recreate",
        return_value=({"id": "d1"}, _plan([], [])),
    ):
        assert mod.DeploymentsProcessed.count_recreate_desktops(PAYLOAD, "d1") == 0


def test_an_edit_creates_only_the_desktops_it_adds():
    # u2 deleted their "old" desktop; the edit adds u4 and the "new" recipe.
    plan = [
        ({"tag": "d1"}, {"tag_desktop_id": "old"}, [{"id": "u2"}, {"id": "u4"}]),
        ({"tag": "d1"}, {"tag_desktop_id": "new"}, [{"id": "u2"}, {"id": "u4"}]),
    ]
    with (
        patch.object(
            mod.DeploymentsProcessed,
            "_prepare_recreate",
            return_value=({"id": "d1"}, plan),
        ),
        patch.object(mod.DeploymentsProcessed, "create_deployment_desktops") as create,
    ):
        mod.DeploymentsProcessed.create_added_desktops(
            PAYLOAD, "d1", user_ids=["u4"], tag_desktop_ids=["new"]
        )

    assert [
        (c.args[1][0]["tag_desktop_id"], c.args[2]) for c in create.call_args_list
    ] == [
        ("old", [{"id": "u4"}]),
        ("new", [{"id": "u2"}, {"id": "u4"}]),
    ]
