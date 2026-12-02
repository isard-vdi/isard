# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every direct RethinkDB connection of the operator tools logs in: the database refuses anonymous ones."""

import ast
from pathlib import Path

UTILS = Path(__file__).resolve().parents[1] / "utils"


def _python_tools():
    for path in sorted(UTILS.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        source = path.read_text(errors="replace")
        first_line = source.split("\n", 1)[0]
        if path.suffix == ".py" or (
            first_line.startswith("#!") and "python" in first_line
        ):
            yield path, source


def _connects_without_credentials(source):
    missing = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "connect"):
            continue
        if not (isinstance(func.value, ast.Name) and func.value.id == "r"):
            continue
        keywords = {keyword.arg for keyword in node.keywords}
        if None in keywords:  # **kwargs: the credentials come from a helper
            continue
        if not {"user", "password"} <= keywords:
            missing.append(node.lineno)
    return missing


def test_every_tool_connection_logs_in():
    anonymous = {
        path.relative_to(UTILS).as_posix(): lines
        for path, source in _python_tools()
        if (lines := _connects_without_credentials(source))
    }
    assert not anonymous, (
        "r.connect without user and password fails with ReqlAuthError; "
        f"pass RETHINKDB_USER and RETHINKDB_PASSWORD: {anonymous}"
    )


def test_the_check_sees_an_anonymous_connection():
    assert _connects_without_credentials(
        'r.connect(host="isard-db", port=28015, db="isard")'
    ) == [1]
    assert not _connects_without_credentials(
        'r.connect(host="h", user="u", password="p")'
    )
