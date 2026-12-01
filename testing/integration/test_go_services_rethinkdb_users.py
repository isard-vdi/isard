# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Go services connect to the stack's database as their own user, and say who when they cannot."""

from __future__ import annotations

import uuid

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers import go_services

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402
from rethinkdb.errors import ReqlAuthError  # noqa: E402


@pytest.fixture
def started():
    names = []
    yield names
    for name in names:
        go_services.remove(name)


@pytest.fixture(params=sorted(go_services.GO))
def service(request, started):
    """A Go service connected as its own user: the deployed one, or its image started with the stack's credential."""
    container = request.param
    prefix, user = go_services.GO[container]
    if go_services.inspect(container):
        return container, prefix, user
    name = go_services.start(container, go_services.stack_credential(container))
    started.append(name)
    go_services.wait_for_line(name, go_services.ORCHESTRATOR_CYCLE)
    return name, prefix, user


@pytest.mark.real
def test_the_database_refuses_the_admin_without_a_password():
    kwargs = rethink_connect_kwargs(user="admin", password="")

    with pytest.raises(ReqlAuthError):
        r.connect(**kwargs)


@pytest.mark.real
def test_a_go_service_is_running_and_healthy(service):
    name, _, _ = service

    state = go_services.inspect(name)["State"]

    assert state["Running"], go_services.logs(name)[-2000:]
    assert state.get("Health", {}).get("Status", "healthy") == "healthy"


@pytest.mark.real
def test_a_go_service_is_given_its_own_user(service):
    name, prefix, user = service

    variables = go_services.env(name)

    assert variables[f"{prefix}_DB_USR"] == user


@pytest.mark.real
def test_a_go_service_is_not_given_the_admin_password(service):
    name, prefix, _ = service

    variables = go_services.env(name)

    assert (
        variables[f"{prefix}_DB_PWD"]
        != go_services.env("isard-db")["RETHINKDB_ADMIN_PASSWORD"]
    )


@pytest.mark.real
def test_the_credential_of_a_go_service_authenticates_as_its_user(service):
    name, prefix, user = service
    password = go_services.env(name)[f"{prefix}_DB_PWD"]

    conn = r.connect(**rethink_connect_kwargs(user=user, password=password))

    conn.close()


@pytest.mark.real
def test_a_go_service_logs_no_failed_connection(service):
    name, _, _ = service

    logs = go_services.logs(name)

    assert "Wrong password" not in logs
    assert "connect to the DB" not in logs


@pytest.mark.real
@pytest.mark.parametrize("container", sorted(go_services.GO))
def test_a_go_service_stops_naming_its_user_when_its_password_is_wrong(
    container, started
):
    prefix, user = go_services.GO[container]
    wrong = f"not-the-password-{uuid.uuid4().hex}"
    name = go_services.start(
        container, {f"{prefix}_DB_USR": user, f"{prefix}_DB_PWD": wrong}
    )
    started.append(name)

    exit_code = go_services.wait_for_exit(name)
    logs = go_services.logs(name)

    assert exit_code != 0, logs[-2000:]
    assert "Wrong password" in logs
    assert user in logs, logs[-2000:]
    assert wrong not in logs
