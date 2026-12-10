# SPDX-License-Identifier: AGPL-3.0-or-later

"""A throwaway iperf3/nc/ssh client container in isard-vpn's netns, where guest overlay IPs route."""

from __future__ import annotations

import os
import subprocess
import uuid

IMAGE = os.environ.get("E2E_NETTOOLS_IMAGE", "isard-it-nettools:local")
ALPINE = os.environ.get(
    "E2E_NETTOOLS_BASE",
    "alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab",
)
VPN_CONTAINER = os.environ.get("E2E_VPN_CONTAINER", "isard-vpn")


def ensure_image() -> None:
    if (
        subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True
        ).returncode
        == 0
    ):
        return
    dockerfile = f"FROM {ALPINE}\nRUN apk add --no-cache iperf3 openssh-client\n"
    subprocess.run(
        ["docker", "build", "-t", IMAGE, "-"],
        input=dockerfile.encode(),
        check=True,
        capture_output=True,
        timeout=900,
    )


class NetTools:
    """A detached container that lives for one test module."""

    def __init__(self, vpn: str = VPN_CONTAINER, lifetime: int = 1800):
        ensure_image()
        self.name = f"isard-it-nettools-{uuid.uuid4().hex[:8]}"
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                self.name,
                f"--network=container:{vpn}",
                IMAGE,
                "sleep",
                str(lifetime),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )

    def sh(
        self, command: str, timeout: float = 60, stdin: str | None = None
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "exec", "-i", self.name, "sh", "-c", command],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def close(self) -> None:
        subprocess.run(
            ["docker", "rm", "-f", self.name], capture_output=True, timeout=60
        )
