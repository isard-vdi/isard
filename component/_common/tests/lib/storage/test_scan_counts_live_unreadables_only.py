# SPDX-License-Identifier: AGPL-3.0-or-later

"""An unreadable file the worker reports counts against a disk only when it is a live disk's."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from isardvdi_common.lib.storage.storage import StorageProcessed

LIVE = "11111111-1111-1111-1111-111111111111"
RECYCLED = "22222222-2222-2222-2222-222222222222"
NO_ROW = "33333333-3333-3333-3333-333333333333"
UNREADABLE = [
    f"/isard/groups/{LIVE}.qcow2",
    f"/isard/groups/{RECYCLED}.qcow2",
    f"/isard/groups/{NO_ROW}.qcow2",
    "/isard/groups/no-uuid-at-all.qcow2",
]


def _scan(statuses):
    task = MagicMock()
    task.job_status = "finished"
    task.result = {
        "dependents": [],
        "unreadable": list(UNREADABLE),
        "out_of_sight": [],
    }
    task_cls = MagicMock(return_value=task)
    task_cls.exists.return_value = True
    lookup = (
        MagicMock(side_effect=statuses)
        if isinstance(statuses, Exception)
        else MagicMock(return_value=statuses)
    )
    with patch("isardvdi_common.models.task.Task", task_cls), patch(
        "isardvdi_common.lib.queue_coverage.lane_shed_decision",
        return_value=("admit", {}),
    ), patch(
        "isardvdi_common.models.storage_pool.StoragePool.get_best_for_action",
        return_value=SimpleNamespace(id="pool-1"),
    ), patch(
        "isardvdi_common.models.storage_pool.StoragePool._pool_rows",
        return_value=[{"id": "pool-1", "mountpoint": "/isard", "enabled": True}],
    ), patch.object(
        StorageProcessed, "_storage_statuses", lookup, create=True
    ):
        return StorageProcessed.scan_on_disk_dependents("/isard/templates/b.qcow2")


def test_only_a_live_disk_s_unreadable_file_counts():
    result = _scan({LIVE: "ready", RECYCLED: "recycled"})
    assert result["ok"] is True
    assert result["unreadable"] == [f"/isard/groups/{LIVE}.qcow2"]


def test_every_unreadable_file_counts_when_the_rows_cannot_be_read():
    result = _scan(RuntimeError("database down"))
    assert result["unreadable"] == UNREADABLE


@pytest.mark.parametrize("status", ["deleted", "orphan", "broken_chain", "recycled"])
def test_a_disk_on_its_way_out_is_not_live(status):
    assert _scan({LIVE: status})["unreadable"] == []
