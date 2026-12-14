#!/bin/bash
# Bridge security flows under their own cookie: "apply" swaps the set in one bundle, "verify" fails unless it matches.
set -euo pipefail

. "$(dirname "$0")/nets.sh"

COOKIE=0x15a4d05e
SPEC_DIR=${OVS_FLOWS_DIR:-/var/run/openvswitch}

if [ "${HYPERVISOR_VPN_TUNNELING_MODE:-wireguard+geneve}" = "geneve" ]; then
    GENEVE_IFACE=vpn-geneve
else
    GENEVE_IFACE=${DOMAIN:-}
fi
GENEVE_PORT=$(ovs-vsctl get Interface "$GENEVE_IFACE" ofport 2>/dev/null || true)

# An empty value would still be a valid match that matches too much: refuse before touching anything.
for var in GENEVE_PORT GUESTS_GW GUESTS_BASTION GUESTS_SAMBA GUESTS_GUAC GUESTS_INFRA_CIDR \
    DOCKER_NET WG_USERS_NET WG_HYPERS_NET; do
    if [ -z "${!var:-}" ]; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') [SECURITY][ERROR] flows.sh: $var is empty, bridge flows left as they are" >&2
        exit 2
    fi
done
if ! [ "$GENEVE_PORT" -gt 0 ] 2>/dev/null; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') [SECURITY][ERROR] flows.sh: geneve port $GENEVE_IFACE has ofport '$GENEVE_PORT', bridge flows left as they are" >&2
    exit 2
fi
TRUNK_PORT=""
if [ -n "${HYPERVISOR_HOST_TRUNK_INTERFACE:-}" ]; then
    TRUNK_PORT=$(ovs-vsctl get Interface "$HYPERVISOR_HOST_TRUNK_INTERFACE" ofport 2>/dev/null || true)
    if ! [ "$TRUNK_PORT" -gt 0 ] 2>/dev/null; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') [SECURITY][ERROR] flows.sh: trunk $HYPERVISOR_HOST_TRUNK_INTERFACE has ofport '$TRUNK_PORT', it stays dropped" >&2
        TRUNK_PORT=""
    fi
fi

spec() {
    local c="cookie=$COOKIE"
    # ARP broadcasts of the infrastructure services, only from the geneve side. OpenFlow 1.4 only
    # pops a tag the match guarantees, so tagged and untagged frames get one flow each.
    local spa
    for spa in "$GUESTS_GW" "$GUESTS_BASTION" "$GUESTS_SAMBA" "$GUESTS_GUAC"; do
        echo "$c,priority=212,arp,in_port=$GENEVE_PORT,vlan_tci=0x1000/0x1000,dl_dst=ff:ff:ff:ff:ff:ff,arp_spa=$spa,actions=pop_vlan,output:all"
        echo "$c,priority=212,arp,in_port=$GENEVE_PORT,vlan_tci=0x0000/0x1000,dl_dst=ff:ff:ff:ff:ff:ff,arp_spa=$spa,actions=output:all"
    done
    # The infrastructure ports switch normally. Every other port is a desktop's, and without its
    # own flows from the ovs worker it hits the priority 0 drop.
    echo "$c,priority=1,in_port=$GENEVE_PORT,actions=NORMAL"
    echo "$c,priority=1,in_port=LOCAL,actions=NORMAL"
    if [ -n "$TRUNK_PORT" ]; then
        echo "$c,priority=1,in_port=$TRUNK_PORT,actions=NORMAL"
    fi
    # VLAN 4095 from the VPN, above the spoofing blocks
    echo "$c,priority=211,in_port=$GENEVE_PORT,dl_vlan=4095,actions=NORMAL"
    # Spoofed infrastructure, WireGuard and multicast sources
    echo "$c,priority=210,arp,dl_vlan=4095,arp_spa=$GUESTS_INFRA_CIDR,actions=drop"
    echo "$c,priority=210,arp,dl_vlan=4095,arp_spa=$WG_USERS_NET,actions=drop"
    echo "$c,priority=210,arp,dl_vlan=4095,arp_spa=$WG_HYPERS_NET,actions=drop"
    echo "$c,priority=210,dl_vlan=4095,dl_src=01:00:00:00:00:00/01:00:00:00:00:00,actions=drop"
    echo "$c,priority=210,ip,dl_vlan=4095,nw_src=$GUESTS_INFRA_CIDR,actions=drop"
    echo "$c,priority=210,ip,dl_vlan=4095,nw_src=$WG_USERS_NET,actions=drop"
    echo "$c,priority=210,ip,dl_vlan=4095,nw_src=$WG_HYPERS_NET,actions=drop"
    # The docker network and the hypervisor itself
    echo "$c,priority=215,ip,dl_vlan=4095,nw_dst=$DOCKER_NET.0/24,actions=drop"
    echo "$c,priority=215,arp,dl_vlan=4095,arp_tpa=$DOCKER_NET.0/24,actions=drop"
    # DHCP server replies only from the gateway, through the tunnel
    echo "$c,priority=220,udp,in_port=$GENEVE_PORT,dl_vlan=4095,tp_src=67,nw_src=$GUESTS_GW,actions=NORMAL"
    echo "$c,priority=219,udp,dl_vlan=4095,tp_src=67,actions=drop"
    # IPv6 and router advertisements, DNS replies from guests, multicast destinations
    echo "$c,priority=210,dl_vlan=4095,dl_type=0x86dd,actions=drop"
    echo "$c,priority=210,udp,dl_vlan=4095,tp_src=53,actions=drop"
    echo "$c,priority=210,tcp,dl_vlan=4095,tp_src=53,actions=drop"
    echo "$c,priority=210,dl_vlan=4095,dl_dst=01:00:00:00:00:00/01:00:00:00:00:00,actions=drop"
}

mkdir -p "$SPEC_DIR"
EXPECTED="$SPEC_DIR/bridge-flows.expected"
spec > "$EXPECTED"

case "${1:-apply}" in
    apply)
        BUNDLE="$SPEC_DIR/bridge-flows.bundle"
        { echo "delete cookie=$COOKIE/-1"; sed 's/^/add /' "$EXPECTED"; } > "$BUNDLE"
        ovs-ofctl -O OpenFlow14 --bundle add-flows ovsbr0 "$BUNDLE"
        echo "$(date '+%Y-%m-%d %H:%M:%S') [SECURITY] $(wc -l < "$EXPECTED") bridge security flows applied (geneve ofport $GENEVE_PORT)"
        exec "$0" verify
        ;;
    verify)
        ACTUAL="$SPEC_DIR/bridge-flows.actual"
        ovs-ofctl -O OpenFlow14 dump-flows --no-stats ovsbr0 "cookie=$COOKIE/-1" > "$ACTUAL"
        DIFF=$(ovs-ofctl diff-flows "$EXPECTED" "$ACTUAL" || true)
        if [ -n "$DIFF" ]; then
            echo "$(date '+%Y-%m-%d %H:%M:%S') [SECURITY][ERROR] bridge security flows differ from the expected set:" >&2
            echo "$DIFF" >&2
            exit 3
        fi
        ;;
    *)
        echo "usage: $0 [apply|verify]" >&2
        exit 64
        ;;
esac
