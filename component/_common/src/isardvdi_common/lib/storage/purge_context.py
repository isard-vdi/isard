#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The covered and live lists of a recycle-bin purge pass, stored once for all its delete jobs."""

import uuid

PURGE_CONTEXT_TTL = 24 * 3600
_CHUNK = 5000


class PurgeContextExpired(Exception):
    """The pass's lists are gone; the worker must not guess."""


def _key(ref, kind):
    return f"purge:{ref}:{kind}"


def store(redis, covered_paths, live_uuids, ttl=PURGE_CONTEXT_TTL):
    """Store one pass's lists and return the ref its jobs carry; ``live_uuids=None`` stays unknown."""
    ref = uuid.uuid4().hex
    pipe = redis.pipeline(transaction=True)
    for kind, values in (("covered", covered_paths), ("live", live_uuids)):
        values = list(values or [])
        for i in range(0, len(values), _CHUNK):
            pipe.sadd(_key(ref, kind), *values[i : i + _CHUNK])
        pipe.expire(_key(ref, kind), ttl)
    pipe.set(
        _key(ref, "meta"), "known" if live_uuids is not None else "unknown", ex=ttl
    )
    pipe.execute()
    return ref


def _decode(members):
    return [m.decode() if isinstance(m, bytes) else m for m in members]


def load(redis, ref):
    """``(covered_paths, live_uuids)`` of a pass; raises ``PurgeContextExpired`` when it is gone."""
    meta = redis.get(_key(ref, "meta"))
    if meta is None:
        raise PurgeContextExpired(f"purge context {ref} is gone")
    unknown = _decode([meta])[0] == "unknown"
    covered = _decode(redis.smembers(_key(ref, "covered")))
    live = None if unknown else _decode(redis.smembers(_key(ref, "live")))
    # meta is written last, so it outlives the lists
    if redis.get(_key(ref, "meta")) is None:
        raise PurgeContextExpired(f"purge context {ref} expired while loading")
    return covered, live
