#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""apiv4 startup runs its database work off the event loop thread, in order,
and finishes it before serving."""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import api
from fastapi import FastAPI


def test_startup_database_work_runs_off_the_loop_before_serving(monkeypatch):
    calls = []

    def recorder(name):
        return lambda *a, **kw: calls.append((name, threading.get_ident()))

    monkeypatch.setattr(api, "_wire_grpc_providers", lambda: None)
    monkeypatch.setattr(api, "_wait_for_db_at_boot", recorder("wait_for_db"))
    monkeypatch.setattr(
        "isardvdi_common.connections.rethink_shared_connection.warm_pool",
        lambda: None,
    )
    monkeypatch.setattr(
        api.Maintenance, "initialization", recorder("maintenance"), raising=False
    )
    monkeypatch.setattr(api.Cards, "seed_stock_cards", recorder("seed_cards"))
    monkeypatch.setattr(api.Cards, "cleanup_missing", recorder("cleanup_cards"))
    monkeypatch.setattr(api, "_sync_haproxy_maps", recorder("haproxy_maps"))
    monkeypatch.setattr(
        "api.connections.grpc_client.create_health_watch_channel",
        MagicMock(side_effect=RuntimeError("no haproxy in tests")),
    )
    queue = MagicMock(initialize=AsyncMock(), start=AsyncMock(), stop=AsyncMock())
    monkeypatch.setattr(api, "RecycleBinDeleteQueue", lambda: queue)

    async def main():
        loop_thread = threading.get_ident()
        async with api.lifespan(FastAPI()):
            serving = list(calls)
        return loop_thread, serving

    loop_thread, serving = asyncio.run(main())

    assert [name for name, _ in serving] == [
        "wait_for_db",
        "maintenance",
        "seed_cards",
        "cleanup_cards",
        "haproxy_maps",
    ]
    assert all(t != loop_thread for _, t in serving), serving


def test_wait_for_db_at_boot_retries_until_rethinkdb_answers(monkeypatch):
    from contextlib import contextmanager

    from rethinkdb.errors import ReqlDriverError

    attempts = []

    @contextmanager
    def rdb_context():
        attempts.append(1)
        if len(attempts) < 3:
            raise ReqlDriverError("Name does not resolve")
        yield

    sleeps = []
    monkeypatch.setattr(api.Maintenance._rethink, "_rdb_context", rdb_context)
    monkeypatch.setattr(api.time, "sleep", sleeps.append)

    api._wait_for_db_at_boot()

    assert len(attempts) == 3
    assert sleeps == [2.0, 2.0]


def test_wait_for_db_at_boot_gives_up_after_the_timeout(monkeypatch):
    from contextlib import contextmanager

    import pytest
    from rethinkdb.errors import ReqlDriverError

    @contextmanager
    def rdb_context():
        raise ReqlDriverError("Name does not resolve")
        yield

    monkeypatch.setenv("APIV4_BOOT_DB_WAIT_S", "0")
    monkeypatch.setattr(api.Maintenance._rethink, "_rdb_context", rdb_context)

    with pytest.raises(ReqlDriverError):
        api._wait_for_db_at_boot()
