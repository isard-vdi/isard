# SPDX-License-Identifier: AGPL-3.0-or-later

"""grafana-alloy turns the portal viewer log lines into metrics labelled only by viewer and route."""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

pytestmark = pytest.mark.real

PORTAL = "isard-portal"
ALLOY_METRICS = os.environ.get(
    "E2E_ALLOY_METRICS", "http://isard-grafana-alloy:12345/metrics"
)
VICTORIAMETRICS = os.environ.get(
    "E2E_VICTORIAMETRICS_QUERY",
    "http://isard-victoriametrics:8428/api/v1/query?query=",
)
SERIES = re.compile(
    r"^(?P<name>loki_process_custom_viewer_\w+)\{(?P<labels>[^}]*)\} (?P<value>\S+)$"
)
ALLOWED_LABELS = {
    "viewer",
    "frontend",
    "backend",
    "component_id",
    "component_path",
    "le",
}


def _metrics() -> list[tuple[str, dict, float]]:
    try:
        body = urllib.request.urlopen(ALLOY_METRICS, timeout=10).read().decode()
    except OSError as e:
        pytest.skip(f"grafana-alloy is not reachable here: {e}")
    out = []
    for line in body.splitlines():
        m = SERIES.match(line)
        if m:
            labels = dict(re.findall(r'(\w+)="([^"]*)"', m["labels"]))
            out.append((m["name"], labels, float(m["value"])))
    return out


def _novnc_connections() -> float:
    return sum(
        v
        for name, labels, v in _metrics()
        if name == "loki_process_custom_viewer_connections_total"
        and labels.get("viewer") == "novnc"
    )


def _open_novnc_websocket() -> None:
    domain = subprocess.run(
        ["docker", "exec", PORTAL, "printenv", "DOMAIN"],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    sock = ctx.wrap_socket(
        socket.create_connection((PORTAL, 443), timeout=10),
        server_hostname=domain or "localhost",
    )
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(
        (
            "GET /isard-hypervisor/5902/eyJhbGciOiJIUzI1NiJ9.e30.c2ln HTTP/1.1\r\n"
            f"Host: {domain}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
            f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n"
        ).encode()
    )
    try:
        sock.recv(200)
    except OSError:
        pass
    sock.close()


@pytest.fixture(scope="module")
def counted():
    if not os.path.exists("/var/run/docker.sock"):
        pytest.skip("needs the docker socket to read the portal domain")
    before = _novnc_connections()
    _open_novnc_websocket()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if _novnc_connections() > before:
            return _metrics()
        time.sleep(2)
    pytest.fail(
        "viewer_connections_total{viewer=novnc} did not grow after a noVNC connection"
    )


def test_a_novnc_connection_is_counted_and_its_rtt_observed(counted):
    names = {name for name, _, _ in counted}
    assert "loki_process_custom_viewer_client_rtt_seconds_bucket" in names
    buckets = sorted(
        float(labels["le"])
        for name, labels, _ in counted
        if name.endswith("_bucket") and labels.get("viewer") == "novnc"
    )
    assert buckets[:9] == [0.02, 0.03, 0.04, 0.06, 0.08, 0.12, 0.2, 0.4, 1.0]


def test_viewer_metrics_carry_no_address_nor_container_label(counted):
    extra = {
        key for _, labels, _ in counted for key in labels if key not in ALLOWED_LABELS
    }
    assert not extra, extra


def test_the_stored_series_keep_the_names_the_central_contract_selects(counted):
    # only samples stored from now on: an instant query also returns the last 5 minutes
    query = urllib.parse.quote(
        'timestamp(loki_process_custom_viewer_connections_total{viewer="novnc"})'
        f" > {time.time():.0f}"
    )
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            body = urllib.request.urlopen(f"{VICTORIAMETRICS}{query}", timeout=10)
        except urllib.error.HTTPError:
            raise
        except OSError as e:
            pytest.skip(f"victoriametrics is not reachable here: {e}")
        stored = json.load(body)["data"]["result"]
        if stored:
            assert not {"component_id", "component_path"} & stored[0]["metric"].keys()
            return
        time.sleep(5)
    pytest.fail("no viewer series reached victoriametrics under the contract name")
