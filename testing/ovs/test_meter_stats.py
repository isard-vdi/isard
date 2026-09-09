# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker's meter-stats decoder fed with what Open vSwitch really prints."""
from __future__ import annotations

from .product import load_worker_module

OFPORT = 1
METER_BROADCAST = 100 + OFPORT * 10 + 2
FRAME = (
    "in_port(1),eth(src=52:54:00:00:00:01,dst=ff:ff:ff:ff:ff:ff),eth_type(0x0800),"
    "ipv4(src=10.2.0.50,dst=10.2.255.255,proto=17,tos=0,ttl=64,frag=no),"
    "udp(src=1000,dst=2000)"
)


def test_a_rate_limited_broadcast_is_decoded_from_real_meter_stats(switch):
    switch.add_bridge("ovsbr0")
    switch.add_port("ovsbr0", "vnet1", ofport=OFPORT)
    switch.add_port("ovsbr0", "vnet2", ofport=2)
    ofctl = ["ovs-ofctl", "-O", "OpenFlow13"]
    switch._appctl_tool(
        [
            *ofctl,
            "add-meter",
            "ovsbr0",
            f"meter={METER_BROADCAST},pktps,burst,bands=type=drop,rate=1,burst_size=1",
        ]
    )
    switch._appctl_tool(
        [
            *ofctl,
            "add-flow",
            "ovsbr0",
            f"priority=200,in_port={OFPORT},dl_dst=ff:ff:ff:ff:ff:ff,"
            f"actions=meter:{METER_BROADCAST},NORMAL",
        ]
    )
    for _ in range(50):
        switch._appctl("netdev-dummy/receive", "vnet1", FRAME)

    output = switch._appctl_tool([*ofctl, "meter-stats", "ovsbr0"])
    worker = object.__new__(load_worker_module().OvsWorker)
    decoded = worker._parse_meter_stats(
        output, {OFPORT: {"domain": "d", "port": "vnet1"}}
    )

    assert decoded, f"nothing decoded from:\n{output}"
    broadcast = decoded[0]["meters"]["broadcast"]
    assert broadcast["in"] == 50, output
    assert 0 < broadcast["dropped"] < 50, output
