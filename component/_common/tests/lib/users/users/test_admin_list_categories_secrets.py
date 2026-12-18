#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``UsersProcessed.admin_list_categories`` never hands out category secrets."""

import copy
import json

import pytest

LDAP_PASSWORD = "ldap-bind-marker"
GOOGLE_SECRET = "google-oauth-marker"
CERTIFICATE = "custom-cert-and-key-marker"


def _row(category_id):
    return {
        "id": category_id,
        "name": category_id,
        "authentication": {
            "ldap": {"ldap_config": {"name": "Directory", "password": LDAP_PASSWORD}},
            "google": {"google_config": {"client_secret": GOOGLE_SECRET}},
        },
        "branding": {"domain": {"enabled": True, "certificate_data": CERTIFICATE}},
    }


class _Query:
    """Any chained ReQL call answers itself; ``run`` returns a fresh copy."""

    def __init__(self, rows):
        self._rows = rows

    def run(self, _conn):
        return copy.deepcopy(self._rows)

    def __getattr__(self, _name):
        return lambda *args, **kwargs: self

    def __truediv__(self, _other):
        return self


@pytest.fixture
def processed(monkeypatch):
    from isardvdi_common.lib.users.users import user as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        mod.UsersProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.UsersProcessed), "_rdb_connection", property(lambda self: None)
    )
    rows = [_row("cat-1"), _row("cat-2")]
    monkeypatch.setattr(mod.r, "table", lambda name: _Query(rows))
    return mod.UsersProcessed


@pytest.mark.parametrize("nav", ["management", "quotas_limits"])
@pytest.mark.parametrize("category_id", [False, "cat-1"])
def test_secrets_become_flags(processed, nav, category_id):
    result = processed.admin_list_categories(nav, category_id)

    dumped = json.dumps(result)
    for secret in (LDAP_PASSWORD, GOOGLE_SECRET, CERTIFICATE):
        assert secret not in dumped
    ldap_config = result[0]["authentication"]["ldap"]["ldap_config"]
    assert ldap_config == {"name": "Directory", "password_set": True}
    google_config = result[0]["authentication"]["google"]["google_config"]
    assert google_config == {"client_secret_set": True}
    assert result[0]["branding"]["domain"]["certificate_data_set"] is True
