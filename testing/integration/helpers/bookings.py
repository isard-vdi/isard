# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared helpers for the booking and planning integration suites."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs
from rethinkdb import r

from .client import IsardClient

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


def db_connect():
    """A RethinkDB connection to the live stack, or skip the test."""
    import pytest

    try:
        return r.connect(**rethink_connect_kwargs())
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"RethinkDB not reachable: {exc}")


def delete_plan(client, plan_id):
    return client.raw("DELETE", f"/api/v4/item/planning/{plan_id}")
