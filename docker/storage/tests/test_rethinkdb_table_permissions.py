# SPDX-License-Identifier: AGPL-3.0-or-later

"""Each narrow service may touch exactly the tables its own code names, as its code uses them."""

import ast
import re
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROVISION = runpy.run_path(str(ROOT / "docker" / "db" / "provision.py"))
STATIC = runpy.run_path(str(ROOT / "sysadm" / "rethinkdb-audit" / "tables_static.py"))

# database user: the source tree that runs as that user
TREES = {
    "isard_authentication": "authentication(go)",
    "isard_bastion": "bastion(go)",
    "isard_orchestrator": "orchestrator(go)",
    "isard_vpn": "vpn",
    "isard_storage": "storage",
}
# Go services also run the pkg/ packages they import
GO_MODULE = "gitlab.com/isard/isardvdi/"
GO_IMPORT = re.compile(r'"gitlab\.com/isard/isardvdi/(pkg/[\w/-]+)"')
DRIVER_IMPORT = '"gopkg.in/rethinkdb/rethinkdb-go.v6"'
# tables a service reaches through a name it computes: Wg(table="users" | "hypervisors") in the vpn
COMPUTED = {"isard_vpn": {"users": "rw", "hypervisors": "rw", "remotevpn": "rw"}}


def _engine_tables():
    tree = ast.parse((ROOT / "engine" / "src" / "initdb" / "populate.py").read_text())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "newtables" for t in node.targets
            )
            and isinstance(node.value, ast.List)
        ):
            return {element.value for element in node.value.elts}
    raise AssertionError("populate.py no longer lists newtables")


def _go_files(top):
    for path in sorted((ROOT / top).rglob("*.go")):
        relative = path.relative_to(ROOT).as_posix()
        if not STATIC["SKIP"].search(relative):
            yield path


def _roots(user):
    """The source trees that run as this user: for Go, the service and every pkg/ package it imports."""
    roots = list(STATIC["TREES"][TREES[user]])
    if not TREES[user].endswith("(go)"):
        return roots
    pending = list(roots)
    while pending:
        for path in _go_files(pending.pop()):
            for package in GO_IMPORT.findall(path.read_text(encoding="utf-8")):
                if package not in roots and not package.startswith("pkg/gen"):
                    roots.append(package)
                    pending.append(package)
    return sorted(roots)


def _used(user):
    used = {}
    for key, ops in STATIC["analyse"](str(ROOT), _roots(user)).items():
        database, table = key.split(".", 1)
        assert database == "isard", (user, key)
        if table == "<dynamic>":
            assert (
                user in COMPUTED
            ), f"{user} names a table it computes: list it in COMPUTED"
            continue
        used[table] = "rw" if "w" in ops else "r"
    for table, permission in COMPUTED.get(user, {}).items():
        used[table] = "rw" if "rw" in (permission, used.get(table)) else "r"
    return used


def test_every_narrow_service_is_checked_against_its_code():
    assert set(PROVISION["TABLES"]) == set(TREES)


def test_consulta_is_not_narrowed_to_tables():
    assert "isard_consulta" not in PROVISION["TABLES"]
    assert PROVISION["USERS"]["isard_consulta"][1] == {"read": True}


def test_the_matrix_names_only_tables_the_engine_creates():
    engine_tables = _engine_tables()

    for user, tables in PROVISION["TABLES"].items():
        assert set(tables) <= engine_tables, (user, set(tables) - engine_tables)


@pytest.mark.parametrize("user", sorted(TREES))
def test_a_narrow_service_gets_what_its_code_uses_and_nothing_more(user):
    assert PROVISION["TABLES"][user] == _used(user)


def test_the_provisioner_reaches_the_log_while_it_keeps_running():
    run = (ROOT / "docker" / "db" / "run.sh").read_text(encoding="utf-8")

    assert "python -u /provision.py &" in run


@pytest.mark.parametrize(
    "user", ["isard_authentication", "isard_bastion", "isard_orchestrator"]
)
def test_a_go_service_is_checked_with_the_pkg_packages_it_imports(user):
    assert {"pkg/cfg", "pkg/db"} <= set(_roots(user))


@pytest.mark.parametrize(
    "user", ["isard_authentication", "isard_bastion", "isard_orchestrator"]
)
def test_a_go_service_names_every_table_the_way_the_analyser_reads_it(user):
    unread = [
        f"{path.relative_to(ROOT)}:{source.count(chr(10), 0, call.start()) + 1}"
        for top in _roots(user)
        for path in _go_files(top)
        if DRIVER_IMPORT in (source := path.read_text(encoding="utf-8"))
        for call in re.finditer(r"\bTable\(", source)
        if not any(
            match.end() >= call.end() and match.start() < call.start()
            for match in STATIC["GO_TABLE"].finditer(source)
        )
    ]

    assert not unread, f"tables the analyser cannot attribute: {unread}"
