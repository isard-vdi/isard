#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the notification-template language contract.

A template whose ``default`` language is missing breaks its consumers:
the disclaimer blocks login for every user whose language is not among
the survivors, and the status bar raises. Nothing stopped an admin from
producing that state.
"""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.notifications import notifications_templates as mod


@pytest.fixture
def stub(monkeypatch):
    state = {
        "template": {
            "id": "tmpl-1",
            "default": "en",
            "lang": {
                "en": {"title": "T", "body": "B", "footer": "F"},
                "ca": {"title": "T-ca", "body": "B-ca", "footer": "F-ca"},
            },
        },
        "replaced": [],
    }

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.NotificationTemplatesProcessed,
        "_rdb_context",
        classmethod(lambda cls: _Ctx()),
    )
    monkeypatch.setattr(
        type(mod.NotificationTemplatesProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(
        mod.NotificationTemplatesProcessed,
        "get_notification_template",
        classmethod(lambda cls, template_id: state["template"]),
    )
    monkeypatch.setattr(mod.r, "table", lambda name: MagicMock(name=f"table({name})"))
    monkeypatch.setattr(mod.r, "row", MagicMock(name="r.row"))
    return state


def _clear(language):
    return {"lang": {language: {"title": "", "body": "", "footer": ""}}}


class TestDisclaimerFallback:
    """A user whose language is absent must still get a disclaimer: the
    accept/reject buttons only render when one is returned, so a 404 here
    leaves the user unable to finish logging in."""

    @pytest.fixture
    def disclaimer(self, monkeypatch, stub):
        user = {"role": "user", "lang": "de", "provider": "local"}
        monkeypatch.setattr(
            mod.UserPolicies,
            "get_user_policy",
            classmethod(lambda cls, *a, **kw: {"template": "tmpl-1"}),
        )
        table = MagicMock(name="table")
        table.get.return_value.pluck.return_value.run.return_value = user
        table.get.return_value.run.return_value = stub["template"]
        monkeypatch.setattr(mod.r, "table", lambda name: table)
        return stub

    def test_an_unknown_language_falls_back_to_the_template_default(self, disclaimer):
        texts = mod.NotificationTemplatesProcessed.get_disclaimer_template("u-1")

        assert texts["title"] == "T"

    def test_an_orphaned_default_falls_back_to_an_available_language(self, disclaimer):
        disclaimer["template"]["default"] = "gone"

        texts = mod.NotificationTemplatesProcessed.get_disclaimer_template("u-1")

        assert texts["title"] in ("T", "T-ca")


class TestRemovingALanguage:
    def test_a_secondary_language_can_be_removed(self, stub):
        mod.NotificationTemplatesProcessed.update_notification_template(
            "tmpl-1", _clear("ca")
        )

    def test_the_default_language_cannot_be_removed(self, stub):
        with pytest.raises(Error) as raised:
            mod.NotificationTemplatesProcessed.update_notification_template(
                "tmpl-1", _clear("en")
            )

        assert raised.value.status_code == 400

    def test_the_last_language_cannot_be_removed(self, stub):
        stub["template"]["lang"] = {"ca": {"title": "T", "body": "B", "footer": "F"}}
        stub["template"]["default"] = "ca"

        with pytest.raises(Error) as raised:
            mod.NotificationTemplatesProcessed.update_notification_template(
                "tmpl-1", _clear("ca")
            )

        assert raised.value.status_code == 400
