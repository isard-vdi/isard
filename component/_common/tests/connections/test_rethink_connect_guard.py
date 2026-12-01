# SPDX-License-Identifier: AGPL-3.0-or-later

"""No code of the stack opens a RethinkDB connection without saying who it is."""

import ast
import re
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SKIP = re.compile(
    r"(^|/)(tests?|node_modules|\.venv|\.uv-cache|\.git|gen)(/|$)"
    r"|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$"
)
RECEIVERS = {"r", "ra", "rdb"}


def _opens_a_connection(call):
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr == "connect":
        receiver = func.value
        if isinstance(receiver, ast.Name):
            return receiver.id in RECEIVERS
        return isinstance(receiver, ast.Attribute) and receiver.attr == "r"
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
    return name.endswith("RethinkDBJobStore")


def _says_who_it_is(call):
    keywords = {keyword.arg for keyword in call.keywords}
    return None in keywords or {"user", "password"} <= keywords


def _offenders(tree, where):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _opens_a_connection(node):
            if not _says_who_it_is(node):
                yield f"{where}:{node.lineno}"
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "rethinkdb" in node.value
            and ".connect(" in node.value
        ):
            try:
                inner = ast.parse(textwrap.dedent(node.value))
            except SyntaxError:
                continue
            yield from _offenders(inner, f"{where}:{node.lineno} (embedded)")


def _sources():
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if SKIP.search(relative) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "rethinkdb" in text:
            yield relative, text


def test_the_guard_reads_the_known_clients():
    seen = {relative for relative, _ in _sources()}

    assert {
        "component/_common/src/isardvdi_common/connections/rethink_shared_connection.py",
        "engine/src/engine/services/db/db.py",
        "scheduler/src/scheduler/lib/scheduler.py",
        "docker/storage/utils/storage_lib/db.py",
        "sysadm/template-transfer/template_transfer.py",
        "testing/src/isardvdi_testing/populate_test_db.py",
    } <= seen


def test_every_connection_carries_a_user_and_a_password():
    offenders = [
        offender
        for relative, text in _sources()
        for offender in _offenders(ast.parse(text), relative)
    ]

    assert not offenders, (
        "these open RethinkDB without credentials; pass "
        "**rethink_connect_kwargs(...) or user= and password=:\n  "
        + "\n  ".join(offenders)
    )
