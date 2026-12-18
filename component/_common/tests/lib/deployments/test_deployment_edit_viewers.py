# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a deployment must not leave RDP viewers without the wireguard network."""

from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed
VNC = {"browser_vnc": {"options": None}}


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _validate(monkeypatch, networks, viewers, edit):
    """Validate an edit of a one-desktop deployment."""
    recipe = {
        "tag_desktop_id": "tag-1",
        "name": "desktop",
        "hardware": {"interfaces": networks, "memory": 1048576, "videos": ["default"]},
        "guest_properties": {"viewers": viewers},
    }
    deployment = {"id": "deployment-1", "create_dict": [recipe]}
    monkeypatch.setattr(DP, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(type(DP), "_rdb_connection", property(lambda self: MagicMock()))
    table = MagicMock()
    table.get.return_value.pluck.return_value.__getitem__.return_value.run.return_value = [
        recipe
    ]
    monkeypatch.setattr(mod.r, "table", lambda name: table)
    monkeypatch.setattr(
        mod.Caches, "get_document", classmethod(lambda cls, *a, **k: deployment)
    )
    monkeypatch.setattr(
        DP,
        "validate_tag_desktop_ids_for_deployment",
        classmethod(lambda cls, *a: None),
    )
    monkeypatch.setattr(
        mod.Quotas,
        "limit_user_hardware_allowed",
        classmethod(lambda cls, *a: {"limited_hardware": {}}),
    )
    DP.validate_deployment_edit(
        {"user_id": "user-1"},
        "deployment-1",
        {"desktops_to_edit": [{"tag_desktop_id": "tag-1", **edit}]},
    )


@pytest.mark.parametrize("viewer", ["browser_rdp", "file_rdpgw", "file_rdpvpn"])
@pytest.mark.parametrize("networks", [["default"], []], ids=["default", "none"])
def test_adding_an_rdp_viewer_without_wireguard_is_rejected(
    monkeypatch, networks, viewer
):
    viewers = {**VNC, viewer: {"options": None}}
    with pytest.raises(Error) as exc:
        _validate(
            monkeypatch, networks, VNC, {"guest_properties": {"viewers": viewers}}
        )
    assert exc.value.error["description_code"] == "rdp_requires_wireguard"


@pytest.mark.parametrize("networks", [["default"], []], ids=["default", "none"])
def test_removing_wireguard_with_an_rdp_viewer_is_rejected(monkeypatch, networks):
    with pytest.raises(Error) as exc:
        _validate(
            monkeypatch,
            ["wireguard"],
            {"browser_rdp": {"options": None}},
            {"hardware": {"interfaces": networks}},
        )
    assert exc.value.error["description_code"] == "rdp_requires_wireguard"


@pytest.mark.parametrize(
    "networks,viewers,edit",
    [
        (
            ["wireguard"],
            VNC,
            {"guest_properties": {"viewers": {"browser_rdp": {"options": None}}}},
        ),
        (
            ["default"],
            VNC,
            {
                "hardware": {"interfaces": ["default", "wireguard"]},
                "guest_properties": {"viewers": {"browser_rdp": {"options": None}}},
            },
        ),
        (
            ["wireguard"],
            {"browser_rdp": {"options": None}},
            {"hardware": {"interfaces": []}, "guest_properties": {"viewers": VNC}},
        ),
        (
            ["default"],
            VNC,
            {"guest_properties": {"viewers": {**VNC, "browser_rdp": None}}},
        ),
        (["default"], {"browser_rdp": {"options": None}}, {"name": "renamed"}),
    ],
    ids=[
        "wireguard-kept",
        "wireguard-added-together",
        "both-removed-together",
        "deselected-viewer",
        "rename-only",
    ],
)
def test_valid_edits_are_accepted(monkeypatch, networks, viewers, edit):
    _validate(monkeypatch, networks, viewers, edit)
