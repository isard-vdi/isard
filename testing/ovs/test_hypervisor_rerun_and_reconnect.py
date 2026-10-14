# SPDX-License-Identifier: AGPL-3.0-or-later
"""setup.sh run again and a libvirt reconnect, on a real Open vSwitch."""
from __future__ import annotations

import pytest

from .product import converge, desktop_xml, drain, make_worker, run_hypervisor_setup

MAC1 = "52:54:00:00:00:01"


def _vpn_to_desktop(switch):
    return switch.ports_reached(
        "ovsbr0",
        f"in_port={switch.ofport('vpn-geneve')},dl_vlan=4095,dl_src=02:00:00:00:00:01,"
        f"dl_dst={MAC1},ip,nw_src=10.2.0.1,nw_dst=10.2.0.50",
    )


@pytest.fixture
def desktop(switch, monkeypatch):
    run_hypervisor_setup(switch)
    worker = make_worker(switch, monkeypatch)
    worker._flow_add("desktop-1", desktop_xml("vnet1", MAC1))
    converge(switch, ("vpn-geneve", "vnet1"))
    assert _vpn_to_desktop(switch) == {"vnet1"}
    return switch, worker


def test_setup_runs_a_second_time_without_errors(switch):
    run_hypervisor_setup(switch)
    second = run_hypervisor_setup(switch)
    assert "already exists" not in second.stderr, second.stderr


@pytest.mark.parametrize("reconnects", [1, 2])
def test_a_reconnect_keeps_the_flows_and_the_port(desktop, reconnects):
    switch, worker = desktop
    flows = switch.dump_flows("ovsbr0")
    ofport = switch.ofport("vnet1")

    for _ in range(reconnects):
        worker._handle_event(
            {
                "domain": "desktop-1",
                "status": "reconnect",
                "xml": desktop_xml("vnet1", MAC1),
            }
        )
        drain(worker)

    assert switch.ofport("vnet1") == ofport
    assert switch.dump_flows("ovsbr0") == flows
    assert _vpn_to_desktop(switch) == {"vnet1"}


def test_the_geneve_port_keeps_its_number_across_a_vswitchd_restart(desktop):
    switch, worker = desktop
    assert switch.ofport("vpn-geneve") == 1

    switch.kill_vswitchd()
    switch.start_vswitchd()
    run_hypervisor_setup(switch)
    worker._handle_event(
        {
            "domain": "desktop-1",
            "status": "reconnect",
            "xml": desktop_xml("vnet1", MAC1),
        }
    )
    drain(worker)
    converge(switch, ("vpn-geneve", "vnet1"))

    assert switch.ofport("vpn-geneve") == 1
    assert worker.geneve_port == "1"
    assert _vpn_to_desktop(switch) == {"vnet1"}
