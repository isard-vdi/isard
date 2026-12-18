#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2023 Simó Albert i Beltran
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

import logging
import os
from enum import Enum
from time import time
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import uuid4

from cachetools import cached
from isardvdi_common.connections.rethink_custom_base_factory import RethinkCustomBase
from isardvdi_common.helpers import qcow2_geometry
from isardvdi_common.helpers.default_storage_pool import DEFAULT_STORAGE_POOL_ID
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.lib import queue_coverage, queue_tiers
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.lib.storage.storage_pools.paths import build_category_pool_dir
from isardvdi_common.lib.task_index import current_task_id, drop_index
from isardvdi_common.models.storage_pool import StoragePool
from isardvdi_common.models.user import User
from pydantic import BaseModel, Field
from rethinkdb import r
from rq.job import JobStatus

from ..schemas.storage import *
from . import domain
from .task import Task

log = logging.getLogger(__name__)


# Installation policy, not a per-host fact: resolved by the enqueuer so an identical operation is
# not refused on one storage node and accepted on another.
def storage_min_free_bytes():
    """Resolve STORAGE_MIN_FREE_BYTES to an int, validating it.

    Raises ``ValueError`` on a malformed value (e.g. a human-readable ``1G`` --
    a plausible typo, since the geometry vars two lines above it in the cfg ARE
    human-readable). Callers resolve this BEFORE flipping the row to maintenance
    and the apiv4 boot check calls it too, so a typo fails loudly instead of
    500ing every convert/disconnect after the row is already stuck in
    maintenance.
    """
    raw = os.environ.get("STORAGE_MIN_FREE_BYTES")
    if raw in (None, ""):
        return 1 << 30
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"STORAGE_MIN_FREE_BYTES={raw!r} is not an integer number of bytes"
        )
    if value < 0:
        raise ValueError(f"STORAGE_MIN_FREE_BYTES={raw!r} must be >= 0")
    return value


def _check_interactive_max_clusters():
    """Allocated-cluster ceiling under which a standalone check runs on the
    interactive lane; env-tunable, falling back to the queue_tiers default."""
    raw = os.environ.get("STORAGE_CHECK_INTERACTIVE_MAX_CLUSTERS")
    try:
        return (
            int(raw)
            if raw not in (None, "")
            else queue_tiers.CHECK_INTERACTIVE_MAX_CLUSTERS
        )
    except (TypeError, ValueError):
        return queue_tiers.CHECK_INTERACTIVE_MAX_CLUSTERS


# Owner category is resolved on every storage-task produce; cache per user so a
# burst of produces for one owner does not re-hit rethinkdb.
_owner_category_cache = SynchronizedTTLCache(maxsize=4096, ttl=60)


@cached(_owner_category_cache)
def _owner_category(user_id):
    owner = User.get(user_id)
    return owner.get("category") if owner else None


class DiskEffect(str, Enum):
    """What an action does to the disk FILE, and so what must be re-measured.

    The stored ``qemu-img-info`` is a snapshot: nothing watches the filesystem,
    so a row is only as current as the last measurement. An action that changes
    the file without re-measuring leaves the row lying -- silently, because the
    task still succeeds. ``convert`` did exactly that: it writes a flat image
    and its chain ended at ``update_status``, so the destination reached its
    final status with no ``qemu-img-info`` at all and counted as zero bytes
    against every quota.

    Declaring the effect is what makes the omission impossible to repeat: a new
    action cannot be added without answering the question, because
    :data:`DISK_EFFECTS` is asserted to cover every task-creating method.
    """

    #: The file is untouched, or it is going away, or the action IS the
    #: measurement. Nothing to re-measure afterwards.
    NONE = "none"
    #: The bytes change but the backing file and the location do not (resize,
    #: sparsify, a write into the guest). Needs a fresh ``qemu-img-info``.
    SIZE = "size"
    #: The file is replaced, or its backing file changes (create, convert,
    #: disconnect). Needs a fresh ``qemu-img-info`` AND the parent re-resolved.
    CHAIN = "chain"
    #: Same bytes at a new location. Nothing to re-measure, but every path the
    #: row records -- ``directory_path`` and the paths inside ``qemu-img-info``
    #: -- has to follow the file.
    PATH = "path"


#: What the dig_holes task raises when the file reads back differently after the dig.
DIG_HOLES_MISMATCH = "reads differently after the dig"


def base_change_expired(mark, now=None):
    """Whether a prepared copy has waited longer than the installation lets it."""
    from isardvdi_common.lib.storage.sweep import SWEEP_DEFAULTS
    from isardvdi_common.models.config import Config

    days = {**SWEEP_DEFAULTS, **(Config.get_storage_sweep_config() or {})}[
        "pending_change_max_days"
    ]
    return (now or time()) - int(mark.get("since") or 0) > int(days) * 86400


#: The reconcile retries exactly these and the engine decides ``Stopped``
#: against ``Failed`` from them: one list, or the two drift.
RECOVERABLE_STATUSES = ("maintenance", "creating")


def verdict_for_blocked_disks(statuses):
    """``Stopped`` while every blocker can still become ready, else ``Failed``."""
    return (
        "Stopped"
        if all(status in RECOVERABLE_STATUSES for status in statuses)
        else "Failed"
    )


#: Every pending action a disk can carry: who may flag it and what clears it.
#: ``test_pending_actions_contract`` fails when the enum and this table drift.
PENDING_ACTIONS = {
    "repair_leaks": {
        "flagged_by": ("migration verify gate", "a user action on the desktop"),
        "cleared_by": "qemu-img check -r leaks",
    },
    "review_damage": {
        "flagged_by": (
            "migration verify gate",
            "a storage refresh that found the file but could not open it",
            "a dig_holes that read back differently",
        ),
        "cleared_by": "an admin decision",
    },
    "sparsify": {
        "flagged_by": ("a storage refresh that measured growth",),
        "cleared_by": "sparsify",
    },
    "dig_holes": {
        "flagged_by": (
            "a zero scan that counted enough zeros",
            "a dig_holes that failed",
        ),
        "cleared_by": "dig_holes",
    },
    "check_integrity": {
        "flagged_by": (
            "a dig_holes that stopped after it began punching",
            "a user action on the desktop",
        ),
        "cleared_by": "a qemu-img check that reaches a verdict",
    },
    "rebase_backing": {
        "flagged_by": ("check_backing_chain",),
        "cleared_by": "rebase",
    },
    "remeasure": {
        "flagged_by": ("a task with a DiskEffect the chain did not refresh",),
        "cleared_by": "qemu_img_info",
    },
    "delete_backup": {
        "flagged_by": ("storage cleanup", "migration release"),
        "cleared_by": "delete",
    },
    "check_inconclusive": {
        "flagged_by": ("a qemu-img check or repair that reached no verdict",),
        "cleared_by": "a qemu-img check that reaches one",
    },
    "review_coherence": {
        "flagged_by": (
            "the integrity coherence pass",
            "a check_integrity that finds the row's file gone",
        ),
        "cleared_by": "an admin decision, or a check that finds the file",
    },
    "review_dependents": {
        "flagged_by": (
            "the integrity on-disk dependents scan",
            "the integrity desktop-with-children scan",
            "the integrity base-modified-after-child scan",
        ),
        "cleared_by": "an admin decision",
    },
    "find": {
        "flagged_by": ("a storage refresh that did not find the file",),
        "cleared_by": "find",
    },
    "swap_base": {
        "flagged_by": ("a base change whose copy was prepared and verified",),
        "cleared_by": "swap_base, or the discard of the copy",
    },
}


#: Flag ``sparsify`` when a disk's actual-size grows at least this much since its
#: last measurement -- 256 MiB clears the journal a bare start/stop moves.
SPARSIFY_GROWTH_BYTES = 256 * 1024 * 1024
#: Growth over a baseline older than this is organic data, not a sparsify signal.
SPARSIFY_GROWTH_MAX_BASELINE_AGE_S = 7 * 24 * 3600
#: The zeros a scan must count before the disk is flagged dig_holes.
DIG_HOLES_SLACK_BYTES = 256 * 1024 * 1024
#: The checks ``health.checked_at`` is the oldest of; a missing one counts as never.
HEALTH_CHECKS = ("integrity", "zeros")


#: Every :class:`Storage` method that creates a task, and what it does to the
#: file. Kept beside the actions so it is edited in the same breath as them;
#: ``test_disk_effects_contract`` fails when a task-creating method is missing.
DISK_EFFECTS = {
    "find": DiskEffect.NONE,
    "check_backing_chain": DiskEffect.NONE,
    "check_integrity": DiskEffect.NONE,
    "zero_scan": DiskEffect.NONE,
    "rsync": DiskEffect.PATH,
    "mv": DiskEffect.PATH,
    "task_delete": DiskEffect.NONE,
    "increase_size": DiskEffect.SIZE,
    "virt_win_reg": DiskEffect.SIZE,
    "sparsify": DiskEffect.SIZE,
    "dig_holes": DiskEffect.SIZE,
    "repair": DiskEffect.SIZE,
    # the base is only read; the copy is a new hidden file
    "prepare_base_change": DiskEffect.NONE,
    "apply_base_change": DiskEffect.SIZE,
    "discard_base_change": DiskEffect.NONE,
    "disconnect_chain": DiskEffect.CHAIN,
    "convert": DiskEffect.CHAIN,
    "recreate": DiskEffect.CHAIN,
    "create_new_storage": DiskEffect.CHAIN,
    "enqueue_disk_creation_chain_for_domain": DiskEffect.CHAIN,
    "enqueue_template_creation_chain_from_desktop": DiskEffect.CHAIN,
    "enqueue_registry_download_chain_for_domain": DiskEffect.CHAIN,
    # A cancelled operation can leave the file half-written or already
    # replaced, so what is on disk after an abort is unknown by definition.
    "abort_operations": DiskEffect.CHAIN,
    "set_path": DiskEffect.PATH,
    "delete_path": DiskEffect.NONE,
}


class StorageModel(BaseModel):
    usage: str
    storage_type: Literal["qcow2", "vmdk"] = "qcow2"
    parent: Optional[str]
    size: str
    user_id: Optional[str] = None
    perms: List[Literal["r", "w"]]
    directory_path: str
    qemu_img_info: Optional[QemuImgInfo] = None
    status: str
    damage_reason: Optional[str] = None
    #: {action: {since, found_by, detail}} -- see PENDING_ACTIONS
    pending_actions: Optional[Dict[str, Dict[str, Any]]] = None
    status_logs: List[Dict[str, Any]] = []
    status_time: Optional[float]
    task: Optional[str]
    type: Literal["qcow2", "vmdk"]
    id: str = Field(default_factory=lambda: str(uuid4()))
    qcow2_geometry: Optional[Dict[str, str]] = Field(
        default=None,
        description=(
            "The installation geometry policy in effect when the disk was "
            "written: {cluster_size, extended_l2, lazy_refcounts, preallocation}. "
            "The applied preallocation can differ from the recorded one (a "
            "compressed convert omits it). Absent on rows written before this "
            "field existed, and on registry downloads -- a downloaded disk arrives "
            "byte-for-byte over curl and qemu-img never touches it, so its geometry "
            "is whatever the publisher wrote. Absence is an acceptable signal, not "
            "an error."
        ),
    )


def get_storage_id_from_path(path):
    """
    Get Storage ID from path.

    :param path: Path of storage
    :type path: str
    :return: Storage ID
    :rtype: str
    """
    return path.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def get_queue_from_storage_pools(storage_pool_origin, storage_pool_destination):
    if storage_pool_origin == storage_pool_destination:
        queue = storage_pool_origin.id
    else:
        storage_pool_ids = [storage_pool_origin.id, storage_pool_destination.id]
        storage_pool_ids.sort()
        queue = ":".join(storage_pool_ids)
    return queue


def new_storage_directory_path(user_id, pool_usage):
    """
    Create a new storage path.

    :param user_id: User ID
    :type user_id: str
    :param pool_usage: Storage pool_usage: desktop or template
    :type pool_usage: str
    """
    from isardvdi_common.helpers.error_factory import Error

    storage_pool = StoragePool.get_by_user_kind(user_id, pool_usage)
    if storage_pool.id == DEFAULT_STORAGE_POOL_ID:
        return f"{storage_pool.mountpoint}/{storage_pool.get_usage_path(pool_usage)}"
    # A non-default (category) pool nests disks under the owner's category. If
    # the owner is gone the previous code fell through and returned None, which
    # produced a "None/<id>.qcow2" path on disk. Fail loudly instead.
    if not User.exists(user_id):
        raise Error(
            "precondition_required",
            f"Cannot resolve storage path: user {user_id} does not exist",
        )
    category = User(user_id).category
    if not category:
        raise Error(
            "precondition_required",
            f"Cannot resolve storage path: user {user_id} has no category",
        )
    return build_category_pool_dir(
        storage_pool.mountpoint, category, storage_pool.get_usage_path(pool_usage)
    )


def _release_step(storage_id, action, always=False):
    """The core step that returns the domains ``action`` parked to ``Stopped``."""
    return {
        "queue": "core",
        "task": "release_maintenance",
        "job_kwargs": {
            "kwargs": {"storage_id": storage_id, "action": action, "always": always}
        },
    }


class Storage(RethinkCustomBase):
    """
    Manage Storage Objects

    Use constructor with keyword arguments to create new Storage Objects or
    update an existing one using id keyword. Use constructor with id as
    first argument to create an object representing an existing Storage Object.
    """

    _rdb_table = "storage"

    @classmethod
    def delete(cls, document_id):
        deleted = super().delete(document_id)
        if deleted:
            drop_index(Task._redis, document_id)
        return deleted

    @classmethod
    def delete_document_if(cls, document_id, *, field, values):
        deleted = super().delete_document_if(document_id, field=field, values=values)
        if deleted:
            drop_index(Task._redis, document_id)
        return deleted

    @classmethod
    def new_dict(cls, user_id, pool_usage, parent_id=None, format="qcow2") -> "Storage":
        """
        Create a new storage dictionary.

        :param user_id: User ID
        :type user_id: str
        :param pool_usage: Storage pool_usage: desktop or template
        :type pool_usage: str
        :param parent_id: Parent ID
        :type parent_id: str
        """
        from isardvdi_common.helpers.error_factory import Error

        if parent_id and not cls.exists(parent_id):
            raise Error(
                "precondition_required",
                f"Parent {parent_id} does not exist",
                description_code="parent_storage_not_found",
            )

        storage_dict = {
            "id": str(uuid4()),
            "type": format,
            "directory_path": new_storage_directory_path(user_id, pool_usage),
            "parent": parent_id,
            "user_id": user_id,
            "status": "non_existing",
            # A raw insert never goes through ``__setattr__``, which is the only
            # thing that stamps this, and the reconcile's status grace reads it.
            "status_time": time(),
            "perms": ["r", "w"] if pool_usage == "desktop" else ["r"],
            "status_logs": [],
        }

        return Storage.init_document(**storage_dict)

    @property
    def path(self):
        """
        Returns the path of storage.
        """
        return f"{self.directory_path}/{self.id}.{self.type}"

    @classmethod
    def flag_pending(
        cls, storage_id, action, found_by, detail=None, if_absent=False, since=None
    ):
        """Mark that ``storage_id`` needs ``action`` done to it. Idempotent: a
        second flag of the same action keeps the first ``since``; ``since``
        stands in for it when the mark is gone. With ``if_absent`` a mark
        already there is left exactly as it is."""
        if action not in PENDING_ACTIONS:
            raise ValueError(f"unknown pending action {action!r}")

        def mark(row):
            return {
                "pending_actions": {
                    action: {
                        "since": row["pending_actions"][action]["since"].default(
                            int(since or time())
                        ),
                        "found_by": found_by,
                        "detail": detail or {},
                        "found_at": int(time()),
                    }
                }
            }

        change = mark
        if if_absent:
            change = lambda row: r.branch(
                row["pending_actions"][action].default(None).eq(None), mark(row), {}
            )
        with cls._rdb_context():
            return (
                r.table(cls._rdb_table)
                .get(storage_id)
                .update(change)
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_pending(cls, storage_id, action, found_by=None):
        """Drop the ``action`` mark; with ``found_by``, only a mark that finder left."""

        def drop(row):
            cleared = row.without({"pending_actions": {action: True}})
            if found_by is None:
                return cleared
            return r.branch(
                row["pending_actions"][action]["found_by"].default(None) == found_by,
                cleared,
                row,
            )

        with cls._rdb_context():
            return (
                r.table(cls._rdb_table)
                .get(storage_id)
                .replace(drop)
                .run(cls._rdb_connection)
            )

    @classmethod
    def pending_ids(cls, action, status=None, limit=None):
        """Ids of the disks with ``action`` pending, oldest first, through the
        ``pending_action_since`` index, or ``status_pending_action_since`` when
        ``status`` narrows it. Never a table scan."""
        with cls._rdb_context():
            if status is None:
                query = (
                    r.table(cls._rdb_table)
                    .between(
                        [action, r.minval],
                        [action, r.maxval],
                        index="pending_action_since",
                    )
                    .order_by(index="pending_action_since")
                )
            else:
                query = (
                    r.table(cls._rdb_table)
                    .between(
                        [status, action, r.minval],
                        [status, action, r.maxval],
                        index="status_pending_action_since",
                    )
                    .order_by(index="status_pending_action_since")
                )
            if limit:
                query = query.limit(limit)
            return list(query["id"].run(cls._rdb_connection))

    @classmethod
    def ready_ids_needing_check(cls, checked_before, limit=None):
        """Ids of ready disks whose last integrity check is older than
        ``checked_before`` (epoch) or that were never checked, oldest first
        through the ``status_integrity_checked`` index, bounded by ``limit``."""
        with cls._rdb_context():
            query = (
                r.table(cls._rdb_table)
                .between(
                    ["ready", r.minval],
                    ["ready", int(checked_before)],
                    index="status_integrity_checked",
                )
                .order_by(index="status_integrity_checked")
            )
            if limit:
                query = query.limit(limit)
            return list(query["id"].run(cls._rdb_connection))

    @classmethod
    def zeros_due_ids(cls, limit=None):
        """Ids of ready disks due a zero scan, least recently scanned first,
        through the partial ``status_zeros_due`` index."""
        with cls._rdb_context():
            query = (
                r.table(cls._rdb_table)
                .between(
                    ["ready", r.minval], ["ready", r.maxval], index="status_zeros_due"
                )
                .order_by(index="status_zeros_due")
            )
            if limit:
                query = query.limit(limit)
            return list(query["id"].run(cls._rdb_connection))

    @property
    def pool(self):
        """
        Returns the storage pool of storage.
        """
        pools = StoragePool.get_by_path(self.directory_path)
        if not pools:
            # get_by_path already falls back to the default pool, so this only
            # triggers in the degenerate case where even the default pool row is
            # missing. Return the default pool object instead of crashing on an
            # empty-list [0] index (which broke every operation on a disk whose
            # pool had been removed).
            return StoragePool(DEFAULT_STORAGE_POOL_ID)
        return pools[0]

    @property
    def pool_usage(self):
        """
        Returns the storage pool usage of storage.
        """
        return self.pool.get_usage_by_path(self.directory_path)

    def _require_category(self):
        """
        Return the owner's category or raise if it cannot be resolved.

        Non-default pools nest disks under the owner's category. A missing
        category (deleted owner) would otherwise produce a literal
        "<mountpoint>/None/..." path, so fail loudly instead.
        """
        from isardvdi_common.helpers.error_factory import Error

        category = self.category
        if not category:
            raise Error(
                "precondition_required",
                f"Cannot resolve storage path: storage {self.id} owner has no category",
                description_code="storage_owner_no_category",
            )
        return category

    def path_in_pool(self, storage_pool):
        """
        Map storage path to Storage Pool path.

        :param storage: Storage object
        :type storage: Storage
        :return: Path
        :rtype: str
        """
        if self.pool_usage is None:
            return None
        if storage_pool.id == DEFAULT_STORAGE_POOL_ID:
            return f"{storage_pool.mountpoint}/{storage_pool.get_usage_path(self.pool_usage)}/{self.id}.{self.type}"
        directory = build_category_pool_dir(
            storage_pool.mountpoint,
            self._require_category(),
            storage_pool.get_usage_path(self.pool_usage),
        )
        return f"{directory}/{self.id}.{self.type}"

    def directory_path_as_usage(self, usage):
        """
        Returns the path of storage if it was used as the given usage.

        :param usage: The usage to be used
        :type usage: str
        """
        from isardvdi_common.helpers.error_factory import Error

        if usage not in ["desktop", "template"]:
            raise Error(
                "bad_request",
                f"Usage {usage} must be desktop or template",
                description_code="storage_invalid_usage",
            )

        # Resolve usage from the directory, not self.path (which includes the
        # "<id>.<type>" filename). get_usage_by_path tolerates a trailing
        # filename now, but passing the directory makes the intent explicit and
        # avoids re-deriving a fresh random path when the usage already matches.
        if self.pool.get_usage_by_path(self.directory_path) == usage:
            return self.directory_path

        return new_storage_directory_path(self.user_id, usage)

    def set_storage_pool(self, storage_pool):
        """
        Change storage pool.

        :param storage_pool: Storage Pool object
        :type storage_pool: isardvdi_common.models.storage_pool.StoragePool
        """
        if self.pool == storage_pool:
            return
        if self.pool_usage is None:
            return None

        if storage_pool.id == DEFAULT_STORAGE_POOL_ID:
            self.directory_path = f"{storage_pool.mountpoint}/{storage_pool.get_usage_path(self.pool_usage)}"
        else:
            self.directory_path = build_category_pool_dir(
                storage_pool.mountpoint,
                self._require_category(),
                storage_pool.get_usage_path(self.pool_usage),
            )

    def get_storage_pool_path(self, storage_pool):
        """
        Get storage in pool.

        :param storage_pool: Storage Pool object
        :type storage_pool: isardvdi_common.models.storage_pool.StoragePool
        """
        if self.pool_usage is None:
            return None

        if storage_pool.id == DEFAULT_STORAGE_POOL_ID:
            return f"{storage_pool.mountpoint}/{storage_pool.get_usage_path(self.pool_usage)}"
        else:
            return build_category_pool_dir(
                storage_pool.mountpoint,
                self._require_category(),
                storage_pool.get_usage_path(self.pool_usage),
            )

    @classmethod
    def get_children(cls, storage_ids, include_deleted=False):
        """
        Returns the direct children of every id in ``storage_ids`` — one
        indexed query for the whole batch, not one per id.

        This is the single place the "what depends on this disk?" question
        is answered; every property below is expressed in terms of it so
        the guards, the delete cascade and the API count cannot drift apart
        again.

        ``include_deleted=False`` (the default, and what every guard has
        always used) drops rows in status ``deleted``, on the premise that
        a genuinely gone child must not keep blocking its parent. That
        premise does not always hold: a recycle-bin purge run with ``move``
        renames the qcow2 into ``deleted/`` instead of unlinking it, so the
        copy survives on disk still carrying its ``backing_file=`` link.
        Pass ``True`` where those rows matter — they are invisible to the
        default, and that is how they end up stranded.

        :param storage_ids: Ids whose direct children are wanted
        :type storage_ids: list
        :param include_deleted: Also return rows in status ``deleted``
        :type include_deleted: bool
        :return: List of Storage objects
        :rtype: list
        """
        storage_ids = list(dict.fromkeys(storage_ids))
        if not storage_ids:
            return []
        return cls.get_index(
            storage_ids,
            index="parent",
            filter=None if include_deleted else (lambda s: s["status"] != "deleted"),
        )

    @property
    def children(self):
        """
        Returns the non-deleted storages that have this storage as parent.
        """
        return Storage.get_children([self.id])

    def dependent_levels(self, include_deleted=False):
        """
        Returns the storages that depend on this one as a backing file,
        grouped by distance: ``[[children], [grandchildren], ...]``.

        One indexed lookup per level rather than one per node, which is
        what the previous hand-rolled walk did.

        The walk is cycle-guarded: ``parent`` is a plain field with no
        referential integrity, so a corrupt row pointing back up its own
        chain would otherwise loop until the process died.

        Reversing the levels gives leaf-to-root — the only order in which
        no intermediate step leaves a child without its parent.

        :param include_deleted: Also walk rows in status ``deleted``
        :type include_deleted: bool
        :return: List of lists of Storage objects, nearest level first
        :rtype: list
        """
        levels = []
        seen = {self.id}
        frontier = [self.id]
        while frontier:
            level = [
                child
                for child in Storage.get_children(
                    frontier, include_deleted=include_deleted
                )
                if child.id not in seen
            ]
            if not level:
                break
            seen.update(child.id for child in level)
            levels.append(level)
            frontier = [child.id for child in level]
        return levels

    def dependents(self, include_deleted=False):
        """
        Returns every storage that transitively depends on this one as a
        backing file, nearest first.
        NOTE: Does not include the storage itself.

        :param include_deleted: Also return rows in status ``deleted``
        :type include_deleted: bool
        :return: List of Storage objects
        :rtype: list
        """
        return [
            child
            for level in self.dependent_levels(include_deleted=include_deleted)
            for child in level
        ]

    @property
    def derivatives(self):
        """
        Returns all the storages that have this storage as a parent,
        recursively including all descendant children (leaf nodes).
        NOTE: Does not include the storage itself.
        """
        return self.dependents()

    @property
    def parents(self):
        """
        Returns the storage parents hierarchy.

        A ``parent`` field that is missing from the storage table or whose
        value is not a UUID (e.g. a path string left over from older code
        paths) terminates the walk silently rather than raising — the chain
        on disk is still readable via the ``backing_file=`` link, but the
        parent object isn't available as a Storage instance.
        """
        if self.parent is None:
            return []
        if not Storage.exists(self.parent):
            return []
        parent_obj = Storage(self.parent)
        return [parent_obj] + parent_obj.parents

    @property
    def operational(self):
        """
        Returns True if the storage chain statuses are ready, otherwise False.
        """
        if self.parent is None:
            return True
        return all([storage.status == "ready" for storage in self.parents])

    @property
    def domains(self):
        """
        Returns the domains using this storage.
        """
        return domain.Domain.get_with_storage(self)

    def domains_dependents(self, include_deleted=False):
        """
        Returns the domains attached to every transitive dependent of this
        storage, in one indexed query.
        NOTE: Does not include the storage's own domains.

        Takes the same ``include_deleted`` as the walk it is built on, so a
        caller that reaches through already-deleted rows for the disks
        reaches the same distance for their domains. Answering the two
        halves of "what breaks if this disk goes" at different depths is
        how a disk ends up marked and the desktop on it left looking
        startable.

        :param include_deleted: Also walk rows in status ``deleted``
        :type include_deleted: bool
        :return: List of Domain objects
        :rtype: list
        """
        return domain.Domain.get_with_storages(
            [storage.id for storage in self.dependents(include_deleted=include_deleted)]
        )

    @property
    def domains_derivatives(self):
        """
        Returns all domains attached to the storage and its descendants recursively.
        NOTE: Does not include the storage domains itself.
        """
        return self.domains_dependents()

    @property
    def category(self):
        """The category of the storage owner (user_id), or None if the owner no
        longer exists. Cached per user (see ``_owner_category``); this is on the
        per-produce hot path."""
        return _owner_category(self.user_id)

    @classmethod
    def create_from_path(cls, path, user_id):
        """
        Create Storage from path.

        :param path: Path of storage
        :type path: str
        :param user_id: User ID of the storage owner
        :type user_id: str
        :return: Storage object
        :rtype: isardvdi_common.models.storage.Storage
        """
        existing = cls.get_by_path(path)
        if existing:
            return existing
        return Storage.init_document(
            id=get_storage_id_from_path(path),
            type=path.rsplit(".", 1)[-1],
            directory_path=path.rsplit("/", 1)[0],
            status="ready",
            user_id=user_id,
            parent=None,
            perms=["r"],
            status_logs=[{"time": int(time()), "status": "created"}],
        )

    @classmethod
    def get_by_path(cls, path):
        """
        Get storage by path.

        :param path: Path of storage
        :type path: str
        :return: Storage object
        :rtype: isardvdi_common.models.storage.Storage
        """
        storage_id = get_storage_id_from_path(path)
        if cls.exists(storage_id):
            return cls(storage_id)
        return cls._get_by_legacy_path(path)

    @classmethod
    def _get_by_legacy_path(cls, path: str) -> Optional["Storage"]:
        # pre-UUID rows keep a path-form id: try each (directory_path, id) split
        name, dot, ext = path.rpartition(".")
        if not dot:
            return None
        segments = name.split("/")
        for split in range(1, len(segments) - 1):
            directory_path = "/".join(segments[:split])
            candidate_id = "/".join(segments[split:])
            if not directory_path or not candidate_id:
                continue
            doc = cls.get(candidate_id)
            if (
                doc
                and doc.get("directory_path") == directory_path
                and doc.get("type") == ext
            ):
                return cls.build_from(doc)
        return None

    @classmethod
    def write_reading(cls, reading, observer=False, read_at=None):
        """Write a task's reading of the disk in one operation. Its status is
        dropped, its measurements kept, when the row is in the recycle bin, when
        the row is ``damaged`` and the reading is not a deletion (only a check
        verdict, :meth:`write_check`, or a repair clears damage), when an
        ``observer`` reads a row some chain holds in ``maintenance``, or when
        the row was deleted after the reading started (``read_at``). An
        ``observer`` never writes ``deleted``: its status is dropped.
        Returns the row's status afterwards, or None when there is no row."""
        data = {k: v for k, v in reading.items() if k != "id"}
        if observer and data.get("status") == "deleted":
            del data["status"]
        if "qemu-img-info" in data:
            # stamp when this size was read, so the sparsify-growth rule can tell a
            # recent baseline from one too old to read a delta against
            data["qemu_img_info_at"] = int(read_at if read_at is not None else time())
        change = data
        if "status" in data:
            data["status_time"] = time()

            def change(row):
                status = row["status"].default(None)
                keep = status.eq("recycled")
                if observer:
                    keep = keep.or_(status.eq("maintenance"))
                if data["status"] != "deleted":
                    # qemu-img info opens a corrupt qcow2 that check rejects
                    keep = keep.or_(status.eq("damaged"))
                if read_at is not None and data["status"] != "deleted":
                    keep = keep.or_(
                        status.eq("deleted").and_(
                            row["status_time"].default(0).gt(read_at)
                        )
                    )
                return r.branch(
                    keep, r.expr(data).without("status", "status_time"), data
                )

        with cls._rdb_context():
            result = (
                r.table(cls._rdb_table)
                .get(reading["id"])
                .update(change, return_changes="always")
                .run(cls._rdb_connection)
            )
        new = next(
            (c["new_val"] for c in result.get("changes") or [] if c.get("new_val")),
            None,
        )
        if new is None:
            return None
        return new.get("status")

    @classmethod
    def write_status(cls, storage_id, status):
        """Write a chain's final status in one operation. A row in the recycle
        bin, or deleted, only takes ``deleted``. Returns the row's status
        afterwards, or None when there is no row."""
        data = {"status": status, "status_time": time()}
        change = data
        if status != "deleted":
            change = lambda row: r.branch(
                r.expr(["recycled", "deleted"]).contains(row["status"].default(None)),
                {},
                data,
            )
        with cls._rdb_context():
            result = (
                r.table(cls._rdb_table)
                .get(storage_id)
                .update(change, return_changes="always")
                .run(cls._rdb_connection)
            )
        new = next(
            (c["new_val"] for c in result.get("changes") or [] if c.get("new_val")),
            None,
        )
        if new is None:
            return None
        return new.get("status")

    @classmethod
    def _health(cls, row, check, value, replace=True):
        """The ``health`` update writing ``check`` and recomputing ``checked_at``.

        ``replace=False`` merges ``value`` instead, for an update inside ``r.branch``,
        where ReQL refuses ``r.literal``."""
        checks = row["health"]["checks"].default({}).merge({check: value})
        return {
            "health": {
                "checks": {check: r.literal(value) if replace else value},
                "checked_at": r.expr(
                    [checks[name]["at"].default(0) for name in HEALTH_CHECKS]
                ).min(),
            }
        }

    @classmethod
    def write_zeros(cls, storage_id, actual_size, reclaimable=None, result="ok"):
        """Record a zero scan in ``health.checks.zeros``, never creating a row. A
        reclaimable figure above the allocated size cannot be real; clamp it so no
        reader (web, sweep, priorities) ever trusts a stale over-count."""
        size = int(actual_size or 0)
        if reclaimable is not None:
            reclaimable = max(0, min(int(reclaimable), size))
        value = {
            "at": int(time()),
            "result": result,
            "reclaimable_bytes": reclaimable,
            "actual_size_at_scan": size,
        }
        with cls._rdb_context():
            r.table(cls._rdb_table).get(storage_id).update(
                lambda row: cls._health(row, "zeros", value)
            ).run(cls._rdb_connection)

    @classmethod
    def _zeros_value_after_dig(cls, after):
        """The ``health.checks.zeros`` a finished dig records: it gave back every
        zero block it found, so nothing is left to reclaim; stamped, with the
        post-dig allocated size."""
        return {
            "at": int(time()),
            "result": "ok",
            "reclaimable_bytes": 0,
            "actual_size_at_scan": int(after or 0),
        }

    @classmethod
    def apply_dig_result(cls, storage_id, after):
        """Record a finished dig in ``health.checks.zeros``: nothing is left to
        reclaim (see :meth:`_zeros_value_after_dig`), so the row stops advertising
        a figure the dig already gave back. Only a row that already carries a zeros
        check is touched; never creates a row."""
        value = cls._zeros_value_after_dig(after)
        with cls._rdb_context():

            def change(row):
                return r.branch(
                    row["health"].default({})["checks"].default({}).has_fields("zeros"),
                    cls._health(row, "zeros", value, replace=False),
                    {},
                )

            r.table(cls._rdb_table).get(storage_id).update(change).run(
                cls._rdb_connection
            )

    @classmethod
    def write_check(cls, storage_id, damage_reason=None, leaks=0):
        """Write a qemu-img check verdict in one operation, never creating a row.
        ``last_checked_at`` and ``health.checks.integrity`` always; ``damaged``
        plus ``damage_reason`` when the check found a corruption; on a sound
        verdict, ``ready`` for a disk that was ``damaged``, and every other
        status left as it is. A check that reached no verdict must not come here."""
        now = time()
        verdict = "damaged" if damage_reason else ("leaks" if leaks else "ok")
        integrity = {"at": int(now), "result": verdict}

        def checked_on(row):
            return {
                "last_checked_at": int(now),
                **cls._health(row, "integrity", integrity, replace=False),
            }

        def logged(row, status):
            entry = {"time": int(now), "status": status, "found_by": "check_integrity"}
            return row["status_logs"].default([]).append(entry)

        if damage_reason:

            def change(row):
                checked = checked_on(row)
                return r.branch(
                    row["status"].default(None).eq("damaged"),
                    {**checked, "damage_reason": damage_reason},
                    {
                        **checked,
                        "status": "damaged",
                        "status_time": now,
                        "damage_reason": damage_reason,
                        "status_logs": logged(row, "damaged"),
                    },
                )

        else:

            def change(row):
                checked = checked_on(row)
                return r.branch(
                    row["status"].default(None).eq("damaged"),
                    {
                        **checked,
                        "status": "ready",
                        "status_time": now,
                        "damage_reason": None,
                        "status_logs": logged(row, "ready"),
                    },
                    checked,
                )

        with cls._rdb_context():
            r.table(cls._rdb_table).get(storage_id).update(change).run(
                cls._rdb_connection
            )

    def _refuse_if_recycled(self):
        if self.status == "recycled":
            from isardvdi_common.helpers.error_factory import Error

            raise Error(
                "precondition_required",
                f"Storage {self.id} is in the recycle bin",
                description_code="storage_recycled",
            )

    @property
    def statuses(self):
        """
        Retrieve the status and IDs for this storage and its associated domains.

        :return: A single dict with the storage's own id, status, path and pool,
            plus a ``domains`` list of id/status/kind entries
        :rtype: dict
        """
        return {
            "id": self.id,
            "status": self.status,
            "path": self.path,
            "pool": self.pool.id,
            "domains": [
                {
                    "id": domain.id,
                    "status": domain.status,
                    "kind": domain.kind,
                }
                for domain in self.domains
            ],
        }

    """
    Tasks
    """

    def _mark_desktop_disk_writes(self, task):
        """Tell the worker which writes of ``task`` land on this disk's file when it is a desktop's."""
        writes = disk_actions.worker_writes(task)
        if not writes:
            return
        try:
            path = self.path
            own = [kwargs for kwargs, target in writes if target == path]
            if not own or not disk_actions.is_desktop_disk(
                self.perms, [getattr(d, "kind", None) for d in self.domains]
            ):
                return
        except Exception:
            log.warning("storage %s: left the worker guard on", self.id, exc_info=True)
            return
        for kwargs in own:
            kwargs["desktop_disk"] = True

    def create_task(self, *args, **kwargs):
        """
        Create a Task for this Storage and return its root task id.

        The id is RETURNED, not stamped on the row. A row field could name only
        one chain, was never cleared, and could not name a chain another row
        started; the per-owner index answers all three, and every reader now
        asks it. Callers that used to read ``self.task`` back after calling
        this return what this returns.
        """
        # Normalise the root task's queue and every dependent's queue to the tier
        # model, using each task's own ``action`` for the action-aware rules, and
        # thread the owning category so bulk/background land on the per-category
        # fair lanes the elastic worker schedules (the worker parses the category
        # back from the queue name). A None owner (deleted or system task)
        # resolves to the NULL_CATEGORY sentinel lane.
        category = self.category or queue_tiers.NULL_CATEGORY
        kwargs.setdefault("category_id", category)
        kwargs.setdefault("storage_id", self.id)
        # Owners of the index entry, defaulting to this row. A caller whose
        # chain LOCKS another row names it here too — that relationship has
        # no place in the single-valued meta.
        kwargs.setdefault("index_owners", [self.id])
        self._mark_desktop_disk_writes(kwargs)
        if "queue" in kwargs:
            kwargs["queue"] = queue_tiers.retier_queue(
                kwargs["queue"], kwargs.get("task"), category
            )
        queue_tiers.retier_dependents(kwargs.get("dependents"), category)
        # Fail-fast: refuse to enqueue on a lane with no live consumer (any
        # tier, scoped to the owner's category — a task nothing can drain would
        # strand forever) OR an overloaded foreground lane, so the caller can
        # tell the user the pool is unavailable/busy instead of the task hanging.
        queue_coverage.enforce_shed(Task._redis, kwargs)
        if "blocking" in kwargs:
            blocking = kwargs.pop("blocking")
        else:
            blocking = True
        # What is this row busy with right now? The index answers for the row
        # itself AND for a row parked by someone else's chain — the chain names
        # both as owners — so the parked template row gets the same 428 the
        # desktop row does without a back-reference to resolve. The retired
        # scalar is deliberately not consulted: it is never cleared, so a row
        # whose job expired long ago would be refused work forever.
        # ``strict``: on the ADMISSION path the difference between "no task"
        # and "could not ask" is the whole guard. The tolerant read answers
        # ``None`` for both, so a redis blip reads as "row is free" and admits a
        # second chain over a row that may already have one. Readers elsewhere
        # keep the tolerant form, where degrading is right.
        pending_task = current_task_id(Task._redis, self.id, strict=True)
        if (
            blocking
            and pending_task
            and Task.exists(pending_task)
            and Task(pending_task).pending
        ):
            # Typed ``Error`` so the apiv4 route layer maps this to
            # 428 Precondition Required instead of swallowing the
            # raw ``Exception`` as a 500 Internal Server Error.
            raise Error(
                "precondition_required",
                f"Storage {self.id} has the pending task {pending_task}",
                description_code="storage_pending_task",
            )
        # ``enqueue=False`` hands back the un-enqueued Task (to enqueue after
        # registering); the default returns the id, unchanged.
        task = Task(*args, **kwargs)
        return task if kwargs.get("enqueue") is False else task.id

    def find(self, user_id, blocking=True, retry=3, priority="default"):
        """
        Create a task to find the storage.
        It assumes any isard-storage will have all mountpoints in /isard.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param blocking: Blocking
        :type blocking: bool
        :param priority: queue tier; a mass run passes ``bulk``
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        self._refuse_if_recycled()
        return self.create_task(
            blocking=blocking,
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('find', path=self.directory_path).id}.{priority}",
            task="find",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_id": self.id,
                    "storage_path": self.path,
                }
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "storage_update_pool",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update_parent",
                            "job_kwargs": {"kwargs": {"storage_id": self.id}},
                        }
                    ],
                }
            ],
        )

    def check_backing_chain(
        self,
        user_id,
        blocking=True,
        retry=3,
        priority="background",
        release_maintenance=False,
        update_parent=False,
    ):
        """
        Create a task to check the storage.

        The tier follows the TRIGGER, not the action: a standalone backing-chain
        refresh (post-stop size refresh, batch status re-scan) nobody is blocked
        on defaults to ``background`` (the idle lane); an admin datatable "check"
        click passes ``priority="standard"`` for a quicker turnaround. The user
        still sees the result — feedback is emitted regardless of tier.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param priority: Requested tier for the refresh (``background`` by default
            for idle lifecycle refreshes; ``standard`` for an admin-triggered one)
        :type priority: str
        :param release_maintenance: The row's own chain is dead and this check
            is what brings it out of ``maintenance``
        :type release_maintenance: bool
        :param update_parent: Also set ``parent`` from the backing the check reads
        :type update_parent: bool
        :param blocking: ``False`` is a refresh nobody waits for: a disk that
            already has a pending task is left alone and ``None`` is returned
        :type blocking: bool
        :return: Task ID, or ``None`` when a non-blocking refresh found the disk busy
        :rtype: str
        """
        self._refuse_if_recycled()
        if not blocking:
            pending = current_task_id(Task._redis, self.id)
            if pending and Task.exists(pending) and Task(pending).pending:
                return None
        update = {"queue": "core", "task": "storage_update"}
        if not release_maintenance:
            update["job_kwargs"] = {"kwargs": {"observer": True}}
        if update_parent:
            update["dependents"] = [
                {
                    "queue": "core",
                    "task": "storage_update_parent",
                    "job_kwargs": {"kwargs": {"storage_id": self.id}},
                }
            ]
        return self.create_task(
            blocking=blocking,
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.{priority}",
            task="qemu_img_info_backing_chain",
            retry=retry,
            retry_intervals=[15, 60, 240],
            job_kwargs={
                "kwargs": {
                    "storage_id": self.id,
                    "storage_path": self.path,
                }
            },
            dependents=[update],
        )

    def _refusal(self, action, status, exclude_domains=None):
        """The registry's ``(description_code, message)`` for ``action`` on this disk, or None."""
        entry = disk_actions.spec(action)
        excluded = set(exclude_domains or [])
        domains = (
            [d for d in self.domains if d.id not in excluded]
            if disk_actions.needs_domains(action)
            else []
        )
        return disk_actions.refusal(
            action,
            status=status,
            domains=[(getattr(d, "kind", None), d.status) for d in domains],
            has_children=lambda: self._has_children_for(
                action, entry.children_include_deleted
            ),
            perms=self.perms if entry.refuse_read_only else None,
            has_parent=bool(self.parent) if entry.refuse_without_parent else None,
            storage_id=self.id,
        )

    def _is_desktop_disk(self):
        return disk_actions.is_desktop_disk(
            self.perms, [getattr(d, "kind", None) for d in self.domains]
        )

    def _has_children_for(self, action, include_deleted=False):
        """Children that stop ``action``; a desktop's disk never has any, so it is not asked."""
        if action == "template_from_desktop" or self._is_desktop_disk():
            return False
        return disk_actions.has_dependents(
            self, include_deleted=include_deleted
        ) or self._blocks_on_header_dependents(action)

    def _blocks_on_header_dependents(self, action):
        """Whether the worker finds an on-disk qcow2-header child of this disk, or cannot answer (fail closed); memoised per instance."""
        if "_header_dependents_block" in self.__dict__:
            return self.__dict__["_header_dependents_block"]
        from isardvdi_common.lib.storage.storage import StorageProcessed

        result = StorageProcessed.scan_on_disk_dependents(
            self.path, directory_path=self.directory_path
        )
        if not result["ok"]:
            log.warning(
                "storage %s: refusing %s, on-disk dependents could not be verified (%s)",
                self.id,
                action,
                result.get("reason"),
            )
            block = True
        elif result["unreadable"]:
            log.warning(
                "storage %s: refusing %s, %d unreadable qcow2 candidate(s) %s",
                self.id,
                action,
                len(result["unreadable"]),
                result["unreadable"][:3],
            )
            block = True
        else:
            block = bool(result["dependents"])
        self.__dict__["_header_dependents_block"] = block
        return block

    def guard(self, action, exclude_domains=None):
        """Raise the refusal the disk action registry gives ``action`` on this disk."""
        from isardvdi_common.helpers.error_factory import Error

        row = Storage.get(self.id)
        if row is None:
            raise Error(
                "not_found",
                f"Storage {self.id} not found",
                description_code="storage_not_found",
            )
        refused = self._refusal(action, row.get("status"), exclude_domains)
        if refused:
            raise Error(
                "precondition_required", refused[1], description_code=refused[0]
            )

    def refuse_derive(self):
        """Raise unless a new disk may back onto this one (ready, and a template disk)."""
        from isardvdi_common.helpers.error_factory import Error

        if disk_actions.refusal("derive", status=self.status):
            raise Error(
                "precondition_required",
                f"Parent storage {self.id} is not ready (status={self.status!r})",
                description_code="storage_not_ready",
            )
        if not disk_actions.is_template_disk(
            [getattr(d, "kind", None) for d in self.domains], self.perms
        ):
            raise Error(
                "precondition_required",
                f"Storage {self.id} is not a template disk; only a template's disk has derived disks",
                description_code="storage_parent_not_template",
            )

    def set_maintenance(self, action="system maintenance", exclude_domains=None):
        """
        Set storage and it's domains to maintenance status.

        :param action: Action, looked up in the disk action registry
        :type action: str
        :param exclude_domains: Domain ids the "all stopped" precondition must
            not consider. The caller passes the domain the operation is FOR --
            deleting a running desktop's disk cannot require that desktop to be
            stopped, since the engine stops it without writing the status.
        :type exclude_domains: list
        """
        # Imported here: the apiv4 error-factory snapshot-bind race.
        from isardvdi_common.helpers.error_factory import Error

        entry = disk_actions.spec(action)
        excluded = set(exclude_domains or [])
        fresh = entry.access is disk_actions.Access.CREATE and entry.statuses is None
        if not fresh and (
            entry.access is not disk_actions.Access.WRITE or entry.domains is None
        ):
            raise Error(
                "bad_request",
                f"{action} does not park a disk in maintenance",
                description_code="storage_invalid_maintenance_action",
            )
        if not fresh:
            refused = self._refusal(action, self.status, exclude_domains)
            if refused:
                raise Error(
                    "precondition_required", refused[1], description_code=refused[0]
                )
        was = self.status
        if entry.statuses is None:
            self.status = "maintenance"
        elif Storage.update_document_if(
            self.id, {"status": "maintenance"}, field="status", values=entry.statuses
        ):
            # The write carries the test the checks above made, so of two callers
            # that both read a claimable status exactly one parks the row.
            self._update_cache(status="maintenance")
        else:
            row = Storage.get(self.id) or {}
            code, message = disk_actions.status_refusal(
                action, self.id, row.get("status")
            )
            raise Error("precondition_required", message, description_code=code)
        # a disk derived between the children check and the park is seen here
        if (
            not fresh
            and entry.children_block
            and not entry.admit_base_with_children
            and action != "template_from_desktop"
            and not self._is_desktop_disk()
            and disk_actions.has_dependents(
                self, include_deleted=entry.children_include_deleted
            )
        ):
            self._unpark(was)
            raise Error(
                "precondition_required",
                f"Storage {self.id} has children storages that depend on it as backing file",
                description_code="storage_has_children",
            )
        if not fresh:
            # a domain may have moved on before the storage row closed: flip only while its status is still allowed
            flipped = []
            for item in self.domains:
                if item.id in excluded:
                    item.current_action = action
                    item.status = "Maintenance"
                    continue
                prior = item.status
                if domain.Domain.update_document_if(
                    item.id,
                    {"status": "Maintenance", "current_action": action},
                    field="status",
                    values=entry.domains,
                    validate=False,
                ):
                    flipped.append((item, prior))
                    continue
                for done, status in flipped:
                    done.current_action = None
                    done.status = status
                self.status = was
                raise Error(
                    "precondition_required",
                    f"Storage {self.id} must have all domains stopped in order to set it to maintenance. Some desktops are not stopped.",
                    description_code="desktops_not_stopped",
                )

    def _unpark(self, was):
        """Put a row this call parked back to ``was``, unless something moved it on since."""
        if Storage.update_document_if(
            self.id, {"status": was}, field="status", values=("maintenance",)
        ):
            self._update_cache(status=was)

    def set_ready(self):
        # Same reason as ``set_maintenance``: a precondition must not reach
        # the caller as a generic 500.
        """
        Set storage and it's domains to ready status.
        """
        if self.status != "maintenance":
            from isardvdi_common.helpers.error_factory import Error

            raise Error(
                "precondition_required",
                f"Storage {self.id} must be maintenance in order to return back to ready status. It's actual status is {self.status}",
                description_code="storage_not_maintenance",
            )
        for domain in self.domains:
            domain.status = "Stopped"
            domain.current_action = None
        self.status = "ready"

    def rsync(
        self,
        user_id,
        destination_path,
        bwlimit=0,
        remove_source_file=True,
        priority="default",
        retry: int = 0,
        timeout=43200,  # (12 hours × 60 minutes/hour × 60 seconds/minute = 43,200 seconds)
        method="rsync",
    ):
        """
        Create a task to move the storage, copying it.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param destination_path: Destination path
        :type destination_path: str
        :param bwlimit: Bandwidth limit in KB/s
        :type bwlimit: int
        :param remove_source_file: Remove source file
        :type remove_source_file: bool
        :param priority: Priority
        :type priority: str
        :param timeout: Timeout
        :type timeout: int
        :param method: ``"rsync"`` always copies; ``"auto"`` renames when the
            kernel allows it and copies otherwise (see the ``move`` task)
        :type method: str
        :return: Task ID
        :rtype: str
        """
        # Guard first: a pool or lane failure must not hide the disk's own refusal.
        self.guard("move")
        # Capture original status to preserve it after move
        original_status = self.status
        final_status = "recycled" if original_status == "recycled" else "ready"

        origin_path = self.path

        queue_rsync = f"storage.{get_queue_from_storage_pools(self.pool, StoragePool.get_best_for_action('move', destination_path))}.{priority}"
        queue_origin = f"storage.{StoragePool.get_best_for_action('move_delete', path=self.directory_path).id}.{priority}"
        # Before set_maintenance, so a refused lane does not leave the disk parked.
        queue_coverage.check_shed(
            Task._redis,
            queue_tiers.retier_queue(
                queue_rsync, "move", queue_tiers.resolve_category(self.category)
            ),
        )
        # Before set_maintenance so a malformed value raises first.
        min_free_bytes = storage_min_free_bytes()
        self.set_maintenance("move")
        return self.create_task(
            blocking=True,
            user_id=user_id,
            queue=queue_rsync,
            task="move",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "origin_path": self.path,
                    "destination_path": destination_path,
                    "method": method,
                    "bwlimit": bwlimit,
                    "remove_source_file": remove_source_file,
                    "min_free_bytes": min_free_bytes,
                },
                "timeout": timeout,
            },
            dependents=(
                [
                    {
                        "queue": "core",
                        "task": "storage_update",
                        "job_kwargs": {
                            "kwargs": {
                                "id": self.id,
                                "status": final_status,
                                "directory_path": destination_path.split("/" + self.id)[
                                    0
                                ],
                                "qemu-img-info": {
                                    "filename": destination_path,
                                },
                            }
                        },
                        "dependents": [
                            {
                                "queue": "core",
                                "task": "update_status",
                                "job_kwargs": {
                                    "kwargs": {
                                        "statuses": {
                                            JobStatus.CANCELED: {
                                                original_status: {
                                                    "storage": [self.id],
                                                },
                                            },
                                            JobStatus.FAILED: {
                                                original_status: {
                                                    "storage": [self.id],
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                        ],
                    },
                ]
                + (
                    [
                        {
                            "queue": queue_origin,
                            "task": "move_delete",
                            "job_kwargs": {
                                "kwargs": {
                                    "path": origin_path,
                                    "pool_root": StoragePool.mountpoint_for_path(
                                        origin_path
                                    ),
                                }
                            },
                        }
                    ]
                    if not remove_source_file
                    else []
                )
            ),
        )

    def mv(
        self,
        user_id,
        destination_path,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to move the storage using mv.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param destination_path: Destination path
        :type destination_path: str
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        origin_path = self.path

        queue_mv = f"storage.{get_queue_from_storage_pools(self.pool, StoragePool.get_best_for_action('move', destination_path))}.{priority}"

        min_free_bytes = storage_min_free_bytes()
        self.set_maintenance("move")
        return self.create_task(
            user_id=user_id,
            queue=queue_mv,
            task="move",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "origin_path": origin_path,
                    "destination_path": f"{destination_path}/{self.id}.{self.type}",
                    "method": "mv",
                    "min_free_bytes": min_free_bytes,
                }
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "storage_update",
                    "job_kwargs": {
                        "kwargs": {
                            "id": self.id,
                            "directory_path": destination_path,
                            "qemu-img-info": {
                                "filename": f"{destination_path}/{self.id}.{self.type}"
                            },
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "update_status",
                            "job_kwargs": {
                                "kwargs": {
                                    "statuses": {
                                        "_all": {
                                            "ready": {
                                                "storage": [self.id],
                                            },
                                            "Stopped": {
                                                "domain": [
                                                    domain.id for domain in self.domains
                                                ],
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    ],
                },
            ],
        )

    def task_delete(
        self,
        user_id,
        priority="default",
        retry: int = 0,
        exclude_domains=None,
    ):
        """
        Create a task to delete the storage.
        This task will delete the storages but will not delete the domains.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        domains_to_failed = [domain.id for domain in self.domains]
        domains_to_failed.extend([domain.id for domain in self.domains_derivatives])
        self._refuse_if_recycled()
        self.set_maintenance("delete", exclude_domains=exclude_domains)
        return self.create_task(
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('delete', path=self.directory_path).id}.{priority}",
            task="delete",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "path": self.path,
                    "pool_root": StoragePool.mountpoint_for_path(self.path),
                },
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {
                        "kwargs": {
                            "statuses": {
                                "canceled": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                    "Stopped": {
                                        "domain": [
                                            domain.id for domain in self.domains
                                        ],
                                    },
                                },
                                # A failed delete surfaces to the consumer as
                                # job_status="failed" (a running-cancel raises,
                                # too). Mirror "canceled": restore the source to
                                # ready rather than fall through to "finished"
                                # (which drops the DB row while the file may
                                # still be on disk).
                                "failed": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                    "Stopped": {
                                        "domain": [
                                            domain.id for domain in self.domains
                                        ],
                                    },
                                },
                                "finished": {
                                    "deleted": {
                                        "storage": [self.id],
                                    },
                                    "orphan": {
                                        "storage": [
                                            storage.id for storage in self.derivatives
                                        ]
                                    },
                                    "Failed": {
                                        "domain": domains_to_failed,
                                    },
                                },
                            },
                        },
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_delete",
                            "job_kwargs": {"kwargs": {"storage_id": self.id}},
                        }
                    ],
                },
            ],
        )

    def increase_size(
        self,
        user_id,
        increment,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to increase the storage size.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param increment: Increment in GB
        :type increment: int
        :param priority: Priority
        :type priority: str
        """
        from isardvdi_common.helpers.error_factory import Error

        if "w" not in (self.perms or []):
            raise Error(
                "precondition_required",
                f"Storage {self.id} is read-only; not increasing it.",
                description_code="storage_read_only",
            )
        if not self._is_desktop_disk() and self.dependents():
            raise Error(
                "precondition_required",
                f"Storage {self.id} has dependents; not increasing it.",
                description_code="storage_has_dependents",
            )
        resize_queue = f"storage.{StoragePool.get_best_for_action('resize', path=self.directory_path).id}.{priority}"

        self.set_maintenance("resize")
        return self.create_task(
            user_id=user_id,
            queue=resize_queue,
            task="resize",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {"storage_path": self.path, "increment": increment},
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {
                        "kwargs": {
                            "statuses": Storage._maintenance_release_statuses(
                                self.id, [domain.id for domain in self.domains]
                            ),
                        },
                    },
                },
                {
                    "queue": f"storage.{StoragePool.get_best_for_action('resize', path=self.directory_path).id}.{priority}",
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                        }
                    ],
                },
            ],
        )

    @staticmethod
    def _maintenance_release_statuses(storage_id, domain_ids):
        """Terminal branches that release a storage from ``maintenance``.

        An in-place operation puts the storage (and its domains) into
        maintenance before enqueuing. Without a terminal step that names the
        failure outcomes, a chain that failed or was cancelled simply stops and
        the row stays in maintenance for ever - the disk is untouched but the
        user can no longer do anything with it. The success side is owned by the
        chain's own update, so only the release branches live here.
        """
        return {
            "failed": {
                "ready": {"storage": [storage_id]},
                "Stopped": {"domain": domain_ids},
            },
            "canceled": {
                "ready": {"storage": [storage_id]},
                "Stopped": {"domain": domain_ids},
            },
        }

    def virt_win_reg(
        self,
        user_id,
        registry_patch,
        priority="default",
        retry: int = 0,
        timeout=43200,  # (12 hours × 60 minutes/hour × 60 seconds/minute = 43,200 seconds)
    ):
        """
        Create a task to write a windows registry patch to the storage.
        This task will only work with storages that have Windows XP or newer installed.
        https://libguestfs.org/virt-win-reg.1.html

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param registry_patch: Windows registry patch
        :type registry_patch: str
        :param priority: Priority
        :type priority: str
        :param timeout: Timeout
        :type timeout: int
        :return: Task ID
        :rtype: str
        """
        queue_virt_win_reg = f"storage.{StoragePool.get_best_for_action('virt_win_reg', path=self.directory_path).id}.{priority}"
        # virt-win-reg writes into the guest registry, so the qcow2 allocation
        # grows. Re-measure on a separate queue, as sparsify does, so a bulk run
        # does not queue behind its own patches.
        queue_backing_chain = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.background"

        self.set_maintenance("virt_win_reg")
        return self.create_task(
            user_id=user_id,
            queue=queue_virt_win_reg,
            task="virt_win_reg",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_path": self.path,
                    "registry_patch": registry_patch,
                },
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": queue_backing_chain,
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                        }
                    ],
                },
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {
                        "kwargs": {
                            "statuses": {
                                "finished": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                    "Stopped": {
                                        "domain": [
                                            domain.id for domain in self.domains
                                        ],
                                    },
                                },
                                "canceled": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                    "Stopped": {
                                        "domain": [
                                            domain.id for domain in self.domains
                                        ],
                                    },
                                },
                                # virt_win_reg is in-place; a failed merge
                                # surfaces as job_status="failed" (a cancel
                                # raises, too). Mirror "canceled"/"finished":
                                # leave the storage ready rather than the
                                # missing-branch no-op that only worked while
                                # the root was force-FINISHED.
                                "failed": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                    "Stopped": {
                                        "domain": [
                                            domain.id for domain in self.domains
                                        ],
                                    },
                                },
                            },
                        },
                    },
                },
            ],
        )

    def sparsify(
        self,
        user_id,
        priority="default",
        secondary_priority="default",
        retry: int = 0,
        timeout=43200,  # (12 hours × 60 minutes/hour × 60 seconds/minute = 43,200 seconds)
    ):
        """
        Create a task to sparsify the storage.
        https://libguestfs.org/virt-sparsify.1.html

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param priority: Priority
        :type priority: str
        :param secondary_priority: Priority for the backing chain task
        :type secondary_priority: str
        :param timeout: Timeout
        :type timeout: int
        :return: Task ID
        :rtype: str
        """
        queue_sparsify = f"storage.{StoragePool.get_best_for_action('sparsify', path=self.directory_path).id}.{priority}"
        # Use a different queue to avoid having to wait when launching in bulk
        queue_backing_chain = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.{secondary_priority}"

        self.set_maintenance("sparsify")
        return self.create_task(
            user_id=user_id,
            queue=queue_sparsify,
            task="sparsify",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_path": self.path,
                },
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": queue_backing_chain,
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "clear_pending_action",
                                    "job_kwargs": {
                                        "kwargs": {
                                            "storage_id": self.id,
                                            "action": "sparsify",
                                        }
                                    },
                                }
                            ],
                        }
                    ],
                },
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {
                        "kwargs": {
                            "statuses": Storage._maintenance_release_statuses(
                                self.id, [domain.id for domain in self.domains]
                            ),
                        }
                    },
                },
            ],
        )

    def descendants_all_stopped(self):
        """Whether every transitive descendant, by database chain and by qcow2 header, has
        only parkable domains; fails closed when the headers cannot be read."""
        if not all(
            self._parkable(d) for d in self.domains_dependents(include_deleted=True)
        ):
            return False
        from isardvdi_common.lib.storage.storage import StorageProcessed

        scan = StorageProcessed.scan_on_disk_dependents(
            self.path, directory_path=self.directory_path, transitive=True
        )
        if not scan["ok"] or scan["unreadable"]:
            return False
        for path in scan["dependents"]:
            row = Storage.get_by_path(path)
            if row is not None and not all(self._parkable(d) for d in row.domains):
                return False
        return True

    #: the transformations prepare_base_change applies to the copy
    BASE_CHANGES = ("dig_holes", "repair_leaks", "repair_all")

    def _is_base_with_descendants(self, action):
        return disk_actions.is_base(
            action,
            [(getattr(d, "kind", None), d.status) for d in self.domains],
            lambda: self._has_children_for(action, include_deleted=True),
        )

    def prepare_base_change(self, user_id, change, priority="low", timeout=43200):
        """Make and verify the changed copy of a base beside it, its descendants still in use."""
        from isardvdi_common.helpers.error_factory import Error

        if change not in self.BASE_CHANGES:
            raise Error(
                "bad_request",
                f"unknown base change {change!r}",
                description_code="storage_unknown_base_change",
            )
        if (self.type or "qcow2") != "qcow2":
            raise Error(
                "precondition_required",
                f"Storage {self.id} is {self.type}; only a qcow2 base is changed on a copy",
                description_code="storage_repair_not_qcow2",
            )
        if change == "dig_holes" and self.status != "ready":
            code, message = disk_actions.status_refusal(
                "dig_holes", self.id, self.status
            )
            raise Error("precondition_required", message, description_code=code)
        if "swap_base" in (self.pending_actions or {}):
            raise Error(
                "precondition_required",
                f"Storage {self.id} already has a prepared change waiting",
                description_code="storage_base_change_pending",
            )
        self.guard("prepare_base_change")
        if not self._is_base_with_descendants("prepare_base_change"):
            raise Error(
                "precondition_required",
                f"Storage {self.id} is not a base other disks read",
                description_code="storage_not_a_base",
            )
        min_free_bytes = storage_min_free_bytes()
        pool = StoragePool.get_best_for_action(
            "prepare_base_change", path=self.directory_path
        )
        return self.create_task(
            user_id=user_id,
            queue=f"storage.{pool.id}.{priority}",
            task="prepare_base_change",
            job_kwargs={
                "kwargs": {
                    "storage_path": self.path,
                    "change": change,
                    "min_free_bytes": min_free_bytes,
                },
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "base_change_prepared",
                    "job_kwargs": {"kwargs": {"storage_id": self.id, "change": change}},
                }
            ],
        )

    def _descendant_snapshot(self):
        """``(rows, unknown_paths)`` of every disk reading this one, by database and by header."""
        from isardvdi_common.helpers.error_factory import Error
        from isardvdi_common.lib.storage.storage import StorageProcessed

        rows = {
            row.id: row
            for row in self.dependents(include_deleted=True)
            if row.status != "deleted"
        }
        scan = StorageProcessed.scan_on_disk_dependents(
            self.path, directory_path=self.directory_path, transitive=True
        )
        if not scan["ok"] or scan["unreadable"]:
            raise Error(
                "precondition_required",
                f"Storage {self.id}: the disks reading it could not all be read "
                f"({scan.get('reason') or scan['unreadable'][:3]})",
                description_code="storage_unknown_dependents",
            )
        known = {row.path for row in rows.values()}
        unknown = []
        for path in scan["dependents"]:
            if path in known:
                continue
            row = Storage.get_by_path(path)
            if row is None:
                unknown.append(path)
            else:
                rows[row.id] = row
        return rows, sorted(unknown)

    def _stable_descendants(self, reads=5):
        from isardvdi_common.helpers.error_factory import Error

        previous = None
        for _ in range(reads):
            rows, unknown = self._descendant_snapshot()
            current = (frozenset((r.id, r.path) for r in rows.values()), tuple(unknown))
            if current == previous:
                return list(rows.values()), unknown
            previous = current
        raise Error(
            "precondition_required",
            f"Storage {self.id}: its descendants kept changing while they were listed",
            description_code="storage_descendants_changing",
        )

    @staticmethod
    def _parkable(domain_row):
        return domain_row.status == "Stopped" or (
            domain_row.status == "Failed"
            and not getattr(domain_row, "hyp_started", None)
        )

    @staticmethod
    def _unpark_descendants(parked_storages, parked_domains):
        for item in parked_domains:
            domain.Domain.update_document_if(
                item["id"],
                {"status": item["status"], "current_action": None},
                field="status",
                values=("Maintenance",),
                validate=False,
            )
        for item in parked_storages:
            Storage.update_document_if(
                item["id"],
                {"status": item["status"]},
                field="status",
                values=("maintenance",),
            )

    def _park_descendants(self, rows):
        """Park every descendant and its domains, each write conditional on a stopped status; all or none."""
        from isardvdi_common.helpers.error_factory import Error

        parked_storages, parked_domains = [], []
        try:
            for row in rows:
                if row.status == "ready":
                    if not Storage.update_document_if(
                        row.id,
                        {"status": "maintenance"},
                        field="status",
                        values=("ready",),
                    ):
                        raise Error(
                            "precondition_required",
                            f"Storage {row.id} left ready while it was parked",
                            description_code="storage_descendants_not_stopped",
                        )
                    parked_storages.append({"id": row.id, "status": "ready"})
                elif row.status not in ("recycled",):
                    raise Error(
                        "precondition_required",
                        f"Storage {row.id}, which reads {self.id}, is {row.status}",
                        description_code="storage_descendants_not_stopped",
                    )
                for item in row.domains:
                    prior = item.status
                    if not self._parkable(item) or not domain.Domain.update_document_if(
                        item.id,
                        {"status": "Maintenance", "current_action": "swap_base"},
                        field="status",
                        values=(prior,),
                        validate=False,
                    ):
                        raise Error(
                            "precondition_required",
                            f"Domain {item.id} on {row.id} is {item.status}, not stopped",
                            description_code="storage_descendants_not_stopped",
                        )
                    parked_domains.append({"id": item.id, "status": prior})
        except BaseException:
            self._unpark_descendants(parked_storages, parked_domains)
            raise
        return parked_storages, parked_domains

    def _request_descendant_stops(self):
        stopping = []
        for item in self.domains_dependents(include_deleted=True):
            if item.status in ("Started", "Paused"):
                item.status = "Stopping"
                stopping.append(item.id)
        return stopping

    def apply_base_change(self, user_id, force=False, priority="high", timeout=900):
        """Swap the prepared copy in: refused, and left pending, unless every descendant is stopped."""
        from isardvdi_common.helpers.error_factory import Error

        mark = (self.pending_actions or {}).get("swap_base")
        if not mark:
            raise Error(
                "precondition_required",
                f"Storage {self.id} has no prepared change",
                description_code="storage_no_base_change",
            )
        detail = mark.get("detail") or {}
        if base_change_expired(mark):
            self.discard_base_change(user_id)
            raise Error(
                "precondition_required",
                f"The prepared change of {self.id} expired and is discarded",
                description_code="storage_base_change_expired",
            )
        if force:
            stopping = self._request_descendant_stops()
            if stopping:
                Storage.flag_pending(
                    self.id,
                    "swap_base",
                    mark.get("found_by"),
                    {**detail, "force_requested_at": int(time())},
                )
                return {"stopping": stopping}
        previous_status = self.status
        base_domains = [d.id for d in self.domains]
        self.set_maintenance("swap_base")
        parked_storages, parked_domains = [], []
        try:
            rows, unknown = self._stable_descendants()
            if unknown:
                Storage.flag_pending(
                    self.id,
                    "review_dependents",
                    "a base change that found disks reading it without a row",
                    {"paths": unknown[:20]},
                )
                raise Error(
                    "precondition_required",
                    f"Storage {self.id} is read by disks without a row: {unknown[:3]}",
                    description_code="storage_unknown_dependents",
                )
            parked_storages, parked_domains = self._park_descendants(rows)
            parked_at = time()
            pool = StoragePool.get_best_for_action(
                "swap_base", path=self.directory_path
            )
            measure = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.high"
            return {
                "task_id": self.create_task(
                    user_id=user_id,
                    queue=f"storage.{pool.id}.{priority}",
                    task="swap_base",
                    index_owners=[self.id, *(row.id for row in rows)],
                    job_kwargs={
                        "kwargs": {
                            "storage_path": self.path,
                            "copy_path": detail.get("copy_path"),
                            "original": detail.get("original"),
                            "copy": detail.get("copy"),
                            "parked_paths": sorted(row.path for row in rows),
                        },
                        "timeout": timeout,
                    },
                    dependents=[
                        {
                            "queue": "core",
                            "task": "base_change_swapped",
                            "job_kwargs": {
                                "kwargs": {
                                    "storage_id": self.id,
                                    "change": detail.get("change"),
                                    "previous_status": previous_status,
                                    "base_domains": base_domains,
                                    "parked_storages": parked_storages,
                                    "parked_domains": parked_domains,
                                    "parked_at": parked_at,
                                }
                            },
                            "dependents": [
                                {
                                    "queue": measure,
                                    "task": "qemu_img_info_backing_chain",
                                    "job_kwargs": {
                                        "kwargs": {
                                            "storage_id": self.id,
                                            "storage_path": self.path,
                                        }
                                    },
                                    "dependents": [
                                        {
                                            "queue": "core",
                                            "task": "storage_update",
                                            "job_kwargs": {
                                                "kwargs": {"observer": True}
                                            },
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                )
            }
        except BaseException:
            self._unpark_descendants(parked_storages, parked_domains)
            for item in self.domains:
                if item.id in base_domains and item.status == "Maintenance":
                    item.status = "Stopped"
                    item.current_action = None
            Storage.update_document_if(
                self.id,
                {"status": previous_status},
                field="status",
                values=("maintenance",),
            )
            raise

    #: how long a forced swap waits for the desktops it stopped
    BASE_CHANGE_FORCE_WAIT_S = 900

    @classmethod
    def settle_base_changes(cls, user_id, swap=False, limit=100, now=None):
        """Discard the expired or orphaned prepared copies and swap in, when asked or forced, those whose chain is stopped."""
        now = now or time()
        counts = dict.fromkeys(("discarded", "swapped", "waiting", "failed"), 0)
        for storage_id in cls.pending_ids("swap_base", limit=limit):
            storage = cls.build(storage_id)
            if storage is None or storage.status == "maintenance":
                continue
            mark = (storage.pending_actions or {}).get("swap_base") or {}
            detail = mark.get("detail") or {}
            forced_at = detail.get("force_requested_at")
            try:
                if base_change_expired(mark, now) or storage.status not in (
                    "ready",
                    "damaged",
                ):
                    storage.discard_base_change(user_id)
                    counts["discarded"] += 1
                elif (swap or forced_at) and storage.descendants_all_stopped():
                    storage.apply_base_change(user_id)
                    counts["swapped"] += 1
                else:
                    if forced_at and now - forced_at > cls.BASE_CHANGE_FORCE_WAIT_S:
                        log.warning(
                            "storage %s: the forced swap gave up waiting for its desktops",
                            storage_id,
                        )
                        cls.flag_pending(
                            storage_id,
                            "swap_base",
                            mark.get("found_by"),
                            {
                                k: v
                                for k, v in detail.items()
                                if k != "force_requested_at"
                            },
                        )
                    counts["waiting"] += 1
            except Exception:
                log.exception(
                    "storage %s: could not settle its prepared change", storage_id
                )
                counts["failed"] += 1
        return counts

    def discard_base_change(
        self, user_id, priority="low", blocking=True, older_than=None
    ):
        """Delete the prepared copy and drop the pending change; the base was never touched."""
        pool = StoragePool.get_best_for_action("delete", path=self.directory_path)
        return self.create_task(
            blocking=blocking,
            user_id=user_id,
            queue=f"storage.{pool.id}.{priority}",
            task="discard_base_copy",
            job_kwargs={
                "kwargs": {"storage_path": self.path, "older_than": older_than}
            },
            # a cleanup after a failed prepare leaves any newer change alone
            dependents=(
                []
                if older_than is not None
                else [
                    {
                        "queue": "core",
                        "task": "clear_pending_action",
                        "job_kwargs": {
                            "kwargs": {"storage_id": self.id, "action": "swap_base"}
                        },
                    }
                ]
            ),
        )

    def dig_holes(
        self,
        user_id,
        priority="default",
        secondary_priority="default",
        retry: int = 0,
        timeout=43200,  # (12 hours × 60 minutes/hour × 60 seconds/minute = 43,200 seconds)
        verify=False,
    ):
        """Give back the all-zero blocks of a stopped desktop's leaf disk or a template's
        disk; a base other disks read is changed on a verified copy instead."""
        if self._is_base_with_descendants("dig_holes"):
            return self.prepare_base_change(user_id, "dig_holes", timeout=timeout)
        queue_dig_holes = f"storage.{StoragePool.get_best_for_action('dig_holes', path=self.directory_path).id}.{priority}"
        # Use a different queue to avoid having to wait when launching in bulk
        queue_backing_chain = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.{secondary_priority}"
        measure = {
            "queue": queue_backing_chain,
            "task": "qemu_img_info_backing_chain",
            "job_kwargs": {
                "kwargs": {
                    "storage_id": self.id,
                    "storage_path": self.path,
                }
            },
            "dependents": [
                {
                    "queue": "core",
                    "task": "storage_update",
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "clear_pending_action",
                            "job_kwargs": {
                                "kwargs": {
                                    "storage_id": self.id,
                                    "action": "dig_holes",
                                }
                            },
                        }
                    ],
                }
            ],
        }
        task = {
            "user_id": user_id,
            "queue": queue_dig_holes,
            "task": "dig_holes",
            "retry": retry,
            "retry_intervals": 15,
            "job_kwargs": {
                "kwargs": {
                    "storage_path": self.path,
                    "verify": verify,
                },
                "timeout": timeout,
            },
        }
        mark = (self.pending_actions or {}).get("dig_holes") or {}
        verdict = {
            "queue": "core",
            "task": "dig_holes_result",
            "job_kwargs": {
                "kwargs": {"storage_id": self.id, "since": mark.get("since")}
            },
        }
        domains = self.domains
        self.set_maintenance("dig_holes")
        release = Storage._maintenance_release_statuses(
            self.id, [d.id for d in domains]
        )
        return self.create_task(
            **task,
            dependents=[
                measure,
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {"kwargs": {"statuses": release}},
                },
                verdict,
            ],
        )

    def repair(
        self,
        user_id,
        what,
        priority="default",
        secondary_priority="default",
        retry: int = 0,
        timeout=43200,
    ):
        """Create a task chain to repair a disk with ``qemu-img check -r <what>``.
        Admitted only for a ``damaged`` disk or one still carrying a
        ``repair_leaks`` mark; ``set_maintenance("repair")`` accepts ``damaged``
        status and a ``Failed`` domain, unlike the other maintenance actions.

        The direct ``storage_repair_result`` core dependent is the SINGLE writer of
        ``status`` (ready/damaged/restore); the re-measure branch feeds
        ``storage_repair_size``, which writes ONLY qemu-img-info and never status,
        so a corrupt-but-readable disk cannot be flipped back to ready. That
        re-measure is why ``repair`` is :data:`DiskEffect.SIZE`.

        :param user_id: user executing the repair (auditable).
        :param what: ``"leaks"`` or ``"all"``.
        :param priority: queue priority for the repair task.
        :param secondary_priority: queue priority for the re-measure task.
        :param timeout: repair task timeout (seconds).
        :return: Task ID.
        """
        # imported here to avoid the apiv4 error-factory snapshot-bind race
        from isardvdi_common.helpers.error_factory import Error

        if what not in ("leaks", "all"):
            raise Error(
                "bad_request",
                f"repair 'what' must be 'leaks' or 'all', got {what!r}",
                description_code="storage_repair_invalid_what",
            )
        pending = self.pending_actions or {}
        if self.status != "damaged" and "repair_leaks" not in pending:
            raise Error(
                "precondition_required",
                f"Storage {self.id} is neither damaged nor carrying a repair_leaks "
                "mark; there is nothing to repair.",
                description_code="storage_not_repairable",
            )

        if self._is_base_with_descendants("prepare_base_change"):
            return self.prepare_base_change(
                user_id, f"repair_{what}", priority=priority, timeout=timeout
            )

        # Captured before set_maintenance flips the row: the result handler
        # restores it verbatim if the repair task fails or is cancelled.
        previous_status = self.status

        # a leak repair is quick foreground work (standard); a full repair
        # (leaks + corruption) is heavy best-effort work (maintenance).
        if priority in (None, "default"):
            priority = queue_tiers.repair_tier(what)
        queue_repair = f"storage.{StoragePool.get_best_for_action('qemu_img_check_repair', path=self.directory_path).id}.{priority}"
        queue_backing_chain = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=self.directory_path).id}.{secondary_priority}"

        self.set_maintenance("repair")
        return self.create_task(
            user_id=user_id,
            queue=queue_repair,
            task="qemu_img_check_repair",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_path": self.path,
                    "what": what,
                },
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "storage_repair_result",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "previous_status": previous_status,
                        }
                    },
                },
                {
                    "queue": queue_backing_chain,
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_repair_size",
                            "job_kwargs": {"kwargs": {"storage_id": self.id}},
                        }
                    ],
                },
            ],
        )

    def check_integrity(
        self,
        user_id,
        priority="default",
        retry: int = 0,
        timeout=43200,
    ):
        """Enqueue a read-only ``qemu-img check`` outside a migration. Same guard
        as repair -- never a disk a running desktop holds open -- but the row
        stays as it is (the check writes nothing); the result handler records
        the verdict through :meth:`write_check` plus a ``repair_leaks`` mark on
        leaks, or a ``check_inconclusive`` mark when qemu-img reached none.

        :param user_id: user executing the check (auditable).
        :return: Task ID.
        """
        self.guard("check_integrity")
        if priority in (None, "default"):
            # route by measured cost — a small disk checks in ~2 s so it
            # rides the reserved interactive lane; a big one goes to standard.
            info = getattr(self, "qemu-img-info", None)
            info = info if isinstance(info, dict) else {}
            clusters = (info.get("actual-size") or 0) // (
                info.get("cluster-size") or 65536
            )
            priority = queue_tiers.check_tier(
                clusters, _check_interactive_max_clusters()
            )
        queue_check = f"storage.{StoragePool.get_best_for_action('storage_check', path=self.directory_path).id}.{priority}"
        return self.create_task(
            user_id=user_id,
            queue=queue_check,
            task="storage_check",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {"storage_path": self.path},
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "storage_check_result",
                    "job_kwargs": {"kwargs": {"storage_id": self.id}},
                }
            ],
        )

    def zero_scan(self, user_id, priority="low", retry: int = 0, timeout=43200):
        """Enqueue a read-only exact count of the zeros the disk's file allocates."""
        self.guard("zero_scan")
        queue = f"storage.{StoragePool.get_best_for_action('zero_scan', path=self.directory_path).id}.{priority}"
        return self.create_task(
            user_id=user_id,
            queue=queue,
            task="zero_scan",
            retry=retry,
            retry_intervals=15,
            job_kwargs={"kwargs": {"storage_path": self.path}, "timeout": timeout},
            dependents=[
                {
                    "queue": "core",
                    "task": "zero_scan_result",
                    "job_kwargs": {"kwargs": {"storage_id": self.id}},
                }
            ],
        )

    def disconnect_chain(
        self,
        user_id,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to disconnect the storage.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param priority: Priority
        :type priority: str
        """
        # Guard first: a pool or lane failure must not hide the disk's own refusal.
        self.guard("disconnect")
        disconnect_queue = f"storage.{StoragePool.get_best_for_action('disconnect', path=self.directory_path).id}.{priority}"

        geometry = qcow2_geometry.policy()
        # Before set_maintenance: a malformed value must raise before the row flips to maintenance.
        min_free_bytes = storage_min_free_bytes()
        self.set_maintenance("disconnect")
        return self.create_task(
            user_id=user_id,
            queue=disconnect_queue,
            task="disconnect",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_path": self.path,
                    **geometry,
                    "min_free_bytes": min_free_bytes,
                },
            },
            dependents=[
                {
                    "queue": disconnect_queue,
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                            "qcow2_geometry": geometry,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "storage_update_parent",
                                    "job_kwargs": {
                                        "kwargs": {
                                            "storage_id": self.id,
                                            "disconnected": True,
                                        }
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
        )

    def convert(
        self,
        user_id,
        new_storage: "Storage",
        new_storage_type,
        new_storage_status,
        compress,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to convert the storage.

        Cancellation rides ``Task(self.task).cancel()``; ``run_with_progress``
        in the ``convert`` task body listens via :class:`TaskCancelWatcher`
        and SIGTERMs qemu-img mid-run. The terminal ``update_status``
        maps ``JobStatus.CANCELED`` to ``deleted`` for ``new_storage``.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param new_storage: New storage object
        :type new_storage: isardvdi_common.models.storage.Storage
        :param new_storage_type: New storage type. Supported formats: qcow2, vmdk
        :type new_storage_type: str
        :param new_storage_status: New storage status
        :type new_storage_status: str
        :param compress: Whether to compress the new storage or not
        :type compress: bool
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """

        # qemu-img convert is given no -B, so the destination is a FLAT image:
        # new bytes, and no backing file. Nothing else measures it, so without
        # this the destination reaches its final status carrying no
        # qemu-img-info at all -- and every consumer that sizes a disk from it
        # (quotas, usage, analytics) counts a real disk as zero bytes.
        # It rides a storage queue, so a failed convert leaves it unenqueued
        # rather than measuring a destination that was just unlinked.
        # The measurement must be told the DESTINATION's format: it pins -f
        # rather than probing, and convert is the one action whose output is
        # not qcow2. Measured as qcow2, a good vmdk reads as "could not open"
        # and the row is set to deleted while the file stays on disk forever.
        queue_backing_chain = f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', path=new_storage.directory_path).id}.background"
        dest_type = new_storage_type.lower()

        geometry = qcow2_geometry.policy()
        # Before set_maintenance: a malformed value must raise before the rows are committed.
        min_free_bytes = storage_min_free_bytes()
        # Only a qcow2 destination carries the geometry; a vmdk cannot honour qcow2 options.
        measure_kwargs = {
            "storage_id": new_storage.id,
            "storage_path": new_storage.path,
            "storage_type": dest_type,
        }
        if dest_type == "qcow2":
            measure_kwargs["qcow2_geometry"] = geometry

        self.set_maintenance("convert")
        return self.create_task(
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('convert', path=self.directory_path).id}.{priority}",
            task="convert",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "source_disk_path": self.path,
                    "dest_disk_path": new_storage.path,
                    "format": dest_type,
                    "compression": compress,
                    **geometry,
                    "min_free_bytes": min_free_bytes,
                },
            },
            dependents=[
                {
                    "queue": queue_backing_chain,
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {"kwargs": measure_kwargs},
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                        }
                    ],
                },
                {
                    "queue": "core",
                    "task": "update_status",
                    "job_kwargs": {
                        "kwargs": {
                            "statuses": {
                                "_all": {
                                    "ready": {
                                        "storage": [self.id],
                                    },
                                },
                                "finished": {
                                    new_storage_status: {
                                        "storage": [new_storage.id],
                                    },
                                },
                                "canceled": {
                                    "deleted": {
                                        "storage": [new_storage.id],
                                    },
                                },
                                # A failed convert surfaces to the consumer as
                                # job_status="failed" (a running-cancel raises,
                                # too). Delete the half-written destination
                                # instead of leaving it at its target status —
                                # otherwise a partial/corrupt disk reads as a
                                # good one.
                                "failed": {
                                    "deleted": {
                                        "storage": [new_storage.id],
                                    },
                                },
                            }
                        }
                    },
                },
                {
                    "queue": "core",
                    "task": "convert_discard_destination",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": new_storage.id,
                            "path": new_storage.path,
                        }
                    },
                },
                _release_step(self.id, "convert", always=True),
            ],
        )

    def recreate(
        self,
        user_id,
        domain_id,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to recreate the storage.
        This tasks will delete the current storage and create a new one with the same parent. The domains passed as argument will be updated to use the new storage.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param domain_id: Domain ID to update the storage
        :type domain_id: str
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        from isardvdi_common.helpers.error_factory import Error

        # recreate is a foreground op (fresh disk from the parent, then delete the
        # old one): route its default to the seconds ``standard`` lane, not the
        # sub-second reserved (interactive) pool a plain ``create`` would take. An
        # explicit non-default priority from the caller is still honoured.
        if priority == "default":
            priority = "standard"

        if not self.parent:
            raise Error(
                "precondition_required",
                "Storage parent missing",
                description_code="storage_has_no_parent",
            )

        if not self.operational:
            raise Error(
                "precondition_required",
                "Storage parent not ready",
                description_code="storage_parent_not_ready",
            )

        if not Storage.exists(self.parent):
            raise Error(
                "precondition_required",
                "Storage parent missing",
                description_code="storage_has_no_parent",
            )

        if domain_id and domain.Domain.exists(domain_id):
            disks = (
                domain.Domain(domain_id)
                .create_dict.get("hardware", {})
                .get("disks", [])
            )
            if len(disks) > 1:
                # The repoint writes ``disks[0]``, so replacing any other disk of
                # a multi-disk desktop would wire the wrong one.
                raise Error(
                    "bad_request",
                    "Multi-disk desktops are not supported by recreate",
                    description_code="multi_disk_recreate_unsupported",
                )

        storage_parent = Storage(self.parent)
        storage_parent.refuse_derive()
        parent_args = {
            "parent_path": storage_parent.path,
            "parent_type": storage_parent.type,
        }

        status_logs = self.status_logs
        status_logs.append({"time": int(time()), "status": f"recreated from {self.id}"})

        geometry = qcow2_geometry.policy()

        # Build the lane once and hand the same string to create_task, so the two cannot diverge.
        create_queue = f"storage.{StoragePool.get_best_for_action('create', new_storage_directory_path(self.user_id, self.pool_usage)).id}.{priority}"
        queue_coverage.check_shed(
            Task._redis,
            queue_tiers.retier_queue(
                create_queue, "create", queue_tiers.resolve_category(self.category)
            ),
            category=queue_tiers.resolve_category(self.category),
        )

        # ``set_maintenance`` is the only step that validates this row's own
        # status, so nothing may be allocated before it has passed.
        self.set_maintenance("recreate")

        new_storage = Storage.new_dict(
            self.user_id,
            self.pool_usage,
            storage_parent.id,
        )
        new_storage.status_logs = status_logs

        new_storage_path = str(
            new_storage.directory_path + "/" + new_storage.id + "." + new_storage.type
        )
        # The caller may recreate a disk that no domain uses; an empty list keeps
        # the release branch from handing the handler a None to look up.
        release_domain_ids = [domain_id] if domain_id else []

        try:
            return self.create_task(
                user_id=user_id,
                queue=create_queue,
                task="create",
                retry=retry,
                retry_intervals=15,
                # The row this chain allocates must answer for itself in the
                # per-owner index; the old row is the one the chain deletes.
                index_owners=[self.id, new_storage.id],
                job_kwargs={
                    "kwargs": {
                        "storage_path": new_storage_path,
                        "storage_type": new_storage.type,
                        **geometry,
                        **parent_args,
                    },
                },
                dependents=[
                    {
                        # Only fires when the create itself died: nothing was
                        # repointed, so give the desktop back its intact disk.
                        "queue": "core",
                        "task": "update_status",
                        "job_kwargs": {
                            "kwargs": {
                                "statuses": {
                                    "failed": {
                                        "ready": {"storage": [self.id]},
                                        "Stopped": {"domain": release_domain_ids},
                                        new_storage.status: {
                                            "storage": [new_storage.id]
                                        },
                                    },
                                    "canceled": {
                                        "ready": {"storage": [self.id]},
                                        "Stopped": {"domain": release_domain_ids},
                                        new_storage.status: {
                                            "storage": [new_storage.id]
                                        },
                                    },
                                }
                            }
                        },
                    },
                    {
                        "queue": f"storage.{StoragePool.get_best_for_action('qemu_img_info_backing_chain', new_storage.directory_path).id}.{priority}",
                        "task": "qemu_img_info_backing_chain",
                        "job_kwargs": {
                            "kwargs": {
                                "storage_id": new_storage.id,
                                "storage_path": new_storage_path,
                                "qcow2_geometry": geometry,
                            }
                        },
                        "dependents": [
                            {
                                "queue": "core",
                                "task": "storage_update",
                                "dependents": [
                                    {
                                        "queue": "core",
                                        "task": "domain_change_storage",
                                        "job_kwargs": {
                                            "kwargs": {
                                                "domain_id": domain_id,
                                                "storage_id": new_storage.id,
                                            },
                                        },
                                        "dependents": [
                                            {
                                                # Below the repoint, never beside it: the
                                                # old file outlives the desktop's move.
                                                "queue": f"storage.{StoragePool.get_best_for_action('delete', self.directory_path).id}.{priority}",
                                                "task": "delete",
                                                "job_kwargs": {
                                                    "kwargs": {
                                                        "path": self.path,
                                                        "pool_root": StoragePool.mountpoint_for_path(
                                                            self.path
                                                        ),
                                                    }
                                                },
                                                "dependents": [
                                                    {
                                                        "queue": "core",
                                                        "task": "update_status",
                                                        "job_kwargs": {
                                                            "kwargs": {
                                                                "statuses": {
                                                                    "finished": {
                                                                        "deleted": {
                                                                            "storage": [
                                                                                self.id
                                                                            ],
                                                                        }
                                                                    },
                                                                    "failed": {
                                                                        "ready": {
                                                                            "storage": [
                                                                                self.id
                                                                            ],
                                                                        }
                                                                    },
                                                                    "canceled": {
                                                                        "ready": {
                                                                            "storage": [
                                                                                self.id
                                                                            ],
                                                                        }
                                                                    },
                                                                }
                                                            }
                                                        },
                                                        "dependents": [
                                                            {
                                                                "queue": "core",
                                                                "task": "storage_delete",
                                                                "job_kwargs": {
                                                                    "kwargs": {
                                                                        "storage_id": self.id,
                                                                    }
                                                                },
                                                            }
                                                        ],
                                                    }
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    },
                ],
            )
        except Exception:
            # Admission can still refuse after the row exists; drop it while it
            # is still the untouched row this call allocated.
            Storage.delete_document_if(
                new_storage.id, field="status", values=["non_existing"]
            )
            raise

    @classmethod
    def create_new_storage(
        cls,
        user_id,
        pool_usage,
        parent_id,
        size,
        storage_type="qcow2",
        priority="default",
        retry: int = 0,
    ):
        """
        Create a new storage.

        :param user_id: User ID of the user executing the task and owner of the new storage.
        :type user_id: str
        :param pool_usage: Pool usage
        :type pool_usage: str
        :param parent_id: Parent storage ID
        :type parent_id: str
        :param size: Size like qemu-img command
        :type size: str
        :param storage_type: Storage type. Supported formats: qcow2, vmdk
        :type storage_type: str
        :param priority: Priority
        :type priority: str
        :return: Tuple with the new storage and the task ID
        :rtype: Tuple[isardvdi_common.models.storage.Storage, str]
        """
        # No parent_id means a brand-new blank disk; the storage worker's
        # create task omits the backing file in that case.
        from isardvdi_common.helpers.error_factory import Error

        parent_args = {}
        if parent_id:
            if not Storage.exists(parent_id):
                raise Error(
                    "not_found",
                    f"Parent storage {parent_id} not found",
                    description_code="parent_storage_not_found",
                )
            storage_parent = Storage(parent_id)
            storage_parent.refuse_derive()
            if storage_parent.type != storage_type:
                raise Error(
                    "precondition_required",
                    "Parent storage type does not match",
                    description_code="parent_storage_type_mismatch",
                )
            parent_args = {
                "parent_path": storage_parent.path,
                "parent_type": storage_parent.type,
            }

        storage = Storage.new_dict(
            user_id=user_id,
            pool_usage=pool_usage,
            parent_id=parent_id or None,
            format=storage_type,
        )
        if parent_id and (Storage.get(parent_id) or {}).get("status") != "ready":
            # the parent was parked after the check above and before this row existed
            Storage.delete(storage.id)
            raise Error(
                "precondition_required",
                "Parent storage is not ready",
                description_code="storage_not_ready",
            )
        storage.status_logs = [{"time": int(time()), "status": "created"}]

        geometry = qcow2_geometry.policy()
        storage.set_maintenance("create")
        # ``create_task`` returns the root task id; the row's ``task`` scalar is
        # retired and no longer written, so it is the return value or nothing.
        task_id = storage.create_task(
            user_id=storage.user_id,
            queue=f"storage.{storage.pool.id}.{priority}",
            task="create",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "storage_path": storage.path,
                    "storage_type": storage.type,
                    "size": size,
                    **geometry,
                    **parent_args,
                },
            },
            dependents=[
                {
                    "queue": f"storage.{storage.pool.id}.{priority}",
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": storage.id,
                            "storage_path": storage.path,
                            "qcow2_geometry": geometry,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                        }
                    ],
                },
            ],
        )

        return (storage, task_id)

    @classmethod
    def create_new_storage_for_domain(
        cls,
        domain_id,
        user_id,
        pool_usage,
        parent_id=None,
        size=None,
        storage_type="qcow2",
        priority="default",
        retry: int = 0,
    ):
        """
        Create a new storage owned by a domain and enqueue the full RQ chain
        in one shot. For callers that need to inject the storage's id/path
        into the domain row *before* inserting the domain (so engine restart
        cleanup can trace the in-flight task via the ``storage_ids`` index),
        call ``Storage.new_dict`` + ``enqueue_disk_creation_chain_for_domain``
        directly instead of this convenience wrapper.

        :return: Tuple with the new storage and the root task ID
        :rtype: Tuple[isardvdi_common.models.storage.Storage, str]
        """
        storage = Storage.new_dict(
            user_id=user_id,
            pool_usage=pool_usage,
            parent_id=parent_id,
            format=storage_type,
        )
        storage.status_logs = [{"time": int(time()), "status": "created"}]
        # Same contract as ``create_new_storage``: the chain enqueuer hands
        # back the root task id, and the retired scalar answers nothing.
        task_id = storage.enqueue_disk_creation_chain_for_domain(
            domain_id=domain_id,
            size=size,
            priority=priority,
            retry=retry,
        )
        return (storage, task_id)

    @staticmethod
    def _preflight_lane(queue, domain_id, pool_id, what, category=None):
        """Ask the lane BEFORE any state mutation, and say so in product terms.

        Without this the refusal still happens, but later and deeper: the row is
        already in maintenance or CreatingDisk, and the operator is left with a
        stuck row and a traceback instead of a sentence naming the pool. The
        shed itself fails open on coverage uncertainty, so a worker restart
        never fails a create.
        """
        # Imported here, as everywhere else in this module: models/domain imports
        # back from models/storage, so a module-level import is a cycle.
        from isardvdi_common.models.domain import Domain

        try:
            queue_coverage.check_shed(Task._redis, queue, category=category)
        except Error as shed_error:
            if domain_id and Domain.exists(domain_id):
                domain = Domain(domain_id)
                domain.status = "Failed"
                description_code = getattr(shed_error, "error", {}).get(
                    "description_code"
                )
                if description_code == "storage_overloaded_retry_later":
                    domain.detail = (
                        f"{what} not created: storage pool {pool_id} "
                        "is temporarily overloaded, please retry"
                    )
                else:
                    domain.detail = (
                        f"{what} not created: storage pool {pool_id} "
                        "has no online storage worker"
                    )
            raise shed_error

    def enqueue_disk_creation_chain_for_domain(
        self,
        domain_id,
        size=None,
        priority="default",
        retry: int = 0,
    ):
        """
        Enqueue the chain that builds the qcow2 file on a storage worker and
        wires the resulting storage back into the domain row via the
        change-handler ``task_results.domain.handle_domain_change_storage``
        handler. The storage row must already exist (``Storage.new_dict``).

        Chain:
            create  (storage.{pool}.{priority} — root)
              -> qemu_img_info_backing_chain
                -> storage_update
                  -> domain_change_storage
                    -> update_status  (FAILED/CANCELED -> "Failed")

        The pre-MR-3 root ``domain_creating_disk`` is now applied
        inline (just a Creating/CreatingDiskFromScratch -> CreatingDisk
        status flip) because the post-MR-3 stack has no worker on the
        ``core`` queue — change-handler's stream consumer can only be
        driven by ``kind=result`` events from the storage worker.

        Pass ``size`` as a qemu-img size string for scratch disks (no
        parent). For template-derived disks the backing file determines
        sizing and ``size`` can be left as ``None``.

        :return: Root task ID
        :rtype: str
        """
        # Typed ``Error`` so apiv4's exception mapper produces 404/428
        # responses with a readable description, instead of a generic
        # 500 from a plain ``Exception``. Import inside the function to
        # avoid the snapshot-bind race documented in
        # ``reference_apiv4_error_factory_race.md``.
        from isardvdi_common.helpers.error_factory import Error

        if self.parent:
            if not Storage.exists(self.parent):
                raise Error(
                    "not_found",
                    f"Parent storage {self.parent} not found",
                    description_code="parent_storage_not_found",
                )
            storage_parent = Storage(self.parent)
            storage_parent.refuse_derive()
            if storage_parent.type != self.type:
                raise Error(
                    "precondition_required",
                    f"Parent storage {self.parent} type ({storage_parent.type!r}) "
                    f"does not match this storage type ({self.type!r})",
                    description_code="parent_storage_type_mismatch",
                )
            parent_args = {
                "parent_path": storage_parent.path,
                "parent_type": storage_parent.type,
            }
        else:
            if not size:
                raise Error(
                    "bad_request",
                    "Scratch disk creation requires a size",
                    description_code="scratch_size_required",
                )
            parent_args = {}

        geometry = qcow2_geometry.policy()
        create_kwargs = {
            "storage_path": self.path,
            "storage_type": self.type,
            **geometry,
            **parent_args,
        }
        if size is not None:
            create_kwargs["size"] = size

        # ``domain_creating_disk`` used to be the chain root on the
        # ``core`` queue, but post-MR-3 there is no worker that pops
        # ``core`` — the change-handler stream consumer only fires on
        # ``kind=result`` events from the storage worker, so a core
        # root deadlocks immediately. Apply the same status flip
        # inline (mirrors
        # ``change_handler.task_results.domain.handle_domain_creating_disk``
        # exactly) and root the chain on the first storage task.
        from isardvdi_common.models.domain import Domain

        # Pre-flight: refuse a disk-create whose pool has no live consumer OR
        # whose foreground lane is overloaded, BEFORE mutating the
        # domain/storage state, and mark the domain Failed with a
        # category-scoped reason (the storage analog of "no hypervisors
        # online") so the desktop shows why instead of stranding in
        # CreatingDisk or hitting the same 429 later at enforce_shed.
        # check_shed fails open on coverage uncertainty, so a worker-restart
        # blip never falsely fails a desktop.
        create_queue = queue_tiers.retier_queue(
            f"storage.{self.pool.id}.{priority}",
            "create",
            queue_tiers.resolve_category(self.category),
        )
        self._preflight_lane(
            create_queue,
            domain_id,
            self.pool.id,
            "desktop disk",
            category=queue_tiers.resolve_category(self.category),
        )

        # Register before parking so a parked row always names its task;
        # enqueue after the park, never before.
        task = self.create_task(
            user_id=self.user_id,
            queue=f"storage.{self.pool.id}.{priority}",
            task="create",
            retry=retry,
            retry_intervals=15,
            job_kwargs={"kwargs": create_kwargs},
            dependents=[
                {
                    "queue": f"storage.{self.pool.id}.{priority}",
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                            "qcow2_geometry": geometry,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "domain_change_storage",
                                    "job_kwargs": {
                                        "kwargs": {
                                            "domain_id": domain_id,
                                            "storage_id": self.id,
                                        },
                                    },
                                    "dependents": [
                                        {
                                            "queue": "core",
                                            "task": "update_status",
                                            "job_kwargs": {
                                                "kwargs": {
                                                    "statuses": {
                                                        JobStatus.FAILED: {
                                                            "Failed": {
                                                                "domain": [domain_id],
                                                                "storage": [self.id],
                                                            },
                                                        },
                                                        JobStatus.CANCELED: {
                                                            "Failed": {
                                                                "domain": [domain_id],
                                                                "storage": [self.id],
                                                            },
                                                        },
                                                    },
                                                },
                                            },
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
            enqueue=False,
        )
        try:
            if Domain.exists(domain_id):
                _d = Domain(domain_id)
                if _d.status in ("Creating", "CreatingDiskFromScratch"):
                    _d.status = "CreatingDisk"
            self.set_maintenance("create")
        except Exception:
            # Drop the registered-but-unenqueued task so its index entry cannot
            # read as live work.
            task.cancel()
            raise
        return task.enqueue().id

    def enqueue_template_creation_chain_from_desktop(
        self,
        desktop_id,
        template_id,
        template_storage_id,
        priority="template",
        retry: int = 0,
        timeout=43200,
        desktop_restore=None,
    ):
        """Enqueue the chain that turns this desktop's qcow2 into a template
        base disk plus a fresh overlay at the desktop's old path.

        Replaces the engine's deleted SSH path
        (``ui_actions.create_template_disks_from_domain`` +
        ``threads.launch_action_create_template_disk``) with an RQ task
        chain that mirrors the topology of
        :meth:`enqueue_disk_creation_chain_for_domain`.

        Caller invariants (apiv4 ``CommonTemplates.new_template``):
          * ``self`` is the desktop's existing Storage row,
            ``status == "ready"``.
          * ``template_storage_id`` already exists with
            ``status == "non_existing"``, allocated under the template pool,
            with ``parent = self.parent`` (so it inherits the desktop's
            backing chain root).
          * Both the desktop and template ``domains`` rows exist with
            ``status == "CreatingTemplate"``. The desktop is *not*
            ``Stopped`` — that prevents any other caller from acquiring
            either storage row via :meth:`set_maintenance` while the chain
            runs, so we deliberately do NOT call ``set_maintenance`` on
            ``self``.

        Chain (``move`` runs on the destination pool — that worker writes
        the new template file; the source-side backing-chain refresh runs
        on the source pool because that worker can read the desktop's
        rewritten overlay):

            storage.{dst_pool}.{prio}: move(method="auto",
                                            origin=desktop.path,
                                            destination=template.path,
                                            remove_source_file=True)
              -> storage.{dst_pool}.{prio}: create(storage_path=desktop.path,
                                                    storage_type=qcow2,
                                                    parent_path=template.path,
                                                    parent_type=qcow2)
                -> storage.{dst_pool}.{prio}: qemu_img_info_backing_chain(template)
                  -> core: storage_update           # template -> ready,
                                                    # _promote_domains_to_stopped
                    -> storage.{src_pool}.{prio}: qemu_img_info_backing_chain(desktop)
                      -> core: storage_update       # desktop -> ready,
                                                    # parent flipped to template
                        -> core: update_status      # FAILED/CANCELED -> Failed
                                                    # for both rows + both domains

        Status transitions:
            queued       → CreatingTemplate (set by caller before insert)
            running      → CreatingTemplate (no flip needed; rsync progress
                                              streams via stream:task-results
                                              → change-handler emit_task_feedback)
            finished     → Stopped          (via storage_update →
                                              _promote_domains_to_stopped on
                                              both storages)
            failed/canceled → Failed        (dependent update_status)
            move failed, file whole → Stopped (core template_move_failed off
                                              the root move; the terminal
                                              update_status then leaves it)

        Cancellation rides ``Task(self.task).cancel()``; ``run_with_progress``
        in the ``move`` task body listens via :class:`TaskCancelWatcher`
        and SIGTERMs rsync mid-run. The terminal ``update_status`` maps
        both ``FAILED`` and ``CANCELED`` to ``Failed`` on both rows.

        :param desktop_id: Source desktop domain id.
        :param template_id: New template domain id (already inserted).
        :param template_storage_id: New template storage id (already
            allocated via ``Storage.new_dict``).
        :param priority: RQ priority bucket. Defaults to ``"template"`` so the
            whole chain rides the dedicated governed template lane — a heavy
            whole-disk copy that must never block (or be blocked by) quick bulk
            creates, and never touches the reserved/std foreground pools.
        :param desktop_restore: Desktop fields to put back when the root ``move``
            fails with the desktop's file whole (copy refused, or source unlink
            failed after a finished copy).
        :param retry: Number of retries on the root ``move`` task.
        :param timeout: Per-task timeout in seconds (default 12 h, matches
            :meth:`rsync`).
        :return: Root task id.
        """
        # Typed ``Error`` so apiv4 maps to 404/428 instead of falling
        # through to 500. See the note in
        # ``enqueue_disk_creation_chain_for_domain`` for the in-function
        # import rationale.
        from isardvdi_common.helpers.error_factory import Error

        if not Storage.exists(template_storage_id):
            raise Error(
                "not_found",
                f"Template storage {template_storage_id} not found",
                description_code="template_storage_not_found",
            )
        self.guard("template_from_desktop")
        template_storage = Storage(template_storage_id)
        dst_pool = template_storage.pool
        src_pool = self.pool
        if dst_pool is None or src_pool is None:
            raise Error(
                "precondition_required",
                f"No storage pool resolved for template {template_storage_id} "
                f"or desktop {desktop_id}",
                description_code="storage_no_pool",
            )

        # The rows this chain parks. Naming them as owners of its tasks is the
        # whole of it: the index then answers "what is this row busy with" for
        # the parked template row exactly as it does for the desktop, which is
        # what the 428 gate and the self-heal's liveness check both ask. The
        # marker this replaces had to be written before the park and read only
        # while parked, because nothing ever cleared it; an owner list has
        # neither problem, since it names THIS chain's task and nothing else.
        parked_rows = [template_storage]

        # The new template storage is fresh (status="non_existing"); the
        # "create" maintenance label is allowlisted for that and skips the
        # domain-stopped check (the template domain is in CreatingTemplate
        # by construction). The desktop's existing storage is left in
        # "ready" — see docstring for the locking argument.
        # Both pools, before the maintenance label: the chain roots on the destination
        # and hands a later step to the source.
        for pool_id in dict.fromkeys([dst_pool.id, self.pool.id]):
            self._preflight_lane(
                # No category segment: coverage is per (pool, tier), and resolving the
                # owner here would hit the database for an answer that does not need it.
                queue_tiers.retier_queue(f"storage.{pool_id}.{priority}", "move"),
                template_id,
                pool_id,
                "template disk",
            )

        geometry = qcow2_geometry.policy()
        # method="auto" is a real rsync copy across filesystems, so the move is gated too.
        min_free_bytes = storage_min_free_bytes()
        template_storage.set_maintenance("create")

        return self.create_task(
            user_id=self.user_id,
            queue=f"storage.{dst_pool.id}.{priority}",
            task="move",
            retry=retry,
            retry_intervals=15,
            # The other face of the park, from the same list: this row plus
            # every row this chain parks.
            index_owners=[self.id, *(row.id for row in parked_rows)],
            job_kwargs={
                "kwargs": {
                    "origin_path": self.path,
                    "destination_path": template_storage.path,
                    "method": "auto",
                    "remove_source_file": True,
                    "min_free_bytes": min_free_bytes,
                    # Surface rsync progress on the new template's row so
                    # the templates list in old-frontend / Vue 3 can render
                    # the same kind of progress bar Media downloads have.
                    "progress_domain_id": template_id,
                },
                "timeout": timeout,
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "template_move_failed",
                    "job_kwargs": {
                        "kwargs": {
                            "desktop_id": desktop_id,
                            "template_id": template_id,
                            "template_storage_id": template_storage_id,
                            "desktop_restore": desktop_restore or {},
                        }
                    },
                },
                {
                    "queue": f"storage.{dst_pool.id}.{priority}",
                    "task": "create",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_path": self.path,
                            "storage_type": self.type,
                            "parent_path": template_storage.path,
                            "parent_type": template_storage.type,
                            **geometry,
                        }
                    },
                    "dependents": [
                        {
                            "queue": f"storage.{dst_pool.id}.{priority}",
                            "task": "qemu_img_info_backing_chain",
                            "job_kwargs": {
                                "kwargs": {
                                    "storage_id": template_storage_id,
                                    "storage_path": template_storage.path,
                                }
                            },
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "storage_update",
                                    "dependents": [
                                        # Mirror main's post-SSH
                                        # ``Storage(template_storage_id).find()``:
                                        # re-resolve template_storage.parent
                                        # from on-disk backing-filename via
                                        # storage_update_parent. Without
                                        # this, the new template row stays
                                        # with parent=None even when the
                                        # disk has a real backing file.
                                        {
                                            "queue": "core",
                                            "task": "storage_update_parent",
                                            "job_kwargs": {
                                                "kwargs": {
                                                    "storage_id": template_storage_id,
                                                }
                                            },
                                        },
                                        {
                                            "queue": f"storage.{src_pool.id}.{priority}",
                                            "task": "qemu_img_info_backing_chain",
                                            "job_kwargs": {
                                                "kwargs": {
                                                    "storage_id": self.id,
                                                    "storage_path": self.path,
                                                    "qcow2_geometry": geometry,
                                                }
                                            },
                                            "dependents": [
                                                {
                                                    "queue": "core",
                                                    "task": "storage_update",
                                                    "dependents": [
                                                        # Mirror main's
                                                        # post-SSH
                                                        # ``Storage(domain_storage_id).find()``:
                                                        # flip the desktop
                                                        # storage's parent
                                                        # to the new
                                                        # template via
                                                        # storage_update_parent.
                                                        {
                                                            "queue": "core",
                                                            "task": "storage_update_parent",
                                                            "job_kwargs": {
                                                                "kwargs": {
                                                                    "storage_id": self.id,
                                                                }
                                                            },
                                                        },
                                                        {
                                                            "queue": "core",
                                                            "task": "update_status",
                                                            "job_kwargs": {
                                                                "kwargs": {
                                                                    "statuses": {
                                                                        JobStatus.FAILED: {
                                                                            "Failed": {
                                                                                "domain": [
                                                                                    desktop_id,
                                                                                    template_id,
                                                                                ],
                                                                                "storage": [
                                                                                    self.id,
                                                                                    template_storage_id,
                                                                                ],
                                                                            },
                                                                        },
                                                                        JobStatus.CANCELED: {
                                                                            "Failed": {
                                                                                "domain": [
                                                                                    desktop_id,
                                                                                    template_id,
                                                                                ],
                                                                                "storage": [
                                                                                    self.id,
                                                                                    template_storage_id,
                                                                                ],
                                                                            },
                                                                        },
                                                                    },
                                                                    "only_while": {
                                                                        "domain": desktop_id,
                                                                        "statuses": [
                                                                            "CreatingTemplate"
                                                                        ],
                                                                    },
                                                                },
                                                            },
                                                        },
                                                    ],
                                                }
                                            ],
                                        },
                                    ],
                                }
                            ],
                        }
                    ],
                },
            ],
        )

    def enqueue_registry_download_chain_for_domain(
        self,
        domain_id,
        url,
        headers=None,
        insecure_ssl=False,
        google_drive_cookie=None,
        priority="low",
        retry: int = 0,
    ):
        """Enqueue the chain that downloads a registry-domain qcow2.

        Replaces the engine's deleted ``DownloadThread.table=='domains'``
        SSH-curl path with the same RQ-task topology already used by
        media URL downloads. Status transitions:

            queued       → DownloadStarting (set by caller before insert)
            running      → Downloading      (flipped inside download_url_for_domain)
            finished     → Stopped          (via storage_update →
                                              _promote_domains_to_stopped)
            failed/canceled → Failed        (dependent update_status)

        Cancellation rides ``Task(self.task).cancel()``; the
        ``download_url_for_domain`` body's :class:`TaskCancelWatcher`
        notices via the generic ``task:cancel:<id>`` pub/sub channel.

        :return: Root task id.
        """
        from isardvdi_common.helpers.error_factory import Error

        pool = self.pool
        if pool is None:
            raise Error(
                "precondition_required",
                f"No storage pool found for domain {domain_id}",
            )

        download_kwargs = {
            "domain_id": domain_id,
            "storage_id": self.id,
            "url": url,
            "dest_path": self.path,
            "headers": list(headers or []),
            "insecure_ssl": bool(insecure_ssl),
            "google_drive_cookie": google_drive_cookie,
        }

        self.set_maintenance("download")
        return self.create_task(
            user_id=self.user_id,
            queue=f"storage.{pool.id}.{priority}",
            task="download_url_for_domain",
            retry=retry,
            retry_intervals=15,
            job_kwargs={"kwargs": download_kwargs},
            dependents=[
                {
                    "queue": f"storage.{pool.id}.{priority}",
                    "task": "qemu_img_info_backing_chain",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update",
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "update_status",
                                    "job_kwargs": {
                                        "kwargs": {
                                            "statuses": {
                                                JobStatus.FAILED: {
                                                    "Failed": {
                                                        "domain": [domain_id],
                                                        "storage": [self.id],
                                                    }
                                                },
                                                JobStatus.CANCELED: {
                                                    "Failed": {
                                                        "domain": [domain_id],
                                                        "storage": [self.id],
                                                    }
                                                },
                                            },
                                        },
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
        )

    def abort_operations(
        self,
        user_id,
    ):
        """
        Create a task to abort the current storage operations.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :return: Task ID
        :rtype: str
        """
        storage_pool = StoragePool.get_best_for_action(
            "abort", path=self.directory_path
        )

        # The old ``delete_task`` chain root on ``core`` deadlocks
        # post-MR-3 (no worker on ``core`` — change-handler's stream
        # consumer can only be driven by ``kind=result`` events from a
        # storage worker). Cancel the in-flight RQ Task in-process,
        # then root the chain on the storage-side
        # ``qemu_img_info_backing_chain`` so the consumer takes over
        # naturally.
        in_flight = current_task_id(Task._redis, self.id)
        if in_flight:
            try:
                Task(in_flight).cancel()
            except Exception:
                # Best-effort — Task.cancel is itself best-effort
                # (see Task.cancel docstring). Even if cancel raises,
                # the post-abort qemu_img_info_backing_chain + storage_update
                # below will reset the storage row to its real on-disk
                # state.
                pass

        return self.create_task(
            user_id=user_id,
            queue=f"storage.{storage_pool.id}.default",
            task="qemu_img_info_backing_chain",
            blocking=False,
            job_kwargs={
                "kwargs": {
                    "storage_id": self.id,
                    "storage_path": self.path,
                }
            },
            dependents=[
                {
                    "queue": "core",
                    "task": "storage_update",
                }
            ],
        )

    """
    Tasks for storages with uuid
    """

    def set_path(
        self,
        user_id,
        new_path,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to set the storage path to a new path.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param new_path: New path
        :type new_path: str
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        from isardvdi_common.helpers.error_factory import Error

        if get_storage_id_from_path(new_path) != self.id:
            raise Error(
                "precondition_required",
                f"Storage ID {self.id} does not match the path {new_path}",
                description_code="storage_id_mismatch",
            )

        if self.path == new_path:
            raise Error(
                "bad_request",
                f"Path {new_path} is the same as the storage path",
            )

        # ``storage_update_dict`` was the chain root on ``core``, but
        # post-MR-3 the ``core`` queue has no worker. Apply the storage
        # row update inline (mirrors
        # ``change_handler.task_results.storage.handle_storage_update_dict``:
        # set status, directory_path, qemu-img-info.filename) and root
        # the chain on the first storage task (``touch``).
        # the row is forced ready below, so every other check runs before it is written
        refused = self._refusal("set_path", "ready")
        if refused:
            raise Error(
                "precondition_required", refused[1], description_code=refused[0]
            )

        from rethinkdb import r as _r

        with self._rdb_context():
            _r.table("storage").get(self.id).update(
                {
                    "status": "ready",
                    "directory_path": new_path.split("/" + self.id)[0],
                    "qemu-img-info": {"filename": new_path},
                }
            ).run(self._rdb_connection)

        self.set_maintenance("set_path")
        return self.create_task(
            blocking=True,
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('touch', path=new_path).id}.{priority}",
            task="touch",
            retry=retry,
            retry_intervals=15,
            job_kwargs={"kwargs": {"path": new_path}},
            dependents=[
                {
                    "queue": f"storage.{StoragePool.get_best_for_action('find', path=new_path).id}.{priority}",
                    "task": "find",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            # self.path still reads the old path here
                            "storage_path": new_path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update_pool",
                            "job_kwargs": {
                                "kwargs": {
                                    "storage_id": self.id,
                                    "owner": True,
                                }
                            },
                            "dependents": [
                                {
                                    "queue": "core",
                                    "task": "storage_update_parent",
                                    "job_kwargs": {"kwargs": {"storage_id": self.id}},
                                }
                            ],
                        }
                    ],
                }
            ],
        )

    def _refuse_if_path_backs_disks(self, path):
        """Refuse when a qcow2 on disk reads through ``path``, or the worker cannot say."""
        from isardvdi_common.helpers.error_factory import Error
        from isardvdi_common.lib.storage.storage import StorageProcessed

        result = StorageProcessed.scan_on_disk_dependents(
            path, directory_path=self.directory_path
        )
        if not result["ok"] or result["dependents"] or result["unreadable"]:
            raise Error(
                "precondition_required",
                f"{path} backs other disks, or its dependents could not be verified",
                description_code="storage_has_children",
            )

    def delete_path(
        self,
        user_id,
        path,
        priority="default",
        retry: int = 0,
    ):
        """
        Create a task to delete the disk image from the provided path.

        :param user_id: User ID of the user executing the task
        :type user_id: str
        :param path: Path to delete
        :type path: str
        :param priority: Priority
        :type priority: str
        :return: Task ID
        :rtype: str
        """
        from isardvdi_common.helpers.error_factory import Error

        if get_storage_id_from_path(path) != self.id:
            raise Error(
                "precondition_required",
                f"Storage ID {self.id} does not match the path {path}",
                description_code="storage_id_mismatch",
            )

        if self.path == path:
            raise Error(
                "bad_request",
                f"Path {path} is the same as the storage path",
            )

        self._refuse_if_path_backs_disks(path)
        self.set_maintenance("delete_path")
        return self.create_task(
            user_id=user_id,
            queue=f"storage.{StoragePool.get_best_for_action('delete', path=self.directory_path).id}.{priority}",
            task="delete",
            retry=retry,
            retry_intervals=15,
            job_kwargs={
                "kwargs": {
                    "path": path,
                    "pool_root": StoragePool.mountpoint_for_path(path),
                },
            },
            dependents=[
                {
                    "queue": f"storage.{StoragePool.get_best_for_action('find', path=self.directory_path).id}.{priority}",
                    "task": "find",
                    "job_kwargs": {
                        "kwargs": {
                            "storage_id": self.id,
                            "storage_path": self.path,
                        }
                    },
                    "dependents": [
                        {
                            "queue": "core",
                            "task": "storage_update_pool",
                            "job_kwargs": {
                                "kwargs": {
                                    "storage_id": self.id,
                                    "owner": True,
                                }
                            },
                        }
                    ],
                },
            ],
        )
