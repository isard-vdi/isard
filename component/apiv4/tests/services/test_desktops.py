# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for DesktopService — partial coverage of the highest-traffic
service in apiv4. Tests focus on dispatcher/forward methods that are
safe to mock; full creation-flow tests would require a live MockThink
DB and live up to the routes/tests/ layer.
"""

from unittest.mock import MagicMock, patch

import pytest
from api.services.desktops import DesktopService
from api.services.error import Error

JWT_PAYLOAD = {
    "user_id": "u1",
    "category_id": "default",
    "group_id": "default-default",
    "role_id": "user",
}


class TestGetUserAllowedReservables:
    """The picker must list exactly what creation accepts."""

    @patch(
        "api.services.desktops.Quotas.get_hardware_kind_allowed",
        return_value={"reservables": {"vgpus": [{"id": "vgpu-1", "name": "T4"}]}},
    )
    def test_uses_the_same_source_as_creation(self, mock_quotas):
        vgpus = DesktopService.get_user_allowed_reservables(JWT_PAYLOAD)

        mock_quotas.assert_called_once_with(JWT_PAYLOAD, "reservables")
        assert vgpus == [{"id": "vgpu-1", "name": "T4"}]


class TestCreateDesktopGuards:
    @patch("api.services.desktops.RethinkUser.exists", return_value=False)
    def test_raises_not_found_for_unknown_user(self, _exists):
        # Build a minimal stand-in for the request body — only the
        # template_id field is touched before the user-existence guard
        # kicks in.
        from types import SimpleNamespace

        data = SimpleNamespace(
            template_id="t1",
            name="d1",
            description="",
            persistent=True,
            hardware=None,
            guest_properties=None,
            reservables=None,
            image=None,
            bastion_target=None,
        )
        with pytest.raises(Error):
            DesktopService.create_desktop("ghost", data)


class TestCreateDesktopQuotas:
    """``desktop_create``'s used counter only includes persistent desktops, so
    gating a temporal one with it would never bound it."""

    def _data(self, persistent, booking_end=None):
        from types import SimpleNamespace

        return SimpleNamespace(
            template_id="t1",
            name="d1",
            description="",
            persistent=persistent,
            hardware=None,
            guest_properties=None,
            reservables=None,
            image=None,
            bastion_target=None,
            booking_end=booking_end,
        )

    @patch(
        "api.services.desktops.CommonDesktopsNonpersistent.new_desktop",
        return_value="np-1",
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch("api.services.desktops.Helpers.gen_payload_from_user", return_value={})
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_nonpersistent_checks_volatile_quota(self, _exists, quotas, *_mocks, **__):
        desktop_id = DesktopService.create_desktop("u1", self._data(persistent=False))

        assert desktop_id == "np-1"
        quotas.volatile_create.assert_called_once_with("u1")
        quotas.desktop_start.assert_called_once_with("u1", "t1", hardware={})
        quotas.desktop_create.assert_not_called()

    @patch(
        "api.services.desktops.CommonDesktopsNonpersistent.new_desktop",
        return_value="np-1",
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch("api.services.desktops.Helpers.gen_payload_from_user", return_value={})
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_the_booking_end_reaches_common_as_a_formatted_string(
        self, _exists, _quotas, *_mocks, **__
    ):
        """``BookingsProcessed.add`` parses ``"%Y-%m-%dT%H:%M%z"``, so the
        service converts rather than letting a datetime reach ``_common``."""
        from datetime import datetime, timezone

        new_desktop = _mocks[-1]
        end = datetime(2026, 9, 7, 18, 30, tzinfo=timezone.utc)

        DesktopService.create_desktop(
            "u1", self._data(persistent=False, booking_end=end)
        )

        assert new_desktop.call_args.kwargs["booking_end"] == "2026-09-07T18:30+0000"

    @patch(
        "api.services.desktops.CommonDesktopsNonpersistent.new_desktop",
        return_value="np-1",
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch("api.services.desktops.Helpers.gen_payload_from_user", return_value={})
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_start_quota_checks_the_submitted_hardware(
        self, _exists, quotas, *_mocks, **__
    ):
        """The template's own hardware would refuse a create that fits: the
        desktop is started with what the form sent."""
        data = self._data(persistent=False)
        data.hardware = MagicMock()
        data.hardware.model_dump.return_value = {"memory": 0.5, "vcpus": 1}

        DesktopService.create_desktop("u1", data)

        quotas.desktop_start.assert_called_once_with(
            "u1", "t1", hardware={"memory": 524288, "vcpus": 1}
        )

    @patch(
        "api.services.desktops.CommonDesktops.new_from_template",
        return_value={"id": "p-1"},
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch("api.services.desktops.Helpers.gen_payload_from_user", return_value={})
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_persistent_checks_desktop_quota(self, _exists, quotas, *_mocks, **__):
        desktop_id = DesktopService.create_desktop("u1", self._data(persistent=True))

        assert desktop_id == "p-1"
        quotas.desktop_create.assert_called_once_with("u1")
        quotas.volatile_create.assert_not_called()

    def _create_with_nested_virtualization(self, new_from_template):
        data = self._data(persistent=True)
        data.hardware = MagicMock()
        data.hardware.model_dump.return_value = {
            "virtualization_nested": True,
            "vcpus": 2,
        }

        DesktopService.create_desktop("u1", data)

        return new_from_template.call_args.kwargs["new_data"]["hardware"]

    @patch(
        "api.services.desktops.CommonDesktops.new_from_template",
        return_value={"id": "p-1"},
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch(
        "api.services.desktops.Helpers.gen_payload_from_user",
        return_value={"role_id": "advanced"},
    )
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_nested_virtualization_dropped_for_a_non_admin(self, *mocks):
        """Nested virtualization passes the host CPU through, so only admins
        and managers may switch it on; the template's value is kept."""
        hardware = self._create_with_nested_virtualization(mocks[-1])

        assert hardware == {"vcpus": 2}

    @patch(
        "api.services.desktops.CommonDesktops.new_from_template",
        return_value={"id": "p-1"},
    )
    @patch("api.services.desktops.Helpers.check_user_duplicated_domain_name")
    @patch("api.services.desktops.Alloweds.is_allowed", return_value=True)
    @patch(
        "api.services.desktops.Helpers.gen_payload_from_user",
        return_value={"role_id": "manager"},
    )
    @patch("api.services.desktops.CommonTemplates.check_template_status")
    @patch("api.services.desktops.CommonTemplates.get_template", return_value={})
    @patch("api.services.desktops.Quotas")
    @patch("api.services.desktops.RethinkUser.exists", return_value=True)
    def test_nested_virtualization_kept_for_a_manager(self, *mocks):
        hardware = self._create_with_nested_virtualization(mocks[-1])

        assert hardware == {"virtualization_nested": True, "vcpus": 2}


class TestCreateNonpersistentDesktop:
    @patch("api.services.desktops.RethinkUser.exists", return_value=False)
    def test_raises_not_found_for_unknown_user(self, _exists):
        with pytest.raises(Error):
            DesktopService.create_nonpersistent_desktop({"user_id": "ghost"}, "t1")


class TestEditDesktopBastionCredentialsHandoff:
    """``edit_desktop`` writes the bastion target *after* the domain, so the
    guest-credentials cleanup in ``parse_domain_update`` would otherwise read
    the pre-edit target and blank the credentials of a bastion the very same
    request is turning on. The pending answer has to be handed down."""

    def _run(self, monkeypatch, bastion_target):
        captured = {}

        monkeypatch.setattr(
            "api.services.desktops.RethinkDomain.exists", lambda _id: True
        )
        monkeypatch.setattr(
            "api.services.desktops.CommonDesktops.validate_desktop_update",
            lambda data, desktop_id: None,
        )
        monkeypatch.setattr(
            "api.services.desktops.CommonDesktops.update_desktop",
            lambda **kwargs: captured.update(kwargs),
        )
        monkeypatch.setattr(
            "api.services.desktops.RethinkTargets.update_domain_target",
            lambda desktop_id, data: None,
        )

        data = {"guest_properties": {"viewers": {"file_spice": {"options": None}}}}
        if bastion_target is not None:
            data["bastion_target"] = bastion_target
        DesktopService.edit_desktop("d-1", data, dict(JWT_PAYLOAD))
        return captured

    def test_no_bastion_body_leaves_the_answer_to_the_stored_target(self, monkeypatch):
        captured = self._run(monkeypatch, None)
        assert captured["bastion_enabled"] is None

    @pytest.mark.parametrize(
        "bastion_target",
        [
            pytest.param({"ssh": {"enabled": True}}, id="ssh"),
            pytest.param({"http": {"enabled": True}}, id="http"),
        ],
    )
    def test_a_bastion_being_turned_on_keeps_the_credentials(
        self, monkeypatch, bastion_target
    ):
        captured = self._run(monkeypatch, bastion_target)
        assert captured["bastion_enabled"] is True

    def test_both_protocols_explicitly_off_means_off(self, monkeypatch):
        captured = self._run(
            monkeypatch, {"ssh": {"enabled": False}, "http": {"enabled": False}}
        )
        assert captured["bastion_enabled"] is False

    def test_a_partial_body_reports_no_opinion(self, monkeypatch):
        # ``update_domain_target`` merges per protocol, so the one this body
        # says nothing about keeps whatever is stored — guessing "off" here
        # would blank the credentials of a still-reachable desktop.
        captured = self._run(monkeypatch, {"ssh": {"enabled": False}})
        assert captured["bastion_enabled"] is None


class TestBulkEditDesktopsAuthorization:
    @patch("api.services.desktops.CommonDesktops.update_desktop")
    @patch("api.services.desktops.Helpers.owns_domain_id")
    def test_the_caller_payload_reaches_the_allowed_checks(self, _owns, update):
        DesktopService.bulk_edit_desktops(
            ["d1", "d2"], {"hardware": {"interfaces": ["private1"]}}, JWT_PAYLOAD
        )

        update.assert_called_once_with(
            ["d1", "d2"],
            {"hardware": {"interfaces": ["private1"]}},
            admin_or_manager=False,
            bulk=True,
            payload=JWT_PAYLOAD,
        )
