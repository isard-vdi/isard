# SPDX-License-Identifier: AGPL-3.0-or-later

"""The grafana start script fills in the minimum of connections of the slow viewers rule."""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.real

RULE = "/etc/grafana/provisioning/alerting/viewer_latency.yaml"


def _rule(*env: str) -> str:
    if shutil.which("docker") is None:
        pytest.skip("needs the docker CLI to run the grafana image")
    image = subprocess.run(
        ["docker", "inspect", "-f", "{{.Image}}", "isard-grafana"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if image.returncode:
        pytest.skip("grafana is not deployed here")
    args = [arg for pair in env for arg in ("-e", pair)]
    run = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", *args, "--entrypoint", "sh"]
        + [image.stdout.strip(), "-c", f"/run_isard.sh && cat {RULE}"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return run.stdout


TELEGRAM = ("GRAFANA_TELEGRAM_TOKEN=1:test", "GRAFANA_TELEGRAM_CHAT_ID=1")


@pytest.mark.parametrize(
    ("env", "minimum"), [((), "10"), (("VIEWER_SLOW_MIN_CONNECTIONS=250",), "250")]
)
def test_the_minimum_of_connections_is_configurable(env, minimum):
    floors = re.findall(
        r"viewer_connections_total\[15m\]\)\) >= (\S+)\)", _rule(*TELEGRAM, *env)
    )
    assert floors == [minimum]


def test_the_rule_is_not_shipped_without_telegram():
    assert _rule() == ""
