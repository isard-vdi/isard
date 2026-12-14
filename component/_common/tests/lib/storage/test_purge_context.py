# SPDX-License-Identifier: AGPL-3.0-or-later

"""A purge pass stores its covered and live lists once; the jobs carry a ref."""

import pytest
from isardvdi_common.lib.storage import purge_context


class FakeRedis:
    def __init__(self):
        self.sets, self.strings, self.ttls = {}, {}, {}

    def pipeline(self, transaction=True):
        return _Pipe(self)

    def get(self, key):
        v = self.strings.get(key)
        return v.encode() if v is not None else None

    def smembers(self, key):
        return {m.encode() for m in self.sets.get(key, set())}


class _Pipe:
    def __init__(self, r):
        self.r, self.ops = r, []

    def sadd(self, key, *members):
        self.ops.append(lambda: self.r.sets.setdefault(key, set()).update(members))

    def expire(self, key, ttl):
        self.ops.append(lambda: self.r.ttls.__setitem__(key, ttl))

    def set(self, key, value, ex=None):
        def run():
            self.r.strings[key] = value
            self.r.ttls[key] = ex

        self.ops.append(run)

    def execute(self):
        for op in self.ops:
            op()


def test_round_trips_both_lists():
    r = FakeRedis()
    ref = purge_context.store(r, ["/a.qcow2", "/b.qcow2"], ["u1", "u2", "u3"])
    covered, live = purge_context.load(r, ref)
    assert sorted(covered) == ["/a.qcow2", "/b.qcow2"]
    assert sorted(live) == ["u1", "u2", "u3"]


def test_unknown_live_set_stays_unknown():
    r = FakeRedis()
    ref = purge_context.store(r, ["/a.qcow2"], None)
    assert purge_context.load(r, ref) == (["/a.qcow2"], None)


def test_empty_lists_are_stored_not_mistaken_for_gone():
    r = FakeRedis()
    ref = purge_context.store(r, [], [])
    assert purge_context.load(r, ref) == ([], [])


def test_big_lists_are_stored_in_chunks():
    r = FakeRedis()
    live = [f"uuid-{i}" for i in range(12000)]
    ref = purge_context.store(r, [], live)
    _, got = purge_context.load(r, ref)
    assert len(got) == 12000


def test_every_key_gets_a_ttl():
    r = FakeRedis()
    ref = purge_context.store(r, ["/a"], ["u"], ttl=60)
    assert set(r.ttls.values()) == {60}
    assert {f"purge:{ref}:{k}" for k in ("covered", "live", "meta")} <= set(r.ttls)


def test_a_gone_ref_raises():
    with pytest.raises(purge_context.PurgeContextExpired):
        purge_context.load(FakeRedis(), "nope")


def test_a_pass_that_expires_mid_read_raises():
    r = FakeRedis()
    ref = purge_context.store(r, ["/a"], ["u"])
    real = r.smembers

    def expiring(key):
        out = real(key)
        r.strings.pop(f"purge:{ref}:meta", None)
        return out

    r.smembers = expiring
    with pytest.raises(purge_context.PurgeContextExpired):
        purge_context.load(r, ref)
