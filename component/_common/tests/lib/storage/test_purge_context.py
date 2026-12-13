# SPDX-License-Identifier: AGPL-3.0-or-later

"""A purge pass stores its covered and live lists once, in one key; the jobs carry a ref."""

import re
import zlib

import pytest
from isardvdi_common.lib.storage import purge_context


class FakeRedis:
    """One keyspace with ttls, as Redis keeps it."""

    def __init__(self):
        self.data, self.ttls = {}, {}

    def pipeline(self, transaction=True):
        return self

    def execute(self):
        return []

    def set(self, key, value, ex=None):
        self.data[key] = value.encode() if isinstance(value, str) else value
        self.ttls[key] = ex

    def get(self, key):
        return self.data.get(key)

    def sadd(self, key, *members):
        self.data.setdefault(key, set()).update(m.encode() for m in members)

    def smembers(self, key):
        return set(self.data.get(key, set()))

    def expire(self, key, ttl):
        self.ttls[key] = ttl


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


def test_a_pass_is_one_key_with_the_ttl():
    r = FakeRedis()

    ref = purge_context.store(r, ["/a"], ["u"], ttl=60)

    assert r.ttls == {f"purge:{ref}": 60}


def test_a_gone_ref_raises():
    with pytest.raises(purge_context.PurgeContextExpired):
        purge_context.load(FakeRedis(), "nope")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(b"garbage", id="not-compressed"),
        pytest.param(zlib.compress(b"{not json"), id="not-json"),
        pytest.param(zlib.compress(b"[]"), id="not-a-mapping"),
        pytest.param(zlib.compress(b'{"covered": []}'), id="no-live-list"),
        pytest.param(zlib.compress(b'{"covered": [], "live": {}}'), id="live-a-map"),
    ],
)
def test_an_unreadable_pass_raises_instead_of_reading_as_no_live_disk(value):
    r = FakeRedis()
    ref = purge_context.store(r, ["/a"], ["u"])
    r.set(f"purge:{ref}", value)

    with pytest.raises(
        purge_context.PurgeContextExpired,
        match=re.escape(f"purge context {ref} is unreadable"),
    ):
        purge_context.load(r, ref)
