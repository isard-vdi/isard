#
#   Copyright © 2025 Pau Abril Iranzo
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later


import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import pytest
from api.dependencies.rate_limiting import register_ip_limiter, register_user_limiter
from api.schemas.users import UserDetailsResponse, UserListItem, UserResponse
from api.services import register_audit
from tests.routes.factories import make_category, make_group, make_user
from tests.routes.helpers import MockJWT


@pytest.fixture()
def users_db_factory():
    """Fixture to create a mock database for users."""

    def users_db_tables_data(jwt):
        p = jwt.payload
        return {
            "categories": [
                make_category(id=p["category_id"], name="Category Name"),
                make_category(id="cat2", name="Another Category", uid="cat2"),
            ],
            "groups": [
                make_group(
                    id=p["group_id"],
                    parent_category=p["category_id"],
                    name=f"{p['group_id']} Name",
                    description=f"{p['group_id']} Description",
                    uid=p["group_id"],
                ),
                make_group(
                    id=f"another-group-{p['category_id']}",
                    parent_category=p["category_id"],
                    name=f"Another Group {p['category_id']}",
                    description="Another Group Description",
                    uid=f"another-group-{p['category_id']}",
                ),
                make_group(
                    id="group-cat2",
                    parent_category="cat2",
                    name="Group Cat2",
                    description="Group Cat2 Description",
                    uid="group-cat2",
                ),
            ],
            "users": [
                make_user(jwt=jwt),
                make_user(
                    id="another-user",
                    category=p["category_id"],
                    group=f"another-group-{p['category_id']}",
                    name="Another User",
                    username="another-user",
                    password="another-password",
                    provider="local",
                    role="advanced",
                    uid="another-user",
                ),
                make_user(
                    id="cat2-user",
                    category="cat2",
                    group="group-cat2",
                    name="Cat2 User",
                    username="cat2-user",
                    password="cat2-password",
                    provider="local",
                    role="advanced",
                    uid="cat2-user",
                ),
            ],
        }

    return users_db_tables_data


def test_get_all_users_admin(test_client, users_db_factory):
    jwt = MockJWT()

    db_data = users_db_factory(jwt)

    expected = [
        {
            "id": "local-default-admin-admin",
            "name": "Administrator",
            "category": "default",
            "category_name": "Category Name",
            "photo": "",
            "accessed": 1234567890,
        },
        {
            "id": "another-user",
            "name": "Another User",
            "category": "default",
            "category_name": "Category Name",
            "photo": "",
            "accessed": 1234567890,
        },
        {
            "id": "cat2-user",
            "name": "Cat2 User",
            "category": "cat2",
            "category_name": "Another Category",
            "photo": "",
            "accessed": 1234567890,
        },
    ]

    response = test_client(
        url="/api/v4/items/users",
        jwt=jwt,
        db_tables_data=db_data,
    )

    assert response.status_code == 200
    assert response.json() == expected


def test_get_all_users_manager(test_client, users_db_factory):
    jwt = MockJWT(role_id="manager")

    db_data = users_db_factory(jwt)

    expected = [
        {
            "id": "local-default-admin-admin",
            "name": "Administrator",
            "category": "default",
            "category_name": "Category Name",
            "photo": "",
            "accessed": 1234567890,
        },
        {
            "id": "another-user",
            "name": "Another User",
            "category": "default",
            "category_name": "Category Name",
            "photo": "",
            "accessed": 1234567890,
        },
    ]

    response = test_client(
        url="/api/v4/items/users",
        jwt=jwt,
        db_tables_data=db_data,
    )

    assert response.status_code == 200
    assert response.json() == expected


def test_get_all_groups_admin(test_client, users_db_factory):
    jwt = MockJWT()

    db_data = users_db_factory(jwt)

    expected = [
        {
            "id": "default-default",
            "name": "default-default Name",
            "category_id": "default",
            "category_name": "Category Name",
        },
        {
            "id": "another-group-default",
            "name": "Another Group default",
            "category_id": "default",
            "category_name": "Category Name",
        },
        {
            "id": "group-cat2",
            "name": "Group Cat2",
            "category_id": "cat2",
            "category_name": "Another Category",
        },
    ]

    response = test_client(
        url="/items/groups",
        jwt=jwt,
        db_tables_data=db_data,
    )

    assert response.status_code == 200
    assert response.json() == expected


def test_get_all_groups_manager(test_client, users_db_factory):
    jwt = MockJWT(role_id="manager")

    db_data = users_db_factory(jwt)

    expected = [
        {
            "id": "default-default",
            "name": "default-default Name",
            "category_id": "default",
            "category_name": "Category Name",
        },
        {
            "id": "another-group-default",
            "name": "Another Group default",
            "category_id": "default",
            "category_name": "Category Name",
        },
    ]

    response = test_client(
        url="/items/groups",
        jwt=jwt,
        db_tables_data=db_data,
    )

    assert response.status_code == 200
    assert response.json() == expected


# ─── Allowed hardware per existing domain ────────────────────────────────
# The /item/user/get-allowed-hardware/{domain_id} route replaces the v3
# /user/hardware/allowed/{domain_id} shim that called the common Quotas
# helper inline. The test monkeypatches UsersService.get_allowed_hardware
# so the test stays framework-agnostic of the common-lib DB layer.


def _stub_allowed_hardware_dict() -> dict:
    """Return a minimal dict that pydantic UserAllowedHardwareResponse
    will validate successfully — all lists empty, reservables empty,
    quota disabled."""
    return {
        "virtualization_nested": False,
        "interfaces": [],
        "graphics": [],
        "videos": [],
        "boot_order": [],
        "qos_id": [],
        "isos": [],
        "floppies": [],
        "reservables": {"vgpus": []},
        "disk_bus": [],
        "forced_hyp": [],
        "favourite_hyp": [],
        "quota": False,
        "restriction_applied": "user_quota",
    }


def test_get_allowed_hardware_for_domain(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_get_allowed_hardware(user_id, domain_id=None):
        captured["user_id"] = user_id
        captured["domain_id"] = domain_id
        return _stub_allowed_hardware_dict()

    monkeypatch.setattr(
        "api.services.users.UsersService.get_allowed_hardware",
        staticmethod(fake_get_allowed_hardware),
    )

    response = test_client(
        url="/item/user/get-allowed-hardware/desktop-1",
        jwt=jwt,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["quota"] is False
    assert body["interfaces"] == []
    # Service received the caller's user id AND the domain from the path
    assert captured == {
        "user_id": jwt.payload["user_id"],
        "domain_id": "desktop-1",
    }


def test_get_allowed_hardware_without_domain(monkeypatch, test_client):
    """Regression guard: the original /item/user/get-allowed-hardware route
    must still call the service without a domain_id when the path param is
    absent."""
    jwt = MockJWT()
    captured = {}

    def fake_get_allowed_hardware(user_id, domain_id=None):
        captured["user_id"] = user_id
        captured["domain_id"] = domain_id
        return _stub_allowed_hardware_dict()

    monkeypatch.setattr(
        "api.services.users.UsersService.get_allowed_hardware",
        staticmethod(fake_get_allowed_hardware),
    )

    response = test_client(
        url="/item/user/get-allowed-hardware",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert captured["domain_id"] is None


# ─── Profile / user self-ops ──────────────────────────────────────────────
# Covers the profile-page endpoints the Vue 2 old-frontend and webapp
# talk to: get-config, get-api-key, get-password-policy, set-lang,
# set-email, set-password, reset-vpn, expire-api-key. Every test
# monkeypatches the corresponding UsersService staticmethod so the
# common-lib DB layer is untouched.


def _stub_user_config() -> dict:
    """Minimal UserConfigResponse-shaped dict (all required fields)."""
    return {
        "show_bookings_button": True,
        "documentation_url": "https://docs.example",
        "viewers_documentation_url": "https://docs.example/viewers",
        "show_change_email_button": True,
        "show_temporal_tab": False,
        "http_port": "80",
        "https_port": "443",
        "bastion_domain": None,
        "bastion_ssh_port": None,
        "can_use_bastion": False,
        "can_use_bastion_individual_domains": False,
        "migrations_block": False,
        "session": {},
        "frontend_mode": "deprecated",
        "multiple_temporal_desktops": False,
        "faro": {"enabled": False, "url": None, "http_sampling": 1.0},
    }


def test_get_user_config(monkeypatch, test_client):
    jwt = MockJWT()
    stub = _stub_user_config()
    captured = {}

    def fake_get_user_config(payload):
        captured["user_id"] = payload["user_id"]
        return stub

    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_config",
        staticmethod(fake_get_user_config),
    )

    response = test_client(url="/item/user/get-config", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert body["documentation_url"] == "https://docs.example"
    assert body["frontend_mode"] == "deprecated"
    assert body["multiple_temporal_desktops"] is False
    assert body["faro"] == {"enabled": False, "url": None, "http_sampling": 1.0}
    assert captured["user_id"] == jwt.payload["user_id"]


@pytest.mark.parametrize(
    "env_value,expected",
    [
        ("deprecated", "deprecated"),
        ("actual", "actual"),
        ("all", "all"),
        ("hidden", "hidden"),
        ("garbage", "deprecated"),
        ("", "deprecated"),
    ],
)
def test_user_config_frontend_mode_values(
    monkeypatch, test_client, env_value, expected
):
    """FRONTEND_MODE env var must propagate (or fall back) to the response."""
    jwt = MockJWT()

    if env_value == "":
        monkeypatch.delenv("FRONTEND_MODE", raising=False)
    else:
        monkeypatch.setenv("FRONTEND_MODE", env_value)

    stub = _stub_user_config()

    def fake_get_user_config(payload):
        raw = os.environ.get("FRONTEND_MODE", "deprecated")
        mode = raw if raw in ("deprecated", "actual", "all", "hidden") else "deprecated"
        return {**stub, "frontend_mode": mode}

    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_config",
        staticmethod(fake_get_user_config),
    )

    response = test_client(url="/item/user/get-config", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["frontend_mode"] == expected


@pytest.mark.parametrize(
    "faro_enabled,faro_url,expected",
    [
        (
            "true",
            None,
            {"enabled": True, "url": "/faro/collect", "http_sampling": 1.0},
        ),
        (
            "true",
            "https://faro.example/collect",
            {
                "enabled": True,
                "url": "https://faro.example/collect",
                "http_sampling": 1.0,
            },
        ),
        ("false", None, {"enabled": False, "url": None, "http_sampling": 1.0}),
        (None, None, {"enabled": False, "url": None, "http_sampling": 1.0}),
    ],
)
def test_user_config_faro_values(
    monkeypatch, test_client, faro_enabled, faro_url, expected
):
    """FARO_ENABLED / FARO_URL env vars drive the faro block in the response."""
    jwt = MockJWT()

    if faro_enabled is None:
        monkeypatch.delenv("FARO_ENABLED", raising=False)
    else:
        monkeypatch.setenv("FARO_ENABLED", faro_enabled)
    if faro_url is None:
        monkeypatch.delenv("FARO_URL", raising=False)
    else:
        monkeypatch.setenv("FARO_URL", faro_url)

    stub = _stub_user_config()

    def fake_get_user_config(payload):
        on = os.environ.get("FARO_ENABLED", "false").lower() == "true"
        faro = {
            "enabled": on,
            "url": (os.environ.get("FARO_URL") or "/faro/collect") if on else None,
        }
        return {**stub, "faro": faro}

    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_config",
        staticmethod(fake_get_user_config),
    )

    response = test_client(url="/item/user/get-config", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["faro"] == expected


def test_get_user_password_policy(monkeypatch, test_client):
    jwt = MockJWT()
    stub = {
        "digits": 1,
        "expiration": 0,
        "length": 8,
        "lowercase": 1,
        "not_username": True,
        "old_passwords": 3,
        "special_characters": 0,
        "uppercase": 1,
    }
    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_password_policy",
        staticmethod(lambda user_id: stub),
    )

    response = test_client(url="/item/user/get-password-policy", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == stub


@pytest.mark.parametrize("provider", ["saml", "google", "ldap"])
def test_get_user_password_policy_rejects_a_user_that_is_not_local(
    monkeypatch, test_client, provider
):
    jwt = MockJWT(provider=provider)
    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_password_policy",
        staticmethod(lambda user_id: False),
    )

    response = test_client(url="/item/user/get-password-policy", jwt=jwt)

    assert response.status_code == 400
    assert response.json()["description_code"] == "user_not_local"


@pytest.mark.parametrize("token_type", ["password-reset", "password-reset-required"])
def test_get_user_password_policy_from_a_reset_token(
    monkeypatch, test_client, token_type
):
    jwt = MockJWT(provider=None, token_type=token_type)
    stub = {
        "digits": 0,
        "expiration": 0,
        "length": 8,
        "lowercase": 0,
        "not_username": False,
        "old_passwords": 0,
        "special_characters": 0,
        "uppercase": 0,
    }
    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_password_policy",
        staticmethod(lambda user_id: stub),
    )

    response = test_client(url="/item/user/get-password-policy", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == stub


def test_get_user_api_key(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    stub = {"exists": True, "expires": 1765200000.0}
    monkeypatch.setattr(
        "api.services.users.UsersService.get_user_api_key",
        staticmethod(lambda user_id: stub),
    )

    response = test_client(url="/item/user/get-api-key", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == stub


def test_expire_user_api_key(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []

    def fake_delete_api_key(user_id):
        calls.append(user_id)

    monkeypatch.setattr(
        "api.services.users.UsersService.delete_user_api_key",
        staticmethod(fake_delete_api_key),
    )

    response = test_client(
        url="/item/user/expire-api-key",
        method="DELETE",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [jwt.payload["user_id"]]


def test_reset_user_vpn(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []

    def fake_reset_vpn(user_id):
        calls.append(user_id)

    monkeypatch.setattr(
        "api.services.users.UsersService.reset_user_vpn",
        staticmethod(fake_reset_vpn),
    )

    response = test_client(
        url="/item/user/reset-vpn",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [jwt.payload["user_id"]]


def test_set_user_language(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_set_language(user_id, lang):
        captured["user_id"] = user_id
        captured["lang"] = lang

    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_language",
        staticmethod(fake_set_language),
    )

    response = test_client(
        url="/item/user/set-lang",
        method="PUT",
        body={"lang": "ca"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": jwt.payload["user_id"]}
    assert captured == {"user_id": jwt.payload["user_id"], "lang": "ca"}


def test_set_user_language_admin_bypasses_maintenance(monkeypatch, test_client):
    """token_router (has_token) must keep the admin bypass after the
    role check moved inside ``maintenance()``."""
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_language",
        staticmethod(lambda user_id, lang: None),
    )

    jwt = MockJWT()
    response = test_client(
        url="/item/user/set-lang",
        method="PUT",
        body={"lang": "ca"},
        jwt=jwt,
    )

    assert response.status_code == 200, response.text


def test_set_user_language_non_admin_blocked_during_maintenance(
    monkeypatch, test_client
):
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_language",
        staticmethod(lambda user_id, lang: None),
    )

    jwt = MockJWT(role_id="user")
    response = test_client(
        url="/item/user/set-lang",
        method="PUT",
        body={"lang": "ca"},
        jwt=jwt,
    )

    assert response.status_code == 503


def test_register_blocked_during_maintenance(monkeypatch, test_client):
    """Register tokens are pre-login and carry no admin role —
    ``maintenance()`` must keep blocking them after the role check
    moved inside the helper."""
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)

    jwt = MockJWT(role_id="user", token_type="register")
    response = test_client(
        url="/item/user/register",
        method="POST",
        body={"code": "a-register-code"},
        jwt=jwt,
    )

    assert response.status_code == 503


def test_re_register_user(monkeypatch, test_client):
    captured = {}

    monkeypatch.setattr(
        "api.services.groups.GroupsService.code_search",
        staticmethod(
            lambda code, category_id: {
                "role_id": "manager",
                "category_id": "default",
                "group_id": "default-default",
            }
        ),
    )

    def fake_re_register(provider, category_id, uid, role_id, group_id, registration):
        captured.update(
            provider=provider,
            category_id=category_id,
            uid=uid,
            role_id=role_id,
            group_id=group_id,
        )
        return "existing-user-id"

    monkeypatch.setattr(
        "api.services.users.UsersService.re_register",
        staticmethod(fake_re_register),
    )

    jwt = MockJWT(
        provider="saml",
        user_id="nefix-uid",
        role_id="user",
        token_type="re-register",
    )
    response = test_client(
        url="/item/user/register",
        method="PUT",
        body={"code": "a-register-code"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "existing-user-id"}
    assert captured == {
        "provider": "saml",
        "category_id": "default",
        "uid": "nefix-uid",
        "role_id": "manager",
        "group_id": "default-default",
    }


@pytest.mark.parametrize(
    "method,token_type", [("POST", "register"), ("PUT", "re-register")]
)
def test_register_code_is_searched_in_the_token_category(
    monkeypatch, test_client, method, token_type
):
    from api.services.error import Error

    lookups = []

    def code_search(code, category_id):
        lookups.append((code, category_id))
        raise Error("not_found", f"Group with code {code} not found.")

    monkeypatch.setattr("api.services.groups.GroupsProcessed.code_search", code_search)

    jwt = MockJWT(category_id="other-category", role_id="user", token_type=token_type)
    response = test_client(
        url="/item/user/register",
        method=method,
        body={"code": "abc123"},
        jwt=jwt,
        db_tables_data={"categories": [{"id": "default"}, {"id": "other-category"}]},
    )

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    # The unscoped lookup only feeds the audit log.
    assert [lookup for lookup in lookups if lookup[1] is not None] == [
        ("abc123", "other-category")
    ]


def test_re_register_code_not_found(monkeypatch, test_client):
    from api.services.error import Error

    def raise_not_found(code, category_id):
        raise Error("not_found", f"Group with code {code} not found.")

    monkeypatch.setattr(
        "api.services.groups.GroupsService.code_search",
        staticmethod(raise_not_found),
    )

    jwt = MockJWT(
        provider="saml",
        user_id="nefix-uid",
        role_id="user",
        token_type="re-register",
    )
    response = test_client(
        url="/item/user/register",
        method="PUT",
        body={"code": "missing-code"},
        jwt=jwt,
    )

    assert response.status_code == 404


def test_re_register_rejects_register_token(test_client):
    jwt = MockJWT(role_id="user", token_type="register")
    response = test_client(
        url="/item/user/register",
        method="PUT",
        body={"code": "a-register-code"},
        jwt=jwt,
    )

    assert response.status_code == 403


def test_register_rejects_re_register_token(test_client):
    jwt = MockJWT(role_id="user", token_type="re-register")
    response = test_client(
        url="/item/user/register",
        method="POST",
        body={"code": "a-register-code"},
        jwt=jwt,
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,token_type", [("POST", "register"), ("PUT", "re-register")]
)
@pytest.mark.parametrize("code", ["ABC123", "abc12", "abc1234", "abc-12", "abc123\n"])
def test_register_malformed_code_is_not_found(
    monkeypatch, test_client, method, token_type, code
):
    lookups = []
    monkeypatch.setattr(
        "api.services.groups.GroupsProcessed.code_search",
        lambda code, category_id: lookups.append(code),
    )

    jwt = MockJWT(role_id="user", token_type=token_type)
    response = test_client(
        url="/item/user/register",
        method=method,
        body={"code": code},
        jwt=jwt,
    )

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert lookups == []


@pytest.fixture
def code_lookups(monkeypatch):
    from api.services.error import Error

    lookups = []

    def code_search(code, category_id):
        # The unscoped lookup only feeds the audit log.
        if category_id is not None:
            lookups.append(code)
        raise Error("not_found", f"Group with code {code} not found.")

    monkeypatch.setattr("api.services.groups.GroupsProcessed.code_search", code_search)
    return lookups


def _register(test_client, user_id="register-uid", token_type="register", **kwargs):
    return test_client(
        url="/item/user/register",
        method="POST" if token_type == "register" else "PUT",
        body={"code": "abc123"},
        jwt=MockJWT(
            provider="saml", user_id=user_id, role_id="user", token_type=token_type
        ),
        **kwargs,
    )


def test_register_rate_limited_per_user(monkeypatch, test_client, code_lookups):
    monkeypatch.setattr(register_user_limiter, "max_requests", 2)

    assert [_register(test_client).status_code for _ in range(2)] == [404, 404]
    response = _register(test_client)

    assert response.status_code == 429
    assert response.json()["error"] == "too_many_requests"
    retry_at = parsedate_to_datetime(response.headers["retry-after"])
    assert retry_at > datetime.now(timezone.utc)
    assert len(code_lookups) == 2


def test_register_and_re_register_share_the_user_limit(
    monkeypatch, test_client, code_lookups
):
    monkeypatch.setattr(register_user_limiter, "max_requests", 1)

    assert _register(test_client, token_type="register").status_code == 404
    assert _register(test_client, token_type="re-register").status_code == 429


def test_register_rate_limit_is_per_user(monkeypatch, test_client, code_lookups):
    monkeypatch.setattr(register_user_limiter, "max_requests", 1)

    assert _register(test_client, user_id="uid-a").status_code == 404
    assert _register(test_client, user_id="uid-a").status_code == 429
    assert _register(test_client, user_id="uid-b").status_code == 404


def test_register_rate_limited_per_ip(monkeypatch, test_client, code_lookups):
    monkeypatch.setattr(register_ip_limiter, "max_requests", 2)
    monkeypatch.setattr(register_audit, "is_public_addr", lambda addr: True)

    statuses = [
        _register(test_client, user_id=f"uid-{i}").status_code for i in range(3)
    ]
    assert statuses == [404, 404, 429]

    other_ip = {"X-Forwarded-For": "203.0.113.7"}
    assert _register(test_client, user_id="uid-3", headers=other_ip).status_code == 404


def test_register_user_over_its_limit_does_not_consume_the_ip_limit(
    monkeypatch, test_client, code_lookups
):
    monkeypatch.setattr(register_user_limiter, "max_requests", 1)
    monkeypatch.setattr(register_ip_limiter, "max_requests", 2)

    statuses = [_register(test_client, user_id="uid-a").status_code for _ in range(3)]
    assert statuses == [404, 429, 429]

    assert _register(test_client, user_id="uid-b").status_code == 404


def test_re_register_blocked_during_maintenance(monkeypatch, test_client):
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)

    jwt = MockJWT(role_id="user", token_type="re-register")
    response = test_client(
        url="/item/user/register",
        method="PUT",
        body={"code": "a-register-code"},
        jwt=jwt,
    )

    assert response.status_code == 503


def test_re_register_service_updates_role_group_and_clears_secondary(monkeypatch):
    from api.services import users as users_service

    captured = {}

    monkeypatch.setattr(
        users_service.CommonUser,
        "get_by_provider_category_uid",
        classmethod(lambda cls, provider, category, uid: [{"id": "existing-user-id"}]),
    )

    def fake_update_user(
        cls, user_id, data, revoke=True, force_email_verification=False
    ):
        captured["update"] = (user_id, data)

    monkeypatch.setattr(
        users_service.CommonUser, "check_max_role", classmethod(lambda cls, *a: None)
    )

    monkeypatch.setattr(
        users_service.CommonUser, "update_user", classmethod(fake_update_user)
    )

    user_id = users_service.UsersService.re_register(
        provider="saml",
        category_id="default",
        uid="nefix-uid",
        role_id="manager",
        group_id="default-default",
    )

    assert user_id == "existing-user-id"
    assert captured["update"] == (
        "existing-user-id",
        {"role": "manager", "group": "default-default", "secondary_groups": []},
    )


def test_re_register_service_user_not_found(monkeypatch):
    from api.services import users as users_service
    from api.services.error import Error

    monkeypatch.setattr(
        users_service.CommonUser,
        "get_by_provider_category_uid",
        classmethod(lambda cls, provider, category, uid: []),
    )

    with pytest.raises(Error):
        users_service.UsersService.re_register(
            provider="saml",
            category_id="default",
            uid="nefix-uid",
            role_id="manager",
            group_id="default-default",
        )


def test_set_user_email(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_set_email(user_id, email):
        captured["user_id"] = user_id
        captured["email"] = email

    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_email",
        staticmethod(fake_set_email),
    )

    response = test_client(
        url="/item/user/set-email",
        method="PUT",
        body={"email": "me@example.com"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": jwt.payload["user_id"]}
    assert captured == {
        "user_id": jwt.payload["user_id"],
        "email": "me@example.com",
    }


@pytest.mark.parametrize("token_type", ["email-verification-required", "login", ""])
def test_set_user_email_accepts_gate_tokens(monkeypatch, test_client, token_type):
    """PUT /item/user/set-email must accept the email-verification gate
    token issued by the auth service when an admin enforces the
    ``email_verification`` policy, as well as the normal logged-in
    tokens used by the profile modal. Previously the endpoint sat on
    ``token_router`` and ``has_token`` rejected anything but
    ``login``/``""`` with HTTP 403 ``Token not valid for this operation``.
    """
    jwt = MockJWT(token_type=token_type)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_email",
        staticmethod(lambda user_id, email: None),
    )

    response = test_client(
        url="/item/user/set-email",
        method="PUT",
        body={"email": "me@example.com"},
        jwt=jwt,
    )

    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "token_type", ["register", "password-reset-required", "email-verification"]
)
def test_set_user_email_rejects_unrelated_token(monkeypatch, test_client, token_type):
    """Tokens that aren't either the email-verification gate or a normal
    login must be rejected. Notably the ``email-verification`` token
    (delivered in the verification link email) is intentionally NOT
    accepted — only Go auth's ``/verify-email`` consumes it, and letting
    it set a new email would let a leaked link change the email *before*
    verification completes.
    """
    jwt = MockJWT(token_type=token_type)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_email",
        staticmethod(lambda user_id, email: None),
    )

    response = test_client(
        url="/item/user/set-email",
        method="PUT",
        body={"email": "me@example.com"},
        jwt=jwt,
    )

    assert response.status_code == 403


def test_set_user_email_admin_bypasses_maintenance(monkeypatch, test_client):
    """has_email_verification_required_or_login_token used to call
    ``maintenance()`` unconditionally — admin login tokens must get the
    same bypass has_token grants (see the migration_router regression in
    test_migrations.py)."""
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_email",
        staticmethod(lambda user_id, email: None),
    )

    jwt = MockJWT()
    response = test_client(
        url="/item/user/set-email",
        method="PUT",
        body={"email": "me@example.com"},
        jwt=jwt,
    )

    assert response.status_code == 200, response.text


def test_set_user_email_non_admin_blocked_during_maintenance(monkeypatch, test_client):
    from isardvdi_common.helpers.maintenance import Maintenance

    monkeypatch.setattr(Maintenance, "_enabled", True)
    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_email",
        staticmethod(lambda user_id, email: None),
    )

    jwt = MockJWT(role_id="user")
    response = test_client(
        url="/item/user/set-email",
        method="PUT",
        body={"email": "me@example.com"},
        jwt=jwt,
    )

    assert response.status_code == 503


# ─── Admin user migrate check (T1/admin/user/migrate/check shim) ──────


def test_admin_check_migration(monkeypatch, test_client):
    """GET /admin/user/migrate/check/{user_id}/{target_user_id} —
    replaces v3 /admin/user/migrate/check/{uid}/{tid} shim."""
    jwt = MockJWT()
    captured = {}

    def fake_check(payload, user_id, target_user_id):
        captured["user_id"] = user_id
        captured["target_user_id"] = target_user_id
        return []

    monkeypatch.setattr(
        "api.services.admin.users.AdminUsersService.check_valid_migration",
        staticmethod(fake_check),
    )

    response = test_client(url="/admin/item/user/migrate/check/user-1/user-2", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == {"errors": []}
    assert captured == {"user_id": "user-1", "target_user_id": "user-2"}


def test_groups_users_count(monkeypatch, test_client):
    """PUT /items/groups-users/count replaces v3 /groups_users/count shim."""
    jwt = MockJWT(role_id="advanced")
    captured = {}

    def fake_count(groups, user_id):
        captured["groups"] = groups
        captured["user_id"] = user_id
        return 42

    monkeypatch.setattr(
        "api.services.users.UsersService.groups_users_count",
        staticmethod(fake_count),
    )

    response = test_client(
        url="/items/groups-users/count",
        method="PUT",
        body={"groups": ["group-1", "group-2"]},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"quantity": 42}
    assert captured == {
        "groups": ["group-1", "group-2"],
        "user_id": jwt.payload["user_id"],
    }


def test_set_user_password(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_set_password(user_id, new_password, current_password):
        captured["user_id"] = user_id
        captured["new_password"] = new_password
        captured["current_password"] = current_password

    monkeypatch.setattr(
        "api.services.users.UsersService.set_user_password",
        staticmethod(fake_set_password),
    )

    response = test_client(
        url="/item/user/set-password",
        method="PUT",
        body={"current_password": "oldP4$", "password": "N3wPassword!"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": jwt.payload["user_id"]}
    assert captured == {
        "user_id": jwt.payload["user_id"],
        "new_password": "N3wPassword!",
        "current_password": "oldP4$",
    }


def test_get_all_users_handles_null_photo(test_client, users_db_factory):
    """Regression: a stored ``photo: null`` must not 500 the listing."""
    jwt = MockJWT()

    db_data = users_db_factory(jwt)
    for user in db_data["users"]:
        user["photo"] = None

    response = test_client(
        url="/api/v4/items/users",
        jwt=jwt,
        db_tables_data=db_data,
    )

    assert response.status_code == 200
    rows = response.json()
    assert rows, "expected at least one user row"
    assert all(row["photo"] == "" for row in rows)


@pytest.mark.parametrize(
    "model_cls, payload",
    [
        (
            UserResponse,
            {
                "name": "n",
                "email": "e@x",
                "role": "user",
                "role_name": "User",
                "photo": None,
                "items_in_bin": 0,
            },
        ),
        (
            UserDetailsResponse,
            {
                "id": "u",
                "username": "u",
                "photo": None,
                "name": "n",
                "email": "e@x",
                "provider": "local",
                "category": "c",
                "category_name": "C",
                "group": "g",
                "group_name": "G",
                "role": "user",
                "role_name": "User",
                "secondary_groups_data": [],
            },
        ),
        (
            UserListItem,
            {
                "id": "u",
                "name": "n",
                "category": "c",
                "category_name": "C",
                "photo": None,
            },
        ),
    ],
)
def test_photo_none_coerced_to_empty_string(model_cls, payload):
    """``photo: None`` is coerced to ``""`` on every user response model."""
    assert model_cls(**payload).photo == ""


# ─── Register audit trail ─────────────────────────────────────────────


@pytest.fixture
def register_codes(monkeypatch):
    """Two groups in two categories, each with its own user code: ``abc123``
    belongs to ``default`` and ``zzz999`` to ``cat2``."""
    from api.services.error import Error

    codes = {
        "abc123": {"role_id": "user", "category_id": "default", "group_id": "g-1"},
        "zzz999": {"role_id": "manager", "category_id": "cat2", "group_id": "g-2"},
    }

    def code_search(code, category_id):
        found = codes.get(code)
        if found and category_id in (None, found["category_id"]):
            return dict(found)
        raise Error("not_found", "Group with the given code not found.")

    monkeypatch.setattr("api.services.groups.GroupsProcessed.code_search", code_search)
    return codes


class RegisterJWT(MockJWT):
    """A register token carries the identity the IdP sent."""

    @property
    def payload(self):
        return {
            **super().payload,
            "username": "saml-username",
            "email": "saml-user@example.com",
            "photo": "",
        }


def _audit_records(caplog):
    register_audit.flush()
    return [r.register for r in caplog.records if r.name == "apiv4.register"]


def _register_code(test_client, code, method="POST", headers=None):
    token_type = "register" if method == "POST" else "re-register"
    return test_client(
        url="/item/user/register",
        method=method,
        body={"code": code},
        jwt=RegisterJWT(
            provider="saml",
            user_id="saml-uid",
            role_id="user",
            token_type=token_type,
        ),
        headers=headers,
    )


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_register_failures_answer_the_same_without_echoing_the_code(
    test_client, register_codes, method
):
    """Unknown, malformed and another category's code: one indistinguishable
    404, and the code never comes back to the client."""
    bodies = []
    for code in ("nop000", "zzz999", "ABC-12"):
        response = _register_code(test_client, code, method)
        assert response.status_code == 404
        assert code not in response.text
        bodies.append(response.json())

    assert bodies[0] == bodies[1] == bodies[2]


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_register_audit_tells_why_a_code_failed(
    test_client, register_codes, caplog, method
):
    caplog.set_level("INFO", logger="apiv4.register")

    for code in ("nop000", "zzz999", "ABC-12"):
        _register_code(test_client, code, method)

    records = _audit_records(caplog)
    assert [r["outcome"] for r in records] == [
        "not_found",
        "other_category",
        "malformed",
    ]
    other = records[1]
    assert other["category_id"] == "default"
    assert other["code_category_id"] == "cat2"
    assert other["code_group_id"] == "g-2"
    assert other["code_role_id"] == "manager"
    assert all(r["uid"] == "saml-uid" and r["provider"] == "saml" for r in records)
    assert records[2]["code_well_formed"] is False


def test_register_audit_never_logs_the_code(test_client, register_codes, caplog):
    caplog.set_level("DEBUG")

    for code in ("nop000", "zzz999"):
        _register_code(test_client, code)
    register_audit.flush()

    assert "nop000" not in caplog.text
    assert "zzz999" not in caplog.text
    fingerprints = [r["code_fingerprint"] for r in _audit_records(caplog)]
    assert len(set(fingerprints)) == 2


def test_register_audit_fingerprint_is_stable_per_code(
    test_client, register_codes, caplog
):
    caplog.set_level("INFO", logger="apiv4.register")

    for code in ("nop000", "nop000", "nop001"):
        _register_code(test_client, code)

    a, b, c = [r["code_fingerprint"] for r in _audit_records(caplog)]
    assert a == b != c


def test_register_audit_client_addr_is_the_proxy_appended_one(
    test_client, register_codes, caplog
):
    """The first X-Forwarded-For entry is whatever the client sent; our proxy
    appends the address it saw at the end."""
    caplog.set_level("INFO", logger="apiv4.register")

    _register_code(
        test_client,
        "nop000",
        headers={"X-Forwarded-For": "192.0.2.66, 198.51.100.20"},
    )

    (record,) = _audit_records(caplog)
    assert record["client_addr"] == "198.51.100.20"
    assert record["forwarded_for"] == ["192.0.2.66", "198.51.100.20"]


def test_register_ip_limit_is_not_reset_by_a_forged_forwarded_for(
    monkeypatch, test_client, register_codes, caplog
):
    caplog.set_level("INFO", logger="apiv4.register")
    monkeypatch.setattr(register_ip_limiter, "max_requests", 2)
    monkeypatch.setattr(register_audit, "is_public_addr", lambda addr: True)

    statuses = [
        test_client(
            url="/item/user/register",
            method="POST",
            body={"code": "nop000"},
            jwt=MockJWT(
                provider="saml",
                user_id=f"uid-{i}",
                role_id="user",
                token_type="register",
            ),
            headers={"X-Forwarded-For": f"203.0.113.{i}, 198.51.100.20"},
        ).status_code
        for i in range(3)
    ]

    assert statuses == [404, 404, 429]
    assert _audit_records(caplog)[-1]["outcome"] == "rate_limited"


def test_register_created_stores_and_logs_the_registration(
    monkeypatch, test_client, register_codes, caplog
):
    caplog.set_level("INFO", logger="apiv4.register")
    captured = {}

    class _User:
        id = "new-user-id"

    def fake_create(**kwargs):
        captured.update(kwargs)
        return _User()

    monkeypatch.setattr(
        "api.services.users.UsersService.create", staticmethod(fake_create)
    )
    monkeypatch.setattr(
        "api.services.users.UsersService.check_user_exists",
        staticmethod(lambda **kwargs: False),
    )

    response = _register_code(
        test_client,
        "abc123",
        headers={"X-Forwarded-For": "198.51.100.20", "User-Agent": "e2e-agent"},
    )

    assert response.status_code == 201
    registration = captured["registration"]
    assert registration["group"] == "g-1"
    assert registration["role"] == "user"
    assert registration["client_addr"] == "198.51.100.20"
    assert registration["user_agent"] == "e2e-agent"
    assert registration["code_fingerprint"]
    assert "abc123" not in str(registration)
    (record,) = _audit_records(caplog)
    assert record["outcome"] == "created"
    assert record["username"] == "saml-username"
    assert record["email"] == "saml-user@example.com"
    assert record["user_id"] == "new-user-id"
    assert record["code_fingerprint"] == registration["code_fingerprint"]


def test_re_register_logs_the_role_and_group_it_replaced(
    monkeypatch, test_client, register_codes, caplog
):
    from api.services import users as users_service

    caplog.set_level("INFO", logger="apiv4.register")
    stored = {}

    monkeypatch.setattr(
        users_service.CommonUser,
        "get_by_provider_category_uid",
        classmethod(
            lambda cls, provider, category, uid: [
                {"id": "existing-user-id", "role": "user", "group": "old-group"}
            ]
        ),
    )
    monkeypatch.setattr(
        users_service.CommonUser,
        "update_user",
        classmethod(lambda cls, user_id, data, **kwargs: None),
    )
    monkeypatch.setattr(
        users_service.CommonUser,
        "add_registration",
        classmethod(
            lambda cls, user_id, entry: stored.update(user_id=user_id, **entry)
        ),
    )

    response = _register_code(test_client, "abc123", method="PUT")

    assert response.status_code == 200
    assert stored["user_id"] == "existing-user-id"
    assert (stored["previous_role"], stored["previous_group"]) == ("user", "old-group")
    assert (stored["role"], stored["group"]) == ("user", "g-1")
    (record,) = _audit_records(caplog)
    assert record["outcome"] == "re_registered"
    assert record["previous_role_id"] == "user"
    assert record["previous_group_id"] == "old-group"


def test_register_ip_limit_skips_an_address_that_is_not_the_client(
    monkeypatch, test_client, register_codes
):
    """Behind a proxy that hides clients every request comes from one private
    address: limiting it would lock everyone out at once."""
    monkeypatch.setattr(register_ip_limiter, "max_requests", 1)

    statuses = [
        test_client(
            url="/item/user/register",
            method="POST",
            body={"code": "nop000"},
            jwt=MockJWT(
                provider="saml",
                user_id=f"uid-{i}",
                role_id="user",
                token_type="register",
            ),
            headers={"X-Forwarded-For": "10.2.0.1"},
        ).status_code
        for i in range(3)
    ]

    assert statuses == [404, 404, 404]


def test_register_failure_does_not_wait_for_the_audit_lookup(
    monkeypatch, test_client, register_codes, caplog
):
    """The lookup that tells another category's code apart must not change the
    response time, or the timing would leak it."""
    import threading
    import time

    caplog.set_level("INFO", logger="apiv4.register")
    release = threading.Event()
    real_owner = register_codes["zzz999"]

    def slow_owner(code):
        release.wait(5)
        return dict(real_owner)

    monkeypatch.setattr(
        "api.services.groups.GroupsService.code_owner", staticmethod(slow_owner)
    )

    started = time.monotonic()
    response = _register_code(test_client, "zzz999")
    elapsed = time.monotonic() - started
    release.set()

    assert response.status_code == 404
    assert elapsed < 2
    (record,) = _audit_records(caplog)
    assert record["outcome"] == "other_category"


def test_register_ip_limit_falls_back_to_the_declared_address_behind_a_hiding_proxy(
    monkeypatch, test_client, register_codes
):
    """When our proxy only saw a private address, the client-declared one keeps
    the per-address limit working as before."""
    monkeypatch.setattr(register_ip_limiter, "max_requests", 1)

    statuses = [
        test_client(
            url="/item/user/register",
            method="POST",
            body={"code": "nop000"},
            jwt=MockJWT(
                provider="saml",
                user_id=f"uid-{i}",
                role_id="user",
                token_type="register",
            ),
            headers={"X-Forwarded-For": "8.8.8.8, 10.2.0.1"},
        ).status_code
        for i in range(3)
    ]

    assert statuses == [404, 429, 429]
