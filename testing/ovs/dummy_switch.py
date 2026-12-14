#
#   Copyright © 2026 Josep Maria Viñolas Auquer
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A real Open vSwitch running entirely in userspace, for tests that need to
know where a frame actually goes rather than what command we would have typed.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

OVS_BINARIES = ("ovsdb-tool", "ovsdb-server", "ovs-vsctl", "ovs-vswitchd", "ovs-ofctl")

SCHEMA_CANDIDATES = (
    "/usr/share/openvswitch/vswitch.ovsschema",
    "/usr/local/share/openvswitch/vswitch.ovsschema",
)


def ovs_available():
    return all(shutil.which(b) for b in OVS_BINARIES) and _schema() is not None


def ovs_version():
    out = subprocess.run(
        ["ovs-vsctl", "--version"], capture_output=True, text=True, check=False
    ).stdout
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(p) for p in match.groups()) if match else (0, 0, 0)


def _schema():
    for path in SCHEMA_CANDIDATES:
        if Path(path).is_file():
            return path
    found = list(Path("/usr").rglob("vswitch.ovsschema"))
    return str(found[0]) if found else None


class DummySwitch:
    """An ovs-vswitchd with a dummy datapath: no kernel module, no root, no NICs."""

    def __init__(self, rundir):
        self.rundir = Path(rundir)
        self.sock = self.rundir / "db.sock"
        self._env = {"OVS_RUNDIR": str(self.rundir)}

    def start(self):
        self.rundir.mkdir(parents=True, exist_ok=True)
        self._run(["ovsdb-tool", "create", str(self.rundir / "conf.db"), _schema()])
        self._run(
            [
                "ovsdb-server",
                str(self.rundir / "conf.db"),
                f"--remote=punix:{self.sock}",
                "--detach",
                "--no-chdir",
                f"--pidfile={self.rundir}/ovsdb-server.pid",
                f"--log-file={self.rundir}/ovsdb-server.log",
            ]
        )
        self._vsctl("--no-wait", "init")
        self.start_vswitchd()
        return self

    def vswitchd_argv(self):
        return [
            shutil.which("ovs-vswitchd"),
            "--enable-dummy=override",
            "--disable-system",
            f"unix:{self.sock}",
            "--no-chdir",
            f"--log-file={self.rundir}/ovs-vswitchd.log",
        ]

    def start_vswitchd(self):
        # ovs-appctl only ever looks for this exact name under OVS_RUNDIR.
        self._run(
            [
                *self.vswitchd_argv(),
                "--detach",
                f"--pidfile={self.rundir}/ovs-vswitchd.pid",
            ]
        )

    def vswitchd_alive(self):
        return (
            subprocess.run(
                ["ovs-appctl", "-t", "ovs-vswitchd", "version"],
                capture_output=True,
                env={**_base_env(), **self._env},
                check=False,
                timeout=5,
            ).returncode
            == 0
        )

    def kill_vswitchd(self, signal="KILL"):
        """What production saw: the daemon dies, ovsdb-server and the database stay."""
        pid = (self.rundir / "ovs-vswitchd.pid").read_text().strip()
        subprocess.run(["kill", f"-{signal}", pid], check=True)
        deadline = time.monotonic() + 10
        while self.vswitchd_alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not self.vswitchd_alive(), "ovs-vswitchd survived the kill"

    @property
    def env(self):
        """Environment under which an unmodified ovs-vsctl/ovs-ofctl reaches this switch."""
        return {**_base_env(), **self._env}

    def tool_dir(self, extra_stubs=None):
        """A PATH directory that lets a product script run here unmodified.

        The daemons it would start are already running (ovs-vswitchd is wrapped so
        a relaunch comes back on the dummy datapath), and the host-only commands
        are recorded and succeed.
        """
        bindir = self.rundir / "bin"
        bindir.mkdir(exist_ok=True)
        record = '#!/bin/sh\necho "$(basename "$0") $*" >> "{log}"\nexit 0\n'
        stubs = {
            name: record.format(log=self.rundir / "calls")
            for name in ("ovsdb-server", "ovsdb-tool", "ip", "sleep", "renice", "virsh")
        }
        stubs["ovs-vswitchd"] = (
            "#!/bin/sh\n"
            f'echo "ovs-vswitchd $*" >> "{self.rundir / "calls"}"\n'
            f"exec {' '.join(self.vswitchd_argv())} \"$@\"\n"
        )
        stubs.update(extra_stubs or {})
        for name, body in stubs.items():
            path = bindir / name
            path.write_text(body)
            path.chmod(0o755)
        return bindir

    def run_script(self, script, env=None, extra_stubs=None, timeout=120):
        bindir = self.tool_dir(extra_stubs)
        full_env = {
            **self.env,
            "PATH": f"{bindir}:{_base_env()['PATH']}",
            **(env or {}),
        }
        return subprocess.run(
            ["bash", str(script)],
            env=full_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def calls(self):
        path = self.rundir / "calls"
        return path.read_text().splitlines() if path.is_file() else []

    def ofport(self, name):
        return int(self._vsctl("get", "interface", name, "ofport").strip())

    def dump_flows(self, bridge):
        """The flow table with the counters stripped, so two dumps can be compared."""
        out = self._appctl_tool(["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", bridge])
        flows = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith(("OFPST_", "NXST_")):
                continue
            line = re.sub(
                r"\b(cookie|duration|n_packets|n_bytes|idle_age|hard_age)=[^,\s]*,?\s*",
                "",
                line,
            )
            flows.append(line.strip())
        return sorted(flows)

    def stop(self):
        for name in ("ovs-vswitchd", "ovsdb-server"):
            pidfile = self.rundir / f"{name}.pid"
            if pidfile.is_file():
                subprocess.run(
                    ["kill", pidfile.read_text().strip()],
                    check=False,
                    capture_output=True,
                )

    def add_bridge(self, name, rstp=False, forward_delay=4):
        self._vsctl("add-br", name, "--", "set", "bridge", name, "datapath_type=dummy")
        if rstp:
            self.enable_rstp(name, forward_delay)

    def enable_rstp(self, bridge, forward_delay=4):
        """Separate from add_bridge because when it runs decides what floods."""
        self._vsctl(
            "set",
            "bridge",
            bridge,
            "rstp_enable=true",
            f"other_config:rstp-forward-delay={forward_delay}",
        )

    def add_port(self, bridge, name, kind="dummy", tag=None, ofport=None):
        args = ["add-port", bridge, name]
        if tag is not None:
            args.append(f"tag={tag}")
        args += ["--", "set", "interface", name, f"type={kind}"]
        if ofport is not None:
            args.append(f"ofport_request={ofport}")
        self._vsctl(*args)

    def add_flow(self, bridge, flow):
        self._appctl_tool(["ovs-ofctl", "add-flow", bridge, flow])

    def wait_forwarding(self, bridge, ports, timeout=40):
        """Block until every named port is RSTP-Forwarding, or fail loudly."""
        deadline = time.monotonic() + timeout
        states = {}
        while time.monotonic() < deadline:
            states = self.rstp_states(bridge)
            if all(states.get(p) == "Forwarding" for p in ports):
                return states
            time.sleep(1)
        raise AssertionError(f"RSTP did not converge in {timeout}s: {states}")

    def rstp_states(self, bridge):
        out = self._appctl("rstp/show", bridge)
        states = {}
        for line in out.splitlines():
            fields = line.split()
            if len(fields) >= 3 and fields[2] in (
                "Forwarding",
                "Learning",
                "Discarding",
            ):
                states[fields[0]] = fields[2]
        return states

    def ports_reached(self, bridge, flow):
        """The set of port names a frame is delivered to, per ofproto/trace."""
        actions = ""
        for line in self._appctl("ofproto/trace", bridge, flow).splitlines():
            if line.startswith("Datapath actions:"):
                actions = line.split(":", 1)[1].strip()
        names = self._dp_port_names(bridge)
        return {
            names[int(token)]
            for token in _split_actions(actions)
            if token.isdigit() and int(token) in names
        }

    def _dp_port_names(self, bridge):
        names = {}
        for line in self._appctl("dpif/show").splitlines():
            match = re.match(r"\s+(\S+) \d+/(\d+):", line)
            if match:
                names[int(match.group(2))] = match.group(1)
        return names

    def _vsctl(self, *args):
        return self._appctl_tool(["ovs-vsctl", f"--db=unix:{self.sock}", *args])

    def _appctl(self, *args):
        return self._appctl_tool(["ovs-appctl", *args])

    def _appctl_tool(self, argv):
        return self._run(argv)

    def _run(self, argv):
        result = subprocess.run(
            [str(a) for a in argv],
            capture_output=True,
            text=True,
            env={**_base_env(), **self._env},
            check=False,
        )
        if result.returncode:
            raise AssertionError(
                f"{' '.join(str(a) for a in argv)} failed: {result.stderr.strip()}"
            )
        return result.stdout


def _base_env():
    import os

    return dict(os.environ)


def _split_actions(actions):
    """Split an action list on top-level commas: set(tunnel(...)) must stay whole."""
    tokens, depth, current = [], 0, ""
    for char in actions:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            tokens.append(current)
            current = ""
            continue
        current += char
    tokens.append(current)
    return [t.strip() for t in tokens if t.strip()]
