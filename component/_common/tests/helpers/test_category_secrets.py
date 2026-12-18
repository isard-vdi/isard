#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Category secrets are reduced to ``<key>_set`` flags without touching the source."""

import copy
import json

import pytest

LDAP_PASSWORD = "ldap-bind-marker"
GOOGLE_SECRET = "google-oauth-marker"
FUTURE_TOKEN = "future-token-marker"
CERTIFICATE = "custom-cert-and-key-marker"
SECRETS = (LDAP_PASSWORD, GOOGLE_SECRET, FUTURE_TOKEN, CERTIFICATE)


def category_row(category_id="cat-1"):
    """A category row carrying every kind of secret."""
    return {
        "id": category_id,
        "name": "Category",
        "authentication": {
            "local": {"disabled": False},
            "ldap": {
                "disabled": True,
                "ldap_config": {"host": "ldap.example.com", "password": LDAP_PASSWORD},
            },
            "google": {
                "disabled": True,
                "google_config": {
                    "client_id": "client",
                    "client_secret": GOOGLE_SECRET,
                    "token": FUTURE_TOKEN,
                },
            },
            "saml": {"disabled": True, "saml_config": {"password": ""}},
        },
        "branding": {
            "domain": {
                "enabled": True,
                "name": "brand.example.com",
                "certificate_source": "custom",
                "certificate_data": CERTIFICATE,
            },
            "logo": {"enabled": False},
        },
    }


def assert_no_secret(value):
    dumped = json.dumps(value)
    for secret in SECRETS:
        assert secret not in dumped


class TestRedactCategory:
    def test_secrets_become_flags(self):
        from isardvdi_common.helpers.category_secrets import redact_category

        out = redact_category(category_row())

        assert_no_secret(out)
        auth = out["authentication"]
        assert auth["ldap"]["ldap_config"] == {
            "host": "ldap.example.com",
            "password_set": True,
        }
        assert auth["google"]["google_config"]["client_secret_set"] is True
        assert auth["google"]["google_config"]["token_set"] is True
        assert auth["saml"]["saml_config"] == {"password_set": False}
        assert out["branding"]["domain"]["certificate_data_set"] is True
        assert "certificate_data" not in out["branding"]["domain"]
        assert out["branding"]["domain"]["name"] == "brand.example.com"

    def test_source_row_is_not_mutated(self):
        from isardvdi_common.helpers.category_secrets import redact_category

        row = category_row()
        original = copy.deepcopy(row)

        redact_category(row)

        assert row == original

    def test_rows_without_secrets_pass_through(self):
        from isardvdi_common.helpers.category_secrets import redact_categories

        rows = [{"id": "a", "name": "A"}, {"id": "b", "authentication": None}]

        assert redact_categories(rows) == rows
        assert redact_categories(None) is None

    @pytest.mark.parametrize(
        "key",
        ["password", "client_secret", "secret", "private_key", "key_data", "token"],
    )
    def test_every_provider_secret_key_is_redacted(self, key):
        from isardvdi_common.helpers.category_secrets import redact_authentication

        out = redact_authentication({"ldap": {"ldap_config": {key: "x-marker"}}})

        assert out == {"ldap": {"ldap_config": {f"{key}_set": True}}}

    def test_secret_paths_cover_every_stored_secret(self):
        from isardvdi_common.helpers.category_secrets import category_secret_paths

        paths = category_secret_paths()

        assert ["authentication", "ldap", "ldap_config", "password"] in paths
        assert ["authentication", "google", "google_config", "client_secret"] in paths
        assert ["branding", "domain", "certificate_data"] in paths


class _Ctx:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestRecycleBinEntryHidesCategorySecrets:
    @pytest.fixture
    def stored(self, monkeypatch):
        from isardvdi_common.helpers import recycle_bin as rb_mod

        monkeypatch.setattr(rb_mod.RethinkSharedConnection, "_rdb_context", _Ctx)
        rb_mod.Helpers.clear_get_cache()
        entry = {
            "id": "rb-1",
            "status": "recycled",
            "categories": [category_row()],
            "users": [],
            "groups": [],
            "desktops": [],
            "templates": [],
            "deployments": [],
            "storages": [],
        }
        table = rb_mod.r.table

        def _table(name):
            return _Table(entry) if name == "recycle_bin" else table(name)

        monkeypatch.setattr(rb_mod.r, "table", _table)
        yield rb_mod, entry
        rb_mod.Helpers.clear_get_cache()

    def test_response_carries_flags_not_secrets(self, stored):
        rb_mod, _ = stored

        result = rb_mod.Helpers.get(recycle_bin_id="rb-1")

        assert_no_secret(result)
        category = result["categories"][0]
        assert category["authentication"]["ldap"]["ldap_config"]["password_set"]
        assert category["branding"]["domain"]["certificate_data_set"] is True

    def test_stored_entry_keeps_its_secrets_for_restore(self, stored):
        rb_mod, entry = stored
        original = copy.deepcopy(entry)

        rb_mod.Helpers.get(recycle_bin_id="rb-1")

        assert entry == original


class _Table:
    """``r.table(...).get(id).run(conn)`` answering a fresh copy, like the driver."""

    def __init__(self, row):
        self._row = row

    def get(self, _id):
        return self

    def run(self, _conn):
        return copy.deepcopy(self._row)
