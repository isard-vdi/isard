# SPDX-License-Identifier: AGPL-3.0-or-later

"""The operator tools refuse to write a file a qcow2 reads through, or one they cannot judge."""

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

UTILS = Path(__file__).resolve().parents[1] / "utils"
#: the scripts are bash, which the storage image ships and a test runner may not
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
sys.path.insert(0, str(UTILS))

from storage_lib import backing_guard  # noqa: E402


def _mk(path, backing=None):
    cmd = ["qemu-img", "create", "-f", "qcow2"]
    if backing is not None:
        cmd += ["-b", str(backing), "-F", "qcow2"]
    subprocess.run(cmd + [str(path), "16M"], check=True, capture_output=True)
    return str(path)


@pytest.fixture
def pool(tmp_path):
    (tmp_path / "groups").mkdir()
    return tmp_path


def _env(root):
    return {**os.environ, "BACKING_GUARD_ROOT": str(root), "PYTHONPATH": str(UTILS)}


def _run(args, root):
    return subprocess.run(args, env=_env(root), capture_output=True, text=True)


class TestHelper:
    def test_refuses_a_base_with_a_child(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "child.qcow2", base)
        assert "backing file of 1" in backing_guard.refusal(base, base_path=str(pool))

    def test_refuses_a_base_through_a_grandchild(self, pool):
        base = _mk(pool / "groups" / "a.qcow2")
        mid = _mk(pool / "groups" / "b.qcow2", base)
        _mk(pool / "groups" / "c.qcow2", mid)
        assert "backing file of 2" in backing_guard.refusal(base, base_path=str(pool))

    def test_a_leaf_is_free(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        leaf = _mk(pool / "groups" / "leaf.qcow2", base)
        assert backing_guard.refusal(leaf, base_path=str(pool)) is None

    def test_an_unreadable_candidate_refuses(self, pool, monkeypatch):
        leaf = _mk(pool / "groups" / "leaf.qcow2")
        broken = _mk(pool / "groups" / "broken.qcow2")
        real = backing_guard.build_backing_index

        def _unreadable(paths):
            index = real(paths)
            index[broken].update(readable=False, qcow2=True)
            return index

        monkeypatch.setattr(backing_guard, "build_backing_index", _unreadable)
        assert "could not be read" in backing_guard.refusal(leaf, base_path=str(pool))
        assert backing_guard.bases_among([leaf], str(pool)) == ([], [broken])

    def test_a_file_with_no_qcow2_header_does_not_refuse(self, pool):
        leaf = _mk(pool / "groups" / "leaf.qcow2")
        (pool / "groups" / "junk.qcow2").write_bytes(b"0123456789ab")
        assert backing_guard.refusal(leaf, base_path=str(pool)) is None
        assert backing_guard.bases_among([leaf], str(pool)) == ([], [])

    def test_an_index_failure_refuses(self, pool, monkeypatch):
        leaf = _mk(pool / "groups" / "leaf.qcow2")

        def boom(*a, **k):
            raise RuntimeError("no index")

        monkeypatch.setattr(backing_guard, "build_backing_index", boom)
        assert "cannot build" in backing_guard.refusal(leaf, base_path=str(pool))

    def test_files_to_move_together_cover_each_other(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        child = _mk(pool / "groups" / "child.qcow2", base)
        assert backing_guard.refusals([base], base_path=str(pool))
        assert not backing_guard.refusals(
            [base, child], covered_paths=[base, child], base_path=str(pool)
        )


class TestCli:
    def test_exit_codes(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        leaf = _mk(pool / "groups" / "leaf.qcow2", base)
        cmd = [sys.executable, "-m", "storage_lib.backing_guard", "--root", str(pool)]
        assert _run(cmd + [leaf], pool).returncode == 0
        r = _run(cmd + [base], pool)
        assert r.returncode == 3 and "refusing" in r.stderr

    def test_storage_backs_subcommand(self, pool):
        pytest.importorskip("isardvdi_apiv4_client.client")
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "leaf.qcow2", base)
        r = _run(
            [
                sys.executable,
                str(UTILS / "storage"),
                "backs",
                "--root",
                str(pool),
                base,
            ],
            pool,
        )
        assert r.returncode == 3, r.stderr


@needs_bash
class TestRepairQcow2:
    def _repair(self, path, root, *flags):
        return _run(["bash", str(UTILS / "repair-qcow2"), *flags, path], root)

    def test_refuses_a_base(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "child.qcow2", base)
        r = self._repair(base, pool)
        assert r.returncode == 3, r.stderr
        assert "Refusing" in r.stderr

    def test_a_junk_file_in_the_pool_does_not_refuse(self, pool):
        leaf = _mk(pool / "groups" / "leaf.qcow2")
        (pool / "groups" / "junk.qcow2").write_bytes(b"0123456789ab")
        assert self._repair(leaf, pool).returncode != 3

    def test_a_leaf_gets_past_the_guard(self, pool):
        leaf = _mk(pool / "groups" / "leaf.qcow2")
        assert self._repair(leaf, pool).returncode != 3

    def test_dry_run_writes_nothing_so_it_is_not_refused(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "child.qcow2", base)
        assert self._repair(base, pool, "--dry-run").returncode != 3


@needs_bash
class TestSparsify:
    def _set(self, pool, files):
        script = (
            f'source "{UTILS}/sparsify"; BACKING_FILES_FILE=$(mktemp); '
            'build_backing_file_set "$1"; rc=$?; echo "rc=$rc"; cat "$BACKING_FILES_FILE"'
        )
        r = _run(["bash", "-c", script, "_", "\n".join(files)], pool)
        return r.stdout.splitlines()

    def test_lists_the_base_and_not_the_leaf(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        leaf = _mk(pool / "groups" / "leaf.qcow2", base)
        assert self._set(pool, [base, leaf]) == ["rc=0", base]

    def test_a_junk_file_is_not_a_disk(self, pool):
        base = _mk(pool / "groups" / "base.qcow2")
        leaf = _mk(pool / "groups" / "leaf.qcow2", base)
        junk = pool / "groups" / "junk.qcow2"
        junk.write_bytes(b"junk")
        assert self._set(pool, [str(junk), base, leaf]) == ["rc=0", base]


def _load_storage_cli():
    loader = importlib.machinery.SourceFileLoader("storage_cli", str(UTILS / "storage"))
    spec = importlib.util.spec_from_loader("storage_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestStorageCleanupMove:
    def test_move_refuses_a_base_and_keeps_it(self, pool, monkeypatch):
        pytest.importorskip("isardvdi_apiv4_client.client")
        cli = _load_storage_cli()
        monkeypatch.setattr(cli, "TO_DELETE_DIR", str(pool / "to_delete"))
        monkeypatch.setattr(
            backing_guard,
            "pool_candidates",
            lambda base_path="/isard": [
                str(p) for p in (pool / "groups").glob("*.qcow2")
            ],
        )
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "child.qcow2", base)
        lone = _mk(pool / "groups" / "lone.qcow2")
        out = pool / "out"
        out.mkdir()
        cli._move_deletable_files({"deletable_orphans": [base, lone]}, out)
        assert os.path.exists(base)
        assert not os.path.exists(lone)
        assert "backing file of" in (out / "move_failures.txt").read_text()

    def test_compress_and_sparsify_refuse_a_base(self, pool, monkeypatch):
        from storage_lib import qcow

        monkeypatch.setattr(
            backing_guard,
            "pool_candidates",
            lambda base_path="/isard": [
                str(p) for p in (pool / "groups").glob("*.qcow2")
            ],
        )
        base = _mk(pool / "groups" / "base.qcow2")
        _mk(pool / "groups" / "child.qcow2", base)
        ok, _, err = qcow.compress_file(base, "cluster_size=64k")
        assert not ok and "refusing" in err
        ok, _, err = qcow.sparsify_file(base)
        assert not ok and "refusing" in err


@pytest.mark.parametrize("script", ["repair-qcow2", "sparsify"])
def test_the_scripts_keep_the_callers_pythonpath(script):
    """Replacing it would import the image's own copy of the common library instead of the deployed one."""
    text = (Path(__file__).resolve().parents[1] / "utils" / script).read_text()
    assert "${PYTHONPATH:+:$PYTHONPATH}" in text
    assert 'PYTHONPATH="$UTILS_DIR" ' not in text
    assert 'PYTHONPATH="$SPARSIFY_UTILS_DIR" ' not in text
