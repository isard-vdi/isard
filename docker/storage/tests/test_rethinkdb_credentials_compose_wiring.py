# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every RethinkDB client is wired with its own user; only isard-db knows the admin password."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PARTS = ROOT / "docker-compose-parts"

# part: (user it connects as, cfg key holding its password)
PYTHON = {
    "apiv4.yml": ("isard_apiv4", "RETHINKDB_APIV4_PASSWORD"),
    "engine.yml": ("isard_engine", "RETHINKDB_ENGINE_PASSWORD"),
    "webapp.yml": ("isard_webapp", "RETHINKDB_WEBAPP_PASSWORD"),
    "scheduler.yml": ("isard_scheduler", "RETHINKDB_SCHEDULER_PASSWORD"),
    "socketio.yml": ("isard_socketio", "RETHINKDB_SOCKETIO_PASSWORD"),
    "changefeed.yml": ("isard_changefeed", "RETHINKDB_CHANGEFEED_PASSWORD"),
    "change-handler.yml": ("isard_change_handler", "RETHINKDB_CHANGE_HANDLER_PASSWORD"),
    "vpn.yml": ("isard_vpn", "RETHINKDB_VPN_PASSWORD"),
    "storage.yml": ("isard_storage", "RETHINKDB_STORAGE_PASSWORD"),
    "backupninja.yml": ("isard_backup", "RETHINKDB_BACKUP_PASSWORD"),
}
GO = {
    "authentication.yml": ("AUTHENTICATION", "isard_authentication"),
    "bastion.yml": ("BASTION", "isard_bastion"),
    "infrastructure.yml": ("ORCHESTRATOR", "isard_orchestrator"),
}
SERVICE_KEYS = sorted(
    {key for _, key in PYTHON.values()}
    | {f"RETHINKDB_{prefix}_PASSWORD" for prefix, _ in GO.values()}
    | {"RETHINKDB_STATS_PASSWORD"}
)
# The read-only account for people: the database provisions it and no container connects with it
CONSULTA = "RETHINKDB_CONSULTA_PASSWORD"


def _text(part):
    return (PARTS / part).read_text(encoding="utf-8")


def _value(text, name):
    match = re.search(rf"^\s*-?\s*{name}\s*[:=]\s*(.*)$", text, re.M)
    return match and match.group(1).strip().strip('"')


@pytest.mark.parametrize("part", sorted(PYTHON))
def test_each_python_client_connects_as_its_own_user(part):
    user, key = PYTHON[part]
    text = _text(part)

    assert _value(text, "RETHINKDB_USER") == user
    assert _value(text, "RETHINKDB_PASSWORD") == f"${{{key}:-}}"


@pytest.mark.parametrize("part", sorted(GO))
def test_each_go_client_connects_as_its_own_user(part):
    prefix, user = GO[part]
    text = _text(part)

    assert _value(text, f"{prefix}_DB_USR") == f"${{{prefix}_DB_USR:-{user}}}"
    assert _value(text, f"{prefix}_DB_PWD") == (
        f"${{{prefix}_DB_PWD:-${{RETHINKDB_{prefix}_PASSWORD:-}}}}"
    )


def test_every_part_given_a_database_address_is_given_credentials():
    for part in sorted(p.name for p in PARTS.glob("*.yml")):
        text = _text(part)
        if re.search(r"^\s*-?\s*RETHINKDB_HOST\s*[:=]", text, re.M):
            assert _value(text, "RETHINKDB_PASSWORD"), part
        for prefix in re.findall(r"^\s*-?\s*(\w+)_DB_HOST\s*[:=]", text, re.M):
            assert _value(text, f"{prefix}_DB_PWD"), part


def test_the_exporter_reads_its_credential_from_the_environment():
    text = _text("db-stats.yml")

    assert _value(text, "DB_USERNAME") == "isard_stats"
    assert _value(text, "DB_PASSWORD") == "${RETHINKDB_STATS_PASSWORD:-}"
    assert "password" not in re.search(
        r"command:(.*?)(?=^\S|\Z)", text, re.M | re.S
    ).group(1)


def test_the_database_gets_the_admin_and_every_service_password():
    text = _text("db.yml")

    assert _value(text, "RETHINKDB_ADMIN_PASSWORD") == "${RETHINKDB_ADMIN_PASSWORD:-}"
    for key in SERVICE_KEYS + [CONSULTA]:
        assert _value(text, key) == f"${{{key}:-}}", key
    assert _value(text, "USAGE") == "${USAGE:-production}"


def test_only_the_database_knows_the_admin_password():
    holders = [
        p.name
        for p in PARTS.glob("*.yml")
        if "RETHINKDB_ADMIN_PASSWORD" in _text(p.name)
    ]

    assert holders == ["db.yml"]


def test_only_the_database_knows_the_consulta_password():
    holders = sorted(p.name for p in PARTS.glob("*.yml") if CONSULTA in _text(p.name))

    assert holders == ["db.yml"]


def test_no_service_is_given_another_service_password():
    for part, (_, key) in PYTHON.items():
        others = set(re.findall(r"RETHINKDB_[A-Z0-9_]+_PASSWORD", _text(part))) - {key}
        assert not others, (part, others)


def test_the_healthcheck_fails_when_it_cannot_connect():
    text = _text("db.yml")

    assert "rethinkdb repl" not in text
    assert "/healthcheck.py" in text


@pytest.mark.parametrize("part", sorted(GO))
def test_no_go_service_is_given_another_service_password(part):
    prefix, _ = GO[part]

    passwords = set(re.findall(r"RETHINKDB_[A-Z0-9_]+_PASSWORD", _text(part)))

    assert passwords == {f"RETHINKDB_{prefix}_PASSWORD"}


@pytest.mark.parametrize("part", sorted(GO))
def test_only_the_database_and_its_service_know_a_go_service_password(part):
    prefix, _ = GO[part]

    holders = sorted(
        p.name
        for p in PARTS.glob("*.yml")
        if f"RETHINKDB_{prefix}_PASSWORD" in _text(p.name)
    )

    assert holders == sorted({part, "db.yml"})


@pytest.mark.parametrize("part", sorted(GO))
def test_only_its_service_connects_as_a_go_service_user(part):
    _, user = GO[part]

    holders = sorted(p.name for p in PARTS.glob("*.yml") if user in _text(p.name))

    assert holders == [part]
