# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing the networks of a deployment must reach its existing desktops."""

import copy
from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.deployments import deployments as mod
from isardvdi_common.lib.domains.desktops import desktops as desktops_mod

DP = mod.DeploymentsProcessed
MAC = "52:54:00:00:00:01"


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _edit(monkeypatch, recipe_networks, desktop_networks, hardware):
    """Edit a one-desktop deployment and return the hardware update of its domain."""
    create_dict = {
        "tag_desktop_id": "tag-1",
        "hardware": {"interfaces": recipe_networks, "memory": 1048576},
    }
    domain = {
        "id": "desktop-1",
        "status": "Stopped",
        "create_dict": {
            "hardware": {
                "interfaces": [{"id": i, "mac": MAC} for i in desktop_networks]
            }
        },
    }
    for cls in (DP, mod.DesktopsProcessed):
        monkeypatch.setattr(cls, "_rdb_context", classmethod(lambda cls: _Ctx()))
        monkeypatch.setattr(
            type(cls), "_rdb_connection", property(lambda self: MagicMock())
        )
    monkeypatch.setattr(
        DP,
        "_merge_edited_deployment_desktops",
        classmethod(
            lambda cls, *a: ([create_dict], {"tag-1": copy.deepcopy(create_dict)})
        ),
    )
    monkeypatch.setattr(mod, "DeploymentUpdateModel", MagicMock())
    table = MagicMock()
    table.get_all.return_value.pluck.return_value.__getitem__.return_value.run.return_value = [
        "desktop-1"
    ]
    monkeypatch.setattr(mod.r, "table", lambda name: table)
    monkeypatch.setattr(desktops_mod.r, "literal", lambda value: value)
    monkeypatch.setattr(
        mod.Caches, "get_document", classmethod(lambda cls, *a, **k: domain)
    )
    monkeypatch.setattr(
        mod.Caches, "invalidate_cache", classmethod(lambda cls, *a, **k: None)
    )

    table.get.return_value.update.reset_mock()
    DP.edit_deployment_desktops(
        {}, "deployment-1", [{"tag_desktop_id": "tag-1", "hardware": hardware}]
    )
    return table.get.return_value.update.call_args.args[0]["create_dict"]["hardware"]


@pytest.mark.parametrize(
    "recipe_networks",
    [["default"], []],
    ids=["first-removal", "recipe-already-empty"],
)
def test_removing_every_network_reaches_the_desktops(monkeypatch, recipe_networks):
    hardware = _edit(
        monkeypatch, recipe_networks, ["default"], {"vcpus": 1, "interfaces": []}
    )
    assert hardware["interfaces"] == []


def test_unchanged_networks_are_not_rewritten(monkeypatch):
    hardware = _edit(
        monkeypatch, ["default"], ["default"], {"vcpus": 1, "interfaces": ["default"]}
    )
    assert "interfaces" not in hardware


def test_saving_does_not_give_back_a_restricted_network(monkeypatch):
    hardware = _edit(
        monkeypatch,
        ["default", "restricted"],
        ["default"],
        {"vcpus": 1, "interfaces": ["default", "restricted"]},
    )
    assert "interfaces" not in hardware


def test_kept_network_keeps_its_mac(monkeypatch):
    hardware = _edit(
        monkeypatch,
        ["default"],
        ["default"],
        {"vcpus": 1, "interfaces": ["default", "private1"]},
    )
    assert hardware["interfaces"][0] == {"id": "default", "mac": MAC}
    assert hardware["interfaces"][1]["id"] == "private1"
    assert hardware["interfaces"][1]["mac"] != MAC


def test_edit_without_networks_leaves_them_untouched(monkeypatch):
    hardware = _edit(monkeypatch, ["default"], ["default"], {"vcpus": 2})
    assert "interfaces" not in hardware
