# SPDX-License-Identifier: AGPL-3.0-or-later

"""No storage task writes, replaces, moves or deletes a file another qcow2 reads through."""

import ast
import hashlib
import subprocess
from pathlib import Path

import pytest
from isardvdi_storage import task

_SOURCE = Path(task.__file__)
_GUARD = "_refuse_if_base"

#: tasks that write, replace, move or delete a file named in their arguments
WRITERS = {
    "move",
    "move_delete",
    "delete",
    "qemu_img_check_repair",
    "convert",
    "virt_win_reg",
    "resize",
    "sparsify",
    "dig_holes",
    "swap_base",
    "disconnect",
    "download_url",
    "download_url_for_domain",
}

#: tasks that only read files
READERS = {
    "qemu_img_info",
    "reconcile_pool",
    "qemu_img_info_backing_chain",
    "check_media_existence",
    "check_backing_filename",
    "storage_check",
    "migration_verify_destination",
    "pool_free_space",
    "scan_backing_index",
    "backing_dependents",
    "migration_verify_destination_absent",
    "find",
    "zero_scan",
    "warm_backing_index",
}

#: tasks that touch a file but never change what its descendants read
EXEMPT = {
    "create": "returns before qemu-img when the path exists; it only makes new files",
    "rebase": "rewrites only the backing link of a copy (migration, stale pointer); -u keeps the content",
    "touch": "updates only the file's times",
    "prepare_base_change": "only reads the base; writes a new hidden copy beside it",
    "discard_base_copy": "removes only the hidden copy beside a base, never the base",
}

#: public helpers the tasks above call; never enqueued on their own
HELPERS = {
    "extract_progress_from_qemu_img_convert_output",
    "extract_progress_from_rsync_output",
    "run_with_progress",
    "task_heartbeat",
    "copy_disk_file",
    "pending_copy_path",
    "qemu_img_compare",
}


def _public_functions():
    tree = ast.parse(_SOURCE.read_text())
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")
    }


def _calls(node, name):
    return any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == name
        for n in ast.walk(node)
    )


FUNCTIONS = _public_functions()


def test_every_task_is_classified():
    known = WRITERS | READERS | set(EXEMPT) | HELPERS
    unclassified = sorted(set(FUNCTIONS) - known)
    assert not unclassified, (
        f"tasks with no classification: {unclassified}. A task that writes, "
        f"replaces, moves or deletes a file must call {_GUARD} and go in WRITERS."
    )
    stale = sorted(known - set(FUNCTIONS))
    assert not stale, f"classified names that are not in task.py: {stale}"


def test_the_classes_do_not_overlap():
    groups = [WRITERS, READERS, set(EXEMPT), HELPERS]
    for i, a in enumerate(groups):
        for b in groups[i + 1 :]:
            assert not a & b, a & b


@pytest.mark.parametrize("name", sorted(WRITERS))
def test_a_writer_calls_the_guard(name):
    assert _calls(FUNCTIONS[name], _GUARD), f"{name} never calls {_GUARD}"


@pytest.mark.parametrize("name", sorted(READERS | set(EXEMPT) | HELPERS))
def test_a_non_writer_does_not_pretend(name):
    """A reader that calls the guard is either misclassified or pays a scan for nothing."""
    assert not _calls(
        FUNCTIONS[name], _GUARD
    ), f"{name} calls {_GUARD}: is it a writer?"


def _mk(path, backing=None, size="64M"):
    cmd = ["qemu-img", "create", "-q", "-f", "qcow2"]
    if backing is not None:
        cmd += ["-b", str(backing), "-F", "qcow2"]
    cmd += [str(path), size]
    subprocess.run(cmd, check=True, capture_output=True)
    return str(path)


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _chain_opens(path):
    return (
        subprocess.run(
            ["qemu-img", "info", "-U", "--backing-chain", path], capture_output=True
        ).returncode
        == 0
    )


@pytest.fixture
def chain(tmp_path, monkeypatch):
    base = _mk(tmp_path / "base.qcow2")
    child = _mk(tmp_path / "child.qcow2", backing=base)
    other = _mk(tmp_path / "other.qcow2")
    monkeypatch.setattr(task, "_dependent_candidates", lambda: [base, child, other])
    monkeypatch.setattr(task, "_redis_connection", lambda: None)
    return {"base": base, "child": child, "other": other, "dir": tmp_path}


_REG = "Windows Registry Editor Version 5.00\r\n"

#: one call per writer, aimed at the base (as the file written over, for the
#: tasks whose target is a destination)
ON_BASE = {
    "move": lambda c, g: task.move(c["base"], str(c["dir"] / "moved.qcow2"), "mv"),
    "move onto": lambda c, g: task.move(
        c["other"], c["base"], "rsync", remove_source_file=False
    ),
    "move_delete": lambda c, g: task.move_delete(c["base"]),
    "delete": lambda c, g: task.delete(c["base"]),
    "qemu_img_check_repair": lambda c, g: task.qemu_img_check_repair(
        c["base"], "leaks"
    ),
    "convert": lambda c, g: task.convert(
        c["other"], c["base"], "qcow2", False, min_free_bytes=0, **g
    ),
    "virt_win_reg": lambda c, g: task.virt_win_reg(c["base"], _REG),
    "resize": lambda c, g: task.resize(c["base"], 1),
    "sparsify": lambda c, g: task.sparsify(c["base"]),
    "dig_holes": lambda c, g: task.dig_holes(c["base"]),
    "swap_base": lambda c, g: task.swap_base(
        c["base"], task.pending_copy_path(c["base"]), {}, {}, []
    ),
    "disconnect": lambda c, g: task.disconnect(c["base"], min_free_bytes=0, **g),
    "download_url": lambda c, g: task.download_url(
        "m-1", "http://127.0.0.1:9/x.iso", c["base"]
    ),
    "download_url_for_domain": lambda c, g: task.download_url_for_domain(
        "d-1", "s-1", "http://127.0.0.1:9/x.qcow2", c["base"]
    ),
}


def test_every_writer_has_a_case_on_a_base():
    covered = {k.split()[0] for k in ON_BASE}
    assert covered == WRITERS, sorted(WRITERS ^ covered)


@pytest.mark.parametrize("case", sorted(ON_BASE))
def test_a_writer_refuses_a_base_and_leaves_it_as_it_was(case, chain, geo):
    before = _digest(chain["base"])

    with pytest.raises(task.BackingInUseError):
        ON_BASE[case](chain, geo)

    assert Path(chain["base"]).is_file()
    assert _digest(chain["base"]) == before
    assert _chain_opens(chain["child"])


#: the same writers on a disk nothing reads through, where the guard must stay out
ON_LEAF = {
    "move": lambda c, g: task.move(c["child"], str(c["dir"] / "moved.qcow2"), "mv"),
    "move_delete": lambda c, g: task.move_delete(c["child"]),
    "delete": lambda c, g: task.delete(c["child"]),
    "qemu_img_check_repair": lambda c, g: task.qemu_img_check_repair(
        c["child"], "leaks"
    ),
    "resize": lambda c, g: task.resize(c["child"], 1),
    "disconnect": lambda c, g: task.disconnect(c["child"], min_free_bytes=0, **g),
}


@pytest.mark.parametrize("case", sorted(ON_LEAF))
def test_a_writer_on_a_leaf_is_not_refused(case, chain, geo):
    ON_LEAF[case](chain, geo)
    assert _chain_opens(chain["base"])


#: writers the enqueuer marks ``desktop_disk`` when the file is a desktop's own disk
ON_OWN_DISK = WRITERS - {
    "convert",
    "download_url",
    "download_url_for_domain",
    "swap_base",
}


def _guard_keywords(node):
    return {
        kw.arg
        for n in ast.walk(node)
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == _GUARD
        for kw in n.keywords
    }


@pytest.mark.parametrize("name", sorted(ON_OWN_DISK))
def test_a_writer_hands_the_desktop_mark_to_the_guard(name):
    node = FUNCTIONS[name]
    assert "desktop_disk" in [a.arg for a in node.args.args + node.args.kwonlyargs]
    assert "desktop_disk" in _guard_keywords(node), name


def test_a_desktop_disk_is_written_without_reading_any_header(chain, monkeypatch):
    def _no_scan(*a, **k):
        raise AssertionError("the guard scanned a desktop disk")

    monkeypatch.setattr(task, "_on_disk_dependents", _no_scan)
    task.resize(chain["base"], 1, desktop_disk=True)
    task.delete(chain["base"], desktop_disk=True)
    assert not Path(chain["base"]).exists()


def test_a_junk_file_does_not_block_a_write(tmp_path, monkeypatch):
    base = _mk(tmp_path / "base.qcow2")
    junk = tmp_path / "junk.qcow2"
    junk.write_bytes(b"0123456789ab")
    monkeypatch.setattr(task, "_dependent_candidates", lambda: [base, str(junk)])
    monkeypatch.setattr(task, "_redis_connection", lambda: None)
    task.resize(base, 1)
    task.delete(base)
    assert not Path(base).exists()


def test_a_file_that_cannot_be_read_still_blocks_a_base(tmp_path, monkeypatch):
    base = _mk(tmp_path / "base.qcow2")
    (tmp_path / "unreadable.qcow2").mkdir()
    monkeypatch.setattr(
        task,
        "_dependent_candidates",
        lambda: [base, str(tmp_path / "unreadable.qcow2")],
    )
    monkeypatch.setattr(task, "_redis_connection", lambda: None)
    with pytest.raises(task.BackingInUseError):
        task.resize(base, 1)


def test_a_child_reading_another_copy_with_the_same_id_does_not_pin_this_one(
    tmp_path, monkeypatch
):
    """A backing that names an existing file is matched by path, not by the id it shares with a migrated copy."""
    uid = "0e0e0e0e-1111-2222-3333-444444444444"
    (tmp_path / "src").mkdir()
    (tmp_path / "dst").mkdir()
    src = _mk(tmp_path / "src" / f"{uid}.qcow2")
    dst = _mk(tmp_path / "dst" / f"{uid}.qcow2")
    child = _mk(tmp_path / "dst" / "child.qcow2", backing=dst)
    monkeypatch.setattr(task, "_dependent_candidates", lambda: [src, dst, child])
    monkeypatch.setattr(task, "_redis_connection", lambda: None)

    task.delete(src)

    assert not Path(src).exists()
    with pytest.raises(task.BackingInUseError):
        task.delete(dst)


#: tasks that add, remove or repoint a qcow2, and so drop the cached guard index
CHANGES_BACKING = {
    "create",
    "move",
    "move_delete",
    "delete",
    "convert",
    "download_url",
    "download_url_for_domain",
    "disconnect",
    "rebase",
}


def _decorated(node, name):
    return any(getattr(d, "id", None) == name for d in node.decorator_list)


@pytest.mark.parametrize("name", sorted(CHANGES_BACKING))
def test_a_task_that_changes_the_set_drops_the_cached_index(name):
    assert _decorated(FUNCTIONS[name], "_changes_backing"), name


@pytest.mark.parametrize("name", sorted(set(FUNCTIONS) - CHANGES_BACKING))
def test_only_those_tasks_drop_it(name):
    assert not _decorated(FUNCTIONS[name], "_changes_backing"), name


class _FakeRedis:
    def __init__(self):
        self.kv, self.h = {}, {}

    def get(self, key):
        return self.kv.get(key)

    def set(self, key, value, ex=None):
        self.kv[key] = value.encode() if isinstance(value, str) else value

    def incr(self, key):
        self.kv[key] = str(int(self.kv.get(key) or 0) + 1).encode()

    def hgetall(self, key):
        return dict(self.h.get(key, {}))

    def hmget(self, key, fields):
        return [self.h.get(key, {}).get(f) for f in fields]

    def hset(self, key, mapping=None, **kw):
        self.h.setdefault(key, {}).update(mapping or {})

    def expire(self, key, ttl):
        return True

    def hdel(self, key, *fields):
        for f in fields:
            self.h.get(key, {}).pop(f, None)


@pytest.fixture
def cached(tmp_path, monkeypatch):
    base = _mk(tmp_path / "base.qcow2")
    files = [base]
    scans = []

    def _candidates():
        scans.append(1)
        return list(files)

    monkeypatch.setattr(task, "_dependent_candidates", _candidates)
    monkeypatch.setattr(task, "_qcow2_listing", lambda: list(files))
    redis = _FakeRedis()
    monkeypatch.setattr(task, "_redis_connection", lambda: redis)
    return {"base": base, "files": files, "scans": scans, "dir": tmp_path}


def test_the_index_is_built_once_while_nothing_changes(cached, geo):
    task.resize(cached["base"], 1)
    task.resize(cached["base"], 1)
    assert len(cached["scans"]) == 1


def test_a_child_the_worker_creates_is_seen_at_once(cached, geo):
    task.resize(cached["base"], 1)
    child = str(cached["dir"] / "child.qcow2")
    cached["files"].append(child)
    task.create(child, "qcow2", parent_path=cached["base"], parent_type="qcow2", **geo)
    before = _digest(cached["base"])
    with pytest.raises(task.BackingInUseError):
        task.resize(cached["base"], 1)
    assert _digest(cached["base"]) == before
    assert len(cached["scans"]) == 2


def test_a_child_made_outside_the_worker_is_seen_at_once(cached):
    task.resize(cached["base"], 1)
    cached["files"].append(_mk(cached["dir"] / "child.qcow2", backing=cached["base"]))
    before = _digest(cached["base"])
    with pytest.raises(task.BackingInUseError):
        task.resize(cached["base"], 1)
    assert _digest(cached["base"]) == before


def test_the_listing_skips_deleted_disks_like_the_candidates(tmp_path, monkeypatch):
    import storage_lib.scanning as scanning

    root = tmp_path / "isard"
    for rel in (
        "groups/a.qcow2",
        "groups/deleted/b.qcow2",
        "volatile/to_delete/c.qcow2",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"")
    real_join = task.join
    monkeypatch.setattr(
        task,
        "join",
        lambda a, *b: real_join(str(root), *b) if a == "/isard" else real_join(a, *b),
    )
    monkeypatch.setattr(scanning, "ISARD_DIRS", ["groups", "volatile"])
    assert task._qcow2_listing() == [str(root / "groups/a.qcow2")]


def test_a_failed_task_drops_the_index_too(cached, geo):
    task.resize(cached["base"], 1)
    with pytest.raises(Exception):
        task.move(str(cached["dir"] / "absent.qcow2"), "/nowhere.qcow2", "mv")
    task.resize(cached["base"], 1)
    assert len(cached["scans"]) == 2


def test_the_refusal_names_what_the_file_is(chain):
    with pytest.raises(task.BackingInUseError) as excinfo:
        task.resize(chain["base"], 1)
    assert "is the backing file of 1 disk(s)" in str(excinfo.value)


def test_warming_reads_every_header_so_the_first_guard_reads_none(cached, monkeypatch):
    from isardvdi_common.lib.storage import dependents as dep

    child = _mk(cached["dir"] / "child.qcow2", backing=cached["base"])
    cached["files"].append(child)
    reads = []
    real_read = dep.read_backing
    monkeypatch.setattr(
        dep, "read_backing", lambda path, *a, **k: reads.append(path) or real_read(path)
    )

    assert task.warm_backing_index()["files"] == 2
    assert len(reads) == 2
    task._redis_connection().kv.pop(task.GUARD_INDEX_KEY)
    with pytest.raises(task.BackingInUseError):
        task.resize(cached["base"], 1)
    assert len(reads) == 2
