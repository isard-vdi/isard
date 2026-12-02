# SPDX-License-Identifier: AGPL-3.0-or-later

"""A size refresh must not enqueue a read over a disk that is already busy (#8797).

``Storage.check_backing_chain`` is the idle/background size read the engine fires
when a desktop stops and the fleet sweep fires periodically. It is ALWAYS a
measurement nobody is blocked on -- there is no legitimate reason for it to run a
second read on a disk a chain is already working. Yet the callers pass
``blocking=False``, which on ``main`` makes ``create_task`` skip its per-disk
admission guard entirely and enqueue the read regardless.

That is the second half of the #8797 corruption: the read carries the disk's OLD
path, the recurring migration moves the disk underneath it, and the read then
reports the vanished path as ``deleted``.

The fix must make the refresh YIELD to a busy disk -- enqueue nothing and return
``None`` without raising -- rather than dodge the guard with ``blocking=False``.
The next refresh will measure it once it is free (it is only a size). This pins
that behaviour on ``check_backing_chain`` itself (a narrow, nobody-waiting method),
so ``find``/``media``'s own ``blocking=False`` semantics are untouched.
"""

from unittest.mock import MagicMock, patch

from isardvdi_common.models import storage as storage_mod
from isardvdi_common.models.storage import Storage


def _disk():
    """A bare ``Storage`` carrying only what ``check_backing_chain`` /
    ``create_task`` read, so the real bodies run without a database."""
    disk = Storage.__new__(Storage)
    disk.__dict__.update(
        {
            "id": "disk-1",
            "task": None,
            "status": "ready",
            "directory_path": "/pool",
            "type": "qcow2",
        }
    )
    return disk


def _run_refresh_on_busy_disk(disk):
    """Fire the background size refresh on a disk the index says is busy, and
    return ``(result, built_tasks)`` where ``built_tasks`` is the list of kwargs
    handed to ``Task(...)`` while it ran."""
    built = []

    def _task(*args, **kwargs):
        built.append(kwargs)
        made = MagicMock()
        made.id = "job-new"
        made.pending = True
        return made

    pool = MagicMock()
    pool.get_best_for_action.return_value = MagicMock(id="pool")

    with (
        patch.object(storage_mod, "Task", side_effect=_task) as Task,
        patch.object(storage_mod, "StoragePool", pool),
        patch.object(storage_mod.queue_coverage, "enforce_shed"),
        patch.object(Storage, "category", "cat-1"),
        patch.object(Storage, "__setattr__", lambda self, name, value: None),
        # The index names a live, still-pending task on this disk.
        patch.object(storage_mod, "current_task_id", lambda *a, **k: "t-inflight"),
    ):
        Task.exists.return_value = True
        Task._redis = MagicMock()
        result = disk.check_backing_chain(user_id="u-1", blocking=False)
    return result, built


def test_a_background_refresh_yields_to_a_busy_disk():
    """The bug. On ``main`` the ``blocking=False`` refresh bypasses the guard and
    enqueues a ``qemu_img_info_backing_chain`` task over the in-flight one; it
    must enqueue nothing and return ``None`` instead."""
    result, built = _run_refresh_on_busy_disk(_disk())

    size_reads = [k for k in built if k.get("task") == "qemu_img_info_backing_chain"]
    assert size_reads == [], "a size read was enqueued over a disk already busy"
    assert result is None, "the refresh returned a task id instead of yielding"
