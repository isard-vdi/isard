#
#   Copyright © 2025 Naomi Hidalgo Piñar
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging as log
import time

from api.services import storage_batches
from api.services.error import Error
from isardvdi_common.helpers.api_notify import notify_admin, notify_admins
from isardvdi_common.helpers.quotas import Quotas
from isardvdi_common.lib import queue_coverage, queue_tiers
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.lib.storage.storage import StorageProcessed
from isardvdi_common.lib.storage.sweep import (
    SWEEP_DEFAULTS,
    SWEEP_PENDING_ACTION,
    SWEEP_SKIPS_PARENTS,
    bytes_read,
    examine_cap,
    select_within_budget,
    superseding_marks,
    sweep_order,
)
from isardvdi_common.lib.task_index import current_task_id
from isardvdi_common.models.config import Config
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.storage_pool import StoragePool
from isardvdi_common.models.task import Task, tasks_from_ids
from isardvdi_common.models.user import User as RethinkUser


def desktops_stop(
    desktops_ids: list[str],
    force: bool = False,
    include_shutting_down: bool = True,
    batch_size: int = 20,
    wait_seconds: int = 1,
    update_accessed: bool = True,
) -> None:
    """Stop desktops by updating their status in RethinkDB."""
    action = "stop"
    try:
        status_updates = []
        if include_shutting_down:
            status_updates.append(("Shutting-down", "Stopping"))
        if force:
            status_updates.append(("Started", "Stopping"))
        else:
            status_updates.append(("Started", "Shutting-down"))

        update_data = {}
        if update_accessed:
            update_data["accessed"] = int(time.time())

        for current_status, new_status in status_updates:
            update_data["status"] = new_status
            StorageProcessed.batch_stop_desktops_by_kind_ids(
                desktop_ids=desktops_ids,
                update_data=update_data,
                current_status=current_status,
                batch_size=batch_size,
            )
            time.sleep(wait_seconds)
        notify_admins(
            "desktop_action",
            {"action": action, "count": len(desktops_ids), "status": "completed"},
        )
    except Exception:
        notify_admins(
            "desktop_action",
            {
                "action": action,
                "count": len(desktops_ids),
                "msg": "Something went wrong",
                "status": "failed",
            },
        )


MAX_FILE_SIZE_BYTES = 1 * 1024 * 1024


def get_storage(payload: dict, storage_id: str) -> Storage:
    """
    Check storage existence and access rights.

    :param payload: Data from JWT
    :param storage_id: Storage ID
    :return: Storage object
    """
    if not Storage.exists(storage_id):
        raise Error("not_found", f"Storage {storage_id} not found")

    storage = Storage(storage_id)
    if payload["role_id"] == "admin":
        return storage

    if storage.user_id is None:
        raise Error("not_found", f"Storage {storage_id} missing user_id")

    if storage.user_id == payload["user_id"]:
        return storage

    if payload["role_id"] == "manager":
        storage_category_id = RethinkUser.get(storage.user_id).get("category")
        if storage_category_id == payload["category_id"]:
            return storage

    raise Error(
        "forbidden",
        "Not enough access rights for this user_id " + payload["user_id"],
    )


def storage_status(storage: Storage, status: str) -> None:
    """Check that storage has the expected status."""
    if storage.status != status:
        raise Error(
            "precondition_required",
            f"Storage {storage.id} status is not ready ({storage.status}). Can't execute operation",
            description_code="storage_not_ready",
        )


def check_task_priority(payload: dict, priority: str) -> str:
    """Validate and return task priority.

    The governor resolves tiers role-blind, so a non-admin task must not be
    forced to ``low`` (which normalize_tier maps to the maintenance lane) —
    that would shove a user's own resize/create behind template copies and
    PSI-defer it. Non-admins get ``default`` (the action's natural tier);
    only admins may pin a priority.
    """
    if payload["role_id"] != "admin":
        return "default"
    if priority not in ["low", "default", "high"]:
        raise Error(
            "bad_request",
            "Priority must be low, default or high",
        )
    return priority


def check_task_retry(payload: dict, retry: int | str | None) -> int:
    """Validate and return task retry count."""
    if payload["role_id"] != "admin" or retry is None:
        retry = 0
    else:
        if not isinstance(retry, int):
            try:
                retry = int(retry)
            except ValueError:
                raise Error(
                    "bad_request",
                    "Retry should be an integer between 0 and 5",
                )
        if retry < 0 or retry > 5:
            raise Error(
                "bad_request",
                "Retry should be an integer between 0 and 5",
            )
    return retry


def get_storage_pool_obj(storage_pool_id: str) -> StoragePool:
    """Check storage pool existence and return it."""
    if not StoragePool.exists(storage_pool_id):
        raise Error(
            "not_found",
            f"Storage pool {storage_pool_id} not found",
        )
    return StoragePool(storage_pool_id)


def get_storage_pool_by_path(path: str) -> StoragePool:
    """Get storage pool by path."""
    storage_pools = StoragePool.get_by_path(path)
    if not storage_pools:
        raise Error(
            "not_found",
            f"Storage pool for path {path} not found",
        )
    return storage_pools[0]


class StorageService:

    # ── STATUS MANAGEMENT ──────────────────────────────────────────────

    @staticmethod
    def set_maintenance(payload: dict, storage_id: str, action: str) -> str:
        """Set a storage to maintenance status."""
        if disk_actions.spec(action).statuses is None and (
            disk_actions.spec(action).access is disk_actions.Access.CREATE
        ):
            raise Error(
                "bad_request",
                f"{action} parks a disk being created, not an existing one",
                description_code="storage_invalid_maintenance_action",
            )
        storage = get_storage(payload, storage_id)
        storage.set_maintenance(action)
        return storage.id

    @staticmethod
    def set_ready(payload: dict, storage_id: str) -> str:
        """Set a storage to ready status."""
        storage = get_storage(payload, storage_id)
        storage.set_ready()
        return storage.id

    @staticmethod
    def _check_backing_chain_one(payload: dict, storage_id: str) -> str:
        """Measure one disk again, refusing one mid-operation."""
        storage = get_storage(payload, storage_id)
        if storage.status == "recycled":
            raise Error(
                "precondition_required",
                f"Storage {storage_id} is in the recycle bin",
                description_code="storage_recycled",
            )
        if storage.status == "maintenance":
            raise Error(
                "precondition_required",
                f"Storage {storage_id} is in maintenance",
                description_code="storage_not_ready",
            )
        task_id = current_task_id(Task._redis, storage.id)
        tasks = tasks_from_ids([task_id]) if task_id else []
        if tasks and tasks[0].pending:
            raise Error(
                "precondition_required",
                f"Storage {storage_id} has the pending task {task_id}",
                description_code="storage_pending_task",
            )
        if storage.pending_actions:
            raise Error(
                "precondition_required",
                f"Storage {storage_id} has a pending action",
                description_code="storage_pending_action",
            )
        return storage.check_backing_chain(user_id=payload.get("user_id"))

    @staticmethod
    def batch_check_backing_chain(payload: dict, storage_ids: list[str]) -> dict:
        """Check the backing chain of a batch of disks; report per disk what was queued or why not."""
        return StorageService._batch_run(
            storage_ids,
            lambda storage_id: StorageService._check_backing_chain_one(
                payload, storage_id
            ),
        )

    @staticmethod
    def batch_check_backing_chain_by_status(payload: dict, status: str) -> dict:
        """Accept a backing-chain check of every disk with ``status``; a notice says how it ended."""
        return StorageService._batch_after_answer(
            payload, "check_backing_chain", status
        )

    # ── CRUD ───────────────────────────────────────────────────────────

    @staticmethod
    def get_storage_detail(payload: dict, storage_id: str) -> dict:
        """Get storage details.

        ``get_storage`` returns a ``Storage`` model wrapper (not a dict).
        Calling ``dict(storage)`` on it crashes because the
        ``RethinkCustomBase.__getattr__`` proxies any unknown attribute
        access to a rethinkdb pluck and returns ``None`` for unknown
        fields — so ``storage.keys`` silently becomes ``None`` and the
        builtin ``dict()`` constructor calls ``None()`` and dies with
        ``'NoneType' object is not callable``. Bypass the wrapper and
        fetch the raw row directly.
        """
        # Access-control side-effect (raises 404 if missing / not owned).
        get_storage(payload, storage_id)
        row = StorageProcessed.get_storage_row(storage_id)
        if not row:
            return {}
        # The retired ``task`` pointer may still sit on the row; never serve it.
        # What consumers asked of it was whether the row is busy, so answer that
        # from the index instead — one lookup here rather than a request per row
        # from whoever is rendering the list.
        #
        # ``current_task_id`` proves the job EXISTS, not that it is unfinished:
        # rq keeps a finished job's hash for its result TTL, so the bare bool
        # reported a ready disk as busy for minutes after its chain completed.
        # Pair it with the pending check, as every other reader of the index does.
        row.pop("task", None)
        task_id = current_task_id(Task._redis, storage_id)
        # ``tasks_from_ids`` and not ``Task(...)``: the index proves the job's
        # hash is THERE, and a hash left with only a status field passes that
        # and still cannot be loaded — which rq raises on, and this route turns
        # into a 500. The two endpoints below resolve the same id the same way.
        tasks = tasks_from_ids([task_id]) if task_id else []
        row["has_pending_task"] = bool(tasks and tasks[0].pending)
        return row

    @staticmethod
    def get_user_ready_storages(user_id: str) -> list[dict]:
        """Get user's ready disks."""
        disks = StorageProcessed.get_user_ready_disks(user_id)
        return StorageProcessed.parse_disks(disks)

    @staticmethod
    def get_storage_storages_with_uuid(payload: dict, storage_id: str) -> list:
        """Return the ``storages_with_uuid`` field of a single storage.

        Mirrors v3 ``GET /storage/<id>/storages_with_uuid``
        (``StorageView.py:1299``). Used by the old admin storage page
        to inspect "phantom" storages found inside a backing chain.
        """
        storage = get_storage(payload, storage_id)
        return getattr(storage, "storages_with_uuid", []) or []

    @staticmethod
    def get_all_storages_with_uuid(payload: dict, status: str | None = None) -> list:
        """Return all rows in ``storages_with_uuid`` across the storage table.

        Mirrors v3 ``GET /storage/storages_with_uuid[/<status>]``
        (``StorageView.py:1306``). Manager-role callers are scoped to
        their own category; admins see everything.
        """
        category_id = (
            payload["category_id"] if payload["role_id"] == "manager" else None
        )
        return StorageProcessed.get_storages_with_uuid(
            category_id=category_id,
            status=status,
        )

    @staticmethod
    def get_all_storages_with_uuid_status(payload: dict) -> list:
        """Return the per-status counts of ``storages_with_uuid``.

        Mirrors v3 ``GET /storage/storages_with_uuid/status``
        (``StorageView.py:1320``). Same category-scoping rules as
        :py:meth:`get_all_storages_with_uuid`.
        """
        category_id = (
            payload["category_id"] if payload["role_id"] == "manager" else None
        )
        return StorageProcessed.get_storages_with_uuid_status(
            category_id=category_id,
        )

    @staticmethod
    def create_storage(
        payload: dict,
        usage: str,
        storage_type: str,
        parent: str,
        size: str,
        user_id: str | None,
        priority: str,
    ) -> dict:
        """Create a new storage."""
        priority = check_task_priority(payload, priority)
        user_id = user_id or payload["user_id"]

        quota = Quotas.get_applied_quota(user_id).get("quota")
        if quota and quota.get("desktops_disk_size") < int(size[:-1]):
            raise Error("bad_request", "Disk size quota exceeded")

        try:
            storage, task_id = Storage.create_new_storage(
                user_id=user_id,
                pool_usage=usage,
                parent_id=parent,
                storage_type=storage_type,
                size=str(size),
                priority=priority,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

        return {"storage_id": storage.id, "task_id": task_id}

    @staticmethod
    def delete_storage(payload: dict, storage_id: str) -> str:
        """Delete a storage."""
        storage = get_storage(payload, storage_id)
        try:
            return storage.task_delete(payload.get("user_id"))
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    # ── STORAGE INFO ───────────────────────────────────────────────────

    @staticmethod
    def get_parents(payload: dict, storage_id: str) -> list[dict]:
        """Get storage parent chain."""
        storage = get_storage(payload, storage_id)
        return [
            {
                "id": s.id,
                "status": s.status,
                "parent_id": s.parent,
                "domains": [
                    {"id": domain.id, "name": domain.name, "kind": domain.kind}
                    for domain in s.domains
                ],
            }
            for s in [storage] + storage.parents
        ]

    @staticmethod
    def get_task(payload: dict, storage_id: str) -> dict | None:
        """The task this storage is busy with, or ``None``.

        Read from the index rather than the row: the row's scalar names one
        chain, is never cleared, and cannot name a chain another row started.
        Loaded through the fetch-tolerant helper because a key the index proves
        present can still fail to load, and a task nobody can read is "no task",
        not a 500.
        """
        storage = get_storage(payload, storage_id)
        task_id = current_task_id(Task._redis, storage.id)
        if not task_id:
            return None
        tasks = tasks_from_ids([task_id])
        return tasks[0].to_dict() if tasks else None

    @staticmethod
    def get_tasks(payload: dict, storage_id: str) -> list:
        """The tasks this storage has had, newest first.

        ``get_storage`` is the access control: same ownership rules as every
        other per-item storage route, so a user sees their own disk's history
        and nobody else's. Reading is :meth:`TaskService.owner_tasks`.
        """
        from api.services.tasks import TaskService

        get_storage(payload, storage_id)
        return TaskService.owner_tasks(storage_id, kind="storage")

    @staticmethod
    def get_statuses(payload: dict, storage_id: str) -> dict:
        """Get storage and domain statuses."""
        storage = get_storage(payload, storage_id)
        return storage.statuses

    @staticmethod
    def has_derivatives(payload: dict, storage_id: str) -> int:
        """Return how many disks depend on this one as a backing file.

        The whole subtree, not just the first level — which is what the
        endpoint's name always claimed. It used to answer
        ``len(storage.children)``, and callers read the "derivatives" name
        as "the chain this disk is part of" and compared it with ``> 1``
        to discount the disk itself; a disk with exactly one dependent
        therefore passed every client-side gate and only failed later,
        server-side, with ``storage_has_children``.

        As a gate the count is equivalent to the server's precondition:
        a disk has a descendant if and only if it has a direct child, so
        ``> 0`` here and ``len(children) > 0`` in ``set_maintenance``
        accept and reject exactly the same disks.
        """
        storage = get_storage(payload, storage_id)
        return len(storage.dependents())

    # ── DISK OPERATIONS ────────────────────────────────────────────────

    @staticmethod
    def increase_size(
        payload: dict,
        storage_id: str,
        increment: int,
        priority: str = "low",
        retry: int = 0,
    ) -> str:
        """Increase the size of a storage qcow2.

        Mirrors v3 ``api/views/StorageView.py::storage_increase_size``:
        - resolves the storage with ownership check via ``get_storage``,
        - validates the user's ``desktops_disk_size`` quota against the
          requested increment,
        - resolves the priority via ``check_task_priority`` (non-admin →
          the action's default tier; admin may pin low/default/high),
        - validates the retry count,
        - delegates to ``Storage.increase_size``.
        """
        storage = get_storage(payload, storage_id)
        quota = Quotas.get_applied_quota(storage.user_id).get("quota")
        if quota:
            virtual_size_gb = (
                getattr(storage, "qemu-img-info")["virtual-size"] / 1024 / 1024 / 1024
            )
            if quota.get("desktops_disk_size") < (virtual_size_gb - int(increment)):
                raise Error("bad_request", "Disk size quota exceeded")

        priority = check_task_priority(payload, priority)
        # Pre-flight shed gate: reject with a typed 429 when the standard storage
        # lane has no live consumer or is swamped, so the user is told to retry
        # instead of the resize hanging. Done here — before set_maintenance runs
        # and outside the wrapping try below — so nothing is left half-done and
        # the description_code survives (the except flattens Error args).
        resize_pool = StoragePool.get_best_for_action(
            "resize", path=storage.directory_path
        ).id
        queue_coverage.check_shed(
            Task._redis,
            queue_tiers.retier_queue(
                f"storage.{resize_pool}.{priority}",
                "resize",
                queue_tiers.resolve_category(storage.category),
            ),
            category=queue_tiers.resolve_category(storage.category),
        )
        retry = check_task_retry(payload, retry)
        try:
            return storage.increase_size(
                payload["user_id"],
                increment,
                priority,
                retry=retry,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def sparsify(
        payload: dict,
        storage_id: str,
        priority: str,
        retry: int = 0,
    ) -> str:
        """Sparsify a storage qcow2."""
        if priority not in ["low", "default", "high"]:
            raise Error("bad_request", "Priority must be low, default or high")
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.sparsify(
                payload.get("user_id"),
                priority=priority,
                secondary_priority="high",
                retry=retry,
            )
        except Error:
            # Already typed (e.g. set_maintenance's preconditions): re-raise
            # it untouched so its description_code survives.
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def _batch_outcome(storage_id, run) -> dict:
        """``{storage_id, task_id}``, or ``{storage_id, description_code, message}`` when refused."""
        result = {"storage_id": storage_id}
        try:
            result["task_id"] = run(storage_id)
        except Error as e:
            error = getattr(e, "error", None) or {}
            result["description_code"] = error.get("description_code")
            result["message"] = error.get("description")
        except Exception:
            log.exception("queuing a task for %s failed", storage_id)
            result["description_code"] = "internal_server"
            result["message"] = f"Could not queue a task for {storage_id}"
        return result

    @staticmethod
    def _batch_run(storage_ids, run) -> dict:
        """``{queued, results}``: ``run(storage_id)``'s task id, or its refusal, for each distinct id."""
        results = [
            StorageService._batch_outcome(storage_id, run)
            for storage_id in dict.fromkeys(storage_ids)
        ]
        return {
            "queued": sum(1 for result in results if result.get("task_id")),
            "results": results,
        }

    @staticmethod
    def batch_sparsify_by_status(payload: dict, status: str) -> dict:
        """Accept a sparsify of every disk with ``status``; a notice says how it ended."""
        return StorageService._batch_after_answer(payload, "sparsify", status)

    @staticmethod
    def _sparsify_one(payload: dict, storage_id: str) -> str:
        return get_storage(payload, storage_id).sparsify(
            payload.get("user_id"), priority="default", secondary_priority="high"
        )

    @staticmethod
    def batch_sparsify(payload: dict, storage_ids: list[str]) -> dict:
        """Sparsify a batch of storages; report per disk what was queued or why not."""
        return StorageService._batch_run(
            storage_ids,
            lambda storage_id: StorageService._sparsify_one(payload, storage_id),
        )

    @staticmethod
    def dig_holes(
        payload: dict,
        storage_id: str,
        priority: str,
        retry: int = 0,
        verify: bool = False,
    ) -> str:
        """Give back the zero blocks of a storage's file."""
        if priority not in ["low", "default", "high"]:
            raise Error("bad_request", "Priority must be low, default or high")
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.dig_holes(
                payload.get("user_id"),
                priority=priority,
                secondary_priority="high",
                retry=retry,
                verify=verify,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def apply_base_change(payload: dict, storage_id: str, force: bool = False) -> dict:
        """Swap a base's verified copy in, once every disk reading it is parked."""
        return get_storage(payload, storage_id).apply_base_change(
            payload.get("user_id"), force=force
        )

    @staticmethod
    def discard_base_change(payload: dict, storage_id: str) -> str | None:
        """Delete a base's prepared copy; the base was never written."""
        return get_storage(payload, storage_id).discard_base_change(
            payload.get("user_id")
        )

    @staticmethod
    def batch_dig_holes(
        payload: dict, storage_ids: list[str], verify: bool = False
    ) -> dict:
        """Queue dig_holes on each storage; say per id what was queued or why not."""
        return StorageService._batch_run(
            storage_ids,
            lambda storage_id: get_storage(payload, storage_id).dig_holes(
                payload.get("user_id"),
                priority="low",
                secondary_priority="high",
                verify=verify,
            ),
        )

    @staticmethod
    def repair(
        payload: dict,
        storage_id: str,
        what: str,
        priority: str = "default",
        retry: int = 0,
    ) -> str:
        """Repair a damaged/leaky disk with ``qemu-img check -r <what>``."""
        if what not in ("leaks", "all"):
            raise Error("bad_request", "what must be 'leaks' or 'all'")
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.repair(
                payload.get("user_id"),
                what,
                priority=priority,
                secondary_priority="high",
                retry=retry,
            )
        except Error:
            raise  # keep the typed 4xx (preconditions, not-repairable) intact
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def batch_repair_leaks(payload: dict, limit: int | None = None) -> dict:
        """Repair the leaks of up to ``limit`` marked ``ready`` disks, oldest first, refusing one with children."""
        storage_ids = Storage.pending_ids("repair_leaks", status="ready", limit=limit)
        parents_with_children = StorageService._ids_with_children(storage_ids)

        def run(storage_id):
            if storage_id in parents_with_children:
                raise Error(
                    "precondition_required",
                    f"Storage {storage_id} has children storages that depend on it "
                    "as backing file",
                    description_code="storage_has_children",
                )
            return get_storage(payload, storage_id).repair(
                payload.get("user_id"),
                "leaks",
                priority="bulk",
                secondary_priority="high",
            )

        return StorageService._batch_run(storage_ids, run)

    @staticmethod
    def check_integrity(
        payload: dict,
        storage_id: str,
        priority: str = "default",
        retry: int = 0,
    ) -> str:
        """Enqueue a read-only integrity check for one disk (outside a migration)."""
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.check_integrity(
                payload.get("user_id"), priority=priority, retry=retry
            )
        except Error:
            raise  # keep the typed 4xx (open disk, pending task) intact
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def _check_integrity_one(payload: dict, storage_id: str) -> str:
        return get_storage(payload, storage_id).check_integrity(
            payload.get("user_id"), priority="bulk"
        )

    @staticmethod
    def batch_check_integrity_by_status(payload: dict, status: str) -> dict:
        """Accept a check of every disk with ``status``; a notice says how it ended."""
        return StorageService._batch_after_answer(payload, "check", status)

    @staticmethod
    def _batch_after_answer(payload: dict, action: str, status: str) -> dict:
        storage_ids = StorageProcessed.get_disks_ids_by_status(status=status)
        accepted = storage_batches.start(payload, action, status, storage_ids)
        return {"status": status, "accepted": accepted}

    @staticmethod
    def zero_scan(payload: dict, storage_id: str, priority: str = "low") -> str:
        """Enqueue the exact read-only count of the zeros one disk's file allocates."""
        if priority not in ["low", "default", "high"]:
            raise Error("bad_request", "Priority must be low, default or high")
        storage = get_storage(payload, storage_id)
        try:
            return storage.zero_scan(payload.get("user_id"), priority=priority)
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def _zero_scan_one(payload: dict, storage_id: str) -> str:
        return get_storage(payload, storage_id).zero_scan(payload.get("user_id"))

    @staticmethod
    def batch_zero_scan_by_status(payload: dict, status: str) -> dict:
        """Accept a zero scan of every disk with ``status``; a notice says how it ended."""
        return StorageService._batch_after_answer(payload, "zero_scan", status)

    @staticmethod
    def get_sweep_config() -> dict:
        """The nightly-sweep config: presentation defaults under the stored block."""
        return {**SWEEP_DEFAULTS, **(Config.get_storage_sweep_config() or {})}

    @staticmethod
    def set_sweep_config(payload: dict, data: dict) -> dict:
        """Validate and persist the sweep config; returns the merged value.
        delete_backup is deliberately not a sweep action — it is a manual purge."""
        clean = {}
        for key in (
            "enabled",
            "sparsify",
            "dig_holes",
            "repair_leaks",
            "check_integrity",
            "zero_scan",
            "detect",
            "dig_bases_with_children",
            "desktop_disk_repairs",
        ):
            if key in data:
                clean[key] = bool(data[key])
        for key, hi in (("hour", 23), ("minute", 59)):
            if key in data:
                value = int(data[key])
                if not 0 <= value <= hi:
                    raise Error("bad_request", f"{key} must be within 0-{hi}")
                clean[key] = value
        for key in ("max_disks", "max_bytes", "check_max_age_days", "max_bases"):
            if key in data:
                value = int(data[key])
                if value < 0:
                    raise Error("bad_request", f"{key} must be >= 0")
                clean[key] = value
        if "pending_change_max_days" in data:
            value = int(data["pending_change_max_days"])
            if value < 1:
                raise Error("bad_request", "pending_change_max_days must be >= 1")
            clean["pending_change_max_days"] = value
        Config.update_storage_sweep(clean)
        return StorageService.get_sweep_config()

    @staticmethod
    def run_sweep_pass(payload: dict, overrides: dict | None = None) -> dict:
        """Run ONE sweep pass and return its summary. Reads the stored config,
        letting ``overrides`` (the webapp run-now form) replace budget/action keys
        for this pass only. Each enabled action selects ready disks oldest first
        (marked actions by index, a superseding action before the one it makes
        moot, check_integrity by last-checked age, zero_scan by growth since the
        last scan), skips those a Started desktop holds, honours the shared
        max_disks/max_bytes budget (0 == no cap; bytes are what each action
        reads) and enqueues the matching task. Never repairs corruption here
        (repair_leaks is -r leaks only) and never touches delete_backup."""
        config = {**StorageService.get_sweep_config(), **(overrides or {})}
        budget = {
            "disks": config["max_disks"] or None,
            "bytes": config["max_bytes"] or None,
        }
        cap = examine_cap(budget["disks"])
        bases = {
            "left": (
                int(config.get("max_bases") or 0)
                if config.get("dig_bases_with_children")
                else 0
            )
        }
        summary = {"actions": {}}
        if config.get("dig_bases_with_children"):
            summary["actions"]["swap_base"] = Storage.settle_base_changes(
                payload.get("user_id"), swap=True
            )
        enabled = [a for a in sweep_order() if config.get(a)]
        for action in enabled:
            if StorageService._sweep_exhausted(budget):
                break
            ids = Storage.pending_ids(
                SWEEP_PENDING_ACTION[action], status="ready", limit=cap
            )
            summary["actions"][action] = StorageService._sweep_act(
                payload,
                action,
                ids,
                budget,
                superseding_marks(action, enabled),
                bases=bases,
            )
        if config.get("check_integrity") and not StorageService._sweep_exhausted(
            budget
        ):
            cutoff = int(time.time()) - int(config["check_max_age_days"]) * 86400
            ids = list(
                dict.fromkeys(
                    Storage.pending_ids("check_integrity", status="ready", limit=cap)
                    + Storage.ready_ids_needing_check(cutoff, cap)
                )
            )[:cap]
            summary["actions"]["check_integrity"] = StorageService._sweep_act(
                payload, "check_integrity", ids, budget
            )
        if config.get("zero_scan") and not StorageService._sweep_exhausted(budget):
            summary["actions"]["zero_scan"] = StorageService._sweep_act(
                payload, "zero_scan", Storage.zeros_due_ids(cap), budget
            )
        if config.get("detect"):
            # read-only, whole-estate: records pending_actions, ignores the
            # per-disk budget (it enqueues one header scan per pool, not per disk)
            res = StorageProcessed.run_integrity_detection()
            summary["actions"]["detect"] = {
                "findings": len(res["findings"]),
                "scan_ok": res["scan_ok"],
                "failed_pools": res["failed_pools"],
                "scanned": res["scanned"],
            }
        return summary

    @staticmethod
    def _sweep_exhausted(budget: dict) -> bool:
        return any(budget[k] is not None and budget[k] <= 0 for k in budget)

    @staticmethod
    def _sweep_act(
        payload: dict, action: str, ids: list, budget: dict, skip_marks=(), bases=None
    ) -> dict:
        """Walk ``ids`` in batches until the shared ``budget`` (which this
        mutates as it spends) runs out, enqueue the action's task for each pick,
        and return that action's counts. A disk carrying one of ``skip_marks``
        is left to the action that supersedes this one. ``bases`` holds how many
        bases with descendants a dig may still take this pass."""
        user_id = payload.get("user_id")
        counts = dict.fromkeys(
            (
                "selected",
                "selected_bases",
                "skipped_started",
                "skipped_budget",
                "skipped_has_descendants",
                "skipped_superseded",
                "examined",
            ),
            0,
        )
        bases = bases if bases is not None else {"left": 0}
        batch = max(budget["disks"] or 0, 50)
        for start in range(0, len(ids), batch):
            if StorageService._sweep_exhausted(budget):
                counts["skipped_budget"] += len(ids) - start
                break
            chunk = ids[start : start + batch]
            counts["examined"] += len(chunk)
            picked = StorageService._sweep_batch(
                payload, action, chunk, budget, skip_marks, counts, bases
            )
            for storage_id, storage in picked:
                try:
                    StorageService._sweep_enqueue(user_id, action, storage)
                except Exception:
                    notify_admin(
                        user_id,
                        "Error in storage sweep",
                        f"Could not queue {action} for {storage_id}",
                        type="error",
                    )
        return counts

    @staticmethod
    def _sweep_batch(payload, action, ids, budget, skip_marks, counts, bases=None):
        """Pick, from one batch of ``ids``, what the remaining budget admits."""
        parents_with_children = (
            StorageService._ids_with_children(
                ids, include_deleted=SWEEP_SKIPS_PARENTS[action]
            )
            if action in SWEEP_SKIPS_PARENTS
            else set()
        )
        bases = bases if bases is not None else {"left": 0}
        base_ids = set()
        storages, candidates = {}, []
        for storage_id in ids:
            try:
                storage = get_storage(payload, storage_id)
            except Exception:
                continue
            marks = getattr(storage, "pending_actions", None)
            if isinstance(marks, dict) and set(marks) & set(skip_marks):
                counts["skipped_superseded"] += 1
                continue
            storages[storage_id] = storage
            info = getattr(storage, "qemu-img-info", None)
            size = info.get("actual-size") if isinstance(info, dict) else None
            started = any(
                getattr(d, "status", None) == "Started" for d in (storage.domains or [])
            )
            has_children = storage_id in parents_with_children
            if (
                has_children
                and len(base_ids) < bases["left"]
                and disk_actions.is_base(
                    action,
                    [
                        (getattr(d, "kind", None), getattr(d, "status", None))
                        for d in (storage.domains or [])
                    ],
                    lambda: True,
                )
            ):
                base_ids.add(storage_id)
                has_children = False
            candidates.append(
                {
                    "id": storage_id,
                    "size_bytes": bytes_read(action, size),
                    "started": started,
                    "has_children": has_children,
                }
            )
        picked = select_within_budget(candidates, budget["disks"], budget["bytes"])
        taken = base_ids & set(picked["selected"])
        bases["left"] = max(0, bases["left"] - len(taken))
        counts["selected_bases"] += len(taken)
        if budget["disks"] is not None:
            budget["disks"] = max(0, budget["disks"] - len(picked["selected"]))
        if budget["bytes"] is not None:
            budget["bytes"] = max(0, budget["bytes"] - picked["used_bytes"])
        counts["selected"] += len(picked["selected"])
        for key in ("skipped_started", "skipped_has_descendants", "skipped_budget"):
            counts[key] += len(picked[key])
        return [(i, storages[i]) for i in picked["selected"]]

    @staticmethod
    def _ids_with_children(ids: list, include_deleted: bool = False) -> set:
        """The subset of ``ids`` that have at least one child backing onto them
        (deleted ones only with ``include_deleted``), in ONE indexed query (never
        one per id) -- the dependency check the registry makes for the action."""
        if not ids:
            return set()
        return {
            child.parent
            for child in Storage.get_children(
                list(ids), include_deleted=include_deleted
            )
            if child.parent
        }

    @staticmethod
    def _sweep_enqueue(user_id, action, storage):
        if action == "sparsify":
            storage.sparsify(user_id, priority="default", secondary_priority="high")
        elif action == "dig_holes":
            storage.dig_holes(
                user_id, priority="low", secondary_priority="high", verify=True
            )
        elif action == "repair_leaks":
            storage.repair(
                user_id, "leaks", priority="default", secondary_priority="high"
            )
        elif action == "check_integrity":
            storage.check_integrity(user_id, priority="default")
        elif action == "zero_scan":
            storage.zero_scan(user_id, priority="low")

    @staticmethod
    def disconnect(
        payload: dict,
        storage_id: str,
        priority: str,
        retry: int = 0,
    ) -> str:
        """Disconnect a storage from its backing chain."""
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.disconnect_chain(
                user_id=payload.get("user_id"),
                priority=priority,
                retry=retry,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def check_backing_chain(payload: dict, storage_id: str) -> dict:
        """Create a task to check storage backing chain.

        This is the admin datatable single "check" action: the admin clicked it
        and wants a quicker turnaround than the idle-lane default, so route it to
        the ``standard`` foreground lane (still not the sub-second reserved pool —
        no user desktop is blocked on it). The automatic post-stop refresh and the
        batch re-scans keep the ``background`` default.
        """
        storage = get_storage(payload, storage_id)
        return storage.check_backing_chain(
            user_id=payload.get("user_id"), blocking=False, priority="standard"
        )

    @staticmethod
    def convert(
        payload: dict,
        storage_id: str,
        new_storage_type: str,
        new_storage_status: str,
        compress: bool,
        priority: str,
    ) -> dict:
        """Convert a storage to a new format."""
        priority = check_task_priority(payload, priority)
        origin_storage = get_storage(payload, storage_id)
        # The transition belongs to Storage.convert, which opens with it like
        # every other action. Doing it here too flipped the disk to maintenance
        # and then let the model's call refuse it -- set_maintenance requires
        # ready for anything outside {create, delete, download} -- so convert
        # could never succeed and left the disk stuck in maintenance.

        new_storage = Storage.init_document(
            user_id=origin_storage.user_id,
            status="creating",
            type=new_storage_type.lower(),
            directory_path=origin_storage.directory_path,
            perms=origin_storage.perms or ["r", "w"],
            converted_from=origin_storage.id,
        )

        try:
            task_id = origin_storage.convert(
                user_id=payload["user_id"],
                new_storage=new_storage,
                new_storage_type=new_storage_type,
                new_storage_status=new_storage_status,
                compress=compress,
                priority=priority,
            )
            return {"new_storage_id": new_storage.id, "task_id": task_id}
        except Exception as e:
            # refused before any task owned the destination row
            Storage.delete_document_if(
                new_storage.id, field="status", values=("creating",)
            )
            if isinstance(e, Error):
                raise
            raise Error(*e.args)

    @staticmethod
    def recreate(
        payload: dict,
        storage_id: str,
        priority: str,
        retry: int,
    ) -> str:
        """Recreate a storage with the same specifications and parent."""
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)

        if len(storage.domains) > 1:
            raise Error(
                "precondition_required",
                "Unable to recreate storage with more than one domain attached",
            )
        domain_id = storage.domains[0].id if len(storage.domains) == 1 else None

        try:
            return storage.recreate(
                payload.get("user_id"),
                domain_id,
                priority=priority,
                retry=retry,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def virt_win_reg(
        payload: dict,
        storage_id: str,
        registry_patch: str,
        priority: str,
        retry: int,
    ) -> str:
        """Apply a Windows registry patch to a storage qcow2."""
        if len(registry_patch.encode()) > MAX_FILE_SIZE_BYTES:
            raise Error(
                "bad_request",
                "The registry file is too large, exceeding the 1MB maximum",
            )
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        try:
            return storage.virt_win_reg(
                payload["user_id"],
                registry_patch,
                priority,
                retry=retry,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    # ── MOVEMENT ───────────────────────────────────────────────────────

    @staticmethod
    def move_by_path(
        payload: dict,
        storage_id: str,
        dest_path: str,
        priority: str,
    ) -> str:
        """Move a storage to another path."""
        if not dest_path.startswith("/"):
            dest_path = f"/{dest_path}"
        priority = check_task_priority(payload, priority)

        storage = get_storage(payload, storage_id)
        if storage.directory_path == dest_path:
            raise Error(
                "bad_request",
                f"Storage {storage.id} already in destination path {dest_path}, no need to execute operation",
            )

        try:
            return storage.mv(
                payload["user_id"],
                dest_path,
                priority,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def rsync_to_path(
        payload: dict,
        storage_id: str,
        destination_path: str,
        bwlimit: int | None,
        remove_source_file: bool,
        priority: str,
    ) -> str:
        """Rsync a storage to a destination path."""
        storage = get_storage(payload, storage_id)
        storage.guard("move")
        storage_status(storage, "ready")
        storage_pool_destination = get_storage_pool_by_path(destination_path)

        dest = storage.path_in_pool(storage_pool_destination)
        if dest is None:
            raise Error(
                "not_found",
                "No pool found with the usage, it was not found to execute rsync operation",
            )

        try:
            return storage.rsync(
                payload["user_id"],
                dest,
                bwlimit,
                remove_source_file,
                priority,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    @staticmethod
    def rsync_to_storage_pool(
        payload: dict,
        storage_id: str,
        destination_storage_pool_id: str,
        bwlimit: int | None,
        remove_source_file: bool,
        priority: str,
    ) -> str:
        """Rsync a storage to a storage pool."""
        storage = get_storage(payload, storage_id)
        # Before resolving the destination, which can fail on a half-configured pool.
        storage.guard("move")
        if not StoragePool.exists(destination_storage_pool_id):
            raise Error(
                "not_found",
                f"Storage pool {destination_storage_pool_id} not found",
            )
        destination_path = storage.path_in_pool(
            StoragePool(destination_storage_pool_id)
        )
        if destination_path is None:
            raise Error(
                "not_found",
                "No pool found with the usage, it was not found to execute rsync operation",
            )
        if storage.path == destination_path:
            raise Error(
                "bad_request",
                f"Storage {storage.id} already in destination pool path {destination_path} to execute rsync operation",
            )
        try:
            return storage.rsync(
                payload["user_id"],
                destination_path,
                bwlimit,
                remove_source_file,
                priority,
            )
        except Error:
            raise
        except Exception as e:
            raise Error(*e.args)

    # ── MANAGEMENT ─────────────────────────────────────────────────────

    @staticmethod
    def stop_desktops(payload: dict, storage_id: str) -> None:
        """Stop all desktops using a storage."""
        storage = get_storage(payload, storage_id)
        domains = [domain.id for domain in storage.domains if domain.kind == "desktop"]
        desktops_stop(domains, force=True)

    @staticmethod
    def abort_operations(payload: dict, storage_id: str) -> str:
        """Abort ongoing operations for a storage."""
        storage = get_storage(payload, storage_id)
        # Idempotent no-op when the storage has no active task — the
        # Vue 2 desktop-edit modal fans this call out per attached
        # storage when the user clicks "cancel", and most attached
        # storages have nothing to abort. A task the index names but that
        # cannot be loaded is the same answer: there is nothing to abort and
        # no initiator to own it.
        task_id = current_task_id(Task._redis, storage.id)
        if not task_id:
            return ""
        # A pointer whose job RQ has dropped is the same answer: there is no
        # live job left to abort and no initiator to own it. Loaded through the
        # fetch-tolerant helper so a dangling (or status-only, which
        # ``Task.exists`` waves through) pointer is a no-op instead of a 500.
        tasks = tasks_from_ids([task_id])
        if not tasks:
            return ""
        task_agent_id = tasks[0].user_id
        # Check ownership: only the user who initiated the task or admin can abort
        if payload["role_id"] != "admin" and task_agent_id != payload["user_id"]:
            raise Error(
                "forbidden",
                "You are not authorized to cancel this operation as it was not initiated by you",
                description_code="operation_not_owned",
            )
        return storage.abort_operations(payload.get("user_id"))

    @staticmethod
    def set_path(
        payload: dict,
        storage_id: str,
        path: str,
        priority: str,
        retry: int,
    ) -> str:
        """Set path for a storage."""
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        return storage.set_path(
            payload.get("user_id"),
            path,
            priority=priority,
            retry=retry,
        )

    @staticmethod
    def delete_path(
        payload: dict,
        storage_id: str,
        path: str,
        priority: str,
        retry: int,
    ) -> str:
        """Delete path for a storage."""
        priority = check_task_priority(payload, priority)
        retry = check_task_retry(payload, retry)
        storage = get_storage(payload, storage_id)
        return storage.delete_path(
            payload.get("user_id"),
            path,
            priority=priority,
            retry=retry,
        )

    # ── DISCOVERY ──────────────────────────────────────────────────────

    @staticmethod
    def find(payload: dict, storage_id: str) -> dict:
        """Find a storage on disk."""
        storage = get_storage(payload, storage_id)
        return storage.find(payload.get("user_id"))

    @staticmethod
    def _find_one(payload: dict, storage_id: str) -> str:
        storage = get_storage(payload, storage_id)
        if storage.status == "recycled":
            raise Error(
                "precondition_required",
                f"Storage {storage_id} is in the recycle bin",
                description_code="storage_recycled",
            )
        return storage.find(payload.get("user_id"), priority="bulk")

    @staticmethod
    def batch_find(payload: dict, storage_ids: list[str]) -> dict:
        """Find several disks; report per disk what was queued or why not (a recycled one is refused)."""
        return StorageService._batch_run(
            storage_ids,
            lambda storage_id: StorageService._find_one(payload, storage_id),
        )

    @staticmethod
    def batch_find_by_status(payload: dict, status: str) -> dict:
        """Accept a find of every disk with ``status``; a notice says how it ended."""
        return StorageService._batch_after_answer(payload, "find", status)


def _after_answer(one):
    return lambda payload, storage_id: StorageService._batch_outcome(
        storage_id, lambda sid: one(payload, sid)
    )


for _action, _title, _one in (
    (
        "check",
        "Integrity checks of the {status} disks",
        StorageService._check_integrity_one,
    ),
    ("find", "Find of the {status} disks", StorageService._find_one),
    ("sparsify", "Sparsify of the {status} disks", StorageService._sparsify_one),
    ("zero_scan", "Zero scans of the {status} disks", StorageService._zero_scan_one),
    (
        "check_backing_chain",
        "Backing-chain checks of the {status} disks",
        StorageService._check_backing_chain_one,
    ),
):
    storage_batches.register(_action, _title, _after_answer(_one))
