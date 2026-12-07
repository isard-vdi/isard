# SPDX-License-Identifier: AGPL-3.0-or-later

"""A dig gives back every zero in one task, verifies by reading the allocation, and says when it cannot punch."""

import os
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from isardvdi_common.lib.storage.zeros import DIG_HOLES_UNSUPPORTED
from isardvdi_storage import task

MIB = 1 << 20


def _fallocate_digs_holes():
    try:
        out = subprocess.run(
            ["fallocate", "--help"], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return False
    return "dig-holes" in (out.stdout + out.stderr)


@contextmanager
def _nullcontext(*_a, **_k):
    yield


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(task, "task_heartbeat", _nullcontext)
    monkeypatch.setattr(
        task,
        "_storage_qcow",
        lambda: SimpleNamespace(is_file_in_use=lambda p: (False, None)),
    )
    return task


def _allocated(path):
    return os.stat(path).st_blocks * 512


def _leaves_zeros_after_a_hole(path):
    """The layout one ``fallocate --dig-holes`` pass leaves half dug."""
    with open(path, "wb") as f:
        f.write(b"\xab" * MIB)
        f.write(bytes(MIB))
        f.seek(4 * MIB)
        f.write(bytes(4 * MIB))
        f.write(b"\xcd" * MIB)
        f.flush()
        os.fsync(f.fileno())
    return str(path)


@pytest.mark.skipif(not _fallocate_digs_holes(), reason="no fallocate --dig-holes")
@pytest.mark.parametrize("verify", [False, True])
def test_one_dig_gives_back_every_zero_block(worker, tmp_path, verify):
    disk = _leaves_zeros_after_a_hole(tmp_path / "d.qcow2")
    before = open(disk, "rb").read()
    result = worker.dig_holes(disk, verify=verify)
    assert _allocated(disk) == 2 * MIB
    assert result["after"] == 2 * MIB
    assert open(disk, "rb").read() == before


def test_it_digs_again_while_a_pass_gives_something_back(worker, monkeypatch, tmp_path):
    disk = _leaves_zeros_after_a_hole(tmp_path / "d.qcow2")
    holes = [(MIB, MIB), (4 * MIB, 2 * MIB), (6 * MIB, 2 * MIB)]
    calls = []

    def one_hole_a_pass(cmd):
        calls.append(cmd)
        if holes:
            offset, length = holes.pop(0)
            subprocess.run(
                ["fallocate", "-p", "-o", str(offset), "-l", str(length), disk],
                check=True,
            )
        return 0

    monkeypatch.setattr(worker, "_run_cancellable", one_hole_a_pass)
    worker.dig_holes(disk)
    assert len(calls) == 4
    assert _allocated(disk) == 2 * MIB


def test_a_pass_that_gives_nothing_back_is_the_last(worker, monkeypatch, tmp_path):
    disk = _leaves_zeros_after_a_hole(tmp_path / "d.qcow2")
    calls = []
    monkeypatch.setattr(worker, "_run_cancellable", lambda cmd: calls.append(cmd) or 0)
    worker.dig_holes(disk, verify=True)
    assert calls == [["fallocate", "--dig-holes", disk]]


def test_a_verified_dig_of_a_sparse_disk_does_not_read_its_holes(
    worker, monkeypatch, tmp_path
):
    disk = tmp_path / "d.qcow2"
    with open(disk, "wb") as f:
        f.write(b"\xab" * MIB)
        f.seek(64 * (1 << 30) - 1)
        f.write(b"\x01")
    monkeypatch.setattr(worker, "_run_cancellable", lambda cmd: 0)
    import time

    start = time.monotonic()
    assert worker.dig_holes(str(disk), verify=True)["verified"] is True
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "said",
    [
        {"output": "fallocate: keep size mode is unsupported"},
        {"stderr": b"fallocate: fallocate failed: keep size mode is unsupported"},
    ],
    ids=["output", "stderr"],
)
def test_a_filesystem_that_does_not_keep_the_size_cannot_punch(
    worker, monkeypatch, tmp_path, said
):
    disk = _leaves_zeros_after_a_hole(tmp_path / "d.qcow2")

    def refuse(cmd):
        raise subprocess.CalledProcessError(1, cmd, **said)

    monkeypatch.setattr(worker, "_run_cancellable", refuse)
    with pytest.raises(RuntimeError, match=DIG_HOLES_UNSUPPORTED):
        worker.dig_holes(disk)
