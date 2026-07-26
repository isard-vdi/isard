#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Unit tests for the bastion disclaimer compute function."""

import pytest
from isardvdi_common.lib.notifications import compute as mod

PAYLOAD = {"user_id": "u-1", "role_id": "user", "category_id": "c-1"}
NOTIFICATION = {"id": "n-bastion", "ignore_after": None}


@pytest.fixture
def stub(monkeypatch):
    state = {
        "desktop": {"desktop_id": "d-1", "desktop_name": "Web-lab"},
        "template": {
            "default": "en",
            "lang": {
                "en": {
                    "title": "Bastion enabled",
                    "body": "The desktop {desktop_name} has bastion enabled",
                    "footer": "Footer",
                }
            },
        },
        "data": [],
        "added": [],
        "updated": [],
    }

    monkeypatch.setattr(
        mod.Helpers, "can_use_bastion", classmethod(lambda cls, payload: True)
    )
    monkeypatch.setattr(
        mod.UsersProcessed,
        "get_user_last_started_desktop_log",
        classmethod(lambda cls, user_id: state["desktop"]),
    )
    monkeypatch.setattr(
        mod.Targets,
        "get_domain_target",
        classmethod(lambda cls, domain_id: {"http": {"enabled": True}}),
    )
    monkeypatch.setattr(
        mod.NotificationTemplatesProcessed,
        "get_notification_template_by_kind",
        classmethod(lambda cls, kind: state["template"]),
    )
    monkeypatch.setattr(
        mod.NotificationsDataProcessed,
        "get_user_notifications_data",
        classmethod(
            lambda cls, user_id, status, notification_id, check_ignore_after=False: (
                state["data"]
            )
        ),
    )

    def _add(cls, data):
        state["added"].append(data)
        state["data"] = [dict(data, id="nd-1")]
        return "nd-1"

    monkeypatch.setattr(
        mod.NotificationsDataProcessed, "add_notification_data", classmethod(_add)
    )
    monkeypatch.setattr(
        mod.NotificationsDataProcessed,
        "update_notification_data",
        classmethod(lambda cls, data: state["updated"].append(data)),
    )
    return state


def _notify(stub_state):
    return mod.NotificationsCompute.get_bastion_notification(
        PAYLOAD, NOTIFICATION, "en"
    )


class TestBastionDisclaimer:
    def test_it_names_the_desktop_that_was_just_started(self, stub):
        assert "Web-lab" in _notify(stub)["body"]

    def test_a_later_desktop_replaces_the_remembered_one(self, stub):
        """N17 — the stored vars were read back and reused, so every
        later start kept naming the first desktop the user ever ran."""
        _notify(stub)
        stub["desktop"] = {"desktop_id": "d-2", "desktop_name": "Exam-server"}

        notification = _notify(stub)

        assert "Exam-server" in notification["body"]
        assert "Web-lab" not in notification["body"]
        assert stub["updated"][-1]["vars"] == {"desktop_name": "Exam-server"}
        assert stub["updated"][-1]["item_id"] == "d-2"

    def test_an_unknown_placeholder_does_not_delete_the_disclaimer(self, stub):
        """N09 — raw str.format raised on any placeholder an admin added,
        and the blanket except turned that into "no notification", so the
        security disclaimer silently disappeared install-wide."""
        stub["template"]["lang"]["en"]["body"] = "Desktop {desktop_name} of {owner}"

        notification = _notify(stub)

        assert notification != {}
        assert "{owner}" in notification["body"]

    def test_the_notification_carries_its_data_id(self, stub):
        """N22 — every computed item shipped the same hard-coded id, so no
        client could address an individual notification."""
        assert _notify(stub)["id"] == "nd-1"
