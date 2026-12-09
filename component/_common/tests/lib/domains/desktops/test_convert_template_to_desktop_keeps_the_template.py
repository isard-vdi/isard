# SPDX-License-Identifier: AGPL-3.0-or-later

"""A template whose disk cannot move stays a template."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.domains.desktops import desktops as mod

DP = mod.DesktopsProcessed
ORIGINAL = {"id": "tpl-1", "kind": "template", "status": "Stopped"}


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _refused(code):
    return Error("precondition_required", "refused", description_code=code)


@pytest.fixture
def env(monkeypatch):
    disk = SimpleNamespace(
        id="disk-1",
        type="qcow2",
        directory_path_as_usage=lambda usage: f"/isard/{usage}s",
        rsync=MagicMock(name="rsync"),
        guard=MagicMock(name="guard"),
    )
    template = SimpleNamespace(
        id="tpl-1",
        user="owner",
        description="",
        storages=[disk],
        create_dict={"hardware": {"disks": [{"storage_id": "disk-1"}]}},
        xml="<domain/>",
        parents=[],
    )
    monkeypatch.setattr(
        mod, "TemplateToDesktop", lambda **d: SimpleNamespace(model_dump=lambda: d)
    )

    class FakeDomain:
        @staticmethod
        def exists(tid):
            return True

        def __new__(cls, tid):
            return template

    monkeypatch.setattr(mod, "Domain", FakeDomain)
    monkeypatch.setattr(
        mod.Helpers,
        "check_user_duplicated_domain_name",
        classmethod(lambda cls, *a, **k: None),
    )
    monkeypatch.setattr(
        mod.TemplatesProcessed, "is_duplicate", classmethod(lambda cls, tid: False)
    )
    monkeypatch.setattr(
        mod.RecycleBinHelpers,
        "get_template_dependant_recycle_bin_entries",
        classmethod(lambda cls, ids, field: []),
    )
    monkeypatch.setattr(
        DP, "new_from_template", classmethod(lambda cls, *a, **k: {"name": "d"})
    )
    monkeypatch.setattr(DP, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(DP), "_rdb_connection", property(lambda self: MagicMock(name="conn"))
    )
    domain_row = MagicMock(name="domain_row")
    domain_row.run.return_value = dict(ORIGINAL)
    table = MagicMock(name="domains")
    table.get.return_value = domain_row
    monkeypatch.setattr(mod.r, "table", lambda name: table)
    perms = []
    monkeypatch.setattr(
        mod.Storage,
        "update_document",
        classmethod(lambda cls, sid, data, **k: perms.append(data["perms"])),
    )
    return SimpleNamespace(disk=disk, row=domain_row, perms=perms)


def _convert():
    return DP.convert_template_to_desktop({"template_id": "tpl-1", "name": "d"})


def test_a_disk_the_guard_refuses_leaves_the_row_untouched(env):
    env.disk.guard.side_effect = _refused("storage_has_children")
    with pytest.raises(Error):
        _convert()
    env.disk.guard.assert_called_once_with("move")
    env.row.update.assert_not_called()
    assert env.perms == []
    env.disk.rsync.assert_not_called()


def test_a_move_refused_after_the_guard_puts_the_template_back(env):
    env.disk.rsync.side_effect = _refused("storage_has_children")
    with pytest.raises(Error):
        _convert()
    env.row.update.assert_called_once()
    env.row.replace.assert_called_once_with(ORIGINAL)
    assert env.perms == [["r", "w"], ["r"]]


def test_a_move_that_fails_otherwise_puts_the_template_back_too(env):
    env.disk.rsync.side_effect = RuntimeError("lane gone")
    with pytest.raises(Error) as excinfo:
        _convert()
    assert "unable_to_move_template_disk" in str(excinfo.value.__dict__)
    env.row.replace.assert_called_once_with(ORIGINAL)
    assert env.perms[-1] == ["r"]


def test_the_happy_path_keeps_the_desktop(env):
    _convert()
    env.row.replace.assert_not_called()
    assert env.perms == [["r", "w"]]
