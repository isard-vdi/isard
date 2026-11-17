# SPDX-License-Identifier: AGPL-3.0-or-later

"""A plan's boundary warnings reach ``scheduler_jobs`` with their message."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Iterator

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402
from rethinkdb.errors import ReqlAuthError  # noqa: E402

pytestmark = pytest.mark.real

CARD_MODEL = "NVIDIA-A40"
PROFILE = "NVIDIA-A40-12Q"
WARNINGS = {
    "gpu_user_advice-15": "This desktop will be stopped in 15 minutes",
    "gpu_user_advice-5": "This desktop will be stopped in 5 minutes",
}
SILENT = ("gpu_desktops_destroy", "gpu_profile_set")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")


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


def _job(conn, job_id: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = r.table("scheduler_jobs").get(job_id).run(conn)
        if row and row.get("kwargs") is not None:
            return row
        time.sleep(0.5)
    return r.table("scheduler_jobs").get(job_id).run(conn)


@pytest.fixture
def fake_card(admin_client: IsardClient, test_namespace: str) -> Iterator[str]:
    card = admin_client.post(
        "/api/v4/item/reservable/gpus",
        json_body={"name": f"{test_namespace}boundary_card", "bookable": CARD_MODEL},
    )["id"]
    try:
        admin_client.put(
            f"/api/v4/item/reservable/enable/gpus/{card}/{PROFILE}",
            json_body={"enabled": True},
        )
        yield card
    finally:
        admin_client.raw("DELETE", f"/api/v4/item/reservable/gpus/{card}")


def test_plan_boundary_warnings_carry_their_message(
    admin_client: IsardClient, fake_card: str
):
    """On main the message stays out of kwargs and the warning job never gets it."""
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(
        hours=2
    )
    resp = admin_client.raw(
        "POST",
        "/api/v4/item/planning",
        json={
            "item_type": "gpus",
            "item_id": fake_card,
            "subitem_id": PROFILE,
            "start": _iso(start),
            "end": _iso(start + timedelta(hours=1)),
        },
    )
    assert resp.status_code in (
        200,
        201,
    ), f"plan create: wanted 200/201, got {resp.status_code} {resp.text[:300]}"
    plan_id = resp.json()["id"]

    conn = _connect()
    try:
        for suffix, message in WARNINGS.items():
            row = _job(conn, f"{plan_id}.{suffix}")
            assert row, f"scheduler job {plan_id}.{suffix} was never registered"
            kwargs = row.get("kwargs") or {}
            assert (
                kwargs.get("message") == message
            ), f"{suffix}: wanted kwargs.message={message!r}, got kwargs={kwargs!r}"
            assert kwargs.get("item_id") == fake_card, f"{suffix}: kwargs={kwargs!r}"
        for suffix in SILENT:
            row = _job(conn, f"{plan_id}.{suffix}")
            assert row, f"scheduler job {plan_id}.{suffix} was never registered"
            kwargs = row.get("kwargs") or {}
            assert (
                "message" not in kwargs
            ), f"{suffix}: wanted no message in kwargs, got kwargs={kwargs!r}"
            assert kwargs.get("item_id") == fake_card, f"{suffix}: kwargs={kwargs!r}"
    finally:
        conn.close()
