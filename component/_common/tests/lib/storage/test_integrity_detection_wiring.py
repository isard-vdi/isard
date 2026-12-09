# SPDX-License-Identifier: AGPL-3.0-or-later

"""run_integrity_detection feeds the desktop-with-children and base-touched levels."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from isardvdi_common.lib.storage import storage as storage_module
from isardvdi_common.lib.storage.storage import StorageProcessed

BASE = "11111111-1111-1111-1111-111111111111"
CHILD = "22222222-2222-2222-2222-222222222222"
POOL = "/isard/pool"


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def run(self, _conn):
        return self.rows


def _fake_r(tables):
    return SimpleNamespace(
        table=lambda name: _Query(tables[name]),
        args=lambda x: x,
    )


def _entry(uuid, mtime, backing=None):
    return {
        "uuid": uuid,
        "size": 1,
        "mtime": mtime,
        "readable": True,
        "backing_raw": f"{POOL}/{backing}.qcow2" if backing else None,
        "backing_path": f"{POOL}/{backing}.qcow2" if backing else None,
        "backing_uuid": backing,
    }


def _run(domains, index):
    tables = {
        "storage": [
            {
                "id": BASE,
                "status": "ready",
                "user_id": "u",
                "directory_path": POOL,
                "type": "qcow2",
                "parent": None,
                "status_logs": [{"time": 100}],
            },
            {
                "id": CHILD,
                "status": "ready",
                "user_id": "u",
                "directory_path": POOL,
                "type": "qcow2",
                "parent": BASE,
                "status_logs": [{"time": 1000}],
            },
        ],
        "users": ["u"],
        "domains": domains,
    }
    pool = SimpleNamespace(mountpoint=POOL, enabled=True)
    with patch.object(storage_module, "r", _fake_r(tables)), patch.object(
        StorageProcessed, "_rdb_context", classmethod(lambda cls: nullcontext())
    ), patch.object(
        type(StorageProcessed), "_rdb_connection", property(lambda cls: None)
    ), patch.object(
        StorageProcessed,
        "scan_pools",
        classmethod(lambda cls, **k: (index, [], True, [])),
    ), patch.object(
        storage_module.StoragePool, "get_all", return_value=[pool]
    ), patch.object(
        storage_module.Storage, "flag_pending"
    ) as flag:
        result = StorageProcessed.run_integrity_detection()
    return result, flag


def _disks(*ids):
    return [{"create_dict": {"hardware": {"disks": [{"storage_id": i} for i in ids]}}}]


def test_a_desktop_disk_with_a_child_is_flagged_for_review():
    index = {
        f"{POOL}/{BASE}.qcow2": _entry(BASE, 50),
        f"{POOL}/{CHILD}.qcow2": _entry(CHILD, 50, BASE),
    }
    result, flag = _run(_disks(BASE), index)
    flagged = {(c.args[0], c.args[1]) for c in flag.call_args_list}
    assert (BASE, "review_dependents") in flagged


def test_a_base_modified_after_its_child_is_flagged_for_review():
    index = {
        f"{POOL}/{BASE}.qcow2": _entry(BASE, 99999),
        f"{POOL}/{CHILD}.qcow2": _entry(CHILD, 50, BASE),
    }
    result, flag = _run([], index)
    assert [(c.args[0], c.args[1]) for c in flag.call_args_list] == [
        (BASE, "review_dependents")
    ]


def test_a_quiet_template_chain_flags_nothing():
    index = {
        f"{POOL}/{BASE}.qcow2": _entry(BASE, 50),
        f"{POOL}/{CHILD}.qcow2": _entry(CHILD, 50, BASE),
    }
    result, flag = _run(_disks(CHILD), index)
    assert result["findings"] == []
    flag.assert_not_called()
