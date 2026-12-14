# SPDX-License-Identifier: AGPL-3.0-or-later

"""A non-admin desktop edit cannot add hardware the caller is not allowed to use."""

from __future__ import annotations

import os
import time
from typing import Iterator

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient
from .helpers.seed import DISKLESS_TEMPLATE_ID

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

pytestmark = pytest.mark.real

EDIT = "/api/v4/item/desktop/{}/edit"
BULK = "/api/v4/items/desktops/bulk-edit"
PASSWORD = "IsardTest1!"
KIB_PER_GIB = 1024 * 1024
# engine/src/initdb/populate.py: private1, vga and the iso boot are admin-only.
ADMIN_ONLY_INTERFACE = "private1"
ADMIN_ONLY_VIDEO = "vga"
ADMIN_ONLY_BOOT = "iso"
# reservables_vgpus.json: allowed to the admin role only.
ADMIN_ONLY_VGPU = "NVIDIA-A16-2Q"
RESTRICTED_DISK_BUS = "sata"
# Quotas.user_hardware_allowed caches for 5 s
ALLOWED_CACHE_TTL = 6
MANAGER = ("manager01", os.environ.get("E2E_MANAGER01_PASSWORD", "LB`*F9Uw"))


def _login(username: str, password: str = PASSWORD) -> IsardClient:
    client = IsardClient()
    client.login(username, password, category_id="default")
    return client


@pytest.fixture(scope="module")
def db():
    kwargs = rethink_connect_kwargs()
    try:
        conn = r.connect(**kwargs)
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"RethinkDB not reachable at {kwargs['host']}: {exc}")
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def user() -> IsardClient:
    return _login("user_e2e_15")


@pytest.fixture(scope="module")
def advanced() -> IsardClient:
    return _login("advanced_e2e_15")


@pytest.fixture(scope="module")
def manager() -> IsardClient:
    return _login(*MANAGER)


def _ids(items) -> list:
    return [i["id"] if isinstance(i, dict) else i for i in items or []]


def _stored(db, desktop_id: str) -> dict:
    row = (
        r.table("domains")
        .get(desktop_id)
        .pluck("status", {"create_dict": ["hardware", "reservables"]})
        .run(db)
    )
    hw = row["create_dict"]["hardware"]
    return {
        "status": row["status"],
        "vcpus": hw.get("vcpus"),
        "memory": hw.get("memory"),
        "interfaces": _ids(hw.get("interfaces")),
        "videos": _ids(hw.get("videos")),
        "boot_order": _ids(hw.get("boot_order")),
        "isos": _ids(hw.get("isos")),
        "disk_bus": hw.get("disk_bus", "default"),
        "disk_buses": [d.get("bus") for d in hw.get("disks") or []],
        "vgpus": (row["create_dict"].get("reservables") or {}).get("vgpus") or [],
    }


def _hardware(db, desktop_id: str, **override) -> dict:
    """The desktop's current hardware as an edit payload, with ``override`` applied."""
    s = _stored(db, desktop_id)
    hw = {
        "vcpus": s["vcpus"],
        "memory": s["memory"] / KIB_PER_GIB,
        "interfaces": s["interfaces"],
        "videos": s["videos"],
        "boot_order": s["boot_order"],
    }
    hw.update(override)
    return hw


def _new_desktop(client: IsardClient, name: str) -> str:
    templates = client.get("/api/v4/items/templates/allowed/all")
    usable = [t["id"] for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
    assert usable, "no usable template for this account; is the stack seeded?"
    desktop = client.post(
        "/api/v4/item/desktop",
        json_body={
            "template_id": usable[0],
            "name": name,
            "description": "",
            "persistent": True,
        },
        expected=(200, 201),
    )
    _wait_editable(client, desktop["id"])
    return desktop["id"]


def _wait_editable(client: IsardClient, desktop_id: str) -> None:
    status = client.poll_desktop_status(
        desktop_id, want={"Stopped", "Failed"}, max_wait=180
    )
    assert status in ("Stopped", "Failed"), f"{desktop_id} stuck in {status}"


def _forbidden(resp, code: str, item: str) -> None:
    assert (
        resp.status_code == 403
    ), f"expected 403 {code}, got {resp.status_code} {resp.text[:300]}"
    body = resp.json()
    assert body.get("description_code") == code, resp.text[:300]
    assert item in body.get("description", ""), resp.text[:300]


@pytest.fixture(scope="module")
def user_desktop(user: IsardClient, test_namespace: str) -> Iterator[str]:
    yield _new_desktop(user, f"{test_namespace}hwallow_user")


@pytest.fixture(scope="module")
def manager_desktops(manager: IsardClient, test_namespace: str) -> Iterator[list]:
    yield [_new_desktop(manager, f"{test_namespace}hwallow_bulk_{n}") for n in (1, 2)]


@pytest.fixture
def restricted_disk_bus(db) -> Iterator[str]:
    bus = r.table("disk_bus").get(RESTRICTED_DISK_BUS)
    original = bus["allowed"].run(db)
    bus.update(
        {
            "allowed": r.literal(
                {
                    "roles": ["admin"],
                    "categories": False,
                    "groups": False,
                    "users": False,
                }
            )
        }
    ).run(db)
    time.sleep(ALLOWED_CACHE_TTL)
    try:
        yield RESTRICTED_DISK_BUS
    finally:
        bus.update({"allowed": r.literal(original)}).run(db)
        time.sleep(ALLOWED_CACHE_TTL)


@pytest.mark.parametrize(
    "kind,item",
    [
        ("interfaces", ADMIN_ONLY_INTERFACE),
        ("videos", ADMIN_ONLY_VIDEO),
        ("boot_order", ADMIN_ONLY_BOOT),
    ],
)
def test_user_edit_adding_a_forbidden_item_is_403_and_writes_nothing(
    db, user: IsardClient, user_desktop: str, kind: str, item: str
):
    """On main: 200 and the admin-only item is stored on the desktop."""
    before = _stored(db, user_desktop)
    assert item not in before[kind], f"{user_desktop} already has {kind} {item}"
    hw = _hardware(db, user_desktop, **{kind: [item] + before[kind]})

    resp = user.raw("PUT", EDIT.format(user_desktop), json={"hardware": hw})

    _forbidden(resp, "hardware_not_allowed", item)
    after = _stored(db, user_desktop)
    assert after == before, f"refused edit changed the desktop: {before} -> {after}"


def test_user_edit_keeping_items_the_desktop_already_had_is_200(
    db, admin_client: IsardClient, user: IsardClient, test_namespace: str
):
    """Guard against refusing legitimate edits; passes on main too."""
    did = _new_desktop(user, f"{test_namespace}hwallow_keep")
    current = _stored(db, did)["interfaces"]
    hw = _hardware(db, did, interfaces=current + [ADMIN_ONLY_INTERFACE])
    resp = admin_client.raw("PUT", EDIT.format(did), json={"hardware": hw})
    assert resp.status_code == 200, f"admin edit: {resp.status_code} {resp.text[:300]}"
    _wait_editable(admin_client, did)
    assert ADMIN_ONLY_INTERFACE in _stored(db, did)["interfaces"]

    resp = user.raw(
        "PUT",
        EDIT.format(did),
        json={"description": "kept", "hardware": _hardware(db, did)},
    )

    assert resp.status_code == 200, (
        f"user edit keeping {ADMIN_ONLY_INTERFACE}: expected 200, "
        f"got {resp.status_code} {resp.text[:300]}"
    )
    _wait_editable(user, did)
    assert ADMIN_ONLY_INTERFACE in _stored(db, did)["interfaces"]
    desc = r.table("domains").get(did)["description"].run(db)
    assert desc == "kept", f"description not saved: {desc!r}"


def test_user_edit_setting_a_disk_bus_not_allowed_is_403_and_writes_nothing(
    db, user: IsardClient, user_desktop: str, restricted_disk_bus: str
):
    """On main: 200 and the restricted bus is written to the desktop disk."""
    before = _stored(db, user_desktop)
    assert before["disk_bus"] != restricted_disk_bus
    hw = _hardware(db, user_desktop, disk_bus=restricted_disk_bus)

    resp = user.raw("PUT", EDIT.format(user_desktop), json={"hardware": hw})

    _forbidden(resp, "hardware_not_allowed", f"disk_bus {restricted_disk_bus}")
    after = _stored(db, user_desktop)
    assert after == before, f"refused edit changed the desktop: {before} -> {after}"


@pytest.mark.parametrize("role", ["user", "advanced"])
def test_bulk_edit_by_a_user_or_advanced_is_403_and_writes_nothing(
    db, request, role: str, user_desktop: str
):
    """On main: the route was open to advanced users."""
    client = request.getfixturevalue(role)
    before = _stored(db, user_desktop)

    resp = client.raw(
        "PUT", BULK, json={"ids": [user_desktop], "description": "bulk by " + role}
    )

    assert resp.status_code == 403, f"{role}: {resp.status_code} {resp.text[:300]}"
    assert _stored(db, user_desktop) == before
    desc = r.table("domains").get(user_desktop)["description"].run(db)
    assert desc != "bulk by " + role


def test_bulk_edit_with_a_forbidden_interface_is_refused_as_a_whole(
    db, manager: IsardClient, manager_desktops: list
):
    """On main: 200 and both desktops get the admin-only interface."""
    before = {d: _stored(db, d) for d in manager_desktops}
    first = manager_desktops[0]
    hw = _hardware(
        db, first, interfaces=before[first]["interfaces"] + [ADMIN_ONLY_INTERFACE]
    )

    resp = manager.raw("PUT", BULK, json={"ids": manager_desktops, "hardware": hw})

    _forbidden(resp, "hardware_not_allowed", ADMIN_ONLY_INTERFACE)
    after = {d: _stored(db, d) for d in manager_desktops}
    assert after == before, f"refused bulk edit changed desktops: {before} -> {after}"


def test_bulk_edit_with_an_admin_only_vgpu_is_refused(
    db, manager: IsardClient, manager_desktops: list
):
    """On main: the bulk path skipped the vGPU check, 200 and the profile is stored."""
    before = {d: _stored(db, d) for d in manager_desktops}

    resp = manager.raw(
        "PUT",
        BULK,
        json={"ids": manager_desktops, "reservables": {"vgpus": [ADMIN_ONLY_VGPU]}},
    )

    _forbidden(resp, "reservable_not_allowed", ADMIN_ONLY_VGPU)
    after = {d: _stored(db, d) for d in manager_desktops}
    assert after == before, f"refused bulk edit changed desktops: {before} -> {after}"
