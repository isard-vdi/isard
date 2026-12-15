# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hypervisor sshd only takes keys: no root password is set or accepted."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "docker" / "hypervisor" / "Dockerfile"
START_SH = ROOT / "docker" / "hypervisor" / "src" / "start.sh"
STATS_RUN_SH = ROOT / "stats" / "build" / "package" / "run.sh"
STATS_DOCKERFILE = ROOT / "stats" / "build" / "package" / "Dockerfile"

# The defaults Alpine's openssh ships, commented out.
ALPINE_SSHD_CONFIG = (
    "\n".join(
        [
            "#Port 22",
            "#PermitRootLogin prohibit-password",
            "#PubkeyAuthentication yes",
            "AuthorizedKeysFile\t.ssh/authorized_keys",
            "#PasswordAuthentication yes",
            "#KbdInteractiveAuthentication yes",
            "#UsePAM no",
        ]
    )
    + "\n"
)


def _sshd_options_instruction():
    text = DOCKERFILE.read_text().replace("\\\n", " ")
    runs = [
        line[len("RUN ") :]
        for line in text.splitlines()
        if line.startswith("RUN ") and "PermitRootLogin" in line
    ]
    assert len(runs) == 1, "the Dockerfile must set the sshd options exactly once"
    return runs[0]


def _effective(config, keyword):
    for line in config.splitlines():
        m = re.match(rf"^{keyword}\s+(\S+)", line, re.IGNORECASE)
        if m:
            return m.group(1)
    return None


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
def test_sshd_refuses_passwords_and_root_password_login(tmp_path):
    config = tmp_path / "sshd_config"
    config.write_text(ALPINE_SSHD_CONFIG)
    cmd = _sshd_options_instruction().replace("/etc/ssh/sshd_config", str(config))

    res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)

    assert res.returncode == 0, res.stderr
    result = config.read_text()
    assert _effective(result, "PermitRootLogin") == "prohibit-password"
    assert _effective(result, "PasswordAuthentication") == "no"
    assert _effective(result, "KbdInteractiveAuthentication") == "no"
    assert _effective(result, "PubkeyAuthentication") == "yes"
    assert _effective(result, "Port") == "2022"


def test_no_root_password_is_set():
    assert "chpasswd" not in DOCKERFILE.read_text()
    assert "chpasswd" not in START_SH.read_text()


def test_stats_does_not_log_in_with_a_password():
    assert "sshpass" not in STATS_RUN_SH.read_text()
    assert "sshpass" not in STATS_DOCKERFILE.read_text()
