# SPDX-License-Identifier: AGPL-3.0-or-later

"""get_allowed_table: 404 for a missing row; a row without allowed still enriches."""

from unittest.mock import patch

import pytest
from api.services.admin.alloweds import AdminAllowedsService
from api.services.error import Error

ADMIN = {"user_id": "u-admin", "category_id": "default", "role_id": "admin"}


class TestGetAllowedTableMissingItem:
    @patch("api.services.admin.alloweds.Alloweds.get_item_allowed_dict")
    def test_missing_item_raises_not_found(self, mock_get):
        mock_get.return_value = None
        with pytest.raises(Error) as excinfo:
            AdminAllowedsService.get_allowed_table("media", {"id": "ghost"}, ADMIN)
        assert excinfo.value.status_code == 404

    @patch("api.services.admin.alloweds.Alloweds.get_allowed")
    @patch("api.services.admin.alloweds.Alloweds.get_item_allowed_dict")
    def test_item_without_allowed_field_is_not_missing(self, mock_get, mock_enrich):
        """A row that exists but has no ACL is not a 404."""
        mock_get.return_value = {}
        mock_enrich.return_value = {
            "roles": [],
            "categories": [],
            "groups": [],
            "users": [],
        }
        result = AdminAllowedsService.get_allowed_table("media", {"id": "m-1"}, ADMIN)
        mock_enrich.assert_called_once_with({})
        assert result["roles"] == []

    @patch("api.services.admin.alloweds.Alloweds.get_allowed")
    @patch("api.services.admin.alloweds.Alloweds.get_item_allowed_dict")
    def test_present_item_is_enriched(self, mock_get, mock_enrich):
        mock_get.return_value = {"users": ["u-a"]}
        mock_enrich.return_value = {"users": [{"id": "u-a", "name": "A"}]}
        result = AdminAllowedsService.get_allowed_table("media", {"id": "m-1"}, ADMIN)
        mock_enrich.assert_called_once_with({"users": ["u-a"]})
        assert result["users"][0]["id"] == "u-a"
