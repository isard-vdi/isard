#!/usr/bin/env python3
"""Pick the ``borg create`` options a repository can take without storing every disk again."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from typing import Callable, List, Optional, Tuple

SPARSE = "--sparse --chunker-params fixed,4194304"
MARKER_SUFFIX = ".isardvdi-create-options"


def marker_path(repo: str) -> str:
    return repo.rstrip("/") + MARKER_SUFFIX


def _words(command_line: str) -> List[str]:
    try:
        return shlex.split(command_line)
    except ValueError:
        return command_line.split()


def chunker_params(command_line: str) -> Optional[str]:
    words = _words(command_line)
    for i, word in enumerate(words):
        if word == "--chunker-params" and i + 1 < len(words):
            return words[i + 1]
        if word.startswith("--chunker-params="):
            return word.split("=", 1)[1]
    return None


def options_of(command_line: str) -> str:
    """The chunking options that cut chunks the way this ``borg create`` did."""
    params = chunker_params(command_line)
    if params is None:
        return ""
    if params.startswith("fixed"):
        return f"--sparse --chunker-params {params}"
    return f"--chunker-params {params}"


def last_archive_command_line(
    repo: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> Optional[str]:
    """The ``borg create`` of the last archive, or ``None`` with no archive, read without the lock."""
    proc = run(
        [
            "borg",
            "list",
            "--bypass-lock",
            "--last",
            "1",
            "--format",
            "{command_line}{NL}",
            repo,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"borg list failed for {repo}: {proc.stderr.strip()}")
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    return lines[-1] if lines else None


def decide(
    repo: str,
    created: bool,
    last_command_line: Optional[Callable[[str], Optional[str]]] = None,
) -> Tuple[str, bool]:
    """Return the options and whether they must be recorded next to the repository."""
    path = marker_path(repo)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return " ".join(fh.read().split()), False
    found = None if created else (last_command_line or last_archive_command_line)(repo)
    if found is None:
        return SPARSE, True
    return options_of(found), True


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    created = argv[1:] == ["--created"]
    if len(argv) != (2 if created else 1):
        print("usage: isardvdi-backup-create-options REPO [--created]", file=sys.stderr)
        return 2
    repo = argv[0]
    try:
        options, record = decide(repo, created)
    except Exception as exc:
        # never switch the chunker blind; not recorded, the next run decides again
        print(
            f"Warning: chunker of {repo} not read, no chunker options until it can be: {exc}",
            file=sys.stderr,
        )
        print("")
        return 0
    if record:
        try:
            with open(marker_path(repo), "w", encoding="utf-8") as fh:
                fh.write(options + "\n")
        except OSError as exc:
            print(
                f"Warning: create options for {repo} not recorded: {exc}",
                file=sys.stderr,
            )
    print(options)
    return 0


if __name__ == "__main__":
    sys.exit(main())
