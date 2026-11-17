# SPDX-License-Identifier: AGPL-3.0-or-later

"""Enabling a gpu profile on one more card keeps what the admin set on it."""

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

CARD_MODEL = "NVIDIA-A40"
PROFILE = "NVIDIA-A40-16Q"
PRIORITY_ID = "test-booking-rule"
ALLOWED = {
    "roles": ["admin", "user"],
    "categories": False,
    "groups": False,
    "users": False,
}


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


def _admin_fields(conn) -> dict:
    row = r.table("reservables_vgpus").get(PROFILE).run(conn) or {}
    return {
        "roles": sorted((row.get("allowed") or {}).get("roles") or []),
        "priority_id": row.get("priority_id"),
        "name": row.get("name"),
        "description": row.get("description"),
    }


@pytest.fixture
def two_cards(admin_client: IsardClient, test_namespace: str) -> Iterator[list[str]]:
    cards: list[str] = []
    try:
        for suffix in ("multicard_a", "multicard_b"):
            cards.append(
                admin_client.post(
                    "/api/v4/item/reservable/gpus",
                    json_body={
                        "name": f"{test_namespace}{suffix}",
                        "bookable": CARD_MODEL,
                    },
                )["id"]
            )
        yield cards
    finally:
        for card in cards:
            admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


def test_enabling_a_profile_on_a_second_card_keeps_its_admin_fields(
    admin_client: IsardClient, test_namespace: str, two_cards: list[str]
):
    """a main: el reservable torna a allowed.roles=["admin"] i priority_id="default"."""
    first, second = two_cards
    name = f"{test_namespace}renamed"
    description = f"{test_namespace}desc"
    admin_client.put(
        f"/api/v4/item/reservable/enable/gpus/{first}/{PROFILE}",
        json_body={"enabled": True},
    )
    admin_client.post(
        "/api/v4/item/allowed/update/reservables_vgpus",
        json_body={"id": PROFILE, "allowed": ALLOWED},
        expected=(200, 204),
    )
    admin_client.put(
        "/api/v4/admin/item/table/update/reservables_vgpus",
        json_body={
            "id": PROFILE,
            "name": name,
            "description": description,
            "priority_id": PRIORITY_ID,
        },
    )

    wanted = {
        "roles": sorted(ALLOWED["roles"]),
        "priority_id": PRIORITY_ID,
        "name": name,
        "description": description,
    }
    conn = _connect()
    try:
        before = _admin_fields(conn)
        assert before == wanted, f"precondition: admin edit did not land: {before!r}"
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{second}/{PROFILE}",
            json_body={"enabled": True},
        )
        kept = _admin_fields(conn)
    finally:
        conn.close()
    assert kept == wanted, f"admin fields were reset by the second enable: {kept!r}"
