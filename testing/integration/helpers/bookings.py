# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared helpers for the booking and planning integration suites."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs
from rethinkdb import r

from .client import IsardClient

DISKLESS_TEMPLATE_ID = "template-s9-seed"
PASSWORD = "IsardTest1!"


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


def now(minutes: int = 0) -> datetime:
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(
        minutes=minutes
    )


def login(username: str, category: str = "default") -> IsardClient:
    client = IsardClient()
    client.login(username, PASSWORD, category_id=category)
    return client


def allowed_template(client: IsardClient) -> str:
    templates = client.get("/api/v4/items/templates/allowed/all")
    usable = [t for t in templates if t["id"] != DISKLESS_TEMPLATE_ID]
    assert usable, "no usable template for this account — is the stack seeded?"
    return usable[0]["id"]


def make_desktop(client: IsardClient, name: str, vgpu: str) -> str:
    desktop = client.post(
        "/api/v4/item/desktop",
        json_body={
            "template_id": allowed_template(client),
            "name": name,
            "description": "",
            "persistent": True,
            "reservables": {"vgpus": [vgpu]},
        },
        expected=(200, 201),
    )
    client.poll_desktop_status(desktop["id"], want={"Stopped", "Failed"}, max_wait=120)
    return desktop["id"]


def make_deployment(
    client: IsardClient, name: str, user_ids: list[str], vgpu: str
) -> str:
    deployment = client.post(
        "/api/v4/item/deployment",
        json_body={
            "name": name,
            "description": "",
            "allowed": {"users": user_ids, "groups": False},
            "create_owner_desktop": False,
            "desktops": [
                {
                    "template_id": allowed_template(client),
                    "name": name[:40],
                    "reservables": {"vgpus": [vgpu]},
                }
            ],
        },
        expected=(200, 201),
    )
    return deployment["id"]


def book(client: IsardClient, item_id: str, item_type: str, start, end, **extra):
    body = {
        "item_id": item_id,
        "item_type": item_type,
        "start": iso(start),
        "end": iso(end),
        "title": "integration",
    }
    body.update(extra)
    return client.raw("POST", "/api/v4/item/booking/event", json=body)


def db_connect():
    """A RethinkDB connection to the live stack, or skip the test."""
    import pytest

    try:
        return r.connect(**rethink_connect_kwargs())
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"RethinkDB not reachable: {exc}")


def deployment_desktop_statuses(conn, deployment_id: str) -> list[str]:
    return [
        d["status"]
        for d in r.table("domains")
        .get_all(deployment_id, index="tag")
        .pluck("status")
        .run(conn)
    ]


def wait_deployment_stopped(conn, deployment_id: str, max_wait: int = 180) -> list[str]:
    deadline = time.monotonic() + max_wait
    statuses: list[str] = []
    while time.monotonic() < deadline:
        statuses = deployment_desktop_statuses(conn, deployment_id)
        if statuses and all(s in ("Stopped", "Failed", "Unknown") for s in statuses):
            return statuses
        time.sleep(2)
    return statuses


def delete_deployment(client: IsardClient, conn, deployment_id: str) -> None:
    wait_deployment_stopped(conn, deployment_id)
    client.raw("DELETE", f"/api/v4/item/deployment/{deployment_id}?permanent=true")


def delete_plan(client, plan_id):
    return client.raw("DELETE", f"/api/v4/item/planning/{plan_id}")
