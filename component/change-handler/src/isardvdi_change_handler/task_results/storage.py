#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2026 IsardVDI
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Storage-side task_results handlers ported from core_worker.

Each ``handle_<name>`` takes a :class:`Task` (the *dependent* RQ job
that core_worker would have picked up) plus its declared kwargs and
performs the same rethinkdb writes core_worker performs today. The
``send_status_socket`` helper is the change-handler equivalent of
core_worker's ``send_storage_status_socket`` — write-only fan-out via
the existing :class:`AsyncRedisManager`.

The ``send`` helper takes the manager from the consumer rather than
constructing its own so unit tests can pass an ``AsyncMock``.
"""

import contextvars
import json
import logging as log
import re
from contextlib import contextmanager
from datetime import timezone
from time import time

from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.lib.storage.sweep import SWEEP_DEFAULTS
from isardvdi_common.lib.storage.zeros import DIG_HOLES_UNSUPPORTED
from isardvdi_common.models.config import Config
from isardvdi_common.models.domain import Domain
from isardvdi_common.models.storage import (
    DIG_HOLES_MISMATCH,
    DIG_HOLES_SLACK_BYTES,
    SPARSIFY_GROWTH_BYTES,
    SPARSIFY_GROWTH_MAX_BASELINE_AGE_S,
    Storage,
    StoragePool,
)
from isardvdi_common.models.user import category_of
from rethinkdb import r

# Per-stream-entry de-duplication of the fire-and-forget ``storage`` status
# sockets. A single chain often touches the same storage row twice in one
# dispatch pass (e.g. ``storage_update`` then the terminal ``update_status``
# both land on ``ready``), fanning out the identical ``{id,status}`` event
# more than once. The socket emit is not idempotent (unlike the DB writes),
# so collapse repeats of the SAME ``(storage_id, status)`` within one
# :func:`dedup_status_emits` scope. Cross-*delivery* de-dup is intentionally
# NOT attempted here — see the idempotency note in
# ``task_results_consumer._process_entry`` (a redelivery re-emit is safe
# because the frontend is idempotent to status).
_emit_dedup: contextvars.ContextVar = contextvars.ContextVar(
    "task_results_emit_dedup", default=None
)


@contextmanager
def dedup_status_emits():
    """Scope within which identical ``(storage_id, status)`` status emits are
    collapsed to one. Wrap one stream entry's dispatch in it."""
    token = _emit_dedup.set(set())
    try:
        yield
    finally:
        _emit_dedup.reset(token)


# Domain statuses that represent a domain that is not yet (or no longer)
# runnable and is waiting for its storage to be ready. Only these can be
# safely promoted to "Stopped" when a storage transitions to "ready" —
# running or transitional statuses must be left alone (otherwise we race
# with the engine/broom and create a Started↔Stopped flap loop).
#
# Kept in sync with core_worker.task._DOMAIN_PRE_READY_STATUSES — same
# set, same load-bearing reasons (Maintenance, CreatingTemplate, etc.).
_DOMAIN_PRE_READY_STATUSES = frozenset(
    {
        "Downloading",
        "Downloaded",
        "DiskNew",
        # ``Failed`` is deliberately absent. This promotion fires on the disk's
        # news and cannot tell whether the disk was the reason for the failure,
        # so it can only be right by accident. The case that settles it: when
        # the engine restarts mid-creation, ``fail_incomplete_creating_domains``
        # writes ``Failed``; the chain then finishes and the promotion used to
        # write ``Stopped`` — on a domain that never got an ``xml`` and cannot
        # start. It did not recover the desktop, it hid that it was broken.
        # A failed desktop stays failed, and every start path already accepts
        # one (``STATUS_FROM_CAN_START``, the toggle, retry, admin, deployment).
        "Unknown",
        "CreatingDomain",
        "CreatingDomainFromDisk",
        "CreatingTemplate",
        "Maintenance",
    }
)


#: Kept short and stable: it is what a log or a database query greps for.
PROMOTED_DETAIL = "Promoted to Stopped: storage became ready"

_PREVIOUS_DETAIL_LIMIT = 160


def _promotion_detail(previous_status, previous_detail):
    """What the row should say after being promoted out of ``previous_status``.

    Writing only ``status`` left the row carrying whoever wrote it last — a
    domain promoted out of ``Failed`` read as ready while its ``detail`` still
    held the reason it was not. Naming the promotion, and keeping the previous
    text after it, means the row stops contradicting itself without losing why
    it was where it was.
    """
    detail = f"{PROMOTED_DETAIL} (was {previous_status})"
    previous = str(previous_detail).strip() if previous_detail else ""
    if previous and previous not in ("None", "null"):
        if len(previous) > _PREVIOUS_DETAIL_LIMIT:
            previous = previous[:_PREVIOUS_DETAIL_LIMIT] + "…"
        detail = f"{detail} — previous detail: {previous}"
    return detail


def _storage_deleted_detail(storage_id):
    return f"storage_deleted: {storage_id}"


def _promote_domains_to_stopped(storage_object):
    """Promote only domains waiting on storage to ``Stopped``.

    Skips domains currently running or in a transitional status so we
    never yank a live VM from under the engine's state machine. A ``Failed``
    one goes to ``StartingPaused`` only when this very disk failed it.
    """
    for domain in storage_object.domains:
        previous_status = domain.status
        if previous_status == "Failed" and domain.detail == _storage_deleted_detail(
            storage_object.id
        ):
            Domain.update_document_if(
                domain.id,
                {"status": "StartingPaused", "current_action": None},
                field="status",
                values=("Failed",),
                validate=False,
            )
            continue
        if previous_status in _DOMAIN_PRE_READY_STATUSES:
            # the engine and the chain's later steps write these statuses too
            Domain.update_document_if(
                domain.id,
                {
                    "status": "Stopped",
                    "current_action": None,
                    "detail": _promotion_detail(previous_status, domain.detail),
                },
                field="status",
                values=(previous_status,),
                validate=False,
            )


def _restore_orphan_to_ready(storage_object, found_by):
    """DB-only recovery of an orphan disk whose backing chain is ready again.

    Writes ``status`` + a ``status_logs`` entry and promotes its domains like any
    disk that becomes ready; a ``Failed`` one stays failed. Touches only this
    disk's row and its domains, never the file and never the parent.
    """
    now = time()
    entry = {"time": int(now), "status": "ready", "found_by": found_by}
    with Storage._rdb_context():
        result = (
            r.table("storage")
            .get(storage_object.id)
            .update(
                lambda row: r.branch(
                    row["status"].default(None).eq("orphan"),
                    {
                        "status": "ready",
                        "status_time": now,
                        "status_logs": row["status_logs"].default([]).append(entry),
                    },
                    {},
                )
            )
            .run(Storage._rdb_connection)
        )
    if result.get("replaced"):
        _promote_domains_to_stopped(storage_object)


def _flag_review_damage(storage_object, found_by, detail):
    """DB-only: leave the orphan disk as it is and flag it for an admin decision.

    ``pending_actions`` is a free-form ``{action: {...}}`` map merged in place,
    so this is forward-compatible with the pending-actions manager.
    """
    pending = dict(getattr(storage_object, "pending_actions", None) or {})
    pending["review_damage"] = {
        "since": int(time()),
        "found_by": found_by,
        "detail": detail,
    }
    Storage.update_document(
        storage_object.id, {"pending_actions": pending}, validate=False
    )


def _recover_orphan_dependents(storage_object, _seen=None):
    """Return path for the orphan cascade.

    The forward cascade orphans every dependent when a disk goes
    deleted/orphan/broken_chain; this brings back the ones whose chain is whole
    again once the disk is ready. A direct child is recovered only when its own
    ``full-backing-filename`` still resolves to this disk's path -- the ``parent``
    field is a stale-prone cache, so the on-disk backing link is what decides.
    Recovered children are recursed into (their own orphan children may now
    resolve), children that do not resolve are left. DB-only and idempotent.
    """
    if _seen is None:
        _seen = {storage_object.id}
    parent_path = storage_object.path
    for child in storage_object.children:
        if child.id in _seen or child.status != "orphan":
            continue
        child_qemu_img_info = getattr(child, "qemu-img-info", None) or {}
        if child_qemu_img_info.get("full-backing-filename") != parent_path:
            continue
        _seen.add(child.id)
        _restore_orphan_to_ready(child, found_by="storage_update_cascade")
        _recover_orphan_dependents(child, _seen)


def _sparsify_growth(storage_dict, read_at=None):
    """Bytes a ready, writable disk grew by since its last reading, if it grew
    enough and that reading is recent. Growth measured against a baseline older
    than ``SPARSIFY_GROWTH_MAX_BASELINE_AGE_S`` (or one with no recorded time)
    says nothing about reclaimable slack and does not flag."""
    new_size = (storage_dict.get("qemu-img-info") or {}).get("actual-size")
    if new_size is None:
        return None
    storage = Storage(storage_dict["id"])
    status = storage_dict.get("status") or storage.status
    if status != "ready" or "w" not in (storage.perms or []):
        return None
    old_size = (getattr(storage, "qemu-img-info", None) or {}).get("actual-size")
    if old_size is None:
        return None
    baseline_at = getattr(storage, "qemu_img_info_at", None)
    now = read_at if read_at is not None else time()
    if (
        not isinstance(baseline_at, (int, float))
        or now - baseline_at > SPARSIFY_GROWTH_MAX_BASELINE_AGE_S
    ):
        return None
    grew = new_size - old_size
    return grew if grew >= SPARSIFY_GROWTH_BYTES else None


def _is_stale_growth_sparsify_mark(storage):
    """Whether a sparsify mark came from the growth heuristic (so a reading that no
    longer grows may retract it); a mark from any other source is left alone."""
    mark = (getattr(storage, "pending_actions", None) or {}).get("sparsify") or {}
    return (
        mark.get("found_by") == "storage refresh"
        and (mark.get("detail") or {}).get("grew_bytes") is not None
    )


def _diggable_once_stopped(storage):
    """Whether the registry admits dig_holes on this disk once its desktops stop."""
    return (
        disk_actions.refusal(
            "dig_holes",
            status="ready",
            domains=[(getattr(d, "kind", None), "Stopped") for d in storage.domains],
            has_children=lambda: disk_actions.has_dependents(
                storage, include_deleted=True
            ),
            perms=storage.perms,
            storage_id=storage.id,
        )
        is None
    )


def _sweep_digs():
    """Whether an admin let the nightly sweep give back the zeros it flags."""
    stored = Config.get_storage_sweep_config() or {}
    return bool({**SWEEP_DEFAULTS, **stored}.get("dig_holes"))


def _note_reclaimable_zeros(storage, reclaimable):
    """Flag dig_holes when a dig could give back enough zeros; clear a mark that no longer holds."""
    marks = getattr(storage, "pending_actions", None) or {}
    if reclaimable >= DIG_HOLES_SLACK_BYTES and _diggable_once_stopped(storage):
        Storage.flag_pending(
            storage.id,
            "dig_holes",
            found_by="zero scan",
            detail={"reclaimable_bytes": reclaimable},
        )
    elif "dig_holes" in marks:
        Storage.clear_pending(storage.id, "dig_holes")
    grew = ((marks.get("sparsify") or {}).get("detail") or {}).get("grew_bytes")
    if (
        grew is not None
        and grew - reclaimable < SPARSIFY_GROWTH_BYTES
        and _sweep_digs()
    ):
        Storage.clear_pending(storage.id, "sparsify")


def _read_started_at(task):
    """When the earliest reading this step applies started, or None."""
    starts = []
    for dependency in getattr(task, "dependencies", None) or []:
        try:
            started = dependency.job.started_at
        except Exception:
            continue
        if started is not None:
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            starts.append(started.timestamp())
    return min(starts) if starts else None


def _apply_storage_update(storage_dict, observer=False, read_at=None):
    """Run the rethinkdb writes from a storage_update payload.

    Factored out of :func:`handle_storage_update` so
    :func:`handle_storage_update_pool` (which composes multiple
    storage updates inline) can reuse the same body without
    re-checking ``depending_status``. Returns the row's status afterwards.
    """
    if not storage_dict or not Storage.exists(storage_dict["id"]):
        return None
    open_error = storage_dict.get("open_error")
    reading = {k: v for k, v in storage_dict.items() if k != "open_error"}
    grew = _sparsify_growth(reading, read_at=read_at)
    status = Storage.write_reading(reading, observer=observer, read_at=read_at)
    if status is None:
        return None
    if open_error and not (observer and status == "maintenance"):
        # a chain holding the row may be writing the file right now
        Storage.flag_pending(
            storage_dict["id"],
            "review_damage",
            found_by="storage refresh",
            detail={
                "reason": "the file is present but could not be opened",
                "error": open_error,
            },
            if_absent=True,
        )
    if (
        observer
        and storage_dict.get("status") == "deleted"
        and status not in ("deleted", "maintenance", "recycled")
    ):
        Storage.flag_pending(
            storage_dict["id"],
            "find",
            found_by="storage refresh",
            detail={"reason": "the refresh did not find the file where it looked"},
            if_absent=True,
        )
    storage_object = Storage(storage_dict["id"])
    if storage_dict.get("status") not in (None, "deleted") and "find" in (
        getattr(storage_object, "pending_actions", None) or {}
    ):
        Storage.clear_pending(storage_dict["id"], "find")
    if grew:
        Storage.flag_pending(
            storage_dict["id"],
            "sparsify",
            found_by="storage refresh",
            detail={"grew_bytes": grew},
        )
    elif _is_stale_growth_sparsify_mark(storage_object):
        # A6 would no longer flag this reading; retract a growth mark that an
        # older, stale-baseline reading left, so the false marks clear themselves.
        Storage.clear_pending(storage_dict["id"], "sparsify")
    if storage_dict.get("status") == status and status in (
        "deleted",
        "orphan",
        "broken_chain",
    ):
        # Walk *through* the already-deleted rows: a purge run with ``move``
        # renames the file into ``deleted/`` instead of unlinking it, so a
        # live disk can sit behind one. Skipping those rows as the walk goes
        # (which is what the default does) hid every descendant below them,
        # and left the ``!= "deleted"`` test below unreachable. Both halves
        # reach the same distance — a disk marked orphan whose desktop still
        # reads Stopped is the failure this is here to prevent.
        for domain in storage_object.domains:
            domain.status = "Failed"
            if status == "deleted":
                domain.detail = _storage_deleted_detail(storage_object.id)
        for domain in storage_object.domains_dependents(include_deleted=True):
            domain.status = "Failed"
        for child in storage_object.dependents(include_deleted=True):
            Storage.update_document_if(
                child.id,
                {"status": "orphan"},
                field="status",
                excluding=("deleted",),
                validate=False,
            )
    if storage_dict.get("status") == "ready" and status == "ready":
        _promote_domains_to_stopped(storage_object)
        _recover_orphan_dependents(storage_object)
    return status


def _resolve_user_category(user_id):
    """Same question, same shared cache — see ``models.user.category_of``."""
    return category_of(user_id)


async def send_status_socket(redis_manager, storage_id, status, user_id=None):
    """Fan-out the ``storage`` SocketIO event identically to
    core_worker.task.send_storage_status_socket.

    Repeated identical ``(storage_id, status)`` emits within the active
    :func:`dedup_status_emits` scope are collapsed to one (a chain routinely
    lands the same status via two handlers in one pass).
    """
    dedup = _emit_dedup.get()
    if dedup is not None:
        key = (storage_id, status)
        if key in dedup:
            return
        dedup.add(key)
    payload = json.dumps({"id": storage_id, "status": status})
    if user_id:
        category = _resolve_user_category(user_id)
        if category:
            for room in (category, user_id):
                try:
                    await redis_manager.emit(
                        "storage",
                        payload,
                        namespace="/administrators",
                        room=room,
                    )
                except Exception:
                    log.exception(
                        "task_results.storage: emit storage on /administrators/%s failed",
                        room,
                    )
            try:
                await redis_manager.emit(
                    "storage",
                    payload,
                    namespace="/userspace",
                    room=user_id,
                )
            except Exception:
                log.exception(
                    "task_results.storage: emit storage on /userspace/%s failed",
                    user_id,
                )
    try:
        await redis_manager.emit(
            "storage",
            payload,
            namespace="/administrators",
            room="admins",
        )
    except Exception:
        log.exception(
            "task_results.storage: emit storage on /administrators/admins failed"
        )


def handle_storage_update_parent(task, storage_id, disconnected=False):
    """Port of core_worker.task.storage_update_parent.

    Repairs this disk's ``parent`` pointer from its backing file and never
    writes the PARENT's status (the old port set an orphan child's parent to
    ``deleted``, poisoning recovered templates). An orphan child reaching here
    was just measured with a chain that did not open, so it is left orphan and
    flagged ``pending_actions.review_damage``, never trusted back to ready on
    the parent's row alone -- a ready row can still be one whose file is gone.
    The ready cascade recovers it once the parent's own file refreshes. A
    backing file with no row is adopted only when it validates (see
    :func:`_adopt_or_review_backing`); every write is DB-only. A disconnect that
    left no backing also takes the old ancestors off the domains' ``parents``.
    """
    if task.depending_status != "finished":
        return
    if not Storage.exists(storage_id):
        return
    storage = Storage(storage_id)
    qemu_img_info = getattr(storage, "qemu-img-info")
    if qemu_img_info is None:
        return
    backing_file = qemu_img_info.get("full-backing-filename")
    if not backing_file:
        storage.parent = None
        if disconnected:
            Domain.prune_parents_after_disconnect(storage_id)
        return
    backing_storage = Storage.get_by_path(backing_file)
    if backing_storage:
        storage.parent = backing_storage.id
        if storage.status == "orphan":
            # The child was just measured with a chain that did not open, so a
            # ready parent row is not enough to trust it back: leave it orphan
            # and flag it. The cascade recovers it when the parent's own file
            # refreshes to ready.
            if backing_storage.status == "ready":
                detail = "backing row ready but the child chain did not open"
            else:
                detail = f"backing {backing_storage.id} is {backing_storage.status}"
            _flag_review_damage(
                storage, found_by="storage_update_parent", detail=detail
            )
    elif storage.status != "orphan":
        _adopt_or_review_backing(
            storage, backing_file, qemu_img_info.get("backing-realpath")
        )


#: a backing row adopted from a path belongs to the system, not the child owner
ADOPTED_BACKING_OWNER = "local-default-admin-admin"
_UUID_QCOW2 = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.qcow2\Z"
)


def _backing_adoption_refusal(realpath):
    """Why ``realpath`` cannot be adopted automatically, or None when it can: its
    name must be ``<uuid>.qcow2`` and its real location inside an enabled pool
    (qemu-img already read it -- the child's chain opened to reach here)."""
    if not _UUID_QCOW2.match(realpath.rsplit("/", 1)[-1]):
        return "backing name is not <uuid>.qcow2"
    if StoragePool.mountpoint_for_path(realpath) is None:
        return "backing is outside every storage pool"
    pool = StoragePool.get_by_path(realpath)
    if not pool or not pool[0].enabled:
        return "backing pool is disabled"
    return None


def _adopt_or_review_backing(storage, backing_file, backing_realpath):
    """A backing file with no row: adopt it only when it validates, as an
    admin-owned read-only row flagged for review; otherwise create nothing and
    flag the child. The whole chain is covered hop by hop -- the adopted row's
    own measurement re-enters here for its backing."""
    realpath = backing_realpath or backing_file
    refusal = _backing_adoption_refusal(realpath)
    if refusal:
        _flag_review_damage(
            storage,
            found_by="storage_update_parent",
            detail=f"backing {backing_file} not adopted: {refusal}",
        )
        return
    adopted = Storage.create_from_path(realpath, user_id=ADOPTED_BACKING_OWNER)
    _flag_review_damage(
        adopted,
        found_by="storage_update_parent",
        detail=f"adopted from backing path {realpath}; verify before trusting",
    )
    storage.parent = adopted.id
    try:
        adopted.check_backing_chain(user_id=ADOPTED_BACKING_OWNER, update_parent=True)
    except Exception:
        log.warning(
            "task_results.storage: adopted %s but could not queue its measure",
            adopted.id,
        )


def handle_clear_pending_action(task, storage_id, action):
    """Clear a pending action once the chain that resolves it finished."""
    if task.depending_status != "finished":
        return
    if not Storage.exists(storage_id):
        return
    Storage.clear_pending(storage_id, action)


def _punch_started(dependency):
    try:
        meta = dependency.job.meta or {}
    except Exception:
        return False
    return meta.get("dig_holes_punch") == "started"


def handle_zero_scan_result(task, storage_id):
    """Record an exact zero scan and flag (or clear) dig_holes on its figure."""
    if task.depending_status != "finished" or not Storage.exists(storage_id):
        return
    result = next((d.result for d in task.dependencies if d.task == "zero_scan"), None)
    if not isinstance(result, dict) or result.get("reclaimable_bytes") is None:
        return
    storage = Storage(storage_id)
    reclaimable = int(result["reclaimable_bytes"])
    actual_size = (getattr(storage, "qemu-img-info", None) or {}).get("actual-size")
    Storage.write_zeros(storage_id, actual_size, reclaimable)
    if storage.status == "ready":
        _note_reclaimable_zeros(storage, reclaimable)


def handle_dig_holes_result(task, storage_id, since=None):
    """Settle a dig. On success, record what it reclaimed in ``health.checks.zeros``
    so the row stops advertising bytes the dig already gave back, and drop the
    dig_holes mark. On a dig that did not finish: damaged on a mismatch, never
    again where the filesystem cannot punch, re-checked when it stopped
    mid-punch, flagged again with its original ``since`` otherwise."""
    if not Storage.exists(storage_id):
        return
    if task.depending_status == "finished":
        dependency = next((d for d in task.dependencies if d.task == "dig_holes"), None)
        result = getattr(dependency, "result", None) if dependency is not None else None
        if isinstance(result, dict) and result.get("reclaimed") is not None:
            Storage.apply_dig_result(storage_id, result.get("after"))
        # success makes the mark moot; idempotent with the chain's clear_pending_action
        Storage.clear_pending(storage_id, "dig_holes")
        return
    if task.depending_status not in ("failed", "canceled", "stopped"):
        return
    for dependency in task.dependencies:
        if dependency.task != "dig_holes":
            continue
        error = str(dependency.exc_info or "")
        if DIG_HOLES_UNSUPPORTED in error:
            Storage.clear_pending(storage_id, "dig_holes")
            actual_size = (
                getattr(Storage(storage_id), "qemu-img-info", None) or {}
            ).get("actual-size")
            Storage.write_zeros(storage_id, actual_size, result="unsupported")
            return
        if DIG_HOLES_MISMATCH not in error:
            if _punch_started(dependency):
                Storage.flag_pending(
                    storage_id,
                    "check_integrity",
                    "dig_holes",
                    {"task_id": dependency.id},
                )
            Storage.flag_pending(
                storage_id,
                "dig_holes",
                "dig_holes",
                {"task_id": dependency.id},
                since=since,
            )
            return
        if Storage.write_status(storage_id, "damaged") == "damaged":
            Storage.update_document(
                storage_id,
                {
                    "damage_reason": "dig_holes: the file reads differently after the dig"
                },
                validate=False,
            )
        Storage.flag_pending(
            storage_id, "review_damage", "dig_holes", {"task_id": dependency.id}
        )
        return


def _dependency(task, name):
    return next((d for d in task.dependencies if d.task == name), None)


def handle_base_change_prepared(task, storage_id, change):
    """Record a verified copy as the base's pending change; a dig the filesystem cannot punch stops asking."""
    if not Storage.exists(storage_id):
        return
    dependency = _dependency(task, "prepare_base_change")
    if task.depending_status == "finished":
        result = getattr(dependency, "result", None)
        if isinstance(result, dict) and result.get("copy_path"):
            Storage.flag_pending(
                storage_id,
                "swap_base",
                "prepare_base_change",
                {
                    key: result.get(key)
                    for key in (
                        "change",
                        "copy_path",
                        "original",
                        "copy",
                        "method",
                        "allocated",
                        "copy_allocated",
                        "check",
                        "compare",
                    )
                },
                since=int(time()),
            )
        return
    error = str(getattr(dependency, "exc_info", "") or "")
    if change == "dig_holes" and DIG_HOLES_UNSUPPORTED in error:
        Storage.clear_pending(storage_id, "dig_holes")
        actual_size = (getattr(Storage(storage_id), "qemu-img-info", None) or {}).get(
            "actual-size"
        )
        Storage.write_zeros(storage_id, actual_size, result="unsupported")
        return
    log.warning(
        "base change %s of %s was not prepared (%s): the base was only read",
        change,
        storage_id,
        error.strip().splitlines()[-1:] or task.depending_status,
    )
    # a worker killed mid-copy cleaned nothing up
    Storage(storage_id).discard_base_change(
        task.user_id, blocking=False, older_than=time()
    )


def handle_base_change_swapped(
    task,
    storage_id,
    change,
    previous_status,
    base_domains,
    parked_storages,
    parked_domains,
    parked_at,
):
    """Release everything a swap parked, each row to the status it had, and settle the pending change."""
    Storage._unpark_descendants(parked_storages, parked_domains)
    parked_s = round(time() - parked_at, 3)
    if not Storage.exists(storage_id):
        return
    base = Storage(storage_id)
    for domain in base.domains:
        if domain.id in base_domains and domain.status == "Maintenance":
            domain.current_action = None
            domain.status = "Stopped"
    dependency = _dependency(task, "swap_base")
    result = getattr(dependency, "result", None)
    if task.depending_status != "finished" or not isinstance(result, dict):
        Storage.update_document_if(
            storage_id,
            {"status": previous_status},
            field="status",
            values=("maintenance",),
        )
        error = str(getattr(dependency, "exc_info", "") or "")
        log.warning(
            "base change %s of %s not swapped, chain parked %ss: %s",
            change,
            storage_id,
            parked_s,
            error.strip().splitlines()[-1:] or task.depending_status,
        )
        if disk_actions.BASE_CHANGE_STALE in error:
            # this swap's own chain is still pending; the delete only touches the copy
            base.discard_base_change(task.user_id, blocking=False)
        return
    update = {"status": "ready"}
    if change != "dig_holes":
        update["damage_reason"] = None
    Storage.update_document_if(
        storage_id, update, field="status", values=("maintenance",)
    )
    base.status_logs = list(base.status_logs or []) + [
        {
            "time": int(time()),
            "status": "ready",
            "note": f"{change} swapped in on a verified copy; chain parked {parked_s}s",
        }
    ]
    for mark in ("swap_base", change if change == "dig_holes" else "repair_leaks"):
        Storage.clear_pending(storage_id, mark)
    if change == "dig_holes":
        Storage.apply_dig_result(storage_id, result.get("after"))
    if result.get("unopenable"):
        Storage.flag_pending(
            storage_id,
            "review_damage",
            "swap_base",
            {"unopenable": result["unopenable"][:20]},
        )
    log.info(
        "base change %s of %s swapped in, chain parked %ss",
        change,
        storage_id,
        parked_s,
    )


async def handle_storage_update(redis_manager, task, observer=False, **storage_dict):
    """Port of core_worker.task.storage_update.

    Direct call site (``storage_dict`` provided) writes the payload and
    fans out the ``storage`` SocketIO. Indirect call site (no
    ``storage_dict``) walks the task's dependencies to find a
    qemu_img_info / qemu_img_info_backing_chain / check_backing_filename
    result and applies it.
    """
    if task.depending_status != "finished":
        return
    if storage_dict:
        status = _apply_storage_update(
            storage_dict, observer=observer, read_at=_read_started_at(task)
        )
        if status is None:
            return
        await send_status_socket(
            redis_manager,
            storage_dict["id"],
            status,
            task.user_id,
        )
        return
    for dependency in task.dependencies:
        if dependency.task in (
            "qemu_img_info",
            "qemu_img_info_backing_chain",
        ):
            # R-7: a dependency that finished with no result payload yields
            # ``dependency.result is None``; ``**None`` raised
            # ``TypeError: argument after ** must be a mapping`` and crashed
            # the whole handler, silently dropping the storage state change.
            # Skip it (NOT ``or {}`` — an empty storage_dict makes
            # handle_storage_update re-walk the dependencies and recurse).
            if dependency.result is None:
                continue
            await handle_storage_update(
                redis_manager, task, observer=observer, **dependency.result
            )
        if dependency.task == "check_backing_filename":
            for result in dependency.result or []:
                if result is None:
                    continue
                await handle_storage_update(
                    redis_manager, task, observer=observer, **result
                )


async def handle_storage_update_dict(redis_manager, task, **storage_dict):
    """Port of core_worker.task.storage_update_dict.

    Same body as ``storage_update`` minus the depending_status guard —
    callers (notably the ``set_path`` chain) want the update applied
    unconditionally.
    """
    if not storage_dict:
        return
    status = _apply_storage_update(storage_dict, read_at=_read_started_at(task))
    if status is None:
        return
    await send_status_socket(
        redis_manager,
        storage_dict["id"],
        status,
    )


def handle_storage_add(task, **storage_dict):
    """Port of core_worker.task.storage_add."""
    # The rebuilt object is unused here, and rebuilding it costs two more
    # reads: insert and stop.
    Storage.insert_document(storage_dict, conflict="update")


def handle_storage_delete(task, storage_id):
    """Port of core_worker.task.storage_delete.

    The status test travels with the delete: a cancel, a heal or a redelivery
    can revive the row between reading it and dropping it, and dropping it then
    leaves the qcow2 on disk with no row pointing at it.
    """
    Storage.delete_document_if(storage_id, field="status", values=("deleted",))


#: A convert destination nothing finished writing has only these statuses.
CONVERT_DISCARDABLE = ("creating", "deleted")


def handle_convert_discard_destination(task, storage_id, path):
    """A convert that did not finish removes the destination file it may have written."""
    if task.depending_status == "finished" or not Storage.exists(storage_id):
        return
    destination = Storage(storage_id)
    if destination.path != path or destination.status not in CONVERT_DISCARDABLE:
        log.warning(
            "convert_discard_destination: %s is %s at %s, keeping %s",
            storage_id,
            destination.status,
            destination.path,
            path,
        )
        return
    if destination.domains:
        log.warning("convert_discard_destination: %s has domains, keeping it", path)
        return
    try:
        destination.create_task(
            user_id=task.user_id,
            queue=f"storage.{StoragePool.get_best_for_action('delete', path=destination.directory_path).id}.default",
            task="delete",
            job_kwargs={
                "kwargs": {
                    "path": path,
                    "pool_root": StoragePool.mountpoint_for_path(path),
                }
            },
        )
    except Exception:
        # the leftovers inventory finds the file and purges it later
        log.exception("convert_discard_destination: could not queue %s", path)


def _still_holds(only_while):
    """Whether ``{"<class>": <id>, "statuses": [...]}`` still has one of its statuses."""
    for item_class, item_id in only_while.items():
        if item_class == "statuses":
            continue
        model = _ITEM_CLASS_MAP.get(item_class.lower())
        row = model.build(item_id) if model is not None else None
        if row is None or row.status not in (only_while.get("statuses") or ()):
            return False
    return True


async def handle_update_status(redis_manager, task, statuses=None, only_while=None):
    """Port of core_worker.task.update_status.

    The same nested dict structure (``_all`` plus per-status overrides)
    is honoured; storage rows additionally trigger
    :func:`send_status_socket` to keep the admin storage event flowing.
    Media and Domain rows update without a SocketIO emit — that's
    handled by change-handler's existing per-table changefeed listener.
    ``only_while`` skips the per-status branch once that row left its statuses.
    """
    statuses = statuses or {}
    per_status = statuses.get(task.depending_status, {})
    if per_status and only_while and not _still_holds(only_while):
        log.info(
            "task_results.update_status: %s already settled (%s), skipping the "
            "%s branch",
            only_while,
            task.id,
            task.depending_status,
        )
        per_status = {}
    for item_statuses_item_ids in (
        statuses.get("_all", {}),
        per_status,
    ):
        for item_status, items in item_statuses_item_ids.items():
            for item_class, item_ids in items.items():
                model = _ITEM_CLASS_MAP.get(item_class.lower())
                if model is None:
                    log.warning(
                        "task_results.update_status: unknown item_class %r",
                        item_class,
                    )
                    continue
                for item_id in item_ids:
                    if item_class.lower() == "storage":
                        status = Storage.write_status(item_id, item_status)
                        if status is not None:
                            await send_status_socket(redis_manager, item_id, status)
                        continue
                    # update, never upsert: a row deleted meanwhile must stay deleted
                    model.update_document(
                        item_id, {"status": item_status}, validate=False
                    )


def handle_release_maintenance(task, storage_id, action, always=False):
    """Return the domains ``action`` parked in ``Maintenance`` to ``Stopped``;
    on a finished chain only when ``always``."""
    if not always and task.depending_status == "finished":
        return
    if not Storage.exists(storage_id):
        return
    for domain in Storage(storage_id).domains:
        if domain.status == "Maintenance" and domain.current_action == action:
            domain.current_action = None
            domain.status = "Stopped"


def _settle_repair_domains(storage_object, final_status):
    """Domains a repair parked in ``Maintenance`` -> ``Stopped`` (ready) or
    ``Failed``; only ``Maintenance`` ones, so a VM the engine moved on is spared."""
    target = "Stopped" if final_status == "ready" else "Failed"
    for domain in storage_object.domains:
        if domain.status == "Maintenance":
            domain.status = target
            domain.current_action = None


async def handle_storage_repair_result(
    redis_manager, task, storage_id, previous_status
):
    """The SINGLE writer of a disk's ``status`` after a repair: ready when
    the check came back clean, damaged (new reason) when not, ``previous_status``
    restored on a failed/cancelled task or when the post-repair check reached
    no verdict. A direct dependent, so it runs on both the success and the
    failure event."""
    if not Storage.exists(storage_id):
        return
    result = None
    for dependency in task.dependencies:
        if dependency.task == "qemu_img_check_repair":
            result = dependency.result
            break
    finished = task.depending_status == "finished"
    after = (result or {}).get("after") or {}

    if finished and result is not None and result.get("ok"):
        final_status = "ready"
        Storage.insert_document(
            {"id": storage_id, "status": "ready", "damage_reason": None},
            conflict="update",
        )
        Storage.clear_pending(storage_id, "repair_leaks")
        Storage.clear_pending(storage_id, "review_damage")
    elif finished and result is not None and not after.get("inconclusive"):
        final_status = "damaged"
        Storage.insert_document(
            {
                "id": storage_id,
                "status": "damaged",
                "damage_reason": after.get("summary") or "repair left the disk unclean",
            },
            conflict="update",
        )
    else:
        # failed / cancelled / no result payload, or a post-repair check that
        # reached no verdict: leave the disk exactly as it was.
        final_status = previous_status
        Storage.insert_document(
            {"id": storage_id, "status": previous_status}, conflict="update"
        )
        if finished and after.get("inconclusive"):
            Storage.flag_pending(
                storage_id,
                "check_inconclusive",
                "qemu_img_check_repair",
                {"summary": after.get("summary") or "no verdict"},
            )

    _settle_repair_domains(Storage(storage_id), final_status)
    await send_status_socket(redis_manager, storage_id, final_status, task.user_id)


def handle_storage_repair_size(task, storage_id):
    """Refresh a repaired disk's ``qemu-img-info`` (a leak repair frees clusters)
    WITHOUT writing ``status`` — that stays with :func:`handle_storage_repair_result`,
    since ``qemu-img info`` reads a corrupt-but-readable disk as ``ready``."""
    if task.depending_status != "finished":
        return
    if not Storage.exists(storage_id):
        return
    for dependency in task.dependencies:
        if dependency.task != "qemu_img_info_backing_chain":
            continue
        result = dependency.result
        if not result or "qemu-img-info" not in result:
            continue
        update = {"id": storage_id, "qemu-img-info": result["qemu-img-info"]}
        if "qcow2_geometry" in result:
            update["qcow2_geometry"] = result["qcow2_geometry"]
        Storage.insert_document(update, conflict="update")


#: ``accessed`` and the worker's ``started_at`` come from different clocks
CHECK_CLOCK_SLACK_S = 60


def _used_during_check(storage_id, started_at):
    """Whether a desktop on the disk runs now, or started or stopped since the check began."""
    for item in Storage(storage_id).domains:
        if item.status in disk_actions.RUNNING:
            return True
        if started_at and (item.accessed or 0) >= started_at - CHECK_CLOCK_SLACK_S:
            return True
    return False


def handle_storage_check_result(task, storage_id):
    """Record a standalone integrity check's verdict, its absence, or a missing file on the row."""
    if task.depending_status != "finished":
        return
    if not Storage.exists(storage_id):
        return
    result = None
    for dependency in task.dependencies:
        if dependency.task == "storage_check":
            result = dependency.result
            break
    if not isinstance(result, dict):
        return
    if result.get("inconclusive"):
        Storage.flag_pending(
            storage_id,
            "check_inconclusive",
            "check_integrity",
            {"summary": result.get("summary") or "no verdict"},
        )
        return
    if not result.get("missing") and _used_during_check(
        storage_id, result.get("started_at")
    ):
        Storage.flag_pending(
            storage_id,
            "check_inconclusive",
            "check_integrity",
            {"summary": "a desktop used the disk during the check"},
        )
        return
    Storage.clear_pending(storage_id, "check_inconclusive")
    if result.get("missing"):
        storage = Storage(storage_id)
        if storage.status != "recycled" and storage.path == result.get("path"):
            Storage.flag_pending(
                storage_id,
                "review_coherence",
                "check_integrity",
                {
                    "reason": "the row's file is not in its pool",
                    "path": result.get("path"),
                },
            )
        return
    Storage.clear_pending(storage_id, "review_coherence", found_by="check_integrity")
    Storage.clear_pending(storage_id, "check_integrity")
    if result.get("ok"):
        leaks = int(result.get("leaks") or 0)
        if leaks:
            Storage.flag_pending(
                storage_id, "repair_leaks", "check_integrity", {"leaks": leaks}
            )
        Storage.write_check(storage_id, leaks=leaks)
    else:
        Storage.write_check(
            storage_id,
            damage_reason=result.get("summary") or "integrity check failed",
        )


def _valid_storage_pool(storage, new_path):
    storage_pools = StoragePool.get_by_path(new_path)
    if not storage_pools:
        return None
    pool_path = storage.get_storage_pool_path(storage_pools[0])
    expected_path = f"{pool_path}/{storage.id}.qcow2" if pool_path else None
    if expected_path == new_path:
        return storage_pools[0]
    return False


async def handle_storage_update_pool(redis_manager, task, storage_id, owner=False):
    """Port of core_worker.task.storage_update_pool.

    Walks the task's ``find`` dependency results, classifies every
    matching path (duplicated / invalid / move_deleted / not_in_pool /
    bad_path), picks the most-recent valid copy if any, and feeds the
    result back through :func:`_apply_storage_update`.
    """
    if task.depending_status != "finished":
        return
    if not Storage.exists(storage_id):
        return
    storage = Storage(storage_id)
    read_at = _read_started_at(task)
    for dependency in task.dependencies:
        if dependency.task != "find":
            continue
        storage.storages_with_uuid = list()
        dependency_results = (dependency.result or {}).get("matching_files", [])
        if not dependency_results:
            if (dependency.result or {}).get("status") == "deleted":
                status = _apply_storage_update(
                    {
                        "id": storage_id,
                        "status": "deleted",
                        "storages_with_uuid": [],
                    },
                    observer=not owner,
                    read_at=read_at,
                )
                if status is not None:
                    await send_status_socket(
                        redis_manager, storage_id, status, task.user_id
                    )
            return

        invalid_storages = []
        move_deleted_storages = []
        duplicated_storages = []
        not_in_pool_storages = []
        bad_path_storages = []
        matching_storage = None
        for storage_data in dependency_results:
            path = storage_data["path"]
            data = storage_data.get("storage_data", {})
            if (
                not data
                or f"/{storage_id}.qcow2" not in path
                or data.get("qemu-img-info", {}).get("virtual-size", 0) == 0
            ):
                invalid_storages.append(storage_data)
                continue
            if f"/deleted/{storage_id}" in path:
                move_deleted_storages.append(storage_data)
                continue
            if path == storage.path:
                matching_storage = storage_data
            valid_pool = _valid_storage_pool(storage, path)
            storage_data["storage_pool"] = valid_pool
            if valid_pool is None:
                not_in_pool_storages.append(storage_data)
            elif valid_pool is False:
                bad_path_storages.append(storage_data)
            else:
                duplicated_storages.append(storage_data)

        duplicated_storages.sort(key=lambda x: x["mtime"], reverse=True)

        def _uuid_list_from(pool_duplicates):
            return (
                [{"status": "duplicated", "path": s["path"]} for s in pool_duplicates]
                + [{"status": "invalid", "path": s["path"]} for s in invalid_storages]
                + [
                    {"status": "move_deleted", "path": s["path"]}
                    for s in move_deleted_storages
                ]
                + [
                    {"status": "not_in_pool", "path": s["path"]}
                    for s in not_in_pool_storages
                ]
                + [{"status": "bad_path", "path": s["path"]} for s in bad_path_storages]
            )

        if (
            matching_storage
            and duplicated_storages
            and matching_storage["path"] == duplicated_storages[0]["path"]
        ):
            storage.set_storage_pool(duplicated_storages[0]["storage_pool"])
            duplicated_storages.pop(0)
            found_status = matching_storage["storage_data"]["status"]
            # Preserve "recycled" status - don't overwrite with "ready"
            if found_status == "ready" and storage.status == "recycled":
                found_status = "recycled"
            update_payload = {
                "id": storage_id,
                "status": found_status,
                "qemu-img-info": matching_storage["storage_data"]["qemu-img-info"],
                "storages_with_uuid": _uuid_list_from(duplicated_storages),
            }
            status = _apply_storage_update(
                update_payload, observer=not owner, read_at=read_at
            )
            if status is not None:
                await send_status_socket(
                    redis_manager, storage_id, status, task.user_id
                )
            return

        if duplicated_storages:
            if storage.status == "maintenance" and not owner:
                # the chain holding the row decides where its file lives
                return
            first_storage = duplicated_storages.pop(0)
            storage.set_storage_pool(first_storage["storage_pool"])
            found_status = first_storage["storage_data"]["status"]
            if found_status == "ready" and storage.status == "recycled":
                found_status = "recycled"
            update_payload = {
                "id": storage_id,
                "status": found_status,
                "qemu-img-info": first_storage["storage_data"]["qemu-img-info"],
                "storages_with_uuid": _uuid_list_from(duplicated_storages),
            }
            status = _apply_storage_update(
                update_payload, observer=not owner, read_at=read_at
            )
            if status is not None:
                await send_status_socket(
                    redis_manager, storage_id, status, task.user_id
                )
            return

        if matching_storage:
            # a file exactly at the row's declared path is the row's disk, even outside any pool
            found_status = matching_storage["storage_data"]["status"]
            if found_status == "ready" and storage.status == "recycled":
                found_status = "recycled"
            status = _apply_storage_update(
                {
                    "id": storage_id,
                    "status": found_status,
                    "qemu-img-info": matching_storage["storage_data"]["qemu-img-info"],
                    "storages_with_uuid": _uuid_list_from([]),
                },
                observer=not owner,
                read_at=read_at,
            )
            if status is not None:
                await send_status_socket(
                    redis_manager, storage_id, status, task.user_id
                )
            return

        own_copy = next((s for s in invalid_storages if s["path"] == storage.path), {})
        open_error = (own_copy.get("storage_data") or {}).get("open_error")
        if open_error:
            status = _apply_storage_update(
                {
                    "id": storage_id,
                    "storages_with_uuid": _uuid_list_from([]),
                    "open_error": open_error,
                },
                observer=not owner,
                read_at=read_at,
            )
            if status is not None:
                await send_status_socket(
                    redis_manager, storage_id, status, task.user_id
                )
            return

        status = _apply_storage_update(
            {
                "id": storage_id,
                "status": "deleted",
                "storages_with_uuid": _uuid_list_from([]),
            },
            observer=not owner,
            read_at=read_at,
        )
        if status is not None:
            await send_status_socket(redis_manager, storage_id, status, task.user_id)


# Resolved lazily at module load — keeps the import side-effect-free.
# Used only by handle_update_status.
_ITEM_CLASS_MAP = {
    "storage": Storage,
    "domain": Domain,
    # ``media`` is registered by task_results.media to avoid a circular
    # import between storage/media handler modules; see media.py.
}


def register_item_class(name, model):
    """Register an item class for :func:`handle_update_status` dispatch.

    Exists so ``task_results.media`` can register the ``Media`` model
    after import without storage.py importing media.py.
    """
    _ITEM_CLASS_MAP[name.lower()] = model
