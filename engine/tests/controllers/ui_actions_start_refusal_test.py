"""Every start goes through start_domain_from_xml, which refuses a desktop off its own disks."""

import sys
from unittest.mock import MagicMock

import pytest

_rethinkdb_stubs = {
    name: sys.modules.pop(name)
    for name in list(sys.modules)
    if name == "rethinkdb" or name.startswith("rethinkdb.")
}
try:
    import engine.controllers.ui_actions as ui
finally:
    sys.modules.update(_rethinkdb_stubs)

for _name in ("log", "logs"):
    if not hasattr(ui, _name):
        setattr(ui, _name, MagicMock(name=f"ui_actions.{_name}"))


class _Placed(Exception):
    pass


@pytest.fixture
def start(monkeypatch):
    def _run(refusal):
        written = {}
        domain_cls = MagicMock()
        domain_cls.exists.return_value = True
        domain_cls.return_value.start_refusal.return_value = refusal
        monkeypatch.setattr(ui, "Domain", domain_cls)
        monkeypatch.setattr(
            ui,
            "update_domain_status",
            lambda status, domain_id, detail=None, **k: written.update(
                status=status, detail=detail
            ),
        )
        monkeypatch.setattr(ui, "vcpus_from_xml", MagicMock(side_effect=_Placed))
        actions = ui.UiActions.__new__(ui.UiActions)
        actions.manager = MagicMock()
        actions.manager.pools = {"default": MagicMock()}
        try:
            result = actions.start_domain_from_xml("<domain/>", "desktop-1")
        except _Placed:
            result = "placement"
        domain_cls.return_value.start_refusal.assert_called_once_with()
        return result, written

    return _run


def test_a_desktop_off_its_own_disks_is_failed_before_any_placement(start):
    result, written = start(
        ("desktop_disk_not_its_own", "Desktop disk s-1 is also a template's disk")
    )
    assert result is False
    assert written == {
        "status": "Failed",
        "detail": "Desktop disk s-1 is also a template's disk",
    }


def test_a_desktop_on_its_own_disks_goes_on_to_placement(start):
    result, written = start(None)
    assert result == "placement"
    assert written == {}
