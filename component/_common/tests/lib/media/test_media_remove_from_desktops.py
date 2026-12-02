# SPDX-License-Identifier: AGPL-3.0-or-later

"""``MediaProcessed.remove_from_desktops`` stops and updates the desktops that carried the media."""

import pytest
from isardvdi_common.lib.media import media as mod


class FakeDomains:
    def __init__(self, domains):
        self.domains = domains

    def carrying(self, media_id):
        return [
            {"id": d["id"], "status": d["status"], "kind": d["kind"]}
            for d in self.domains
            if media_id in d["isos"] + d["floppies"]
        ]

    def detach(self, table, item):
        for d in self.domains:
            d["isos"] = [m for m in d["isos"] if m != item["id"]]
            d["floppies"] = [m for m in d["floppies"] if m != item["id"]]


class SpyDesktopEvents:
    stopped = []
    updated = []

    @classmethod
    def desktop_stop(cls, desktop_id, force=False, wait_seconds=0):
        cls.stopped.append(desktop_id)

    @classmethod
    def desktop_updating(cls, desktop_id):
        cls.updated.append(desktop_id)


@pytest.fixture
def domains(monkeypatch):
    fake = FakeDomains(
        [
            {
                "id": "iso-started",
                "kind": "desktop",
                "status": "Started",
                "isos": ["m1"],
                "floppies": [],
            },
            {
                "id": "floppy-stopped",
                "kind": "desktop",
                "status": "Stopped",
                "isos": [],
                "floppies": ["m1"],
            },
            {
                "id": "floppy-template",
                "kind": "template",
                "status": "Stopped",
                "isos": [],
                "floppies": ["m1"],
            },
            {
                "id": "unrelated",
                "kind": "desktop",
                "status": "Started",
                "isos": ["m2"],
                "floppies": ["m3"],
            },
        ]
    )
    monkeypatch.setattr(
        mod.MediaProcessed, "get_desktops_with_media", staticmethod(fake.carrying)
    )
    monkeypatch.setattr(
        mod.DomainsProcessed,
        "unassign_resource_from_desktops_and_deployments",
        staticmethod(fake.detach),
    )
    monkeypatch.setattr(SpyDesktopEvents, "stopped", [])
    monkeypatch.setattr(SpyDesktopEvents, "updated", [])
    monkeypatch.setattr(mod, "DesktopEvents", SpyDesktopEvents)
    return fake


def test_remove_from_desktops_updates_every_domain_that_carried_the_media(domains):
    mod.MediaProcessed.remove_from_desktops("m1")

    assert sorted(SpyDesktopEvents.updated) == [
        "floppy-stopped",
        "floppy-template",
        "iso-started",
    ]


def test_remove_from_desktops_stops_only_the_running_ones_that_carried_it(domains):
    mod.MediaProcessed.remove_from_desktops("m1")

    assert SpyDesktopEvents.stopped == ["iso-started"]
