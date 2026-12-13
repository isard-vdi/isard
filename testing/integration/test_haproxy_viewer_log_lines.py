# SPDX-License-Identifier: AGPL-3.0-or-later

"""The portal logs one line per viewer connection, typed and with the client RTT."""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import subprocess
import time

import pytest

pytestmark = pytest.mark.real

PORTAL = "isard-portal"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ2aWV3ZXItbG9nIn0.c2ln"


def _portal_env(name: str, default: str) -> str:
    out = subprocess.run(
        ["docker", "exec", PORTAL, "printenv", name],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    return out or default


@pytest.fixture(scope="module")
def portal():
    if not os.path.exists("/var/run/docker.sock"):
        pytest.skip("needs the docker socket to read the portal log")
    return {
        "domain": _portal_env("DOMAIN", "localhost"),
        "http": int(_portal_env("HTTP_PORT", "80")),
        "https": int(_portal_env("HTTPS_PORT", "443")),
    }


def _tls(portal, port: int) -> ssl.SSLSocket:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((PORTAL, port), timeout=10)
    return ctx.wrap_socket(raw, server_hostname=portal["domain"])


def _websocket(portal, path: str) -> int:
    sock = _tls(portal, portal["https"])
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(
        (
            f"GET {path} HTTP/1.1\r\nHost: {portal['domain']}\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\n"
            f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n"
        ).encode()
    )
    try:
        sock.recv(200)
    except OSError:
        pass
    port = sock.getsockname()[1]
    sock.close()
    return port


def _lines(since: str, src_port: int, until, timeout: float = 15) -> list[dict]:
    deadline = time.monotonic() + timeout
    found: list[dict] = []
    while time.monotonic() < deadline:
        logs = subprocess.run(
            ["docker", "logs", "--since", since, PORTAL],
            capture_output=True,
            text=True,
            timeout=30,
        )
        found = []
        for line in (logs.stdout + logs.stderr).splitlines():
            if not line.startswith("{"):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("src_port") == src_port:
                found.append(entry)
        if until(found):
            return found
        time.sleep(1)
    return found


def _since() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 1))


def _is_inner(entry: dict) -> bool:
    return entry["frontend"].startswith("fe_http")


def _inner(since: str, src_port: int) -> dict:
    lines = _lines(since, src_port, lambda found: any(map(_is_inner, found)))
    inner = [e for e in lines if _is_inner(e)]
    assert len(inner) == 1, lines
    return inner[0]


def test_novnc_websocket_is_logged_without_the_session_token(portal):
    since = _since()
    port = _websocket(portal, f"/isard-hypervisor/5902/{FAKE_JWT}")
    entry = _inner(since, port)
    assert entry["backend"] == "be_isard-websockify"
    assert entry["viewer"] == "novnc"
    assert isinstance(entry["client_rtt_ms"], int)
    assert FAKE_JWT not in json.dumps(entry)
    assert entry["path"] == "/isard-hypervisor/5902/jwt-redacted"


def test_guacamole_websocket_is_logged_as_rdp_browser(portal):
    since = _since()
    port = _websocket(portal, "/websocket-tunnel?token=x")
    entry = _inner(since, port)
    assert entry["backend"] == "be_isard-guacamole"
    assert entry["viewer"] == "rdp-browser"
    assert isinstance(entry["client_rtt_ms"], int)


def test_other_websockets_stay_silent(portal):
    since = _since()
    port = _websocket(portal, "/socket.io/?EIO=4&transport=websocket")
    lines = _lines(since, port, lambda found: any(map(_is_inner, found)), timeout=5)
    assert lines, "the outer connection was not logged at all"
    assert not any(map(_is_inner, lines)), lines


def test_spice_connect_is_typed_on_both_hops(portal):
    since = _since()
    sock = socket.create_connection((PORTAL, portal["http"]), timeout=10)
    sock.sendall(b"CONNECT isard-hypervisor:5901 HTTP/1.1\r\n\r\n")
    try:
        sock.recv(200)
    except OSError:
        pass
    port = sock.getsockname()[1]
    sock.close()
    lines = _lines(since, port, lambda found: len(found) >= 2)
    by_frontend = {e["frontend"]: e for e in lines}
    assert by_frontend["fe_http_nonsecured"]["viewer"] == "spice"
    assert by_frontend["fe_http_nonsecured"]["backend"] == "be_isard-squid"
    assert isinstance(by_frontend["fe_http_nonsecured"]["client_rtt_ms"], int)
    assert by_frontend["fe_tcp_nonsecured"]["viewer"] == "spice"


def test_rdp_gateway_connection_is_typed(portal):
    since = _since()
    sock = _tls(portal, portal["http"])
    port = sock.getsockname()[1]
    sock.close()
    (entry,) = _lines(since, port, bool)
    assert entry["backend"] == "be_isard-rdpgw"
    assert entry["viewer"] == "rdp-gateway"
    assert isinstance(entry["rtt_ms"], int)


def test_plain_requests_carry_the_client_rtt_and_no_viewer(portal):
    since = _since()
    sock = _tls(portal, portal["https"])
    sock.sendall(
        f"GET /api/v4/health HTTP/1.1\r\nHost: {portal['domain']}\r\nConnection: close\r\n\r\n".encode()
    )
    try:
        sock.recv(200)
    except OSError:
        pass
    port = sock.getsockname()[1]
    sock.close()
    entry = _inner(since, port)
    assert entry["viewer"] == ""
    assert isinstance(entry["client_rtt_ms"], int)
