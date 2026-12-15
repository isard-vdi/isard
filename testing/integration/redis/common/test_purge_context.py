# SPDX-License-Identifier: AGPL-3.0-or-later

"""A purge pass's lists as the real Redis keeps them: one compressed key that expires."""

import re
import uuid

import pytest
from isardvdi_common.lib.storage import purge_context


def test_load_returns_the_lists_the_pass_stored(scratch_redis):
    covered = ["/isard/groups/a.qcow2", "/isard/groups/b.qcow2"]
    live = [str(uuid.uuid4()) for _ in range(3)]
    ref = purge_context.store(scratch_redis, covered, live)

    covered_back, live_back = purge_context.load(scratch_redis, ref)

    assert sorted(covered_back) == sorted(covered)
    assert sorted(live_back) == sorted(live)


def test_a_pass_is_one_key_that_expires_with_the_ttl(scratch_redis):
    ref = purge_context.store(scratch_redis, ["/a.qcow2"], ["u1"], ttl=600)

    keys = [key.decode() for key in scratch_redis.scan_iter("purge:*")]

    assert keys == [f"purge:{ref}"]
    assert 590_000 < scratch_redis.pttl(keys[0]) <= 600_000


def test_an_unknown_live_list_stays_unknown(scratch_redis):
    ref = purge_context.store(scratch_redis, ["/a.qcow2"], None)

    loaded = purge_context.load(scratch_redis, ref)

    assert loaded == (["/a.qcow2"], None)


def test_a_pass_whose_key_is_gone_refuses(scratch_redis):
    ref = purge_context.store(scratch_redis, ["/a.qcow2"], ["u1"])
    scratch_redis.delete(f"purge:{ref}")

    with pytest.raises(
        purge_context.PurgeContextExpired,
        match=re.escape(f"purge context {ref} is gone"),
    ):
        purge_context.load(scratch_redis, ref)


def test_a_pass_whose_value_is_unreadable_refuses(scratch_redis):
    ref = purge_context.store(scratch_redis, ["/a.qcow2"], ["u1"])
    scratch_redis.set(f"purge:{ref}", b"garbage", keepttl=True)

    with pytest.raises(
        purge_context.PurgeContextExpired,
        match=re.escape(f"purge context {ref} is unreadable"),
    ):
        purge_context.load(scratch_redis, ref)


def test_a_pass_of_25000_live_disks_takes_less_memory_than_their_ids(scratch_redis):
    ref = purge_context.store(
        scratch_redis, [], [str(uuid.uuid4()) for _ in range(25000)]
    )

    used = scratch_redis.memory_usage(f"purge:{ref}", samples=0)

    assert used < 25000 * 36
