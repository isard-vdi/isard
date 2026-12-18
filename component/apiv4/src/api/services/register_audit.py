#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2026 Josep Maria Viñolas Auquer
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Audit trail of the register-code endpoints: who, from where, which code and what came of it."""

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import Request

logger = logging.getLogger("apiv4.register")

REGISTER_CODE = re.compile(r"[0-9a-z]{6}")

# Outcomes, as they appear in the ``outcome`` field of the log line.
CREATED = "created"
RE_REGISTERED = "re_registered"
MALFORMED = "malformed"
NOT_FOUND = "not_found"
OTHER_CATEGORY = "other_category"
USER_EXISTS = "user_exists"
RATE_LIMITED = "rate_limited"
FAILED = "failed"

_FINGERPRINT_CONTEXT = b"isardvdi register code fingerprint"

# One worker keeps the audit lines in order and lets flush() wait for them.
_audit_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="register-audit")


def submit(fn, *args):
    """Run an audit task after the response, off the request path."""
    _audit_pool.submit(fn, *args)


def flush():
    """Wait for the audit tasks submitted so far."""
    _audit_pool.submit(lambda: None).result()


def _fingerprint_key() -> bytes:
    # Keyed: the logged hash must not lead back to the code.
    secret = os.environ.get("API_ISARDVDI_SECRET", "")
    return hmac.new(secret.encode(), _FINGERPRINT_CONTEXT, hashlib.sha256).digest()


def code_fingerprint(code: str) -> str:
    """Stable per installation, and does not reveal the code."""
    return hmac.new(_fingerprint_key(), code.encode(), hashlib.sha256).hexdigest()[:16]


def forwarded_for(request: Request) -> list[str]:
    """Every address in the X-Forwarded-For headers, in order."""
    return [
        addr.strip()
        for header in request.headers.getlist("x-forwarded-for")
        for addr in header.split(",")
        if addr.strip()
    ]


def proxy_seen_addr(request: Request) -> str:
    """The last X-Forwarded-For entry, the one our proxy appends."""
    chain = forwarded_for(request)
    if chain:
        return chain[-1]
    return request.client.host if request.client else ""


def is_public_addr(addr: str) -> bool:
    """False for private or loopback addresses: the proxy did not see the real client."""
    try:
        return ipaddress.ip_address(addr).is_global
    except ValueError:
        return False


def client_limit_addr(request: Request) -> str:
    """The proxy-seen address if public, else the client-declared one if public, else none."""
    addr = proxy_seen_addr(request)
    if is_public_addr(addr):
        return addr
    chain = forwarded_for(request)
    if chain and is_public_addr(chain[0]):
        return chain[0]
    return ""


def registration_entry(request: Request, code: str, code_data: dict) -> dict:
    """What a successful code use stores on the user's ``registrations``."""
    payload = request.token_payload
    return {
        "time": int(time.time()),
        "method": request.method,
        "provider": payload.get("provider"),
        "group": code_data.get("group_id"),
        "role": code_data.get("role_id"),
        "code_fingerprint": code_fingerprint(code),
        "client_addr": proxy_seen_addr(request),
        "user_agent": request.headers.get("user-agent", ""),
    }


def log_attempt(request: Request, outcome: str, code: str | None = None, **details):
    """One line per register-code attempt on the ``apiv4.register`` logger."""
    payload = getattr(request, "token_payload", None) or {}
    record = {
        "event": "register_code",
        "outcome": outcome,
        "method": request.method,
        "provider": payload.get("provider"),
        "uid": payload.get("user_id"),
        "username": payload.get("username"),
        "email": payload.get("email"),
        "category_id": payload.get("category_id"),
        "client_addr": proxy_seen_addr(request),
        "forwarded_for": forwarded_for(request),
        "user_agent": request.headers.get("user-agent", ""),
    }
    if code is not None:
        record["code_fingerprint"] = code_fingerprint(code)
        record["code_well_formed"] = bool(REGISTER_CODE.fullmatch(code))
    record.update(details)
    level = logging.INFO if outcome in (CREATED, RE_REGISTERED) else logging.WARNING
    logger.log(level, "register code %s", outcome, extra={"register": record})
