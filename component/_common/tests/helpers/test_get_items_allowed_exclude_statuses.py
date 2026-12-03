#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``exclude_statuses`` in ``get_items_allowed`` adds exactly one ReQL filter."""

import contextlib

import pytest
from isardvdi_common.helpers import alloweds as alloweds_module
from isardvdi_common.helpers.alloweds import Alloweds
from rethinkdb import r as real_r


class _RecordingQuery:
    """Swallows the ReQL chain and records every ``filter`` argument."""

    def __init__(self, filters):
        self._filters = filters

    def filter(self, predicate, *args, **kwargs):
        self._filters.append(predicate)
        return self

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def run(self, _conn):
        return []


@pytest.fixture
def filters(monkeypatch):
    recorded = []

    class _R:
        """Real ``r`` except for ``table``, so predicates still build real ReQL."""

        def __getattr__(self, name):
            return getattr(real_r, name)

        @staticmethod
        def table(_name):
            return _RecordingQuery(recorded)

    monkeypatch.setattr(alloweds_module, "r", _R())
    monkeypatch.setattr(
        Alloweds, "_rdb_context", classmethod(lambda cls: contextlib.nullcontext())
    )
    return recorded


PAYLOAD = {
    "user_id": "u1",
    "role_id": "advanced",
    "category_id": "cat-a",
    "group_id": "grp-a",
}


def _filters_for(filters, **kwargs):
    Alloweds.get_items_allowed(PAYLOAD, table="domains", query_merge=False, **kwargs)
    return list(filters)


def _reql(predicate):
    """Text of the ReQL a filter argument builds, for a lambda or a plain dict."""
    if callable(predicate):
        return str(
            predicate(real_r.expr({"status": "x", "user": "u", "enabled": True}))
        )
    return str(predicate)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"exclude_owner_user_id": "u1"},
        {"require_enabled": True},
        {"exclude_owner_user_id": "u1", "require_enabled": True},
        {"query_filter": {"kind": "template"}},
    ],
)
def test_exclude_statuses_adds_one_filter(filters, kwargs):
    without = _filters_for(filters, **kwargs)
    filters.clear()
    with_statuses = _filters_for(
        filters, exclude_statuses=["CreatingTemplate"], **kwargs
    )
    assert len(with_statuses) == len(without) + 1


@pytest.mark.parametrize("empty", [None, []])
def test_no_exclude_statuses_adds_no_filter(filters, empty):
    assert _filters_for(filters, exclude_statuses=empty) == []


def test_the_added_filter_names_the_excluded_statuses(filters):
    added = _filters_for(filters, exclude_statuses=["CreatingTemplate", "Failed"])
    text = " ".join(_reql(p) for p in added)
    assert "CreatingTemplate" in text
    assert "Failed" in text


def test_a_row_without_status_is_not_excluded(filters):
    """The predicate defaults a missing ``status`` instead of erroring the row out."""
    added = _filters_for(filters, exclude_statuses=["CreatingTemplate"])
    assert "default(" in " ".join(_reql(p) for p in added)
