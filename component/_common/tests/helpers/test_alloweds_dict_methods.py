#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Unit tests for ``Alloweds`` raw-dict CRUD methods (tier 3.4 batch 1).

Migrated from inline rethink queries previously in apiv4's
``services/admin/alloweds.py``. Pins:

* update_item_allowed_dict dispatches a partial update to ``allowed``.
* get_item_allowed_dict reads ``.allowed`` field via pluck; returns
  ``None`` when the row is missing and ``{}`` when the row exists
  without an ``allowed`` field, so callers can tell the two apart.
* get_bastion_allowed_dict / get_bastion_domains_allowed_dict read
  config[id=1] and use ``.default(...)`` so a fresh deployment without
  bastion config returns ``{}``.
"""

from unittest.mock import MagicMock

import pytest
from rethinkdb.errors import ReqlNonExistenceError


@pytest.fixture
def stub_rdb(monkeypatch):
    from isardvdi_common.helpers import alloweds as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mod.Alloweds, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(mod.Alloweds),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )

    mock_table = MagicMock(name="r.table")
    monkeypatch.setattr(mod.r, "table", mock_table)
    yield {"mock_table": mock_table, "Alloweds": mod.Alloweds}


class TestUpdateItemAllowedDict:
    def test_dispatches_update(self, stub_rdb):
        stub_rdb["Alloweds"].update_item_allowed_dict(
            "media", "m-1", {"users": ["u-a"], "roles": False}
        )
        update_call = stub_rdb[
            "mock_table"
        ].return_value.get.return_value.update.call_args_list[-1]
        assert update_call.args[0] == {"allowed": {"users": ["u-a"], "roles": False}}


_UNSET = object()


class _FakeQuery:
    """ReQL stub: pluck on a missing row raises unless a later default() catches it."""

    def __init__(self, row):
        self._row = row
        self._plucked = _UNSET
        self._default = _UNSET

    def get(self, _item_id):
        return self

    def pluck(self, *fields):
        if self._row is None:
            # Mirrors the server: pluck on `null` is an error, and it is
            # raised at run() time by the chain built so far.
            self._plucked = _UNSET
        else:
            self._plucked = {f: self._row[f] for f in fields if f in self._row}
        return self

    def default(self, value):
        self._default = value
        return self

    def run(self, _conn):
        if self._plucked is _UNSET:
            if self._default is _UNSET:
                raise ReqlNonExistenceError(
                    "Cannot perform pluck on a non-object non-sequence `null`."
                )
            return self._default
        return self._plucked


class TestGetItemAllowedDict:
    def test_returns_allowed_field(self, stub_rdb):
        stub_rdb["mock_table"].return_value = _FakeQuery(
            {"id": "m-1", "allowed": {"users": ["u-a"]}}
        )
        assert stub_rdb["Alloweds"].get_item_allowed_dict("media", "m-1") == {
            "users": ["u-a"]
        }

    def test_returns_none_when_row_missing(self, stub_rdb):
        """The row is absent: the read must answer, not raise."""
        stub_rdb["mock_table"].return_value = _FakeQuery(None)
        assert stub_rdb["Alloweds"].get_item_allowed_dict("media", "missing") is None

    def test_returns_empty_dict_when_row_has_no_allowed(self, stub_rdb):
        """Present but unset is not the same as absent, and must not be."""
        stub_rdb["mock_table"].return_value = _FakeQuery({"id": "m-1"})
        assert stub_rdb["Alloweds"].get_item_allowed_dict("media", "m-1") == {}


class TestBastionAllowedDicts:
    def test_get_bastion_allowed_returns_block(self, stub_rdb):
        stub_rdb[
            "mock_table"
        ].return_value.get.return_value.pluck.return_value.default.return_value.run.return_value = {
            "bastion": {"allowed": {"roles": ["admin"]}}
        }
        assert stub_rdb["Alloweds"].get_bastion_allowed_dict() == {"roles": ["admin"]}

    def test_get_bastion_allowed_empty_when_unset(self, stub_rdb):
        stub_rdb[
            "mock_table"
        ].return_value.get.return_value.pluck.return_value.default.return_value.run.return_value = {
            "bastion": {"allowed": {}}
        }
        assert stub_rdb["Alloweds"].get_bastion_allowed_dict() == {}

    def test_get_bastion_domains_allowed_returns_block(self, stub_rdb):
        stub_rdb[
            "mock_table"
        ].return_value.get.return_value.pluck.return_value.default.return_value.run.return_value = {
            "bastion": {"individual_domains": {"allowed": {"users": ["u-a"]}}}
        }
        assert stub_rdb["Alloweds"].get_bastion_domains_allowed_dict() == {
            "users": ["u-a"]
        }
