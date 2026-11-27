#!/usr/bin/env python3
"""Passive capture of the RethinkDB wire protocol: which tables each client address reads, writes or configures."""
import json
import socket
import struct
import subprocess
import sys
import time

WRITE = {53: "update", 54: "delete", 55: "replace", 56: "insert"}
CONFIG = {
    57: "db_create",
    58: "db_drop",
    60: "table_create",
    61: "table_drop",
    75: "index_create",
    76: "index_drop",
    156: "index_rename",
    174: "config",
    176: "reconfigure",
    179: "rebalance",
    188: "grant",
    189: "set_write_hook",
    190: "get_write_hook",
}
TABLE, DB, CHANGES = 15, 14, 152


def addresses():
    out = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "isard-network",
            "--format",
            "{{range .Containers}}{{.IPv4Address}} {{.Name}}\n{{end}}",
        ],
        capture_output=True,
        text=True,
    ).stdout
    return {
        line.split()[0].split("/")[0]: line.split()[1]
        for line in out.splitlines()
        if line.strip()
    }


def table_name(term):
    args = term[1] if len(term) > 1 else []
    database = None
    if args and isinstance(args[0], list) and args[0] and args[0][0] == DB:
        database = args[0][1][0] if isinstance(args[0][1][0], str) else "?"
    name = args[-1] if args and isinstance(args[-1], str) else "<dynamic>"
    return f"{database or 'isard'}.{name}"


def first_table(term):
    while isinstance(term, list) and term and isinstance(term[0], int):
        if term[0] == TABLE:
            return table_name(term)
        if len(term) < 2 or not term[1]:
            return None
        term = term[1][0]
    return None


def walk(term, found):
    if isinstance(term, dict):
        for value in term.values():
            walk(value, found)
        return
    if not (isinstance(term, list) and term and isinstance(term[0], int)):
        return
    kind = term[0]
    args = term[1] if len(term) > 1 and isinstance(term[1], list) else []
    if kind == TABLE:
        found.setdefault(table_name(term), set()).add("r")
    elif kind in WRITE:
        table = first_table(args[0]) if args else None
        if table:
            found.setdefault(table, set()).add("w")
    elif kind in CONFIG:
        table = first_table(args[0]) if args else None
        found.setdefault(table or "(no table)", set()).add("c:" + CONFIG[kind])
    elif kind == CHANGES:
        table = first_table(args[0]) if args else None
        if table:
            found.setdefault(table, set()).add("feed")
    for arg in args:
        walk(arg, found)
    if len(term) > 2:
        walk(term[2], found)


def capture(interface, seconds):
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800))
    sock.bind((interface, 0))
    sock.settimeout(1)
    per_client, stats, end = (
        {},
        {"segments": 0, "queries": 0, "no_parse": 0},
        time.time() + seconds,
    )
    while time.time() < end:
        try:
            packet = sock.recv(65535)
        except socket.timeout:
            continue
        if len(packet) < 54 or packet[23] != 6:
            continue
        tcp = 14 + (packet[14] & 15) * 4
        if struct.unpack("!HH", packet[tcp : tcp + 4])[1] != 28015:
            continue
        data = packet[
            tcp
            + ((packet[tcp + 12] >> 4) * 4) : 14
            + struct.unpack("!H", packet[16:18])[0]
        ]
        if len(data) < 13:
            continue
        stats["segments"] += 1
        source, offset, parsed = socket.inet_ntoa(packet[26:30]), 0, False
        while offset + 12 <= len(data):
            length = struct.unpack("<I", data[offset + 8 : offset + 12])[0]
            body = data[offset + 12 : offset + 12 + length]
            if length == 0 or offset + 12 + length > len(data) or body[:1] != b"[":
                break
            try:
                query = json.loads(body)
            except ValueError:
                break
            parsed, offset = True, offset + 12 + length
            if isinstance(query, list) and query and query[0] == 1 and len(query) > 1:
                stats["queries"] += 1
                found = {}
                walk(query[1], found)
                client = per_client.setdefault(source, {})
                for table, operations in found.items():
                    client.setdefault(table, set()).update(operations)
        if not parsed:
            stats["no_parse"] += 1
    return per_client, stats


def main(interface, seconds, output):
    per_client, stats = capture(interface, float(seconds))
    names = addresses()
    result = {
        names.get(address, address): {
            table: sorted(ops) for table, ops in sorted(tables.items())
        }
        for address, tables in per_client.items()
    }
    with open(output, "w") as handle:
        json.dump(
            {"stats": stats, "per_service": result}, handle, indent=1, sort_keys=True
        )
    print(stats)


if __name__ == "__main__":
    main(*sys.argv[1:4])
