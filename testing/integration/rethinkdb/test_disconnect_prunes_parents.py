# SPDX-License-Identifier: AGPL-3.0-or-later

"""A disconnect takes the old ancestors off ``domains.parents``, on a real server."""

import os
import uuid
from contextlib import nullcontext
from unittest.mock import patch

import pytest
from isardvdi_common.models.domain import Domain
from rethinkdb import r

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")

pytestmark = pytest.mark.skipif(
    not RETHINKDB_ADDRESS, reason="ISARD_TEST_RETHINKDB is unset"
)


def _domain(domain_id, parents, *disks, **extra):
    return {
        "id": domain_id,
        "name": domain_id,
        "kind": extra.pop("kind", "template"),
        "persistent": extra.pop("persistent", True),
        "parents": parents,
        "create_dict": {"hardware": {"disks": [{"storage_id": d} for d in disks]}},
        **extra,
    }


@pytest.fixture
def db(monkeypatch):
    host, _, port = RETHINKDB_ADDRESS.partition(":")
    name = f"disconnect_{uuid.uuid4().hex[:10]}"
    conn = r.connect(host=host, port=int(port or 28015))
    r.db_create(name).run(conn)
    conn.use(name)
    for table in ("domains", "storage"):
        r.table_create(table).run(conn)
    domains = r.table("domains")
    domains.index_create("parents", multi=True).run(conn)
    domains.index_create(
        "storage_ids",
        lambda d: d["create_dict"]["hardware"]["disks"]["storage_id"],
        multi=True,
    ).run(conn)
    domains.index_wait().run(conn)
    monkeypatch.setattr(Domain, "_rdb_context", classmethod(lambda cls: nullcontext()))
    monkeypatch.setattr(
        type(Domain), "_rdb_connection", property(lambda self: conn), raising=False
    )
    yield conn
    r.db_drop(name).run(conn)
    conn.close()


@pytest.fixture
def lineage(db):
    """t0 > t1 > {d, t2 > n}, with t1's disk just flattened and a t1 duplicate on it."""
    r.table("domains").insert(
        [
            _domain("t0", [], "s-t0"),
            _domain("t1", ["t0"], "s-t1"),
            _domain("t1-copy", ["t0"], "s-t1", duplicate_parent_template="t1"),
            _domain("d", ["t0", "t1"], "s-d", kind="desktop"),
            _domain("t2", ["t0", "t1"], "s-t2"),
            _domain("n", ["t0", "t1", "t2"], "s-n", kind="desktop", persistent=False),
            _domain("other", ["t0"], "s-other", kind="desktop"),
        ]
    ).run(db)
    r.table("storage").insert(
        [
            {"id": "s-t0", "parent": None},
            {"id": "s-t1", "parent": None},
            {"id": "s-d", "parent": "s-t1"},
            {"id": "s-t2", "parent": "s-t1"},
            {"id": "s-n", "parent": "s-t2"},
            {"id": "s-other", "parent": "s-t0"},
        ]
    ).run(db)
    return db


def _parents(conn):
    return {
        row["id"]: row["parents"]
        for row in r.table("domains").pluck("id", "parents").run(conn)
    }


PRUNED = {
    "t0": [],
    "t1": [],
    "t1-copy": [],
    "d": ["t1"],
    "t2": ["t1"],
    "n": ["t1", "t2"],
    "other": ["t0"],
}


def test_the_flattened_disks_domains_and_descendants_lose_the_old_ancestor(lineage):
    Domain.prune_parents_after_disconnect("s-t1")
    assert _parents(lineage) == PRUNED


def test_the_parents_index_stops_reaching_what_no_longer_depends_on_it(lineage):
    def derived_from(template):
        rows = r.table("domains").get_all(template, index="parents")["id"]
        return set(rows.run(lineage))

    assert derived_from("t0") == {"t1", "t1-copy", "t2", "d", "n", "other"}
    Domain.prune_parents_after_disconnect("s-t1")
    assert derived_from("t0") == {"other"}
    assert derived_from("t1") == {"t2", "d", "n"}


def test_a_failure_half_way_is_finished_by_the_redelivery(lineage):
    real = Domain._drop_parents
    calls = []

    def fail_second(domain_id, stale):
        calls.append(domain_id)
        if len(calls) == 2:
            raise RuntimeError("database went away")
        real(domain_id, stale)

    with patch.object(Domain, "_drop_parents", side_effect=fail_second):
        with pytest.raises(RuntimeError):
            Domain.prune_parents_after_disconnect("s-t1")
    half_way = _parents(lineage)
    assert half_way["t1"] == ["t0"]
    assert half_way["t1-copy"] == ["t0"]

    Domain.prune_parents_after_disconnect("s-t1")
    assert _parents(lineage) == PRUNED


def test_running_it_again_changes_nothing(lineage):
    Domain.prune_parents_after_disconnect("s-t1")
    Domain.prune_parents_after_disconnect("s-t1")
    assert _parents(lineage) == PRUNED


def test_a_disk_on_a_domain_without_ancestors_writes_nothing(lineage):
    with patch.object(Domain, "_drop_parents") as drop:
        Domain.prune_parents_after_disconnect("s-t0")
    drop.assert_not_called()
    assert _parents(lineage)["other"] == ["t0"]


def test_a_second_disk_on_the_old_template_keeps_it_on_a_real_chain(db):
    r.table("domains").insert(
        [
            _domain("t0", [], "s-a", "s-b"),
            _domain("d", ["t0"], "s-d-a", "s-d-b", kind="desktop"),
        ]
    ).run(db)
    r.table("storage").insert(
        [
            {"id": "s-a", "parent": None},
            {"id": "s-b", "parent": None},
            {"id": "s-d-a", "parent": None},
            {"id": "s-d-b", "parent": "s-b"},
        ]
    ).run(db)
    Domain.prune_parents_after_disconnect("s-d-a")
    assert _parents(db)["d"] == ["t0"]
