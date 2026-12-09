# SPDX-License-Identifier: AGPL-3.0-or-later

"""The storage container warms the guard's backing index as it starts, and again before the shared one expires."""

import os
import subprocess
from pathlib import Path

INIT = Path(__file__).resolve().parents[1] / "init.sh"
START = "# --- Guard backing index warm-up"
END = "warm_pid=$!"


def _block():
    lines = INIT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == START)
    end = next(i for i, line in enumerate(lines[start:], start) if line.strip() == END)
    return "\n".join(lines[start : end + 1])


def test_it_warms_at_start_and_keeps_warming(tmp_path):
    calls = tmp_path / "calls"
    stub = tmp_path / "python3"
    stub.write_text(f'#!/bin/sh\necho "$*" >> {calls}\n', encoding="utf-8")
    stub.chmod(0o755)
    script = _block() + "\nsleep 1\nkill $warm_pid\n"
    subprocess.run(
        ["sh", "-c", script],
        check=True,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "TASK_IMPORT_PATH": "/opt/task",
            "STORAGE_GUARD_WARM_INTERVAL_S": "0.2",
        },
        timeout=30,
    )
    lines = calls.read_text().splitlines()
    assert len(lines) >= 2
    assert all("warm_backing_index" in line and "/opt/task" in line for line in lines)


def test_the_shutdown_stops_the_warm_up_too():
    text = INIT.read_text(encoding="utf-8")
    shutdown = text[text.index("shutdown() {") : text.index("trap shutdown TERM INT")]
    assert "${warm_pid}" in shutdown
