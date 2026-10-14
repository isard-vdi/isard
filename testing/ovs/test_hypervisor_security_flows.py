# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hypervisor bridge as the product builds it: setup.sh plus the worker's
per-desktop flows, traced on a real Open vSwitch."""
from __future__ import annotations

import pytest

from .product import GUESTS_GW, converge, desktop_xml, make_worker, run_hypervisor_setup

MAC1 = "52:54:00:00:00:01"
MAC2 = "52:54:00:00:00:02"
BROADCAST = "ff:ff:ff:ff:ff:ff"


@pytest.fixture
def bridge(switch, monkeypatch):
    run_hypervisor_setup(switch)
    worker = make_worker(switch, monkeypatch)
    worker._flow_add("desktop-1", desktop_xml("vnet1", MAC1))
    worker._flow_add("desktop-2", desktop_xml("vnet2", MAC2))
    converge(switch, ("vpn-geneve", "vnet1", "vnet2"))
    return switch, worker


def _from_desktop(switch, port, flow):
    return switch.ports_reached("ovsbr0", f"in_port={switch.ofport(port)},{flow}")


# Before 4.0 the flood also reaches the bridge's own untagged port, which has no address.
LOCAL = {"ovsbr0"}


@pytest.mark.parametrize(
    "target,expected", [(GUESTS_GW, {"vpn-geneve"}), ("10.2.0.60", set())]
)
def test_a_desktop_broadcast_never_reaches_another_desktop(bridge, target, expected):
    switch, _ = bridge
    reached = _from_desktop(
        switch,
        "vnet1",
        f"arp,dl_src={MAC1},dl_dst={BROADCAST},arp_op=1,"
        f"arp_sha={MAC1},arp_spa=10.2.0.50,arp_tpa={target}",
    )
    assert reached - LOCAL == expected


def test_an_unknown_unicast_is_not_flooded_to_another_desktop(bridge):
    switch, _ = bridge
    reached = _from_desktop(
        switch,
        "vnet1",
        f"ip,dl_src={MAC1},dl_dst={MAC2},nw_src=10.2.0.50,nw_dst=10.2.0.60",
    )
    assert reached - LOCAL == {"vpn-geneve"}


def test_a_spoofed_source_mac_is_dropped(bridge):
    switch, _ = bridge
    assert not _from_desktop(
        switch, "vnet1", f"ip,dl_src={MAC2},dl_dst=02:00:00:00:00:99,nw_src=10.2.0.50"
    )


def test_a_desktop_claiming_an_infrastructure_address_is_dropped(bridge):
    switch, _ = bridge
    assert not _from_desktop(
        switch, "vnet1", f"ip,dl_src={MAC1},dl_dst=02:00:00:00:00:99,nw_src={GUESTS_GW}"
    )


def test_a_desktop_bpdu_is_dropped(bridge):
    switch, _ = bridge
    assert not _from_desktop(switch, "vnet1", f"dl_src={MAC1},dl_dst=01:80:c2:00:00:00")


def test_a_desktop_ipv6_frame_is_dropped(bridge):
    switch, _ = bridge
    assert not _from_desktop(
        switch, "vnet1", f"ipv6,dl_src={MAC1},dl_dst=33:33:00:00:00:01"
    )


def test_the_dhcp_request_goes_to_the_vpn(bridge):
    switch, _ = bridge
    reached = _from_desktop(
        switch,
        "vnet1",
        f"udp,dl_src={MAC1},dl_dst={BROADCAST},nw_src=0.0.0.0,"
        "nw_dst=255.255.255.255,udp_src=68,udp_dst=67",
    )
    assert reached - LOCAL == {"vpn-geneve"}


def test_the_vpn_reply_is_delivered_to_its_own_desktop_only(bridge):
    switch, _ = bridge
    reached = switch.ports_reached(
        "ovsbr0",
        f"in_port={switch.ofport('vpn-geneve')},dl_vlan=4095,dl_src=02:00:00:00:00:01,"
        f"dl_dst={MAC1},ip,nw_src={GUESTS_GW},nw_dst=10.2.0.50",
    )
    assert reached == {"vnet1"}


def test_a_rogue_dhcp_server_on_the_overlay_is_dropped(bridge):
    switch, _ = bridge
    assert not switch.ports_reached(
        "ovsbr0",
        f"in_port={switch.ofport('vpn-geneve')},dl_vlan=4095,dl_src=02:00:00:00:00:66,"
        f"dl_dst={BROADCAST},udp,nw_src=10.2.0.66,nw_dst=255.255.255.255,"
        "udp_src=67,udp_dst=68",
    )
