#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Query-shape tests for ``NotificationsDataProcessed``.

``notifications_data`` grows one row per user per notification, so every
read here must go through an index, and a row whose notification has
been deleted must not be able to break the admin log views.
"""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.notifications import notifications_data as mod


@pytest.fixture
def table(monkeypatch):
    mock_table = MagicMock(name="r.table")

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.NotificationsDataProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.NotificationsDataProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(mod.r, "table", lambda name: mock_table)
    return mock_table


class TestGetNotificationsDataByStatus:
    """N10 — "Delete without logs" leaves rows whose notification is
    gone; the per-user log view merged the notification name without a
    default, so the whole cursor failed and the page 500ed forever."""

    def test_a_deleted_notification_does_not_break_the_listing(self, table):
        table.get_all.return_value.filter.return_value.merge.return_value.run.return_value = (
            []
        )

        mod.NotificationsDataProcessed.get_notifications_data_by_status(
            "notified", "u-1"
        )

        merge_fn = table.get_all.return_value.filter.return_value.merge.call_args[0][0]
        merge_fn({"notification_id": "gone"})

        table.get.return_value.default.assert_called_once()

    def test_the_listing_reads_through_the_user_index(self, table):
        table.get_all.return_value.filter.return_value.merge.return_value.run.return_value = (
            []
        )

        mod.NotificationsDataProcessed.get_notifications_data_by_status(
            "notified", "u-1"
        )

        table.get_all.assert_called_once_with("u-1", index="user_id")
