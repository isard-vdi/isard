# SPDX-License-Identifier: AGPL-3.0-or-later

"""The nightly block of the central contract leaves once a day, at night."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ALLOY = ROOT / "docker" / "grafana-alloy"


def _sleep_seconds(tmp_path, now):
    run = (ALLOY / "run.sh").read_text(encoding="utf-8")
    expr = re.search(r"while sleep (\$\(\(.*?\)\)); do", run).group(1)
    bin_dir = tmp_path / f"now{now}"
    bin_dir.mkdir()
    stub = bin_dir / "date"
    stub.write_text(f'#!/bin/sh\necho "{now}"\n', encoding="utf-8")
    stub.chmod(0o755)
    done = subprocess.run(
        ["sh", "-c", f"echo {expr}"],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout)


def _window(tmp_path, hour):
    run = (ALLOY / "run.sh").read_text(encoding="utf-8")
    function = re.search(r"^central_night\(\) \{\n.*?^\}\n", run, re.M | re.S).group(0)
    bin_dir = tmp_path / f"bin{hour}"
    bin_dir.mkdir()
    stub = bin_dir / "date"
    stub.write_text(f'#!/bin/sh\necho "{hour:02d}"\n', encoding="utf-8")
    stub.chmod(0o755)
    done = subprocess.run(
        ["sh", "-c", f"{function}central_night\n"],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def _needs_sh():
    if shutil.which("sh") is None:
        pytest.skip("the window is shell")


def test_one_hour_a_day_is_open_and_it_is_at_night(tmp_path):
    windows = {hour: _window(tmp_path, hour) for hour in range(24)}
    assert [hour for hour, state in windows.items() if state == "open"] == [3]
    assert set(windows.values()) == {"open", "closed"}


def test_the_window_flips_one_second_after_every_hour(tmp_path):
    for now, expected in ((7199, 2), (7200, 3601), (7201, 3600), (9000, 1801)):
        slept = _sleep_seconds(tmp_path, now)
        assert slept == expected
        assert (now + slept) % 3600 == 1


def test_the_nightly_block_is_read_hourly_and_kept_only_while_open():
    alloy = (ALLOY / "central.alloy").read_text(encoding="utf-8")
    block = re.search(
        r'^central_block "nightly" \{\n.*?^\}\n', alloy, re.M | re.S
    ).group(0)
    assert 'interval   = "1h"' in block
    assert '"night" = "open"' in block
    assert "prometheus.relabel.central_night.receiver" in block
    night = re.search(
        r'^prometheus.relabel "central_night" \{\n.*?^\}\n', alloy, re.M | re.S
    ).group(0)
    assert 'action        = "keep"' in night
    assert "local.file.central_night.content" in night
    assert 'filename       = "/tmp/central-night"' in alloy
    assert 'detector       = "poll"' in alloy
