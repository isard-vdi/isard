#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The generic table listings never hand out category secrets, whatever the pluck."""

import copy
import json

import pytest

LDAP_PASSWORD = "ldap-bind-marker"
GOOGLE_SECRET = "google-oauth-marker"
CERTIFICATE = "custom-cert-and-key-marker"


def category_row(category_id="cat-1"):
    """A category row carrying every kind of secret."""
    return {
        "id": category_id,
        "authentication": {
            "ldap": {"ldap_config": {"password": LDAP_PASSWORD}},
            "google": {"google_config": {"client_secret": GOOGLE_SECRET}},
        },
        "branding": {"domain": {"enabled": True, "certificate_data": CERTIFICATE}},
    }


def assert_no_secret(value):
    dumped = json.dumps(value)
    for secret in (LDAP_PASSWORD, GOOGLE_SECRET, CERTIFICATE):
        assert secret not in dumped


class _Query:
    """Any chained ReQL call answers itself; ``run`` returns a fresh copy."""

    def __init__(self, rows):
        self._rows = rows

    def run(self, _conn):
        return copy.deepcopy(self._rows)

    def __getattr__(self, _name):
        return lambda *args, **kwargs: self


@pytest.fixture
def api_admin(monkeypatch):
    from isardvdi_common.lib import api_admin as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.ApiAdmin, "_validate_table", classmethod(lambda cls, t: None)
    )
    monkeypatch.setattr(mod.ApiAdmin, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(mod.ApiAdmin), "_rdb_connection", property(lambda self: None)
    )
    rows = {}
    monkeypatch.setattr(mod.r, "table", lambda name: _Query(rows[name]))
    mod.ApiAdmin.clear_admin_table_list_cache()
    yield mod, rows
    mod.ApiAdmin.clear_admin_table_list_cache()


def test_admin_listing_returns_flags(api_admin):
    mod, rows = api_admin
    rows["categories"] = [category_row("cat-1"), category_row("cat-2")]

    result = mod.ApiAdmin.admin_table_list("categories")

    assert_no_secret(result)
    assert result[0]["authentication"]["ldap"]["ldap_config"]["password_set"]
    assert result[1]["branding"]["domain"]["certificate_data_set"] is True


def test_admin_listing_cache_holds_no_secret(api_admin):
    mod, rows = api_admin
    rows["categories"] = [category_row()]

    mod.ApiAdmin.admin_table_list("categories")

    cached = [mod._admin_table_list_cache[key] for key in mod._admin_table_list_cache]
    assert cached
    assert_no_secret(cached)


def test_admin_single_category_returns_flags(api_admin):
    mod, rows = api_admin
    rows["categories"] = category_row()

    result = mod.ApiAdmin.admin_table_list("categories", id="cat-1")

    assert_no_secret(result)
    assert result["branding"]["domain"]["certificate_data_set"] is True


def test_admin_pluck_of_the_certificate_returns_the_flag(api_admin):
    mod, rows = api_admin
    rows["categories"] = [
        {"id": "cat-1", "branding": {"domain": {"certificate_data": CERTIFICATE}}}
    ]

    result = mod.ApiAdmin.admin_table_list(
        "categories", pluck={"branding": {"domain": "certificate_data"}}
    )

    assert_no_secret(result)
    assert result == [
        {"id": "cat-1", "branding": {"domain": {"certificate_data_set": True}}}
    ]


def test_manager_own_category_returns_flags(api_admin):
    mod, rows = api_admin
    rows["categories"] = category_row()

    result = mod.ApiAdmin.manager_table_list("categories", "cat-1", id="cat-1")

    assert_no_secret(result)
    assert result["authentication"]["google"]["google_config"]["client_secret_set"]


def test_recycle_bin_listing_hides_category_secrets(api_admin):
    mod, rows = api_admin
    stored = [{"id": "rb-1", "categories": [category_row()]}]
    rows["recycle_bin"] = stored

    result = mod.ApiAdmin.admin_table_list("recycle_bin")

    assert_no_secret(result)
    assert "password_set" in json.dumps(result)
    stored_ldap = stored[0]["categories"][0]["authentication"]["ldap"]
    assert stored_ldap["ldap_config"]["password"] == LDAP_PASSWORD
