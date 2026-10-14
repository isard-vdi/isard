# SPDX-License-Identifier: AGPL-3.0-or-later
"""The product's own OVS scripts and worker, run against a DummySwitch."""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HYPERVISOR_SETUP = REPO / "docker" / "hypervisor" / "src" / "ovs" / "setup.sh"
VPN_ADDRESS = "10.9.9.9"
GUESTS_GW = "10.2.0.1"

HYPERVISOR_ENV = {
    "API_DOMAIN": "api.example",
    "DOMAIN": "hyper-1",
    "DOCKER_NET": "172.31.255",
    "WG_GUESTS_NETS": "10.2.0.0/16",
    "WG_HYPERS_NET": "10.1.0.0/24",
    "WG_USERS_NET": "10.0.0.0/16",
    "HYPERVISOR_VPN_TUNNELING_MODE": "geneve",
    "VPN_DOMAIN": VPN_ADDRESS,
}


def run_hypervisor_setup(switch, **overrides):
    env = {"OVS_FLOWS_DIR": str(switch.rundir), **HYPERVISOR_ENV, **overrides}
    result = switch.run_script(HYPERVISOR_SETUP, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    # setup.sh enables RSTP; a shorter forward delay only makes convergence quicker.
    switch._vsctl("set", "bridge", "ovsbr0", "other_config:rstp-forward-delay=4")
    return result


def converge(switch, ports):
    """Until RSTP forwards on them, a trace drops everything and a negative check proves nothing."""
    # setup.sh enables BFD on the tunnel and no VPN answers here: stand in for a live peer.
    subprocess.run(
        ["ovs-appctl", "bfd/set-forwarding", "vpn-geneve", "true"],
        env=switch.env,
        capture_output=True,
        check=False,
    )
    switch.wait_forwarding("ovsbr0", ports, timeout=60)


def load_worker_module():
    src = str(REPO / "docker" / "hypervisor" / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    return importlib.import_module("isardvdi_hypervisor.ovs_worker")


def make_worker(switch, monkeypatch):
    """A real OvsWorker whose ovs-vsctl/ovs-ofctl calls land on the dummy switch."""
    ovs_worker = load_worker_module()
    for key, value in switch.env.items():
        monkeypatch.setenv(key, value)
    for key, value in HYPERVISOR_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ovs_worker, "LOG_FILE", switch.rundir / "worker.log")
    monkeypatch.setattr(ovs_worker, "SOCKET_PATH", str(switch.rundir / "worker.sock"))
    worker = ovs_worker.OvsWorker()
    return worker


def desktop_xml(port, mac, vlan="4095"):
    return f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="interface" interface_id="wireguard" vlan_id="{vlan}"/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet">
      <mac address="{mac}"/>
      <target dev="{port}"/>
    </interface>
  </devices>
</domain>"""


def drain(worker):
    """Run the queued tasks in this thread, in the order the processor would."""
    while not worker.process_queue.empty():
        _, _, task = worker.process_queue.get()
        task()
