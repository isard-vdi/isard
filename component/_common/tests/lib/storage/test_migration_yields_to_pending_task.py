# SPDX-License-Identifier: AGPL-3.0-or-later

"""A migration must not park a disk that already carries a FOREIGN pending task (#8797).

The production incident: a desktop stops, the engine enqueues a background
``qemu_img_info_backing_chain`` size read with the disk's OLD path captured in
the job, and *while that read waits for its lane* the recurring migration parks
the same disk, moves it to the new pool and returns it to ``ready``. The read
then runs against the vanished old path, reports ``deleted``, and the row is
corrupted.

The per-disk task index already exists and ``create_task`` already refuses a
second chain over a disk whose index names a pending task. The migration,
however, parks a disk from its *status* alone (``_prepare_disk_for_move``) and
never consulted the index -- so it happily moved a disk out from under an
in-flight read. This pins the exclusivity it must honour: with a *foreign*
pending task on the disk, the first park leaves the disk where it is for the
next pass (as it already does for a lane with no consumer), rather than parking
it to ``maintenance`` and moving it.

The check must look past the migration's OWN tasks. By the time the first park
runs (inside ``_start_move``), the item already carries the tasks the runner
enqueued on the way here -- the preflight ran in the prior state and its id sits
in ``preflight_task_id`` -- and that preflight is NEWER in the index than the
foreign read it is racing. A gate that reads only the newest task of the index
therefore sees the finished preflight and misses the still-pending read. So the
gate must consider EVERY task of the index, skip the item's own ids, and yield
only when some OTHER task is still pending.
"""

import pytest
from isardvdi_common.lib.storage import migration_run as mr


class _Storage:
    status = "ready"
    calls = []

    def __init__(self, sid):
        self.id = sid

    @classmethod
    def update_document_if(cls, sid, fields, *, field, values, validate=True):
        cls.calls.append(("if", sid, fields, values))
        if cls.status not in values:
            return False
        cls.status = fields["status"]
        return True

    @classmethod
    def update_document(cls, sid, fields, validate=True):
        cls.calls.append(("always", sid, fields))
        cls.status = fields["status"]


class _Index:
    """The disk's per-owner task index: a newest-first list of task ids, plus
    each task's pending state. ``current_task_id`` answers the newest member
    that still exists; ``owner_task_ids`` answers them all, newest first."""

    tasks = []
    pending = {}


class _FakeTask:
    """Stand-in for the module's ``Task``: only what the exclusivity check reads.

    ``_redis`` so the index readers resolve; ``.pending`` per id so a mix of
    finished and pending tasks can coexist; ``exists`` so the admission idiom
    (``Task.exists(tid) and Task(tid).pending``) holds for an indexed id."""

    _redis = object()

    def __init__(self, tid=None):
        self.id = tid

    @property
    def pending(self):
        return _Index.pending.get(self.id, False)

    @staticmethod
    def exists(tid):
        return tid in _Index.tasks


@pytest.fixture
def runner(monkeypatch):
    _Storage.status = "ready"
    _Storage.calls = []
    _Index.tasks = []
    _Index.pending = {}
    monkeypatch.setattr(mr, "Storage", _Storage)
    monkeypatch.setattr(mr, "Task", _FakeTask, raising=False)
    monkeypatch.setattr(
        mr,
        "current_task_id",
        lambda conn, sid, **k: next(
            (t for t in _Index.tasks if _FakeTask.exists(t)), None
        ),
        raising=False,
    )
    monkeypatch.setattr(
        mr, "owner_task_ids", lambda conn, sid, **k: list(_Index.tasks), raising=False
    )
    r = object.__new__(mr.MigrationRunner)
    r.failed = []
    r.parked_domains = []
    r._set = lambda item, **f: item.update(f)
    r._fail = lambda item: r.failed.append(item["storage_id"])
    r._park_domains = lambda item: r.parked_domains.append(item["storage_id"])
    return r


def test_a_first_park_yields_to_a_foreign_pending_task(runner):
    """A ready disk whose index names one live pending task (the engine's
    stop-time size read) must NOT be parked and moved: left pending for the next
    pass."""
    _Index.tasks = ["t-read"]
    _Index.pending = {"t-read": True}

    item = {"storage_id": "s1"}
    parked = runner._prepare_disk_for_move(item)

    assert parked is not True, "the migration moved a disk with a read in flight"
    assert _Storage.status == "ready", "the disk was parked over a pending read"
    assert runner.parked_domains == [], "domains were parked over a pending read"
    assert runner.failed == [], "a disk with a read in flight is deferred, not failed"


def test_a_first_park_yields_when_a_foreign_read_hides_behind_the_items_own_preflight(
    runner,
):
    """The real incident shape, and the one a newest-only check misses. The index
    holds the item's OWN preflight (newest, already finished -- its id is in
    ``preflight_task_id``) in front of the FOREIGN size read (older, still
    pending). Reading only the newest task sees the finished preflight and parks
    the disk out from under the read; the gate must look past its own task and
    still find the pending read. Fails on the newest-only implementation."""
    _Index.tasks = ["t-preflight", "t-read"]
    _Index.pending = {"t-preflight": False, "t-read": True}

    item = {"storage_id": "s1", "preflight_task_id": "t-preflight"}
    parked = runner._prepare_disk_for_move(item)

    assert parked is not True, "the migration moved a disk with a read in flight"
    assert _Storage.status == "ready", "the disk was parked over a pending read"
    assert runner.parked_domains == [], "domains were parked over a pending read"
    assert runner.failed == [], "a disk with a read in flight is deferred, not failed"


def test_a_first_park_proceeds_when_the_only_pending_task_is_the_items_own(runner):
    """The counter-control: the gate must never block the runner against itself.
    When the one pending task in the index is the item's OWN (its preflight id),
    the first park proceeds normally. Fails on the newest-only implementation,
    which cannot tell the item's own task from a foreign one."""
    _Index.tasks = ["t-pre"]
    _Index.pending = {"t-pre": True}

    item = {"storage_id": "s1", "preflight_task_id": "t-pre"}

    assert runner._prepare_disk_for_move(item) is True
    assert item["storage_orig_status"] == "ready"
    assert _Storage.status == "maintenance"
    assert runner.parked_domains == ["s1"]


def test_a_first_park_yields_when_the_index_cannot_be_read(runner, monkeypatch):
    """An unreadable index counts as busy. The gate asks the index with
    ``strict=True`` so a redis failure raises instead of reading as "no tasks";
    the gate catches it and leaves the disk pending, rather than move it out
    from under a task it could not see. Would park if the gate swallowed the
    error and answered "no foreign task"."""

    def _boom(*a, **k):
        raise RuntimeError("redis down")

    monkeypatch.setattr(mr, "owner_task_ids", _boom, raising=False)

    item = {"storage_id": "s1"}
    parked = runner._prepare_disk_for_move(item)

    assert parked is not True, "an unreadable index was treated as free"
    assert _Storage.status == "ready", "the disk was parked over an unreadable index"
    assert runner.parked_domains == [], "domains were parked over an unreadable index"
    assert (
        runner.failed == []
    ), "an unreadable index defers the disk, it does not fail it"


def test_a_first_park_proceeds_when_no_task_is_pending(runner):
    """Control. With nothing in flight the first park behaves exactly as before:
    the disk goes to ``maintenance`` and its domains follow."""
    item = {"storage_id": "s1"}

    assert runner._prepare_disk_for_move(item) is True
    assert item["storage_orig_status"] == "ready"
    assert _Storage.status == "maintenance"
    assert _Storage.calls == [("if", "s1", {"status": "maintenance"}, ("ready",))]
    assert runner.parked_domains == ["s1"]


def test_a_settled_task_in_the_index_does_not_block_the_park(runner):
    """Control. A task id that lingers in the index but is no longer pending
    (finished/expired) must not wedge the disk forever -- the park proceeds."""
    _Index.tasks = ["t-done"]
    _Index.pending = {"t-done": False}

    item = {"storage_id": "s1"}

    assert runner._prepare_disk_for_move(item) is True
    assert _Storage.status == "maintenance"
    assert runner.parked_domains == ["s1"]
