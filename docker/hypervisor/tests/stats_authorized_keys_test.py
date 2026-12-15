# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stats public key reaches the hypervisor sshd through a shared host dir."""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
RUN_SH = ROOT / "stats" / "build" / "package" / "run.sh"
DOCKERFILE = ROOT / "docker" / "hypervisor" / "Dockerfile"
HYPERVISOR_PART = ROOT / "docker-compose-parts" / "hypervisor.yml"
STATS_PART = ROOT / "docker-compose-parts" / "stats.yml"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")

# The line Debian's openssh ships, which sshd honours over any later one.
BASE_SSHD_CONFIG = "Port 2022\nAuthorizedKeysFile\t.ssh/authorized_keys\nUsePAM yes\n"


def _publish_key(keys_dir, pub):
    return subprocess.run(
        ["sh", "-c", f'. "{RUN_SH}" && publish_key'],
        env={
            "PATH": os.environ["PATH"],
            "STATS_RUN_SH_LIB": "1",
            "HYPERVISOR_AUTHORIZED_KEYS_DIR": str(keys_dir),
            "STATS_SSH_PUBLIC_KEY": str(pub),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def _sshd_config_instruction():
    """The Dockerfile RUN that sets AuthorizedKeysFile, continuation lines joined."""
    text = DOCKERFILE.read_text().replace("\\\n", " ")
    runs = [
        line[len("RUN ") :]
        for line in text.splitlines()
        if line.startswith("RUN ") and "AuthorizedKeysFile" in line
    ]
    assert len(runs) == 1, "the Dockerfile must set AuthorizedKeysFile exactly once"
    return runs[0]


def _effective_authorized_keys_files(config):
    for line in config.splitlines():
        if re.match(r"^AuthorizedKeysFile\s", line):
            return line.split()[1:]
    return None


def test_publish_key_writes_the_public_key_readable_by_sshd(tmp_path):
    keys_dir = tmp_path / "shared"
    keys_dir.mkdir()
    pub = tmp_path / "id_rsa.pub"
    pub.write_text("ssh-rsa AAAAB3Nza stats\n")

    res = _publish_key(keys_dir, pub)

    assert res.returncode == 0, res.stderr
    published = keys_dir / "authorized_keys"
    assert published.read_text() == pub.read_text()
    assert stat.S_IMODE(published.stat().st_mode) == 0o644
    assert sorted(p.name for p in keys_dir.iterdir()) == ["authorized_keys"]


def test_publish_key_replaces_a_previous_key(tmp_path):
    keys_dir = tmp_path / "shared"
    keys_dir.mkdir()
    (keys_dir / "authorized_keys").write_text("ssh-rsa OLD stats\n")
    pub = tmp_path / "id_rsa.pub"
    pub.write_text("ssh-rsa NEW stats\n")

    assert _publish_key(keys_dir, pub).returncode == 0
    assert _publish_key(keys_dir, pub).returncode == 0

    assert (keys_dir / "authorized_keys").read_text() == "ssh-rsa NEW stats\n"


def test_publish_key_without_the_mount_does_nothing(tmp_path):
    pub = tmp_path / "id_rsa.pub"
    pub.write_text("ssh-rsa AAAAB3Nza stats\n")

    res = _publish_key(tmp_path / "missing", pub)

    assert res.returncode == 0, res.stderr
    assert not (tmp_path / "missing").exists()


def test_sshd_reads_the_shared_keys_file(tmp_path):
    config = tmp_path / "sshd_config"
    config.write_text(BASE_SSHD_CONFIG)
    cmd = _sshd_config_instruction().replace("/etc/ssh/sshd_config", str(config))

    res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)

    assert res.returncode == 0, res.stderr
    files = _effective_authorized_keys_files(config.read_text())
    assert files[0] == ".ssh/authorized_keys", "the engine key file must stay"
    assert "/etc/ssh/isard-authorized-keys/authorized_keys" in files


def test_stats_and_hypervisor_share_the_keys_directory():
    """stats writes where the hypervisor mounts what its sshd reads."""
    hyp = HYPERVISOR_PART.read_text()
    stats = STATS_PART.read_text()
    mount = re.search(r"-\s*(\S+):/etc/ssh/isard-authorized-keys:ro", hyp)
    assert mount, "the hypervisor must mount the keys directory read only"
    source = mount.group(1)
    assert re.search(
        rf"source:\s*{re.escape(source)}\s*\n\s*target:\s*/hypervisor-authorized-keys\b",
        stats,
    ), "stats must mount the same host directory"
