# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inspect and start the Go services of the stack (authentication, bastion, orchestrator) through docker."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import uuid

import pytest

NETWORK = "isard-network"
# container: (variable prefix, database user)
GO = {
    "isard-authentication": ("AUTHENTICATION", "isard_authentication"),
    "isard-bastion": ("BASTION", "isard_bastion"),
    "isard-orchestrator": ("ORCHESTRATOR", "isard_orchestrator"),
}
# what the orchestrator needs to get past its own configuration when it is started here
ORCHESTRATOR_ENV = {
    "ORCHESTRATOR_ORCHESTRATOR_DIRECTOR": "rata",
    "ORCHESTRATOR_ORCHESTRATOR_POLLING_INTERVAL": "2s",
    "ORCHESTRATOR_DRY_RUN": "true",
}
# the orchestrator logs this only after it has read the config table
ORCHESTRATOR_CYCLE = '"director":"rata"'


def inspect(container):
    done = subprocess.run(
        ["docker", "inspect", container], capture_output=True, text=True, timeout=30
    )
    return json.loads(done.stdout)[0] if done.returncode == 0 else None


def env(container):
    # compose passes a variable left empty as a bare NAME
    return dict(
        item.partition("=")[::2] for item in inspect(container)["Config"]["Env"]
    )


def logs(container):
    done = subprocess.run(
        ["docker", "logs", container], capture_output=True, text=True, timeout=60
    )
    return done.stdout + done.stderr


def image(container):
    deployed = inspect(container)
    if deployed:
        return deployed["Config"]["Image"]
    reference = inspect("isard-authentication")["Config"]["Image"]
    name = reference.replace("authentication", container.removeprefix("isard-"))
    missing = subprocess.run(
        ["docker", "image", "inspect", name], capture_output=True, timeout=30
    ).returncode
    if (
        missing
        and subprocess.run(
            ["docker", "pull", "--quiet", name], capture_output=True, timeout=600
        ).returncode
    ):
        pytest.skip(f"{container} is not deployed and {name} cannot be pulled")
    return name


def stack_credential(container):
    """The user and password the stack's database holds for this service."""
    prefix, user = GO[container]
    return {
        f"{prefix}_DB_USR": user,
        f"{prefix}_DB_PWD": env("isard-db")[f"RETHINKDB_{prefix}_PASSWORD"],
    }


def start(container, variables):
    """Start the service image; the values reach it by name, never on the command line."""
    prefix, _ = GO[container]
    variables = {
        **(ORCHESTRATOR_ENV if prefix == "ORCHESTRATOR" else {}),
        **variables,
    }
    name = f"isard-test-{container.removeprefix('isard-')}-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--network", NETWORK]
        + [arg for variable in variables for arg in ("-e", variable)]
        + [image(container)],
        check=True,
        capture_output=True,
        timeout=120,
        env={**os.environ, **variables},
    )
    return name


def remove(name):
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def wait_for_exit(name, timeout=60):
    done = subprocess.run(
        ["docker", "wait", name], capture_output=True, text=True, timeout=timeout
    )
    return int(done.stdout.strip())


def wait_for_line(name, text, timeout=60):
    stream = subprocess.Popen(
        ["timeout", str(timeout), "docker", "logs", "-f", name],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for line in stream.stdout:
            if text in line:
                return
        raise AssertionError(
            f"{name} stopped, or {timeout}s passed, before it logged {text!r}"
        )
    finally:
        stream.kill()
        stream.wait()


def connect(name, port, timeout=30):
    """Connect to a port of a started service; it logs that it listens just before it binds."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return socket.create_connection((name, port), timeout=10)
        except ConnectionRefusedError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
