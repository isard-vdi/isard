# SPDX-License-Identifier: AGPL-3.0-or-later

"""In-memory stand-in for the slice of ReQL the GPU reservable code uses."""

import copy
import re
from contextlib import nullcontext


class E:
    def __init__(self, value):
        self.v = value

    def __getitem__(self, key):
        if isinstance(self.v, dict):
            return E(self.v.get(key))
        return E([d.get(key) for d in self.v])

    def default(self, value):
        return E(value if self.v is None else self.v)

    def contains(self, other):
        other = other.v if isinstance(other, E) else other
        return E(other in (self.v or []))

    def eq(self, other):
        return E(self.v == (other.v if isinstance(other, E) else other))

    def ne(self, other):
        return E(self.v != (other.v if isinstance(other, E) else other))

    def match(self, pattern):
        return E(self.v is not None and re.search(pattern, self.v) is not None)

    def __and__(self, other):
        return E(bool(self.v) and bool(other.v))

    def __or__(self, other):
        return E(bool(self.v) or bool(other.v))


class _Seq:
    def __init__(self, docs, table=None):
        self.docs = docs
        self.table = table

    def filter(self, pred):
        if callable(pred):
            keep = [d for d in self.docs if pred(E(d)).v]
        else:
            keep = [d for d in self.docs if all(d.get(k) == v for k, v in pred.items())]
        return _Seq(keep, self.table)

    def pluck(self, *fields):
        return _Seq(
            [{f: d[f] for f in fields if f in d} for d in self.docs], self.table
        )

    def __getitem__(self, field):
        return _Seq([d.get(field) for d in self.docs], self.table)

    def count(self):
        return _Val(len(self.docs))

    def update(self, changes):
        for d in self.docs:
            self.table.rows[d["id"]].update(copy.deepcopy(changes))
        return _Val({"replaced": len(self.docs), "unchanged": 0, "errors": 0})

    def delete(self):
        for d in self.docs:
            self.table.rows.pop(d["id"], None)
        return _Val({"deleted": len(self.docs), "unchanged": 0, "errors": 0})

    def run(self, conn=None):
        return copy.deepcopy(self.docs)


class _Val:
    def __init__(self, value):
        self.value = value

    def run(self, conn=None):
        return copy.deepcopy(self.value)


class _Doc:
    def __init__(self, table, key):
        self.table = table
        self.key = key

    def run(self, conn=None):
        return copy.deepcopy(self.table.rows.get(self.key))

    def pluck(self, *fields):
        row = self.table.rows.get(self.key)
        return _Val(None if row is None else {f: row[f] for f in fields if f in row})

    def update(self, changes):
        if self.key not in self.table.rows:
            return _Val({"replaced": 0, "unchanged": 0, "skipped": 1, "errors": 0})
        self.table.rows[self.key].update(copy.deepcopy(changes))
        return _Val({"replaced": 1, "unchanged": 0, "errors": 0})

    def delete(self):
        gone = self.table.rows.pop(self.key, None)
        return _Val({"deleted": int(gone is not None), "unchanged": 0, "errors": 0})


class _Table(_Seq):
    def __init__(self, rows):
        self.rows = rows

    @property
    def docs(self):
        return list(self.rows.values())

    @property
    def table(self):
        return self

    def get(self, key):
        return _Doc(self, key)

    def get_all(self, *keys, index="id"):
        if len(keys) == 1 and isinstance(keys[0], _Args):
            keys = keys[0].values
        if index == "id":
            return _Seq([self.rows[k] for k in keys if k in self.rows], self)
        fields = index.split("-")
        return _Seq(
            [d for d in self.docs for k in keys if [d.get(f) for f in fields] == k],
            self,
        )

    def insert(self, doc, conflict="error"):
        key = doc["id"]
        if key in self.rows and conflict == "update":
            self.rows[key].update(copy.deepcopy(doc))
            return _Val({"replaced": 1, "inserted": 0, "unchanged": 0, "errors": 0})
        self.rows[key] = copy.deepcopy(doc)
        return _Val({"inserted": 1, "replaced": 0, "unchanged": 0, "errors": 0})


class _Args:
    def __init__(self, values):
        self.values = list(values)


class FakeDB:
    def __init__(self, **tables):
        self.tables = {name: _Table(dict(rows)) for name, rows in tables.items()}

    def table(self, name):
        return self.tables.setdefault(name, _Table({}))

    def rows(self, name):
        return self.tables[name].rows


def install(monkeypatch, module, cls, db):
    """Point ``module.r`` at ``db`` and make ``cls`` talk to it."""
    monkeypatch.setattr(module.r, "table", db.table)
    monkeypatch.setattr(module.r, "expr", E)
    monkeypatch.setattr(module.r, "args", _Args)
    monkeypatch.setattr(cls, "_rdb_context", classmethod(lambda c: nullcontext()))
    monkeypatch.setattr(
        type(cls), "_rdb_connection", property(lambda self: None), raising=False
    )
