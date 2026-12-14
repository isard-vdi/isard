# SPDX-License-Identifier: AGPL-3.0-or-later

"""Exit 3 for a file a qcow2 reads through or that cannot be judged, as the worker's ``_refuse_if_base``."""

import argparse
import contextlib
import os
import sys

from isardvdi_common.lib.storage.dependents import (
    build_backing_index,
    dependents_of,
    uuid_from_path,
)

from .scanning import scan_isard_dirs

REFUSED = 3


def pool_candidates(base_path="/isard"):
    """Every qcow2 under the pools, minus the deleted ones (as the worker)."""
    return [
        p
        for p in scan_isard_dirs(base_path)
        if p.endswith(".qcow2") and "/deleted/" not in p and "/to_delete/" not in p
    ]


def reads_another_file(backing_path, target_path):
    """Whether ``backing_path`` is an existing file other than ``target_path``."""
    try:
        return not os.path.samefile(backing_path, target_path)
    except OSError:
        return False


def _index(extra, base_path):
    extra = [p for p in extra if p.endswith(".qcow2")]
    return build_backing_index(sorted(set(pool_candidates(base_path)) | set(extra)))


def _reason(path, dependents, unreadable):
    return (
        f"{path} is the backing file of {len(dependents)} disk(s), and "
        f"{len(unreadable)} candidate(s) could not be read "
        f"(e.g. {(dependents + unreadable)[:3]})"
    )


def refusals(paths, covered_paths=(), base_path="/isard"):
    """``{path: reason}`` for each existing file that must not be written; ``covered_paths`` go with them."""
    paths = [p for p in paths if p and os.path.isfile(p)]
    if not paths:
        return {}
    try:
        index = _index([], base_path)
    except Exception as e:  # noqa: BLE001
        return {p: f"cannot build the backing index: {e}" for p in paths}
    out = {}
    for p in paths:
        deps, unreadable = dependents_of(
            p,
            index,
            transitive=True,
            covered_paths=covered_paths,
            elsewhere=reads_another_file,
        )
        if deps or unreadable:
            out[p] = _reason(p, deps, unreadable)
    return out


def refusal(path, covered_paths=(), base_path="/isard"):
    """The reason ``path`` must not be written, or None when nothing reads through it."""
    return refusals([path], covered_paths, base_path).get(path)


def bases_among(paths, base_path="/isard"):
    """``(bases, unreadable)``: the paths some qcow2 reads through, one index for all."""
    index = _index(paths, base_path)
    names = {e["backing_path"] for e in index.values() if e["backing_path"]}
    uuids = {e["backing_uuid"] for e in index.values() if e["backing_uuid"]}
    unreadable = sorted(
        q for q, e in index.items() if not e["readable"] and e.get("qcow2", True)
    )
    bases = []
    for p in paths:
        # cheap superset prefilter; dependents_of decides
        if os.path.normpath(p) not in names and uuid_from_path(p) not in uuids:
            continue
        deps, _ = dependents_of(p, index, transitive=True, elsewhere=reads_another_file)
        if deps:
            bases.append(p)
    return bases, unreadable


def main(argv=None):
    ap = argparse.ArgumentParser(prog="backs", description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--root", default="/isard", help="pools root (default: /isard)")
    ap.add_argument(
        "--bases-from-stdin",
        action="store_true",
        help="read paths from stdin and print those some qcow2 reads through",
    )
    args = ap.parse_args(argv)
    # the pool scan logs to stdout, which must carry only the answer
    with contextlib.redirect_stdout(sys.stderr):
        return _run(args, ap)


def _run(args, ap):
    if args.bases_from_stdin:
        paths = [ln.strip() for ln in sys.stdin if ln.strip()]
        try:
            bases, unreadable = bases_among(paths, args.root)
        except Exception as e:  # noqa: BLE001
            print(f"cannot build the backing index: {e}", file=sys.stderr)
            return REFUSED
        if unreadable:
            print(
                f"{len(unreadable)} candidate qcow2 cannot be read: {unreadable[:3]}",
                file=sys.stderr,
            )
            return REFUSED
        sys.__stdout__.write("".join(f"{b}\n" for b in bases))
        return 0
    if not args.paths:
        ap.error("a path is required")
    rc = 0
    for p in args.paths:
        why = refusal(p, base_path=args.root)
        if why:
            print(f"refusing: {why}", file=sys.stderr)
            rc = REFUSED
    return rc


if __name__ == "__main__":
    sys.exit(main())
