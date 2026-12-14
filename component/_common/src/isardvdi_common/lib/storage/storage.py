#
#   Copyright © 2025 Pau Abril Iranzo, Josep Maria Viñolas Auquer, Alberto Larraz Dalmases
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


import logging
import os
import time
import traceback

from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.helpers import Helpers
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.lib.task_index import current_task_id
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.storage_pool import StoragePool
from isardvdi_common.models.task import Task
from rethinkdb import r

log = logging.getLogger(__name__)


def _on_disk_dependents_deadline():
    """Seconds the guard waits for the worker before failing closed (env ``STORAGE_ONDISK_DEPENDENTS_DEADLINE_S``, default 30)."""
    value = os.environ.get("STORAGE_ONDISK_DEPENDENTS_DEADLINE_S")
    try:
        parsed = int(value) if value else 0
    except (TypeError, ValueError):
        parsed = 0
    return parsed if parsed > 0 else 30


class StorageProcessed(RethinkSharedConnection):

    _rdb_table = "storage"

    # Desktop statuses whose qcow2 may have grown since the last
    # stop-time measurement. A desktop must be ``Started`` to write to
    # its disk, so that is the status worth re-measuring periodically.
    RUNNING_DESKTOP_STATUSES = ["Started"]

    @classmethod
    def run_integrity_coherence(cls, *, flag=True):
        """L0 integrity (read-only): flag review_coherence on a row whose owner no longer exists."""
        # the gone-disk-still-in-use reason needs the domain storage_ids multi index; left to the dependents pass
        from isardvdi_common.lib.storage import integrity

        with cls._rdb_context():
            rows = list(
                r.table(cls._rdb_table)
                .pluck("id", "status", "user_id")
                .run(cls._rdb_connection)
            )
            live_user_ids = set(
                r.table("users").get_field("id").run(cls._rdb_connection)
            )
        findings = integrity.detect_coherence(
            rows,
            live_user_ids=live_user_ids,
            storages_used_by_live_domains=set(),
        )
        if flag:
            for storage_id, action, detail in findings:
                Storage.flag_pending(
                    storage_id,
                    action,
                    found_by="the integrity coherence pass",
                    detail=detail,
                )
        return findings

    @classmethod
    def scan_pools(cls, *, priority="interactive", deadline=300, user_id="admin"):
        """Fan the read-only ``scan_backing_index`` worker out to every enabled
        pool and merge the header index it returns.

        Returns ``(index, ok, failed)``. ``ok`` is False -- and the on-disk
        levels must be treated as inconclusive -- when any pool had no live lane
        consumer, failed, or did not finish within ``deadline`` (fail closed, so
        an absent file is never read off a half scan).
        """
        from time import monotonic, sleep

        from isardvdi_common.lib import queue_coverage, queue_tiers
        from isardvdi_common.models.storage_pool import StoragePool
        from isardvdi_common.models.task import Task

        tier = queue_tiers.normalize_tier(priority, "scan_backing_index")
        pending, failed, merged, temps = {}, [], {}, []
        for pool in StoragePool.get_all():
            if getattr(pool, "enabled", True) is False:
                continue
            queue = f"storage.{pool.id}.{tier}"
            decision, ctx = queue_coverage.lane_shed_decision(Task._redis, queue)
            if decision == "reject":
                failed.append({"pool": pool.id, "reason": ctx.get("reason")})
                continue
            try:
                pending[pool.id] = Task(
                    task="scan_backing_index",
                    queue=queue,
                    user_id=user_id,
                    job_kwargs={"kwargs": {"pool_paths": [pool.mountpoint]}},
                ).id
            except Exception:
                failed.append({"pool": pool.id, "reason": "enqueue_failed"})
        end = monotonic() + deadline
        while pending and monotonic() < end:
            for pool_id, task_id in list(pending.items()):
                if not Task.exists(task_id):
                    failed.append({"pool": pool_id, "reason": "task_gone"})
                    pending.pop(pool_id)
                    continue
                task = Task(task_id)
                status = task.job_status
                if status == "finished":
                    result = task.result or {}
                    merged.update(result.get("index") or {})
                    temps.extend(result.get("temps") or [])
                    pending.pop(pool_id)
                elif status in ("failed", "stopped", "canceled"):
                    failed.append({"pool": pool_id, "reason": "task_" + status})
                    pending.pop(pool_id)
            if pending:
                sleep(0.5)
        for pool_id in pending:
            failed.append({"pool": pool_id, "reason": "timeout"})
        return merged, temps, not failed, failed

    @classmethod
    def _storage_statuses(cls, storage_ids):
        with cls._rdb_context():
            return {
                row["id"]: row.get("status")
                for row in r.table("storage")
                .get_all(*storage_ids)
                .pluck("id", "status")
                .run(cls._rdb_connection)
            }

    @classmethod
    def _live_unreadable(cls, paths):
        """The unreadable ``paths`` that are a live disk's; all of them if the rows cannot be read."""
        from isardvdi_common.lib.storage.dependents import uuid_from_path

        ids = {p: uuid_from_path(p) for p in paths}
        wanted = sorted({i for i in ids.values() if i})
        if not wanted:
            return []
        try:
            statuses = cls._storage_statuses(wanted)
        except Exception:
            log.warning("could not read the rows of %d unreadable file(s)", len(paths))
            return list(paths)
        return [
            p
            for p in paths
            if ids[p] in statuses
            and statuses[ids[p]] not in disk_actions.NON_LIVE_STATUSES
        ]

    @classmethod
    def scan_on_disk_dependents(
        cls,
        path,
        *,
        directory_path=None,
        priority="interactive",
        deadline=None,
        transitive=False,
    ):
        """The on-disk qcow2-header children of ``path`` from the workers, as ``{"dependents", "unreadable", "ok", "reason"}``; ``transitive`` follows the chain to any depth, else direct children only. ``ok`` is False (fail closed) with no lane consumer, a failed/gone task, a passed deadline, or an enabled pool no worker that answered can see."""
        from time import monotonic

        from isardvdi_common.models.storage_pool import StoragePool

        if deadline is None:
            deadline = _on_disk_dependents_deadline()
        end = monotonic() + deadline
        empty = {"dependents": [], "unreadable": []}
        rows = StoragePool._pool_rows()
        if rows is None:
            return {**empty, "ok": False, "reason": "pools_unknown"}
        pools = {
            row["mountpoint"]: row["id"]
            for row in rows
            if row.get("mountpoint") and row.get("enabled", True) is not False
        }
        pool = StoragePool.get_best_for_action(
            "backing_dependents", path=directory_path or path
        )
        dependents, unreadable = set(), set()
        unseen = sorted(pools)
        asked = set()
        pool_id = pool.id
        while True:
            if pool_id in asked:
                return {**empty, "ok": False, "reason": "pools_out_of_sight"}
            asked.add(pool_id)
            result = cls._ask_backing_dependents(
                pool_id, path, priority, transitive, unseen, end
            )
            if not result["ok"]:
                return {**empty, "ok": False, "reason": result["reason"]}
            dependents.update(result["dependents"])
            unreadable.update(result["unreadable"])
            unseen = [m for m in unseen if m in set(result["out_of_sight"])]
            if not unseen:
                break
            pool_id = pools[unseen[0]]
        return {
            "dependents": sorted(dependents),
            "unreadable": cls._live_unreadable(sorted(unreadable)),
            "ok": True,
            "reason": None,
        }

    @classmethod
    def _ask_backing_dependents(
        cls, pool_id, path, priority, transitive, mountpoints, end
    ):
        """One worker's ``backing_dependents`` of ``path``, waited for until ``end``."""
        from time import monotonic, sleep

        from isardvdi_common.lib import queue_coverage, queue_tiers
        from isardvdi_common.models.task import Task

        tier = queue_tiers.normalize_tier(priority, "backing_dependents")
        queue = f"storage.{pool_id}.{tier}"
        decision, ctx = queue_coverage.lane_shed_decision(Task._redis, queue)
        if decision == "reject":
            return {"ok": False, "reason": ctx.get("reason")}
        try:
            task_id = Task(
                task="backing_dependents",
                queue=queue,
                user_id="admin",
                job_kwargs={
                    "kwargs": {
                        "path": path,
                        "transitive": transitive,
                        "mountpoints": list(mountpoints),
                    }
                },
            ).id
        except Exception:
            return {"ok": False, "reason": "enqueue_failed"}
        while monotonic() < end:
            if not Task.exists(task_id):
                return {"ok": False, "reason": "task_gone"}
            task = Task(task_id)
            status = task.job_status
            if status == "finished":
                result = task.result or {}
                return {
                    "ok": True,
                    "dependents": result.get("dependents") or [],
                    "unreadable": result.get("unreadable") or [],
                    # a worker that predates the field could not tell: nothing it was asked is seen
                    "out_of_sight": result.get("out_of_sight", list(mountpoints)),
                }
            if status in ("failed", "stopped", "canceled"):
                return {"ok": False, "reason": "task_" + status}
            sleep(0.5)
        return {"ok": False, "reason": "timeout"}

    @classmethod
    def run_integrity_detection(cls, *, flag=True, scan_priority="interactive"):
        """Full read-only integrity pass: L0 coherence + L1/L2/L3 on-disk.

        Records findings in ``pending_actions`` and opens no file, writes no
        status and creates no row. The on-disk levels run only when the whole
        estate scanned (``ok``), so an incomplete scan never flags a file as
        missing. The L1 check is limited to rows whose file sits under a scanned
        pool, so a disk in an unscanned pool is never called absent.
        """
        from isardvdi_common.lib.storage import integrity
        from isardvdi_common.lib.storage.dependents import uuid_from_path
        from isardvdi_common.models.storage_pool import StoragePool

        with cls._rdb_context():
            raw = list(
                r.table(cls._rdb_table)
                .pluck(
                    "id",
                    "status",
                    "user_id",
                    "directory_path",
                    "type",
                    "parent",
                    "status_logs",
                    "status_time",
                )
                .run(cls._rdb_connection)
            )
            desktops = list(
                r.table("domains")
                .get_all("desktop", index="kind")
                .pluck({"create_dict": {"hardware": {"disks": True}}})
                .run(cls._rdb_connection)
            )
            live_user_ids = set(
                r.table("users").get_field("id").run(cls._rdb_connection)
            )
        rows = [
            {
                "id": row["id"],
                "status": row.get("status"),
                "user_id": row.get("user_id"),
                "path": f"{row.get('directory_path')}/{row['id']}.{row.get('type', 'qcow2')}",
                "parent": row.get("parent"),
                "status_logs": row.get("status_logs"),
                "status_time": row.get("status_time"),
            }
            for row in raw
            if row.get("directory_path")
        ]
        findings = list(
            integrity.detect_coherence(
                rows,
                live_user_ids=live_user_ids,
                storages_used_by_live_domains=set(),
            )
        )
        index, temps, ok, failed = cls.scan_pools(priority=scan_priority)
        report = {"orphan_files": [], "rsync_temps": []}
        if ok:
            roots = [
                p.mountpoint
                for p in StoragePool.get_all()
                if getattr(p, "enabled", True) is not False
            ]
            in_pool = [
                row
                for row in rows
                if any(row["path"].startswith(root) for root in roots)
            ]
            present = [row for row in in_pool if row["path"] in index]
            gone = [
                (row["id"], row["path"])
                for row in rows
                if row["status"] in integrity.GONE_STATUSES
            ]
            live_uuids = {
                uuid_from_path(row["path"])
                for row in rows
                if row["status"] not in integrity.GONE_STATUSES
            }
            findings += integrity.detect_missing_file(in_pool, index)
            findings += integrity.detect_broken_chain(present, index)
            findings += integrity.detect_on_disk_dependents(
                gone, index, live_uuids=live_uuids
            )
            desktop_ids = {
                disk.get("storage_id")
                for domain in desktops
                for disk in (
                    ((domain.get("create_dict") or {}).get("hardware") or {}).get(
                        "disks"
                    )
                    or []
                )
            }
            findings += integrity.combine_findings(
                integrity.detect_desktop_with_children(
                    [
                        (row["id"], row["path"])
                        for row in present
                        if row["id"] in desktop_ids
                        and row["status"] not in integrity.GONE_STATUSES
                    ],
                    rows,
                    index,
                ),
                integrity.detect_base_touched_after_child(rows, index),
            )
            # L5 census: files with no row and rsync debris carry no row to flag,
            # so they are reported, never marked and never turned into a row (D6).
            known_ids = {row["id"] for row in rows}
            report = {
                "orphan_files": sorted(
                    p for p in index if uuid_from_path(p) not in known_ids
                ),
                "rsync_temps": sorted(temps),
            }
        if flag:
            for storage_id, action, detail in findings:
                Storage.flag_pending(
                    storage_id,
                    action,
                    found_by="the integrity detection pass",
                    detail=detail,
                )
        return {
            "findings": findings,
            "scan_ok": ok,
            "failed_pools": failed,
            "scanned": len(index),
            "report": report,
        }

    @classmethod
    def enqueue_running_desktops_size_refresh(cls, statuses=None):
        """Enqueue a qemu-img-info refresh for the disks of running desktops.

        ``actual-size`` (physical qcow2 allocation) grows while a desktop
        runs, but the stored value is only refreshed on disk lifecycle
        events and on desktop stop (engine ``_stopped_storage_refresh``).
        A desktop that stays up for days therefore reports a stale size to
        quota/usage/analytics. This sweep mirrors the on-stop refresh but
        fleet-wide, so it can be scheduled (cron/interval) to keep
        long-running desktops' sizes current.

        Reuses ``Storage.check_backing_chain`` (the proven
        ``qemu_img_info_backing_chain -> storage_update`` chain), runs at
        the lowest storage priority, and is best-effort: it skips disks
        that are not ``ready``, read-only disks, and disks that already
        have a refresh task pending, so repeated runs never dogpile the
        task queue.

        :param statuses: Desktop statuses to treat as running. Defaults to
            :attr:`RUNNING_DESKTOP_STATUSES`.
        :type statuses: list[str] | None
        :return: Number of refresh tasks enqueued.
        :rtype: int
        """
        statuses = statuses or cls.RUNNING_DESKTOP_STATUSES
        with cls._rdb_context():
            domains = list(
                r.table("domains")
                .get_all(r.args(statuses), index="status")
                .pluck("id", "user", {"create_dict": {"hardware": {"disks": True}}})
                .run(cls._rdb_connection)
            )

        # Map each attached storage to its owning desktop's user. The
        # first running desktop that references a storage wins (a disk is
        # normally attached to a single desktop). The disks live under
        # ``create_dict.hardware`` -- there is no top-level ``hardware`` on a
        # domain, which is why ``Domain.storages`` and the engine's own on-stop
        # refresh read it there too.
        storage_users = {}
        for domain in domains:
            user_id = domain.get("user")
            hardware = (domain.get("create_dict") or {}).get("hardware") or {}
            for disk in hardware.get("disks", []):
                storage_id = disk.get("storage_id")
                if storage_id:
                    storage_users.setdefault(storage_id, user_id)

        enqueued = 0
        for storage_id, user_id in storage_users.items():
            if not Storage.exists(storage_id):
                continue
            storage = Storage(storage_id)
            if storage.status != "ready" or getattr(storage, "readonly", False):
                continue
            # Idempotency: a refresh (or any task) already in flight for
            # this storage — skip so repeated sweeps don't pile up. The index
            # is the source of truth for a row's live task (it proves the job
            # exists); the retired ``.task`` scalar is no longer written.
            pending = current_task_id(Task._redis, storage.id)
            if pending and Task(pending).pending:
                continue
            storage.check_backing_chain(
                user_id, blocking=False, retry=1, priority="background"
            )
            enqueued += 1
        return enqueued

    @classmethod
    def get_status_counts(cls, category_id=None):
        """_From /api/libv2/api_storage.py get_status()_"""
        query = r.table("storage").pluck("status", "user_id")
        if category_id:
            query = (
                query.eq_join(
                    [r.row["user_id"], category_id],
                    r.table("users"),
                    index="user_category",
                )
                .pluck("left", {"right": {"category": True}})
                .zip()
            )
        query = (
            query.group("status")
            .count()
            .ungroup()
            .map(lambda doc: {"status": doc["group"], "count": doc["reduction"]})
        )
        with cls._rdb_context():
            status = list(query.run(cls._rdb_connection))
        return status

    @classmethod
    def get_disks_ids_by_status(cls, status=None):
        """_From /api/libv2/api_storage.py get_disks_ids_by_status()_"""
        query = r.table("storage")
        if status:
            if status == "other":
                query = query.filter(
                    lambda disk: r.expr(["ready", "deleted"])
                    .contains(disk["status"])
                    .not_()
                )
            else:
                query = query.get_all(status, index="status")

        with cls._rdb_context():
            return list(query.pluck("id")["id"].run(cls._rdb_connection))

    @classmethod
    def check_census(cls, storage_ids):
        """Pre-flight census of a set of disks (one indexed read): how many have
        been checked (``last_checked_at``), carry a ``repair_leaks`` mark, or are
        ``damaged``, plus the damaged ones as ``not_moving_disks``. Used by the
        migration's "check disks first" so a run never stalls on a disk it could
        have known about."""
        empty = {"checked": 0, "leaks": 0, "corruptions": 0, "not_moving_disks": []}
        ids = list(storage_ids)
        if not ids:
            return empty
        try:
            with cls._rdb_context():
                rows = list(
                    r.table("storage")
                    .get_all(r.args(ids))
                    .pluck(
                        "id",
                        "status",
                        "last_checked_at",
                        "damage_reason",
                        "pending_actions",
                    )
                    .run(cls._rdb_connection)
                )
        except Exception:
            return empty
        damaged = [
            {"id": x["id"], "reason": x.get("damage_reason") or "damaged"}
            for x in rows
            if x.get("status") == "damaged"
        ]
        return {
            "checked": sum(1 for x in rows if x.get("last_checked_at")),
            "leaks": sum(
                1 for x in rows if "repair_leaks" in (x.get("pending_actions") or {})
            ),
            "corruptions": len(damaged),
            "not_moving_disks": damaged,
        }

    @classmethod
    def get_storages(
        cls,
        user_id=None,
        status=None,
        pluck=None,
        category_id=None,
        categories=None,
        pending_action=None,
        limit=None,
    ):
        """_From /api/libv2/api_storage.py get_disks()_"""
        query = r.table("storage")
        if pending_action:
            # Oldest first through the pending-action index (the manager's
            # "filter by pending action"); ``status`` narrows it if given.
            if status:
                query = query.get_all(
                    [status, pending_action], index="status_pending_action"
                )
            else:
                query = query.between(
                    [pending_action, r.minval],
                    [pending_action, r.maxval],
                    index="pending_action_since",
                ).order_by(index="pending_action_since")
        elif user_id:
            query = query.get_all(user_id, index="user_id")
            if status:
                query = query.filter({"status": status})
        elif status:
            query = query.get_all(status, index="status")

        if pluck:
            query = query.pluck(pluck)
        else:
            query = query.pluck(
                [
                    "id",
                    "type",
                    "status",
                    "directory_path",
                    "parent",
                    "user_id",
                    "status_logs",
                    "task",
                    "perms",
                    # why a damaged disk is damaged, so the admin table can show it
                    "damage_reason",
                    # the pending-action keys the manager's Pending column reads
                    "pending_actions",
                    {"qemu-img-info": {"virtual-size": True, "actual-size": True}},
                ]
            )
        if categories:
            query = query.filter(
                lambda disk: r.expr(categories).contains(
                    r.table("users").get(disk["user_id"].default(""))["category"]
                )
            )
        elif category_id:
            query = (
                query.eq_join(
                    [r.row["user_id"].default(""), category_id],
                    r.table("users"),
                    index="user_category",
                )
                .pluck("left", {"right": {"category": True}})
                .zip()
            )
        query = query.merge(
            lambda disk: {
                "user_name": r.table("users")
                .get(disk["user_id"].default(""))
                .default({"name": "[DELETED] " + disk["user_id"].default("")})["name"],
                "category": r.table("users")
                .get(disk["user_id"].default(""))
                .default({"category": "[DELETED]"})["category"],
                "domains": r.table("domains")
                .get_all(disk["id"], index="storage_ids")
                .count(),
                "last": r.branch(
                    disk["status_logs"].default([None]).count().eq(0),
                    None,
                    disk["status_logs"].default([None])[-1],
                ),
            }
        ).without("status_logs")

        if limit:
            query = query.limit(limit)

        with cls._rdb_context():
            storages = list(query.run(cls._rdb_connection))

        if status == "maintenance":
            for storage in storages:
                # The row's live task comes from the index, not the retired
                # ``.task`` scalar which nothing on the create path writes.
                task_id = current_task_id(Task._redis, storage["id"])
                if task_id:
                    storage["progress"] = Task(task_id).to_dict()["progress"]

        return storages

    @classmethod
    def check_storage(cls, payload, storage_id):
        """_From api/views/StorageView get_storage()_

        Check storage existence.

        :param storage_id: Storage ID
        :type storage_id: str
        """
        if not Storage.exists(storage_id):
            raise Error(
                error="not_found", description=f"Storage {storage_id} not found"
            )

        storage = Storage(storage_id)
        if payload["role_id"] == "admin":
            return storage

        if storage.user_id is None:
            raise Error(
                "not_found",
                f"Storage {storage_id} missing user_id",
                "not_found",
            )

        if storage.user_id == payload["user_id"]:
            return storage

        if payload["role_id"] == "manager":
            with cls._rdb_context():
                storage_category_id = (
                    r.table("users")
                    .get(storage.user_id)
                    .pluck("category")["category"]
                    .run(cls._rdb_connection)
                )
            if storage_category_id == payload["category_id"]:
                return storage

        owns_domains = [
            Helpers.owns_domain_id(payload, domain.id) for domain in storage.domains
        ]
        if any(owns_domains):
            return storage

        raise Error(
            "forbidden",
            "Not enough access rights for this user_id " + payload["user_id"],
            "forbidden",
        )

    @classmethod
    def get_user_ready_disks(cls, user_id):
        """_From /api/libv2/api_storage.py get_user_ready_disks()_"""
        query = (
            r.table("storage")
            .get_all([user_id, "ready"], index="user_status")
            .pluck(
                [
                    "id",
                    "user_id",
                    "user_name",
                    {"qemu-img-info": {"virtual-size": True, "actual-size": True}},
                    "status_logs",
                ],
            )
            .merge(
                lambda disk: {
                    "user_name": r.table("users")
                    .get(disk["user_id"])
                    .default({"name": "[DELETED] " + disk["user_id"]})["name"],
                    "category": r.table("users")
                    .get(disk["user_id"])
                    .default({"category": "[DELETED]"})["category"],
                    "domains": r.table("domains")
                    .get_all(disk["id"], index="storage_ids")
                    .filter({"user": user_id})
                    .pluck("id", "name", "status")
                    .coerce_to("array"),
                }
            )
        )

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def get_storage_domains(cls, storage_id):
        """_From /api/libv2/api_storage.py get_storage_domains()_"""
        with cls._rdb_context():
            return list(
                r.table("domains")
                .get_all(storage_id, index="storage_ids")
                .pluck("id", "kind", "name")
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_storage(cls, storage_id):
        """_From /api/libv2/api_storage.py get_storage()_"""
        with cls._rdb_context():
            disk = (
                r.table("storage")
                .get(storage_id)
                .merge(
                    lambda stg: {
                        "category": r.table("users").get(stg["user_id"])["category"]
                    }
                )
                .run(cls._rdb_connection)
            )
        return cls.parse_disks([disk])[0]

    @classmethod
    def add_allowed_actions(cls, rows):
        """Stamp each row with the disk actions the registry admits on it, in one query."""
        ids = [row["id"] for row in rows if row.get("id")]
        if not ids:
            return rows
        with cls._rdb_context():
            facts = {
                fact["id"]: fact
                for fact in r.expr(ids)
                .map(
                    lambda sid: {
                        "id": sid,
                        "perms": r.table("storage").get(sid)["perms"].default(None),
                        "parent": r.table("storage").get(sid)["parent"].default(None),
                        "domains": r.table("domains")
                        .get_all(sid, index="storage_ids")
                        .pluck("kind", "status")
                        .coerce_to("array"),
                        "children": r.table("storage")
                        .get_all(sid, index="parent")
                        .map(lambda s: s["status"].default(None))
                        .coerce_to("array"),
                    }
                )
                .run(cls._rdb_connection)
            }
        for row in rows:
            fact = facts.get(row.get("id")) or {}
            children = fact.get("children") or []
            row["allowed_actions"] = disk_actions.allowed_actions(
                status=row.get("status"),
                domains=[
                    (d.get("kind"), d.get("status")) for d in fact.get("domains") or []
                ],
                has_children=any(c != "deleted" for c in children),
                has_deleted_children=any(c == "deleted" for c in children),
                perms=fact.get("perms"),
                has_parent=bool(fact.get("parent")),
            )
        return rows

    @classmethod
    def get_storage_info(cls, storage_id):
        """_From /api/libv2/api_storage.py get_storage_info()_"""
        with cls._rdb_context():
            disk = r.table("storage").get(storage_id).run(cls._rdb_connection)
        if disk:
            domains = Storage(storage_id).domains
            disk["domains"] = [
                {"name": d.name, "id": d.id, "kind": d.kind} for d in domains
            ]
        return cls.parse_disks([disk])[0]

    @classmethod
    def parse_disks(cls, disks):
        """_From /api/libv2/api_storage.py parse_disks()_"""
        parsed_disks = []
        for disk in disks:
            if disk.get("qemu-img-info"):
                disk["actual_size"] = disk["qemu-img-info"]["actual-size"]
                disk["virtual_size"] = disk["qemu-img-info"]["virtual-size"]
                disk.pop("qemu-img-info")
            if disk.get("status_logs"):
                disk["last"] = disk["status_logs"][-1]["time"]
                disk.pop("status_logs")
            parsed_disks.append(disk)
        return parsed_disks

    @classmethod
    def get_domains_delete_pending(cls, category_id=None):
        """_From /api/libv2/api_storage.py get_domains_delete_pending()_"""
        query = r.table("storage").get_all("delete_pending", index="status")
        if category_id:
            query = query.filter({"last_domain_attached": {"category": category_id}})
        query = query.pluck(
            "id",
            "type",
            "status",
            "directory_path",
            "parent",
            "user_id",
            "status_logs",
            "last_domain_attached",
            {"qemu-img-info": {"virtual-size": True, "actual-size": True}},
        )
        query = query.merge(
            lambda disk: {
                "user_name": r.table("users").get(disk["user_id"])["name"],
                "category_name": r.table("categories").get(
                    r.table("users").get(disk["user_id"])["category"]
                )["name"],
            }
        )
        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def get_storage_derivatives(cls, storage_id):
        """_From /api/libv2/api_storage.py get_storage_derivatives()_"""
        total = []
        if not Storage.exists(storage_id):
            return total
        domains = Storage(storage_id).domains
        for domain in domains:
            total.append(domain.id)
            if domain.kind == "template":
                with cls._rdb_context():
                    derivative_list = list(
                        r.table("domains")
                        .get_all(domain.id, index="parents")
                        .distinct()
                        .map(
                            lambda doc: doc.merge(
                                {
                                    "storage": doc["create_dict"]["hardware"]["disks"][
                                        0
                                    ]["storage_id"]
                                }
                            )
                        )
                        .pluck("id", "storage", "status")
                        .run(cls._rdb_connection)
                    )
                for derivative in derivative_list:
                    total.append(derivative["id"])
                    d = cls.get_storage_derivatives(derivative["storage"])
                    if d:
                        total.extend(d)

        return list(set(total))

    @classmethod
    def get_storages_with_uuid(cls, category_id=None, status=None):
        """_From /api/libv2/api_storage.py get_storages_with_uuid()_"""
        query = r.table("storage")

        if category_id:
            query = (
                query.eq_join(
                    [r.row["user_id"], category_id],
                    r.table("users"),
                    index="user_category",
                )
                .pluck("left", {"right": {"category": True}})
                .zip()
            )

        query = (
            query.pluck("id", "storages_with_uuid")
            .merge(
                lambda storage: r.branch(
                    storage.has_fields("storages_with_uuid"),
                    storage["storages_with_uuid"].map(
                        lambda doc: doc.merge({"id": storage["id"]})
                    ),
                    [],
                )
            )
            .reduce(lambda acc, arr: acc.union(arr))
            .default([])
        )

        if status:
            query = query.filter({"status": status})

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def get_storages_with_uuid_status(cls, category_id=None):
        """_From /api/libv2/api_storage.py get_storages_with_uuid_status()_"""
        query = r.table("storage")

        if category_id:
            query = (
                query.eq_join(
                    [r.row["user_id"], category_id],
                    r.table("users"),
                    index="user_category",
                )
                .pluck("left", {"right": {"category": True}})
                .zip()
            )

        query = (
            query.pluck("id", "storages_with_uuid")
            .merge(
                lambda storage: r.branch(
                    storage.has_fields("storages_with_uuid"),
                    storage["storages_with_uuid"].map(
                        lambda doc: doc.merge({"id": storage["id"]})
                    ),
                    [],
                )
            )
            .reduce(lambda acc, arr: acc.union(arr))
            .default([])
        )

        query = (
            query.group("status")
            .count()
            .ungroup()
            .map(lambda doc: {"status": doc["group"], "count": doc["reduction"]})
        )

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def get_storages_by_role(cls, role):
        """_From /api/libv2/api_storage.py get_storages_by_role()_

        Get all storages with a specific role, ordered by the latest status_logs entry.

        :param role: The role to filter storages by.
        :type role: str
        :return: List of storages with the specified role, ordered by the latest status_logs entry.
        :rtype: list
        """

        with cls._rdb_context():
            return list(
                r.table("users")
                .get_all(role, index="role")
                .eq_join("id", r.table("storage"), index="user_id")
                .map(lambda doc: doc["right"])
                .merge(
                    lambda storage: {
                        "latest_status_time": storage["status_logs"][-1][
                            "time"
                        ].default(0),
                        "qemu-img-info": {
                            "full-backing-filename": storage["qemu-img-info"]
                            .default({})
                            .get_field("full-backing-filename")
                            .default(None),
                            "actual-size": storage["qemu-img-info"]
                            .default({})
                            .get_field("actual-size")
                            .default(None),
                        },
                    }
                )
                .merge(
                    lambda storage: {
                        "kind": r.table("domains")
                        .get_all(storage["id"], index="storage_ids")
                        .pluck("kind")
                        .coerce_to("array")
                        .map(lambda domain: domain["kind"])
                        .default([]),
                    }
                )
                .order_by(r.desc("latest_status_time"))
                .pluck(
                    "id",
                    "directory_path",
                    "type",
                    "kind",
                    "status",
                    {
                        "qemu-img-info": {
                            "full-backing-filename": True,
                            "actual-size": True,
                        }
                    },
                    "latest_status_time",
                )
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_storage_actual_size(cls, storage_id):
        with cls._rdb_context():
            return (
                r.table(cls._rdb_table)
                .get(storage_id)
                .pluck("qemu-img-info")
                .default({})
                .get_field("qemu-img-info")
                .default({})
                .get_field("actual-size")
                .default(0)
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_storage_row(cls, storage_id: str) -> dict | None:
        """Return the raw ``storage`` row by id (or ``None`` if missing).

        Bypasses the ``Storage`` model wrapper, which can't be cast to
        ``dict()`` directly because ``RethinkCustomBase.__getattr__``
        returns ``None`` for unknown attributes — calling the builtin
        ``dict()`` then dispatches to ``None()`` and dies. Endpoints
        that need the wire-shape row use this helper instead.
        """
        with cls._rdb_context():
            return r.table(cls._rdb_table).get(storage_id).run(cls._rdb_connection)

    @classmethod
    def batch_stop_desktops_by_kind_ids(
        cls,
        desktop_ids: list[str],
        update_data: dict,
        current_status: str,
        batch_size: int = 20,
    ) -> None:
        """Update ``status`` on every desktop in ``desktop_ids`` whose
        current row state is ``current_status``.

        Backs the storage-action "stop these desktops" path: the rows
        live in ``domains`` keyed by ``kind_ids`` (``[kind, id]``).
        ``update_data`` is the partial update applied to matched rows
        (typically ``{"status": new_status, "accessed": <ts>}``).

        Batched via ``batch_size`` because ``get_all`` with hundreds of
        keys produces a single large rdb cursor; chunking keeps memory
        bounded on big bulk-stop calls. Caller decides whether to sleep
        between batches.
        """
        for i in range(0, len(desktop_ids), batch_size):
            batch_ids = desktop_ids[i : i + batch_size]
            keys = [["desktop", d_id] for d_id in batch_ids]
            with cls._rdb_context():
                r.table("domains").get_all(*keys, index="kind_ids").filter(
                    {"status": current_status}
                ).update(update_data).run(cls._rdb_connection)
