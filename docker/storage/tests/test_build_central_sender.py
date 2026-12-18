# SPDX-License-Identifier: AGPL-3.0-or-later

"""build.sh decides which host sends to the central monitor."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parents[3] / "build.sh"


def _block():
    source = BUILD.read_text(encoding="utf-8")
    return re.search(
        r"^\tCENTRAL_SENDER=false\n.*?^\texport CENTRAL_SENDER\n", source, re.M | re.S
    ).group(0)


def _sender(parts, url="https://central.example.org/api/v1/write"):
    script = f'set -e\nparts="{parts}"\nCENTRAL_METRICS_URL="{url}"\n{_block()}echo "$CENTRAL_SENDER"\n'
    done = subprocess.run(
        ["sh", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"]},
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def _needs_sh():
    if shutil.which("sh") is None:
        pytest.skip("the decision is shell")


def test_the_monitor_host_sends():
    assert _sender("network\n\tstats\n\tmonitor\n\tmonitor-proxy") == "true"


def test_a_host_without_the_monitor_part_does_not_send():
    assert _sender("network stats hypervisor") == "false"


def test_a_part_that_only_starts_with_monitor_is_not_the_monitor():
    assert _sender("network stats monitor-proxy monitor-pyroscope") == "false"


def test_no_url_means_no_sender():
    assert _sender("network stats monitor", url="") == "false"


def test_alloy_reads_the_decision_and_no_longer_resolves_names():
    run = (BUILD.parent / "docker" / "grafana-alloy" / "run.sh").read_text(
        encoding="utf-8"
    )
    assert '"$CENTRAL_SENDER" = "true"' in run
    assert "getent" not in run
    stats = (BUILD.parent / "docker-compose-parts" / "stats.yml").read_text(
        encoding="utf-8"
    )
    assert "CENTRAL_SENDER=${CENTRAL_SENDER:-false}" in stats
