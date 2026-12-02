#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``Storage.write_reading`` decides inside the write whether a reading may
set the status, so a row sent to the recycle bin after the task read the disk
stays ``recycled``. ``r`` is replaced with a tiny evaluator that applies the
update to an in-memory row, the way the server would."""

from contextlib import nullcontext

import pytest


class _Bool:
    def __init__(self, value):
        self._value = bool(value)

    def __bool__(self):
        return self._value

    def or_(self, other):
        return _Bool(self._value or bool(other))

    def and_(self, other):
        return _Bool(self._value and bool(other))


class _Value:
    def __init__(self, value):
        self._value = value

    def default(self, fallback):
        return _Value(fallback if self._value is None else self._value)

    def eq(self, other):
        return _Bool(self._value == other)

    def gt(self, other):
        return _Bool(self._value > other)

    def append(self, item):
        return [*self._value, item]

    def __getitem__(self, field):
        return _Value(self._value.get(field) if isinstance(self._value, dict) else None)

    def merge(self, other):
        return _Value({**self._value, **other})


class _Literal:
    def __init__(self, value):
        self.value = value


def _merged(old, new):
    if isinstance(new, _Literal):
        return new.value
    if isinstance(new, dict):
        old = old if isinstance(old, dict) else {}
        return {**old, **{k: _merged(old.get(k), v) for k, v in new.items()}}
    return new


class _Row:
    def __init__(self, doc):
        self._doc = doc

    def __getitem__(self, field):
        return _Value(self._doc.get(field))


class _Expr(dict):
    def without(self, *fields):
        return {k: v for k, v in self.items() if k not in fields}


class _List(list):
    def contains(self, value):
        return _Bool(value._value in self)

    def min(self):
        return min(v._value if isinstance(v, _Value) else v for v in self)


class _Get:
    def __init__(self, store, doc_id):
        self.store, self.doc_id = store, doc_id

    def update(self, change, return_changes=False):
        self.change = change
        return self

    def run(self, _conn):
        doc = self.store.get(self.doc_id)
        if doc is None:
            return {"skipped": 1, "changes": []}
        patch = self.change(_Row(doc)) if callable(self.change) else self.change
        new = _merged(doc, patch)
        self.store[self.doc_id] = new
        return {"replaced": int(new != doc), "changes": [{"new_val": new}]}


class _R:
    def __init__(self, store):
        self.store = store

    def table(self, _name):
        store = self.store
        return type("T", (), {"get": lambda _s, doc_id: _Get(store, doc_id)})()

    @staticmethod
    def branch(condition, when_true, when_false):
        return when_true if condition else when_false

    @staticmethod
    def literal(value):
        return _Literal(value)

    @staticmethod
    def expr(value):
        return _List(value) if isinstance(value, list) else _Expr(value)


@pytest.fixture
def store(monkeypatch):
    from isardvdi_common.models import storage as mod

    rows = {}
    monkeypatch.setattr(mod, "r", _R(rows))
    monkeypatch.setattr(
        mod.Storage, "_rdb_context", classmethod(lambda cls: nullcontext())
    )
    return mod.Storage, rows


def test_a_ready_reading_keeps_a_recycled_row_recycled(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "recycled", "status_time": 1}
    status = Storage.write_reading(
        {"id": "s1", "status": "ready", "qemu-img-info": {"actual-size": 7}}
    )
    assert status == "recycled"
    assert rows["s1"]["status"] == "recycled"
    assert rows["s1"]["status_time"] == 1
    assert rows["s1"]["qemu-img-info"] == {"actual-size": 7}


@pytest.mark.parametrize("current", ["maintenance", "ready", None])
def test_a_ready_reading_sets_ready_on_any_other_row(store, current):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": current, "status_time": 1}
    assert Storage.write_reading({"id": "s1", "status": "ready"}) == "ready"
    assert rows["s1"]["status"] == "ready"
    assert rows["s1"]["status_time"] > 1


@pytest.mark.parametrize("reading", ["broken_chain", "orphan", "deleted"])
def test_no_reading_moves_a_recycled_row(store, reading):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "recycled"}
    assert Storage.write_reading({"id": "s1", "status": reading}) == "recycled"


def test_an_observer_leaves_a_row_in_maintenance_to_its_chain(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "maintenance", "status_time": 1}
    status = Storage.write_reading(
        {"id": "s1", "status": "ready", "qemu-img-info": {"actual-size": 7}},
        observer=True,
    )
    assert status == "maintenance"
    assert rows["s1"]["status_time"] == 1
    assert rows["s1"]["qemu-img-info"] == {"actual-size": 7}


def test_the_chain_that_holds_maintenance_releases_it(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "maintenance", "status_time": 1}
    assert Storage.write_reading({"id": "s1", "status": "ready"}) == "ready"


def test_an_observer_that_finds_no_file_does_not_delete_a_ready_row(store):
    """#8797: an OBSERVER read is a size refresh nobody asked to delete anything.
    When its path has gone (the migration moved the disk out from under it) it
    reports ``deleted`` -- but an observer must never turn that into a deletion of
    a live row. The row (and the desktops behind it) must stay as they are; a
    genuine ``find`` is what deletes. Fails on ``main``, where the observer's
    ``deleted`` lands on the ``ready`` row and the change-handler then Fails every
    desktop on it."""
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "ready", "status_time": 1}
    status = Storage.write_reading({"id": "s1", "status": "deleted"}, observer=True)
    assert status == "ready"
    assert rows["s1"]["status"] == "ready"
    assert rows["s1"]["status_time"] == 1


def test_a_non_observer_reading_still_deletes_a_ready_row(store):
    """Control: a NON-observer read (a ``find``, an admin check) that finds no
    file still deletes the row, exactly as before. Passes on ``main`` and after
    the fix -- only the observer path changes."""
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "ready", "status_time": 1}
    assert Storage.write_reading({"id": "s1", "status": "deleted"}) == "deleted"
    assert rows["s1"]["status"] == "deleted"


def test_a_row_deleted_after_the_reading_started_stays_deleted(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "deleted", "status_time": 200}
    assert Storage.write_reading({"id": "s1", "status": "ready"}, read_at=100) == (
        "deleted"
    )


def test_a_reading_started_after_the_deletion_recovers_the_row(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "deleted", "status_time": 100}
    assert Storage.write_reading({"id": "s1", "status": "ready"}, read_at=200) == (
        "ready"
    )


@pytest.mark.parametrize(
    "current, written, expected",
    [
        ("recycled", "ready", "recycled"),
        ("recycled", "maintenance", "recycled"),
        ("deleted", "ready", "deleted"),
        ("recycled", "deleted", "deleted"),
        ("maintenance", "ready", "ready"),
        ("ready", "deleted", "deleted"),
    ],
)
def test_write_status_never_brings_a_row_out_of_the_bin(
    store, current, written, expected
):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": current}
    assert Storage.write_status("s1", written) == expected
    assert rows["s1"]["status"] == expected


def test_write_status_for_a_row_that_is_gone_writes_nothing(store):
    Storage, rows = store
    assert Storage.write_status("s1", "ready") is None
    assert rows == {}


def test_a_reading_for_a_row_that_is_gone_writes_nothing(store):
    Storage, rows = store
    assert Storage.write_reading({"id": "s1", "status": "ready"}) is None
    assert rows == {}


def _damaged():
    return {
        "id": "s1",
        "status": "damaged",
        "status_time": 1,
        "damage_reason": "corruptions=3",
        "status_logs": [],
    }


@pytest.mark.parametrize("observer", [False, True])
@pytest.mark.parametrize("reading", ["ready", "orphan", "broken_chain"])
def test_no_reading_clears_damage(store, reading, observer):
    """qemu-img info opens a corrupt qcow2 that qemu-img check rejects, so its
    ``ready`` is no verdict on a damaged disk."""
    Storage, rows = store
    rows["s1"] = _damaged()
    status = Storage.write_reading(
        {"id": "s1", "status": reading, "qemu-img-info": {"actual-size": 7}},
        observer=observer,
    )
    assert status == "damaged"
    assert rows["s1"]["status"] == "damaged"
    assert rows["s1"]["status_time"] == 1
    assert rows["s1"]["damage_reason"] == "corruptions=3"
    assert rows["s1"]["qemu-img-info"] == {"actual-size": 7}


def test_a_reading_that_finds_no_file_still_deletes_a_damaged_row(store):
    Storage, rows = store
    rows["s1"] = _damaged()
    assert Storage.write_reading({"id": "s1", "status": "deleted"}) == "deleted"


def test_a_sound_check_brings_a_damaged_disk_back_to_ready(store):
    Storage, rows = store
    rows["s1"] = _damaged()
    Storage.write_check("s1")
    row = rows["s1"]
    assert row["status"] == "ready"
    assert row["damage_reason"] is None
    assert row["status_time"] > 1
    assert row["last_checked_at"] > 0
    assert row["status_logs"][-1]["status"] == "ready"
    assert row["status_logs"][-1]["found_by"] == "check_integrity"


@pytest.mark.parametrize("current", ["ready", "maintenance", "recycled", "orphan"])
def test_a_sound_check_leaves_any_other_status_alone(store, current):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": current, "status_time": 1}
    Storage.write_check("s1")
    row = rows["s1"]
    assert row["status"] == current
    assert row["status_time"] == 1
    assert row["last_checked_at"] > 0
    assert "status_logs" not in row


def test_a_corruption_marks_a_ready_disk_damaged(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "ready", "status_time": 1}
    Storage.write_check("s1", damage_reason="corruptions=62")
    row = rows["s1"]
    assert row["status"] == "damaged"
    assert row["damage_reason"] == "corruptions=62"
    assert row["status_time"] > 1
    assert row["last_checked_at"] > 0
    assert row["status_logs"][-1]["status"] == "damaged"


def test_a_corruption_on_a_damaged_disk_only_renews_the_reason(store):
    Storage, rows = store
    rows["s1"] = _damaged()
    Storage.write_check("s1", damage_reason="corruptions=62")
    row = rows["s1"]
    assert row["status"] == "damaged"
    assert row["damage_reason"] == "corruptions=62"
    assert row["status_time"] == 1
    assert row["status_logs"] == []


def test_a_check_for_a_row_that_is_gone_writes_nothing(store):
    Storage, rows = store
    Storage.write_check("s1")
    Storage.write_check("s1", damage_reason="corruptions=62")
    assert rows == {}


def test_a_check_stamps_the_integrity_health_and_the_oldest_check(store):
    Storage, rows = store
    rows["s1"] = {
        "id": "s1",
        "status": "ready",
        "health": {"checks": {"zeros": {"at": 5, "reclaimable_bytes": 9}}},
    }
    Storage.write_check("s1", leaks=3)
    health = rows["s1"]["health"]
    assert health["checks"]["integrity"]["result"] == "leaks"
    assert health["checks"]["integrity"]["at"] == rows["s1"]["last_checked_at"]
    assert health["checks"]["zeros"] == {"at": 5, "reclaimable_bytes": 9}
    assert health["checked_at"] == 5


@pytest.mark.parametrize(
    "kwargs, verdict", [({}, "ok"), ({"damage_reason": "corruptions=1"}, "damaged")]
)
def test_a_check_records_its_verdict(store, kwargs, verdict):
    Storage, rows = store
    rows["s1"] = {"id": "s1", "status": "ready"}
    Storage.write_check("s1", **kwargs)
    assert rows["s1"]["health"]["checks"]["integrity"]["result"] == verdict
    assert rows["s1"]["health"]["checked_at"] == 0


def test_a_zero_scan_replaces_the_previous_one_whole(store):
    Storage, rows = store
    rows["s1"] = {
        "id": "s1",
        "health": {
            "checks": {
                "integrity": {"at": 50, "result": "ok"},
                "zeros": {"at": 1, "result": "ok", "stale": True},
            }
        },
    }
    Storage.write_zeros("s1", 4096, reclaimable=1024)
    zeros = rows["s1"]["health"]["checks"]["zeros"]
    assert zeros["reclaimable_bytes"] == 1024 and zeros["actual_size_at_scan"] == 4096
    assert "stale" not in zeros
    assert rows["s1"]["health"]["checked_at"] == 50


def test_a_filesystem_that_cannot_punch_is_remembered(store):
    Storage, rows = store
    rows["s1"] = {"id": "s1"}
    Storage.write_zeros("s1", 4096, result="unsupported")
    assert rows["s1"]["health"]["checks"]["zeros"]["result"] == "unsupported"


def test_a_zero_scan_for_a_row_that_is_gone_writes_nothing(store):
    Storage, rows = store
    Storage.write_zeros("s1", 4096, reclaimable=1)
    assert rows == {}
