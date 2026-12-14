# SPDX-License-Identifier: AGPL-3.0-or-later

"""``Storage.create_task`` tells the worker when a write is on a desktop's own disk."""

from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.models.storage import Storage

PATH = "/isard/groups/u/disk-1.qcow2"
OTHER = "/isard/templates/t/base.qcow2"


def _disk(perms):
    disk = Storage.__new__(Storage)
    disk.__dict__.update({"id": "disk-1", "task": None, "perms": perms})
    return disk


def _domain(kind):
    domain = MagicMock()
    domain.kind = kind
    return domain


def _run(storage, kinds, **task):
    seen = {}

    def _task(*args, **kwargs):
        seen.update(kwargs)
        built = MagicMock()
        built.id = "job-1"
        return built

    with patch("isardvdi_common.models.storage.Task", side_effect=_task) as Task, patch(
        "isardvdi_common.models.storage.queue_coverage.enforce_shed"
    ), patch.object(Storage, "category", "cat-1"), patch.object(
        Storage, "path", PATH
    ), patch.object(
        Storage,
        "domains",
        new_callable=PropertyMock,
        return_value=[_domain(k) for k in kinds],
    ), patch.object(
        Storage, "__setattr__", lambda self, name, value: None
    ):
        Task.exists.return_value = False
        Task._redis = MagicMock()
        storage.create_task(user_id="u-1", queue="storage.pool.default", **task)
    return seen


def _resize(path):
    return {
        "task": "resize",
        "job_kwargs": {"kwargs": {"storage_path": path, "increment": 1}},
    }


def test_a_write_on_a_desktop_disk_is_marked():
    seen = _run(_disk(["r", "w"]), ["desktop"], **_resize(PATH))
    assert seen["job_kwargs"]["kwargs"]["desktop_disk"] is True


def test_a_dependent_write_on_the_same_disk_is_marked_too():
    seen = _run(
        _disk(["r", "w"]),
        ["desktop"],
        task="qemu_img_info",
        job_kwargs={"kwargs": {"storage_path": PATH}},
        dependents=[{"queue": "storage.pool.default", **_resize(PATH)}],
    )
    assert seen["dependents"][0]["job_kwargs"]["kwargs"]["desktop_disk"] is True
    assert "desktop_disk" not in seen["job_kwargs"]["kwargs"]


@pytest.mark.parametrize(
    "perms,kinds",
    [
        (["r"], ["template"]),
        (["r", "w"], ["template"]),
        (None, []),
        (["r"], []),
        (["r", "w"], []),
    ],
)
def test_a_template_or_base_disk_is_not_marked(perms, kinds):
    seen = _run(_disk(perms), kinds, **_resize(PATH))
    assert "desktop_disk" not in seen["job_kwargs"]["kwargs"]


def test_a_write_on_another_file_is_not_marked():
    seen = _run(_disk(["r", "w"]), ["desktop"], **_resize(OTHER))
    assert "desktop_disk" not in seen["job_kwargs"]["kwargs"]


def test_a_move_is_marked_by_its_origin():
    seen = _run(
        _disk(["r", "w"]),
        ["desktop"],
        task="move",
        job_kwargs={
            "kwargs": {
                "origin_path": PATH,
                "destination_path": "/isard/x/disk-1.qcow2",
                "method": "mv",
            }
        },
    )
    assert seen["job_kwargs"]["kwargs"]["desktop_disk"] is True


def test_a_new_file_is_never_marked():
    seen = _run(
        _disk(["r", "w"]),
        ["desktop"],
        task="convert",
        job_kwargs={
            "kwargs": {"source_disk_path": PATH, "dest_disk_path": PATH + ".new"}
        },
    )
    assert "desktop_disk" not in seen["job_kwargs"]["kwargs"]


def test_every_marked_task_names_its_target():
    assert set(disk_actions.WORKER_WRITE_TARGETS) == {
        "move",
        "move_delete",
        "delete",
        "qemu_img_check_repair",
        "virt_win_reg",
        "resize",
        "sparsify",
        "dig_holes",
        "disconnect",
    }


@pytest.mark.parametrize(
    "perms,kinds,expected",
    [
        (["r", "w"], ["desktop"], True),
        (["r", "w"], ["desktop", "desktop"], True),
        (["r", "w"], [], False),
        (["r", "w"], ["desktop", "template"], False),
        (["r", "w"], [None], False),
        (["r"], ["desktop"], False),
        (None, ["desktop"], False),
    ],
)
def test_what_a_desktop_disk_is(perms, kinds, expected):
    assert disk_actions.is_desktop_disk(perms, kinds) is expected
