# SPDX-License-Identifier: AGPL-3.0-or-later
"""ovs-vswitchd killed under running desktops, on a real Open vSwitch.

What production saw: the daemon dies, ovsdb-server and the database survive, and
nothing brings the bridge back. Whatever happens while it is healed, desktops on
vlan 4095 must never reach each other and the bridge must never fall back to a
switch-everything default before its security flows are back.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time

import pytest

from .product import (
    HYPERVISOR_ENV,
    HYPERVISOR_SETUP,
    converge,
    desktop_xml,
    drain,
    make_worker,
    run_hypervisor_setup,
)

OVS_DIR = HYPERVISOR_SETUP.parent
MAC1 = "52:54:00:00:00:01"
MAC2 = "52:54:00:00:00:02"
DESKTOPS = (("desktop-1", "vnet1", MAC1), ("desktop-2", "vnet2", MAC2))
PORTS = ("vpn-geneve", "vnet1", "vnet2")
DEFAULT = re.compile(r"(?:^|[ ,])priority=0 actions=(\S+)")
REAL_SLEEP = '#!/bin/sh\nexec /bin/sleep "$@"\n'


@pytest.fixture
def running(switch, monkeypatch):
    run_hypervisor_setup(switch, OVS_FLOWS_DIR=str(switch.rundir))
    worker = make_worker(switch, monkeypatch)
    for name, port, mac in DESKTOPS:
        worker._handle_event(
            {"domain": name, "status": "started", "xml": desktop_xml(port, mac)}
        )
    drain(worker)
    worker.last_stats_time = time.time()
    worker._start_processor_thread()
    threading.Thread(target=worker._run_socket_server, daemon=True).start()
    converge(switch, PORTS)
    return switch, worker, switch.dump_flows("ovsbr0")


def _default(flows):
    """Actions of the table 0 catch-all flows."""
    return [m.group(1) for f in flows if (m := DEFAULT.search(f))]


def _leaks(switch):
    """vnet2 reached by a broadcast or an unknown unicast from desktop-1."""
    port = switch.ofport("vnet1")
    reached = set()
    for flow in (
        f"arp,dl_src={MAC1},dl_dst=ff:ff:ff:ff:ff:ff,arp_op=1,arp_sha={MAC1},"
        "arp_spa=10.2.0.50,arp_tpa=10.2.0.60",
        f"ip,dl_src={MAC1},dl_dst={MAC2},nw_src=10.2.0.50,nw_dst=10.2.0.60",
    ):
        reached |= switch.ports_reached("ovsbr0", f"in_port={port},{flow}")
    return reached & {"vnet2"}


def _supervise(switch, ovs_dir=OVS_DIR, **env):
    bindir = switch.tool_dir(extra_stubs={"sleep": REAL_SLEEP})
    return subprocess.Popen(
        ["bash", str(ovs_dir / "supervise.sh")],
        env={
            **switch.env,
            **HYPERVISOR_ENV,
            "PATH": f"{bindir}:{switch.env['PATH']}",
            "OVS_FLOWS_DIR": str(switch.rundir),
            "OVS_SUPERVISE_INTERVAL": "1",
            "OVS_SUPERVISE_MAX_BACKOFF": "2",
            "OVS_WORKER_SOCKET": str(switch.rundir / "worker.sock"),
            **env,
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _watch(switch, seconds, until=None):
    """Sample the bridge while it heals: frames that crossed, and any open default before healed."""
    leaks, opened_early, start = [], [], time.monotonic()
    while time.monotonic() - start < seconds:
        if switch.vswitchd_alive():
            leaks += list(_leaks(switch))
            flows = switch.dump_flows("ovsbr0")
            if until is not None and flows == until:
                return leaks, opened_early, time.monotonic() - start
            if "NORMAL" in _default(flows) and flows != until:
                opened_early.append(len(flows))
        time.sleep(0.2)
    return leaks, opened_early, None


def test_a_restarted_vswitchd_stays_closed_until_healed(running):
    switch, _, _ = running
    switch.kill_vswitchd()
    switch.start_vswitchd()
    converge(switch, PORTS)
    assert _default(switch.dump_flows("ovsbr0")) == []
    assert _leaks(switch) == set()


def test_the_supervisor_brings_the_bridge_back_in_under_30_seconds(running):
    switch, _, flows = running
    supervisor = _supervise(switch)
    try:
        time.sleep(2)
        switch.kill_vswitchd()
        leaks, opened_early, healed = _watch(switch, 30, until=flows)
    finally:
        supervisor.kill()
    output = supervisor.communicate()[0]

    assert healed is not None, f"not healed in 30 s:\n{output}"
    assert leaks == [] and opened_early == [], output
    assert (
        output.count('"event":"heal_start"') == 1
    ), f"a healthy bridge was healed again:\n{output}"
    converge(switch, PORTS)
    assert _leaks(switch) == set()
    dhcp = switch.ports_reached(
        "ovsbr0",
        f"in_port={switch.ofport('vnet1')},udp,dl_src={MAC1},dl_dst=ff:ff:ff:ff:ff:ff,"
        "nw_src=0.0.0.0,nw_dst=255.255.255.255,udp_src=68,udp_dst=67",
    )
    assert dhcp - {"ovsbr0"} == {"vpn-geneve"}


def test_a_failing_flows_sh_keeps_the_bridge_closed_and_retries(running, tmp_path):
    switch, _, flows = running
    ovs_dir = tmp_path / "ovs"
    shutil.copytree(OVS_DIR, ovs_dir)
    real = (ovs_dir / "flows.sh").read_text()
    (ovs_dir / "flows.sh").write_text(
        "#!/bin/bash\n"
        '[ "${1:-apply}" = verify ] && exit 3\n'
        'ovs-ofctl add-flow ovsbr0 "cookie=0x15a4d05e,priority=212,arp,actions=drop"\n'
        "exit 1\n"
    )
    supervisor = _supervise(switch, ovs_dir)
    try:
        time.sleep(2)
        switch.kill_vswitchd()
        leaks, _, _ = _watch(switch, 8)
        broken_default = _default(switch.dump_flows("ovsbr0"))
        converge(switch, PORTS)
        broken_leaks = _leaks(switch)
        (ovs_dir / "flows.sh").write_text(real)
        _, _, healed = _watch(switch, 30, until=flows)
    finally:
        supervisor.kill()
    output = supervisor.communicate()[0]

    assert leaks == [] and broken_leaks == set(), output
    assert broken_default == ["drop"], output
    assert '"event":"unhealthy"' in output and '"event":"heal_error"' in output
    assert healed is not None, f"not healed once flows.sh worked again:\n{output}"


def test_a_flows_sh_that_fails_mid_apply_leaves_the_table_as_it_was(running):
    """The switch refuses the last flow of the bundle (a meter that does not exist)."""
    switch, _, flows = running
    poisoned = (
        "#!/bin/sh\n"
        "for last; do :; done\n"
        'case "$*" in *--bundle*) echo "add priority=5,in_port=1,actions=meter:4242" >> "$last" ;; esac\n'
        f'exec {shutil.which("ovs-ofctl")} "$@"\n'
    )
    result = switch.run_script(
        OVS_DIR / "flows.sh",
        env={**HYPERVISOR_ENV, "OVS_FLOWS_DIR": str(switch.rundir)},
        extra_stubs={"ovs-ofctl": poisoned},
    )
    assert result.returncode != 0
    assert switch.dump_flows("ovsbr0") == flows
    assert _leaks(switch) == set()


def test_a_desktop_port_without_its_flows_is_dropped(running):
    switch, _, _ = running
    switch.add_port("ovsbr0", "vnet9", tag=4095)
    converge(switch, PORTS + ("vnet9",))
    assert not switch.ports_reached(
        "ovsbr0",
        f"in_port={switch.ofport('vnet9')},dl_src=52:54:00:00:00:09,dl_dst=ff:ff:ff:ff:ff:ff,"
        "dl_type=0x0800",
    )


def test_a_spoofed_frame_is_dropped_all_through_reconnects(running):
    switch, worker, _ = running
    port = switch.ofport("vnet1")
    stop, seen = threading.Event(), []

    def trace():
        while not stop.is_set():
            seen.append(
                switch.ports_reached(
                    "ovsbr0",
                    f"in_port={port},ip,dl_src={MAC2},dl_dst=02:00:00:00:00:99,"
                    "nw_src=10.2.0.50,nw_dst=10.2.0.60",
                )
            )

    tracer = threading.Thread(target=trace)
    tracer.start()
    for _ in range(10):
        worker._handle_event(
            {
                "domain": "desktop-1",
                "status": "reconnect",
                "xml": desktop_xml("vnet1", MAC1),
            }
        )
        time.sleep(0.3)
    stop.set()
    tracer.join()
    assert len(seen) > 10 and not any(seen), [r for r in seen if r]


def test_flows_sh_runs_twice_to_the_same_table(running):
    switch, _, flows = running
    result = switch.run_script(
        OVS_DIR / "flows.sh",
        env={**HYPERVISOR_ENV, "OVS_FLOWS_DIR": str(switch.rundir)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert switch.dump_flows("ovsbr0") == flows
