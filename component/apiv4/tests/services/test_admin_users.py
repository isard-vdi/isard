# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for AdminUsersService — large façade. Covers the simple
ownership checks, impersonation gate, raw delegates, and a few of
the admin-list/get methods. Full create/edit-flow tests live in
the routes/tests/ layer where MockThink is set up.
"""

from unittest.mock import MagicMock, patch

import pytest
from api.services.admin.users import AdminUsersService
from api.services.error import Error

JWT_PAYLOAD = {"user_id": "u-admin", "category_id": "default", "role_id": "admin"}


class TestOwnership:
    @patch("api.services.admin.users.Helpers.owns_user_id")
    def test_owns_user_id_delegates(self, mock_owns):
        AdminUsersService.owns_user_id(JWT_PAYLOAD, "u1")
        mock_owns.assert_called_once_with(JWT_PAYLOAD, "u1")

    @patch("api.services.admin.users.Helpers.owns_category_id")
    def test_owns_category_id_delegates(self, mock_owns):
        AdminUsersService.owns_category_id(JWT_PAYLOAD, "cat1")
        mock_owns.assert_called_once_with(JWT_PAYLOAD, "cat1")

    @patch("api.services.admin.users.Quotas.get_applied_quota")
    @patch(
        "api.services.admin.users.Helpers.owns_user_id",
        side_effect=Error("forbidden", "foreign category"),
    )
    def test_applied_quota_refuses_a_foreign_user(self, mock_owns, mock_quota):
        manager = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}
        with pytest.raises(Error):
            AdminUsersService.get_user_applied_quota(manager, "u-foreign")
        mock_owns.assert_called_once_with(manager, "u-foreign")
        mock_quota.assert_not_called()

    @patch("api.services.admin.users.Quotas.get_applied_quota", return_value={"q": 1})
    @patch("api.services.admin.users.Helpers.owns_user_id")
    def test_applied_quota_still_serves_an_owned_user(self, mock_owns, mock_quota):
        assert AdminUsersService.get_user_applied_quota(JWT_PAYLOAD, "u1") == {"q": 1}
        mock_quota.assert_called_once_with("u1")


class TestRoleElevation:
    """Regression tests for ``_check_role_elevation``."""

    MANAGER = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}
    ADMIN = {"user_id": "u-admin", "category_id": "default", "role_id": "admin"}

    def test_no_role_field_is_noop(self):
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"name": "x"}, "user"
        )

    def test_role_none_is_noop(self):
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"role": None}, "user"
        )

    def test_manager_cannot_grant_admin(self):
        with pytest.raises(Error) as exc:
            AdminUsersService._check_role_elevation(
                self.MANAGER, "u-victim", {"role": "admin"}, "user"
            )
        assert "Cannot grant role 'admin' from role 'manager'" in str(exc.value)

    def test_manager_can_grant_manager(self):
        # Equal-rank grant is allowed; only granting above the caller is blocked.
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"role": "manager"}, "user"
        )

    def test_manager_can_grant_advanced(self):
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"role": "advanced"}, "user"
        )

    def test_admin_can_grant_admin(self):
        AdminUsersService._check_role_elevation(
            self.ADMIN, "u-victim", {"role": "admin"}, "user"
        )

    def test_self_role_change_is_rejected(self):
        with pytest.raises(Error) as exc:
            AdminUsersService._check_role_elevation(
                self.ADMIN, "u-admin", {"role": "manager"}, "admin"
            )
        assert "Cannot mutate own role" in str(exc.value)

    def test_self_role_noop_value_passes(self):
        AdminUsersService._check_role_elevation(
            self.ADMIN, "u-admin", {"role": "admin"}, "admin"
        )

    def test_unknown_role_rejected(self):
        with pytest.raises(Error) as exc:
            AdminUsersService._check_role_elevation(
                self.ADMIN, "u-victim", {"role": "superadmin"}, "user"
            )
        assert "Unknown role 'superadmin'" in str(exc.value)

    def test_manager_cannot_demote_an_admin(self):
        with pytest.raises(Error) as exc:
            AdminUsersService._check_role_elevation(
                self.MANAGER, "u-victim", {"role": "user"}, "admin"
            )
        assert "Cannot change the role of a 'admin' from role 'manager'" in str(
            exc.value
        )

    def test_manager_can_change_a_peer_manager(self):
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"role": "advanced"}, "manager"
        )

    def test_unchanged_role_is_noop(self):
        # Re-sending the target's current role is not an elevation.
        AdminUsersService._check_role_elevation(
            self.MANAGER, "u-victim", {"role": "admin"}, "admin"
        )


class TestRoleElevationEntryPoints:
    """The gate must be reached from every path that writes ``role``."""

    MANAGER = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}

    class _Reached(Exception):
        pass

    @patch("api.services.admin.users.AdminUsersService.owns_category_id")
    @patch("api.services.admin.users.AdminUsersService._check_duplicate_user")
    def test_create_user_rejects_manager_granting_admin(self, _dup, _owns):
        with pytest.raises(Error) as exc:
            AdminUsersService.create_user(
                self.MANAGER,
                {
                    "username": "victim",
                    "provider": "local",
                    "category": "cat-a",
                    "group": "grp-a",
                    "role": "admin",
                    "password": "x",
                },
            )
        assert "Cannot grant role 'admin' from role 'manager'" in str(exc.value)

    @patch("api.services.admin.users.AdminUsersService.owns_category_id")
    @patch("api.services.admin.users.AdminUsersService._check_duplicate_user")
    def test_create_user_checks_with_no_current_role(self, _dup, _owns):
        seen = {}

        def spy(payload, user_id, data, current_role):
            seen.update(
                payload=payload,
                user_id=user_id,
                role=data.get("role"),
                current_role=current_role,
            )
            raise self._Reached

        with patch.object(
            AdminUsersService, "_check_role_elevation", staticmethod(spy)
        ):
            with pytest.raises(self._Reached):
                AdminUsersService.create_user(
                    self.MANAGER,
                    {
                        "username": "victim",
                        "provider": "local",
                        "category": "cat-a",
                        "group": "grp-a",
                        "role": "advanced",
                        "password": "x",
                    },
                )
        assert seen["current_role"] is None, (
            "a new user has no previous role, so any role above the caller's "
            "rank must be refused"
        )
        assert seen["role"] == "advanced"

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_edit_csv_rejects_manager_demoting_an_admin(self, _owns, cached, update):
        cached.return_value = {"id": "u-victim", "role": "admin"}
        with pytest.raises(Error):
            AdminUsersService.edit_csv_users(
                self.MANAGER, {"users": [{"id": "u-victim", "role": "user"}]}
            )
        update.assert_not_called()

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_edit_csv_rejects_manager_granting_admin(self, _owns, cached, update):
        cached.return_value = {"id": "u-victim", "role": "user"}
        with pytest.raises(Error) as exc:
            AdminUsersService.edit_csv_users(
                self.MANAGER, {"users": [{"id": "u-victim", "role": "admin"}]}
            )
        assert "Cannot grant role 'admin' from role 'manager'" in str(exc.value)
        update.assert_not_called()

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_edit_csv_applies_nothing_when_a_later_row_is_refused(
        self, _owns, cached, update
    ):
        cached.return_value = {"id": "whatever", "role": "user"}
        with pytest.raises(Error):
            AdminUsersService.edit_csv_users(
                self.MANAGER,
                {
                    "users": [
                        {"id": "u-ok", "name": "fine"},
                        {"id": "u-victim", "role": "admin"},
                    ]
                },
            )
        assert update.call_count == 0, (
            "rows must be authorised before any of them is written, or a "
            "refusal halfway through leaves the earlier ones applied"
        )

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_edit_csv_allows_a_grant_within_rank(self, _owns, cached, update):
        cached.return_value = {"id": "u-victim", "role": "user"}
        AdminUsersService.edit_csv_users(
            self.MANAGER, {"users": [{"id": "u-victim", "role": "advanced"}]}
        )
        assert update.call_count == 1
        assert update.call_args[0][1]["role"] == "advanced"

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_edit_csv_rejects_self_role_change(self, _owns, cached, update):
        cached.return_value = {"id": "u-mgr", "role": "manager"}
        with pytest.raises(Error) as exc:
            AdminUsersService.edit_csv_users(
                self.MANAGER, {"users": [{"id": "u-mgr", "role": "advanced"}]}
            )
        assert "Cannot mutate own role" in str(exc.value)
        update.assert_not_called()


class TestEditCsvUsersGuards:
    """CSV edit runs the checks ``update_user`` runs on the columns it keeps."""

    MANAGER = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}
    DOCS = {
        "users": {"id": "u-victim", "role": "user", "category": "cat-a"},
        "groups": {"id": "g-foreign", "name": "Foreign", "parent_category": "cat-b"},
        "categories": {"id": "cat-a", "name": "Cat A"},
    }

    def _doc(self, table, item_id, *args, **kwargs):
        return dict(self.DOCS[table], id=item_id)

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_refuses_a_secondary_group_of_another_category(self, _owns, cached, update):
        cached.side_effect = self._doc
        with pytest.raises(Error) as exc:
            AdminUsersService.edit_csv_users(
                self.MANAGER,
                {
                    "users": [
                        {"id": "u-ok", "name": "fine"},
                        {"id": "u-victim", "secondary_groups": ["g-foreign"]},
                    ]
                },
            )
        assert exc.value.status_code == 403
        update.assert_not_called()

    @patch("api.services.admin.users.CommonUsers.update_user")
    @patch("api.services.admin.users.Caches.get_document")
    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    def test_refuses_deactivating_the_callers_own_account(self, _owns, cached, update):
        cached.side_effect = self._doc
        with pytest.raises(Error) as exc:
            AdminUsersService.edit_csv_users(
                self.MANAGER, {"users": [{"id": "u-mgr", "active": False}]}
            )
        assert "Can not deactivate your own account" in str(exc.value)
        update.assert_not_called()


class TestGetImpersonateJwt:
    ADMIN = {"user_id": "u-admin", "category_id": "default", "role_id": "admin"}
    MANAGER = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u1", "role": "user"},
    )
    @patch(
        "api.services.admin.users.CommonUsers.gen_impersonate_jwt",
        return_value="jwt-string",
    )
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_admin_can_impersonate_lower_rank(self, _exists, mock_gen, _get):
        assert AdminUsersService.get_impersonate_jwt(self.ADMIN, "u1") == "jwt-string"
        mock_gen.assert_called_once_with("u1")

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u-target-admin", "role": "admin"},
    )
    @patch(
        "api.services.admin.users.CommonUsers.gen_impersonate_jwt",
        return_value="jwt-string",
    )
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_manager_cannot_impersonate_admin(self, _exists, _gen, _get):
        with pytest.raises(Error) as exc:
            AdminUsersService.get_impersonate_jwt(self.MANAGER, "u-target-admin")
        assert "Cannot impersonate" in str(exc.value)

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u-target-mgr", "role": "manager"},
    )
    @patch(
        "api.services.admin.users.CommonUsers.gen_impersonate_jwt",
        return_value="jwt-string",
    )
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_manager_can_impersonate_peer_manager(self, _exists, mock_gen, _get):
        assert (
            AdminUsersService.get_impersonate_jwt(self.MANAGER, "u-target-mgr")
            == "jwt-string"
        )

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u-advanced", "role": "advanced"},
    )
    @patch(
        "api.services.admin.users.CommonUsers.gen_impersonate_jwt",
        return_value="jwt-string",
    )
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_manager_can_impersonate_advanced(self, _exists, mock_gen, _get):
        assert (
            AdminUsersService.get_impersonate_jwt(self.MANAGER, "u-advanced")
            == "jwt-string"
        )

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u-peer-admin", "role": "admin"},
    )
    @patch(
        "api.services.admin.users.CommonUsers.gen_impersonate_jwt",
        return_value="jwt-string",
    )
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_admin_can_impersonate_peer_admin(self, _exists, mock_gen, _get):
        assert (
            AdminUsersService.get_impersonate_jwt(self.ADMIN, "u-peer-admin")
            == "jwt-string"
        )

    @patch("api.services.admin.users.RethinkUser.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            AdminUsersService.get_impersonate_jwt(self.ADMIN, "ghost")


class TestUserExists:
    @patch("api.services.admin.users.RethinkUser.exists", return_value=True)
    def test_returns_true(self, _exists):
        assert AdminUsersService.user_exists("u1") is True

    @patch("api.services.admin.users.RethinkUser.exists", return_value=False)
    def test_returns_false(self, _exists):
        assert AdminUsersService.user_exists("ghost") is False


class TestRawDelegates:
    @patch(
        "api.services.admin.users.CommonUsers.get_user_full_data",
        return_value={"id": "u1"},
    )
    def test_full_data_delegates(self, mock_get):
        assert AdminUsersService.get_user_full_data("u1") == {"id": "u1"}
        mock_get.assert_called_once_with("u1")

    @patch(
        "api.services.admin.users.CommonUsers.get_user",
        return_value={"id": "u1"},
    )
    def test_raw_user_delegates(self, mock_get):
        assert AdminUsersService.get_user_raw("u1") == {"id": "u1"}

    @patch(
        "api.services.admin.users.CommonUsers.admin_list_users",
        return_value=[{"id": "u1"}, {"id": "u2"}],
    )
    def test_list_users_forwards_filters(self, mock_list):
        AdminUsersService.list_users(nav="admin", category_id="default")
        mock_list.assert_called_once_with("admin", "default")


class TestGetUserTemplates:
    """The route validates each row against ``AdminUserTemplateItem``, so a row
    the model rejects reaches the caller as a 500."""

    ROW = {
        "id": "t1",
        "name": "Plantilla",
        "icon": "fa-desktop",
        "image": {"id": "img-1", "type": "stock", "url": "/img.png"},
        "description": "d",
    }

    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    @patch("api.services.admin.users.DomainsProcessed.list_by_kind_user")
    def test_row_validates_against_the_response_model(self, mock_list, _owns):
        from api.schemas.admin.users import AdminUserTemplateItem

        mock_list.return_value = [self.ROW]
        rows = AdminUsersService.get_user_templates(JWT_PAYLOAD, "u1")
        AdminUserTemplateItem(**rows[0])

    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    @patch("api.services.admin.users.DomainsProcessed.list_by_kind_user")
    def test_image_is_asked_for_and_carried(self, mock_list, _owns):
        mock_list.return_value = [self.ROW]
        rows = AdminUsersService.get_user_templates(JWT_PAYLOAD, "u1")
        assert "image" in mock_list.call_args[0][2]
        assert rows[0]["image"] == self.ROW["image"]

    @patch("api.services.admin.users.AdminUsersService.owns_user_id")
    @patch("api.services.admin.users.DomainsProcessed.list_by_kind_user")
    def test_a_row_without_an_image_still_validates(self, mock_list, _owns):
        from api.schemas.admin.users import AdminUserTemplateItem

        row = {k: v for k, v in self.ROW.items() if k != "image"}
        mock_list.return_value = [row]
        rows = AdminUsersService.get_user_templates(JWT_PAYLOAD, "u1")
        assert rows[0]["image"] is None
        AdminUserTemplateItem(**rows[0])


class TestSearchUsers:
    """The change-owner pickers label each user ``Name [uid] (Category)``
    and let the admin type either the name or the uid."""

    MANAGER = {"user_id": "u-mgr", "category_id": "cat-a", "role_id": "manager"}

    @patch("api.services.admin.users.Alloweds.get_table_term")
    def test_admin_matches_name_or_uid_and_returns_category_name(self, mock_term):
        AdminUsersService.search_users(JWT_PAYLOAD, "jdoe")
        args, kwargs = mock_term.call_args
        assert args == ("users", ["name", "uid"], "jdoe")
        assert {"uid", "category_name"} <= set(kwargs["pluck"])

    @patch("api.services.admin.users.Alloweds.get_table_term")
    def test_manager_matches_name_or_uid_within_own_category(self, mock_term):
        AdminUsersService.search_users(self.MANAGER, "jdoe")
        args, kwargs = mock_term.call_args
        assert args == ("users", ["name", "uid"], "jdoe")
        assert {"uid", "category_name"} <= set(kwargs["pluck"])
        assert kwargs["index_key"] == "category"
        assert kwargs["index_value"] == "cat-a"


class TestGroupQuotaLimitsMissingGroup:
    @patch("api.services.admin.users.Caches.get_document", return_value=None)
    def test_update_group_quota_404_when_group_missing(self, _mock):
        with pytest.raises(Error) as exc:
            AdminUsersService.update_group_quota(
                JWT_PAYLOAD, "no-such-group", {"quota": False}
            )
        assert exc.value.args[0] == "not_found"

    @patch(
        "api.services.admin.users.Caches.get_document",
        side_effect=ValueError("missing"),
    )
    def test_update_group_quota_404_when_cache_raises(self, _mock):
        with pytest.raises(Error) as exc:
            AdminUsersService.update_group_quota(
                JWT_PAYLOAD, "no-such-group", {"quota": False}
            )
        assert exc.value.args[0] == "not_found"

    @patch("api.services.admin.users.Caches.get_document", return_value=None)
    def test_update_group_limits_404_when_group_missing(self, _mock):
        with pytest.raises(Error) as exc:
            AdminUsersService.update_group_limits(
                JWT_PAYLOAD, "no-such-group", {"limits": False}
            )
        assert exc.value.args[0] == "not_found"


class TestMissingIdAnswersNotFound:
    """A missing id answers not_found; the stub honours ``get_document(required=)``."""

    MISSING = "00000000-0000-0000-0000-000000000000"

    @staticmethod
    def _reader(present=None):
        rows = present or {}

        def _get_document(table, item_id, keys=None, invalidate=False, required=False):
            row = rows.get((table, item_id))
            if row is None and required:
                raise Error(
                    "not_found",
                    f"Document {table} {item_id} not found",
                    description_code="not_found",
                )
            return row

        return _get_document

    def _assert_not_found(self, exc_info):
        assert exc_info.value.error["error"] == "not_found"
        assert exc_info.value.error["description_code"] == "not_found"

    def test_update_user(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_user(JWT_PAYLOAD, self.MISSING, {"name": "x"})
        self._assert_not_found(exc)

    def test_update_multiple_users(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_multiple_users(
                JWT_PAYLOAD, {"ids": [self.MISSING]}, MagicMock()
            )
        self._assert_not_found(exc)

    def test_update_secondary_groups(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_secondary_groups(
                JWT_PAYLOAD, "add", {"ids": [], "secondary_groups": [self.MISSING]}
            )
        self._assert_not_found(exc)

    def test_update_group(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_group(JWT_PAYLOAD, self.MISSING, {"name": "x"})
        self._assert_not_found(exc)

    def test_update_group_quota(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_group_quota(
                JWT_PAYLOAD, self.MISSING, {"quota": {}}
            )
        self._assert_not_found(exc)

    def test_update_group_limits(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.update_group_limits(
                JWT_PAYLOAD, self.MISSING, {"limits": {}}
            )
        self._assert_not_found(exc)

    def test_group_delete_checks(self):
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader()
        ), pytest.raises(Error) as exc:
            AdminUsersService.group_delete_checks(JWT_PAYLOAD, [self.MISSING])
        self._assert_not_found(exc)

    @patch("api.services.admin.users.AdminTablesService.update_table_item")
    @patch("api.services.admin.users.AdminUsersService._check_duplicate")
    def test_a_group_that_is_there_still_updates(self, mock_dup, mock_update):
        """The guard must not swallow rows that exist."""
        present = {("groups", "g1"): {"id": "g1", "parent_category": "cat-a"}}
        with patch(
            "api.services.admin.users.Caches.get_document", self._reader(present)
        ):
            AdminUsersService.update_group(JWT_PAYLOAD, "g1", {"name": "x"})
        mock_dup.assert_called_once()
        mock_update.assert_called_once()
