# SPDX-License-Identifier: AGPL-3.0-or-later

"""Through the monitor gate each user does its own job and nothing else."""

from __future__ import annotations

import base64
import shutil
import socket
import subprocess

import pytest
import requests
import websocket

pytestmark = pytest.mark.real

GATE = "isard-monitor-gate"
URL = f"http://{GATE}:8427"
ROLES = {"writer": "WRITE", "reader": "READ", "backup": "BACKUP"}


def _gate_env(name: str) -> str:
    return subprocess.run(
        ["docker", "exec", GATE, "printenv", name],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


@pytest.fixture(scope="module")
def users() -> dict[str, tuple[str, str]]:
    if shutil.which("docker") is None:
        pytest.skip("needs the docker CLI to read the gate credentials")
    if subprocess.run(["docker", "inspect", GATE], capture_output=True).returncode:
        pytest.skip("this stack runs no monitor")
    return {
        role: (_gate_env(f"MONITOR_{name}_USER"), _gate_env(f"MONITOR_{name}_PASSWORD"))
        for role, name in ROLES.items()
    }


@pytest.fixture(scope="module")
def consulta(users) -> tuple[str, str]:
    """The user for people; kept apart so a gate without it fails only its own tests."""
    found = [
        subprocess.run(
            ["docker", "exec", GATE, "printenv", name],
            capture_output=True,
            text=True,
            timeout=30,
        )
        for name in ("MONITOR_CONSULTA_USER", "MONITOR_CONSULTA_PASSWORD")
    ]
    return tuple(done.stdout.strip() if done.returncode == 0 else "" for done in found)


NO_CONSULTA = "the gate has no MONITOR_CONSULTA_USER or MONITOR_CONSULTA_PASSWORD"


def _status(method: str, path: str, auth=None, **kwargs) -> int:
    return requests.request(
        method, URL + path, auth=auth, timeout=30, **kwargs
    ).status_code


def test_the_reader_queries_both_backends(users):
    assert _status("GET", "/api/v1/query?query=up", users["reader"]) == 200
    assert _status("GET", "/loki/api/v1/labels", users["reader"]) == 200


def test_consulta_queries_victoriametrics(consulta):
    assert all(consulta), NO_CONSULTA
    assert _status("GET", "/api/v1/query", consulta, params={"query": "up"}) == 200


def test_consulta_queries_a_range_of_loki(consulta):
    assert all(consulta), NO_CONSULTA
    assert (
        _status(
            "GET",
            "/loki/api/v1/query_range",
            consulta,
            params={"query": '{job=~".+"}', "limit": "1", "since": "1h"},
        )
        == 200
    )


def test_consulta_opens_the_victoriametrics_ui(consulta):
    assert all(consulta), NO_CONSULTA
    page = requests.get(URL + "/vmui/", auth=consulta, timeout=30)

    assert page.status_code == 200
    assert "text/html" in page.headers.get("Content-Type", "")


def test_consulta_cannot_write(consulta):
    assert all(consulta), NO_CONSULTA
    assert _status("POST", "/api/v1/write", consulta) == 403
    assert _status("POST", "/loki/api/v1/push", consulta) == 403


def test_consulta_neither_deletes_nor_backs_up(consulta):
    assert all(consulta), NO_CONSULTA
    assert (
        _status("POST", "/api/v1/admin/tsdb/delete_series?match[]=up", consulta) == 403
    )
    assert _status("POST", '/loki/api/v1/delete?query={job="none"}', consulta) == 403
    assert _status("POST", "/snapshot/create", consulta) == 403
    assert _status("POST", "/flush", consulta) == 403


def test_the_writer_cannot_read(users):
    assert _status("GET", "/api/v1/query?query=up", users["writer"]) == 403
    assert _status("GET", "/loki/api/v1/labels", users["writer"]) == 403


def test_the_reader_cannot_write(users):
    assert _status("POST", "/api/v1/write", users["reader"]) == 403
    assert _status("POST", "/loki/api/v1/push", users["reader"]) == 403


def test_nothing_happens_without_a_credential(users):
    assert _status("GET", "/api/v1/query?query=up") == 401
    assert _status("GET", "/loki/api/v1/labels") == 401


@pytest.mark.parametrize("role", ROLES)
def test_nobody_deletes(users, role):
    assert (
        _status("POST", "/api/v1/admin/tsdb/delete_series?match[]=up", users[role])
        == 403
    )
    assert _status("POST", '/loki/api/v1/delete?query={job="none"}', users[role]) == 403
    assert _status("GET", "/snapshot/delete_all", users[role]) == 403


def test_the_live_tail_opens_for_the_reader_only(users):
    def tail(role):
        token = base64.b64encode(":".join(users[role]).encode()).decode()
        return websocket.create_connection(
            f"ws://{GATE}:8427/loki/api/v1/tail?query=" + '{job="none"}',
            header=[f"Authorization: Basic {token}"],
            timeout=30,
        )

    tail("reader").close()
    with pytest.raises(websocket.WebSocketBadStatusException) as refused:
        tail("writer")
    assert refused.value.status_code == 403


@pytest.mark.parametrize(
    "backend", ["isard-loki:3100", "isard-victoriametrics:8428", "isard-vmalert:8880"]
)
def test_the_backends_are_out_of_reach_from_the_stack_network(backend):
    host, port = backend.split(":")
    with pytest.raises(OSError):
        socket.create_connection((host, int(port)), timeout=3).close()
