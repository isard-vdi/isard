# SPDX-License-Identifier: AGPL-3.0-or-later

"""Loki and VictoriaMetrics are reachable only through the authenticated gate."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PARTS = ROOT / "docker-compose-parts"
GATE = "isard-monitor-gate"
GATE_URL = "http://isard-monitor-gate:8427"
BACKENDS = ("isard-loki", "isard-victoriametrics", "isard-vmalert")
ADDRESS = re.compile(r"^\s*-?\s*(LOKI_ADDRESS|VICTORIAMETRICS_ADDRESS)\s*[:=]", re.M)

# client service: the gate user it must log in as
CLIENTS = {
    "isard-grafana": "READ",
    "isard-stats-go": "READ",
    "isard-grafana-alloy": "WRITE",
    "isard-backupninja": "BACKUP",
}
# The gate's users; CONSULTA is for people through a tunnel, so no client logs in with it
ROLES = ("WRITE", "READ", "BACKUP", "CONSULTA")


def _services(part):
    """Top-level services of a compose part, mapped to the text of their block."""
    text = (PARTS / part).read_text(encoding="utf-8")
    body = re.search(r"^services:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
    if not body:
        return {}
    blocks = re.split(r"^  (?=[\w.-]+:\s*$)", body.group(1), flags=re.M)
    return {
        block.split(":", 1)[0]: block
        for block in blocks
        if block.strip() and block[0] != " "
    }


def _all_services():
    for part in sorted(p.name for p in PARTS.glob("*.yml")):
        for name, block in _services(part).items():
            yield part, name, block


def test_the_parser_sees_the_monitor_services():
    assert {GATE, *BACKENDS, "isard-grafana"} <= set(_services("monitor.yml"))


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_backends_stand_only_on_the_internal_network(backend):
    block = _services("monitor.yml")[backend]

    assert "isard-network" not in block
    assert re.search(r"^\s+isard-monitor:", block, re.M)


def test_the_internal_network_has_no_route_out():
    text = (PARTS / "monitor.yml").read_text(encoding="utf-8")
    network = re.search(r"^networks:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)

    assert network and re.search(r"^  isard-monitor:", network.group(1), re.M)
    assert re.search(r"^\s+internal: true$", network.group(1), re.M)
    assert "DOCKER_NET_MONITOR" in network.group(1)


def test_no_part_publishes_a_backend_port():
    published = [
        (part, name)
        for part, name, block in _all_services()
        if name in BACKENDS and re.search(r"^\s+ports:", block, re.M)
    ]

    assert not published


@pytest.mark.parametrize(
    "part", ["monitor.infrastructure-ports.yml", "monitor.devel.yml"]
)
def test_the_published_monitor_ports_lead_to_the_gate(part):
    services = _services(part)

    for port in re.findall(r'"[^"]*:(\d+):(\d+)"', "".join(services.values())):
        if port[0] in ("3100", "9090"):
            assert port[1] == "8427", part
    assert re.search(r":9090:8427", services.get(GATE, "")), part


def test_the_gate_is_on_both_networks_and_owns_the_published_ports():
    block = _services("monitor.yml")[GATE]

    assert re.search(r"^\s+isard-network:", block, re.M)
    assert re.search(r"^\s+isard-monitor:", block, re.M)
    assert re.search(
        r':3100:8427"', _services("monitor.infrastructure-ports.yml")[GATE]
    )


def test_the_gate_runs_the_haproxy_the_product_pins():
    image = re.search(r"^\s+image:\s*(\S+)", _services("monitor.yml")[GATE], re.M)
    pinned = re.search(
        r"^HAPROXY_RUN_IMAGE=(\S+)$",
        (ROOT / "isardvdi.cfg.example").read_text(encoding="utf-8"),
        re.M,
    )

    assert image and pinned and image.group(1) == pinned.group(1)


def test_the_gate_battery_runs_in_ci_under_the_same_image():
    image = re.search(r"^\s+image:\s*(\S+)", _services("monitor.yml")[GATE], re.M)
    job = re.search(
        r"^unit-test-monitor-gate:\n(.*?)(?=^\S|\Z)",
        (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"),
        re.M | re.S,
    )

    assert image and job
    assert re.search(rf"^\s+name:\s*{re.escape(image.group(1))}$", job.group(1), re.M)
    assert "docker/monitor-gate/tests/run.sh" in job.group(1)


def test_the_gate_gets_every_credential():
    block = _services("monitor.yml")[GATE]

    for role in ROLES:
        assert re.search(rf"^\s+MONITOR_{role}_USER:", block, re.M), role
        assert re.search(
            rf"^\s+MONITOR_{role}_PASSWORD:\s*\"\$\{{MONITOR_{role}_PASSWORD",
            block,
            re.M,
        ), role


def test_the_consulta_user_defaults_to_isard_consulta():
    block = _services("monitor.yml")[GATE]

    assert re.search(
        r'^\s+MONITOR_CONSULTA_USER:\s*"?\$\{MONITOR_CONSULTA_USER:-isard-consulta\}"?\s*$',
        block,
        re.M,
    )


def test_only_the_gate_gets_the_consulta_password():
    given = sorted(
        (part, name)
        for part, name, block in _all_services()
        if "MONITOR_CONSULTA_PASSWORD" in block
    )

    assert given == [("monitor.yml", GATE)]


def test_every_client_given_an_address_is_given_a_credential():
    clients = {name for _, name, block in _all_services() if ADDRESS.search(block)}

    assert clients == set(CLIENTS)


@pytest.mark.parametrize("client,role", sorted(CLIENTS.items()))
def test_each_client_logs_in_with_its_own_user(client, role):
    blocks = "".join(block for _, name, block in _all_services() if name == client)

    assert re.search(rf"MONITOR_{role}_USER\s*[:=]", blocks), client
    assert re.search(rf"MONITOR_{role}_PASSWORD\s*[:=]", blocks), client
    for other in set(ROLES) - {role}:
        assert f"MONITOR_{other}_PASSWORD" not in blocks, client


def test_the_default_addresses_lead_to_the_gate():
    defaults = []
    for _, name, block in _all_services():
        if name in CLIENTS:
            defaults += re.findall(
                r"(?:LOKI|VICTORIAMETRICS)_ADDRESS[^\n]*?(http://[\w.-]+:\d+)", block
            )

    assert defaults and set(defaults) == {GATE_URL}


def test_no_service_takes_the_whole_cfg_with_the_secrets():
    whole = [
        part
        for part in sorted(p.name for p in PARTS.glob("*.yml"))
        if re.search(
            r"^\s+env_file:\n\s+-\s*\.env\s*$",
            (PARTS / part).read_text(encoding="utf-8"),
            re.M,
        )
    ]

    assert not whole


def test_the_filtered_env_file_is_where_compose_looks_for_it():
    link = PARTS / ".env.services"

    assert link.is_symlink() and str(link.readlink()) == "../.env.services"
