#!/usr/bin/env python3
"""Publish the state of the backupninja actions and of /backup as node exporter textfile metrics."""

from __future__ import annotations

import argparse
import glob
import gzip
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

LOG_PATH_DEFAULT = "/var/log/backupninja.log"
JOBS_DIR_DEFAULT = "/usr/local/etc/backup.d"
TEXTFILE_DIR_DEFAULT = "/var/lib/node-exporter"
MOUNTINFO_DEFAULT = "/proc/self/mountinfo"
BACKUP_TARGET = "/backup"
FILE_NAME = "isardvdi_copies_backupninja.prom"

FINISHED_RE = re.compile(
    r"^(\w{3}\s+\d{1,2}\s+\d\d:\d\d:\d\d) \w+: <<<< finished action (\S+): (\w+)"
)
SESSION_TAG_RE = re.compile(r"session=(\d+)-(\d+)")
RESULTS = {"SUCCESS": 0, "WARNING": 1}
FAILED = 2
CLOCK_SKEW = timedelta(minutes=10)


def action_name(path: str) -> str:
    """``/usr/local/etc/backup.d/23-db-borg.borg`` -> ``db-borg``."""
    name = re.sub(r"\.(borg|sh)$", "", os.path.basename(path))
    return re.sub(r"^\d+-", "", name)


def log_files(log_path: str) -> List[str]:
    """The log and its rotations, newest first."""
    rotated = []
    for path in glob.glob(glob.escape(log_path) + ".*"):
        m = re.fullmatch(r"\.(\d+)(\.gz)?", path[len(log_path) :])
        if m:
            rotated.append((int(m.group(1)), path))
    return [log_path] + [path for _, path in sorted(rotated)]


def read_lines(path: str) -> List[str]:
    opener = gzip.open if path.endswith(".gz") else open
    try:
        with opener(path, "rt", errors="replace") as fh:
            return fh.readlines()
    except OSError:
        return []


def finished_newest_first(
    paths: List[str], current: List[str]
) -> Iterator[Tuple[str, str, str]]:
    for i, path in enumerate(paths):
        lines = current if i == 0 else read_lines(path)
        found = [m.groups() for m in map(FINISHED_RE.match, lines) if m]
        yield from reversed(found)


def _dated(stamp: str, year: int, limit: datetime) -> Optional[datetime]:
    """The stamp in the latest year, from ``year`` back, that does not put it after ``limit``."""
    text = " ".join(stamp.split())
    for y in range(year, year - 8, -1):
        try:
            when = datetime.strptime(f"{y} {text}", "%Y %b %d %H:%M:%S")
        except ValueError:
            continue
        if when <= limit:
            return when
    return None


def action_state(
    entries: Iterable[Tuple[str, str, str]],
    now: datetime,
    wanted: Optional[Set[str]] = None,
) -> Dict[str, dict]:
    """Last result, last finish and last good finish of each action, from entries read newest first."""
    state: Dict[str, dict] = {}
    # the log has no year and never goes forward in time when read backwards
    year, limit = now.year, now + CLOCK_SKEW
    for stamp, path, status in entries:
        when = _dated(stamp, year, limit)
        if when is None:
            continue
        year, limit = when.year, when
        result = RESULTS.get(status.upper(), FAILED)
        entry = state.setdefault(
            action_name(path), {"result": result, "finished": when, "good": None}
        )
        if entry["good"] is None and result != FAILED:
            entry["good"] = when
        if wanted and all(state.get(a, {}).get("good") for a in wanted):
            break
    if wanted:
        state = {a: s for a, s in state.items() if a in wanted}
    return state


def open_session_tag(lines: List[str]) -> Optional[str]:
    """The tag of the last session started and not yet ended in ``lines``."""
    tag = None
    for line in lines:
        if "BACKUP_SESSION_START:" in line:
            m = SESSION_TAG_RE.search(line)
            tag = m.group(0) if m else ""
        elif "BACKUP_SESSION_END:" in line:
            tag = None
    return tag


def session_alive(tag: Optional[str], proc: str = "/proc") -> bool:
    """Same test as ``backup_session_alive``: the owner pid still has the start time it was tagged with."""
    m = SESSION_TAG_RE.fullmatch(tag or "")
    if not m:
        return False
    try:
        with open(os.path.join(proc, m.group(1), "stat")) as fh:
            fields = fh.read().rsplit(") ", 1)[1].split()
    except (OSError, IndexError):
        return False
    return len(fields) > 19 and fields[19] == m.group(2)


def destination_ok(
    mountinfo: str,
    nfs_enabled: bool,
    nfs_source: str,
    in_session: bool,
    target: str = BACKUP_TARGET,
) -> bool:
    """Whether ``target`` is the configured disk or NFS share and not the container filesystem."""
    mounts = []
    for line in mountinfo.splitlines():
        head, sep, tail = line.partition(" - ")
        fields, fs = head.split(), tail.split()
        if sep and len(fields) > 4 and fields[4] == target and len(fs) > 1:
            mounts.append((fs[0], fs[1]))
    if not nfs_enabled:
        return bool(mounts)
    if mounts and mounts[-1][0].startswith("nfs"):
        return mounts[-1][1].rstrip("/") == nfs_source.rstrip("/")
    return not in_session


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(state: Dict[str, dict], destination: bool, generated: int) -> str:
    out: List[str] = []

    def gauge(name: str, help_text: str, samples: List[Tuple[str, int]]) -> None:
        out.extend([f"# HELP {name} {help_text}", f"# TYPE {name} gauge"])
        out.extend(f"{name}{labels} {value}" for labels, value in samples)

    def by_action(key) -> List[Tuple[str, int]]:
        return [(f'{{accio="{_label(a)}"}}', key(state[a])) for a in sorted(state)]

    gauge(
        "isardvdi_copies_accio_darrer_resultat",
        "Last result of each backupninja action: 0 success, 1 warning, 2 failed.",
        by_action(lambda s: s["result"]),
    )
    gauge(
        "isardvdi_copies_accio_darrera_timestamp_seconds",
        "When the last run of each backupninja action finished.",
        by_action(lambda s: int(s["finished"].timestamp())),
    )
    gauge(
        "isardvdi_copies_accio_darrera_bona_timestamp_seconds",
        "When the last good run (success or warning) of each action finished, 0 if none is left in the log.",
        by_action(lambda s: int(s["good"].timestamp()) if s["good"] else 0),
    )
    gauge(
        "isardvdi_copies_desti_correcte",
        "1 if /backup is the configured disk or NFS share, 0 if it is the container filesystem.",
        [("", int(destination))],
    )
    gauge(
        "isardvdi_copies_estat_generat_timestamp_seconds",
        "When this file was written.",
        [("", generated)],
    )
    gauge(
        "isardvdi_copies_backupninja",
        "1 while the isard-backupninja container writes this file.",
        [("", 1)],
    )
    return "\n".join(out) + "\n"


def write_atomically(directory: str, text: str) -> None:
    # the suffix keeps the half-written file out of the collector's *.prom glob
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{FILE_NAME}.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, os.path.join(directory, FILE_NAME))
    except BaseException:
        os.unlink(tmp)
        raise


def _read(path: str) -> str:
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return ""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-path", default=LOG_PATH_DEFAULT)
    parser.add_argument("--jobs-dir", default=JOBS_DIR_DEFAULT)
    parser.add_argument("--textfile-dir", default=TEXTFILE_DIR_DEFAULT)
    parser.add_argument("--mountinfo", default=MOUNTINFO_DEFAULT)
    parser.add_argument("--proc", default="/proc")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.textfile_dir):
        print(f"Warning: no textfile directory {args.textfile_dir}", file=sys.stderr)
        return 1

    now = datetime.now()
    try:
        wanted = {action_name(job) for job in os.listdir(args.jobs_dir)}
    except OSError:
        wanted = set()
    paths = log_files(args.log_path)
    current = read_lines(paths[0])
    state = action_state(finished_newest_first(paths, current), now, wanted)

    nfs_enabled = os.environ.get("BACKUP_NFS_ENABLED", "false").lower() == "true"
    server = os.environ.get("BACKUP_NFS_SERVER", "")
    folder = os.environ.get("BACKUP_NFS_FOLDER", "")
    in_session = session_alive(open_session_tag(current), args.proc)
    destination = destination_ok(
        _read(args.mountinfo), nfs_enabled, f"{server}:{folder}", in_session
    )

    text = render(state, destination, int(now.timestamp()))
    write_atomically(args.textfile_dir, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
