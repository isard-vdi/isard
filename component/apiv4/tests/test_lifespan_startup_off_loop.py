#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""apiv4 startup runs its database work off the event loop thread, in order,
and finishes it before serving."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import api
import pytest
from fastapi import FastAPI
from rethinkdb.errors import (
    ReqlDriverError,
    ReqlOpFailedError,
    ReqlOpIndeterminateError,
)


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


class _Db:
    def wait(self, **_kwargs):
        return self

    def run(self, _conn):
        return {"ready": 1}


class _FakeQuery:
    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.runs = 0

    def db(self, name):
        assert name == "isard"
        return _Db()

    def table(self, _name):
        return self

    def get(self, _key):
        return self

    def run(self, _conn):
        outcome = self.outcomes[min(self.runs, len(self.outcomes) - 1)]
        self.runs += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _patch_db(monkeypatch, outcomes):
    from contextlib import contextmanager

    query = _FakeQuery(outcomes)

    @contextmanager
    def rdb_context():
        if isinstance(outcomes[0], str):
            raise ReqlDriverError(outcomes[0])
        yield

    # Patching the shared instance would leave the real context on it after undo.
    monkeypatch.setattr(
        api.Maintenance,
        "_rethink",
        SimpleNamespace(
            _rdb_context=rdb_context, _rdb_connection=SimpleNamespace(db="isard")
        ),
    )
    monkeypatch.setattr("rethinkdb.r", query)
    sleeps = []
    monkeypatch.setattr(api.time, "sleep", sleeps.append)
    return query, sleeps


def test_wait_for_db_at_boot_retries_until_the_config_row_is_served(monkeypatch):
    query, sleeps = _patch_db(
        monkeypatch,
        [
            ReqlOpFailedError("Table `isard.config` does not exist"),
            ReqlOpIndeterminateError("primary replica not available"),
            None,
            {"id": 1},
        ],
    )

    api._wait_for_db_at_boot()

    assert query.runs == 4
    assert sleeps == [2.0, 2.0, 2.0]


def test_wait_for_db_at_boot_gives_up_when_unreachable_after_the_timeout(monkeypatch):
    monkeypatch.setenv("APIV4_BOOT_DB_WAIT_S", "0")
    _patch_db(monkeypatch, ["Name does not resolve"])

    with pytest.raises(ReqlDriverError):
        api._wait_for_db_at_boot()


def test_wait_for_db_at_boot_gives_up_when_never_ready_after_the_timeout(monkeypatch):
    monkeypatch.setenv("APIV4_BOOT_DB_WAIT_S", "0")
    _patch_db(monkeypatch, [ReqlOpFailedError("Database `isard` does not exist")])
    with pytest.raises(ReqlOpFailedError):
        api._wait_for_db_at_boot()

    _patch_db(monkeypatch, [None])
    with pytest.raises(TimeoutError):
        api._wait_for_db_at_boot()
