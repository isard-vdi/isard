#!/usr/bin/env python3
"""Which RethinkDB tables each source tree reads (r), writes (w), configures (c:) or follows (feed)."""
import ast
import json
import os
import re
import sys

WRITE = {"insert", "update", "replace", "delete"}
CONFIG = {
    "index_create",
    "index_drop",
    "index_rename",
    "reconfigure",
    "rebalance",
    "set_write_hook",
    "config",
    "grant",
}
SKIP = re.compile(
    r"(^|/)(tests?|testing|node_modules|\.venv|\.git|gen)(/|$)|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$|_test\.go$"
)
TREES = {
    "apiv4": ["component/apiv4/src"],
    "apiv4-scripts": ["component/apiv4/scripts"],
    "engine": ["engine/src/engine", "engine/src/start.py"],
    "initdb(engine)": ["engine/src/initdb"],
    "engine-scripts": [
        "engine/src/scripts",
        "engine/src/activate_private_downloads.py",
        "engine/src/update_certs.py",
    ],
    "webapp": ["webapp/src"],
    "scheduler": ["scheduler/src"],
    "socketio": ["component/socketio"],
    "changefeed": ["component/changefeed"],
    "change-handler": ["component/change-handler"],
    "vpn": ["docker/vpn"],
    "storage": ["docker/storage"],
    "backupninja": ["docker/backupninja"],
    "notifier": ["notifier"],
    "_common": ["component/_common/src"],
    "sysadm": ["sysadm"],
    "authentication(go)": ["authentication"],
    "bastion(go)": ["bastion"],
    "orchestrator(go)": ["orchestrator"],
    "sessions(go)": ["sessions"],
    "check(go)": ["check"],
    "stats(go)": ["stats"],
    "pkg(go)": ["pkg"],
    "rdpgw(go)": ["rdpgw"],
    "haproxy-sync(go)": ["haproxy-sync"],
    "guac(go)": ["guac"],
}
GO_TABLE = re.compile(r'\b[rR]\.(?:DB\("(\w+)"\)\.)?Table\("(\w+)"\)')
GO_QUERY_END = re.compile(r"\.\s*(Run|RunWrite|ReadAll|ReadOne|Exec)\(")
GO_DDL = re.compile(
    r'\b[rR]\.(?:DB\("\w+"\)\.)?(TableCreate|TableDrop|DBCreate)\("(\w+)"'
)


def files(root, top, ext):
    path = os.path.join(root, top)
    if os.path.isfile(path):
        if path.endswith(ext):
            yield path
        return
    for directory, _, names in os.walk(path):
        for name in names:
            full = os.path.join(directory, name)
            if name.endswith(ext) and not SKIP.search(os.path.relpath(full, root)):
                yield full


def chain(node):
    methods = []
    current = node
    while isinstance(current, (ast.Call, ast.Attribute, ast.Subscript)):
        if isinstance(current, ast.Call) and isinstance(current.func, ast.Attribute):
            if current.func.attr == "table":
                first = current.args[0] if current.args else None
                name = (
                    first.value
                    if isinstance(first, ast.Constant) and isinstance(first.value, str)
                    else "<dynamic>"
                )
                inner = current.func.value
                db = None
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "db"
                    and inner.args
                    and isinstance(inner.args[0], ast.Constant)
                ):
                    db = inner.args[0].value
                return name, db, methods
            methods.append(current.func.attr)
            current = current.func.value
        elif isinstance(current, ast.Call):
            current = current.func
        elif isinstance(current, ast.Attribute):
            methods.append(current.attr)
            current = current.value
        else:
            current = current.value
    return None


def analyse_python(path, out):
    try:
        tree = ast.parse(open(path, encoding="utf-8", errors="replace").read())
    except SyntaxError:
        return
    counted = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr in (
            "table_create",
            "table_drop",
            "db_create",
            "db_drop",
        ):
            first = node.args[0] if node.args else None
            name = first.value if isinstance(first, ast.Constant) else "<dynamic>"
            out.setdefault(("isard", str(name)), set()).add("c:" + node.func.attr)
            continue
        if id(node) in counted:
            continue
        found = chain(node)
        if not found:
            continue
        for sub in ast.walk(node.func):
            if isinstance(sub, ast.Call):
                counted.add(id(sub))
        name, db, methods = found
        ops = {"r"}
        if WRITE & set(methods):
            ops.add("w")
        ops.update("c:" + method for method in CONFIG & set(methods))
        if "changes" in methods:
            ops.add("feed")
        out.setdefault((db or "isard", name), set()).update(ops)


def analyse_go(path, out):
    source = open(path, encoding="utf-8", errors="replace").read()
    for match in GO_TABLE.finditer(source):
        db, name = match.group(1), match.group(2)
        end = GO_QUERY_END.search(source, match.end())
        rest = source[match.end() : end.start() if end else len(source)]
        ops = {"r"}
        if re.search(r"\.\s*(Insert|Update|Replace|Delete)\(", rest):
            ops.add("w")
        if re.search(r"\.\s*(IndexCreate\w*|IndexDrop)\(", rest):
            ops.add("c:index")
        if re.search(r"\.\s*Changes\(", rest):
            ops.add("feed")
        out.setdefault((db or "isard", name), set()).update(ops)
    for match in GO_DDL.finditer(source):
        out.setdefault(("isard", match.group(2)), set()).add("c:" + match.group(1))


def analyse(root, roots):
    out = {}
    for top in roots:
        for path in files(root, top, ".py"):
            analyse_python(path, out)
        for path in files(root, top, ".go"):
            analyse_go(path, out)
    return {f"{db}.{table}": sorted(ops) for (db, table), ops in sorted(out.items())}


def main(root, output):
    result = {service: analyse(root, roots) for service, roots in TREES.items()}
    with open(output, "w") as handle:
        json.dump(result, handle, indent=1, sort_keys=True)
    for service, tables in result.items():
        if not tables:
            print(f"{service:20s} (no table)")
            continue
        writes = sum(1 for ops in tables.values() if "w" in ops)
        config = sum(
            1 for ops in tables.values() if any(op.startswith("c:") for op in ops)
        )
        feeds = sum(1 for ops in tables.values() if "feed" in ops)
        print(
            f"{service:20s} tables:{len(tables):3d}  writes:{writes:3d}  config:{config:3d}  changefeeds:{feeds:2d}"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
