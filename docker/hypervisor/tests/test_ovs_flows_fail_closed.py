# SPDX-License-Identifier: AGPL-3.0-or-later
"""flows.sh applies the bridge security flows in one bundle or not at all."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "src" / "ovs" / "flows.sh"

STUB = r"""#!/bin/sh
echo "$(basename "$0") $*" >> "$STUB_STATE/calls"
case "$(basename "$0") $*" in
  "ovs-vsctl get Interface"*) echo "$STUB_OFPORT" ;;
  *--bundle*) cp "$(eval echo \${$#})" "$STUB_STATE/bundle" ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("ovs-vsctl", "ovs-ofctl"):
        (bindir / name).write_text(STUB)
        (bindir / name).chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "STUB_STATE": str(tmp_path),
        "STUB_OFPORT": "1",
        "OVS_FLOWS_DIR": str(tmp_path),
        "HYPERVISOR_VPN_TUNNELING_MODE": "geneve",
        "DOMAIN": "hyper-1",
        "DOCKER_NET": "172.31.255",
        "WG_GUESTS_NETS": "10.2.0.0/16",
        "WG_USERS_NET": "10.0.0.0/16",
        "WG_HYPERS_NET": "10.1.0.0/24",
    }


def _run(env, *args):
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = Path(env["STUB_STATE"], "calls")
    return result, calls.read_text().splitlines() if calls.exists() else []


def _ofctl_writes(calls):
    return [
        c
        for c in calls
        if c.startswith("ovs-ofctl") and "dump-flows" not in c and "diff-flows" not in c
    ]


def test_the_whole_set_goes_in_one_bundle(env):
    result, calls = _run(env)
    assert result.returncode == 0, result.stderr
    writes = _ofctl_writes(calls)
    assert len(writes) == 1 and "--bundle add-flows ovsbr0" in writes[0], writes
    bundle = Path(env["STUB_STATE"], "bundle").read_text().splitlines()
    assert bundle[0] == "delete cookie=0x15a4d05e/-1"
    assert len(bundle) == 27 and all(
        line.startswith("add cookie=0x15a4d05e,") for line in bundle[1:]
    )
    assert not [line for line in bundle if "priority=0," in line]


def test_every_tag_pop_is_on_a_match_that_guarantees_a_tag(env):
    """OpenFlow 1.4, which a bundle needs, refuses the whole bundle otherwise."""
    _run(env)
    bundle = Path(env["STUB_STATE"], "bundle").read_text().splitlines()
    pops = [line for line in bundle if "pop_vlan" in line or "strip_vlan" in line]
    assert pops and all(
        "dl_vlan=" in line or "vlan_tci=0x1000/0x1000" in line for line in pops
    ), pops


@pytest.mark.parametrize("var", ["DOCKER_NET", "WG_USERS_NET", "WG_HYPERS_NET"])
def test_an_empty_value_aborts_without_touching_the_bridge(env, var):
    env[var] = ""
    result, calls = _run(env)
    assert result.returncode != 0
    assert _ofctl_writes(calls) == []
    assert "is empty" in result.stderr


@pytest.mark.parametrize("ofport", ["-1", "", "[]"])
def test_a_geneve_port_without_an_ofport_aborts_without_touching_the_bridge(
    env, ofport
):
    env["STUB_OFPORT"] = ofport
    result, calls = _run(env)
    assert result.returncode != 0
    assert _ofctl_writes(calls) == []


def test_the_wireguard_mode_reads_the_tunnel_named_after_the_domain(env):
    env["HYPERVISOR_VPN_TUNNELING_MODE"] = "wireguard+geneve"
    _, calls = _run(env)
    assert "ovs-vsctl get Interface hyper-1 ofport" in calls
