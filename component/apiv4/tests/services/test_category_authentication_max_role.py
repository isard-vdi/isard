# SPDX-License-Identifier: AGPL-3.0-or-later

"""Per-provider ``max_role`` on category authentication: value validation and
the admin-only guard on setting/changing it.

``max_role`` (user|advanced|manager|admin, or absent) caps the role a provider
can grant. Its *value* is validated like the rest of the auth payload, and only
an admin may set or change it — a manager with the authentication permission
keeps the stored value (omitted is backfilled; a different value is 403),
mirroring how secrets are preserved.
"""

import pytest
from api.schemas.admin.users import AdminCategoryAuthenticationData
from api.services.admin.categories import (
    _enforce_admin_capable_provider_admin_only,
    _enforce_admin_role_mapping_admin_only,
    _enforce_max_role_admin_only,
)
from api.services.error import Error
from pydantic import ValidationError


def _auth(max_role):
    return {"local": {"disabled": True, "max_role": max_role}}


class TestValidateMaxRoleValue:
    @pytest.mark.parametrize("role", ["user", "advanced", "manager", "admin"])
    def test_accepts_valid_roles(self, role):
        AdminCategoryAuthenticationData(authentication=_auth(role))  # no raise

    def test_absent_and_empty_pass(self):
        AdminCategoryAuthenticationData(authentication={"local": {"disabled": True}})
        AdminCategoryAuthenticationData(authentication=_auth(""))

    def test_rejects_unknown_role(self):
        with pytest.raises(ValidationError) as exc:
            AdminCategoryAuthenticationData(authentication=_auth("superadmin"))
        assert exc.value.errors()[0]["loc"] == ("authentication", "local", "max_role")


class TestMaxRoleAdminOnly:
    def test_admin_may_set_and_change(self):
        new = {"saml": {"max_role": "manager"}}
        _enforce_max_role_admin_only(new, {"saml": {"max_role": "advanced"}}, True)
        assert new["saml"]["max_role"] == "manager"  # untouched for admin

    def test_manager_omitting_backfills_stored(self):
        new = {"saml": {"disabled": False}}
        _enforce_max_role_admin_only(new, {"saml": {"max_role": "advanced"}}, False)
        assert new["saml"]["max_role"] == "advanced"

    def test_manager_keeping_same_value_allowed(self):
        new = {"saml": {"max_role": "advanced"}}
        _enforce_max_role_admin_only(new, {"saml": {"max_role": "advanced"}}, False)
        assert new["saml"]["max_role"] == "advanced"

    def test_manager_changing_is_forbidden(self):
        new = {"saml": {"max_role": "admin"}}
        with pytest.raises(Error) as exc:
            _enforce_max_role_admin_only(new, {"saml": {"max_role": "advanced"}}, False)
        assert exc.value.status_code == 403
        assert exc.value.error["description_code"] == "max_role_admin_only"

    @pytest.mark.parametrize("sent", ["", None])
    @pytest.mark.parametrize(
        "existing", [{"saml": {"disabled": False}}, {"saml": {"max_role": ""}}]
    )
    def test_manager_resaving_no_cap_allowed(self, sent, existing):
        # The old webapp sends max_role "" for every provider a manager re-saves.
        new = {"saml": {"disabled": False, "max_role": sent}}
        _enforce_max_role_admin_only(new, existing, False)  # no raise

    def test_manager_clearing_stored_cap_is_forbidden(self):
        new = {"saml": {"max_role": ""}}
        with pytest.raises(Error) as exc:
            _enforce_max_role_admin_only(new, {"saml": {"max_role": "advanced"}}, False)
        assert exc.value.status_code == 403

    def test_manager_setting_when_none_stored_is_forbidden(self):
        new = {"saml": {"max_role": "manager"}}
        with pytest.raises(Error) as exc:
            _enforce_max_role_admin_only(new, {"saml": {"disabled": False}}, False)
        assert exc.value.status_code == 403


def _ldap(**config):
    return {"ldap": {"disabled": False, "ldap_config": config}}


class TestAdminRoleMappingAdminOnly:
    @pytest.mark.parametrize(
        "mapping",
        [
            {"role_default": "admin"},
            {"auto_register_roles": ["user", "admin"]},
            {"role_admin_ids": "cn=admins"},
        ],
    )
    def test_manager_adding_admin_mapping_is_forbidden(self, mapping):
        with pytest.raises(Error) as exc:
            _enforce_admin_role_mapping_admin_only(_ldap(**mapping), _ldap(), False)
        assert exc.value.status_code == 403
        assert exc.value.error["description_code"] == "role_mapping_admin_only"

    def test_admin_may_add_admin_mapping(self):
        _enforce_admin_role_mapping_admin_only(
            _ldap(role_default="admin"), _ldap(), True
        )  # no raise

    def test_manager_may_map_up_to_manager(self):
        _enforce_admin_role_mapping_admin_only(
            _ldap(role_default="manager", auto_register_roles=["manager", "user"]),
            _ldap(),
            False,
        )  # no raise

    def test_manager_resaving_stored_admin_mapping_allowed(self):
        # The DB keeps auto_register_roles as a comma-separated string.
        stored = _ldap(role_admin_ids="cn=admins", auto_register_roles="admin,user")
        new = _ldap(role_admin_ids="cn=admins", auto_register_roles=["user", "admin"])
        _enforce_admin_role_mapping_admin_only(new, stored, False)  # no raise

    def test_manager_changing_stored_admin_mapping_is_forbidden(self):
        with pytest.raises(Error):
            _enforce_admin_role_mapping_admin_only(
                _ldap(role_admin_ids="cn=everyone"),
                _ldap(role_admin_ids="cn=admins"),
                False,
            )


class TestAdminCapableProviderAdminOnly:
    def _stored(self):
        auth = _ldap(host="ldap.example.org", role_admin_ids="cn=admins")
        auth["ldap"].update({"config_source": "custom", "max_role": "admin"})
        return auth

    def test_manager_swapping_the_identity_source_is_forbidden(self):
        new = _ldap(host="evil.example.org", role_admin_ids="cn=admins")
        with pytest.raises(Error) as exc:
            _enforce_admin_capable_provider_admin_only(new, self._stored(), False)
        assert exc.value.status_code == 403
        assert (
            exc.value.error["description_code"] == "admin_capable_provider_admin_only"
        )

    def test_manager_switching_the_config_source_is_forbidden(self):
        new = {"ldap": {"config_source": "global"}}
        with pytest.raises(Error):
            _enforce_admin_capable_provider_admin_only(new, self._stored(), False)

    def test_manager_resaving_unchanged_or_toggling_is_allowed(self):
        new = _ldap(host="ldap.example.org", role_admin_ids="cn=admins")
        new["ldap"]["disabled"] = True
        _enforce_admin_capable_provider_admin_only(new, self._stored(), False)

    def test_admin_may_change_it(self):
        new = _ldap(host="evil.example.org")
        _enforce_admin_capable_provider_admin_only(new, self._stored(), True)

    def test_manager_may_change_a_provider_without_admin_cap(self):
        stored = _ldap(host="ldap.example.org")
        stored["ldap"]["config_source"] = "custom"
        _enforce_admin_capable_provider_admin_only(
            _ldap(host="other.example.org"), stored, False
        )
