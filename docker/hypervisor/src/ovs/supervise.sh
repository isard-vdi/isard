#!/bin/bash
# Keep ovsbr0 healthy: vswitchd up, fail_mode secure, pinned geneve ofport, flows.sh set, drop by default.
DIR=$(dirname "$0")
INTERVAL=${OVS_SUPERVISE_INTERVAL:-5}
MAX_BACKOFF=${OVS_SUPERVISE_MAX_BACKOFF:-60}
WORKER_SOCKET=${OVS_WORKER_SOCKET:-/var/run/openvswitch/ovs-worker.sock}
GENEVE_OFPORT=1

if [ "${HYPERVISOR_VPN_TUNNELING_MODE:-wireguard+geneve}" = "geneve" ]; then
    GENEVE_IFACE=vpn-geneve
else
    GENEVE_IFACE=${DOMAIN:-}
fi

event() {
    printf '{"type":"ovs_supervisor","time":"%s","event":"%s","detail":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "${2:-}"
}

vswitchd_alive() { ovs-appctl -t ovs-vswitchd version >/dev/null 2>&1; }

default_flow() {
    ovs-ofctl dump-flows --no-stats ovsbr0 2>/dev/null \
        | sed -n 's/^.*[ ,]priority=0 actions=//p' | head -1
}

# Empty output means healthy; otherwise the first problem found.
problem() {
    vswitchd_alive || { echo vswitchd_down; return; }
    [ "$(ovs-vsctl get-fail-mode ovsbr0 2>/dev/null)" = secure ] || { echo fail_mode_not_secure; return; }
    [ "$(ovs-vsctl get Interface "$GENEVE_IFACE" ofport 2>/dev/null)" = "$GENEVE_OFPORT" ] \
        || { echo geneve_ofport_drift; return; }
    "$DIR/flows.sh" verify >/dev/null 2>&1 || { echo bridge_flows_drift; return; }
    [ "$(default_flow)" = drop ] || { echo default_not_drop; return; }
}

drop_by_default() { ovs-ofctl add-flow ovsbr0 "priority=0,actions=drop" >/dev/null 2>&1; }

resync_desktops() {
    python3 - "$WORKER_SOCKET" "$1" <<'PY'
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(120)
s.connect(sys.argv[1])
s.sendall(json.dumps({"domain": "*", "status": "resync", "bounce": sys.argv[2] == "1"}).encode())
s.shutdown(socket.SHUT_WR)
reply = b""
while chunk := s.recv(65536):
    reply += chunk
result = json.loads(reply or b"{}")
print(json.dumps(result))
sys.exit(0 if result.get("ok") else 1)
PY
}

heal() {
    local cause=$1 relaunched=0 out
    event heal_start "$cause"
    if ! vswitchd_alive; then
        ovs-vswitchd --detach --pidfile >>/tmp/ovs-vswitchd.out 2>&1
        relaunched=1
        for _ in $(seq 1 50); do
            ovs-ofctl show ovsbr0 >/dev/null 2>&1 && break
            sleep 0.2
        done
        for pid in $(pgrep -x ovs-vswitchd); do renice -n -5 -p "$pid" >/dev/null 2>&1; done
    fi
    if [ "$(ovs-vsctl get-fail-mode ovsbr0 2>/dev/null)" != secure ]; then
        event heal_error "fail_mode is not secure, setting it"
        ovs-vsctl set-fail-mode ovsbr0 secure || { event heal_error "cannot set fail_mode secure"; return 1; }
    fi
    drop_by_default
    if ! out=$("$DIR/flows.sh" apply 2>&1); then
        event heal_error "flows.sh: $(echo "$out" | tail -1 | tr -d '"')"
        return 1
    fi
    if [ "$(ovs-vsctl get Interface "$GENEVE_IFACE" ofport 2>/dev/null)" != "$GENEVE_OFPORT" ]; then
        event heal_error "geneve port $GENEVE_IFACE is not on ofport $GENEVE_OFPORT"
        return 1
    fi
    if ! out=$(resync_desktops "$relaunched" 2>&1); then
        event heal_error "desktop resync: $(echo "$out" | tail -1 | tr -d '"')"
        return 1
    fi
    event healed "$cause, relaunched=$relaunched"
}

backoff=$INTERVAL
while true; do
    cause=$(problem)
    if [ -z "$cause" ]; then
        backoff=$INTERVAL
    elif heal "$cause"; then
        backoff=$INTERVAL
    else
        drop_by_default
        backoff=$((backoff * 2 > MAX_BACKOFF ? MAX_BACKOFF : backoff * 2))
        event unhealthy "$cause, retry in ${backoff}s"
    fi
    sleep "$backoff"
done
