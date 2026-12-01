# SPDX-License-Identifier: AGPL-3.0-or-later

"""The engine creates the indexes other services wait on, since only it may change the schema."""

import logging
import runpy

import pytest
from tests.helpers import SRC_ROOT

WAITED_ON = {("scheduler_jobs", "next_run_time"), ("usage_consumption", "date")}


class FakeTable:
    def __init__(self, r, name):
        self.r, self.name = r, name

    def index_list(self):
        return FakeQuery(sorted(self.r.indexes.get(self.name, set())))

    def index_create(self, index):
        self.r.created.add((self.name, index))
        self.r.indexes.setdefault(self.name, set()).add(index)
        return FakeQuery(None)

    def index_wait(self, index):
        return FakeQuery(None)

    def insert(self, *args, **kwargs):
        return FakeQuery(None)


class FakeQuery:
    def __init__(self, value):
        self.value = value

    def run(self, conn):
        return self.value


class FakeR:
    def __init__(self, indexes):
        self.indexes = {table: set(names) for table, names in indexes.items()}
        self.created = set()

    def table(self, name):
        return FakeTable(self, name)


@pytest.fixture
def helpers():
    return runpy.run_path(
        str(SRC_ROOT / "initdb" / "upgrade_helpers.py"),
        run_name="_service_indexes_under_test",
    )


def _system_upgrades(helpers, fake_r):
    helpers["_system_upgrades"].__globals__["r"] = fake_r
    helpers["_system_upgrades"].__globals__["log"] = logging.getLogger(__name__)
    helpers["_system_upgrades"](type("Upgrade", (), {"conn": None})())


def test_a_database_without_them_gets_them(helpers):
    fake_r = FakeR(
        {"scheduler_jobs": {"type", "action"}, "usage_consumption": {"item_id"}}
    )

    _system_upgrades(helpers, fake_r)

    assert fake_r.created == WAITED_ON


def test_a_database_that_has_them_is_left_alone(helpers):
    fake_r = FakeR({"scheduler_jobs": {"next_run_time"}, "usage_consumption": {"date"}})

    _system_upgrades(helpers, fake_r)

    assert fake_r.created == set()
