#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A bulk recycle bin entry has no ``item_name``: the UI tells one apart from
another by the names of its desktops, so every read that feeds it (the list and
the per-entry count the change-handler pushes over the websocket) must carry
``desktop_names``. The websocket path was the one that lacked it: a freshly
bulk-deleted desktop showed up as a nameless entry until the page was reloaded.
"""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def mod(monkeypatch):
    from isardvdi_common.helpers import recycle_bin as module

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(module.Helpers, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(module.Helpers),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    module._get_count_cache.clear()
    module._get_item_count_cache.clear()
    yield module
    module._get_count_cache.clear()
    module._get_item_count_cache.clear()


def _merged_fields(table_mock):
    """Keys of the dict handed to ``.merge(...)`` somewhere in the query chain."""
    for call in table_mock.mock_calls:
        if call[0].endswith(".merge") and call[1] and isinstance(call[1][0], dict):
            return set(call[1][0])
    raise AssertionError("the query never merged the count fields")


def test_get_count_carries_desktop_names(mod, monkeypatch):
    table = MagicMock(name="r.table")
    monkeypatch.setattr(mod.r, "table", table)

    mod.Helpers.get_count("rb-1")

    assert "desktop_names" in _merged_fields(table)


def test_get_item_count_carries_desktop_names(mod, monkeypatch):
    table = MagicMock(name="r.table")
    monkeypatch.setattr(mod.r, "table", table)

    mod.Helpers.get_item_count(user_id="user-1")

    assert "desktop_names" in _merged_fields(table)
