# SPDX-License-Identifier: AGPL-3.0-or-later

"""Category secrets never leave the API: they come back as ``<key>_set`` flags."""

import copy
import json

import pytest
from rethinkdb import r
from rethinkdb_mock import MockThink
from tests.routes.factories import make_category, make_config
from tests.routes.helpers import MockJWT

LDAP_PASSWORD = "ldap-bind-marker"
GOOGLE_SECRET = "google-oauth-marker"
CERTIFICATE = "custom-cert-and-key-marker"
NEW_CERTIFICATE = "replacement-cert-and-key-marker"
SECRETS = (LDAP_PASSWORD, GOOGLE_SECRET, CERTIFICATE)

_AUTH = {
    "local": {
        "config_source": "global",
        "disabled": False,
        "email_domain_restriction": {"enabled": False, "allowed": []},
    },
    "ldap": {
        "config_source": "custom",
        "disabled": True,
        "email_domain_restriction": {"enabled": False, "allowed": []},
        "ldap_config": {"name": "Directory", "password": LDAP_PASSWORD},
    },
    "google": {
        "config_source": "custom",
        "disabled": True,
        "email_domain_restriction": {"enabled": False, "allowed": []},
        "google_config": {"client_id": "client", "client_secret": GOOGLE_SECRET},
    },
}

_BRANDING = {
    "domain": {
        "enabled": True,
        "name": "brand.example.com",
        "certificate_source": "custom",
        "certificate_data": CERTIFICATE,
    },
    "logo": {"enabled": False},
}

_PERMS = {"authentication": True, "branding": True, "login_notification": True}


def _tables(branding=None):
    return {
        "config": [make_config()],
        "categories": [
            make_category(branding={"domain": {"enabled": False, "name": ""}}),
            make_category(
                id="test-cat",
                name="Test Category",
                uid="test-cat",
                custom_url_name="test_cat",
                authentication=copy.deepcopy(_AUTH),
                branding=copy.deepcopy(_BRANDING if branding is None else branding),
                manager_permissions=dict(_PERMS),
            ),
        ],
    }


def _assert_no_secret(body):
    dumped = json.dumps(body)
    for secret in SECRETS:
        assert secret not in dumped


@pytest.fixture
def call(test_client_with_conn):
    """Run one request against a fresh mock db and return it with the stored row."""

    def _call(url, method="GET", body=None, jwt=None, tables=None):
        tables = tables or _tables()
        mock_db = MockThink({"dbs": {"isard": {"tables": tables}}, "default": "isard"})
        with mock_db.connect() as conn:
            response = test_client_with_conn(
                db_tables_data=tables,
                conn=conn,
                url=url,
                method=method,
                body=body or {},
                jwt=jwt or MockJWT(role_id="admin"),
            )
            row = r.table("categories").get("test-cat").run(conn)
        return response, row

    return _call


@pytest.mark.clear_cache
class TestGetBrandingHidesCertificate:
    def test_admin_gets_flag_instead_of_certificate(self, call):
        response, _ = call("/admin/item/category/test-cat/branding")

        assert response.status_code == 200
        domain = response.json()["domain"]
        assert "certificate_data" not in domain
        assert domain["certificate_data_set"] is True
        assert domain["certificate_source"] == "custom"
        _assert_no_secret(response.json())

    def test_manager_gets_flag_instead_of_certificate(self, call):
        response, _ = call(
            "/admin/item/category/test-cat/branding",
            jwt=MockJWT(role_id="manager", category_id="test-cat"),
        )

        assert response.status_code == 200
        _assert_no_secret(response.json())
        assert response.json()["domain"]["certificate_data_set"] is True

    def test_flag_is_false_without_certificate(self, call):
        branding = copy.deepcopy(_BRANDING)
        branding["domain"]["certificate_source"] = "acme"
        del branding["domain"]["certificate_data"]

        response, _ = call(
            "/admin/item/category/test-cat/branding", tables=_tables(branding)
        )

        assert response.status_code == 200
        assert response.json()["domain"]["certificate_data_set"] is False

    def test_reading_does_not_touch_the_stored_certificate(self, call):
        _, row = call("/admin/item/category/test-cat/branding")

        assert row["branding"]["domain"]["certificate_data"] == CERTIFICATE


@pytest.mark.clear_cache
class TestUpdateBrandingKeepsCertificate:
    @staticmethod
    def _domain(**extra):
        return {
            "domain": {
                "enabled": True,
                "name": "brand.example.com",
                "certificate_source": "custom",
                **extra,
            }
        }

    def test_empty_certificate_keeps_the_stored_one(self, call):
        response, row = call(
            "/admin/item/category/test-cat/branding",
            method="PUT",
            body=self._domain(certificate_data=""),
        )

        assert response.status_code == 204, response.text
        assert row["branding"]["domain"]["certificate_data"] == CERTIFICATE

    def test_absent_certificate_keeps_the_stored_one(self, call):
        response, row = call(
            "/admin/item/category/test-cat/branding",
            method="PUT",
            body=self._domain(),
        )

        assert response.status_code == 204, response.text
        assert row["branding"]["domain"]["certificate_data"] == CERTIFICATE

    def test_new_certificate_replaces_the_stored_one(self, call):
        response, row = call(
            "/admin/item/category/test-cat/branding",
            method="PUT",
            body=self._domain(certificate_data=NEW_CERTIFICATE),
        )

        assert response.status_code == 204, response.text
        assert row["branding"]["domain"]["certificate_data"] == NEW_CERTIFICATE

    def test_custom_certificate_is_required_when_none_is_stored(self, call):
        branding = copy.deepcopy(_BRANDING)
        del branding["domain"]["certificate_data"]

        response, _ = call(
            "/admin/item/category/test-cat/branding",
            method="PUT",
            body=self._domain(certificate_data=""),
            tables=_tables(branding),
        )

        assert response.status_code == 400


@pytest.mark.clear_cache
class TestGetCategoryHidesSecrets:
    def test_admin_gets_flags_instead_of_secrets(self, call):
        response, row = call("/admin/item/category/test-cat")

        assert response.status_code == 200
        body = response.json()
        _assert_no_secret(body)
        assert body["authentication"]["ldap"]["ldap_config"]["password_set"] is True
        assert (
            body["authentication"]["google"]["google_config"]["client_secret_set"]
            is True
        )
        assert body["branding"]["domain"]["certificate_data_set"] is True
        assert row["authentication"]["ldap"]["ldap_config"]["password"] == LDAP_PASSWORD
        assert row["branding"]["domain"]["certificate_data"] == CERTIFICATE
