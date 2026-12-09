# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop starts only on disks that are not a template's; an admin's XML disks are the admin's call."""

from types import SimpleNamespace

from isardvdi_common.models.domain import Domain

OWN = "/isard/groups/a/b/c/d-1.qcow2"


def _desktop(monkeypatch, sharers=()):
    disk = SimpleNamespace(
        id="d-1",
        path=OWN,
        domains=[SimpleNamespace(kind="desktop")] + list(sharers),
    )
    monkeypatch.setattr(Domain, "storages", property(lambda self: [disk]))
    return Domain.__new__(Domain)


def test_a_desktop_on_its_own_disk_starts(monkeypatch):
    assert _desktop(monkeypatch).start_refusal() is None


def test_a_disk_with_children_is_not_asked_for_them(monkeypatch):
    disk = SimpleNamespace(
        id="d-1", path=OWN, domains=[SimpleNamespace(kind="desktop")]
    )
    monkeypatch.setattr(Domain, "storages", property(lambda self: [disk]))
    assert Domain.__new__(Domain).start_refusal() is None


def test_a_disk_shared_with_a_template_does_not_start(monkeypatch):
    refused = _desktop(
        monkeypatch, sharers=[SimpleNamespace(kind="template")]
    ).start_refusal()
    assert refused[0] == "desktop_disk_not_its_own"
