# SPDX-License-Identifier: AGPL-3.0-or-later

"""v219 creates the resource_planner item_ids multi index once and never raises."""

import ast
import runpy
import types

from tests.helpers import SRC_ROOT

m = types.SimpleNamespace(
    **runpy.run_path(
        str(SRC_ROOT / "initdb" / "upgrade_helpers.py"),
        run_name="_planner_item_ids_index_under_test",
    )
)


class _Run:
    def __init__(self, value=None, error=None, on_run=None):
        self.value, self.error, self.on_run = value, error, on_run

    def run(self, conn):
        if self.error:
            raise self.error
        if self.on_run:
            self.on_run()
        return self.value


class FakeTable:
    def __init__(self, indexes=(), list_error=None, create_error=None, wait_error=None):
        self.indexes = list(indexes)
        self.list_error, self.create_error = list_error, create_error
        self.wait_error = wait_error
        self.created = []

    def index_list(self):
        return _Run(list(self.indexes), self.list_error)

    def index_create(self, name, multi=False):
        return _Run(
            error=self.create_error,
            on_run=lambda: self.created.append((name, multi)),
        )

    def index_wait(self, name):
        return _Run(error=self.wait_error)


def test_the_index_is_created_as_multi():
    table, warnings = FakeTable(["item_id", "item-subitem"]), []
    assert m.v219_resource_planner_item_ids_index(table, None, warnings.append)
    assert table.created == [("item_ids", True)]
    assert warnings == []


def test_an_existing_index_is_left_alone():
    table = FakeTable(["item_ids"])
    assert m.v219_resource_planner_item_ids_index(table, None, print) is False
    assert table.created == []


def test_errors_are_warned_not_raised():
    warnings = []
    assert (
        m.v219_resource_planner_item_ids_index(
            FakeTable(list_error=RuntimeError("down")), None, warnings.append
        )
        is False
    )
    assert (
        m.v219_resource_planner_item_ids_index(
            FakeTable(create_error=RuntimeError("full")), None, warnings.append
        )
        is False
    )
    assert len(warnings) == 2 and "down" in warnings[0] and "full" in warnings[1]


def test_a_slow_index_build_is_warned_and_still_counts_as_created():
    table, warnings = FakeTable(wait_error=RuntimeError("timeout")), []
    assert m.v219_resource_planner_item_ids_index(table, None, warnings.append)
    assert table.created == [("item_ids", True)]
    assert len(warnings) == 1 and "timeout" in warnings[0]


def test_release_219_runs_through_the_resource_planner_table():
    source = (SRC_ROOT / "initdb" / "upgrade.py").read_text()
    tree = ast.parse(source)
    release = next(
        n.value.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and getattr(n.targets[0], "id", None) == "release_version"
    )
    assert release >= 219
    assert '"resource_planner",' in source
    assert "if version == 219:" in source
    assert "v219_resource_planner_item_ids_index(" in source
