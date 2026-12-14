# SPDX-License-Identifier: AGPL-3.0-or-later
"""Why the OVS 4.0 flood change does not reach the desktops.

A desktop's ``vnet`` is an ordinary port: it joins the RSTP topology, reaches
Forwarding and therefore stays in the flood. The VPN's ``vlan-wg`` does not,
which is the whole difference. These tests pin that down on the hypervisor side
so a future version that changes it cannot do so quietly.
"""
from __future__ import annotations

GUEST = "52:54:00:2d:f4:84"
BROADCAST = "ff:ff:ff:ff:ff:ff"
METADATA_ID = "0x2a"

# Mirrors the metadata pipeline in docker/hypervisor/src/ovs/ovs-worker.py.
DESKTOP_FLOWS = (
    f"priority=200,actions=set_field:{METADATA_ID}->metadata,resubmit(,1)",
    f"table=1,priority=100,metadata={METADATA_ID},dl_dst={GUEST},actions=output:vnet0",
    "table=1,priority=0,actions=drop",
)


def _hypervisor_bridge(switch, with_desktop_flows=False):
    switch.add_bridge("ovsbr0", rstp=True)
    switch.add_port("ovsbr0", "tunnel0", ofport=1)
    switch.add_port("ovsbr0", "vnet0", ofport=2)
    switch.wait_forwarding("ovsbr0", ("tunnel0", "vnet0"))
    if with_desktop_flows:
        for flow in DESKTOP_FLOWS:
            switch.add_flow("ovsbr0", flow)
    return switch


def test_a_desktop_port_joins_the_rstp_topology_and_forwards(switch):
    _hypervisor_bridge(switch)
    assert switch.rstp_states("ovsbr0").get("vnet0") == "Forwarding"


def test_a_desktop_still_receives_the_flood_on_every_ovs_version(switch):
    """The assertion that says the 4.0 change costs the desktops nothing."""
    _hypervisor_bridge(switch)
    flooded = switch.ports_reached(
        "ovsbr0",
        f"in_port=1,dl_src=52:54:00:aa:bb:cc,dl_dst={BROADCAST},dl_type=0x0800",
    )
    assert "vnet0" in flooded


def test_the_metadata_pipeline_delivers_only_to_its_own_desktop(switch):
    _hypervisor_bridge(switch, with_desktop_flows=True)
    reached = switch.ports_reached(
        "ovsbr0",
        f"in_port=tunnel0,dl_src=52:54:00:aa:bb:cc,dl_dst={GUEST},dl_type=0x0800",
    )
    assert reached == {"vnet0"}


def test_an_unknown_metadata_is_dropped_rather_than_flooded(switch):
    _hypervisor_bridge(switch, with_desktop_flows=True)
    assert not switch.ports_reached(
        "ovsbr0",
        f"in_port=tunnel0,dl_src={GUEST},dl_dst=02:11:22:33:44:55,dl_type=0x0800",
    )
