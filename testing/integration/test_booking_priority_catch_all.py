# SPDX-License-Identifier: AGPL-3.0-or-later

"""A rule that names the user beats the profile's catch-all, whatever their priorities."""

from __future__ import annotations

import os

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

PROFILE = "NVIDIA-A16-2Q"
# seeded desktops on PROFILE, each of its own user
NAMED = (
    "admin_e2e_01",
    "67d9d771-8e2d-5a43-9f1b-b75130af513a",
    "3c6b1eaa-2d4f-4f43-9f87-2b1ac2c3d4e5",
)
OTHER = (
    "admin_e2e_02",
    "9b612af1-2e83-5a73-acab-9e1f8cc6d960",
    "7a9d3c12-1b23-4a56-8c9d-0e1f2a3b4c5d",
)
PASSWORD = os.environ.get("E2E_ADMIN_E2E_PASSWORD", "IsardTest1!")
TABLE = "/api/v4/admin/item/table"


def _rule(rule_id: str, name: str, priority: int, users: list, max_time: int) -> dict:
    return {
        "id": name,
        "rule_id": rule_id,
        "name": name,
        "description": "",
        "allowed": {"roles": [], "categories": [], "groups": [], "users": users},
        "priority": priority,
        "forbid_time": 0,
        "max_time": max_time,
        "max_items": 1,
    }


def _priority_for(username: str, desktop_id: str) -> dict:
    client = IsardClient()
    client.login(username, PASSWORD)
    return client.get(f"/api/v4/items/bookings/get-priority-desktop/{desktop_id}")


@pytest.mark.real
def test_the_named_user_gets_its_rule_and_everyone_else_the_catch_all(
    admin_client: IsardClient, test_namespace: str
):
    rule_id = f"{test_namespace}rule"
    catch_all = _rule(rule_id, f"{test_namespace}any", 5, [], max_time=111)
    named = _rule(rule_id, f"{test_namespace}named", 2, [NAMED[1]], max_time=222)
    conn = r.connect(**rethink_connect_kwargs())
    previous = (
        r.table("reservables_vgpus").get(PROFILE)["priority_id"].default(None).run(conn)
    )
    conn.close()
    created = []
    try:
        for rule in (catch_all, named):
            created.append(rule["id"])
            resp = admin_client.raw("POST", f"{TABLE}/add/bookings_priority", json=rule)
            assert resp.status_code in (200, 201, 204), resp.text
        resp = admin_client.raw(
            "PUT",
            f"{TABLE}/update/reservables_vgpus",
            json={"id": PROFILE, "priority_id": rule_id},
        )
        assert resp.status_code in (200, 204), resp.text

        assert _priority_for(NAMED[0], NAMED[2])["max_time"] == 222
        assert _priority_for(OTHER[0], OTHER[2])["max_time"] == 111
    finally:
        admin_client.raw(
            "PUT",
            f"{TABLE}/update/reservables_vgpus",
            json={"id": PROFILE, "priority_id": previous or "default"},
        )
        for rule_id_ in created:
            admin_client.raw("DELETE", f"{TABLE}/bookings_priority/{rule_id_}")
