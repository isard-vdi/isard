import asyncio
import logging as log
import os
import time
import traceback
from datetime import datetime, timedelta, timezone

from cachetools import cached
from cachetools.keys import hashkey
from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.bastion import Bastion
from isardvdi_common.helpers.bookings import Bookings
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.category_secrets import redact_categories
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.helpers import Helpers as CommonHelpers
from isardvdi_common.helpers.quotas import Quotas
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.helpers.user_storage import UserStorage
from isardvdi_common.lib import queue_coverage, queue_tiers
from isardvdi_common.lib.notifications.notifications_data import (
    NotificationsDataProcessed,
)
from isardvdi_common.lib.storage import actions as disk_actions
from isardvdi_common.lib.storage import purge_context
from isardvdi_common.lib.vgpu_state import vgpu_pool_frees_for_domain
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.storage_pool import StoragePool
from isardvdi_common.models.targets import Targets
from isardvdi_common.models.task import Task
from isardvdi_common.schemas.migrations import MigrationsStatusEnum
from isardvdi_common.schemas.recycle_bin import RecycleBinStatusEnum
from isardvdi_common.schemas.storage import StorageStatusEnum
from rethinkdb import r

# STORAGE_DELETE_RETRY=0 disables the worker-side retry of a purge delete
_DELETE_TASK_RETRY = (
    int(os.environ["STORAGE_DELETE_RETRY"])
    if os.environ.get("STORAGE_DELETE_RETRY")
    else 2
)
_DELETE_TASK_RETRY_INTERVALS = [30, 120]

# every other status counts as a live disk that blocks its base's purge
_PURGE_NON_LIVE_STATUSES = disk_actions.NON_LIVE_STATUSES

_PURGE_TASK_TERMINAL_STATUSES = frozenset({"finished", "failed", "canceled"})

_get_status_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=10, ttl=30)
_get_category_data_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=50, ttl=30
)
_get_group_data_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=30)
_get_user_data_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=30)
_get_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=30)
_get_recycle_bin_entries_cutoff_time_surpassed_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=50, ttl=10)
)
_get_user_recycle_bin_ids_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=50, ttl=60
)
_get_count_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=60)
_get_item_count_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=60)
_get_user_amount_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=50, ttl=60)
_get_old_entries_config_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=60
)
_get_default_delete_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=60
)
_get_delete_action_cache: SynchronizedTTLCache = SynchronizedTTLCache(maxsize=1, ttl=60)
_get_user_recycle_bin_cutoff_time_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=10
)
_get_categories_recycle_bin_cutoff_time_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=1, ttl=10)
)
_get_category_recycle_bin_cuttoff_time_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=1, ttl=10)
)
_get_recycle_bin_cuttoff_time_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=10
)

# a purge starts from recycled, and resumes from queued or deleting after a restart
_PURGEABLE = [
    RecycleBinStatusEnum.recycled.value,
    RecycleBinStatusEnum.queued.value,
    RecycleBinStatusEnum.deleting.value,
]


# the startup reconcile re-drives an entry stranded in deleting longer than this,
# sparing one a live task pipeline may still be finishing
_STALE_DELETING_REENQUEUE_MIN_AGE_MINUTES = 60


# the engine is acting on the domain; binning the row loses that action
ENGINE_TRANSIENT_STATUSES = [
    "Creating",
    "CreatingDisk",
    "CreatingAndStarting",
    "CreatingTemplate",
    "CreatingDomain",
    "CreatingDomainFromDisk",
    "CreatingDiskFromScratch",
    "DiskNew",
    "Starting",
    "StartingPaused",
    "StartingDomainDisposable",
    "Updating",
]


def restored_domain(d):
    """The domain row a restore inserts, at rest: nothing left for the engine to resume."""
    return (
        d.without(
            "hardware",
            "xml_to_start",
            "hardware_from_xml",
            "force_update",
            "last_hyp_id",
        )
        .merge(
            r.branch(
                d.has_fields("parents") & r.type_of(d["parents"]).eq("ARRAY"),
                {"parents": d["parents"].filter(lambda p: p.ne(None))},
                {},
            )
        )
        .merge(
            r.branch(
                r.expr(["Stopped", "Failed"]).contains(d["status"].default("")),
                {},
                {"status": "Stopped"},
            )
        )
    )


def _exists_now(table, item_id):
    """Whether the row exists, read past the process cache."""
    return Caches.get_document(table, item_id, invalidate=True) is not None


class RecycleBinDeleteQueue(RethinkSharedConnection):
    _instance = None
    _lock = None
    _initialized = False

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not hasattr(self, "queue"):
            self.queue = None
            self.recycle_bin_ids = set()
            self.stop_event = None
            self._task = None

    async def initialize(self):
        """Call this once during application startup"""
        if RecycleBinDeleteQueue._lock is None:
            RecycleBinDeleteQueue._lock = asyncio.Lock()

        async with RecycleBinDeleteQueue._lock:
            if self._initialized:
                return

            self.queue = asyncio.Queue()
            self.recycle_bin_ids = set()
            self.stop_event = asyncio.Event()
            self._task = None
            self._initialized = True

            recycle_bins = await asyncio.to_thread(self._queued_entries)

            for recycle_bin in recycle_bins:
                await self.enqueue(
                    {
                        "recycle_bin_id": recycle_bin["id"],
                        "user_id": recycle_bin["agent_id"],
                    }
                )

            for recycle_bin in await asyncio.to_thread(self._stale_deleting_entries):
                await self.enqueue(
                    {
                        "recycle_bin_id": recycle_bin["id"],
                        "user_id": recycle_bin["agent_id"],
                    }
                )

    def _queued_entries(self):
        with self._rdb_context():
            return list(
                r.table("recycle_bin")
                .get_all(RecycleBinStatusEnum.queued.value, index="status")
                .pluck("id", "agent_id")
                .run(self._rdb_connection)
            )

    def _stale_deleting_entries(self):
        """Entries stranded in deleting by a prior restart, past the age gate so
        one a live task pipeline may still be finishing is left alone."""
        cutoff_ts = (
            datetime.now(timezone.utc)
            - timedelta(minutes=_STALE_DELETING_REENQUEUE_MIN_AGE_MINUTES)
        ).timestamp()
        with self._rdb_context():
            return list(
                r.table("recycle_bin")
                .get_all(RecycleBinStatusEnum.deleting.value, index="status")
                .filter(
                    lambda rb: rb["last_log"].default({})["time"].default(0) < cutoff_ts
                )
                .pluck("id", "agent_id")
                .run(self._rdb_connection)
            )

    async def start(self):
        """Start the background worker - call during startup"""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._background_worker())

    async def enqueue(self, item):
        """Queue the entry's purge; False when the entry can no longer be purged."""
        recycle_bin_id = item.get("recycle_bin_id")
        if recycle_bin_id not in self.recycle_bin_ids:
            # Both helpers are sync RethinkDB writes. Offload them so
            # callers awaiting ``enqueue`` from inside an asyncio
            # request handler don't block the event loop on every
            # bulk-delete iteration.
            if not await asyncio.to_thread(Helpers.claim_for_purge, recycle_bin_id):
                log.info(f"Recycle bin {recycle_bin_id} can no longer be purged")
                return False
            await asyncio.to_thread(
                Helpers.add_log,
                "queued",
                recycle_bin_id,
                "system",
                "isard-scheduler",
                "isard-scheduler",
                None,
                None,
                None,
            )
            await self.queue.put(item)
            self.recycle_bin_ids.add(recycle_bin_id)
            log.debug(f"Item with recycle_bin_id {recycle_bin_id} added to the queue.")
        else:
            log.debug(
                f"Item with recycle_bin_id {recycle_bin_id} is already in the queue."
            )
        return True

    def enqueue_sync(self, item):
        """
        Synchronous wrapper for enqueue. Use this from non-async contexts.
        This will schedule the enqueue operation on the event loop.
        """
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # If loop is running, schedule the coroutine
                asyncio.create_task(self.enqueue(item))
            else:
                # If no loop is running, run it synchronously
                loop.run_until_complete(self.enqueue(item))
        except RuntimeError:
            # No event loop in current thread, create a new one
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self.enqueue(item))
            loop.close()

    async def dequeue(self):
        try:
            item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            # ``discard`` (not ``remove``): a re-enqueue/reconcile race can leave
            # the id absent from the set; ``remove`` would raise KeyError and kill
            # the background worker, silently stalling every pending deletion.
            self.recycle_bin_ids.discard(item.get("recycle_bin_id"))
            return item
        except asyncio.TimeoutError:
            return None

    def _purge(self, recycle_bin_id, user_id):
        """Delete the entry's storage and return the dependant entries to purge after it."""
        rb = RecycleBin(id=recycle_bin_id)
        if rb.status == RecycleBinStatusEnum.deleted.value:
            # the cascade of another entry in the same pass already deleted it
            log.debug("Recycle bin %s is already deleted", recycle_bin_id)
            return []
        rb.delete_storage(user_id)
        dependants_rb_ids = []
        if rb.item_type in ["user", "group", "category"]:
            for user in rb.users:
                with self._rdb_context():
                    dependants_rb_ids += set(
                        r.table("recycle_bin")
                        .get_all(
                            [user["id"], RecycleBinStatusEnum.recycled.value],
                            index=f"owner_status",
                        )
                        .filter(lambda rb: rb["id"] != recycle_bin_id)
                        .pluck("id")["id"]
                        .run(self._rdb_connection)
                    )
            if rb.item_type == "group":
                for group in rb.groups:
                    with self._rdb_context():
                        dependants_rb_ids += set(
                            r.table("recycle_bin")
                            .get_all(
                                [group["id"], RecycleBinStatusEnum.recycled.value],
                                index=f"owner_group_status",
                            )
                            .filter(lambda rb: rb["id"] != recycle_bin_id)
                            .pluck("id")["id"]
                            .run(self._rdb_connection)
                        )
            elif rb.item_type == "category":
                for category in rb.categories:
                    with self._rdb_context():
                        dependants_rb_ids += set(
                            r.table("recycle_bin")
                            .get_all(
                                [
                                    category["id"],
                                    RecycleBinStatusEnum.recycled.value,
                                ],
                                index=f"owner_category_status",
                            )
                            .filter(lambda rb: rb["id"] != recycle_bin_id)
                            .pluck("id")["id"]
                            .run(self._rdb_connection)
                        )
        return dependants_rb_ids

    async def perform_operation(self, recycle_bin_id, user_id):
        log.debug(f"Performing operation with user_id {user_id}")
        try:
            dependants_rb_ids = await asyncio.to_thread(
                self._purge, recycle_bin_id, user_id
            )
            for d_rb_id in dependants_rb_ids:
                await self.enqueue({"recycle_bin_id": d_rb_id, "user_id": user_id})
        except Exception as e:
            reason = e.error.get("description") if isinstance(e, Error) else str(e)
            log.error(
                f"Error processing recycle bin {recycle_bin_id}: {reason}",
                exc_info=True,
            )
            # Give back only the purge's own claim, so it can be retried or manually handled
            try:
                await asyncio.to_thread(
                    Helpers.claim_status,
                    recycle_bin_id,
                    [
                        RecycleBinStatusEnum.queued.value,
                        RecycleBinStatusEnum.deleting.value,
                    ],
                    RecycleBinStatusEnum.recycled.value,
                )
            except Exception as status_error:
                log.error(
                    f"Failed to update status for recycle bin {recycle_bin_id}: {str(status_error)}"
                )

    async def process_next_item(self):
        item = await self.dequeue()
        if item:
            user_id = item.get("user_id")
            recycle_bin_id = item.get("recycle_bin_id")
            try:
                await self.perform_operation(recycle_bin_id, user_id)
            except Exception as e:
                log.error(
                    f"Uncaught error in process_next_item for recycle bin {recycle_bin_id}: {str(e)}",
                    exc_info=True,
                )
            finally:
                self.queue.task_done()

    async def _background_worker(self):
        """Background task that processes queue items"""
        while not self.stop_event.is_set():
            try:
                await self.process_next_item()
            except Exception as e:
                log.error(
                    f"Critical error in recycle bin background worker: {str(e)}",
                    exc_info=True,
                )
            await asyncio.sleep(0.1)  # Add a small sleep to prevent a tight loop

    async def stop(self):
        """Stop the background worker - call during shutdown"""
        self.stop_event.set()
        if self._task:
            await self._task


class Helpers(RethinkSharedConnection):
    ADMIN_ONLY_ITEM_TYPES = ("group", "category")

    @classmethod
    def admin_only_entry(cls, entry):
        return r.expr(list(cls.ADMIN_ONLY_ITEM_TYPES)).contains(entry["item_type"]) | (
            (entry["item_type"] == "user")
            & entry["users"].default([]).is_empty().not_()
        )

    @classmethod
    def owns_recycle_bin_id(cls, payload, recycle_bin_id):
        if payload.get("role_id", "") == "admin":
            return recycle_bin_id
        recycle_bin_user_id = Caches.get_document(
            "recycle_bin", recycle_bin_id, ["owner_id"]
        )
        if recycle_bin_user_id is None:
            raise Error(
                "not_found",
                f"Recycle bin {recycle_bin_id} not found",
                traceback.format_exc(),
            )
        if recycle_bin_user_id == payload["user_id"]:
            return recycle_bin_id

        if payload["role_id"] == "manager":
            recycle_bin_category_id = Caches.get_document(
                "recycle_bin", recycle_bin_id, ["owner_category_id"]
            )
            if recycle_bin_category_id is None:
                raise Error(
                    "not_found",
                    f"Recycle bin user {recycle_bin_user_id} not found",
                    traceback.format_exc(),
                )
            if recycle_bin_category_id == payload["category_id"]:
                return recycle_bin_id

        raise Error(
            "forbidden",
            "Not enough access rights for this user_id " + payload["user_id"],
            traceback.format_exc(),
        )

    @classmethod
    @cached(cache=_get_status_cache)
    def get_status(cls, category_id=None):

        query = r.table("recycle_bin")
        if category_id:
            query = query.get_all(category_id, index="owner_category")
        query = (
            query.group("status")
            .count()
            .ungroup()
            .map(lambda doc: {"status": doc["group"], "count": doc["reduction"]})
        )
        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def clear_get_status_cache(cls):
        _get_status_cache.clear()

    @classmethod
    @cached(cache=_get_category_data_cache)
    def get_category_data(cls, category_id):
        with cls._rdb_context():
            return (
                r.table("categories")
                .get(category_id)
                .pluck("id", "name")
                .default({"id": category_id, "name": "[Deleted]"})
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_category_data_cache(cls):
        _get_category_data_cache.clear()

    @classmethod
    @cached(cache=_get_group_data_cache)
    def get_group_data(cls, group_id):
        with cls._rdb_context():
            return (
                r.table("groups")
                .get(group_id)
                .pluck("id", "name")
                .default({"id": group_id, "name": "[Deleted]"})
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_group_data_cache(cls):
        _get_group_data_cache.clear()

    @classmethod
    @cached(cache=_get_user_data_cache)
    def get_user_data(cls, user_id):
        with cls._rdb_context():
            user = (
                r.table("users")
                .get(user_id)
                .pluck("id", "category", "group", "name", "role")
                .default(
                    {
                        "id": user_id,
                        "category": "[Deleted]",
                        "group": "[Deleted]",
                        "name": "[Deleted]",
                        "role": "[Deleted]",
                    }
                )
                .run(cls._rdb_connection)
            )
        category = cls.get_category_data(user["category"])
        group = cls.get_group_data(user["group"])
        return {
            "user_id": user["id"],
            "user_name": user["name"],
            "category_name": category["name"],
            "category_id": category["id"],
            "group_name": group["name"],
            "group_id": group["id"],
            "role": user["role"],
        }

    @classmethod
    def clear_get_user_data_cache(cls):
        _get_user_data_cache.clear()

    @classmethod
    @cached(cache=_get_cache)
    # TODO
    def get(cls, recycle_bin_id=None, all_data=None):
        """
        Get one recycle bin entry.

        :param recycle_bin_id: RecycleBin ID
        :param all_data: Get specific data about domains and storages
        :type all_data: bool
        :type recycle_bin_id: str
        :return: Recycle bin entry
        :rtype: dict
        """
        with cls._rdb_context():
            result = r.table("recycle_bin").get(recycle_bin_id).run(cls._rdb_connection)
        # apiv4 pre-checks with ``RethinkRecycleBin.exists``, but that is a
        # TOCTOU window and this package is framework-agnostic: the scheduler
        # and the change-handler reach here with no such guard.
        if result is None:
            raise Error("not_found", f"recycle_bin not found: {recycle_bin_id}")
        if result.get("categories"):
            result["categories"] = redact_categories(result["categories"])

        if all_data:
            from collections import defaultdict

            all_domains = result.get("desktops", []) + result.get("templates", [])

            # Batch-fetch all unique categories and groups in 2 queries
            category_ids = set()
            group_ids = set()
            for domain in all_domains:
                if isinstance(domain.get("category"), str):
                    category_ids.add(domain["category"])
                if isinstance(domain.get("group"), str):
                    group_ids.add(domain["group"])
            for user in result.get("users", []):
                if isinstance(user.get("category"), str):
                    category_ids.add(user["category"])
                if isinstance(user.get("group"), str):
                    group_ids.add(user["group"])

            deleted_cat = {"id": None, "name": "[Deleted]"}
            deleted_grp = {"id": None, "name": "[Deleted]"}
            with cls._rdb_context():
                categories = (
                    {
                        c["id"]: c
                        for c in r.table("categories")
                        .get_all(r.args(list(category_ids)))
                        .pluck("id", "name")
                        .run(cls._rdb_connection)
                    }
                    if category_ids
                    else {}
                )
                groups = (
                    {
                        g["id"]: g
                        for g in r.table("groups")
                        .get_all(r.args(list(group_ids)))
                        .pluck("id", "name")
                        .run(cls._rdb_connection)
                    }
                    if group_ids
                    else {}
                )

            # Build storage→domain mapping in O(D×disks) instead of O(S×D×disks)
            storage_to_domains = defaultdict(list)
            for domain in all_domains:
                # Drop the libvirt xml blob
                domain.pop("xml", None)
                cat_id = domain.get("category")
                grp_id = domain.get("group")
                domain["category"] = categories.get(cat_id, deleted_cat)
                domain["group"] = groups.get(grp_id, deleted_grp)
                for disk in (
                    domain.get("create_dict", {}).get("hardware", {}).get("disks", [])
                ):
                    if "storage_id" in disk:
                        storage_to_domains[disk["storage_id"]].append(domain)

            # Assign domains to storages in O(S)
            for storage in result.get("storages", []):
                matches = storage_to_domains.get(storage["id"], [])
                storage["domains"] = [m["name"] for m in matches]
                if matches:
                    storage["category"] = matches[0]["category"]
                    storage["user"] = matches[0].get("username")

            # Batch-fetch deployment users in 1 query
            result["deployments"] = [
                d for d in result.get("deployments", []) if d is not None
            ]
            dep_user_ids = list(
                set(
                    d["user"]
                    for d in result["deployments"]
                    if isinstance(d.get("user"), str)
                )
            )
            if dep_user_ids:
                with cls._rdb_context():
                    dep_users = {
                        u["id"]: u
                        for u in r.table("users")
                        .get_all(r.args(dep_user_ids))
                        .pluck("id", "username", "category", "group")
                        .run(cls._rdb_connection)
                    }
                # Fetch any deployment-user categories/groups not already loaded
                for u in dep_users.values():
                    if u.get("category") and u["category"] not in categories:
                        category_ids.add(u["category"])
                    if u.get("group") and u["group"] not in groups:
                        group_ids.add(u["group"])
                if category_ids - set(categories.keys()):
                    with cls._rdb_context():
                        extra_cats = {
                            c["id"]: c
                            for c in r.table("categories")
                            .get_all(
                                r.args(list(category_ids - set(categories.keys())))
                            )
                            .pluck("id", "name")
                            .run(cls._rdb_connection)
                        }
                    categories.update(extra_cats)
                if group_ids - set(groups.keys()):
                    with cls._rdb_context():
                        extra_grps = {
                            g["id"]: g
                            for g in r.table("groups")
                            .get_all(r.args(list(group_ids - set(groups.keys()))))
                            .pluck("id", "name")
                            .run(cls._rdb_connection)
                        }
                    groups.update(extra_grps)
            else:
                dep_users = {}

            for deployment in result["deployments"]:
                u = dep_users.get(deployment.get("user"), {})
                deployment["user"] = u.get("username", "[Deleted]")
                deployment["category"] = categories.get(u.get("category"), deleted_cat)
                deployment["group"] = groups.get(u.get("group"), deleted_grp)

            for user in result.get("users", []):
                cat_id = user.get("category")
                grp_id = user.get("group")
                user["category"] = categories.get(cat_id, deleted_cat).get(
                    "name", "[Deleted]"
                )
                user["group"] = groups.get(grp_id, deleted_grp).get("name", "[Deleted]")
        return result

    @classmethod
    def clear_get_cache(cls):
        _get_cache.clear()

    @classmethod
    @cached(cache=_get_recycle_bin_entries_cutoff_time_surpassed_cache)
    def get_recycle_bin_entries_cutoff_time_surpassed(cls):
        """
        Retrieve all recycle bin entries that have surpassed the cutoff time. It will consider the global
        cutoff time or the category cutoff time.

        :return: Recycle bin entries that have surpassed the cutoff time
        :rtype: list
        """
        recycle_bin_entries = []
        recycle_bin_cuttoff_time = cls.get_recycle_bin_cuttoff_time()
        recycle_bin_categories_cuttoff_time = (
            cls.get_categories_recycle_bin_cutoff_time()
        )

        if not recycle_bin_categories_cuttoff_time:
            # Single query using status_accessed compound index
            cutoff_ts = (
                datetime.now(timezone.utc) - timedelta(hours=recycle_bin_cuttoff_time)
            ).timestamp()
            with cls._rdb_context():
                recycle_bin_entries = list(
                    r.table("recycle_bin")
                    .between(
                        [RecycleBinStatusEnum.recycled.value, r.minval],
                        [RecycleBinStatusEnum.recycled.value, cutoff_ts],
                        index="status_accessed",
                    )
                    .pluck("id")["id"]
                    .run(cls._rdb_connection)
                )
        else:
            # Batch query: union per-category range scans instead of N+1 loop
            with cls._rdb_context():
                queries = []
                for category in recycle_bin_categories_cuttoff_time:
                    cutoff_ts = (
                        datetime.now(timezone.utc)
                        - timedelta(hours=category["recycle_bin_cutoff_time"])
                    ).timestamp()
                    queries.append(
                        r.table("recycle_bin")
                        .between(
                            [
                                category["id"],
                                RecycleBinStatusEnum.recycled.value,
                                r.minval,
                            ],
                            [
                                category["id"],
                                RecycleBinStatusEnum.recycled.value,
                                cutoff_ts,
                            ],
                            index="owner_category_status_accessed",
                        )
                        .pluck("id")["id"]
                    )
                if queries:
                    combined = queries[0]
                    for q in queries[1:]:
                        combined = combined.union(q)
                    recycle_bin_entries = list(combined.run(cls._rdb_connection))

            categories_to_exclude_ids = [
                category["id"] for category in recycle_bin_categories_cuttoff_time
            ]

            with cls._rdb_context():
                recycle_bin_entries += list(
                    r.table("recycle_bin")
                    .get_all(RecycleBinStatusEnum.recycled.value, index="status")
                    .filter(
                        lambda rb: (
                            r.expr(categories_to_exclude_ids)
                            .contains(rb["owner_category_id"])
                            .not_()
                        )
                    )
                    .filter(
                        r.row["accessed"]
                        < (
                            datetime.now(timezone.utc)
                            - timedelta(hours=recycle_bin_cuttoff_time)
                        ).timestamp()
                    )
                    .pluck("id")["id"]
                    .run(cls._rdb_connection)
                )

        return set(recycle_bin_entries)

    @classmethod
    def clear_get_recycle_bin_entries_cutoff_time_surpassed_cache(cls):
        _get_recycle_bin_entries_cutoff_time_surpassed_cache.clear()

    @classmethod
    def get_stuck_delete_entries(cls, older_than_minutes=0):
        """
        Recycle bin entries stranded mid-delete: status ``deleting`` or
        ``queued``.

        These become orphaned when ``isard-api`` restarts while the in-memory
        ``RecycleBinDeleteQueue`` is still draining: ``initialize()`` re-enqueues
        only ``queued`` entries on startup, so an entry already advanced to
        ``deleting`` whose remaining work was lost is never retried. This backs
        the admin manual-recovery endpoint (inspect, then re-enqueue).

        :param older_than_minutes: only return entries whose last activity
            (``last_log.time`` epoch seconds) is older than this many minutes;
            ``0`` (default) returns every stuck entry. A threshold lets an admin
            skip entries that may still be actively draining.
        :return: list of {id, status, owner_id, item_type, storages_count,
            last_log}
        :rtype: list[dict]
        """
        cutoff_ts = (
            (
                datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)
            ).timestamp()
            if older_than_minutes
            else None
        )
        with cls._rdb_context():
            query = r.table("recycle_bin").get_all(
                RecycleBinStatusEnum.deleting.value,
                RecycleBinStatusEnum.queued.value,
                index="status",
            )
            if cutoff_ts is not None:
                query = query.filter(
                    lambda rb: rb["last_log"].default({})["time"].default(0) < cutoff_ts
                )
            return list(
                query.merge(
                    lambda rb: {"storages_count": rb["storages"].default([]).count()}
                )
                .pluck(
                    "id",
                    "status",
                    "owner_id",
                    "item_type",
                    "storages_count",
                    "last_log",
                )
                .run(cls._rdb_connection)
            )

    @classmethod
    def claim_status(cls, rb_id, expected, status):
        """Flip the entry only while it still reads ``expected`` (one status or several).

        Returns False when another writer moved it first, so the caller can
        stop before doing work the entry is no longer entitled to.
        """
        allowed = [expected] if isinstance(expected, str) else list(expected)
        with cls._rdb_context():
            result = (
                r.table("recycle_bin")
                .get(rb_id)
                .update(
                    lambda doc: r.branch(
                        r.expr(allowed).contains(doc["status"]),
                        {"status": status},
                        {},
                    ),
                    return_changes=True,
                )
                .run(cls._rdb_connection)
            )
        if not result.get("replaced"):
            return False
        cls._clear_status_caches()
        return True

    @staticmethod
    def purge_claim():
        """The update that takes an entry for its purge: never a restored or deleted one."""
        return lambda doc: r.branch(
            r.expr(_PURGEABLE).contains(doc["status"]),
            {"status": RecycleBinStatusEnum.queued.value},
            {},
        )

    @classmethod
    def claim_for_purge(cls, rb_id):
        """Take the entry for its purge; True when it is queued for it afterwards."""
        with cls._rdb_context():
            result = (
                r.table("recycle_bin")
                .get(rb_id)
                .update(cls.purge_claim(), return_changes="always")
                .run(cls._rdb_connection)
            )
        new = next(
            (c["new_val"] for c in result.get("changes") or [] if c.get("new_val")),
            None,
        )
        if result.get("replaced"):
            cls._clear_status_caches()
        return bool(new) and new.get("status") == RecycleBinStatusEnum.queued.value

    @classmethod
    def _clear_status_caches(cls):
        cls.clear_get_item_count_cache()
        cls.clear_get_count_cache()
        cls.clear_get_user_amount_cache()
        cls.clear_get_user_recycle_bin_ids_cache()

    @classmethod
    def update_status(cls, rb_id, owner_id, status):
        with cls._rdb_context():
            r.table("recycle_bin").get(rb_id).update({"status": status}).run(
                cls._rdb_connection
            )
        # The list endpoint (``get_item_count``) caches its results for
        # 60 s scoped to ``status="recycled"``. Without this invalidation
        # a status flip to ``restored`` / ``deleting`` / ``deleted``
        # leaves the now-irrelevant row in the cache, so the next
        # ``GET /items/recycle-bin`` re-renders the entry the user just
        # restored or deleted.
        cls.clear_get_item_count_cache()
        cls.clear_get_count_cache()
        cls.clear_get_user_amount_cache()
        cls.clear_get_user_recycle_bin_ids_cache()

    @classmethod
    def free_vgpu_pool(cls, recycle_bin_id):
        """Release the vGPU pool places of the desktops an entry has deleted for good.

        Takes the id, not the entry: the recycle_bin changefeed is plucked down to
        ``id``/``owner_id``/``status``, so the caller has no ``desktops`` to hand over.
        Called on the status flip to ``deleted``, the only point every delete path
        passes through — an entry whose desktops had no storage yet never reaches
        ``update_task_status``. Never on binning — a binned desktop can
        still be restored, and binning does not stop it, so freeing earlier could hand
        a live domain's mdev to another desktop.
        """
        try:
            with cls._rdb_context():
                entry = (
                    r.table("recycle_bin")
                    .get(recycle_bin_id)
                    .pluck("desktops")
                    .default(None)
                    .run(cls._rdb_connection)
                )
        except Exception as e:
            log.error(
                "RecycleBin %s: reading the entry to free its pool failed: %s",
                recycle_bin_id,
                e,
            )
            return
        dom_ids = [
            d.get("id") for d in ((entry or {}).get("desktops") or []) if d.get("id")
        ]
        if not dom_ids:
            return
        try:
            with cls._rdb_context():
                cards = list(
                    r.table("vgpus").pluck("id", "mdevs").run(cls._rdb_connection)
                )
            for card in cards:
                frees = {}
                for dom_id in dom_ids:
                    for profile, uuids in vgpu_pool_frees_for_domain(
                        card.get("mdevs"), dom_id
                    ).items():
                        frees.setdefault(profile, {}).update(uuids)
                if frees:
                    with cls._rdb_context():
                        r.table("vgpus").get(card["id"]).update({"mdevs": frees}).run(
                            cls._rdb_connection
                        )
                    log.info(
                        "RecycleBin %s: freed vgpu pool entries on %s: %s",
                        recycle_bin_id,
                        card["id"],
                        [u for us in frees.values() for u in us],
                    )
        except Exception as e:
            log.error(
                "RecycleBin %s: freeing the vgpu pool failed: %s", recycle_bin_id, e
            )

    @classmethod
    def _release_unfinished_purge(cls, recycle_bin_id, entry):
        """Hand a purge that ended with a failed or canceled task back to recycled."""
        with cls._rdb_context():
            result = (
                r.table("recycle_bin")
                .get(recycle_bin_id)
                .update(
                    lambda doc: r.branch(
                        doc["status"] == RecycleBinStatusEnum.deleting.value,
                        {"status": RecycleBinStatusEnum.recycled.value},
                        {},
                    ),
                    return_changes=True,
                )
                .run(cls._rdb_connection)
            )
        if not result.get("changes"):
            return
        cls.clear_get_item_count_cache()
        cls.clear_get_count_cache()
        cls.clear_get_user_amount_cache()
        cls.clear_get_user_recycle_bin_ids_cache()
        tasks = entry.get("tasks") or []
        if any(t.get("blocked") for t in tasks):
            action = "delete_blocked_dependents"
        elif any(t.get("purge_context_gone") for t in tasks):
            action = "delete_purge_context_expired"
        else:
            action = "delete_failed"
        log.warning(
            "RecycleBin %s update_task_status: %s of %s purge task(s) did not finish (%s), back to recycled",
            recycle_bin_id,
            sum(t["status"] != "finished" for t in tasks),
            len(tasks),
            action,
        )
        Helpers.add_log(
            action,
            recycle_bin_id,
            entry["agent_type"],
            entry["agent_id"],
            entry["agent_name"],
            entry["agent_category_id"],
            entry["agent_category_name"],
            entry["agent_role"],
        )

    @classmethod
    def update_task_status(cls, task):

        # First, atomically update the task status and get the updated document
        start = absolute_start = time.time()
        outcome = {"status": task["status"]}
        for flag in ("blocked", "purge_context_gone"):
            if task.get(flag):
                outcome[flag] = True
        with cls._rdb_context():
            update_result = (
                r.table("recycle_bin")
                .get(task["recycle_bin_id"])
                .update(
                    {
                        "tasks": r.row["tasks"].map(
                            lambda rb_task: r.branch(
                                rb_task["id"] == task["id"],
                                rb_task.merge(outcome),
                                rb_task,
                            )
                        )
                    },
                    return_changes=True,
                )
                .run(cls._rdb_connection)
            )
        log.debug(
            "RecycleBin %s update_task_status: Updated task status in %s seconds",
            task["recycle_bin_id"],
            time.time() - start,
        )

        # If no document was updated, return early
        if not update_result.get("changes"):
            log.warning(
                "RecycleBin %s update_task_status: No document found or updated",
                task["recycle_bin_id"],
            )
            return

        # Get the updated document to check if all tasks are finished
        updated_rb = update_result["changes"][0]["new_val"]

        # Check if all the recycle bin tasks are finished then update the recycle bin status to deleted
        start = time.time()
        finished_tasks = list(
            filter(lambda t: t["status"] == "finished", updated_rb["tasks"])
        )

        log.debug(
            "RecycleBin %s update_task_status: Filtered finished tasks in %s seconds",
            task["recycle_bin_id"],
            time.time() - start,
        )

        # Done means every task this entry STARTED has finished, which is not one
        # per storage: the delete loop skips rows already gone or already deleted.
        tasks = updated_rb.get("tasks") or []
        if len(finished_tasks) < len(tasks) and all(
            t["status"] in _PURGE_TASK_TERMINAL_STATUSES for t in tasks
        ):
            cls._release_unfinished_purge(task["recycle_bin_id"], updated_rb)
        if len(finished_tasks) == len(tasks) and updated_rb.get("status") != "deleted":
            start = time.time()
            with cls._rdb_context():
                # Atomically update status to deleted, but only if it's not already deleted
                # This prevents race conditions where multiple tasks try to set status to deleted
                final_update_result = (
                    r.table("recycle_bin")
                    .get(task["recycle_bin_id"])
                    .update(
                        lambda doc: r.branch(
                            doc["status"] == "deleting",
                            {"status": "deleted"},
                            {},  # No update if already deleted
                        ),
                        return_changes=True,
                    )
                    .run(cls._rdb_connection)
                )

            log.debug(
                "RecycleBin %s update_task_status: Updated recycle bin status to deleted in %s seconds",
                task["recycle_bin_id"],
                time.time() - start,
            )

            # Only add log if we actually changed the status; the socket
            # emit is handled by the change-handler watching the recycle_bin
            # table for the status flip to "deleted".
            if final_update_result.get("changes"):
                start = time.time()
                Helpers.add_log(
                    "deleted",
                    task["recycle_bin_id"],
                    updated_rb["agent_type"],
                    updated_rb["agent_id"],
                    updated_rb["agent_name"],
                    updated_rb["agent_category_id"],
                    updated_rb["agent_category_name"],
                    updated_rb["agent_role"],
                )
                log.debug(
                    "RecycleBin %s update_task_status: Added log entry in %s seconds",
                    task["recycle_bin_id"],
                    time.time() - start,
                )

        log.debug(
            "RecycleBin %s update_task_status: Finished in %s seconds",
            task["recycle_bin_id"],
            time.time() - absolute_start,
        )

    @classmethod
    @cached(cache=_get_user_recycle_bin_ids_cache)
    def get_user_recycle_bin_ids(cls, user_id, status, exclude_admin_only=False):
        """
        Get all the users recycle_bins ids

        :param user_id: User ID
        :type user_id: str
        :param exclude_admin_only: Skip the entries only the webapp admin shows
        :type exclude_admin_only: bool
        :return: IDs of the user recycle bins
        :rtype: array
        """
        query = (
            r.table("recycle_bin")
            .get_all([user_id, status], index="owner_status")
            .filter({"agent_id": user_id})
        )
        if exclude_admin_only:
            query = query.filter(lambda entry: cls.admin_only_entry(entry).not_())
        with cls._rdb_context():
            return list(query["id"].run(cls._rdb_connection))

    @classmethod
    def clear_get_user_recycle_bin_ids_cache(cls):
        _get_user_recycle_bin_ids_cache.clear()

    @classmethod
    @cached(cache=_get_count_cache)
    def get_count(cls, recycle_bin_id):
        with cls._rdb_context():
            return (
                r.table("recycle_bin")
                .get(recycle_bin_id)
                .merge(
                    {
                        "desktops": r.row["desktops_count"].default(
                            r.row["desktops"].count()
                        ),
                        "templates": r.row["templates_count"].default(
                            r.row["templates"].count()
                        ),
                        "storages": r.row["storages_count"].default(
                            r.row["storages"].count()
                        ),
                        "deployments": r.row["deployments_count"].default(
                            r.row["deployments"].count()
                        ),
                        "categories": r.row["categories_count"].default(
                            r.row["categories"].count()
                        ),
                        "groups": r.row["groups_count"].default(
                            r.row["groups"].count()
                        ),
                        "users": r.row["users_count"].default(r.row["users"].count()),
                        "desktop_names": cls._desktop_names_expr(),
                        "last": r.row["last_log"].default(r.row["logs"][-1]),
                    }
                )
                .without("logs", "tasks")
                .run(cls._rdb_connection)
            )

    @staticmethod
    def _desktop_names_expr():
        """Desktop names of a bulk entry, empty for every other entry type.

        Bulk entries have no ``item_name``, so the list, the detail and the
        websocket payloads (``get_count``) all carry the names the UI uses to
        tell one bulk entry from another (at most one delete batch each).
        """
        return r.branch(
            r.row["item_type"].eq("bulk"),
            r.row["desktops"]
            .default([])
            .map(lambda desktop: desktop["name"].default(desktop["id"])),
            [],
        )

    @classmethod
    def clear_get_count_cache(cls):
        _get_count_cache.clear()

    @classmethod
    def clear_get_count_for(cls, recycle_bin_id):
        # Per-key invalidation. cachetools' ``@cached`` builds the key
        # via ``hashkey(*args, **kwargs)`` from the *bound* call site —
        # for a classmethod that means ``hashkey(cls, recycle_bin_id)``.
        # Mirror that here so a single rcb update doesn't blow the
        # cache for every other rcb (the change-handler pre-fix path
        # called ``cache_clear()`` on every per-row event, leaving the
        # 60s TTL effectively useless under any concurrency).
        _get_count_cache.pop(hashkey(cls, recycle_bin_id), None)

    @classmethod
    @cached(cache=_get_item_count_cache)
    def get_item_count(cls, user_id=None, category_id=None, status=None):
        query = r.table("recycle_bin")
        if user_id:
            query = query.get_all(
                [user_id, RecycleBinStatusEnum.recycled.value], index="owner_status"
            ).filter(lambda entry: cls.admin_only_entry(entry).not_())
        elif category_id:
            if status:
                query = query.get_all(
                    [category_id, status], index="owner_category_status"
                )
            else:
                query = query.get_all(
                    [category_id, RecycleBinStatusEnum.recycled.value],
                    index="owner_category_status",
                )
        elif status:
            query = query.get_all(status, index="status")
        else:
            query = query.get_all(
                r.args(
                    [
                        RecycleBinStatusEnum.recycled.value,
                        RecycleBinStatusEnum.deleting.value,
                    ]
                ),
                index="status",
            )
        count_query = {
            "desktops": r.row["desktops_count"].default(r.row["desktops"].count()),
            "templates": r.row["templates_count"].default(r.row["templates"].count()),
            "storages": r.row["storages_count"].default(r.row["storages"].count()),
            "deployments": r.row["deployments_count"].default(
                r.row["deployments"].count()
            ),
            "categories": r.row["categories_count"].default(
                r.row["categories"].count()
            ),
            "groups": r.row["groups_count"].default(r.row["groups"].count()),
            "users": r.row["users_count"].default(r.row["users"].count()),
            "desktop_names": cls._desktop_names_expr(),
            "last": r.row["last_log"].default(r.row["logs"][-1]),
        }
        query = query.merge(count_query).without("logs", "tasks")
        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def clear_get_item_count_cache(cls):
        _get_item_count_cache.clear()

    @classmethod
    @cached(cache=_get_user_amount_cache)
    def get_user_amount(cls, user_id):
        with cls._rdb_context():
            return (
                r.table("recycle_bin")
                .get_all(
                    [user_id, RecycleBinStatusEnum.recycled.value], index="owner_status"
                )
                .filter(lambda entry: cls.admin_only_entry(entry).not_())
                .count()
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_user_amount_cache(cls):
        _get_user_amount_cache.clear()

    @classmethod
    def clear_get_user_amount_for(cls, user_id):
        # Per-key invalidation; see ``clear_get_count_for``.
        _get_user_amount_cache.pop(hashkey(cls, user_id), None)

    @classmethod
    @cached(cache=_get_old_entries_config_cache)
    def get_old_entries_config(cls):
        with cls._rdb_context():
            return (
                r.table("config")[0]["recycle_bin"]["old_entries"]
                .default({"max_time": None, "action": None})
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_old_entries_config_cache(cls):
        _get_old_entries_config_cache.clear()

    @classmethod
    def old_entries_purge_enabled(cls):
        """Whether the action asks for a purge and a usable window is set."""
        return (
            cls.get_old_entries_config().get("action") == "delete"
            and cls.get_old_entries_cutoff() is not None
        )

    @classmethod
    def get_old_entries_cutoff(cls):
        """Return the timestamp before which an entry counts as old."""
        # action and max_time are written by separate setters; either may be absent
        max_time = cls.get_old_entries_config().get("max_time")
        if max_time is None:
            return None
        try:
            hours = int(max_time)
        except TypeError, ValueError:
            log.warning("Recycle bin max_time %r is not a number; ignoring", max_time)
            return None
        if hours < 0:
            log.warning(
                "Recycle bin max_time %r is negative; keeping every entry", hours
            )
            return None
        try:
            return (datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp()
        except OverflowError:
            log.warning(
                "Recycle bin max_time %r is out of range; keeping every entry", hours
            )
            return None

    @classmethod
    def check_older_than_old_entry_max_time(cls, last):
        cutoff = cls.get_old_entries_cutoff()
        if cutoff is None:
            return False
        return last < cutoff

    @classmethod
    def get_old_deleted_entry_ids(cls):
        # Apiv3 parity: ``main:api/src/api/libv2/recycle_bin.py:779``.
        # Single indexed range scan returning only IDs, instead of
        # the apiv4 path that materialised every deleted-entry row
        # (with the full count merge) and Python-filtered them. Reads
        # ``max_time`` from ``get_old_entries_config()`` and yields
        # ids whose ``accessed`` timestamp is older than the cutoff.
        cutoff = cls.get_old_entries_cutoff()
        if cutoff is None:
            return []
        with cls._rdb_context():
            return list(
                r.table("recycle_bin")
                .between(
                    ["deleted", r.minval],
                    ["deleted", cutoff],
                    index="status_accessed",
                )
                .pluck("id")["id"]
                .run(cls._rdb_connection)
            )

    @classmethod
    @cached(cache=_get_default_delete_cache)
    def get_default_delete(cls):
        with cls._rdb_context():
            return (
                r.table("config")[0]["recycle_bin"]["default_delete"]
                .default(False)
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_default_delete_cache(cls):
        _get_default_delete_cache.clear()

    @classmethod
    @cached(cache=_get_delete_action_cache)
    def get_delete_action(cls):
        with cls._rdb_context():
            return (
                r.table("config")[0]["recycle_bin"]["delete_action"]
                .default("delete")
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_delete_action_cache(cls):
        _get_delete_action_cache.clear()

    @classmethod
    @cached(cache=_get_user_recycle_bin_cutoff_time_cache)
    def get_user_recycle_bin_cutoff_time(cls, user_id):
        """
        Retrieve the user recycle bin cutoff time.

        :param user_id: User ID
        :type user_id: str
        :return: User recycle bin cutoff time (in hours)
        :rtype: int
        """
        if user_id in ["isard-scheduler", "system"] or user_id.startswith("external_"):
            return cls.get_system_recycle_bin_cutoff_time()
        with cls._rdb_context():
            # default(None) when the user row is gone — callers pass an owner
            # that may be a deleted user, and plucking off a null row is a
            # server-side ReqlNonExistenceError. Not a 404: the question is how
            # long to keep the entry, so the answer is the system-wide window.
            user_category = (
                r.table("users")
                .get(user_id)
                .pluck("category")["category"]
                .default(None)
                .run(cls._rdb_connection)
            )
            if user_category is None:
                return cls.get_system_recycle_bin_cutoff_time()
            # default(None) when the legacy category row lacks the field, so the fallback below fires
            cutoff_time = (
                r.table("categories")
                .get(user_category)
                .pluck("recycle_bin_cutoff_time")["recycle_bin_cutoff_time"]
                .default(None)
                .run(cls._rdb_connection)
            )
        return (
            cutoff_time
            if cutoff_time is not None
            else cls.get_system_recycle_bin_cutoff_time()
        )

    @classmethod
    def clear_get_user_recycle_bin_cutoff_time_cache(cls):
        _get_user_recycle_bin_cutoff_time_cache.clear()

    @classmethod
    @cached(cache=_get_categories_recycle_bin_cutoff_time_cache)
    def get_categories_recycle_bin_cutoff_time(cls):
        """
        Retrieve all the categories cutoff time.

        :return: Categories ids with its cutoff time (in hours)
        :rtype: list
        """
        with cls._rdb_context():
            return list(
                r.table("categories")
                .pluck("id", "recycle_bin_cutoff_time")
                .filter(lambda category: category["recycle_bin_cutoff_time"].ne(None))
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_categories_recycle_bin_cutoff_time_cache(cls):
        _get_categories_recycle_bin_cutoff_time_cache.clear()

    @classmethod
    @cached(cache=_get_category_recycle_bin_cuttoff_time_cache)
    def get_category_recycle_bin_cuttoff_time(cls, category_id):
        """
        Get the recycle bin cutoff time applied to a category.

        :param category_id: Category ID
        :type category_id: str
        :return: Recycle bin cutoff time (in hours)
        :rtype: int
        """
        with cls._rdb_context():
            category = (
                r.table("categories")
                .get(category_id)
                .default(None)
                .run(cls._rdb_connection)
            )
        recycle_bin_cutoff_time = (category or {}).get("recycle_bin_cutoff_time")
        return (
            recycle_bin_cutoff_time
            if recycle_bin_cutoff_time is not None
            else cls.get_system_recycle_bin_cutoff_time()
        )

    @classmethod
    def clear_get_category_recycle_bin_cuttoff_time_cache(cls):
        _get_category_recycle_bin_cuttoff_time_cache.clear()

    @classmethod
    @cached(cache=_get_recycle_bin_cuttoff_time_cache)
    def get_recycle_bin_cuttoff_time(cls, category_id=None):
        """
        Get the recycle bin cutoff time for a category or the global cutoff time.

        :param category_id: Category ID
        :type category_id: str
        :return: Recycle bin cutoff time (in hours)
        :rtype: int
        """
        if category_id:
            with cls._rdb_context():
                category = (
                    r.table("categories")
                    .get(category_id)
                    .default(None)
                    .run(cls._rdb_connection)
                )
            recycle_bin_cutoff_time = (category or {}).get("recycle_bin_cutoff_time")
            return {
                "category": (
                    recycle_bin_cutoff_time
                    if recycle_bin_cutoff_time is not None
                    else cls.get_system_recycle_bin_cutoff_time()
                ),
                "system": cls.get_system_recycle_bin_cutoff_time(),
            }
        return cls.get_system_recycle_bin_cutoff_time()

    @classmethod
    def clear_get_recycle_bin_cuttoff_time_cache(cls):
        _get_recycle_bin_cuttoff_time_cache.clear()

    @classmethod
    def get_system_recycle_bin_cutoff_time(cls):
        """
        Get the global recycle bin cutoff time

        :return: Recycle bin cutoff time (in hours)
        :rtype: int
        """
        config = Caches.get_config()
        return config["recycle_bin"]["recycle_bin_cutoff_time"]

    @classmethod
    def set_system_recycle_bin_cutoff_time(cls, cutoff_time, category_id=None):
        """

        Set the global recycle bin cutoff time or the category recycle bin cutoff time.

        :param cutoff_time: Recycle bin cutoff time (in hours)
        :type cutoff_time: int
        :param category_id: Category ID
        :type category_id: str

        """
        if category_id:
            # A category window can never exceed the global one. Setting the
            # global value clamps categories above it down (see else-branch),
            # but setting a category directly had no such guard and the request
            # schema carries no bound, so a category could be pushed above the
            # global. The webapp caps this on the client; enforce it here too.
            system_cutoff = cls.get_system_recycle_bin_cutoff_time()
            if system_cutoff is not None and cutoff_time > system_cutoff:
                raise Error(
                    "bad_request",
                    f"Category recycle bin cutoff time ({cutoff_time}h) cannot exceed "
                    f"the global cutoff time ({system_cutoff}h).",
                    description_code="recycle_bin_cutoff_exceeds_global",
                )
            with cls._rdb_context():
                r.table("categories").get(category_id).update(
                    {"recycle_bin_cutoff_time": cutoff_time}
                ).run(cls._rdb_connection)
        else:
            # Check if any category has a cutoff_time bigger than the one that is being set. If so, set to the system cutoff_time
            categories_cutoff_time = cls.get_categories_recycle_bin_cutoff_time()
            if categories_cutoff_time:
                for category in categories_cutoff_time:
                    if category["recycle_bin_cutoff_time"] > cutoff_time:
                        with cls._rdb_context():
                            r.table("categories").get(category["id"]).update(
                                {"recycle_bin_cutoff_time": cutoff_time}
                            ).run(cls._rdb_connection)
            with cls._rdb_context():
                r.table("config").get(1).update(
                    {"recycle_bin": {"recycle_bin_cutoff_time": cutoff_time}}
                ).run(cls._rdb_connection)
            Caches.clear_config_cache()

    @classmethod
    def add_log(
        cls,
        status,
        id,
        agent_type,
        agent_id,
        agent_name,
        agent_category_id,
        agent_category_name,
        agent_role,
    ):
        """
        Add a log entry for a status change with agent

        :param status: new status
        :type status: str
        """
        logs = {
            "time": int(time.time()),
            "action": status,
            "agent_type": agent_type,
            "agent_id": agent_id,
            "agent_name": agent_name,
            "agent_category_id": agent_category_id,
            "agent_category_name": agent_category_name,
            "agent_role": agent_role,
        }
        with cls._rdb_context():
            r.table("recycle_bin").get(id).update(
                {"logs": r.row["logs"].append(logs)}
            ).run(cls._rdb_connection)

    @classmethod
    def get_template_dependant_recycle_bin_entries(cls, templates, index):
        with cls._rdb_context():
            return list(
                r.table("recycle_bin")
                .get_all(r.args(templates), index=index)
                .filter(lambda rb: rb["status"] == RecycleBinStatusEnum.recycled.value)
                .pluck({"id", "agent_id"})
                .distinct()
                .run(cls._rdb_connection)
            )

    @classmethod
    def delete_items_from_migration_exceptions(cls, item_id, kind):
        with cls._rdb_context():
            # Delete exemption for this item
            r.table("users_migrations_exceptions").get_all(
                item_id, index="item_id"
            ).delete().run(cls._rdb_connection)
        if kind == "group":
            # Delete exemptions of users in groups
            with cls._rdb_context():
                user_ids = list(
                    r.table("users")
                    .get_all(item_id, index="group")
                    .pluck("id")["id"]
                    .run(cls._rdb_connection)
                )
                r.table("users_migrations_exceptions").get_all(
                    r.args(user_ids), index="item_id"
                ).delete().run(cls._rdb_connection)
        if kind == "category":
            # Delete exemptions of users in categories
            with cls._rdb_context():
                user_ids = list(
                    r.table("users")
                    .get_all(item_id, index="category")
                    .pluck("id")["id"]
                    .run(cls._rdb_connection)
                )
                r.table("users_migrations_exceptions").get_all(
                    r.args(user_ids), index="item_id"
                ).delete().run(cls._rdb_connection)
            # Delete exemptions of groups in categories
            with cls._rdb_context():
                group_ids = list(
                    r.table("groups")
                    .get_all(item_id, index="parent_category")
                    .pluck("id")["id"]
                    .run(cls._rdb_connection)
                )
                r.table("users_migrations_exceptions").get_all(
                    r.args(group_ids), index="item_id"
                ).delete().run(cls._rdb_connection)


def uncovered_storage_children(covered_storage_ids, children):
    """Children in the STORAGE graph that a recycle-bin entry would not take with it.

    The recycle bin decides what a deletion drags along by walking the DOMAIN
    graph -- a template's derived templates and desktops. What it then destroys
    are storage files. The two graphs are written independently, so a disk can
    have a child in the storage graph with no domain of its own: an admin can
    create one from the disks page, which posts to the storage-create route with
    a parent and no domain. That child is invisible to a domain walk, and the
    purge unlinks the file it reads through.

    Returns the ids of the children that are not covered, so the caller can
    refuse instead of silently breaking them. Rows already recycled or deleted
    are not children for this purpose -- they are going away too.

    :param covered_storage_ids: storage ids the entry will recycle
    :type covered_storage_ids: iterable of str
    :param children: rows describing the direct children of those storages, each
        with an ``id`` and a ``status``
    :type children: iterable of dict
    :return: ids of the uncovered children, sorted, without duplicates
    :rtype: list
    """
    covered = set(covered_storage_ids or ())
    # Block on a child that is LIVE, not on everything that is not obviously
    # gone. The difference is not academic: an install accumulates disks in
    # states outside StorageStatusEnum -- ``Failed`` is written by the engine
    # and is not in the enum at all -- and a real install measured while
    # verifying this had 32 of them against 31 ready. Excluding only the
    # obviously-gone states made every one of those 32 block a legitimate
    # template deletion.
    live = {
        StorageStatusEnum.ready.value,
        StorageStatusEnum.maintenance.value,
    }
    return sorted(
        {
            child["id"]
            for child in children or ()
            if child.get("id") not in covered and child.get("status") in live
        }
    )


def _entry_storage_children(storage_ids):
    """Storage-graph children of ``storage_ids`` as ``{"id", "status"}`` rows
    (``include_deleted`` keeps a move-deleted copy that still backs a child)."""
    children = Storage.get_children(list(storage_ids), include_deleted=True)
    return [{"id": child.id, "status": child.status} for child in children]


def blocked_storage_entries(entries_storages, covered_storage_ids, entries_children):
    """Entries of a purge that must stay recycled, mapped to what keeps them."""
    covered = set(covered_storage_ids or ())
    kept = set()
    blocked = {}
    while True:
        newly = {}
        for entry_id in entries_storages:
            if entry_id in blocked:
                continue
            children = list(entries_children.get(entry_id) or ())
            uncovered = set(uncovered_storage_children(covered, children))
            # A kept disk reads through its parent whatever its status.
            uncovered.update(child["id"] for child in children if child["id"] in kept)
            if uncovered:
                newly[entry_id] = sorted(uncovered)
        if not newly:
            return blocked
        blocked.update(newly)
        for entry_id in newly:
            covered.difference_update(entries_storages[entry_id])
            kept.update(entries_storages[entry_id])


class RecycleBin(RethinkSharedConnection):
    id = None
    status = None
    is_new = True
    item_type = None
    item_name = None
    agent_type = None
    agent_id = None
    agent_name = None
    agent_category_id = None
    agent_category_name = None
    agent_group_id = None
    agent_group_name = None
    agent_role = None
    owner_id = None
    owner_name = None
    owner_category_id = None
    owner_category_name = None
    owner_group_id = None
    owner_group_name = None
    owner_role = None
    desktops = []
    targets = []
    templates = []
    deployments = []
    storages = []
    users = []
    groups = []
    categories = []
    size = 0

    def __init__(self, id=None, item_type=None, user_id=None):
        # Call it only with 'id' to operate in an existing recycle_bin entry
        # To create a new one call it
        if not id and not item_type:
            raise Error("bad_request", "id or item_type is required")
        # if id and item_type:
        #     raise Error("bad_request", "id or item_type is required")
        self._set_data(id=id, item_type=item_type, user_id=user_id)

    def _set_data(self, id=None, item_type=None, user_id=None):
        if not id:
            if user_id.startswith("external_"):
                self.agent_type = user_id
            elif user_id == "isard-scheduler":
                self.agent_type = "system"
            else:
                self.agent_type = "user"
            self.status = RecycleBinStatusEnum.recycled.value
            self.agent_id = user_id
            self.item_type = item_type
            if self.agent_type == "user":
                user = Helpers.get_user_data(user_id)
                self.agent_name = user["user_name"]
                self.agent_category_id = user["category_id"]
                self.agent_category_name = user["category_name"]
                self.agent_group_id = user["group_id"]
                self.agent_group_name = user["group_name"]
                self.agent_role = user["role"]
            elif self.agent_type in ["system", "external"]:
                self.agent_name = self.agent_type
                self.agent_category_id = None
                self.agent_category_name = None
                self.agent_group_id = None
                self.agent_group_name = None
                self.agent_role = None
            with self._rdb_context():
                self.id = (
                    r.table("recycle_bin")
                    .insert(
                        {
                            "status": self.status,
                            "accessed": int(time.time()),
                            "logs": [],
                            "tasks": [],
                            "agent_type": self.agent_type,
                            "agent_id": self.agent_id,
                            "agent_name": self.agent_name,
                            "agent_category_id": self.agent_category_id,
                            "agent_category_name": self.agent_category_name,
                            "agent_group_id": self.agent_group_id,
                            "agent_group_name": self.agent_group_name,
                            "agent_role": self.agent_role,
                            "item_type": self.item_type,
                            "item_name": self.item_name,
                            "owner_id": self.owner_id,
                            "owner_name": self.owner_name,
                            "owner_category_id": self.owner_category_id,
                            "owner_category_name": self.owner_category_name,
                            "owner_group_id": self.owner_group_id,
                            "owner_group_name": self.owner_group_name,
                            "owner_role": self.owner_role,
                            "desktops": self.desktops,
                            "targets": self.targets,
                            "templates": self.templates,
                            "deployments": self.deployments,
                            "storages": self.storages,
                            "users": self.users,
                            "groups": self.groups,
                            "categories": self.categories,
                            "size": self.size,
                        },
                        return_changes=True,
                    )
                    .run(self._rdb_connection)["changes"][0]["new_val"]["id"]
                )
            Helpers.add_log(
                "recycled",
                self.id,
                self.agent_type,
                self.agent_id,
                self.agent_name,
                self.agent_category_id,
                self.agent_category_name,
                self.agent_role,
            )
            # A new recycled entry must show up immediately; without this the
            # 60 s ``get_item_count`` cache hides it from the recycle bin list.
            Helpers.clear_get_item_count_cache()
            Helpers.clear_get_count_cache()
            Helpers.clear_get_user_amount_cache()
            Helpers.clear_get_user_recycle_bin_ids_cache()

        else:
            with self._rdb_context():
                data = r.table("recycle_bin").get(id).run(self._rdb_connection)
            if not data:
                raise Error("not_found", f"recycle_bin not found: {id}")
            for key, value in data.items():
                self.__dict__[key] = value

    def _add_item_name(self, name):
        self.item_name = name
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update({"item_name": name}).run(
                self._rdb_connection
            )
        try:
            Helpers.get_count.cache_clear()
        except AttributeError:
            pass

    def _add_owner(self, user_id):
        user = Helpers.get_user_data(user_id)
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {
                    "owner_id": user_id,
                    "owner_name": user["user_name"],
                    "owner_category_id": user["category_id"],
                    "owner_category_name": user["category_name"],
                    "owner_group_id": user["group_id"],
                    "owner_group_name": user["group_name"],
                    "owner_role": user["role"],
                }
            ).run(self._rdb_connection)
        self.owner_id = user_id
        self.owner_name = user["user_name"]
        self.owner_category_id = user["category_id"]
        self.owner_category_name = user["category_name"]
        self.owner_group_id = user["group_id"]
        self.owner_group_name = user["group_name"]
        self.owner_role = user["role"]
        self.is_new = False
        try:
            Helpers.get_count.cache_clear()
        except AttributeError:
            pass

    def _update_agent(self, user_id=None):
        """
        Updates agent_name, agent_id, agent_role, agent_category, agent_category_name and agent_type=user. Call after doing an action

        :param user_id: ID of the user who makes the action. Leave None so agent_type is system
        :param user_id: str, None
        """

        if user_id and (user_id not in ["isard-scheduler", "system"]):
            user = Helpers.get_user_data(user_id)
            self.agent_id = user_id
            self.agent_name = user["user_name"]
            self.agent_category_id = user["category_id"]
            self.agent_category_name = user["category_name"]
            self.agent_role = user["role"]
        else:
            self.agent_type = "system"
            self.agent_name = "system"
            self.agent_category_id = None
            self.agent_category_name = None
            self.agent_role = None
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {
                    "agent_id": self.agent_id,
                    "agent_name": self.agent_name,
                    "agent_type": self.agent_type,
                    "agent_category_id": self.agent_category_id,
                    "agent_category_name": self.agent_category_name,
                    "agent_group_id": self.agent_group_id,
                    "agent_group_name": self.agent_group_name,
                    "agent_role": self.agent_role,
                }
            ).run(self._rdb_connection)

    def _reset_tasks(self):
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update({"tasks": []}).run(
                self._rdb_connection
            )

    def _add_task(self, task):
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {"tasks": r.row["tasks"].append(task)}
            ).run(self._rdb_connection)

    def _update_size(self):
        size = 0
        for s in self.storages:
            size += s.get("qemu-img-info", {}).get("actual-size", 0)
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {
                    "size": r.row["size"] + size,
                }
            ).run(self._rdb_connection)

    def check_can_restore(self):
        if self.item_type == "user":
            if self.owner_id == self.agent_id:
                raise Error(
                    "bad_request",
                    "Cannot restore user " + self.owner_name + " by itself",
                )

        ## Check if any item has as owner a deleted user
        users_to_check = set(
            [(desktop["user"], desktop["username"]) for desktop in self.desktops]
            + [(template["user"], template["username"]) for template in self.templates]
            + [
                (deployment["user"], deployment["user"])
                for deployment in self.deployments
            ]
        )
        users_in_entry = set([user["id"] for user in self.users])
        for user, username in users_to_check:
            if user not in users_in_entry and not _exists_now("users", user):
                raise Error(
                    "not_found",
                    f'Can\'t restore. User "{str(username)}" has been deleted and owns items in this entry.',
                    description_code="unable_to_restore_user",
                    params={"user": username},
                )

        ## Check if any item has associated deleted cateogry
        categories_to_check = set(
            [user["category"] for user in self.users]
            + [group["parent_category"] for group in self.groups]
        )
        categories_in_entry = set([category["id"] for category in self.categories])
        for category in categories_to_check:
            if category not in categories_in_entry and not _exists_now(
                "categories", category
            ):
                raise Error(
                    "not_found",
                    f'Can\'t restore. Category "{str(category)}" has been deleted is associated to items in this entry.',
                    description_code="unable_to_restore_category",
                )

        ## Check if any item has associated deleted group
        groups_to_check = set([user["group"] for user in self.users])
        groups_in_entry = set([group["id"] for group in self.groups])
        for group in groups_to_check:
            if group not in groups_in_entry and not _exists_now("groups", group):
                raise Error(
                    "not_found",
                    f'Can\'t restore. Group "{str(group)}" has been deleted and is associated to items in this entry.',
                    description_code="unable_to_restore_group",
                )

        if self.item_type not in ["user", "group", "category"]:
            ## Check quotas
            for desktop in self.desktops:
                if not desktop.get("tag"):
                    Quotas.desktop_create(desktop["user"])

            for template in self.templates:
                Quotas.template_create(template["user"])

            for deployment in self.deployments:
                users = [
                    {
                        "id": desktop["user"],
                        "username": desktop["username"],
                        "category": desktop["category"],
                        "group": desktop["group"],
                    }
                    for desktop in [
                        desktop
                        for desktop in self.desktops
                        if desktop.get("tag") == deployment["id"]
                    ]
                ]
                Quotas.deployment_create(
                    owner_id=deployment["user"],
                    quantity=1,
                    desktops_len=len(deployment["create_dict"]),
                    users=users,
                )

        ## Check if the recycled item has storage dependencies that are in the recycle bin or deleted
        if self.desktops:
            for desktop in self.desktops:
                if "parents" in desktop:
                    self.validate_parents(
                        desktop["parents"],
                        self.templates,
                        "Cannot restore desktop without parent template {}",
                    )

        if self.deployments:
            for deployment in self.deployments:
                # check if the templates of the deployment exist
                for create_dict_item in deployment["create_dict"]:
                    if create_dict_item["template"] not in [
                        t["id"] for t in self.templates
                    ]:
                        with self._rdb_context():
                            if (
                                not r.table("domains")
                                .get(create_dict_item["template"])
                                .run(self._rdb_connection)
                            ):
                                raise Error(
                                    "precondition_required",
                                    f"Cannot restore deployment without template {create_dict_item['template']}",
                                    description_code="template_not_found",
                                )

        if self.templates:
            for template in self.templates:
                with self._rdb_context():
                    parent_template = template.get("duplicate_parent_template")
                    if parent_template:
                        if not (
                            parent_template in [t["id"] for t in self.templates]
                            or r.table("domains")
                            .get(parent_template)
                            .run(self._rdb_connection)
                        ):
                            raise Error(
                                "precondition_required",
                                "Cannot restore duplicated template without parent template",
                                description_code="parent_template_not_found",
                            )
                    elif "parents" in template:
                        self.validate_parents(
                            template["parents"],
                            self.templates,
                            "Cannot restore template without parent template {}",
                        )

    def validate_parents(self, parents, templates, error_message):
        for parent in parents:
            # check if null in case of corrupted data caused by a convert template bug in previous versions
            if parent is not None:
                with self._rdb_context():
                    if not (
                        r.table("domains").get(parent).run(self._rdb_connection)
                        or any(t["id"] == parent for t in templates)
                    ):
                        raise Error(
                            "precondition_required",
                            error_message.format(parent),
                            description_code="parent_template_not_found",
                        )

    def restore(self):
        """
        Restore an entry including domains and storage. Call this function with RecycleBin object instanced with ID
        """
        if self.status != RecycleBinStatusEnum.recycled.value:
            raise Error(
                "precondition_required",
                "Cannot restore entry with status " + str(self.status),
            )
        if self.item_type != "user" and not _exists_now("users", self.owner_id):
            raise Error(
                "not_found",
                f"Can't restore entry. User "
                + str(self.owner_name)
                + " has been deleted.",
                description_code="unable_to_restore_user",
                params={"user": str(self.owner_name)},
            )
        self.check_can_restore()
        # The status read first is a snapshot; only the server can see the row move.
        if not Helpers.claim_status(
            self.id,
            RecycleBinStatusEnum.recycled.value,
            RecycleBinStatusEnum.restored.value,
        ):
            raise Error(
                "precondition_required",
                "Entry is no longer restorable",
            )

        with self._rdb_context():
            r.table("users").insert(self.users).run(self._rdb_connection)
            r.table("groups").insert(self.groups).run(self._rdb_connection)
            r.table("categories").insert(self.categories).run(self._rdb_connection)
        if any(Bastion.category_publishes_domains(c) for c in self.categories or []):
            Bastion.resync_category_domains_in_background()

        storage_ids = [storage["id"] for storage in self.storages]
        now = time.time()
        try:
            with self._rdb_context():
                r.table("storage").get_all(*storage_ids).update(
                    {
                        "status": StorageStatusEnum.ready.value,
                        "status_time": now,
                        "status_logs": r.row["status_logs"].append(
                            {
                                "time": int(now),
                                "status": StorageStatusEnum.ready.value,
                            }
                        ),
                    }
                ).run(self._rdb_connection)
        except Exception:
            raise Error("not_found", "Invalid storage data")
        Helpers.add_log(
            RecycleBinStatusEnum.restored.value,
            self.id,
            self.agent_type,
            self.agent_id,
            self.agent_name,
            self.agent_category_id,
            self.agent_category_name,
            self.agent_role,
        )
        with self._rdb_context():
            docs = self.desktops + self.templates
            r.table("domains").insert(r.expr(docs).map(restored_domain)).run(
                self._rdb_connection
            )
        with self._rdb_context():
            r.table("targets").insert(self.targets).run(self._rdb_connection)
        with self._rdb_context():
            r.table("deployments").insert(self.deployments).run(self._rdb_connection)
        if self.categories:
            UserStorage.isard_user_storage_enable_categories(self.categories)
        elif self.groups:
            UserStorage.isard_user_storage_enable_groups(self.groups)
        elif self.users:
            UserStorage.isard_user_storage_enable_users(self.users)

    def delete_storage(self, user_id):
        """
        Permanently delete the storage disks associated with a recycle bin entry

        :param user_id: User ID of who is performing the action
        :type user_id: str
        :param move: True to move the disk file to deleted path instead of deleting it
        :type move: bool
        """
        if self.status in [
            RecycleBinStatusEnum.restored.value,
            RecycleBinStatusEnum.deleted.value,
        ]:
            raise Error(
                error="precondition_required",
                description="Cannot delete entry with status " + str(self.status),
            )

        # Delete the notifications_data user entries
        if self.users:
            users_ids = [user["id"] for user in self.users]
            NotificationsDataProcessed.delete_users_notifications_data(users_ids)

        start = absolute_start = time.time()
        tasks = []
        deleted_entries = []

        self._update_agent(user_id)
        log.debug(
            "RecycleBin %s delete_storage: Updated agent in %s seconds",
            self.id,
            time.time() - start,
        )

        if not self.storages:
            start = time.time()
            Helpers.update_status(
                self.id, self.owner_id, RecycleBinStatusEnum.deleted.value
            )
            log.debug(
                "RecycleBin %s delete_storage: No storages. Updated status to deleted in %s seconds and sent sockets",
                self.id,
                time.time() - start,
            )
            deleted_entries.append(self)
        else:
            try:
                start = time.time()
                dependent_storages = self.dependent_storages()
                log.debug(
                    "RecycleBin %s delete_storage: Got dependent storages in %s seconds",
                    self.id,
                    time.time() - start,
                )

                entries_raw = [
                    {"id": self.id, "storages": self.storages}
                ] + dependent_storages
                # Remove entries duplicated with the same id in the list)
                unique_entries = {}
                for entry in entries_raw:
                    unique_entries[entry["id"]] = entry

                # Convert the dictionary values back to a list
                entries = list(unique_entries.values())
                if len(entries_raw) != len(entries):
                    log.warning(
                        "RecycleBin %s delete_storage: Found %s duplicated entries to delete in %s total",
                        self.id,
                        len(entries_raw) - len(entries),
                        len(entries_raw),
                    )
                else:
                    log.debug(
                        "RecycleBin %s delete_storage: No duplicated entries found in %s total",
                        self.id,
                        len(entries_raw),
                    )

                loaded = []
                for entry in entries:
                    start = time.time()
                    rb = RecycleBin(entry["id"])
                    log.debug(
                        "RecycleBin %s delete_storage: RecycleBin %s loaded in %s seconds",
                        self.id,
                        rb.id,
                        time.time() - start,
                    )
                    start = time.time()
                    with self._rdb_context():
                        storages_status = list(
                            r.table("storage")
                            .get_all(r.args([storage["id"] for storage in rb.storages]))
                            .pluck("status")["status"]
                            .run(self._rdb_connection)
                        )
                    log.debug(
                        "RecycleBin %s delete_storage: Got storages status in %s seconds",
                        rb.id,
                        time.time() - start,
                    )
                    loaded.append(
                        (entry, rb, all(x == "deleted" for x in storages_status))
                    )

                # A child that is itself part of this deletion must not block it.
                covered_ids = {
                    storage["id"] for entry in entries for storage in entry["storages"]
                }
                entries_storages = {
                    rb.id: {
                        storage["id"] for storage in rb.storages + entry["storages"]
                    }
                    for entry, rb, all_deleted in loaded
                    if not all_deleted
                }
                # A storage-graph child with no domain is invisible to the
                # domain walk above; refuse rather than strand it.
                blocked_entries = blocked_storage_entries(
                    entries_storages,
                    covered_ids,
                    {
                        entry_id: _entry_storage_children(storage_ids)
                        for entry_id, storage_ids in entries_storages.items()
                    },
                )
                for entry_id in blocked_entries:
                    covered_ids.difference_update(entries_storages[entry_id])
                covered_paths = [
                    Storage(sid).path for sid in covered_ids if Storage.exists(sid)
                ]
                # the worker has no database; None keeps its guard conservative
                try:
                    with self._rdb_context():
                        _storage_rows = list(
                            r.table("storage")
                            .pluck("id", "status")
                            .run(self._rdb_connection)
                        )
                    live_uuids = [
                        row["id"]
                        for row in _storage_rows
                        if row.get("status") not in _PURGE_NON_LIVE_STATUSES
                        and row["id"] not in covered_ids
                    ]
                except Exception:
                    log.warning(
                        "RecycleBin %s delete_storage: could not read the live "
                        "storage set; the purge guard will block conservatively",
                        self.id,
                    )
                    live_uuids = None
                purge_ref = None
                for entry, rb, all_deleted in loaded:
                    if all_deleted:
                        start = time.time()
                        Helpers.update_status(
                            rb.id, self.owner_id, RecycleBinStatusEnum.deleted.value
                        )
                        log.debug(
                            "RecycleBin %s delete_storage: All storages status deleted. Updated status to deleted in %s seconds",
                            rb.id,
                            time.time() - start,
                        )
                        deleted_entries.append(rb)
                    else:
                        uncovered = blocked_entries.get(rb.id)
                        if uncovered:
                            log.warning(
                                "RecycleBin %s delete_storage: refusing purge, "
                                "%s dependent disk(s) that are kept "
                                "still depend on it: %s",
                                rb.id,
                                len(uncovered),
                                ", ".join(uncovered),
                            )
                            Helpers.update_status(
                                rb.id,
                                self.owner_id,
                                RecycleBinStatusEnum.recycled.value,
                            )
                            Helpers.add_log(
                                "delete_blocked_dependents",
                                entry["id"],
                                self.agent_type,
                                self.agent_id,
                                self.agent_name,
                                self.agent_category_id,
                                self.agent_category_name,
                                self.agent_role,
                            )
                            continue
                        # All or none: an entry only reaches ``deleted`` once every one of its
                        # storages finished, so a partial enqueue strands it in ``deleting``.
                        plans = []
                        for storage in rb.storages:
                            if not Storage.exists(storage["id"]):
                                continue
                            storage = Storage(storage["id"])
                            if storage.status == RecycleBinStatusEnum.deleted.value:
                                continue
                            task_name = (
                                "move_delete"
                                if Helpers.get_delete_action() == "move"
                                else "delete"
                            )
                            category = storage.category or queue_tiers.NULL_CATEGORY
                            plans.append(
                                {
                                    "storage": storage,
                                    "category": category,
                                    "task_name": task_name,
                                    "queue": queue_tiers.retier_queue(
                                        f"storage.{StoragePool.get_best_for_action('delete', path=storage.directory_path).id}.bulk",
                                        task_name,
                                        category,
                                    ),
                                }
                            )
                        blocked = sorted(
                            {
                                plan["queue"]
                                for plan in plans
                                if not queue_coverage.lane_has_consumer(
                                    Task._redis, plan["queue"]
                                )[0]
                            }
                        )
                        if blocked:
                            # ``recycled``, not ``deleting``: the state a normal delete re-drives.
                            log.warning(
                                "RecycleBin %s delete_storage: deferring all %s delete(s), no consumer on %s",
                                rb.id,
                                len(plans),
                                ", ".join(blocked),
                            )
                            Helpers.update_status(
                                rb.id,
                                self.owner_id,
                                RecycleBinStatusEnum.recycled.value,
                            )
                            Helpers.add_log(
                                "delete_deferred",
                                entry["id"],
                                self.agent_type,
                                self.agent_id,
                                self.agent_name,
                                self.agent_category_id,
                                self.agent_category_name,
                                self.agent_role,
                            )
                            continue
                        if plans and purge_ref is None:
                            purge_ref = purge_context.store(
                                Task._redis, covered_paths, live_uuids
                            )
                        start = time.time()
                        Helpers.update_status(
                            rb.id, self.owner_id, RecycleBinStatusEnum.deleting.value
                        )
                        log.debug(
                            "RecycleBin %s delete_storage: Not all storages status deleted. Updated status to deleting in %s seconds",
                            rb.id,
                            time.time() - start,
                        )
                        deleted_entries.append(rb)
                        start = time.time()
                        Helpers.add_log(
                            "deleting",
                            entry["id"],
                            self.agent_type,
                            self.agent_id,
                            self.agent_name,
                            self.agent_category_id,
                            self.agent_category_name,
                            self.agent_role,
                        )
                        log.debug(
                            "RecycleBin %s delete_storage: Added log entry in %s seconds",
                            rb.id,
                            time.time() - start,
                        )
                        if not entry["storages"]:
                            start = time.time()
                            Helpers.update_status(
                                rb.id,
                                self.owner_id,
                                RecycleBinStatusEnum.deleted.value,
                            )
                            log.debug(
                                "RecycleBin %s delete_storage: No storages. Updated status to deleted in %s seconds",
                                rb.id,
                                time.time() - start,
                            )
                        # A re-drive judges completion by its own task set: drop
                        # the prior attempt's rows so a stale non-finished one
                        # can't keep update_task_status from ever flipping deleted.
                        if plans:
                            rb._reset_tasks()
                        for plan in plans:
                            storage = plan["storage"]
                            category = plan["category"]
                            task_name = plan["task_name"]
                            delete_queue = plan["queue"]
                            if storage.status != RecycleBinStatusEnum.recycled.value:
                                storage.status = RecycleBinStatusEnum.recycled.value
                            start = time.time()
                            task = Task(
                                user_id=rb.owner_id,
                                queue=delete_queue,
                                category_id=category,
                                # Builds a Task directly (create -> register ->
                                # enqueue closes the completion-before-registration
                                # race), so it names its own row for the index and
                                # the meta rather than inheriting them.
                                storage_id=storage.id,
                                index_owners=[storage.id],
                                task=task_name,
                                job_kwargs={
                                    "kwargs": {
                                        "path": storage.path,
                                        "pool_root": StoragePool.mountpoint_for_path(
                                            storage.path
                                        ),
                                        "purge_ref": purge_ref,
                                    },
                                },
                                dependents=[
                                    {
                                        "queue": "core",
                                        "task": "update_status",
                                        "job_kwargs": {
                                            "kwargs": {
                                                "statuses": {
                                                    "finished": {
                                                        "deleted": {
                                                            "storage": [storage.id]
                                                        },
                                                    },
                                                    "failed": {
                                                        "recycled": {
                                                            "storage": [storage.id]
                                                        },
                                                    },
                                                    "canceled": {
                                                        "recycled": {
                                                            "storage": [storage.id]
                                                        },
                                                    },
                                                },
                                            },
                                        },
                                        "dependents": [
                                            {
                                                "queue": "core",
                                                "task": "recycle_bin_update",
                                                "job_kwargs": {
                                                    "kwargs": {"recycle_bin_id": rb.id}
                                                },
                                            },
                                            {
                                                "queue": "core",
                                                "task": "storage_delete",
                                                "job_kwargs": {
                                                    "kwargs": {"storage_id": storage.id}
                                                },
                                            },
                                        ],
                                    }
                                ],
                                retry=_DELETE_TASK_RETRY,
                                retry_intervals=_DELETE_TASK_RETRY_INTERVALS,
                                # create the job DEFERRED (created +
                                # saved, id known, dependents deferred) but do
                                # NOT enqueue it yet. We register it in the
                                # entry's ``tasks`` via ``_add_task`` FIRST, then
                                # ``task.enqueue()`` below — so the storage
                                # worker (and change-handler's completion chain)
                                # can never run before the task is registered,
                                # which was the lost-signal window that left
                                # entries stuck in ``deleting``.
                                enqueue=False,
                            )
                            log.debug(
                                "RecycleBin %s delete_storage: Storage %s task %s created in %s seconds",
                                rb.id,
                                storage.id,
                                task_name,
                                time.time() - start,
                            )
                            # Throttle RQ submissions to avoid overwhelming workers
                            if len(tasks) % 10 == 0:
                                time.sleep(0.2)
                            start = time.time()
                            rb._add_task(
                                {
                                    "id": task.id,
                                    "item_id": storage.id,
                                    "item_type": "storage",
                                    # Registered BEFORE the job is enqueued (see
                                    # enqueue=False above), so the live chain
                                    # status isn't readable yet (the RQ job has no
                                    # status until enqueued). Record the honest
                                    # pending state; ``update_task_status`` will
                                    # overwrite it with the real terminal status on
                                    # completion — and, now that the task is
                                    # registered first, that signal can't be lost.
                                    "status": "queued",
                                }
                            )
                            log.debug(
                                "RecycleBin %s delete_storage: Added task %s to recycle bin in %s seconds",
                                rb.id,
                                task.id,
                                time.time() - start,
                            )
                            # Now that the task is registered in the entry, it is
                            # safe to enqueue: whenever the worker finishes and
                            # change-handler runs ``update_task_status``, the map
                            # will find this task and the completion signal can no
                            # longer be lost.
                            task.enqueue()
                            tasks.append(
                                {
                                    "id": task.id,
                                    "storage_id": storage.id,
                                    "status": task.status,
                                }
                            )

            except Error:
                # Re-raise: wrapping below would turn a 428 or 429 into a 500.
                raise
            except Exception as e:
                raise Error(
                    "internal_server",
                    "Error when deleting recycle bin entry",
                    traceback.format_exc(),
                )

        # The guard at the top of this method refuses an adopted dependant for
        # good, so this loop is the only chance to take its personal unit down.
        for entry_rb in deleted_entries:
            if entry_rb.categories:
                start = time.time()
                groups = [group["id"] for group in entry_rb.groups]
                UserStorage.isard_user_storage_remove_categories(
                    entry_rb.categories, groups
                )
                log.debug(
                    "RecycleBin %s delete_storage: Removed categories in %s seconds",
                    entry_rb.id,
                    time.time() - start,
                )
            elif entry_rb.groups:
                start = time.time()
                UserStorage.isard_user_storage_remove_groups(entry_rb.groups)
                log.debug(
                    "RecycleBin %s delete_storage: Removed groups in %s seconds",
                    entry_rb.id,
                    time.time() - start,
                )
            elif entry_rb.users:
                start = time.time()
                UserStorage.isard_user_storage_remove_users(entry_rb.users)
                log.debug(
                    "RecycleBin %s delete_storage: Removed users in %s seconds",
                    entry_rb.id,
                    time.time() - start,
                )

        log.debug(
            "RecycleBin %s delete_storage: Finished in %s seconds",
            self.id,
            time.time() - absolute_start,
        )
        return tasks

    # Get the recycle bin entries with storages that depend on the current recycle bin entry templates
    def dependent_storages(self):
        templates = [template["id"] for template in self.templates]
        dependent_rb = self.get_template_dependant_recycle_bin_entries(
            templates, "parents"
        ) + self.get_template_dependant_recycle_bin_entries(
            templates, "duplicate_parent_template"
        )
        return dependent_rb

    def get_template_dependant_recycle_bin_entries(self, templates, index):
        with self._rdb_context():
            return list(
                r.table("recycle_bin")
                .get_all(r.args(templates), index=index)
                .filter(lambda rb: rb["status"] == RecycleBinStatusEnum.recycled.value)
                .filter(lambda rb: rb["id"].ne(self.id))
                .pluck({"id": True, "storages": ["id"]})
                .distinct()
                .run(self._rdb_connection)
            )

    # @classmethod
    # def get_all(cls, category_id=None, user_id=None):
    #     """
    #     Get all recycle bin entries.

    #     :return: Recycle bin entries
    #     :rtype: list
    #     """
    #     query = r.table("recycle_bin")
    #     if user_id:
    #         query = query.filter({"owner_id": user_id, "status": RecycleBinStatusEnum.recycled.value})
    #     elif category_id:
    #         query = query.filter({"owner_category_id": category_id})

    #     with cls._rdb_context():
    #         query = list(query.run(cls._rdb_connection))

    #     # for storage in query
    #     # new key category in storage
    #     # category is category name of user_id in storage
    #     return query

    @classmethod
    def set_old_entries_max_time(cls, max_time):
        with cls._rdb_context():
            r.table("config").update(
                {"recycle_bin": {"old_entries": {"max_time": max_time}}}
            ).run(cls._rdb_connection)
        Helpers.clear_get_old_entries_config_cache()

    @classmethod
    def set_old_entries_action(cls, action):
        with cls._rdb_context():
            if action == "none":
                r.table("config").replace(
                    r.row.without({"recycle_bin": "old_entries"})
                ).run(cls._rdb_connection)
            else:
                r.table("config").update(
                    {"recycle_bin": {"old_entries": {"action": action}}}
                ).run(cls._rdb_connection)
        Helpers.clear_get_old_entries_config_cache()

    @classmethod
    def delete_old_entries(cls, rcb_list, chunk_size=500):
        # ``r.args`` expands the list into query arguments, so ``array_limit``
        # bounds the request itself: a single call over the limit raises
        # ReqlResourceLimitError and the whole purge aborts without deleting
        # anything, leaving the table to grow until the next run fails too.
        if not rcb_list:
            return
        rcb_list = list(rcb_list)
        for i in range(0, len(rcb_list), chunk_size):
            chunk = rcb_list[i : i + chunk_size]
            with cls._rdb_context():
                r.table("recycle_bin").get_all(r.args(chunk)).delete().run(
                    cls._rdb_connection, array_limit=200000
                )
            if i + chunk_size < len(rcb_list):
                time.sleep(0.5)

    # @classmethod
    # def archive_old_entries(cls, rcb_list):
    #     with cls._rdb_context():
    #         results = (
    #             r.table("recycle_bin_archive")
    #             .insert(rcb_list, conflict="update")
    #             .run(cls._rdb_connection)
    #         )
    #         if results["inserted"]:
    #             ids = [rcb["id"] for rcb in rcb_list]
    #             cls.delete_old_entries(ids)

    @classmethod
    def set_default_delete(cls, set_default):
        with cls._rdb_context():
            r.table("config")[0].update(
                {"recycle_bin": {"default_delete": set_default}}
            ).run(cls._rdb_connection)
        Helpers.clear_get_default_delete_cache()

    @classmethod
    def set_delete_action(cls, action):
        with cls._rdb_context():
            r.table("config")[0].update({"recycle_bin": {"delete_action": action}}).run(
                cls._rdb_connection
            )
        Helpers.clear_get_delete_action_cache()

    @classmethod
    def get_all_unused_item_timeout(cls):
        with cls._rdb_context():
            return list(
                r.db("isard").table("unused_item_timeout").run(cls._rdb_connection)
            )

    @classmethod
    def get_unused_item_timeout(cls, rule_id):
        with cls._rdb_context():
            return r.table("unused_item_timeout").get(rule_id).run(cls._rdb_connection)

    @classmethod
    def update_unused_item_timeout(cls, rule_id, data):
        with cls._rdb_context():
            r.table("unused_item_timeout").get(rule_id).update(data).run(
                cls._rdb_connection
            )

    @classmethod
    def create_unused_item_timeout(cls, data):
        with cls._rdb_context():
            r.table("unused_item_timeout").insert(data).run(cls._rdb_connection)

    @classmethod
    def delete_unused_item_timeout(cls, rule_id):
        with cls._rdb_context():
            r.table("unused_item_timeout").get(rule_id).delete().run(
                cls._rdb_connection
            )


class RecycleBinDomain(RecycleBin):
    def __init__(self, id=None, item_type="desktop", user_id=None):
        super().__init__(id, item_type=item_type, user_id=user_id)

    def add(self, domain_id):
        CommonHelpers.desktops_stop([domain_id], 5)
        # Move desktop to recycle_bin
        with self._rdb_context():
            domain = r.table("domains").get(domain_id).run(self._rdb_connection)
        # Guard goes here, not before the stop: the stored row must carry the
        # post-stop status (as in ``add_user``), and stopping an id that is not
        # there is a no-op, so nothing is mutated ahead of it.
        if domain is None:
            raise Error(
                "not_found",
                f"Domain {domain_id} not found",
                description_code="domain_not_found",
            )

        # Set item_name BEFORE add_domain to ensure it's set even if operations fail
        if not self.item_name:
            domain_name = domain.get("name", f"Desktop {domain_id}")
            self._add_item_name(domain_name)

        self.add_domain(domain)
        # Read the target, then SAVE it into the recycle_bin entry, and only
        # after that delete the row from ``targets``. The old code wrapped both
        # the read and the write in ``try/except: pass`` and then deleted the
        # target unconditionally, so a failed write lost the bastion config for
        # good. ``find_domain_target`` never raises for a missing target, so a
        # propagating error here means the write itself failed.
        target = Targets.find_domain_target(domain_id)
        if target:
            self.add_target(target)
        super()._add_owner(domain["user"])
        with self._rdb_context():
            r.table("domains").get(domain_id).delete().run(self._rdb_connection)
        Targets.delete_domain_target(domain_id)
        return self._set_data(self.id)

    def add_domain(self, domain):
        if domain["kind"] == "desktop":
            with self._rdb_context():
                r.table("recycle_bin").get(self.id).update(
                    {"desktops": r.row["desktops"].append(domain)}
                ).run(self._rdb_connection)
            Bookings.delete_item_bookings("desktop", domain["id"])
        if domain["kind"] == "template":
            with self._rdb_context():
                r.table("recycle_bin").get(self.id).update(
                    {"templates": r.row["templates"].append(domain)}
                ).run(self._rdb_connection)
        # Move its disk to recycle_bin
        if not (
            domain["kind"] == "template" and domain.get("duplicate_parent_template")
        ):
            for disk in domain["create_dict"]["hardware"]["disks"]:
                if "storage_id" in disk:
                    with self._rdb_context():
                        storage = (
                            r.table("storage")
                            .get(disk["storage_id"])
                            .run(self._rdb_connection)
                        )
                    if storage:
                        RecycleBinStorage(self.id).add(disk["storage_id"])

    def add_desktops(self, desktops):
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {"desktops": r.row["desktops"].add(desktops)}
            ).run(self._rdb_connection)

        desktops_ids = [desktop["id"] for desktop in desktops]
        for i in range(0, len(desktops_ids), 200):
            batch_ids = desktops_ids[i : i + 200]
            targets = Targets.find_domains_targets(batch_ids)
            if targets:
                self.add_targets(targets)
                Targets.bulk_delete_domain_targets(batch_ids)

        rcb_storage = RecycleBinStorage(id=self.id, user_id=self.agent_id)
        storages_ids = []
        for desktop in desktops:
            Bookings.delete_item_bookings("desktop", desktop["id"])

            for disk in desktop["create_dict"]["hardware"]["disks"]:
                if "storage_id" in disk:
                    storages_ids.append(disk["storage_id"])
        storages = []
        for i in range(0, len(storages_ids), 200):
            batch_ids = storages_ids[i : i + 200]
            with self._rdb_context():
                storages += (
                    r.table("storage")
                    .get_all(r.args(batch_ids))
                    .run(self._rdb_connection)
                )
            now = time.time()
            with self._rdb_context():
                r.table("storage").get_all(r.args(batch_ids)).update(
                    {
                        "status": RecycleBinStatusEnum.recycled.value,
                        "status_time": now,
                        "status_logs": r.row["status_logs"].append(
                            {
                                "time": int(now),
                                "status": RecycleBinStatusEnum.recycled.value,
                            }
                        ),
                    }
                ).run(self._rdb_connection)
        rcb_storage.add_storages(storages)

    def add_target(self, target):
        self.add_targets([target])

    def add_targets(self, targets):
        with self._rdb_context():
            result = (
                r.table("recycle_bin")
                .get(self.id)
                .update({"targets": r.row["targets"].add(targets)})
                .run(self._rdb_connection)
            )

        if result["errors"] or not result["replaced"]:
            raise Error(
                "internal_server",
                f"Could not save the bastion targets in recycle bin entry {self.id}: "
                + result.get("first_error", "the entry does not exist"),
            )


class RecycleBinDesktop(RecycleBinDomain):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="desktop", user_id=user_id)


class RecycleBinTemplate(RecycleBinDomain):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="template", user_id=user_id)

    def add(self, template_id=None):
        """
        Adds a recycle bin entry for templates.

        :param template_id: ID of the template to recycle. All derived templates and desktops will also be recycled
        :type template_id: str, None
        """

        # Validate everything that can abort BEFORE mutating anything: once a
        # deployment is recycled its rows are gone from ``deployments`` and
        # ``domains`` and RethinkDB has no rollback. The existence check and the
        # cross-category ``forbidden`` gate (``get_template_with_all_derivatives``)
        # must therefore run before the destructive loop, not after it.
        if template_id:
            with self._rdb_context():
                template = r.table("domains").get(template_id).run(self._rdb_connection)
            if template is None:
                raise Error(
                    "not_found",
                    f"Template {template_id} not found",
                    description_code="template_not_found",
                )
            # Get template ids tree. Raises ``forbidden`` when a derivative
            # lives in another category (manager path).
            data = CommonHelpers.get_template_with_all_derivatives(
                template_id, user_id=self.agent_id
            )
            self._add_item_name(template["name"])

        # Only now start mutating. Recycle deployments first to avoid
        # overlapping desktop deletions.
        deployments = CommonHelpers.get_template_derivated_deployments(template_id)
        failed_deployments = []
        for deployment in deployments:
            try:
                rcb_deployment = RecycleBinDeployment(id=self.id, user_id=self.agent_id)
                rcb_deployment.add(deployment["id"])
            except Exception as e:
                log.error(
                    f"Failed to recycle deployment {deployment['id']} while deleting template {template_id}: {e}"
                )
                failed_deployments.append(deployment["id"])

        if failed_deployments:
            raise Error(
                "precondition_required",
                f"Failed to recycle some deployments: {failed_deployments}. Template deletion aborted.",
                traceback.format_exc(),
                description_code="deployment_recycle_failed",
            )

        domains = [
            {
                "id": t["id"],
                "kind": t["kind"],
                "user": t["user"],
                "category": t["category"],
                "group": t["group"],
            }
            for t in data
        ]

        # ``data`` was read before the deployments were recycled, and recycling
        # a deployment already took its desktops with it
        with self._rdb_context():
            still_there = set(
                r.table("domains")
                .get_all(r.args([d["id"] for d in domains]))
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        domains = [d for d in domains if d["id"] in still_there]

        # Move each desktop/template to recycle_bin
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        for domain in domains:
            if domain["kind"] == "template":
                super().add(domain["id"])
            else:
                rcb_desktop.add(domain["id"])
        super()._add_owner(template["user"])
        return self._set_data(self.id)


class RecycleBinStorage(RecycleBin):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="storage", user_id=user_id)

    def add(self, storage_id):
        with self._rdb_context():
            storage = r.table("storage").get(storage_id).run(self._rdb_connection)
        if storage is None:
            raise Error(
                "not_found",
                f"Storage {storage_id} not found",
                description_code="storage_not_found",
            )
        self.add_storage(storage)
        super()._add_owner(storage["user_id"])
        now = time.time()
        with self._rdb_context():
            r.table("storage").get(storage_id).update(
                {
                    "status": RecycleBinStatusEnum.recycled.value,
                    "status_time": now,
                    "status_logs": r.row["status_logs"].append(
                        {
                            "time": int(now),
                            "status": RecycleBinStatusEnum.recycled.value,
                        }
                    ),
                }
            ).run(self._rdb_connection)
        return self._set_data(self.id)

    def add_storage(self, storage):
        if storage:
            with self._rdb_context():
                r.table("recycle_bin").get(self.id).update(
                    {
                        "storages": r.row["storages"].append(storage),
                        "size": r.row["size"]
                        + storage.get("qemu-img-info", {}).get("actual-size", 0),
                    }
                ).run(self._rdb_connection)

    def add_storages(self, storages):
        # Sum the batch's actual-size and add it in the same update. The
        # single-item ``add_storage`` already accounts for size; this bulk
        # path (every mass delete) did not, so recycle-bin entries created
        # via bulk deletes under-reported their reclaimable size. Do NOT call
        # the dead ``_update_size`` — it increments over the stored value and
        # would double-count what ``add_storage`` already added.
        batch_size = sum(
            storage.get("qemu-img-info", {}).get("actual-size", 0)
            for storage in storages
        )
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {
                    "storages": r.row["storages"].add(storages),
                    "size": r.row["size"] + batch_size,
                }
            ).run(self._rdb_connection)


class RecycleBinDeployment(RecycleBin):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="deployment", user_id=user_id)

    def add(self, deployment_id):
        with self._rdb_context():
            deployment = (
                r.table("deployments").get(deployment_id).run(self._rdb_connection)
            )
        if not deployment:
            raise Error(
                "not_found",
                f"Deployment {deployment_id} not found in database",
            )
        self.add_deployment(deployment)
        if not self.item_name:
            self._add_item_name(deployment["name"])
        super()._add_owner(deployment["user"])
        with self._rdb_context():
            r.table("deployments").get(deployment_id).delete().run(self._rdb_connection)
        return self._set_data(self.id)

    def add_deployment(self, deployment):
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {"deployments": r.row["deployments"].append(deployment)}
            ).run(self._rdb_connection)
            desktops_ids = list(
                r.table("domains")
                .get_all(deployment["id"], index="tag")
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        CommonHelpers.desktops_stop(desktops_ids, 5)
        with self._rdb_context():
            # Move deployment desktops to recycle_bin
            desktops = list(
                r.table("domains")
                .get_all(deployment["id"], index="tag")
                .run(self._rdb_connection)
            )
        Bookings.delete_item_bookings("deployment", deployment["id"])
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        rcb_desktop.add_desktops(desktops)
        with self._rdb_context():
            desktops = (
                r.table("domains")
                .get_all(deployment["id"], index="tag")
                .delete()
                .run(self._rdb_connection)
            )

    def add_deployments(self, deployments):
        with self._rdb_context():
            r.table("recycle_bin").get(self.id).update(
                {"deployments": r.row["deployments"].add(deployments)}
            ).run(self._rdb_connection)
        deployments_ids = [deployment["id"] for deployment in deployments]
        with self._rdb_context():
            desktops_ids = list(
                r.table("domains")
                .get_all(r.args(deployments_ids), index="tag")
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        CommonHelpers.desktops_stop(desktops_ids, 5)
        # Move deployment desktops to recycle_bin
        with self._rdb_context():
            desktops = list(
                r.table("domains")
                .get_all(r.args(deployments_ids), index="tag")
                .run(self._rdb_connection)
            )
        for deployment in deployments:
            Bookings.delete_item_bookings("deployment", deployment["id"])
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        rcb_desktop.add_desktops(desktops)
        with self._rdb_context():
            desktops = (
                r.table("domains")
                .get_all(r.args(deployments_ids), index="tag")
                .delete()
                .run(self._rdb_connection)
            )


class RecycleBinBulk(RecycleBin):
    def __init__(self, id=None, item_type="bulk", user_id=None):
        super().__init__(id, item_type=item_type, user_id=user_id)

    def add(self, desktops_ids, owner_id=None, name=None):
        # Desktops only, as the parameter name says. Nothing enforced it, and a
        # template id sails through: this path has no derivative cascade, so the
        # template would be recycled ALONE and every desktop derived from it
        # left reading a backing file the purge then unlinks. The admin bulk
        # action reaches here with whatever ids it is given, and its per-id
        # check returns True for an admin before it has even read the row, so
        # it cannot filter by kind even in principle.
        self._refuse_non_desktops(desktops_ids)
        super()._add_owner(owner_id or self.agent_id)
        if name:
            super()._add_item_name(name)
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        desktops = []

        batch_size = 50
        for i in range(0, len(desktops_ids), batch_size):
            batch_ids = desktops_ids[i : i + batch_size]
            CommonHelpers.desktops_stop(batch_ids, 5)
            # Move desktops to recycle_bin
            with self._rdb_context():
                desktops += list(
                    r.table("domains")
                    .get_all(r.args(batch_ids))
                    .run(self._rdb_connection)
                )
            with self._rdb_context():
                r.table("domains").get_all(r.args(batch_ids)).delete().run(
                    self._rdb_connection
                )
            # Callers may hand over a whole deployment group at once, so this
            # loop needs its own pacing: the outer per-caller batching does not
            # bound it.
            if i + batch_size < len(desktops_ids):
                time.sleep(0.5)
        rcb_desktop.add_desktops(desktops)
        return self._set_data(self.id)

    def _refuse_non_desktops(self, domain_ids):
        """Refuse anything that is not a desktop, naming what was wrong.

        Templates have a cascade of their own (``RecycleBinTemplate.add``) that
        takes the whole derived tree; sending one through the bulk path would
        skip it. Refusing is deliberate rather than cascading here: a bulk
        action must not quietly recycle far more than the operator selected.
        """
        if not domain_ids:
            return
        with self._rdb_context():
            rows = list(
                r.table("domains")
                .get_all(r.args(list(domain_ids)))
                .pluck("id", "kind")
                .run(self._rdb_connection)
            )
        offenders = sorted(row["id"] for row in rows if row.get("kind") != "desktop")
        if offenders:
            raise Error(
                "precondition_required",
                "Only desktops can be deleted in bulk; "
                f"these are not: {offenders}. Delete a template through the "
                "template path, which also takes its derivatives.",
                description_code="not_a_desktop",
            )


class RecycleBinDeploymentDesktops(RecycleBinBulk):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="deployment_users_delete", user_id=user_id)


class RecycleBinUser(RecycleBin):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="user", user_id=user_id)

    # TODO: When removing a user check if there's any dependant recycle bin entry
    def add(self, user_id, delete_user=True):
        # Delete user
        with self._rdb_context():
            user = r.table("users").get(user_id).run(self._rdb_connection)
        if user is None:
            raise Error(
                "not_found",
                f"User {user_id} not found",
                description_code="user_not_found",
            )
        self.add_user(user, delete_user)
        if not self.item_name:
            self._add_item_name(user["name"])
        super()._add_owner(user["id"])
        if delete_user:
            with self._rdb_context():
                r.table("users").get(user_id).delete().run(self._rdb_connection)
        return self._set_data(self.id)

    def add_user(self, user, delete_user=True):
        with self._rdb_context():
            desktops_ids = list(
                r.table("domains")
                .get_all(["desktop", user["id"]], index="kind_user")
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        CommonHelpers.desktops_stop(desktops_ids, 5)
        # Delete desktops
        with self._rdb_context():
            desktops = list(
                r.table("domains")
                .get_all(["desktop", user["id"]], index="kind_user")
                .run(self._rdb_connection)
            )
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        rcb_desktop.add_desktops(desktops)
        with self._rdb_context():
            r.table("domains").get_all(
                ["desktop", user["id"]], index="kind_user"
            ).delete().run(self._rdb_connection)
        # Delete templates
        with self._rdb_context():
            templates_ids = (
                r.table("domains")
                .get_all(["template", user["id"]], index="kind_user")["id"]
                .run(self._rdb_connection)
            )
        rcb_template = RecycleBinTemplate(id=self.id, user_id=self.agent_id)
        for template_id in templates_ids:
            rcb_template.add(template_id)
        with self._rdb_context():
            r.table("domains").get_all(
                ["template", user["id"]], index="kind_user"
            ).delete().run(self._rdb_connection)
        # Delete deployments
        with self._rdb_context():
            deployments = list(
                r.table("deployments")
                .get_all(user["id"], index="user")
                .run(self._rdb_connection)
            )
        rcb_deployments = RecycleBinDeployment(id=self.id, user_id=self.agent_id)
        rcb_deployments.add_deployments(deployments)
        with self._rdb_context():
            r.table("deployments").get_all(user["id"], index="user").delete().run(
                self._rdb_connection
            )
        # Remove the user from all the resources allowed field
        for table in [
            "deployments",
            "domains",
            "media",
            "interfaces",
            "videos",
            "reservables_vgpus",
            "boots",
            "graphics",
            "desktops_priority",
            "qos_net",
        ]:
            CommonHelpers.unassign_item_from_resource(user["id"], "users", table)
        # Remove the user from the migration exceptions table
        Helpers.delete_items_from_migration_exceptions(user["id"], "user")
        if delete_user:
            with self._rdb_context():
                r.table("recycle_bin").get(self.id).update(
                    {
                        "users": r.row["users"].append(user),
                    }
                ).run(self._rdb_connection)
            UserStorage.isard_user_storage_disable_users([user])

            with self._rdb_context():
                r.table("users_migrations").get_all(
                    user["id"], index="origin_user"
                ).filter({"status": MigrationsStatusEnum.exported.value}).delete().run(
                    self._rdb_connection
                )


class RecycleBinGroup(RecycleBin):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="group", user_id=user_id)

    # TODO: When removing a group check if there's any dependant recycle bin entry
    def add(self, group_id):
        # Delete group
        with self._rdb_context():
            group = r.table("groups").get(group_id).run(self._rdb_connection)
        if group is None:
            raise Error(
                "not_found",
                f"Group {group_id} not found",
                description_code="group_not_found",
            )
        self.add_group(group)
        if not self.item_name:
            self._add_item_name(group["name"])
        super()._add_owner(self.agent_id)
        with self._rdb_context():
            r.table("groups").get(group_id).delete().run(self._rdb_connection)
        return self._set_data(self.id)

    def add_group(self, group):
        with self._rdb_context():
            desktops_ids = list(
                r.table("domains")
                .get_all(["desktop", group["id"]], index="kind_group")
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        CommonHelpers.desktops_stop(desktops_ids, 5)
        # Delete desktops
        with self._rdb_context():
            desktops = list(
                r.table("domains")
                .get_all(["desktop", group["id"]], index="kind_group")
                .run(self._rdb_connection)
            )
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        rcb_desktop.add_desktops(desktops)
        with self._rdb_context():
            r.table("domains").get_all(
                ["desktop", group["id"]], index="kind_group"
            ).delete().run(self._rdb_connection)
        # Delete templates
        with self._rdb_context():
            templates_ids = (
                r.table("domains")
                .get_all(["template", group["id"]], index="kind_group")["id"]
                .run(self._rdb_connection)
            )
        rcb_template = RecycleBinTemplate(id=self.id, user_id=self.agent_id)
        for template_id in templates_ids:
            rcb_template.add(template_id)
        with self._rdb_context():
            r.table("domains").get_all(
                ["template", group["id"]], index="kind_group"
            ).delete().run(self._rdb_connection)
        # Delete deployments
        with self._rdb_context():
            users = list(
                r.table("users")
                .get_all(group["id"], index="group")
                .run(self._rdb_connection)
            )
        users_ids = [user["id"] for user in users]
        with self._rdb_context():
            deployments = list(
                r.table("deployments")
                .get_all(r.args(users_ids), index="user")
                .run(self._rdb_connection)
            )
        rcb_deployments = RecycleBinDeployment(id=self.id, user_id=self.agent_id)
        rcb_deployments.add_deployments(deployments)

        # Remove the group from the migration exceptions table
        Helpers.delete_items_from_migration_exceptions(group["id"], "group")
        with self._rdb_context():
            r.table("deployments").get_all(
                r.args(users_ids), index="user"
            ).delete().run(self._rdb_connection)
            r.table("recycle_bin").get(self.id).update(
                {
                    "users": r.row["users"].add(users),
                    "groups": r.row["groups"].append(group),
                }
            ).run(self._rdb_connection)
            r.table("users").get_all(group["id"], index="group").delete().run(
                self._rdb_connection
            )
        # Remove the user from all the resources allowed field
        for table in [
            "deployments",
            "domains",
            "media",
            "interfaces",
            "videos",
            "reservables_vgpus",
            "boots",
            "graphics",
            "desktops_priority",
            "qos_net",
        ]:
            CommonHelpers.unassign_item_from_resource(group["id"], "groups", table)
        UserStorage.isard_user_storage_disable_groups([group])


class RecycleBinCategory(RecycleBin):
    def __init__(self, id=None, user_id=None):
        super().__init__(id, item_type="category", user_id=user_id)

    # TODO: When removing a group check if there's any dependant recycle bin entry
    def add(self, category_id):
        # Delete group
        with self._rdb_context():
            category = r.table("categories").get(category_id).run(self._rdb_connection)
        if category is None:
            raise Error(
                "not_found",
                f"Category {category_id} not found",
                description_code="category_not_found",
            )
        self.add_category(category)
        if not self.item_name:
            self._add_item_name(category["name"])
        super()._add_owner(self.agent_id)
        with self._rdb_context():
            r.table("categories").get(category_id).delete().run(self._rdb_connection)
        if Bastion.category_publishes_domains(category):
            Bastion.resync_category_domains_in_background()
        return self._set_data(self.id)

    def add_category(self, category):
        with self._rdb_context():
            desktops_ids = list(
                r.table("domains")
                .get_all(["desktop", category["id"]], index="kind_category")
                .pluck("id")["id"]
                .run(self._rdb_connection)
            )
        CommonHelpers.desktops_stop(desktops_ids, 5)
        # Delete desktops
        with self._rdb_context():
            desktops = list(
                r.table("domains")
                .get_all(["desktop", category["id"]], index="kind_category")
                .run(self._rdb_connection)
            )
        rcb_desktop = RecycleBinDesktop(id=self.id, user_id=self.agent_id)
        rcb_desktop.add_desktops(desktops)
        with self._rdb_context():
            r.table("domains").get_all(
                ["desktop", category["id"]], index="kind_category"
            ).delete().run(self._rdb_connection)
        # Delete templates
        with self._rdb_context():
            templates_ids = (
                r.table("domains")
                .get_all(["template", category["id"]], index="kind_category")["id"]
                .run(self._rdb_connection)
            )
        rcb_template = RecycleBinTemplate(id=self.id, user_id=self.agent_id)
        for template_id in templates_ids:
            rcb_template.add(template_id)
        with self._rdb_context():
            r.table("domains").get_all(
                ["template", category["id"]], index="kind_category"
            ).delete().run(self._rdb_connection)
        # Delete deployments
        with self._rdb_context():
            users = list(
                r.table("users")
                .get_all(category["id"], index="category")
                .run(self._rdb_connection)
            )
        users_ids = [user["id"] for user in users]
        with self._rdb_context():
            deployments = list(
                r.table("deployments")
                .get_all(r.args(users_ids), index="user")
                .run(self._rdb_connection)
            )
        rcb_deployments = RecycleBinDeployment(id=self.id, user_id=self.agent_id)
        rcb_deployments.add_deployments(deployments)

        # Remove the category from the migration exceptions table
        Helpers.delete_items_from_migration_exceptions(category["id"], "category")
        with self._rdb_context():
            r.table("deployments").get_all(
                r.args(users_ids), index="user"
            ).delete().run(self._rdb_connection)
            groups = list(
                r.table("groups")
                .get_all(category["id"], index="parent_category")
                .run(self._rdb_connection)
            )
            r.table("recycle_bin").get(self.id).update(
                {
                    "users": r.row["users"].add(users),
                    "groups": r.row["groups"].add(groups),
                    "categories": r.row["categories"].append(category),
                }
            ).run(self._rdb_connection)
            r.table("users").get_all(category["id"], index="category").delete().run(
                self._rdb_connection
            )
            r.table("groups").get_all(
                category["id"], index="parent_category"
            ).delete().run(self._rdb_connection)
        # Remove the user from all the resources allowed field
        for table in [
            "deployments",
            "domains",
            "media",
            "interfaces",
            "videos",
            "reservables_vgpus",
            "boots",
            "graphics",
            "desktops_priority",
            "qos_net",
        ]:
            for group in groups:
                CommonHelpers.unassign_item_from_resource(group["id"], "groups", table)
            CommonHelpers.unassign_item_from_resource(
                category["id"], "categories", table
            )
        UserStorage.isard_user_storage_disable_categories([category])
