#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a deployment keeps each desktop's own visibility.

The edit form always sends its visibility switch, seeded from the
deployment's flag, which is true when any desktop is visible. Sent back
unchanged, it must not overwrite the desktops one by one; flipping it still
shows or hides them all.
"""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed


@pytest.fixture
def rdb(monkeypatch):
    monkeypatch.setattr(
        mod.Caches,
        "get_document",
        classmethod(lambda cls, *a, **k: {"id": "dep-1"}),
    )
    monkeypatch.setattr(mod.Caches, "invalidate_cache", MagicMock())
    monkeypatch.setattr(DP, "_rdb_context", MagicMock())
    rdb = MagicMock()
    monkeypatch.setattr(mod, "r", rdb)
    return rdb


@pytest.fixture
def stored_visible(monkeypatch):
    def _stored(value):
        deployment = MagicMock()
        deployment.return_value.tag_visible = value
        monkeypatch.setattr(mod, "Deployment", deployment)

    return _stored


def _edit(data):
    DP.edit_deployment_data({"user_id": "owner"}, "dep-1", data)


def _row_update(rdb):
    return rdb.table.return_value.get.return_value.update.call_args.args[0]


def _desktops_update(rdb):
    return rdb.table.return_value.get_all.return_value.update


def test_an_unchanged_switch_keeps_each_desktops_visibility(rdb, stored_visible):
    # Two visible desktops and a hidden one: the stored flag is True
    stored_visible(True)

    _edit({"name": "Renamed", "visible": True})

    _desktops_update(rdb).assert_not_called()
    assert _row_update(rdb) == {"name": "Renamed"}


def test_turning_the_switch_off_hides_every_desktop(rdb, stored_visible):
    stored_visible(True)

    _edit({"visible": False})

    _desktops_update(rdb).assert_called_once_with({"tag_visible": False})
    assert _row_update(rdb)["tag_visible"] is False


def test_turning_the_switch_on_shows_every_desktop(rdb, stored_visible):
    stored_visible(False)

    _edit({"visible": True})

    _desktops_update(rdb).assert_called_once_with({"tag_visible": True})
    assert _row_update(rdb)["tag_visible"] is True


def test_an_edit_without_the_switch_writes_no_visibility(rdb, stored_visible):
    # The old frontend's edit form doesn't send it
    stored_visible(True)

    _edit({"description": "Updated"})

    _desktops_update(rdb).assert_not_called()
    assert "tag_visible" not in _row_update(rdb)
