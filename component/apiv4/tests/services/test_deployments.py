# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for DeploymentService — façade over CommonDeployments,
DesktopEvents, and RethinkDeployment. Tests pin the not-found
dispatch + the merged owned/co-owned listing.
"""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest
from api.services.deployments import DeploymentService
from api.services.error import Error

JWT_PAYLOAD = {
    "user_id": "u1",
    "category_id": "default",
    "group_id": "default-default",
    "role_id": "advanced",
}


class TestGetOwnedDeployments:
    @patch(
        "api.services.deployments.CommonDeployments.get_co_owned_deployments",
        return_value=[{"id": "d2"}],
    )
    @patch(
        "api.services.deployments.CommonDeployments.get_owned_deployments",
        return_value=[{"id": "d1"}],
    )
    def test_concatenates_owned_and_co_owned(self, _owned, _co_owned):
        result = DeploymentService.get_owned_deployments(JWT_PAYLOAD)
        # owned first, then co-owned (order documented by service)
        assert [d["id"] for d in result] == ["d1", "d2"]


class TestGetDeployment:
    @patch(
        "api.services.deployments.Caches.get_document",
        return_value=[],
    )
    @patch(
        "api.services.deployments.CommonDeploymentUsers.get_users_info",
        return_value=[{"id": "u1"}, {"id": "u2"}],
    )
    @patch(
        "api.services.deployments.CommonDeployments.retrieve_deployment",
        return_value={
            "id": "d1",
            "create_dict": [
                {"tag_desktop_id": "r1", "name": "Ubuntu", "template": "t1"},
                {"tag_desktop_id": "r2", "name": "Windows", "template": "t2"},
            ],
        },
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_computes_totals(self, _exists, _retrieve, _users, _cache):
        result = DeploymentService.get_deployment("d1")
        info = result["info"]
        assert info["total_users"] == 2
        assert info["desktops_each_user"] == 2
        assert info["total_desktops"] == 4  # len(create_dict) * total_users

    @patch("api.services.deployments.Caches.get_document", return_value=[])
    @patch(
        "api.services.deployments.CommonDeploymentUsers.get_users_info",
        return_value=[],
    )
    @patch(
        "api.services.deployments.CommonDeployments.retrieve_deployment",
        return_value={
            "id": "d1",
            "create_dict": [
                {"tag_desktop_id": "r1", "name": "Ubuntu", "template": "t1"},
                # Pre-release-184 rows carry no tag_desktop_id at all.
                {"name": "Legacy", "template": "t2"},
            ],
        },
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_exposes_create_dict_as_desktops(self, _exists, _retrieve, _users, _cache):
        # DeploymentDetail has no create_dict field, so the response model
        # would drop it; the matrix columns travel as ``desktops`` instead.
        desktops = DeploymentService.get_deployment("d1")["info"]["desktops"]
        assert [d["name"] for d in desktops] == ["Ubuntu", "Legacy"]
        assert desktops[0]["tag_desktop_id"] == "r1"
        assert desktops[1]["tag_desktop_id"] is None

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.get_deployment("ghost")

    @pytest.mark.parametrize(
        "co_owners, user_id, expected",
        [
            (["u9"], "u9", True),  # requester is a co-owner
            (["u9"], "owner", False),  # requester is the owner
            ([], "u9", False),  # nobody co-owns it
            (None, "u9", False),  # legacy row with no co_owners field
            (["u9"], None, False),  # anonymous/unknown requester
        ],
    )
    @patch(
        "api.services.deployments.CommonDeploymentUsers.get_users_info",
        return_value=[],
    )
    @patch(
        "api.services.deployments.CommonDeployments.retrieve_deployment",
        return_value={"id": "d1", "create_dict": [{}]},
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_flags_co_owner(
        self, _exists, _retrieve, _users, co_owners, user_id, expected
    ):
        """The detail payload must say whether the *requester* is a co-owner:
        the frontend hides owner-only actions (managing co-owners, deleting)
        on that flag, and PUT /co-owners is owner-only server-side."""
        with patch(
            "api.services.deployments.Caches.get_document", return_value=co_owners
        ):
            result = DeploymentService.get_deployment("d1", user_id)
        assert result["info"]["co_owner"] is expected


class TestGetDeploymentVideowall:
    @patch(
        "api.services.deployments.Caches.get_document",
        return_value=[
            {"tag_desktop_id": "r1", "name": "Ubuntu"},
            {"tag_desktop_id": "r2", "name": "Windows"},
        ],
    )
    @patch(
        "api.services.deployments.CommonDeploymentUsers.get_users_info",
        return_value=[{"id": "u1"}],
    )
    @patch(
        "api.services.deployments.CommonDeployments.get_deployment",
        return_value={
            "id": "d1",
            "desktops": [
                {"id": "a", "tag_desktop_id": "r2"},
                # Created before tag_desktop_id existed.
                {"id": "b", "tag_desktop_id": None},
            ],
        },
    )
    def test_groups_desktops_by_deployment_desktop(self, _get, _users, _cache):
        result = DeploymentService.get_deployment_videowall("d1")
        assert result["deployment_desktops"] == [
            {"tag_desktop_id": "r1", "name": "Ubuntu"},
            {"tag_desktop_id": "r2", "name": "Windows"},
        ]
        assert [d["tag_desktop_id"] for d in result["desktops"]] == ["r2", "r1"]


class TestDeleteDeployment:
    @patch(
        "api.services.deployments.DesktopEvents.deployment_delete",
        return_value="task-1",
    )
    def test_forwards_id_user_and_permanent(self, mock_delete):
        result = DeploymentService.delete_deployment("d1", user_id="u1", permanent=True)
        mock_delete.assert_called_once_with(
            deployment_id="d1", agent_id="u1", permanent=True
        )
        assert result == "task-1"


class TestCreateDeployment:
    @patch(
        "api.services.deployments.CommonDeployments.create",
        return_value="d-new",
    )
    def test_forwards_required_fields_and_defaults(self, mock_create):
        data = {
            "name": "Lab",
            "allowed": {"groups": ["g1"]},
            "desktops": [{"id": "tpl1"}],
        }
        result = DeploymentService.create_deployment(data, JWT_PAYLOAD)
        kwargs = mock_create.call_args.kwargs
        assert result == "d-new"
        assert kwargs["name"] == "Lab"
        # selected must carry all four allowed buckets so CommonDeployments
        # can index them directly; unset buckets default to False.
        assert kwargs["selected"] == {
            "groups": ["g1"],
            "users": False,
            "categories": False,
            "roles": False,
        }
        # Optional fields default
        assert kwargs["co_owners"] == []
        assert kwargs["visible"] is False
        assert kwargs["create_owner_desktop"] is True


class TestToggleVisibility:
    @patch("api.services.deployments.RethinkDeployment")
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_flips_tag_visible(self, _exists, mock_d):
        # The service now delegates to model.toggle_visible(stop_started_domains),
        # which cascades the new value to every tagged desktop instead of just
        # flipping the row's tag_visible.
        instance = mock_d.return_value
        DeploymentService.toggle_visibility("d1")
        instance.toggle_visible.assert_called_once_with(True)

    @patch("api.services.deployments.RethinkDeployment")
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_passes_stop_started_domains_through(self, _exists, mock_d):
        instance = mock_d.return_value
        DeploymentService.toggle_visibility("d1", stop_started_domains=False)
        instance.toggle_visible.assert_called_once_with(False)

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.toggle_visibility("ghost")


class TestGetDeploymentBastion:
    @patch(
        "api.services.deployments.Caches.get_document",
        return_value={"bastion": {"ssh": {"enabled": True, "port": 22}}},
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_returns_stored_config(self, _exists, _cache):
        result = DeploymentService.get_deployment_bastion("d1")
        assert result["ssh"]["enabled"] is True

    @patch("api.services.deployments.Caches.get_document", return_value={})
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_returns_defaults_when_unset(self, _exists, _cache):
        result = DeploymentService.get_deployment_bastion("d1")
        assert result == DeploymentService._default_bastion_config()

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.get_deployment_bastion("ghost")


class TestSetDeploymentBastion:
    @patch("api.services.deployments.BastionService.apply_bastion_config")
    @patch(
        "api.services.deployments.CommonDeploymentDesktops.get_desktop_ids",
        return_value=["desk-1", "desk-2"],
    )
    @patch("api.services.deployments.Caches.invalidate_cache")
    @patch("api.services.deployments.RethinkDeployment.update_document")
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_persists_and_applies_to_each_desktop(
        self, _exists, mock_update, _inval, _ids, mock_apply
    ):
        config = {
            "ssh": {"enabled": True, "port": 22},
            "http": {"enabled": False, "http_port": 80, "https_port": 443},
        }
        result = DeploymentService.set_deployment_bastion("d1", config)
        # persisted on the deployment doc
        assert mock_update.call_args[0][0] == "d1"
        assert mock_update.call_args[0][1]["bastion"]["ssh"]["enabled"] is True
        # applied to every desktop
        assert mock_apply.call_count == 2
        assert result["ssh"]["enabled"] is True

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.set_deployment_bastion("ghost", {})


class TestGetDeploymentDesktopBastion:
    @patch(
        "api.services.deployments.BastionService.get_desktop_bastion_active",
        return_value={"exists": True, "ssh": {"enabled": True, "port": 22}},
    )
    @patch("api.services.deployments.Caches.get_document", return_value="d1")
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_returns_status_for_member_desktop(self, _exists, _tag, _active):
        result = DeploymentService.get_deployment_desktop_bastion("d1", "desk-1")
        assert result["exists"] is True

    @patch("api.services.deployments.Caches.get_document", return_value="other-dep")
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_rejects_desktop_not_in_deployment(self, _exists, _tag):
        with pytest.raises(Error):
            DeploymentService.get_deployment_desktop_bastion("d1", "desk-x")


class TestCountRecreateDesktops:
    @patch(
        "api.services.deployments.CommonDeployments.count_recreate_desktops",
        return_value=3,
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_returns_the_common_count(self, _exists, _count):
        assert DeploymentService.count_recreate_desktops(JWT_PAYLOAD, "d1") == 3

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.count_recreate_desktops(JWT_PAYLOAD, "ghost")


class TestGetDeploymentUserDesktops:
    @patch(
        "api.services.deployments.CommonDeploymentDesktops.get_deployment_user_desktops",
        return_value=[
            {"id": "desk-1", "status": "CreatingDisk", "viewer": {}},
            {"id": "desk-2", "status": "Started", "viewer": {"passwd": "x"}},
        ],
    )
    @patch(
        "api.services.deployments.CommonDeployments.retrieve_user_deployment",
        return_value={"id": "d1"},
    )
    @patch(
        "api.services.deployments.CommonDeploymentUsers.get_users",
        return_value=["u1"],
    )
    @patch("api.services.deployments.RethinkUser.exists", return_value=True)
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_collapses_engine_internal_statuses(
        self, _exists, _user_exists, _users, _info, _desktops
    ):
        result = DeploymentService.get_deployment_user_desktops("d1", "u1")
        assert [d["status"] for d in result["desktops"]] == ["Creating", "Started"]

    @staticmethod
    def _desktops(rows):
        with (
            patch(
                "api.services.deployments.CommonDeploymentDesktops.get_deployment_user_desktops",
                return_value=rows,
            ),
            patch(
                "api.services.deployments.CommonDeployments.retrieve_user_deployment",
                return_value={"id": "d1"},
            ),
            patch(
                "api.services.deployments.CommonDeploymentUsers.get_users",
                return_value=["u1"],
            ),
            patch("api.services.deployments.RethinkUser.exists", return_value=True),
            patch(
                "api.services.deployments.RethinkDeployment.exists", return_value=True
            ),
            patch(
                "isardvdi_common.lib.domains.desktops.desktops.current_allowed_rdp_security",
                return_value=("rdp", "tls", "nla"),
            ),
        ):
            return DeploymentService.get_deployment_user_desktops("d1", "u1")[
                "desktops"
            ]

    @staticmethod
    def _row(viewer, interfaces=("default", "wireguard")):
        return {
            "id": "desk-1",
            "status": "Started",
            "viewer": viewer,
            "guest_properties": {
                "viewers": {
                    "browser_vnc": {"options": None},
                    "browser_rdp": {"options": None},
                    "file_rdpgw": {"options": None},
                }
            },
            "create_dict": {
                "hardware": {"interfaces": [{"id": i} for i in interfaces]}
            },
        }

    def test_started_wireguard_desktop_carries_ip_and_rdp(self):
        (desktop,) = self._desktops(
            [
                self._row(
                    {
                        "passwd": "x",
                        "guest_ip": "10.2.0.5",
                        "rdp": {"state": "ready", "protocol": "nla"},
                        "rdp_last": {"connected": True},
                    }
                )
            ]
        )
        assert desktop["ip"] == "10.2.0.5"
        assert desktop["rdp"] == {
            "state": "ready",
            "protocol": "nla",
            "last": {"connected": True},
        }
        assert "browser_rdp" in desktop["viewers"]

    def test_rdp_is_pending_until_the_vpn_reports_it(self):
        (desktop,) = self._desktops(
            [self._row({"passwd": "x", "guest_ip": "10.2.0.5"})]
        )
        assert desktop["rdp"] == {"state": "pending"}

    def test_desktop_without_guest_ip_is_waiting_for_it(self):
        (desktop,) = self._desktops([self._row({"passwd": "x"})])
        assert desktop["status"] == "WaitingIP"
        assert desktop.get("ip") is None
        assert desktop.get("rdp") is None

    def test_desktop_without_wireguard_offers_no_rdp_viewer(self):
        (desktop,) = self._desktops(
            [self._row({"passwd": "x"}, interfaces=("default",))]
        )
        assert desktop["viewers"] == ["browser_vnc"]
        assert desktop.get("ip") is None

    def test_viewer_password_is_not_returned(self):
        (desktop,) = self._desktops(
            [self._row({"passwd": "secret", "guest_ip": "10.2.0.5"})]
        )
        assert "viewer" not in desktop
        assert "create_dict" not in desktop

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.get_deployment_user_desktops("ghost", "u1")


class TestBastionCsv:
    @patch(
        "api.services.deployments.BastionService.get_admin_bastion_config",
        return_value={"bastion_domain": "bastion.example", "bastion_ssh_port": "443"},
    )
    @patch("api.services.deployments.Targets.get_domain_target")
    @patch("api.services.deployments.Caches.get_document")
    @patch(
        "api.services.deployments.CommonDeploymentDesktops.get_desktop_ids",
        return_value=["desk-1"],
    )
    @patch("api.services.deployments.RethinkDeployment.exists", return_value=True)
    def test_emits_header_and_row(self, _exists, _ids, mock_cache, mock_target, _cfg):
        def cache_side_effect(table, item_id, *args, **kwargs):
            if table == "domains":
                return {"user": "u1", "name": "Desk One", "status": "Started"}
            if table == "users":
                return {"username": "alice", "email": "a@example.com"}
            return None

        mock_cache.side_effect = cache_side_effect
        mock_target.return_value = {
            "id": "aaaa-bbbb",
            "ssh": {"enabled": True, "port": 22},
            "http": {"enabled": False, "http_port": 80, "https_port": 443},
            "domains": [],
        }
        csv_text = DeploymentService.bastion_csv("d1")
        lines = csv_text.strip().split("\n")
        assert lines[0].startswith("username,email,desktop_name")
        assert "alice" in lines[1]
        assert "ssh aaaa-bbbb@bastion.example" in lines[1]

    @patch("api.services.deployments.RethinkDeployment.exists", return_value=False)
    def test_raises_not_found(self, _exists):
        with pytest.raises(Error):
            DeploymentService.bastion_csv("ghost")


class TestUpdateDeployment:
    """Every check runs first and the steps that delete desktops run last.

    Desktops are created in the background, so the ones the edit adds are
    created in a single pass once the whole edit is applied: a second pass
    duplicates them and an earlier one builds them from the pre-edit desktops.
    Only the added users and desktop types get desktops: one the owner
    deleted stays deleted.
    """

    STEPS = (
        "validate_deployment_edit",
        "edit_deployment_desktops",
        "add_desktops_to_deployment",
        "remove_desktops_from_deployment",
        "edit_deployment_data",
        "create_added_desktops",
    )

    @pytest.fixture
    def common(self):
        manager = MagicMock()
        with ExitStack() as stack:
            for step in self.STEPS:
                mock = stack.enter_context(
                    patch(f"api.services.deployments.CommonDeployments.{step}")
                )
                manager.attach_mock(mock, step)
            # Nothing is added unless a test says so
            manager.add_desktops_to_deployment.return_value = []
            manager.edit_deployment_data.return_value = []
            stack.enter_context(
                patch(
                    "api.services.deployments.CommonDeploymentUsers.get_selected_users"
                )
            )
            stack.enter_context(
                patch("api.services.deployments.Helpers.check_duplicate")
            )
            caches = stack.enter_context(patch("api.services.deployments.Caches"))
            caches.get_document.return_value = {"create_dict": [{}, {}]}
            stack.enter_context(
                patch(
                    "api.services.deployments.RethinkDeployment.get",
                    return_value={
                        "create_dict": [
                            {"name": "A", "tag_desktop_id": "t1"},
                            {"name": "B", "tag_desktop_id": "t2"},
                        ],
                        "allowed": {"users": ["u1", "u3"], "groups": False},
                    },
                )
            )
            yield manager

    def test_creates_the_added_desktops_once_after_the_whole_edit(self, common):
        common.add_desktops_to_deployment.return_value = ["t3"]
        common.edit_deployment_data.return_value = ["u2"]
        DeploymentService.update_deployment(
            JWT_PAYLOAD,
            "d1",
            {
                "name": "Lab",
                "allowed": {"users": ["u1", "u2", "u3"], "groups": False},
                "desktops_to_edit": [{"tag_desktop_id": "t1", "name": "A2"}],
                "desktops_to_create": [{"template_id": "tpl", "name": "C"}],
                "desktops_to_delete": ["t2"],
            },
        )
        assert [name for name, _, _ in common.mock_calls] == list(self.STEPS)
        common.create_added_desktops.assert_called_once_with(
            JWT_PAYLOAD, "d1", user_ids=["u2"], tag_desktop_ids=["t3"]
        )
        assert (
            "create_desktops" not in common.add_desktops_to_deployment.call_args.kwargs
        )

    def test_new_alloweds_alone_create_the_added_users_desktops(self, common):
        common.edit_deployment_data.return_value = ["u2"]
        DeploymentService.update_deployment(
            JWT_PAYLOAD,
            "d1",
            {"allowed": {"users": ["u1", "u2", "u3"], "groups": False}},
        )
        assert [name for name, _, _ in common.mock_calls] == [
            "validate_deployment_edit",
            "edit_deployment_data",
            "create_added_desktops",
        ]
        common.create_added_desktops.assert_called_once_with(
            JWT_PAYLOAD, "d1", user_ids=["u2"], tag_desktop_ids=[]
        )

    def test_unchanged_alloweds_are_no_users_edit(self, common):
        # The Vue 3 form sends the stored alloweds back, in any order
        DeploymentService.update_deployment(
            JWT_PAYLOAD,
            "d1",
            {
                "description": "Updated",
                "allowed": {"users": ["u3", "u1"], "groups": False},
            },
        )
        validated = common.validate_deployment_edit.call_args.args[2]
        assert "allowed" not in validated
        assert "allowed" not in common.edit_deployment_data.call_args.args[2]
        common.create_added_desktops.assert_not_called()

    def test_a_rejected_validation_writes_nothing(self, common):
        common.validate_deployment_edit.side_effect = Error(
            "precondition_required", description_code="template_not_ready"
        )
        with pytest.raises(Error):
            DeploymentService.update_deployment(
                JWT_PAYLOAD,
                "d1",
                {
                    "allowed": {"users": ["u1", "u2"], "groups": False},
                    "desktops_to_edit": [{"tag_desktop_id": "t1", "name": "A2"}],
                    "desktops_to_delete": ["t2"],
                },
            )
        assert [name for name, _, _ in common.mock_calls] == [
            "validate_deployment_edit"
        ]

    def test_plain_edit_creates_no_desktops(self, common):
        DeploymentService.update_deployment(
            JWT_PAYLOAD, "d1", {"name": "Lab", "description": "Updated"}
        )
        common.create_added_desktops.assert_not_called()
