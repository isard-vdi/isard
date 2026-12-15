#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The covered and live lists of a recycle-bin purge pass, stored once for all its delete jobs."""

import json
import uuid
import zlib
from collections.abc import Iterable

from redis import Redis

PURGE_CONTEXT_TTL = 24 * 3600


class PurgeContextExpired(Exception):
    """The pass's lists are gone or unreadable; the worker must not guess."""


def _key(ref: str) -> str:
    return f"purge:{ref}"


def store(
    redis: Redis,
    covered_paths: Iterable[str] | None,
    live_uuids: Iterable[str] | None,
    ttl: int = PURGE_CONTEXT_TTL,
) -> str:
    """Store one pass's lists in one key and return the ref its jobs carry; ``live_uuids=None`` stays unknown."""
    ref = uuid.uuid4().hex
    lists = {
        "covered": list(covered_paths or []),
        "live": None if live_uuids is None else list(live_uuids),
    }
    blob = zlib.compress(json.dumps(lists, separators=(",", ":")).encode())
    redis.set(_key(ref), blob, ex=ttl)
    return ref


def load(redis: Redis, ref: str) -> tuple[list[str], list[str] | None]:
    """``(covered_paths, live_uuids)`` of a pass; raises ``PurgeContextExpired`` when gone or unreadable."""
    blob = redis.get(_key(ref))
    if blob is None:
        raise PurgeContextExpired(f"purge context {ref} is gone")
    try:
        lists = json.loads(zlib.decompress(blob))
        covered, live = lists["covered"], lists["live"]
    except (zlib.error, ValueError, TypeError, KeyError) as e:
        raise PurgeContextExpired(f"purge context {ref} is unreadable") from e
    if not isinstance(covered, list) or not isinstance(live, (list, type(None))):
        raise PurgeContextExpired(f"purge context {ref} is unreadable")
    return covered, live
