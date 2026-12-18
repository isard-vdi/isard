# SPDX-License-Identifier: AGPL-3.0-or-later

"""A base is changed on a verified copy beside it, and the copy is renamed over it only with the chain parked."""

import hashlib
import os
import subprocess
import time
from pathlib import Path

import pytest
from isardvdi_common.lib.storage.actions import (
    BASE_CHANGE_STALE,
    BASE_CHANGE_UNVERIFIED,
)
from isardvdi_common.lib.storage.zeros import DIG_HOLES_UNSUPPORTED
from isardvdi_storage import task

MIB = 1 << 20


def _run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _same_view(a, b):
    return (
        subprocess.run(
            ["qemu-img", "compare", "-U", str(a), str(b)], capture_output=True
        ).returncode
        == 0
    )


@pytest.fixture
def chain(tmp_path, monkeypatch):
    """base (data and written zeros) <- child (its own data); witness is a flat copy of what the child reads."""
    base = str(tmp_path / "base.qcow2")
    child = str(tmp_path / "child.qcow2")
    _run("qemu-img", "create", "-q", "-f", "qcow2", base, "64M")
    _run("qemu-io", "-c", "write -P 0xab 0 4M", "-c", "write -P 0 8M 16M", base)
    _run("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", child)
    _run("qemu-io", "-c", "write -P 0xcd 32M 1M", child)
    witness = str(tmp_path / "witness.qcow2")
    _run("qemu-img", "convert", "-U", "-O", "qcow2", child, witness)
    monkeypatch.setattr(task, "_dependent_candidates", lambda: [base, child])
    monkeypatch.setattr(task, "_redis_connection", lambda: None)
    return {"base": base, "child": child, "witness": witness, "dir": tmp_path}


def _prepare(chain, change="dig_holes"):
    return task.prepare_base_change(chain["base"], change, min_free_bytes=0)


def _swap(chain, prepared, parked=None):
    return task.swap_base(
        chain["base"],
        prepared["copy_path"],
        prepared["original"],
        prepared["copy"],
        [chain["child"]] if parked is None else parked,
    )


def test_prepare_leaves_the_base_byte_for_byte_and_proves_the_copy(chain):
    before = _digest(chain["base"])

    prepared = _prepare(chain)

    assert _digest(chain["base"]) == before
    copy = prepared["copy_path"]
    assert copy == task.pending_copy_path(chain["base"])
    assert os.path.basename(copy).startswith(".")
    assert _same_view(chain["base"], copy)
    assert prepared["copy_allocated"] < prepared["allocated"]
    assert prepared["compare"].startswith("Images are identical")


def test_a_copy_that_reads_differently_is_removed_and_the_base_untouched(
    chain, monkeypatch
):
    before = _digest(chain["base"])
    real_punch = task._punch

    def punch_and_spoil(path):
        real_punch(path)
        with open(path, "r+b") as f:
            f.seek(os.path.getsize(path) - 4096)
            f.write(b"\x01")

    monkeypatch.setattr(task, "_punch", punch_and_spoil)

    with pytest.raises(RuntimeError, match=BASE_CHANGE_UNVERIFIED):
        _prepare(chain)

    assert _digest(chain["base"]) == before
    assert not os.path.exists(task.pending_copy_path(chain["base"]))


def test_a_base_touched_while_it_is_copied_refuses_the_copy(chain, monkeypatch):
    real_copy = task.copy_disk_file

    def copy_and_touch(src, dst, **kw):
        result = real_copy(src, dst, **kw)
        os.utime(src, ns=(time.time_ns(), time.time_ns()))
        return result

    monkeypatch.setattr(task, "copy_disk_file", copy_and_touch)

    with pytest.raises(RuntimeError, match="the original changed"):
        _prepare(chain)
    assert not os.path.exists(task.pending_copy_path(chain["base"]))


def test_a_filesystem_that_cannot_punch_leaves_nothing_behind(chain, monkeypatch):
    def unsupported(path):
        raise RuntimeError(f"dig_holes: {path} {DIG_HOLES_UNSUPPORTED}")

    monkeypatch.setattr(task, "_punch", unsupported)
    before = _digest(chain["base"])

    with pytest.raises(RuntimeError, match=DIG_HOLES_UNSUPPORTED):
        _prepare(chain)

    assert _digest(chain["base"]) == before
    assert sorted(os.listdir(chain["dir"])) == [
        "base.qcow2",
        "child.qcow2",
        "witness.qcow2",
    ]


def test_a_filesystem_without_holes_refuses_before_copying(chain, monkeypatch):
    monkeypatch.setattr(task.disk_copy, "punch", lambda fd, offset, length: False)
    copied = []
    monkeypatch.setattr(task, "copy_disk_file", lambda *a, **k: copied.append(a))

    with pytest.raises(RuntimeError, match=DIG_HOLES_UNSUPPORTED):
        _prepare(chain)

    assert copied == []
    assert sorted(os.listdir(chain["dir"])) == [
        "base.qcow2",
        "child.qcow2",
        "witness.qcow2",
    ]


def test_what_a_killed_prepare_left_is_cleared_by_the_next(chain):
    copy = task.pending_copy_path(chain["base"])
    Path(copy).write_bytes(b"stale")
    stray = Path(chain["dir"]) / f".{os.path.basename(copy)}.a1b2c3"
    stray.write_bytes(b"half a copy")

    _prepare(chain)

    assert not stray.exists()
    assert _same_view(chain["base"], copy)


def test_a_cleanup_after_a_killed_copy_removes_only_older_copy_files(chain):
    copy = task.pending_copy_path(chain["base"])
    stray = Path(chain["dir"]) / f".{os.path.basename(copy)}.d1e2f3"
    stray.write_bytes(b"half a copy")
    before = _digest(chain["base"])
    cutoff = time.time() + 1
    time.sleep(1.1)
    Path(copy).write_bytes(b"a newer prepare")

    result = task.discard_base_copy(chain["base"], older_than=cutoff)

    assert result["removed"] == [str(stray)]
    assert Path(copy).exists() and not stray.exists()
    assert _digest(chain["base"]) == before
    task.discard_base_copy(chain["base"])
    assert not Path(copy).exists()
    assert _digest(chain["base"]) == before


def test_the_swap_renames_the_copy_and_the_child_reads_the_same(chain):
    prepared = _prepare(chain)
    copy_inode = os.stat(prepared["copy_path"]).st_ino

    result = _swap(chain, prepared)

    assert os.stat(chain["base"]).st_ino == copy_inode
    assert not os.path.exists(prepared["copy_path"])
    assert result["unopenable"] == []
    assert result["reclaimed"] > 0
    assert _same_view(chain["child"], chain["witness"])
    assert "No errors" in _run("qemu-img", "check", chain["base"])


def test_the_swapped_base_keeps_the_time_it_was_last_written(chain):
    """The nightly detection flags a base written after its first child; a swap reads the same and writes nothing."""
    os.utime(chain["base"], ns=(10**18, 10**18))
    prepared = _prepare(chain)

    _swap(chain, prepared)

    assert os.stat(chain["base"]).st_mtime_ns == 10**18


def test_a_child_that_is_not_parked_refuses_the_swap(chain):
    prepared = _prepare(chain)
    before = _digest(chain["base"])

    with pytest.raises(task.BackingInUseError):
        _swap(chain, prepared, parked=[])

    assert _digest(chain["base"]) == before
    assert os.path.exists(prepared["copy_path"])


def test_a_qemu_reading_the_base_refuses_the_swap(chain):
    prepared = _prepare(chain)
    before = _digest(chain["base"])
    reader = subprocess.Popen(
        ["qemu-io", "-r", "-c", "sleep 20000", chain["child"]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(1)
        with pytest.raises(RuntimeError, match="swap_base refused"):
            _swap(chain, prepared)
    finally:
        reader.kill()
        reader.wait()

    assert _digest(chain["base"]) == before
    assert os.path.exists(prepared["copy_path"])
    assert _same_view(chain["child"], chain["witness"])


def test_the_fingerprints_survive_the_database(chain):
    """The database keeps every number as a double: a nanosecond time read back must still match."""
    import json

    prepared = _prepare(chain)
    stored = json.loads(json.dumps(prepared), parse_int=float)

    result = task.swap_base(
        chain["base"],
        stored["copy_path"],
        stored["original"],
        stored["copy"],
        [chain["child"]],
    )

    assert result["unopenable"] == []


def test_a_base_touched_since_the_prepare_is_stale(chain):
    prepared = _prepare(chain)
    os.utime(chain["base"], ns=(time.time_ns(), time.time_ns()))
    before = _digest(chain["base"])

    with pytest.raises(RuntimeError, match=BASE_CHANGE_STALE):
        _swap(chain, prepared)

    assert _digest(chain["base"]) == before


def test_a_copy_written_since_the_prepare_is_stale(chain):
    prepared = _prepare(chain)
    size = os.stat(prepared["copy_path"]).st_size
    _run("qemu-io", "-c", "write -P 0x11 0 64k", prepared["copy_path"])
    assert os.stat(prepared["copy_path"]).st_size == size
    before = _digest(chain["base"])

    with pytest.raises(RuntimeError, match=BASE_CHANGE_STALE):
        _swap(chain, prepared)

    assert _digest(chain["base"]) == before


def test_a_copy_whose_times_alone_moved_is_verified_again_and_swapped(chain):
    """An NFS server replaces the times a client with a write delegation kept for the file it wrote."""
    prepared = _prepare(chain)
    copy_inode = os.stat(prepared["copy_path"]).st_ino
    os.utime(prepared["copy_path"], ns=(time.time_ns(), time.time_ns()))

    _swap(chain, prepared)

    assert os.stat(chain["base"]).st_ino == copy_inode
    assert _same_view(chain["child"], chain["witness"])


def test_a_missing_copy_is_stale(chain):
    prepared = _prepare(chain)
    os.unlink(prepared["copy_path"])

    with pytest.raises(RuntimeError, match=BASE_CHANGE_STALE):
        _swap(chain, prepared)


def test_a_qemu_opening_the_base_during_the_swap_is_kept_out(chain):
    """The swap holds every lock byte, so QEMU cannot open the base meanwhile."""
    from isardvdi_common.lib.storage import qemu_locks

    with qemu_locks.exclusive([chain["base"]]):
        opened = subprocess.run(
            ["qemu-io", "-r", "-c", "read 0 512", chain["child"]],
            capture_output=True,
            text=True,
        )
    assert opened.returncode != 0
    assert "lock" in opened.stderr.lower()


def test_a_filesystem_without_locks_leaves_the_swap_to_the_parked_rows(
    chain, monkeypatch
):
    import errno

    from isardvdi_common.lib.storage import qemu_locks

    def no_lock_service(fd, cmd, lock_type, byte):
        raise OSError(errno.ENOLCK, "no locks available")

    prepared = _prepare(chain)
    monkeypatch.setattr(qemu_locks, "_flock", no_lock_service)

    _swap(chain, prepared)

    assert _same_view(chain["child"], chain["witness"])


@pytest.fixture
def damaged_chain(tmp_path, monkeypatch, request):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _qcow2_fabricate as fab

    base = str(tmp_path / "base.qcow2")
    getattr(fab, f"fabricate_{request.param}_qcow2")(base)
    child = str(tmp_path / "child.qcow2")
    _run("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", child)
    _run("qemu-io", "-c", "write -P 0xcd 0 64k", child)
    witness = str(tmp_path / "witness.qcow2")
    _run("qemu-img", "convert", "-U", "-O", "qcow2", child, witness)
    monkeypatch.setattr(task, "_dependent_candidates", lambda: [base, child])
    monkeypatch.setattr(task, "_redis_connection", lambda: None)
    return {"base": base, "child": child, "witness": witness, "dir": tmp_path}


def _check(path):
    from storage_lib import qcow

    return qcow.qemu_img_check_report(path)


@pytest.mark.parametrize(
    "damaged_chain, change",
    [("leaky", "repair_leaks"), ("leaky", "repair_all"), ("corrupt", "repair_all")],
    indirect=["damaged_chain"],
)
def test_a_damaged_base_is_repaired_on_its_copy_and_swapped_in(damaged_chain, change):
    before = _digest(damaged_chain["base"])
    assert (
        not _check(damaged_chain["base"])["ok"]
        or _check(damaged_chain["base"])["leaks"]
    )

    prepared = _prepare(damaged_chain, change)

    assert _digest(damaged_chain["base"]) == before
    clean = _check(prepared["copy_path"])
    assert clean["ok"] and not clean["leaks"]
    _swap(damaged_chain, prepared)
    after = _check(damaged_chain["base"])
    assert after["ok"] and not after["leaks"]
    assert _same_view(damaged_chain["child"], damaged_chain["witness"])


@pytest.mark.parametrize("damaged_chain", ["corrupt"], indirect=True)
def test_a_leak_repair_cannot_stand_in_for_a_corrupt_base(damaged_chain):
    before = _digest(damaged_chain["base"])

    with pytest.raises(RuntimeError, match=BASE_CHANGE_UNVERIFIED):
        _prepare(damaged_chain, "repair_leaks")

    assert _digest(damaged_chain["base"]) == before
    assert not os.path.exists(task.pending_copy_path(damaged_chain["base"]))
