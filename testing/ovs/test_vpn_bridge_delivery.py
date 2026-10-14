# SPDX-License-Identifier: AGPL-3.0-or-later
"""What must reach the VPN's internal ``vlan-wg`` port, whatever Open vSwitch does.

``vlan-wg`` is where dnsmasq listens and where the guests' gateway address lives.
It is an ``internal`` port, so it never joins the RSTP topology -- and from OVS
4.0 a port that does not participate is left out of the ``NORMAL`` flood. Every
assertion here is about delivery, not about the text of a command, so it holds
across that change instead of describing one side of it.
"""
from __future__ import annotations

import pytest

GUEST = "52:54:00:2d:f4:84"
GUEST_IP = "10.2.217.50"
GATEWAY_IP = "10.2.0.1"
GATEWAY_MAC = "76:f6:cb:ac:dc:99"
BROADCAST = "ff:ff:ff:ff:ff:ff"
TRUNKS = ("tunnel0", "bastion", "samba")

# Mirrors docker/vpn/src/wgtools.py and docker/vpn/dnsmasq-hook/update-client-ips.sh.
GUEST_FLOWS = (
    f"priority=452,arp,in_port=4,dl_vlan=4095,dl_src={GUEST},arp_op=1,"
    f"arp_tpa={GATEWAY_IP},actions=strip_vlan,output:vlan-wg",
    f"priority=451,arp,in_port=4,dl_vlan=4095,dl_src={GUEST},actions=NORMAL",
    f"priority=451,udp,in_port=4,dl_vlan=4095,dl_src={GUEST},"
    "tp_src=68,tp_dst=67,actions=strip_vlan,output:vlan-wg",
    f"priority=450,ip,in_port=4,dl_vlan=4095,dl_src={GUEST},actions=resubmit(,2)",
    f"table=2,priority=110,ip,dl_src={GUEST},nw_src={GUEST_IP},"
    f"dl_dst={GATEWAY_MAC},actions=strip_vlan,output:vlan-wg",
    f"table=2,priority=100,ip,dl_src={GUEST},nw_src={GUEST_IP},actions=NORMAL",
    "table=2,priority=0,actions=drop",
)


def _vpn_bridge(switch, with_guest_flows=True):
    switch.add_bridge("ovsbr0", rstp=True)
    switch.add_port("ovsbr0", "vlan-wg", kind="internal", tag=4095, ofport=1)
    switch.add_port("ovsbr0", "bastion", ofport=2)
    switch.add_port("ovsbr0", "samba", ofport=3)
    switch.add_port("ovsbr0", "tunnel0", ofport=4)
    switch.wait_forwarding("ovsbr0", TRUNKS)
    if with_guest_flows:
        for flow in GUEST_FLOWS:
            switch.add_flow("ovsbr0", flow)
    return switch


def test_the_internal_port_never_joins_the_rstp_topology(switch):
    _vpn_bridge(switch, with_guest_flows=False)
    assert "vlan-wg" not in switch.rstp_states("ovsbr0")


def _flood_to_internal(switch, internal_port_first):
    """Build the bridge in one of the two orders and see if the flood reaches it."""
    switch.add_bridge("ovsbr0")
    if internal_port_first:
        switch.add_port("ovsbr0", "vlan-wg", kind="internal", tag=4095, ofport=1)
        switch.enable_rstp("ovsbr0")
    else:
        switch.enable_rstp("ovsbr0")
        switch.add_port("ovsbr0", "vlan-wg", kind="internal", tag=4095, ofport=1)
    switch.add_port("ovsbr0", "bastion", ofport=2)
    switch.add_port("ovsbr0", "tunnel0", ofport=4)
    switch.wait_forwarding("ovsbr0", ("bastion", "tunnel0"))
    return switch.ports_reached(
        "ovsbr0",
        f"in_port=4,dl_vlan=4095,dl_src={GUEST},dl_dst={BROADCAST},dl_type=0x0800",
    )


def test_before_ovs4_the_flood_reached_an_internal_port_added_before_rstp(switch, ovs):
    """Why production works today: ovs_setup.sh creates vlan-wg before enabling RSTP."""
    reached = _flood_to_internal(switch, internal_port_first=True)
    assert ("vlan-wg" in reached) is (ovs < (4, 0, 0))


def test_the_flood_never_reaches_an_internal_port_added_after_rstp(switch):
    """Upstream 7b00b31dd1 (branch-4.0, after 4.0.0) makes internal ports floodable
    again; when a release carries it these two flood tests flip, and the explicit
    deliveries stay correct either way."""
    assert "vlan-wg" not in _flood_to_internal(switch, internal_port_first=False)


@pytest.mark.parametrize(
    "what,flow",
    [
        (
            "the DHCP request",
            f"udp,in_port=4,dl_vlan=4095,dl_src={GUEST},dl_dst={BROADCAST},"
            "udp_src=68,udp_dst=67",
        ),
        (
            "the ARP asking for the gateway",
            f"arp,in_port=4,dl_vlan=4095,dl_src={GUEST},dl_dst={BROADCAST},"
            f"arp_op=1,arp_spa=0.0.0.0,arp_tpa={GATEWAY_IP}",
        ),
        (
            "traffic to and through the gateway",
            f"in_port=4,dl_vlan=4095,dl_src={GUEST},dl_dst={GATEWAY_MAC},"
            f"dl_type=0x0800,nw_src={GUEST_IP},nw_dst=8.8.8.8",
        ),
    ],
)
def test_the_guest_reaches_the_gateway(switch, what, flow):
    _vpn_bridge(switch)
    assert "vlan-wg" in switch.ports_reached("ovsbr0", flow), what


def test_a_spoofed_source_address_is_still_dropped(switch):
    _vpn_bridge(switch)
    assert not switch.ports_reached(
        "ovsbr0",
        f"in_port=4,dl_vlan=4095,dl_src={GUEST},dl_dst={GATEWAY_MAC},"
        "dl_type=0x0800,nw_src=10.2.99.99,nw_dst=8.8.8.8",
    )


def test_the_trunk_ports_still_flood_to_each_other(switch):
    _vpn_bridge(switch, with_guest_flows=False)
    from_bastion = switch.ports_reached(
        "ovsbr0",
        f"in_port=2,dl_src=52:54:00:aa:bb:dd,dl_dst={BROADCAST},dl_type=0x0800",
    )
    assert {"samba", "tunnel0"} <= from_bastion
