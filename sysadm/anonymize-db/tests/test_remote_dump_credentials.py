"""The remote dump logs in to the source isard-db as admin when the database asks for it."""

from __future__ import annotations

import io
import shutil
import subprocess
import tarfile

import pytest
from anonymize_db import dump

REAL_RUN = subprocess.run


def _archive():
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        info = tarfile.TarInfo("dump/isard/users.json")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"[]"))
    return data.getvalue()


@pytest.fixture
def remote(monkeypatch):
    commands = []

    def run(cmd, stdout=None, stderr=None, **kwargs):
        commands.append(cmd[-1])
        if stdout is not None and hasattr(stdout, "write"):
            stdout.write(_archive())
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(dump, "_remote_container_free_kb", lambda *a, **k: 1 << 40)
    monkeypatch.setattr(dump.subprocess, "run", run)
    return commands


def _container_script(inner):
    return inner.split(" sh -c ", 1)[1].split("' ", 1)[0].strip("'")


def test_the_dump_uses_the_credentialed_wrapper_when_the_container_has_it(
    remote, tmp_path
):
    dump.rethinkdb_dump_remote_docker("user@host", 22, tmp_path / "out.tar.gz")

    [inner] = remote
    assert "isard-db-dump" in inner


@pytest.mark.parametrize("has_wrapper", [True, False])
def test_the_container_script_picks_the_wrapper_only_when_present(
    remote, tmp_path, has_wrapper
):
    if shutil.which("sh") is None:
        pytest.skip("needs sh")
    dump.rethinkdb_dump_remote_docker("user@host", 22, tmp_path / "out.tar.gz")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in (
        ("isard-db-dump", "rethinkdb-dump") if has_wrapper else ("rethinkdb-dump",)
    ):
        (bindir / name).write_text(f'#!/bin/sh\necho {name} "$@"\n')
        (bindir / name).chmod(0o755)

    done = REAL_RUN(
        ["sh", "-c", _container_script(remote[0]), "dump", "-f", "/data/x.tar.gz"],
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
    )

    expected = "isard-db-dump" if has_wrapper else "rethinkdb-dump"
    assert done.stdout.strip() == f"{expected} -f /data/x.tar.gz"
