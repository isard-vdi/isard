"""Sliding-window rate limiters: ``RateLimiter`` per process, ``RedisRateLimiter`` in Redis."""

import asyncio
import hashlib
import os
import time
import uuid
from collections import defaultdict
from email.utils import formatdate
from threading import Lock
from typing import Awaitable, Callable, Hashable

from api.dependencies.jwt_token import TokenPayload
from api.services import register_audit
from api.services.error import Error
from fastapi import Depends, Request
from isardvdi_common.connections.redis_urls import RQ_DB
from redis import ConnectionPool, Redis


class RateLimiter:
    def __init__(self, max_requests=None, window_seconds=None):
        self.max_requests = max_requests or int(
            os.environ.get("DIRECT_VIEWER_RATE_LIMIT", "30")
        )
        self.window_seconds = window_seconds or int(
            os.environ.get("DIRECT_VIEWER_RATE_WINDOW", "60")
        )
        self._requests = defaultdict(list)
        self._lock = Lock()

    def is_limited(self, request: Request) -> bool:
        """Returns True if IP exceeds rate limit. Never raises."""
        ip = request.headers.get(
            "x-forwarded-for", request.client.host if request.client else "unknown"
        )
        if "," in ip:
            ip = ip.split(",")[0].strip()
        return self.hit(ip) > 0

    def hit(self, key: Hashable) -> float:
        """Records a request for key. Returns the seconds until key is allowed
        again, or 0 if this request is allowed."""
        now = time.time()
        cutoff = now - self.window_seconds

        with self._lock:
            requests = [t for t in self._requests[key] if t > cutoff]
            requests.append(now)
            self._requests[key] = requests
            if len(requests) > self.max_requests:
                return requests[-self.max_requests] + self.window_seconds - now
            return 0.0


class RedisRateLimiter(RateLimiter):
    """Window shared in Redis; falls back to the process window while Redis is unreachable."""

    RETRY_REDIS_AFTER = 30

    def __init__(self, name: str, max_requests=None, window_seconds=None):
        super().__init__(max_requests, window_seconds)
        self.name = name
        self._pool = None
        self._redis_down_until = 0.0

    def _redis(self) -> Redis:
        if self._pool is None:
            self._pool = ConnectionPool(
                host=os.environ.get("REDIS_HOST") or "isard-redis",
                port=int(os.environ.get("REDIS_PORT") or 6379),
                password=os.environ.get("REDIS_PASSWORD", ""),
                db=RQ_DB,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
        return Redis(connection_pool=self._pool)

    def hit(self, key: Hashable) -> float:
        now = time.time()
        if now < self._redis_down_until:
            return super().hit(key)
        redis_key = "ratelimit:%s:%s" % (
            self.name,
            hashlib.sha256(repr(key).encode()).hexdigest()[:32],
        )
        try:
            pipe = self._redis().pipeline()
            pipe.zremrangebyscore(redis_key, 0, now - self.window_seconds)
            pipe.zadd(redis_key, {f"{now}:{uuid.uuid4().hex}": now})
            pipe.zrange(redis_key, 0, -1, withscores=True)
            pipe.expire(redis_key, int(self.window_seconds) + 1)
            requests = [score for _, score in pipe.execute()[2]]
        except Exception:
            self._redis_down_until = now + self.RETRY_REDIS_AFTER
            return super().hit(key)
        if len(requests) > self.max_requests:
            return requests[-self.max_requests] + self.window_seconds - now
        return 0.0


# Singleton for the direct viewer endpoints
direct_viewer_limiter = RateLimiter()

register_user_limiter = RedisRateLimiter(
    "register-user", max_requests=10, window_seconds=1 * 60
)
register_ip_limiter = RedisRateLimiter(
    "register-ip", max_requests=300, window_seconds=5 * 60
)


def register_rate_limit(
    token_dependency: Callable[..., Awaitable[TokenPayload]],
) -> Callable[..., Awaitable[None]]:
    async def dependency(
        request: Request, payload: TokenPayload = Depends(token_dependency)
    ) -> None:
        # The user is checked first so a token over its own limit can't exhaust the budget of an IP
        retry_after = await asyncio.to_thread(
            register_user_limiter.hit,
            (payload["provider"], payload["category_id"], payload["user_id"]),
        )
        addr = register_audit.client_limit_addr(request)
        if not retry_after and addr:
            retry_after = await asyncio.to_thread(register_ip_limiter.hit, addr)
        if retry_after:
            register_audit.log_attempt(
                request, register_audit.RATE_LIMITED, retry_after=round(retry_after)
            )
            error = Error("too_many_requests", "Too many registration attempts.")
            error.headers = {
                "Retry-After": formatdate(time.time() + retry_after, usegmt=True)
            }
            raise error

    return dependency


# Timing normalization constants
MIN_RESPONSE_TIME = float(os.environ.get("DIRECT_VIEWER_MIN_RESPONSE_TIME", "3.0"))

ALLOWED_PROTOCOLS = {
    "browser-vnc",
    "browser-rdp",
    "file-spice",
    "file-rdpgw",
}
