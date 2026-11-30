# SPDX-License-Identifier: AGPL-3.0-or-later

"""build.sh owns the RethinkDB credentials and asks a remote node only for the one it uses."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "build.sh"
FUNCTIONS = (
    "default_secret",
    "has_part",
    "generate_secrets",
    "secret_unused_by_part",
    "require_secrets",
    "check_secret_charset",
    "write_services_env",
)
VARIABLES = ("SECRET_NAMES", "PLAIN_SECRET_NAMES")

SERVICES = (
    "APIV4",
    "ENGINE",
    "WEBAPP",
    "SCHEDULER",
    "SOCKETIO",
    "CHANGEFEED",
    "CHANGE_HANDLER",
    "VPN",
    "AUTHENTICATION",
    "BASTION",
    "ORCHESTRATOR",
    "STORAGE",
    "BACKUP",
    "STATS",
)
# isard_consulta: the read-only account for people, not for any service
CONSULTA = "RETHINKDB_CONSULTA_PASSWORD"
RETHINKDB = (
    ("RETHINKDB_ADMIN_PASSWORD",)
    + tuple(f"RETHINKDB_{service}_PASSWORD" for service in SERVICES)
    + (CONSULTA,)
)
WEB = "network db db-stats engine apiv4 webapp scheduler socketio changefeed change-handler vpn authentication bastion infrastructure stats"
HYPERVISOR = "network video hypervisor websockify squid squid-hypervisor stats storage backupninja"
OTHER_SECRETS = {
    "API_ISARDVDI_SECRET": "own-isardvdi",
    "API_HYPERVISORS_SECRET": "own-hypervisors",
    "REDIS_PASSWORD": "0123abcd",
    "MONITOR_WRITE_PASSWORD": "0a1b",
    "MONITOR_READ_PASSWORD": "0a1c",
    "MONITOR_BACKUP_PASSWORD": "0a1d",
}


def _script():
    source = BUILD.read_text(encoding="utf-8")
    parts = []
    for name in VARIABLES:
        match = re.search(rf'^{name}="(.+)"$', source, re.M)
        assert match, f"build.sh does not define {name}"
        parts.append(f'{name}="{match.group(1)}"\n')
    for name in FUNCTIONS:
        match = re.search(rf"^{name}\(\)\s*\{{\n.*?^\}}\n", source, re.M | re.S)
        assert match, f"build.sh does not define {name}()"
        parts.append(match.group(0))
    return f"PARTS_PATH={ROOT}/docker-compose-parts\n" + "".join(parts)


def _run(tmp_path, script, **env):
    shutil.copy(ROOT / "isardvdi.cfg.example", tmp_path / "isardvdi.cfg.example")
    return subprocess.run(
        ["sh", "-c", _script() + script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **env},
    )


def _require(tmp_path, flavour, parts, **env):
    return _run(
        tmp_path,
        f'FLAVOUR="{flavour}"\nrequire_secrets isardvdi.cfg {parts}\n',
        **{**OTHER_SECRETS, **env},
    )


def _missing(done):
    return {name for name in RETHINKDB if re.search(rf"\b{name}\b", done.stderr)}


@pytest.fixture(autouse=True)
def _needs_sh():
    if shutil.which("sh") is None:
        pytest.skip("build.sh is shell")


def test_the_main_node_generates_every_rethinkdb_password_in_hex_once(tmp_path):
    (tmp_path / "isardvdi.cfg").write_text("FLAVOUR=web\n", encoding="utf-8")
    generate = f'flavour_parts(){{ echo "{WEB}"; }}\ngenerate_secrets isardvdi.cfg\n'

    assert _run(tmp_path, generate).returncode == 0
    first = (tmp_path / "isardvdi.cfg").read_text(encoding="utf-8")
    assert _run(tmp_path, generate).returncode == 0

    assert (tmp_path / "isardvdi.cfg").read_text(encoding="utf-8") == first
    for name in RETHINKDB:
        assert re.search(rf"^{name}=[0-9a-f]{{64}}$", first, re.M), name


def test_the_main_node_generates_the_consulta_password_like_the_others(tmp_path):
    (tmp_path / "isardvdi.cfg").write_text("FLAVOUR=web\n", encoding="utf-8")
    generate = f'flavour_parts(){{ echo "{WEB}"; }}\ngenerate_secrets isardvdi.cfg\n'

    done = _run(tmp_path, generate)

    assert done.returncode == 0, done.stderr
    cfg = (tmp_path / "isardvdi.cfg").read_text(encoding="utf-8")
    assert re.search(rf"^{CONSULTA}=[0-9a-f]{{64}}$", cfg, re.M), cfg
    generated = re.findall(r"^(RETHINKDB_\w+_PASSWORD)=", cfg, re.M)
    assert len(generated) == len(set(generated)) == 16


def test_a_new_rethinkdb_password_is_copied_only_where_build_sh_asks_for_it(tmp_path):
    (tmp_path / "isardvdi.cfg").write_text("FLAVOUR=web\n", encoding="utf-8")
    generate = f'flavour_parts(){{ echo "{WEB}"; }}\ngenerate_secrets isardvdi.cfg\n'

    done = _run(tmp_path, generate)

    assert done.returncode == 0, done.stderr
    warnings = [line for line in done.stderr.splitlines() if "RETHINKDB_" in line]
    assert len(warnings) == len(RETHINKDB)
    for line in warnings:
        assert "every other host" not in line, line
        assert "asks for it" in line, line


def test_the_main_node_cannot_build_without_them(tmp_path):
    done = _require(tmp_path, "web", WEB)

    assert done.returncode == 1
    assert _missing(done) == set(RETHINKDB)


def test_a_hypervisor_needs_none_of_them(tmp_path):
    done = _require(tmp_path, "hypervisor", HYPERVISOR, REDIS_WORKERS="1")

    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(("enabled", "asked"), [("true", True), ("false", False)])
def test_a_separate_backupninja_needs_the_backup_password_only_for_the_database(
    tmp_path, enabled, asked
):
    done = _require(
        tmp_path, "backupninja", "network backupninja", BACKUP_DB_ENABLED=enabled
    )

    assert _missing(done) == ({"RETHINKDB_BACKUP_PASSWORD"} if asked else set())


def test_a_storage_node_is_not_asked_for_the_storage_tool_password(tmp_path):
    done = _require(tmp_path, "storage", "network storage stats", REDIS_WORKERS="1")

    assert done.returncode == 0, done.stderr


def test_an_odd_character_in_a_rethinkdb_password_stops_the_build(tmp_path):
    done = _run(tmp_path, "check_secret_charset\n", RETHINKDB_APIV4_PASSWORD="a b")

    assert done.returncode == 1
    assert "RETHINKDB_APIV4_PASSWORD" in done.stderr


def test_services_that_take_the_whole_cfg_never_see_a_rethinkdb_password(tmp_path):
    (tmp_path / ".env").write_text(
        "DOMAIN=example\nRETHINKDB_HOST=isard-db\n"
        + "".join(f"{name}=hidden-{name}\n" for name in RETHINKDB),
        encoding="utf-8",
    )

    assert _run(tmp_path, "write_services_env\n").returncode == 0
    services = (tmp_path / ".env.services").read_text(encoding="utf-8")
    assert "hidden-" not in services
    assert "RETHINKDB_HOST=isard-db" in services


FAKE_DOCKER = """#!/bin/sh
case "$1 $2 $3 $4" in
    "exec isard-redis printenv REDIS_PASSWORD") echo redis-secret; exit 0 ;;
    "exec isard-db printenv RETHINKDB_ADMIN_PASSWORD") echo admin-secret; exit 0 ;;
esac
if [ "$1" = run ]; then printf '%s\\n' "RETHINKDB_PASSWORD=${RETHINKDB_PASSWORD-unset} $*" >> "$RUNS"; fi
"""


@pytest.mark.parametrize(
    "target", ["seed-test-db", "test-integration", "ci-test-integration"]
)
def test_what_seeds_or_tests_the_stack_connects_as_admin(tmp_path, target):
    if shutil.which("make") is None:
        pytest.skip("needs make")
    (tmp_path / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (tmp_path / "docker").chmod(0o755)
    runs = tmp_path / "runs"
    done = subprocess.run(
        ["make", "-C", str(BUILD.parent), target],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNS": str(runs), "CI": "1"},
    )

    assert done.returncode == 0, done.stdout + done.stderr
    for run in runs.read_text().splitlines():
        assert run.startswith("RETHINKDB_PASSWORD=admin-secret "), run
        assert " -e RETHINKDB_USER=admin " in run
        assert " -e RETHINKDB_PASSWORD " in run
    assert "admin-secret" not in done.stdout + done.stderr
