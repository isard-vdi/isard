# SPDX-License-Identifier: AGPL-3.0-or-later
"""tc_video.sh shapes traffic only with limits set explicitly in the cfg."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

TC_VIDEO = Path(__file__).resolve().parents[1] / "src" / "tc" / "tc_video.sh"

_TIMEOUT = '#!/bin/sh\nshift\nexec "$@"\n'

_FAKE = "\n".join(
    [
        "#!/bin/sh",
        'echo "$(basename "$0") $*" >> "$FAKE_LOG"',
        'if [ "$(basename "$0")" = speedtest-cli ]; then',
        "  printf 'Download: 900.00 Mbit/s\\nUpload: 2.74 Mbit/s\\n'",
        "fi",
        "",
    ]
)


def _run(tmp_path, env):
    for name in ("tc", "iptables", "ip", "speedtest-cli", "timeout"):
        fake = tmp_path / name
        fake.write_text(_TIMEOUT if name == "timeout" else _FAKE)
        fake.chmod(0o755)
    log = tmp_path / "log.txt"
    log.touch()
    runenv = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "FAKE_LOG": str(log),
        **env,
    }
    out = subprocess.run(
        ["bash", str(TC_VIDEO)],
        env=runenv,
        check=True,
        capture_output=True,
        text=True,
    )
    return log.read_text().splitlines(), out.stdout


def _shaping(calls):
    return [c for c in calls if c.startswith("tc qdisc add") and "100kbit" not in c]


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"NETWORK_MAX_DOWNLOAD_BANDWIDTH": "800"},
        {"NETWORK_MAX_DOWNLOAD_BANDWIDTH": "", "NETWORK_MAX_UPLOAD_BANDWIDTH": ""},
        {"NETWORK_MAX_DOWNLOAD_BANDWIDTH": "800", "NETWORK_MAX_UPLOAD_BANDWIDTH": "0"},
        {"NETWORK_MAX_DOWNLOAD_BANDWIDTH": "800", "NETWORK_MAX_UPLOAD_BANDWIDTH": "x"},
    ],
)
def test_no_explicit_limits_means_no_speedtest_and_no_shaping(tmp_path, env):
    calls, _ = _run(tmp_path, env)
    assert not [c for c in calls if c.startswith("speedtest-cli")]
    assert _shaping(calls) == []
    assert "tc qdisc del dev eth0 root" in calls


def test_disabled_prioritization_wins_over_limits(tmp_path):
    calls, _ = _run(
        tmp_path,
        {
            "DISABLE_TRAFFIC_PRIORITIZATION": "true",
            "NETWORK_MAX_DOWNLOAD_BANDWIDTH": "800",
            "NETWORK_MAX_UPLOAD_BANDWIDTH": "200",
        },
    )
    assert _shaping(calls) == []


def test_explicit_limits_are_applied_at_95_percent(tmp_path):
    calls, out = _run(
        tmp_path,
        {
            "NETWORK_MAX_DOWNLOAD_BANDWIDTH": "800",
            "NETWORK_MAX_UPLOAD_BANDWIDTH": "200",
        },
    )
    shaping = _shaping(calls)
    assert any("dev eth0 root cake bandwidth 190000kbit" in c for c in shaping)
    assert any("dev ifb0 root cake bandwidth 760000kbit" in c for c in shaping)
    assert not [c for c in calls if c.startswith("speedtest-cli")]
    assert "Using custom bandwidth limits" in out
