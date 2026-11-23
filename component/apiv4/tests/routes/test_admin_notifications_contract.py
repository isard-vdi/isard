#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Contract tests for the admin notification CRUD.

These exercise the real service against the mock database — the existing
suite monkeypatches ``AdminNotificationService``, which is exactly what
let the create/update contract drift unnoticed.
"""

from datetime import datetime, timezone

import pytest
from rethinkdb_mock import MockThink
from tests.routes.factories import make_config, make_user
from tests.routes.helpers import MockJWT

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _notification(**overrides):
    row = {
        "id": "n-1",
        "name": "Scheduled maintenance",
        "description": "",
        "action_id": "custom",
        "trigger": "login",
        "display": ["fullpage"],
        "item_type": "user",
        "template_id": "tmpl-1",
        "order": 0,
        "enabled": True,
        "force_accept": False,
        "compute": None,
        "keep_time": 0,
        "ignore_after": EPOCH,
        "allowed": {
            "roles": ["manager"],
            "categories": False,
            "groups": False,
            "users": False,
        },
    }
    row.update(overrides)
    return row


@pytest.fixture
def admin_api(test_client_with_conn):
    """A caller bound to one persistent mock database, so a write made by
    one request is observable by the next one."""
    jwt = MockJWT(role_id="admin")
    tables = {
        "config": [make_config()],
        "categories": [{"id": "default"}],
        "users": [make_user(jwt=jwt, role_id="admin")],
        "notifications": [_notification()],
        "notifications_data": [],
    }
    mock_db = MockThink({"dbs": {"isard": {"tables": tables}}, "default": "isard"})

    with mock_db.connect() as conn:

        def call(url, method="GET", body=None):
            return test_client_with_conn(
                db_tables_data=tables,
                conn=conn,
                url=url,
                method=method,
                body=body or {},
                jwt=jwt,
            )

        yield call


def _stored(admin_api, notification_id="n-1"):
    response = admin_api(f"/admin/item/notification/{notification_id}")
    assert response.status_code == 200
    return response.json()


class TestIgnoreAfterRoundTrip:
    """N02 — the admin form round-trips ignore_after through browser-local
    time and the service re-parsed it as server-local, so the epoch-0
    "never expires" sentinel became a past timestamp and the notification
    was silently dead for every user."""

    def test_an_offset_qualified_timestamp_is_stored_as_utc(self, admin_api):
        response = admin_api(
            "/admin/item/notification/n-1",
            "PUT",
            {"ignore_after": "2026-08-01T00:00:00+02:00"},
        )

        assert response.status_code == 200
        assert datetime.fromisoformat(_stored(admin_api)["ignore_after"]) == datetime(
            2026, 7, 31, 22, 0, tzinfo=timezone.utc
        )

    def test_the_never_expires_sentinel_survives_a_round_trip(self, admin_api):
        response = admin_api(
            "/admin/item/notification/n-1",
            "PUT",
            {"ignore_after": "1970-01-01T00:00:00+00:00"},
        )

        assert response.status_code == 200
        assert datetime.fromisoformat(_stored(admin_api)["ignore_after"]) == EPOCH

    def test_a_malformed_timestamp_is_rejected_not_a_server_error(self, admin_api):
        response = admin_api(
            "/admin/item/notification/n-1", "PUT", {"ignore_after": "not-a-date"}
        )

        assert response.status_code == 400


class TestPartialUpdate:
    """N03 / N11 — every field is Optional so "omitted" and "explicitly
    null" were indistinguishable, and a partial ``allowed`` wiped the
    dimensions it did not mention."""

    def test_an_unrelated_edit_leaves_ignore_after_untouched(self, admin_api):
        admin_api(
            "/admin/item/notification/n-1",
            "PUT",
            {"ignore_after": "2030-01-01T00:00:00+00:00"},
        )

        response = admin_api("/admin/item/notification/n-1", "PUT", {"name": "Renamed"})

        assert response.status_code == 200
        stored = _stored(admin_api)
        assert stored["name"] == "Renamed"
        assert stored["ignore_after"].startswith("2030-01-01")

    def test_clearing_ignore_after_restores_the_never_expires_sentinel(self, admin_api):
        admin_api(
            "/admin/item/notification/n-1",
            "PUT",
            {"ignore_after": "2030-01-01T00:00:00+00:00"},
        )

        response = admin_api(
            "/admin/item/notification/n-1", "PUT", {"ignore_after": None}
        )

        assert response.status_code == 200
        assert datetime.fromisoformat(_stored(admin_api)["ignore_after"]) == EPOCH

    def test_a_partial_allowed_keeps_the_other_dimensions(self, admin_api):
        response = admin_api(
            "/admin/item/notification/n-1", "PUT", {"allowed": {"users": ["u-1"]}}
        )

        assert response.status_code == 200
        stored = _stored(admin_api)
        assert stored["allowed"]["roles"] == ["manager"]
        assert stored["allowed"]["users"] == ["u-1"]


class TestCreateContract:
    """N06 / N25 — create accepted a body with no required field at all,
    and always answered with an empty id."""

    def test_a_notification_without_its_required_fields_is_rejected(self, admin_api):
        response = admin_api(
            "/admin/item/notification", "POST", {"trigger": "login", "enabled": True}
        )

        assert response.status_code == 400

    def test_create_answers_with_the_generated_id(self, admin_api):
        response = admin_api(
            "/admin/item/notification",
            "POST",
            {
                "name": "New one",
                "trigger": "login",
                "display": ["fullpage"],
                "action_id": "custom",
                "item_type": "user",
                "order": 0,
                "template_id": "tmpl-1",
            },
        )

        assert response.status_code == 200
        new_id = response.json()["id"]
        assert new_id
        assert _stored(admin_api, new_id)["name"] == "New one"


class TestUnknownNotification:
    """N26 — an unknown id gave 500 on read and reported success on write."""

    def test_reading_an_unknown_notification_is_a_not_found(self, admin_api):
        assert admin_api("/admin/item/notification/nope").status_code == 404

    def test_updating_an_unknown_notification_is_a_not_found(self, admin_api):
        response = admin_api("/admin/item/notification/nope", "PUT", {"name": "x"})

        assert response.status_code == 404


class TestCreateForceAcceptContract:
    """Create must hand force_accept to the service even when the body omits it."""

    def test_a_create_without_force_accept_hands_false_to_the_service(
        self, monkeypatch, test_client
    ):
        captured = {}

        def _spy(data):
            captured["data"] = data
            return "n-new"

        monkeypatch.setattr(
            "api.routes.admin.notifications.AdminNotificationService.create_notification",
            staticmethod(_spy),
        )

        response = test_client(
            url="/admin/item/notification",
            method="POST",
            jwt=MockJWT(role_id="admin"),
            body={
                "trigger": "login",
                "display": ["fullpage"],
                "action_id": "custom",
                "item_type": "user",
                "order": 0,
            },
        )

        assert response.status_code == 200
        assert captured["data"].get("force_accept") is False


def _capture_update(monkeypatch):
    captured = {}

    def _spy(notification_id, data):
        captured["id"] = notification_id
        captured["data"] = data

    monkeypatch.setattr(
        "api.routes.admin.notifications.AdminNotificationService.update_notification",
        staticmethod(_spy),
    )
    return captured


class TestUpdateNullHandling:
    """Update drops nested and scalar nulls but still clears ignore_after with null."""

    def test_a_null_allowed_dimension_does_not_reach_the_service(
        self, monkeypatch, test_client
    ):
        captured = _capture_update(monkeypatch)

        response = test_client(
            url="/admin/item/notification/n-1",
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"allowed": {"roles": None, "users": ["u1"]}},
        )

        assert response.status_code == 200
        assert captured["data"] == {"allowed": {"users": ["u1"]}}

    def test_a_null_scalar_field_does_not_reach_the_service(
        self, monkeypatch, test_client
    ):
        captured = _capture_update(monkeypatch)

        response = test_client(
            url="/admin/item/notification/n-1",
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"name": None},
        )

        assert response.status_code == 200
        assert "name" not in captured["data"]

    def test_clearing_ignore_after_still_reaches_the_service_as_none(
        self, monkeypatch, test_client
    ):
        captured = _capture_update(monkeypatch)

        response = test_client(
            url="/admin/item/notification/n-1",
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"ignore_after": None},
        )

        assert response.status_code == 200
        assert "ignore_after" in captured["data"]
        assert captured["data"]["ignore_after"] is None
