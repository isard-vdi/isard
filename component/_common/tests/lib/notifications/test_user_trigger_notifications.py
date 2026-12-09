#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Unit tests for ``NotificationsProcessed.get_user_trigger_notifications``
and ``get_user_trigger_notifications_displays``.

The DB-facing collaborators (notification rows, templates, per-user
notification data, the user's language and the allowed filter) are
stubbed so the tests exercise the real resolution logic: template
resolution, the custom/compute/data branches, per-notification error
isolation and the ids handed to clients.
"""

from datetime import datetime

import pytest
import pytz
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.notifications import notifications as mod

EPOCH = datetime(1970, 1, 1, tzinfo=pytz.UTC)


def _template(title="Title", body="Body {name}", footer="Footer"):
    return {
        "id": "tmpl-1",
        "default": "en",
        "lang": {"en": {"title": title, "body": body, "footer": footer}},
    }


def _notification(**overrides):
    row = {
        "id": "n-1",
        "action_id": "custom",
        "display": ["modal"],
        "item_type": "user",
        "template_id": "tmpl-1",
        "force_accept": False,
        "order": 0,
        "enabled": True,
        "ignore_after": EPOCH,
        "keep_time": 0,
    }
    row.update(overrides)
    return row


@pytest.fixture
def stub(monkeypatch):
    """Stub every collaborator of the resolution path.

    ``state`` collects the notification-data side effects so a test can
    assert what was written, and lets a test preload rows.
    """
    state = {
        "rows": [],
        "templates": {"tmpl-1": _template()},
        "data": {},  # (user_id, status, notification_id) -> list of rows
        "added": [],
        "updated": [],
    }

    monkeypatch.setattr(
        mod.NotificationsProcessed,
        "get_item_notifications_by_trigger",
        classmethod(
            lambda cls, trigger, enabled=True, display=None: [
                row
                for row in state["rows"]
                if display is None or display in row["display"]
            ]
        ),
    )
    monkeypatch.setattr(
        mod.Alloweds, "is_allowed", classmethod(lambda cls, *a, **kw: True)
    )
    monkeypatch.setattr(
        mod.UsersProcessed,
        "get_user_language",
        classmethod(lambda cls, user_id: "en"),
    )

    def _get_template(cls, template_id):
        template = state["templates"].get(template_id)
        if template is None:
            raise Error("not_found", f"no template {template_id}")
        return template

    monkeypatch.setattr(
        mod.NotificationTemplatesProcessed,
        "get_notification_template",
        classmethod(_get_template),
    )
    monkeypatch.setattr(
        mod.NotificationsDataProcessed,
        "get_user_notifications_data",
        classmethod(
            lambda cls, user_id, status, notification_id, check_ignore_after=False: (
                state["data"].get((user_id, status, notification_id), [])
            )
        ),
    )

    def _add(cls, data):
        state["added"].append(data)
        return f"nd-{len(state['added'])}"

    monkeypatch.setattr(
        mod.NotificationsDataProcessed, "add_notification_data", classmethod(_add)
    )
    monkeypatch.setattr(
        mod.NotificationsDataProcessed,
        "update_notification_data",
        classmethod(lambda cls, data: state["updated"].append(data)),
    )
    return state


PAYLOAD = {"user_id": "u-1", "role_id": "user", "category_id": "c-1", "group_id": "g-1"}


class TestCustomWithCompute:
    """N12 — ``action_id == "custom"`` on a row that also carries a
    ``compute`` value must still resolve its template instead of
    raising ``UnboundLocalError`` (which surfaces as a 500 for the
    whole trigger/display response)."""

    def test_custom_notification_with_compute_is_rendered(self, stub):
        stub["rows"] = [_notification(compute="start_desktop_bastion")]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        entries = [entry for group in result.values() for entry in group.values()]
        assert len(entries) == 1
        assert entries[0]["notifications"][0]["vars"]["title"] == "Title"


class TestBranchesCharacterisation:
    """Pins the behaviour of the three resolution branches (custom,
    compute, data) so the error-isolation refactor cannot change it."""

    def test_custom_renders_the_template_and_records_the_user_as_notified(self, stub):
        stub["rows"] = [_notification()]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        entry = next(iter(result[0].values()))
        assert entry["notifications"] == [
            {"id": "nd-1", "vars": {"title": "Title", "body": "Body {name}"}}
        ]
        assert entry["template"] == _template()["lang"]["en"]
        assert len(stub["added"]) == 1
        assert stub["added"][0]["status"] == "notified"
        assert stub["added"][0]["user_id"] == "u-1"

    def test_custom_is_not_shown_again_once_notified(self, stub):
        stub["rows"] = [_notification()]
        stub["data"][("u-1", "notified", "n-1")] = [{"id": "nd-1"}]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert result == {}

    def test_data_branch_substitutes_the_row_vars_and_marks_it_notified(self, stub):
        stub["rows"] = [_notification(id="n-1", action_id="unused_desktops")]
        stub["data"][("u-1", "pending", "n-1")] = [
            {"id": "nd-9", "vars": {"name": "Web-lab"}}
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        entry = next(iter(result[0].values()))
        assert entry["notifications"] == [{"id": "nd-9", "text": "Body Web-lab"}]
        assert stub["updated"] == [
            {"id": "nd-9", "status": "notified", "notified_at": mock_any(stub)}
        ]

    def test_compute_branch_returns_what_the_compute_function_produced(
        self, stub, monkeypatch
    ):
        monkeypatch.setitem(
            mod.NotificationsProcessed.computed_functions_mapping,
            "start_desktop_bastion",
            lambda payload, notification, lang: [
                {"id": "c-1", "title": "Bastion", "body": "Careful"}
            ],
        )
        stub["rows"] = [
            _notification(
                id="n-c", action_id="bastion", compute="start_desktop_bastion"
            )
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        entry = next(iter(result[0].values()))
        assert entry["notifications"] == [
            {"id": "c-1", "title": "Bastion", "body": "Careful"}
        ]

    def test_an_expired_notification_is_skipped(self, stub):
        stub["rows"] = [
            _notification(ignore_after=datetime(2000, 1, 1, tzinfo=pytz.UTC))
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert result == {}

    def test_notifications_are_grouped_by_order(self, stub):
        stub["rows"] = [
            _notification(id="n-late", order=10),
            _notification(id="n-early", order=1),
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert sorted(result.keys()) == [1, 10]
        assert list(result[1]) == ["n-early"]
        assert list(result[10]) == ["n-late"]


class _AnyDatetime:
    def __eq__(self, other):
        return isinstance(other, datetime)


def mock_any(_stub):
    return _AnyDatetime()


def _titles(result):
    return [
        item["vars"]["title"]
        for group in result.values()
        for entry in group.values()
        for item in entry["notifications"]
    ]


class TestPerNotificationIsolation:
    """N04 — one misconfigured notification must not take the whole
    trigger/display response down with it. Both endpoints are on the
    login path, so a single bad row otherwise blanks (or 500s)
    notifications for every user in the installation."""

    def test_a_missing_template_does_not_hide_the_healthy_notifications(self, stub):
        stub["rows"] = [
            _notification(id="n-broken", template_id="gone", order=0),
            _notification(id="n-ok", order=1),
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert _titles(result) == ["Title"]

    def test_a_template_with_no_languages_does_not_hide_the_healthy_ones(self, stub):
        stub["templates"]["empty"] = {"id": "empty", "default": "en", "lang": {}}
        stub["rows"] = [
            _notification(id="n-empty", template_id="empty", order=0),
            _notification(id="n-ok", order=1),
        ]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert _titles(result) == ["Title"]

    def test_a_compute_notification_announces_its_display(self, stub, monkeypatch):
        """N16 — the displays endpoint only knew the custom and data
        branches, so a computed notification could never announce a
        display and never fired."""
        monkeypatch.setitem(
            mod.NotificationsProcessed.computed_functions_mapping,
            "start_desktop_bastion",
            lambda payload, notification, lang: [{"id": "c-1", "title": "Bastion"}],
        )
        stub["rows"] = [
            _notification(
                id="n-c", action_id="bastion", compute="start_desktop_bastion"
            )
        ]

        displays = mod.NotificationsProcessed.get_user_trigger_notifications_displays(
            PAYLOAD, "login"
        )

        assert displays == ["modal"]

    def test_a_compute_notification_with_nothing_to_show_announces_nothing(
        self, stub, monkeypatch
    ):
        monkeypatch.setitem(
            mod.NotificationsProcessed.computed_functions_mapping,
            "start_desktop_bastion",
            lambda payload, notification, lang: [],
        )
        stub["rows"] = [
            _notification(
                id="n-c", action_id="bastion", compute="start_desktop_bastion"
            )
        ]

        displays = mod.NotificationsProcessed.get_user_trigger_notifications_displays(
            PAYLOAD, "login"
        )

        assert displays == []

    def test_displays_survive_a_row_missing_its_fields(self, stub):
        broken = {"id": "n-broken", "display": ["modal"]}
        stub["rows"] = [broken, _notification(id="n-ok")]

        displays = mod.NotificationsProcessed.get_user_trigger_notifications_displays(
            PAYLOAD, "login"
        )

        assert displays == ["modal"]


class TestForceAcceptResolution:
    """A row carrying force_accept resolves and is shown; a row missing it is swallowed."""

    def test_a_row_carrying_force_accept_is_resolved_and_shown(self, stub):
        stub["rows"] = [_notification(force_accept=False)]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        entry = next(iter(result[0].values()))
        assert entry["force_accept"] is False

    def test_a_row_missing_force_accept_is_swallowed(self, stub):
        row = _notification()
        del row["force_accept"]
        stub["rows"] = [row]

        result = mod.NotificationsProcessed.get_user_trigger_notifications(
            PAYLOAD, "login", "modal"
        )

        assert result == {}
