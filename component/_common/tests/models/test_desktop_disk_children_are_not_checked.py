# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop's disk is never checked for children."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.storage.storage import StorageProcessed
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.storage_pool import StoragePool

pytestmark = pytest.mark.on_disk_guard

DESKTOP = SimpleNamespace(id="d-1", kind="desktop", status="Stopped")
TEMPLATE = SimpleNamespace(id="t-1", kind="template", status="Stopped")
HEADER_CHILD = {
    "dependents": ["/isard/groups/c.qcow2"],
    "unreadable": [],
    "ok": True,
    "reason": None,
}


def _disk(monkeypatch, perms, domains, children):
    monkeypatch.setattr(Storage, "__setattr__", object.__setattr__)
    monkeypatch.setattr(Storage, "domains", property(lambda self: list(domains)))
    monkeypatch.setattr(Storage, "children", property(lambda self: list(children)))
    monkeypatch.setattr(
        Storage, "get_children", lambda self, ids, include_deleted=False: children
    )
    storage = Storage.__new__(Storage)
    storage.__dict__.update(
        {
            "id": "s-1",
            "status": "ready",
            "perms": perms,
            "directory_path": "/isard/groups",
            "type": "qcow2",
            "parent": "base-1",
        }
    )
    return storage


@pytest.fixture
def scan():
    mock = MagicMock(return_value=HEADER_CHILD)
    with patch.object(StorageProcessed, "scan_on_disk_dependents", mock, create=True):
        yield mock


WRITES = ["sparsify", "move", "delete", "virt_win_reg", "resize", "disconnect"]


@pytest.mark.parametrize("action", WRITES)
def test_a_desktop_disk_with_children_is_written(action, monkeypatch, scan):
    disk = _disk(monkeypatch, ["r", "w"], [DESKTOP], children=["child-1"])
    assert disk._refusal(action, "ready") is None
    scan.assert_not_called()


@pytest.mark.parametrize("action", WRITES)
def test_a_writable_row_no_domain_uses_is_refused_with_a_child(
    action, monkeypatch, scan
):
    disk = _disk(monkeypatch, ["r", "w"], [], children=["child-1"])
    assert disk._refusal(action, "ready")[0] == "storage_has_children"


def test_a_template_of_a_desktop_does_not_count_its_children(monkeypatch, scan):
    disk = _disk(monkeypatch, ["r", "w"], [DESKTOP], children=["child-1"])
    assert disk._refusal("template_from_desktop", "ready") is None
    scan.assert_not_called()


def test_a_template_of_a_desktop_reads_no_header(monkeypatch, scan):
    disk = _disk(monkeypatch, ["r", "w"], [DESKTOP], children=[])
    assert disk._refusal("template_from_desktop", "ready") is None
    scan.assert_not_called()


@pytest.mark.parametrize("action", ["sparsify", "move", "virt_win_reg"])
def test_a_template_disk_still_finds_its_header_children(action, monkeypatch, scan):
    disk = _disk(monkeypatch, ["r"], [TEMPLATE], children=[])
    assert disk._refusal(action, "ready")[0] == "storage_has_children"
    scan.assert_called()


def test_a_disk_with_no_row_perms_is_still_checked(monkeypatch, scan):
    disk = _disk(monkeypatch, None, [], children=[])
    assert disk._refusal("move", "ready")[0] == "storage_has_children"


class _Parked(Exception):
    pass


def test_a_desktop_disk_with_dependents_is_resized(monkeypatch):
    disk = _disk(monkeypatch, ["r", "w"], [DESKTOP], children=["child-1"])
    monkeypatch.setattr(Storage, "dependents", lambda self, **k: ["child-1"])
    monkeypatch.setattr(
        StoragePool,
        "get_best_for_action",
        classmethod(lambda cls, *a, **k: SimpleNamespace(id="pool-1")),
    )
    monkeypatch.setattr(
        Storage, "set_maintenance", MagicMock(side_effect=_Parked("parked"))
    )
    with pytest.raises(_Parked):
        disk.increase_size("admin", 1)


def test_a_writable_row_no_domain_uses_is_not_resized_with_dependents(monkeypatch):
    disk = _disk(monkeypatch, ["r", "w"], [], children=["child-1"])
    monkeypatch.setattr(Storage, "dependents", lambda self, **k: ["child-1"])
    monkeypatch.setattr(Storage, "set_maintenance", MagicMock())
    with pytest.raises(Error) as excinfo:
        disk.increase_size("admin", 1)
    assert excinfo.value.error["description_code"] == "storage_has_dependents"
    Storage.set_maintenance.assert_not_called()


def test_parking_a_desktop_disk_does_not_look_for_children_again(monkeypatch):
    disk = _disk(monkeypatch, ["r", "w"], [DESKTOP], children=["child-1"])
    monkeypatch.setattr(Storage, "_refusal", lambda self, *a, **k: None)
    monkeypatch.setattr(
        Storage, "update_document_if", classmethod(lambda cls, *a, **k: True)
    )
    monkeypatch.setattr(Storage, "_update_cache", lambda self, **k: None)
    monkeypatch.setattr(Storage, "_unpark", MagicMock())
    try:
        disk.set_maintenance("sparsify")
    except Exception as exc:
        assert "storage_has_children" not in str(exc), exc
    Storage._unpark.assert_not_called()
