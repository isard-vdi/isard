# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop takes up to eight gpu profiles, and refuses a ninth."""

from __future__ import annotations

import os
from typing import Iterator

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402
from rethinkdb.errors import ReqlAuthError  # noqa: E402

pytestmark = pytest.mark.real

DISKLESS_TEMPLATE_ID = "template-s9-seed"
CARD_MODEL = "NVIDIA-L40"
PROFILES = [
    f"NVIDIA-L40-{p}" for p in ("1Q", "2Q", "3Q", "4Q", "6Q", "8Q", "12Q", "16Q", "24Q")
]


def _connect():
    host = os.environ.get("RETHINKDB_HOST", "isard-db")
    port = int(os.environ.get("RETHINKDB_PORT", "28015"))
    try:
        return r.connect(
            **rethink_connect_kwargs(
                host=host, port=port, db=os.environ.get("RETHINKDB_DB", "isard")
            )
        )
    except ReqlAuthError:
        raise
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"RethinkDB not reachable at {host}:{port}: {exc}")


@pytest.fixture(scope="module")
def desktop(admin_client: IsardClient, test_namespace: str) -> Iterator[str]:
    card = admin_client.post(
        "/api/v4/item/reservable/gpus",
        json_body={"name": f"{test_namespace}limit_card", "bookable": CARD_MODEL},
    )["id"]
    desktop_id = None
    try:
        for profile in PROFILES:
            admin_client.put(
                f"/api/v4/item/reservable/enable/gpus/{card}/{profile}",
                json_body={"enabled": True},
            )
        templates = admin_client.get("/api/v4/items/templates/allowed/all")
        usable = [t["id"] for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
        assert usable, f"no derivable template for the admin: {templates!r}"
        desktop_id = admin_client.post(
            "/api/v4/item/desktop",
            json_body={
                "template_id": usable[0],
                "name": f"{test_namespace}limit_desktop",
                "description": "",
                "persistent": True,
            },
        )["id"]
        admin_client.poll_desktop_status(
            desktop_id, want={"Stopped", "Failed"}, max_wait=120
        )
        yield desktop_id
    finally:
        if desktop_id:
            admin_client.raw(
                "DELETE", f"/api/v4/item/desktop/{desktop_id}?permanent=true"
            )
        admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


def _edit_vgpus(admin: IsardClient, desktop_id: str, vgpus: list[str]):
    # an accepted edit sends the desktop through Updating; only Stopped or Failed take another
    admin.poll_desktop_status(desktop_id, want={"Stopped", "Failed"}, max_wait=120)
    return admin.raw(
        "PUT",
        f"/api/v4/item/desktop/{desktop_id}/edit",
        json={"reservables": {"vgpus": vgpus}},
    )


def _stored_vgpus(desktop_id: str) -> list[str]:
    conn = _connect()
    try:
        row = r.table("domains").get(desktop_id).run(conn) or {}
    finally:
        conn.close()
    return ((row.get("create_dict") or {}).get("reservables") or {}).get("vgpus") or []


def test_eight_gpu_profiles_are_accepted(admin_client: IsardClient, desktop: str):
    """On main this is refused with 400 too_many_vgpu_profiles; the limit was 4."""
    eight = PROFILES[:8]
    resp = _edit_vgpus(admin_client, desktop, eight)
    assert (
        resp.status_code == 200
    ), f"edit with 8 profiles: wanted 200, got {resp.status_code} {resp.text[:300]}"
    stored = _stored_vgpus(desktop)
    assert sorted(stored) == sorted(eight), f"wanted {eight} stored, got {stored}"


def test_nine_gpu_profiles_are_refused(admin_client: IsardClient, desktop: str):
    """The limit still holds: an edit with nine profiles is refused."""
    resp = _edit_vgpus(admin_client, desktop, PROFILES)
    assert resp.status_code == 400, (
        f"edit with 9 profiles: wanted 400 too_many_vgpu_profiles, got "
        f"{resp.status_code} {resp.text[:300]}"
    )
    code = resp.json().get("description_code")
    assert code == "too_many_vgpu_profiles", f"wanted too_many_vgpu_profiles: {code!r}"
