# SPDX-License-Identifier: AGPL-3.0-or-later

"""Only a template's disk has derived disks, and the registry keeps it that way."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.models.storage import Storage

TEMPLATE = SimpleNamespace(kind="template", status="Stopped")
DESKTOP = SimpleNamespace(kind="desktop", status="Stopped")


def _code(excinfo):
    err = excinfo.value
    return getattr(err, "description_code", None) or (
        err.error.get("description_code")
        if isinstance(getattr(err, "error", None), dict)
        else None
    )


@pytest.mark.parametrize(
    "kinds, perms, expected",
    [
        (["template"], ["r"], True),
        ([], ["r"], True),
        (["template", "template"], ["r"], True),
        (["desktop"], ["r"], False),
        (["template", "desktop"], ["r"], False),
        (["template"], ["r", "w"], False),
        ([], ["r", "w"], False),
        (["template"], None, False),
    ],
)
def test_what_a_template_disk_is(kinds, perms, expected):
    assert disk_actions.is_template_disk(kinds, perms) is expected


@pytest.fixture
def rows(monkeypatch):
    """Storage rows by id, read by the real constructor; ``domains`` by id."""
    table, domains = {}, {}
    monkeypatch.setattr(Storage, "exists", classmethod(lambda cls, i: i in table))
    monkeypatch.setattr(
        Storage,
        "get",
        classmethod(lambda cls, i: dict(table[i]) if i in table else None),
    )
    monkeypatch.setattr(
        Storage, "domains", property(lambda self: list(domains.get(self.id, [])))
    )
    monkeypatch.setattr(Storage, "__setattr__", object.__setattr__)
    return SimpleNamespace(table=table, domains=domains)


def _parent(rows, perms, domains, status="ready"):
    rows.table["parent-1"] = {
        "id": "parent-1",
        "status": status,
        "perms": perms,
        "type": "qcow2",
        "directory_path": "/isard/groups",
    }
    rows.domains["parent-1"] = domains


class _Allocated(Exception):
    pass


@pytest.mark.parametrize(
    "perms, domains",
    [(["r", "w"], [DESKTOP]), (["r"], [DESKTOP]), (["r", "w"], [])],
    ids=["desktop disk", "desktop disk read-only", "writable unused disk"],
)
def test_create_new_storage_refuses_a_parent_that_is_not_a_template_disk(
    rows, perms, domains
):
    _parent(rows, perms, domains)
    with patch.object(Storage, "new_dict", side_effect=_Allocated) as new_dict:
        with pytest.raises(Error) as excinfo:
            Storage.create_new_storage("u-1", "desktop", "parent-1", None)
    assert _code(excinfo) == "storage_parent_not_template"
    new_dict.assert_not_called()


def test_create_new_storage_derives_from_a_template_disk(rows):
    _parent(rows, ["r"], [TEMPLATE])
    with patch.object(Storage, "new_dict", side_effect=_Allocated):
        with pytest.raises(_Allocated):
            Storage.create_new_storage("u-1", "desktop", "parent-1", None)


def test_a_parent_parked_while_the_child_row_was_inserted_drops_the_child(rows):
    """Deriving checks the parent, inserts the child and checks the parent again."""
    _parent(rows, ["r"], [TEMPLATE])
    child = MagicMock(id="child-1")

    def _insert(*a, **k):
        rows.table["parent-1"]["status"] = "maintenance"
        return child

    with (
        patch.object(Storage, "new_dict", side_effect=_insert),
        patch.object(Storage, "delete") as delete,
    ):
        with pytest.raises(Error) as excinfo:
            Storage.create_new_storage("u-1", "desktop", "parent-1", None)
    assert _code(excinfo) == "storage_not_ready"
    delete.assert_called_once_with("child-1")
    child.set_maintenance.assert_not_called()


def test_a_desktop_is_never_built_on_another_desktop_disk(rows):
    _parent(rows, ["r", "w"], [DESKTOP])
    disk = Storage.__new__(Storage)
    disk.__dict__.update({"id": "disk-1", "parent": "parent-1", "type": "qcow2"})
    with pytest.raises(Error) as excinfo:
        disk.enqueue_disk_creation_chain_for_domain("domain-1")
    assert _code(excinfo) == "storage_parent_not_template"


def test_every_derive_goes_through_one_check():
    import inspect

    for name in (
        "create_new_storage",
        "enqueue_disk_creation_chain_for_domain",
        "recreate",
    ):
        assert "refuse_derive()" in inspect.getsource(getattr(Storage, name)), name


def test_a_template_is_never_made_of_a_disk_with_children():
    refused = disk_actions.refusal(
        "template_from_desktop", status="ready", has_children=lambda: True
    )
    assert refused and refused[0] == "storage_has_children"
    assert (
        disk_actions.refusal(
            "template_from_desktop", status="ready", has_children=lambda: False
        )
        is None
    )


def test_a_child_derived_between_the_check_and_the_park_unparks_and_refuses(
    monkeypatch,
):
    answers = iter([[], ["child-1"]])
    monkeypatch.setattr(Storage, "__setattr__", object.__setattr__)
    monkeypatch.setattr(Storage, "domains", property(lambda self: []))
    monkeypatch.setattr(Storage, "children", property(lambda self: next(answers)))
    writes = []

    def _cas(doc_id, data, *, field, values, validate=True):
        writes.append((data["status"], tuple(values)))
        return True

    monkeypatch.setattr(Storage, "update_document_if", staticmethod(_cas))
    monkeypatch.setattr(Storage, "_update_cache", lambda self, **k: None)
    storage = Storage.__new__(Storage)
    storage.__dict__.update({"id": "s-1", "status": "ready", "perms": ["r"]})

    with pytest.raises(Error) as excinfo:
        storage.set_maintenance("sparsify")

    assert _code(excinfo) == "storage_has_children"
    assert writes == [("maintenance", ("ready",)), ("ready", ("maintenance",))]


def _bare_with_children(monkeypatch, children):
    monkeypatch.setattr(Storage, "__setattr__", object.__setattr__)
    monkeypatch.setattr(Storage, "domains", property(lambda self: []))
    monkeypatch.setattr(Storage, "children", property(lambda self: list(children)))
    storage = Storage.__new__(Storage)
    storage.__dict__.update(
        {
            "id": "a0a0a0a0-0000-0000-0000-000000000001",
            "status": "ready",
            "type": "qcow2",
            "directory_path": "/isard/templates",
            "perms": ["r"],
        }
    )
    return storage


def test_set_path_refuses_a_disk_with_children_before_it_writes_the_row(monkeypatch):
    storage = _bare_with_children(monkeypatch, ["child-1"])
    with (
        patch("rethinkdb.r") as rdb,
        patch.object(Storage, "_rdb_context"),
        patch.object(Storage, "create_task") as create_task,
    ):
        with pytest.raises(Error) as excinfo:
            storage.set_path("u-1", f"/isard/other/{storage.id}.qcow2")
    assert _code(excinfo) == "storage_has_children"
    rdb.table.assert_not_called()
    create_task.assert_not_called()


@pytest.mark.on_disk_guard
@pytest.mark.parametrize(
    "scan",
    [
        {"dependents": ["/isard/groups/c.qcow2"], "unreadable": [], "ok": True},
        {"dependents": [], "unreadable": ["/isard/groups/x.qcow2"], "ok": True},
        {"dependents": [], "unreadable": [], "ok": False, "reason": "timeout"},
    ],
    ids=["a child reads it", "unreadable candidate", "worker cannot say"],
)
def test_delete_path_refuses_when_the_path_it_deletes_backs_a_disk(monkeypatch, scan):
    from isardvdi_common.lib.storage.storage import StorageProcessed

    storage = _bare_with_children(monkeypatch, [])
    other = f"/isard/other/{storage.id}.qcow2"
    with (
        patch.object(
            StorageProcessed, "scan_on_disk_dependents", return_value=scan
        ) as scanned,
        patch.object(Storage, "set_maintenance") as park,
        patch.object(Storage, "create_task") as create_task,
    ):
        with pytest.raises(Error) as excinfo:
            storage.delete_path("u-1", other)
    assert _code(excinfo) == "storage_has_children"
    assert scanned.call_args.args[0] == other
    park.assert_not_called()
    create_task.assert_not_called()
