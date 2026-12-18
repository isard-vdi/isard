"""Process-local per-GPU-card pending-start registry (spread anti-herd, short TTL)."""

import threading
import time

_LOCK = threading.Lock()
_PENDING = {}  # gpu_id -> [timestamp, ...]

# TTL: long enough for a start burst, short enough to clear before it matters.
EXPIRY_SECONDS = 20


def record(gpu_id, now=None):
    """Note that a start has just committed to ``gpu_id`` (no-op for ``None``)."""
    if gpu_id is None:
        return
    now = time.time() if now is None else now
    with _LOCK:
        _PENDING.setdefault(gpu_id, []).append(now)


def counts(now=None):
    """Return ``{gpu_id: live_pending_count}``, pruning expired entries."""
    now = time.time() if now is None else now
    cutoff = now - EXPIRY_SECONDS
    out = {}
    with _LOCK:
        for gid in list(_PENDING):
            live = [t for t in _PENDING[gid] if t > cutoff]
            if live:
                _PENDING[gid] = live
                out[gid] = len(live)
            else:
                del _PENDING[gid]
    return out


def reset():
    """Clear the registry (test isolation)."""
    with _LOCK:
        _PENDING.clear()
