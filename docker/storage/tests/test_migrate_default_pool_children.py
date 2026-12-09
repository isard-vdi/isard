# SPDX-License-Identifier: AGPL-3.0-or-later

"""migrate-default-pool reads the headers again before it moves anything, as the migration does when it parks a disk."""

import importlib.machinery
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

UTILS = Path(__file__).resolve().parents[1] / "utils"
sys.path.insert(0, str(UTILS))


def _mk(path, backing=None):
    cmd = ["qemu-img", "create", "-q", "-f", "qcow2"]
    if backing is not None:
        cmd += ["-b", str(backing), "-F", "qcow2"]
    subprocess.run(cmd + [str(path), "16M"], check=True, capture_output=True)
    return str(path)


@pytest.fixture(scope="module")
def cli():
    pytest.importorskip("isardvdi_apiv4_client.client")
    loader = importlib.machinery.SourceFileLoader("storage_cli", str(UTILS / "storage"))
    spec = importlib.util.spec_from_loader("storage_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "groups").mkdir()
    (tmp_path / "templates").mkdir()
    base = _mk(tmp_path / "templates" / "base.qcow2")
    known = _mk(tmp_path / "groups" / "known.qcow2", base)
    return {"dir": tmp_path, "base": base, "known": known}


def test_a_child_with_a_row_is_rebased_so_it_does_not_stop_the_move(cli, tree):
    stray = cli._migrate_stray_children(
        [tree["base"]], {tree["base"], tree["known"]}, [tree["base"], tree["known"]]
    )
    assert stray == []


def test_a_header_only_child_stops_the_move(cli, tree):
    loose = _mk(tree["dir"] / "groups" / "loose.qcow2", tree["base"])
    stray = cli._migrate_stray_children(
        [tree["base"]],
        {tree["base"], tree["known"]},
        [tree["base"], tree["known"], loose],
    )
    assert stray == [loose]


def test_an_unreadable_candidate_stops_it_too(cli, tree):
    broken = tree["dir"] / "groups" / "broken.qcow2"
    broken.mkdir()
    stray = cli._migrate_stray_children(
        [tree["base"]],
        {tree["base"], tree["known"]},
        [tree["base"], tree["known"], str(broken)],
    )
    assert stray == [str(broken)]


def test_a_file_with_no_qcow2_header_does_not(cli, tree):
    junk = tree["dir"] / "groups" / "junk.qcow2"
    junk.write_bytes(b"not a qcow2")
    stray = cli._migrate_stray_children(
        [tree["base"]],
        {tree["base"], tree["known"]},
        [tree["base"], tree["known"], str(junk)],
    )
    assert stray == []


def test_a_child_reading_another_copy_with_the_same_id_does_not(cli, tmp_path):
    uid = "0e0e0e0e-1111-2222-3333-555555555555"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    src = _mk(tmp_path / "a" / f"{uid}.qcow2")
    other = _mk(tmp_path / "b" / f"{uid}.qcow2")
    child = _mk(tmp_path / "b" / "child.qcow2", other)
    assert cli._migrate_stray_children([src], {src}, [src, other, child]) == []


def test_the_run_stops_before_it_repoints_or_moves_anything(cli, monkeypatch):
    import storage_lib.db as db
    import storage_lib.qcow as qcow

    calls = []
    monkeypatch.setattr(
        db, "get_storage_pool", lambda conn, pid: {"mountpoint": "/isard"}
    )
    monkeypatch.setattr(
        db,
        "fetch_storages_for_migration",
        lambda conn: [
            {"id": "base", "directory_path": "/isard/templates", "type": "qcow2"}
        ],
    )
    monkeypatch.setattr(db, "fetch_media_for_migration", lambda conn: [])
    monkeypatch.setattr(
        db, "set_storage_pool_layout", lambda *a, **k: calls.append("repoint")
    )

    class _Conn:
        def __enter__(self):
            return object()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(db, "get_conn", lambda: _Conn())
    monkeypatch.setattr(qcow, "is_file_in_use", lambda path: (False, None))
    monkeypatch.setattr(cli, "_migrate_candidates", lambda: [])
    monkeypatch.setattr(
        cli,
        "_migrate_stray_children",
        lambda sources, known, candidates: ["/isard/volatile/loose.qcow2"],
    )
    monkeypatch.setattr(
        cli, "_migrate_move_file", lambda *a, **k: calls.append("move") or (True, None)
    )

    class _Args:
        leaf = "default"
        apply = True
        verify = False
        bwlimit = 0
        keep_source = False

    with pytest.raises(SystemExit):
        cli.cmd_migrate_default_pool(_Args())
    assert calls == []
