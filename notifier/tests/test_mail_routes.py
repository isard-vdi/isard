#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The mail routes must read the user through the generated client's model."""

import sys

import pytest


@pytest.fixture
def views():
    from notifier import app  # noqa: F401  (registers the routes)

    return sys.modules["notifier.views.views"]


class _User:
    """Shaped like ``AdminUserFullDataResponse``: attributes, no mapping API."""

    __slots__ = ("email",)

    def __init__(self, email):
        self.email = email


class _Task:
    id = "00000000-0000-4000-8000-000000000001"

    def __init__(self, *args, **kwargs):
        pass


@pytest.fixture
def client(views, monkeypatch):
    from notifier import app

    monkeypatch.setattr(views, "is_smtp_enabled", lambda: True)
    monkeypatch.setattr(views, "Task", _Task)
    monkeypatch.setattr(views, "render_template", lambda *a, **k: "<html></html>")
    monkeypatch.setattr(
        "isardvdi_common.helpers.token_flask.TokenFlask.get_header_jwt_payload",
        staticmethod(lambda *a, **k: {"role_id": "admin", "user_id": "u1"}),
    )
    app.config["TESTING"] = True
    return app.test_client()


def _post(client, email, views, monkeypatch):
    monkeypatch.setattr(views, "get_user", lambda user_id: _User(email))
    return client.post(
        "/notifier/mail",
        json={"user_id": "u1", "subject": "s", "text": "t"},
    )


class TestNotifyMail:
    def test_a_user_with_an_email_is_accepted(self, client, views, monkeypatch):
        resp = _post(client, "someone@example.org", views, monkeypatch)
        assert resp.status_code == 200

    def test_a_user_without_an_email_is_a_bad_request_not_a_crash(
        self, client, views, monkeypatch
    ):
        resp = _post(client, None, views, monkeypatch)
        assert resp.status_code == 400
