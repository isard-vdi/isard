import copy
import logging as log
import traceback
from time import time

from cachetools import cached
from cachetools.keys import hashkey
from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.default_storage_pool import DEFAULT_STORAGE_POOL_ID
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from rethinkdb import r
from rethinkdb.errors import ReqlNonExistenceError

_get_cached_desktops_priority_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=60
)
_get_cached_unused_item_timeout_by_op_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=5, ttl=60)
)
_get_cached_frontend_mode_rules_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=5, ttl=60
)
_get_cached_deployment_desktops_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=10, ttl=1
)
_get_cached_users_migrations_exceptions_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=1, ttl=60)
)
_get_cached_hypervisors_online_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=64, ttl=10
)
_get_cached_default_storage_pool_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=1, ttl=3600
)
_get_cached_enabled_storage_pools_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=10, ttl=10
)
_get_cached_enabled_virt_pools_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=10, ttl=10
)
_get_cached_available_category_storage_pool_id_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=200, ttl=10)
)


class Caches(RethinkSharedConnection):
    cache = SynchronizedTTLCache(maxsize=5000, ttl=10)

    @classmethod
    def get_document(cls, table, item_id, keys=None, invalidate=False, required=False):
        """Cached read; ``required=True`` makes a missing document a not_found."""
        if keys is None:
            keys = []
        try:
            if invalidate:
                cls.invalidate_cache(table, item_id)
        except Exception as e:
            log.warning(
                "Caches.get_document(%s, %s): cache invalidation failed: %s",
                table,
                item_id,
                e,
            )
        try:
            time_start = time()
            data = cls.get_cached(table, item_id)
        except ReqlNonExistenceError:
            # raise Error(
            #     "not_found",
            #     f"Document {table} {item_id} not found",
            #     traceback.format_exc(),
            #     description_code="not_found",
            # )
            raise ValueError(f"Document {table} {item_id} not found")
        if data is None:
            log.debug(
                f"get_document: {table} {item_id} in {time() - time_start:.2f} seconds. Document not found. {cls.show_cache_occupancy()}"
            )
            if required:
                raise Error(
                    "not_found",
                    f"Document {table} {item_id} not found",
                    description_code="not_found",
                )
            return None
        if len(keys) == 0:
            log.debug(
                f"get_document: {table} {item_id} in {time() - time_start:.2f} seconds. Document full. {cls.show_cache_occupancy()}"
            )
            return copy.deepcopy(data)
        if len(keys) == 1:
            log.debug(
                f"get_document: {table} {item_id} in {time() - time_start:.2f} seconds. Key {keys}. {cls.show_cache_occupancy()}"
            )
            return copy.deepcopy(data.get(keys[0], None))
        log.debug(
            f"get_document: {table} {item_id} in {time() - time_start:.2f} seconds. Keys {keys}. {cls.show_cache_occupancy()}"
        )
        data_keys = {key: data[key] for key in keys if key in data}
        return copy.deepcopy(data_keys)
        # return (
        #     {key: data[key] for key in keys if key in data}.copy()
        #     if data is not None
        #     else {}
        # )

    @classmethod
    @cached(cache=cache)
    def get_cached(cls, table, item_id):
        try:
            with cls._rdb_context():
                data = (
                    r.table(table)
                    .get(item_id)
                    .without(["password", "api_key"])
                    .run(cls._rdb_connection)
                )
            return data
        except ReqlNonExistenceError:
            return None

    @classmethod
    def invalidate_caches(cls, table, item_ids: list):
        for item_id in item_ids:
            cls.invalidate_cache(table, item_id)

    @classmethod
    def invalidate_cache(cls, table, item_id):
        # ``get_cached`` is ``@cached`` over a ``@classmethod``, so cachetools
        # keys the entry by ``hashkey(cls, table, item_id)`` (3 args). Using a
        # 2-tuple ``(table, item_id)`` here silently misses every entry and
        # leaves stale documents in cache for the full TTL.
        cls.cache.pop(hashkey(cls, table, item_id), None)

    @classmethod
    def show_cache_occupancy(cls):
        current_size = len(cls.cache)
        max_size = cls.cache.maxsize
        if current_size >= max_size:
            log.error(f"Cache occupancy full: {current_size}/{max_size}")
        return f"Cache occupancy: {current_size}/{max_size}"

    ## User with names

    @classmethod
    def get_cached_user_with_names(cls, user_id):
        user = cls.get_cached("users", user_id)
        if user is None:
            return None
        return dict(
            user,
            **{
                "role_name": cls.get_document("roles", user["role"], ["name"]),
                "category_name": cls.get_document(
                    "categories", user["category"], ["name"]
                ),
                "group_name": cls.get_document("groups", user["group"], ["name"]),
                "user_name": user["name"],
                "secondary_groups_names": [
                    cls.get_document("groups", group_id, ["name"])
                    for group_id in user["secondary_groups"]
                ],
                "secondary_groups_data": [
                    {
                        "id": group_id,
                        "name": cls.get_document("groups", group_id, ["name"])
                        or "[deleted]",
                    }
                    for group_id in user["secondary_groups"]
                ],
            },
        )

    ## Desktops priorities

    @classmethod
    @cached(cache=_get_cached_desktops_priority_cache)
    def get_cached_desktops_priority(cls):
        with cls._rdb_context():
            return list(
                r.table("desktops_priority")
                .order_by(r.desc("priority"))
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_cached_desktops_priority_cache(cls):
        _get_cached_desktops_priority_cache.clear()

    ## Config

    config_cache = SynchronizedTTLCache(maxsize=1, ttl=60)

    @classmethod
    @cached(config_cache)
    def get_config(cls):
        with cls._rdb_context():
            return r.table("config").get(1).run(cls._rdb_connection)

    @classmethod
    def clear_config_cache(cls):
        cls.config_cache.clear()

    ## Unused item timeout

    @classmethod
    @cached(cache=_get_cached_unused_item_timeout_by_op_cache)
    def get_cached_unused_item_timeout_by_op(cls, op):
        with cls._rdb_context():
            return list(
                r.table("unused_item_timeout")
                .filter({"op": op})
                .order_by(r.desc("priority"))
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_cached_unused_item_timeout_by_op_cache(cls):
        _get_cached_unused_item_timeout_by_op_cache.clear()

    ## Frontend mode rules

    @classmethod
    @cached(cache=_get_cached_frontend_mode_rules_cache)
    def get_cached_frontend_mode_rules(cls):
        # Imported here to avoid a circular import: models import Caches.
        from isardvdi_common.models.frontend_mode_rules import FrontendModeRules

        return FrontendModeRules.get_all_ordered_by_priority()

    @classmethod
    def clear_get_cached_frontend_mode_rules_cache(cls):
        _get_cached_frontend_mode_rules_cache.clear()

    ## Domains wg mac

    wg_mac_domain_cache = SynchronizedTTLCache(maxsize=50, ttl=200)
    wg_mac_live_statuses = ["Starting", "StartingDomainDisposable", "Started"]

    @classmethod
    def set_cached_domain_wg_mac(cls, domain_id, interfaces):
        wg_mac = next(
            (iface["mac"] for iface in interfaces if iface["id"] == "wireguard"),
            None,
        )
        if wg_mac is None:
            return None
        cls.wg_mac_domain_cache[wg_mac] = domain_id

    @classmethod
    def invalidate_cached_domain_wg_mac_by_domain_id(cls, domain_id):
        # Callers reacting to a desktop going down hold its id, not its MAC, so
        # this takes the id and drops every MAC mapped to it. The map holds at
        # most 50 entries, so the scan is cheap.
        with cls.wg_mac_domain_cache.lock:
            stale_macs = [
                mac
                for mac in cls.wg_mac_domain_cache
                if cls.wg_mac_domain_cache.get(mac) == domain_id
            ]
            for wg_mac in stale_macs:
                try:
                    del cls.wg_mac_domain_cache[wg_mac]
                except KeyError:
                    # The lock serialises writers but does not stop the clock:
                    # an entry can reach its TTL between the scan and the
                    # delete, and cachetools raises KeyError when deleting an
                    # already-expired entry after unlinking it. The mapping is
                    # gone either way, which is all this method promises.
                    pass

    @classmethod
    def get_domain_id_from_wg_mac(cls, wg_mac):
        if wg_mac in cls.wg_mac_domain_cache:
            return cls.wg_mac_domain_cache[wg_mac]
        # DB fallback: the cache may be cold if populated by a different
        # process (e.g. change-handler populates but apiv4 reads).
        with cls._rdb_context():
            results = list(
                r.table("domains")
                .get_all(wg_mac, index="wg_mac")
                .filter(
                    lambda d: r.expr(cls.wg_mac_live_statuses).contains(d["status"])
                )
                .pluck("id")
                .limit(1)
                .run(cls._rdb_connection)
            )
        if results:
            domain_id = results[0]["id"]
            cls.wg_mac_domain_cache[wg_mac] = domain_id
            return domain_id
        return None

    ## Deployment desktops

    @classmethod
    @cached(cache=_get_cached_deployment_desktops_cache)
    def get_cached_deployment_desktops(cls, deployment_id):
        with cls._rdb_context():
            deployment_desktops = list(
                r.table("domains")
                .get_all(deployment_id, index="tag")
                .run(cls._rdb_connection)
            )
        return deployment_desktops

    @classmethod
    def clear_get_cached_deployment_desktops_cache(cls):
        _get_cached_deployment_desktops_cache.clear()

    ### Users migrations exceptions

    @classmethod
    @cached(cache=_get_cached_users_migrations_exceptions_cache)
    def get_cached_users_migrations_exceptions(cls):
        with cls._rdb_context():
            data = list(r.table("users_migrations_exceptions").run(cls._rdb_connection))
        roles = [item["item_id"] for item in data if item["item_type"] == "roles"]
        categories = [
            item["item_id"] for item in data if item["item_type"] == "categories"
        ]
        groups = [item["item_id"] for item in data if item["item_type"] == "groups"]
        users = [item["item_id"] for item in data if item["item_type"] == "users"]
        return {
            "roles": roles,
            "categories": categories,
            "groups": groups,
            "users": users,
        }

    @classmethod
    def clear_get_cached_users_migrations_exceptions_cache(cls):
        _get_cached_users_migrations_exceptions_cache.clear()

    ## Hypervisors

    @classmethod
    @cached(cache=_get_cached_hypervisors_online_cache)
    def get_cached_hypervisors_online(cls):
        with cls._rdb_context():
            return list(
                r.table("hypervisors")
                .filter({"status": "Online", "enabled": True})
                .run(cls._rdb_connection)
            )

    @classmethod
    def clear_get_cached_hypervisors_online_cache(cls):
        _get_cached_hypervisors_online_cache.clear()

    ## Storage pools

    @classmethod
    @cached(cache=_get_cached_default_storage_pool_cache)
    def get_cached_default_storage_pool(cls):
        with cls._rdb_context():
            default_storage_pool = (
                r.table("storage_pool")
                .get(DEFAULT_STORAGE_POOL_ID)
                .run(cls._rdb_connection)
            )
        return default_storage_pool

    @classmethod
    def clear_get_cached_default_storage_pool_cache(cls):
        _get_cached_default_storage_pool_cache.clear()

    @classmethod
    @cached(cache=_get_cached_enabled_storage_pools_cache)
    def get_cached_enabled_storage_pools(cls):
        with cls._rdb_context():
            storage_pools = list(
                r.table("storage_pool")
                .filter(
                    {"enabled": True},
                )
                .run(cls._rdb_connection)
            )
        return storage_pools

    @classmethod
    def clear_get_cached_enabled_storage_pools_cache(cls):
        _get_cached_enabled_storage_pools_cache.clear()

    @classmethod
    @cached(cache=_get_cached_enabled_virt_pools_cache)
    def get_cached_enabled_virt_pools(cls):
        with cls._rdb_context():
            virt_pools = list(
                r.table("storage_pool")
                .filter(
                    {"enabled_virt": True},
                )
                .run(cls._rdb_connection)
            )
        # It can be done with this query filter when the enabled_virt is always there
        return virt_pools

    @classmethod
    def clear_get_cached_enabled_virt_pools_cache(cls):
        _get_cached_enabled_virt_pools_cache.clear()

    @classmethod
    @cached(cache=_get_cached_available_category_storage_pool_id_cache)
    def get_cached_available_category_storage_pool_id(cls, category_id):
        # Used for create actions where the category is not yet assigned to the domain
        with cls._rdb_context():
            storage_pools = list(
                r.table("storage_pool")
                .filter(lambda pool: pool["categories"].contains(category_id))
                .run(cls._rdb_connection)
            )
        from isardvdi_common.helpers.error_factory import Error

        if len(storage_pools) == 0:
            if DEFAULT_STORAGE_POOL_ID in [
                esp["id"] for esp in cls.get_cached_enabled_storage_pools()
            ]:
                return DEFAULT_STORAGE_POOL_ID
            raise Error(
                "precondition_required",
                f"Storage pool {DEFAULT_STORAGE_POOL_ID} is disabled so no storage pool available for category {category_id}",
                description_code="storage_pool_disabled",
            )
        if len(storage_pools) == 1:
            if storage_pools[0]["enabled"]:
                return storage_pools[0]["id"]
            raise Error(
                "precondition_required",
                f"Storage pool {storage_pools[0]['id']} is disabled",
                description_code="storage_pool_disabled",
            )
        raise Error(
            "internal_server",
            f"Multiple storage pools found for category {category_id}",
            description_code="multiple_storage_pools",
        )

    @classmethod
    def clear_get_cached_available_category_storage_pool_id_cache(cls):
        _get_cached_available_category_storage_pool_id_cache.clear()
