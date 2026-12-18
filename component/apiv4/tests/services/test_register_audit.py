#
#   Copyright © 2026 Josep Maria Viñolas Auquer
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib

import pytest
from api.dependencies import rate_limiting
from api.services import register_audit


def test_fingerprint_is_keyed_with_the_installation_secret(monkeypatch):
    monkeypatch.setenv("API_ISARDVDI_SECRET", "secret-a")
    a = register_audit.code_fingerprint("abc123")
    assert a == register_audit.code_fingerprint("abc123")

    monkeypatch.setenv("API_ISARDVDI_SECRET", "secret-b")
    assert register_audit.code_fingerprint("abc123") != a

    # A plain hash could be reversed by trying the 36^6 codes.
    assert a not in hashlib.sha256(b"abc123").hexdigest()


class _FakePipeline:
    def __init__(self, store):
        self.store = store
        self.ops = []

    def zremrangebyscore(self, key, low, high):
        self.ops.append(("zrem", key, low, high))

    def zadd(self, key, mapping):
        self.ops.append(("zadd", key, mapping))

    def zrange(self, key, start, stop, withscores):
        self.ops.append(("zrange", key))

    def expire(self, key, seconds):
        self.ops.append(("expire", key, seconds))

    def execute(self):
        out = []
        for op in self.ops:
            zset = self.store.setdefault(op[1], {})
            if op[0] == "zrem":
                for member in [m for m, s in zset.items() if op[2] <= s <= op[3]]:
                    del zset[member]
                out.append(None)
            elif op[0] == "zadd":
                zset.update(op[2])
                out.append(1)
            elif op[0] == "zrange":
                out.append(sorted(zset.items(), key=lambda item: item[1]))
            else:
                out.append(True)
        return out


class _FakeRedis:
    def __init__(self, store):
        self.store = store

    def pipeline(self):
        return _FakePipeline(self.store)


def _limiter(monkeypatch, store, max_requests=2):
    limiter = rate_limiting.RedisRateLimiter(
        "test", max_requests=max_requests, window_seconds=60
    )
    monkeypatch.setattr(limiter, "_redis", lambda: _FakeRedis(store))
    return limiter


def test_redis_limiter_shares_its_window_between_processes(monkeypatch):
    store = {}
    first, second = _limiter(monkeypatch, store), _limiter(monkeypatch, store)

    assert first.hit("user") == 0
    assert second.hit("user") == 0
    assert first.hit("user") > 0
    assert second.hit("other-user") == 0


def test_redis_limiter_never_stores_the_key_in_clear(monkeypatch):
    store = {}
    _limiter(monkeypatch, store).hit(("saml", "cat", "uid-1"))

    (key,) = store
    assert key.startswith("ratelimit:test:")
    assert "uid-1" not in key


def test_redis_limiter_falls_back_to_the_process_window(monkeypatch):
    limiter = rate_limiting.RedisRateLimiter("test", max_requests=1, window_seconds=60)

    def broken():
        raise ConnectionError("no redis")

    monkeypatch.setattr(limiter, "_redis", broken)

    assert limiter.hit("user") == 0
    assert limiter.hit("user") > 0
    assert limiter._redis_down_until > 0


@pytest.mark.parametrize(
    "addr", ["10.2.0.1", "192.0.2.7", "127.0.0.1", "::1", "testclient", ""]
)
def test_private_or_unknown_addresses_are_not_a_client(addr):
    assert register_audit.is_public_addr(addr) is False


def test_a_global_address_is_a_client():
    import ipaddress

    assert register_audit.is_public_addr(str(ipaddress.IPv4Address(0x08080808)))
