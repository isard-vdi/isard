# SPDX-License-Identifier: AGPL-3.0-or-later

"""A migration reads a disk's children again once parked, and releases a source only for its own tree."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from isardvdi_common.lib.storage import migration_run as mr
from isardvdi_common.lib.storage.storage import StorageProcessed

pytestmark = pytest.mark.migration_children

BASE = "/isard/templates/base.qcow2"
CHILD = "/isard/groups/child.qcow2"
TREE = [
    {"id": "i1", "storage_id": "base", "tree_id": "t1", "src_path": BASE},
    {"id": "i2", "storage_id": "child", "tree_id": "t1", "src_path": CHILD},
    {"id": "i3", "storage_id": "other", "tree_id": "t2", "src_path": "/x.qcow2"},
]


class _Storage:
    children = {}

    @classmethod
    def update_document_if(cls, sid, fields, *, field, values, validate=True):
        return True

    @classmethod
    def get_children(cls, ids, include_deleted=False):
        return [SimpleNamespace(id=c) for i in ids for c in cls.children.get(i, [])]

    def __init__(self, sid):
        self.status = "ready"


def _scan(dependents=(), unreadable=(), ok=True):
    return {
        "dependents": list(dependents),
        "unreadable": list(unreadable),
        "ok": ok,
        "reason": None if ok else "timeout",
    }


@pytest.fixture
def runner(monkeypatch):
    _Storage.children = {"base": ["child"]}
    monkeypatch.setattr(mr, "Storage", _Storage)
    r = object.__new__(mr.MigrationRunner)
    r._snapshot = [dict(it) for it in TREE]
    r.failed = []
    r._set = lambda item, **f: item.update(f)
    r._fail = lambda item, reason=None: r.failed.append(
        item["storage_id"]
    ) or r.reasons.append(reason)
    r.reasons = []
    r._park_domains = lambda item: None
    r._has_foreign_pending_task = lambda item: False
    return r


def _park(runner, scan):
    item = dict(TREE[0])
    with patch.object(StorageProcessed, "scan_on_disk_dependents", return_value=scan):
        return runner._prepare_disk_for_move(item), item


def test_a_tree_whose_children_are_all_planned_moves(runner):
    ok, item = _park(runner, _scan(dependents=[CHILD]))
    assert ok is True
    assert runner.failed == []


def test_a_child_row_born_after_the_plan_stops_the_move(runner):
    _Storage.children = {"base": ["child", "late"]}
    ok, item = _park(runner, _scan(dependents=[CHILD]))
    assert ok is False
    assert runner.failed == ["base"]
    assert "late" in runner.reasons[0]


@pytest.mark.parametrize(
    "scan",
    [
        _scan(dependents=[CHILD, "/isard/groups/header-only.qcow2"]),
        _scan(unreadable=["/isard/groups/junk.qcow2"]),
        _scan(ok=False),
    ],
    ids=["header-only child", "unreadable candidate", "worker cannot say"],
)
def test_a_child_the_database_does_not_know_stops_the_move(runner, scan):
    ok, item = _park(runner, scan)
    assert ok is False
    assert runner.failed == ["base"]


def test_the_reason_the_park_failed_reaches_the_failed_disk(runner):
    runner.config = {}
    runner._is_media = lambda item: False
    ended = []
    runner._terminalize_tree_failure = lambda item, reason: ended.append(reason)
    item = dict(TREE[0], state="parking")

    mr.MigrationRunner._fail(runner, item, reason="a disk the plan does not move")

    assert ended == ["a disk the plan does not move"]


def test_a_resumed_park_does_not_ask_again(runner):
    item = dict(TREE[0], storage_orig_status="ready")
    with patch.object(StorageProcessed, "scan_on_disk_dependents") as scan:
        assert runner._prepare_disk_for_move(item) is True
    scan.assert_not_called()


def test_the_release_covers_exactly_the_sources_of_its_tree(runner):
    runner.migration_id = "m1"
    runner.config = {}
    runner.lane_is_drainable = lambda conn, queue: True
    runner._pool_queue = lambda path, action: "storage.p.reclaim"
    runner._restore_storage_status = lambda item: None
    runner._flag = lambda *a, **k: None
    runner._audit = lambda *a, **k: None
    enqueued = []
    runner._enqueue = lambda task, queue, kwargs, timeout=None: (
        enqueued.append(kwargs) or "tid"
    )

    runner._release(dict(TREE[0]))

    assert enqueued == [{"path": BASE, "covered_paths": [BASE, CHILD]}]
