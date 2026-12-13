# SPDX-License-Identifier: AGPL-3.0-or-later

"""A disk's on-disk children are asked of a worker that sees every enabled pool, or the answer is a refusal."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from isardvdi_common.lib.storage.storage import StorageProcessed

BASE = "/isard/templates/base.qcow2"
POOLS = [
    {"id": "local", "mountpoint": "/isard", "enabled": True},
    {"id": "nfs", "mountpoint": "/isard/storage_pools/nfs", "enabled": True},
    {"id": "old", "mountpoint": "/isard/storage_pools/old", "enabled": False},
]


def _scan(answers, rows=POOLS):
    """``answers`` maps a pool id to what its worker returns; returns the scan and the pools asked."""
    asked = []

    def ask(pool_id, path, priority, transitive, mountpoints, end):
        asked.append((pool_id, list(mountpoints)))
        return answers[pool_id]

    with patch(
        "isardvdi_common.models.storage_pool.StoragePool._pool_rows",
        return_value=rows,
    ), patch(
        "isardvdi_common.models.storage_pool.StoragePool.get_best_for_action",
        return_value=SimpleNamespace(id="local"),
    ), patch.object(
        StorageProcessed, "_ask_backing_dependents", side_effect=ask
    ), patch.object(
        StorageProcessed, "_live_unreadable", side_effect=lambda paths: paths
    ):
        return StorageProcessed.scan_on_disk_dependents(BASE), asked


def _answer(dependents=(), out_of_sight=()):
    return {
        "ok": True,
        "dependents": list(dependents),
        "unreadable": [],
        "out_of_sight": list(out_of_sight),
    }


def test_a_worker_that_sees_every_enabled_pool_answers_alone():
    result, asked = _scan({"local": _answer()})
    assert result["ok"] is True
    assert asked == [("local", ["/isard", "/isard/storage_pools/nfs"])]


def test_a_pool_the_first_worker_cannot_see_is_asked_of_its_own_worker():
    child = "/isard/storage_pools/nfs/groups/child.qcow2"
    result, asked = _scan(
        {
            "local": _answer(out_of_sight=["/isard/storage_pools/nfs"]),
            "nfs": _answer(dependents=[child]),
        }
    )
    assert result["ok"] is True
    assert result["dependents"] == [child]
    assert [pool for pool, _ in asked] == ["local", "nfs"]
    assert asked[1][1] == ["/isard/storage_pools/nfs"]


def test_a_pool_no_worker_can_see_refuses():
    result, _ = _scan(
        {
            "local": _answer(out_of_sight=["/isard/storage_pools/nfs"]),
            "nfs": _answer(out_of_sight=["/isard/storage_pools/nfs"]),
        }
    )
    assert result["ok"] is False
    assert result["reason"] == "pools_out_of_sight"


def test_a_pool_whose_worker_does_not_answer_refuses():
    result, _ = _scan(
        {
            "local": _answer(out_of_sight=["/isard/storage_pools/nfs"]),
            "nfs": {"ok": False, "reason": "timeout"},
        }
    )
    assert result["ok"] is False
    assert result["reason"] == "timeout"


def test_unreadable_pool_rows_refuse():
    result, asked = _scan({}, rows=None)
    assert result["ok"] is False
    assert result["reason"] == "pools_unknown"
    assert asked == []


def test_the_first_worker_is_asked_even_without_pool_rows():
    result, asked = _scan({"local": _answer()}, rows=[])
    assert result["ok"] is True
    assert [pool for pool, _ in asked] == ["local"]


def test_a_worker_that_does_not_report_what_it_sees_sees_nothing():
    task = MagicMock(job_status="finished")
    task.result = {"dependents": [], "unreadable": []}
    task_cls = MagicMock(return_value=task)
    task_cls.exists.return_value = True
    with patch("isardvdi_common.models.task.Task", task_cls), patch(
        "isardvdi_common.lib.queue_coverage.lane_shed_decision",
        return_value=("admit", {}),
    ):
        result = StorageProcessed._ask_backing_dependents(
            "local", BASE, "interactive", False, ["/isard"], float("inf")
        )
    assert result["out_of_sight"] == ["/isard"]
    sent = task_cls.call_args_list[0].kwargs["job_kwargs"]["kwargs"]
    assert sent == {"path": BASE, "transitive": False, "mountpoints": ["/isard"]}
