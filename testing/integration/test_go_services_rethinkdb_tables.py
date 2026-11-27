# SPDX-License-Identifier: AGPL-3.0-or-later

"""With permissions granted table by table, each Go service runs its real queries and reads no table of another."""

from __future__ import annotations

import uuid

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers import go_services
from .helpers.client import IsardClient, auth_login

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402
from rethinkdb.errors import ReqlPermissionError  # noqa: E402

BASTION_HTTP_PORT = 1313


@pytest.fixture
def started():
    names = []
    yield names
    for name in names:
        go_services.remove(name)


@pytest.mark.real
def test_the_stack_grants_the_services_their_tables_one_by_one():
    mode = go_services.env("isard-db").get("RETHINKDB_PERMISSIONS", "table")

    assert mode == "table"


@pytest.mark.real
def test_authentication_logs_a_local_user_in(admin_credentials):
    user, password, category = admin_credentials

    token = auth_login(IsardClient().auth_url, user, password, category, "form")

    assert token.count(".") == 2


@pytest.mark.real
def test_the_bastion_looks_a_target_up_by_its_domain(started):
    name = go_services.start(
        "isard-bastion",
        {
            **go_services.stack_credential("isard-bastion"),
            "BASTION_LOG_LEVEL": "debug",
        },
    )
    started.append(name)
    go_services.wait_for_line(name, "listening for HTTP connections")

    with go_services.connect(name, BASTION_HTTP_PORT) as conn:
        conn.sendall(
            f"GET / HTTP/1.1\r\nHost: {uuid.uuid4().hex}.go-tables.invalid\r\n\r\n".encode()
        )
        go_services.wait_for_line(name, "target not found by domain")

    assert "load target from the DB" not in go_services.logs(name)


@pytest.mark.real
def test_the_orchestrator_reads_its_configuration(started):
    name = go_services.start(
        "isard-orchestrator", go_services.stack_credential("isard-orchestrator")
    )
    started.append(name)

    go_services.wait_for_line(name, go_services.ORCHESTRATOR_CYCLE)

    assert "reload configuration" not in go_services.logs(name)


@pytest.mark.real
@pytest.mark.parametrize(
    ("container", "table"),
    [
        pytest.param("isard-orchestrator", "domains", id="orchestrator-domains"),
        pytest.param("isard-orchestrator", "users", id="orchestrator-users"),
        pytest.param("isard-bastion", "secrets", id="bastion-secrets"),
        pytest.param("isard-authentication", "domains", id="authentication-domains"),
    ],
)
def test_a_go_service_cannot_read_a_table_that_is_not_its_own(container, table):
    prefix, user = go_services.GO[container]
    password = go_services.stack_credential(container)[f"{prefix}_DB_PWD"]
    query = r.db("isard").table(table).count()

    with r.connect(**rethink_connect_kwargs(user=user, password=password)) as conn:
        with pytest.raises(ReqlPermissionError, match="read"):
            query.run(conn)
