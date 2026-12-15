#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop edit must not attach hardware the caller is not allowed to use."""

from unittest.mock import MagicMock

import pytest

USER = {
    "user_id": "u1",
    "role_id": "user",
    "category_id": "c1",
    "group_id": "g1",
}

ALLOWED = {
    "interfaces": [{"id": "default"}],
    "videos": [{"id": "default"}],
    "graphics": [{"id": "default"}],
    "boot_order": [{"id": "disk"}],
    "isos": [{"id": "iso-shared"}],
    "floppies": [{"id": "floppy-shared"}],
    "disk_bus": [{"id": "default"}],
}

QUOTA = {"vcpus": 2, "memory": 2}

# create_dict stores memory in KiB; the edit sends GiB
KIB_PER_GIB = 1048576

EXISTING = {
    "vcpus": 2,
    "memory": 2 * KIB_PER_GIB,
    "interfaces": [{"id": "default", "mac": "52:54:00:00:00:01"}],
    "videos": ["default"],
    "graphics": ["default"],
    "boot_order": ["disk"],
    "isos": [],
    "floppies": None,
    "disk_bus": "default",
}


@pytest.fixture
def mod(monkeypatch):
    from isardvdi_common.lib.domains.desktops import desktops as m

    calls = []

    def fake_user_hardware_allowed(cls, payload, kind=None, domain_id=None):
        calls.append(kind)
        if kind == "quota":
            return {"quota": m._test_quota}
        return {kind: ALLOWED[kind]}

    monkeypatch.setattr(m, "_test_quota", QUOTA, raising=False)
    monkeypatch.setattr(
        m.Quotas, "user_hardware_allowed", classmethod(fake_user_hardware_allowed)
    )
    m._test_calls = calls
    return m


def _forbidden(mod, hardware, payload=USER, existing=EXISTING):
    with pytest.raises(mod.Error) as exc:
        mod.validate_hardware_allowed(hardware, payload, existing)
    assert exc.value.error["description_code"] == "hardware_not_allowed"
    return exc.value.error["description"]


@pytest.mark.parametrize(
    "hardware,item",
    [
        ({"interfaces": ["default", "private1"]}, "interfaces private1"),
        ({"interfaces": [{"id": "private1"}]}, "interfaces private1"),
        ({"videos": ["vga"]}, "videos vga"),
        ({"graphics": ["spice-only"]}, "graphics spice-only"),
        ({"boot_order": ["iso", "disk"]}, "boot_order iso"),
        ({"isos": [{"id": "iso-other", "name": "x"}]}, "isos iso-other"),
        ({"floppies": [{"id": "floppy-other", "name": "x"}]}, "floppies floppy-other"),
        ({"vcpus": 4}, "vcpus 4"),
        ({"memory": 4}, "memory 4"),
        ({"disk_bus": "sata"}, "disk_bus sata"),
        ({"disk_bus": "virtio"}, "disk_bus virtio"),
    ],
)
def test_new_item_not_allowed_is_forbidden(mod, hardware, item):
    assert item in _forbidden(mod, hardware)


def test_every_forbidden_item_is_listed(mod):
    description = _forbidden(
        mod, {"interfaces": ["private1"], "videos": ["vga"], "vcpus": 8, "memory": 4}
    )
    for item in ("interfaces private1", "videos vga", "vcpus 8", "memory 4"):
        assert item in description


@pytest.mark.parametrize(
    "hardware",
    [
        {"interfaces": ["default"]},
        {"isos": [{"id": "iso-shared", "name": "x"}]},
        {"floppies": [{"id": "floppy-shared", "name": "x"}]},
        {"videos": ["default"], "boot_order": ["disk"]},
        {"vcpus": 2, "memory": 2},
        {"vcpus": 1, "memory": 0.5},
        {"disk_bus": "default"},
    ],
)
def test_allowed_hardware_passes(mod, hardware):
    mod.validate_hardware_allowed(hardware, USER, EXISTING)


def test_items_the_desktop_already_had_are_kept(mod):
    existing = {
        **EXISTING,
        "vcpus": 8,
        "memory": 16 * KIB_PER_GIB,
        "interfaces": [{"id": "private1", "mac": "52:54:00:00:00:02"}],
        "videos": ["vga"],
        "boot_order": ["iso", "disk"],
        "isos": [{"id": "iso-other", "name": "x"}],
        "disk_bus": "ide",
    }
    mod.validate_hardware_allowed(
        {
            "vcpus": 8,
            "memory": 12,
            "interfaces": ["private1", "default"],
            "videos": ["vga"],
            "boot_order": ["disk", "iso"],
            "isos": [{"id": "iso-other", "name": "x"}],
            "disk_bus": "ide",
        },
        USER,
        existing,
    )


def test_growing_past_the_quota_from_above_it_is_forbidden(mod):
    assert "vcpus 9" in _forbidden(mod, {"vcpus": 9}, existing={**EXISTING, "vcpus": 8})
    assert "memory 9" in _forbidden(
        mod, {"memory": 9}, existing={**EXISTING, "memory": 8 * KIB_PER_GIB}
    )


def test_memory_above_the_quota_that_does_not_grow_is_kept(mod):
    mod.validate_hardware_allowed(
        {"memory": 8}, USER, {**EXISTING, "memory": 8 * KIB_PER_GIB}
    )


def test_no_hardware_quota_means_no_size_limit(mod, monkeypatch):
    monkeypatch.setattr(mod, "_test_quota", False)
    mod.validate_hardware_allowed({"vcpus": 64, "memory": 256}, USER, EXISTING)


def test_a_manager_is_checked_too(mod):
    _forbidden(
        mod, {"interfaces": ["private1"]}, payload={**USER, "role_id": "manager"}
    )


@pytest.mark.parametrize("payload", [None, {**USER, "role_id": "admin"}])
def test_admin_and_internal_callers_are_not_checked(mod, payload):
    mod.validate_hardware_allowed(
        {"interfaces": ["private1"], "vcpus": 64}, payload, EXISTING
    )
    assert mod._test_calls == []


def test_only_the_kinds_that_gained_items_are_looked_up(mod):
    mod.validate_hardware_allowed(
        {
            "interfaces": ["default"],
            "videos": ["default"],
            "vcpus": 1,
            "disk_bus": "default",
        },
        USER,
        EXISTING,
    )
    assert mod._test_calls == []


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def update_mod(mod, monkeypatch):
    domains = {
        "d1": {"create_dict": {"hardware": dict(EXISTING)}},
        "d2": {
            "create_dict": {
                "hardware": {
                    **EXISTING,
                    "interfaces": [{"id": "private1", "mac": "52:54:00:00:00:03"}],
                }
            }
        },
    }
    updates = []

    monkeypatch.setattr(
        mod.Caches,
        "get_document",
        staticmethod(lambda table, item_id, *a, **k: domains[item_id]),
    )
    monkeypatch.setattr(
        mod.DesktopsProcessed,
        "parse_domain_update",
        classmethod(
            lambda cls, domain_id, new_data, *a, **k: {"hardware": new_data["hardware"]}
        ),
    )
    monkeypatch.setattr(
        mod.DesktopsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.DesktopsProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )

    class _Row:
        def __init__(self, domain_id):
            self.domain_id = domain_id

        def update(self, data):
            updates.append(self.domain_id)
            return MagicMock()

    table = MagicMock()
    table.get.side_effect = _Row
    monkeypatch.setattr(mod.r, "table", lambda name: table)
    mod._test_updates = updates
    return mod


def test_edit_with_a_forbidden_interface_writes_nothing(update_mod):
    with pytest.raises(update_mod.Error):
        update_mod.DesktopsProcessed.update_desktop(
            "d1", {"hardware": {"interfaces": ["default", "private1"]}}, payload=USER
        )
    assert update_mod._test_updates == []


def test_edit_keeping_what_the_desktop_had_is_written(update_mod):
    update_mod.DesktopsProcessed.update_desktop(
        "d2", {"hardware": {"interfaces": ["private1"], "vcpus": 1}}, payload=USER
    )
    assert update_mod._test_updates == ["d2"]


def test_bulk_edit_checks_every_desktop_before_writing_any(update_mod):
    # d2 already had private1, d1 did not: the whole bulk edit is refused.
    with pytest.raises(update_mod.Error):
        update_mod.DesktopsProcessed.update_desktop(
            ["d2", "d1"],
            {"hardware": {"interfaces": ["private1"]}},
            bulk=True,
            payload=USER,
        )
    assert update_mod._test_updates == []


def test_disk_bus_of_a_desktop_without_one_stored_is_compared_to_default(mod):
    existing = {k: v for k, v in EXISTING.items() if k != "disk_bus"}
    mod.validate_hardware_allowed({"disk_bus": "default"}, USER, existing)
    assert "disk_bus ide" in _forbidden(mod, {"disk_bus": "ide"}, existing=existing)
