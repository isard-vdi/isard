# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every RethinkDB client of the stack connects with the same arguments."""

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

VARIABLES = (
    "RETHINKDB_HOST",
    "RETHINKDB_PORT",
    "RETHINKDB_DB",
    "RETHINKDB_USER",
    "RETHINKDB_PASSWORD",
    "RETHINKDB_AUTH",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_the_defaults_are_what_every_client_used_before_credentials():
    assert rethink_connect_kwargs() == {
        "host": "isard-db",
        "port": 28015,
        "db": "isard",
        "user": "admin",
        "password": "",
    }


def test_every_argument_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("RETHINKDB_HOST", "db.example")
    monkeypatch.setenv("RETHINKDB_PORT", "28016")
    monkeypatch.setenv("RETHINKDB_DB", "other")
    monkeypatch.setenv("RETHINKDB_USER", "isard_apiv4")
    monkeypatch.setenv("RETHINKDB_PASSWORD", "service-password")

    assert rethink_connect_kwargs() == {
        "host": "db.example",
        "port": 28016,
        "db": "other",
        "user": "isard_apiv4",
        "password": "service-password",
    }


def test_the_legacy_auth_key_variable_still_gives_the_password(monkeypatch):
    monkeypatch.setenv("RETHINKDB_AUTH", "legacy-key")

    assert rethink_connect_kwargs()["password"] == "legacy-key"


def test_the_password_variable_wins_over_the_legacy_one(monkeypatch):
    monkeypatch.setenv("RETHINKDB_AUTH", "legacy-key")
    monkeypatch.setenv("RETHINKDB_PASSWORD", "service-password")

    assert rethink_connect_kwargs()["password"] == "service-password"


def test_the_caller_overrides_any_argument(monkeypatch):
    monkeypatch.setenv("RETHINKDB_PASSWORD", "service-password")

    kwargs = rethink_connect_kwargs(db=None, timeout=10, host="elsewhere")

    assert kwargs["db"] is None
    assert kwargs["timeout"] == 10
    assert kwargs["host"] == "elsewhere"
    assert kwargs["password"] == "service-password"


def test_the_driver_is_never_given_the_legacy_auth_key(monkeypatch):
    monkeypatch.setenv("RETHINKDB_AUTH", "legacy-key")

    assert "auth_key" not in rethink_connect_kwargs()
