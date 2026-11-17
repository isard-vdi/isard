# SPDX-License-Identifier: AGPL-3.0-or-later

"""In-memory stand-in for the slice of ReQL the GPU reservable code uses."""

import copy
import re
from contextlib import nullcontext


def _v(x, doc):
    return x.f(doc) if isinstance(x, E) else x


class E:
    """A ReQL expression evaluated against the current document."""

    def __init__(self, value=None, f=None):
        self.f = f if f is not None else (lambda doc: value)

    def _op(self, fn, *others):
        return E(f=lambda d: fn(self.f(d), *[_v(o, d) for o in others]))

    def __getitem__(self, key):
        def get(v):
            if isinstance(v, dict):
                return v.get(key)
            return [x.get(key) for x in v or []]

        return self._op(get)

    def default(self, value):
        return self._op(lambda v, dv: dv if v is None else v, value)

    def contains(self, other):
        return self._op(lambda v, o: o in (v or []), other)

    def eq(self, other):
        return self._op(lambda v, o: v == o, other)

    def ne(self, other):
        return self._op(lambda v, o: v != o, other)

    __eq__ = eq
    __ne__ = ne
    __hash__ = None

    def __le__(self, other):
        return self._op(lambda v, o: v <= o, other)

    def __ge__(self, other):
        return self._op(lambda v, o: v >= o, other)

    def __lt__(self, other):
        return self._op(lambda v, o: v < o, other)

    def __gt__(self, other):
        return self._op(lambda v, o: v > o, other)

    def during(self, start, end):
        return self._op(lambda v, a, b: a <= v < b, start, end)

    def match(self, pattern):
        return self._op(lambda v: v is not None and re.search(pattern, v) is not None)

    def __and__(self, other):
        return self._op(lambda v, o: bool(v) and bool(o), other)

    def __or__(self, other):
        return self._op(lambda v, o: bool(v) or bool(o), other)


def _not(expr):
    return expr._op(lambda v: not v)


def _keep(pred, doc):
    if callable(pred) and not isinstance(pred, E):
        pred = pred(E(doc))
    return bool(_v(pred, doc))


class _Seq:
    def __init__(self, docs, table=None):
        self.docs = docs
        self.table = table

    def filter(self, pred):
        if isinstance(pred, dict):
            keep = [d for d in self.docs if all(d.get(k) == v for k, v in pred.items())]
        else:
            keep = [d for d in self.docs if _keep(pred, d)]
        return _Seq(keep, self.table)

    def union(self, other):
        return _Seq(self.docs + other.docs, self.table)

    def distinct(self):
        out = []
        for d in self.docs:
            if d not in out:
                out.append(d)
        return _Seq(out, self.table)

    def pluck(self, *fields):
        return _Seq(
            [{f: d[f] for f in fields if f in d} for d in self.docs], self.table
        )

    def __getitem__(self, field):
        return _Seq([d.get(field) for d in self.docs], self.table)

    def count(self):
        return _Val(len(self.docs))

    def is_empty(self):
        return _Val(not self.docs)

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

    def not_(self):
        return _Val(not self.value)

    def branch(self, if_true, if_false):
        chosen = if_true if self.value else if_false
        return chosen if isinstance(chosen, _Seq) else _Seq(_v(chosen, None))


class _LazySeq(_Seq):
    """A sequence read only when something consumes it, as a branch does."""

    def __init__(self, thunk, table):
        self._thunk, self.table = thunk, table

    @property
    def docs(self):
        return self._thunk()


def _lazy(name):
    def op(self, *args):
        return _LazySeq(
            lambda: getattr(_Seq(self.docs, self.table), name)(*args).docs,
            self.table,
        )

    return op


for _name in ("filter", "union", "distinct", "pluck", "__getitem__"):
    setattr(_LazySeq, _name, _lazy(_name))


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
        self.index_reads = []
        self.missing_indexes = set()

    def _read_index(self, index, docs):
        self.index_reads.append(index)
        if index in self.missing_indexes:
            raise RuntimeError("Index `%s` was not found" % index)
        return docs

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
        expanded = []
        for k in keys:
            if isinstance(k, list) and any(isinstance(x, _Args) for x in k):
                head = [x for x in k if not isinstance(x, _Args)]
                for arg in next(x for x in k if isinstance(x, _Args)).values:
                    expanded.append(head + [arg])
            else:
                expanded.append(k)
        keys = expanded
        if index == "id":
            return _Seq([self.rows[k] for k in keys if k in self.rows], self)
        if index == "item_ids":
            return _LazySeq(
                lambda: self._read_index(
                    index,
                    [
                        d
                        for d in self.docs
                        for k in keys
                        if k in (d.get("item_ids") or [])
                    ],
                ),
                self,
            )
        if index in ("item_id", "subitem_id"):
            return _Seq([d for d in self.docs for k in keys if d.get(index) == k], self)
        if index == "item-subitem":
            fields = ["item_id", "subitem_id"]
        elif index == "type-item":
            fields = ["item_type", "item_id"]
        else:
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
    monkeypatch.setattr(module.r, "row", E(f=lambda doc: doc))
    monkeypatch.setattr(module.r, "not_", _not)
    monkeypatch.setattr(cls, "_rdb_context", classmethod(lambda c: nullcontext()))
    monkeypatch.setattr(
        type(cls), "_rdb_connection", property(lambda self: None), raising=False
    )
