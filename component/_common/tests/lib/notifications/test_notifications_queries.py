#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Query-shape tests for ``NotificationsProcessed`` writes and listings.

``r.table`` is stubbed per table name so a test can tell which table a
query actually hit, and the ReQL lambdas passed to ``merge`` are invoked
by hand for the same reason.
"""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.notifications import notifications as mod


@pytest.fixture
def tables(monkeypatch):
    """One mock per table name, so a query cannot silently hit the wrong one."""
    registry = {
        name: MagicMock(name=f"r.table({name})")
        for name in ("notifications", "notifications_data", "notification_tmpls")
    }

    def _table(name):
        return registry.setdefault(name, MagicMock(name=f"r.table({name})"))

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.NotificationsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.NotificationsProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(mod.r, "table", _table)
    mod.notifications_cache.clear()
    yield registry
    mod.notifications_cache.clear()


class TestGetAllNotifications:
    """N23 — the admin listing resolved each notification's template name
    against the notifications table instead of notification_tmpls, so the
    Template column was empty for every row."""

    def test_the_template_name_is_read_from_the_templates_table(self, tables):
        tables["notifications"].merge.return_value.run.return_value = []

        mod.NotificationsProcessed.get_all_notifications()

        merge_fn = tables["notifications"].merge.call_args[0][0]
        merge_fn({"template_id": "tmpl-1"})

        tables["notification_tmpls"].get.assert_called_once_with("tmpl-1")
        tables["notifications"].get.assert_not_called()


class TestAddNotification:
    """N25 — create returned an empty id, so an API client could not
    address the row it had just created."""

    def test_the_generated_id_is_returned(self, tables):
        tables["notifications"].insert.return_value.run.return_value = {
            "generated_keys": ["n-new"]
        }

        assert mod.NotificationsProcessed.add_notification({"name": "x"}) == "n-new"


class TestDeleteNotification:
    """N28 — the notifications_data purge full-scanned a table that grows
    one row per user per notification, although the index exists."""

    def test_the_data_purge_uses_the_notification_id_index(self, tables):
        mod.NotificationsProcessed.delete_notification("n-1")

        tables["notifications_data"].get_all.assert_called_once_with(
            "n-1", index="notification_id"
        )
        tables["notifications_data"].filter.assert_not_called()
