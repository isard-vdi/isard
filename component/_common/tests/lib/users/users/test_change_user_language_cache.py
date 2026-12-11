#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A saved language is what the next read of the user returns, not the cached one."""

from unittest.mock import MagicMock

from cachetools.keys import hashkey
from isardvdi_common.lib.users.users import user as mod

UP = mod.UsersProcessed


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_changing_the_language_drops_the_cached_user(monkeypatch):
    writes = []
    table = MagicMock(name="users")
    table.get.return_value.update.side_effect = lambda doc: MagicMock(
        run=lambda conn: writes.append(doc)
    )
    monkeypatch.setattr(UP, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(UP), "_rdb_connection", property(lambda self: MagicMock(name="conn"))
    )
    monkeypatch.setattr(mod.r, "table", lambda name: table)
    key = hashkey(mod.Caches, "users", "u1")
    other = hashkey(mod.Caches, "users", "u2")
    mod.Caches.cache[key] = {"id": "u1", "lang": "en"}
    mod.Caches.cache[other] = {"id": "u2", "lang": "en"}

    try:
        UP.change_user_language("u1", "ca")

        assert writes == [{"lang": "ca"}]
        assert key not in mod.Caches.cache
        assert other in mod.Caches.cache
    finally:
        mod.Caches.cache.pop(key, None)
        mod.Caches.cache.pop(other, None)
