import copy
import re
import threading
import traceback

from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.bastion import Bastion
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.category_secrets import (
    redact_categories,
    redact_secret_keys,
)
from isardvdi_common.helpers.desktop_events import DesktopEvents
from isardvdi_common.helpers.helpers import Helpers
from isardvdi_common.helpers.rdp_security import (
    current_allowed_rdp_security,
    rdp_effective,
)
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from rethinkdb import r

# Process-wide cache for ``ApiAdmin.system_tables()``. The set of rdb
# tables only changes during schema migrations (a process restart event),
# so a single cached read per process is the correct cardinality.
# Without this cache, every admin-table HTTP request fires an extra
# ``r.table_list()`` round-trip — surfaced as a hot path by P2.1
# slow-query telemetry under load (90 calls / 21 s in the rev-13 sweep).
_system_tables_cache: list[str] | None = None
_system_tables_lock = threading.Lock()

# Process-wide TTL cache for unfiltered ``ApiAdmin.admin_table_list()``
# results. The dominant load-test slow query (rev-22 k6 VU=200 sweep)
# was ``r.table('users').without('password', 'password_history',
# 'api_key', 'photo', {'vpn': {'wireguard': 'keys'}})`` at 239 hits
# (47% of all rdb_query_slow lines): a 1711-row full-table scan
# repeated under burst by every concurrent admin-page request.
# Caching the unfiltered listing for 5 s collapses concurrent reads of
# the same query into a single rdb round-trip + cache hits, with no
# caller change and no async migration. Single-row reads (``id``
# provided) and caller-supplied merge callables (which may capture
# state) bypass — single-row reads are already cached by
# ``Caches.get_cached``. Writers (insert/update/delete) call
# ``clear_admin_table_list_cache(table)`` so the next listing returns
# fresh data without waiting for the TTL to expire.
_admin_table_list_cache: "SynchronizedTTLCache" = SynchronizedTTLCache(
    maxsize=64, ttl=5
)


# Blocklist for caller-controlled pluck on /admin/table — keeps
# secret fields (passwords, keys, credentials) out of field-projection
# requests. Follow-up: switch to a per-table allowlist.
_SENSITIVE_PLUCK_FIELDS_ANY_TABLE: frozenset = frozenset(
    {
        "password",
        "password_history",
        "password_reset_token",
        "password_last_updated",
        "api_key",
        "salt",
        "secret",
        "secrets",
        "token",
        "tokens",
        "private_key",
        "email_verification_token",
    }
)

_SENSITIVE_PLUCK_FIELDS_BY_TABLE: dict[str, frozenset] = {
    "users": frozenset({"vpn", "photo"}),
    "hypervisors": frozenset({"viewer", "keys", "ssh", "sshkeys"}),
    "domains": frozenset({"viewer"}),
    "categories": frozenset({"authentication"}),
    "config": frozenset({"*"}),  # deny pluck on the singleton entirely
}


def _pluck_field_names(pluck) -> list[str]:
    """Flatten a nested pluck arg into the set of leaf field names."""
    out: list[str] = []
    if pluck is None:
        return out
    if isinstance(pluck, str):
        return [pluck]
    if isinstance(pluck, (list, tuple, set, frozenset)):
        for item in pluck:
            out.extend(_pluck_field_names(item))
        return out
    if isinstance(pluck, dict):
        for k, v in pluck.items():
            out.append(k)
            out.extend(_pluck_field_names(v))
        return out
    # Anything else (numbers, None, weird objects) — return its repr
    # so the blocklist can still catch obvious patterns. Most won't
    # match; that's fine.
    return [str(pluck)]


_MANAGER_VISIBLE_FIELDS_BY_TABLE: dict[str, tuple] = {
    # Managers have no hypervisor views of their own: all they read is the
    # favourite hypervisor picker, so don't hand them the ssh user and
    # port, the viewer proxies and the rest of the node document.
    # Widening this needs the counters merge back in manager_table_list.
    "hypervisors": ("id", "hostname"),
}


def _validate_pluck_safe(table: str, pluck) -> None:
    """Raise Error('forbidden') if pluck targets blocklisted fields."""
    if pluck is None:
        return
    requested = set(_pluck_field_names(pluck))
    if not requested:
        return
    table_block = _SENSITIVE_PLUCK_FIELDS_BY_TABLE.get(table, frozenset())
    # ``"*"`` in the per-table block means deny pluck on this table
    # entirely (e.g. ``config``). Tables without a ``"*"`` entry are
    # only checked against the field-level intersection.
    if "*" in table_block:
        from isardvdi_common.helpers.error_factory import Error

        raise Error(
            "forbidden",
            f"pluck is not allowed on table '{table}'",
            description_code="not_enough_rights",
        )
    bad = requested & (_SENSITIVE_PLUCK_FIELDS_ANY_TABLE | table_block)
    if bad:
        from isardvdi_common.helpers.error_factory import Error

        raise Error(
            "forbidden",
            f"pluck rejected: sensitive field(s) requested on '{table}': "
            f"{sorted(bad)}",
            description_code="not_enough_rights",
        )


def _redact_table_result(table: str, result):
    """Reduce category secrets to ``_set`` flags whatever the projection."""
    if table == "categories":
        return redact_categories(result)
    if table in ("config", "secrets"):
        return redact_secret_keys(result)
    if table == "recycle_bin":
        rows = result if isinstance(result, list) else [result]
        for row in rows:
            if isinstance(row, dict) and row.get("categories"):
                row["categories"] = redact_categories(row["categories"])
    return result


def _admin_table_list_cache_seq_key(seq):
    """Render pluck/without args (list/tuple/dict/None) as a stable key.

    cachetools requires hashable keys; lists and dicts are not. The args
    are short (typically ≤ 20 field names), so ``repr()`` is the cheap
    safe default — identical-shape args produce identical keys.
    """
    if seq is None:
        return None
    return repr(seq)


_SERVER_TOKEN_CONDITIONS = {
    "AUTO": {"server": True, "server_autostart": True},
    "SERVER": {"server": True, "server_autostart": False},
    "-": {"server": False},
}


_SERVER_INDEXED_TOKENS = tuple(
    token
    for token, conditions in _SERVER_TOKEN_CONDITIONS.items()
    if conditions["server"] is True
)


def _equals_filter(field, value, negate=False):
    """ReQL predicate for ``doc[field] == value``, ``!=`` when negated.

    ``default(None)`` so documents missing the field survive a negation.
    """
    if negate:
        return lambda doc: doc[field].default(None) != value
    return lambda doc: doc[field].default(None) == value


def _server_token_filter(token):
    """Build the ReQL predicate matching a Server column token.

    ``default(False)`` maps both a missing field and a stored ``null`` to
    ``False``, mirroring the column renderer's fallback to ``-``.
    """
    conditions = _SERVER_TOKEN_CONDITIONS[token]

    def predicate(doc):
        expr = r.expr(True)
        for field, value in conditions.items():
            expr = expr.and_(doc[field].default(False).eq(value))
        return expr

    return predicate


class ApiAdmin(RethinkSharedConnection):

    @staticmethod
    def parse_media_data_merge():
        """_From api/libv2/api_admin.py parse_media_data_merge()_"""
        return lambda media: {
            "domains": r.table("domains")
            .get_all(media["id"], index="media_ids")
            .count(),
            "category_name": r.table("categories").get(media["category"])["name"],
            "group_name": r.table("groups").get(media["group"])["name"],
        }

    @staticmethod
    def parse_hypervisor_data_merge():
        """_From api/libv2/api_admin.py parse_hypervisor_data_merge()_"""
        return lambda hyper: {
            "gpus": r.table("vgpus").filter({"hyp_id": hyper["id"]}).count(),
            "desktops_started": r.table("domains")
            .get_all(hyper["id"], index="hyp_started")
            .count(),
        }

    @staticmethod
    def parse_deployment_data_merge():
        """_From api/libv2/api_admin.py parse_deployment_data_merge()_"""
        return lambda deploy: {
            "desktop_name": r.table("domains")
            .get_all(deploy["id"], index="tag")["name"][0]
            .default(False),
            "category_name": r.table("users")
            .get(deploy["user"])
            .merge(
                lambda user: {
                    "category_name": r.table("categories").get(user["category"])["name"]
                }
            )["category_name"]
            .default(False),
            "category": r.table("users")
            .get(deploy["user"])
            .merge(lambda user: {"category": user["category"]})["category"]
            .default(False),
            "group_name": r.table("users")
            .get(deploy["user"])
            .merge(
                lambda user: {
                    "group_name": r.table("groups").get(user["group"])["name"]
                }
            )["group_name"]
            .default(False),
            "user_name": r.table("users").get(deploy["user"])["name"].default(False),
            "co_owners_user_names": r.expr(deploy["co_owners"]).map(
                lambda co_owner: r.table("users").get(co_owner)["name"].default(False)
            ),
            "how_many_desktops": r.table("domains")
            .get_all(deploy["id"], index="tag")
            .count()
            .default(False),
            "how_many_desktops_started": r.table("domains")
            .get_all([deploy["id"], "Started"], index="tag_status")
            .count()
            .default(False),
            "last_access": r.table("domains")
            .get_all(deploy["id"], index="tag")
            .max("accessed")["accessed"]
            .default(False),
        }

    @classmethod
    def system_tables(cls):
        """Return the rdb table list, cached for the process lifetime.

        Schema migrations (the only event that changes which tables
        exist) imply a process restart. Within one process the result
        is invariant — call once, reuse forever. Use
        ``clear_system_tables_cache()`` after an explicit
        ``r.table_create``/``r.table_drop`` if a caller ever needs to
        invalidate without restarting.
        """
        global _system_tables_cache
        cached = _system_tables_cache
        if cached is not None:
            return cached
        with _system_tables_lock:
            if _system_tables_cache is None:
                with cls._rdb_context():
                    _system_tables_cache = r.table_list().run(cls._rdb_connection)
            return _system_tables_cache

    @classmethod
    def clear_system_tables_cache(cls) -> None:
        """Drop the cached table list.

        Call this after an explicit ``r.table_create`` /
        ``r.table_drop`` so the next ``system_tables()`` reads the
        fresh state. Production code rarely needs this — schema
        changes happen at process startup via the populate / upgrade
        scripts.
        """
        global _system_tables_cache
        with _system_tables_lock:
            _system_tables_cache = None

    @classmethod
    def _validate_table(cls, table):
        r"""_From api/libv2/validators.py \_validate_table()_"""
        from isardvdi_common.helpers.error_factory import Error

        if table not in cls.system_tables():
            raise Error(
                "not_found",
                "Table " + table + " does not exist.",
                traceback.format_exc(),
            )

    @classmethod
    def get_table_item(cls, table: str, item_id: str) -> dict | None:
        """Fetch a full row from ``table`` by id.

        Returns the row dict, or ``None`` if missing. Used by callers
        that need the whole row (e.g. for resource-unassignment fallback
        merging) rather than just specific fields.
        """
        cls._validate_table(table)
        with cls._rdb_context():
            return r.table(table).get(item_id).run(cls._rdb_connection)

    @classmethod
    def clear_admin_table_list_cache(cls, table: str | None = None) -> None:
        """Drop cached ``admin_table_list`` results.

        Called by table-write entry points (``insert_table_item`` /
        ``update_table_item`` / ``delete_table_item``) so a follow-up
        admin listing returns fresh data without waiting for the 5 s
        TTL to expire. Pass ``table=None`` to clear all entries; pass
        a table name to drop only that table's cache lines.
        """
        if table is None:
            _admin_table_list_cache.clear()
            return
        keys_to_drop = [k for k in list(_admin_table_list_cache) if k[0] == table]
        for k in keys_to_drop:
            _admin_table_list_cache.pop(k, None)

    @classmethod
    def insert_table_item(cls, table: str, data: dict) -> None:
        """Insert a row into ``table``.

        Raises ``conflict`` if ``data["id"]`` already exists, or
        ``internal_server`` if the insert returns ``inserted == 0``.
        Caller is responsible for validating ``data["id"]`` is present
        and for any sanitization.
        """
        from isardvdi_common.helpers.error_factory import Error

        cls._validate_table(table)
        with cls._rdb_context():
            existing = r.table(table).get(data["id"]).run(cls._rdb_connection)
            if existing is not None:
                raise Error(
                    "conflict",
                    "Id " + data["id"] + " already exists in table " + table,
                )
            result = r.table(table).insert(data).run(cls._rdb_connection)
            if not result.get("inserted"):
                raise Error(
                    "internal_server",
                    "Insert into " + table + " returned inserted=0",
                    traceback.format_exc(),
                )
        cls.clear_admin_table_list_cache(table)
        if table == "categories" and Bastion.category_publishes_domains(data):
            Bastion.resync_category_domains_in_background()

    @classmethod
    def update_table_item(cls, table: str, data: dict) -> None:
        """Update a row in ``table`` by ``data["id"]``.

        No-op if the id doesn't exist (rethinkdb's ``get(id).update(...)``
        returns silently). Caller is responsible for validating ``id`` is
        present and for any sanitization.
        """
        cls._validate_table(table)
        if table == "users":
            from isardvdi_common.lib.users.users.user import UsersProcessed

            UsersProcessed.check_default_admin_update(data["id"], data)
        before = None
        if table == "categories":
            with cls._rdb_context():
                before = r.table(table).get(data["id"]).run(cls._rdb_connection)
        with cls._rdb_context():
            r.table(table).get(data["id"]).update(data).run(cls._rdb_connection)
        cls.clear_admin_table_list_cache(table)
        if table == "categories":
            with cls._rdb_context():
                after = r.table(table).get(data["id"]).run(cls._rdb_connection)
            if Bastion.category_publishes_domains(
                before
            ) or Bastion.category_publishes_domains(after):
                Bastion.resync_category_domains_in_background()

    @classmethod
    def delete_table_item(cls, table: str, item_id: str) -> None:
        """Delete a row from ``table`` by id.

        Raises ``not_found`` if the row doesn't exist, or
        ``internal_server`` if the delete returns ``deleted == 0``.
        Caller is responsible for any pre-delete cleanup (e.g.
        unassigning the resource from desktops/deployments).
        """
        from isardvdi_common.helpers.error_factory import Error
        from isardvdi_common.lib.users.users.user import DEFAULT_ADMIN_ID

        cls._validate_table(table)
        # The default admin, and the category and group it belongs to.
        if (table, item_id) in (
            ("users", DEFAULT_ADMIN_ID),
            ("categories", "default"),
            ("groups", "default-default"),
        ):
            raise Error(
                "forbidden",
                "Can not delete " + str(item_id) + " from " + table,
                description_code="default_admin_protected",
            )
        with cls._rdb_context():
            item = r.table(table).get(item_id).run(cls._rdb_connection)
            if not item:
                raise Error(
                    "not_found",
                    "Item " + str(item_id) + " not found",
                    description_code="not_found",
                )
            result = r.table(table).get(item_id).delete().run(cls._rdb_connection)
            if not result.get("deleted"):
                raise Error(
                    "internal_server",
                    "Delete of " + str(item_id) + " returned deleted=0",
                    traceback.format_exc(),
                    description_code="generic_error",
                )
        cls.clear_admin_table_list_cache(table)
        if table == "categories" and Bastion.category_publishes_domains(item):
            Bastion.resync_category_domains_in_background()

    @classmethod
    def admin_table_list(
        cls,
        table,
        order_by=None,
        pluck=None,
        without=None,
        id=None,
        index=None,
        merge=None,
    ):
        """_From api/libv2/api_admin.py admin_table_list()_

        Fetches a list of items from a table in the database. To be used by admin users.

        Parses the returned data to include additional information
        """
        # Check if table exists

        cls._validate_table(table)

        # Reject pluck requests for sensitive fields
        _validate_pluck_safe(table, pluck)

        # 5 s TTL cache for unfiltered + no-merge calls. Single-row
        # reads (``id`` provided) bypass — they are already covered by
        # ``Caches.get_cached``. Caller-supplied merge callables bypass
        # because the lambda may capture call-site state we can't
        # safely hash. ``copy.deepcopy`` on hit + miss prevents callers
        # from mutating the cached value (the legacy admin code is not
        # consistently read-only on the returned list).
        cache_key = None
        if id is None and merge is None:
            cache_key = (
                table,
                order_by,
                _admin_table_list_cache_seq_key(pluck),
                _admin_table_list_cache_seq_key(without),
                index,
            )
            cached_val = _admin_table_list_cache.get(cache_key)
            if cached_val is not None:
                return copy.deepcopy(cached_val)

        query = r.table(table)

        ## Apply secondary index or primary key, if any is provided

        if id and not index:
            query = query.get(id)
        elif id and index:
            query = query.get_all(id, index=index)

        ## Add merge data

        if table == "users":
            query = query.without(
                "password",
                "password_history",
                "password_reset_token",
                "email_verification_token",
                "api_key",
                "photo",
                {"vpn": {"wireguard": "keys"}},
            )

        if table == "media":
            query = query.merge(cls.parse_media_data_merge())

        if table == "hypervisors":
            query = query.merge(cls.parse_hypervisor_data_merge())

        if table == "deployments":
            query = query.merge(cls.parse_deployment_data_merge()).default(False)

        if table == "bookings_priority":
            query = query.merge(
                lambda priority: {
                    "role_names": r.table("roles")
                    .get_all(
                        r.args(
                            r.branch(
                                (priority["allowed"]["roles"] != False),
                                priority["allowed"]["roles"],
                                [],
                            )
                        )
                    )["name"]
                    .coerce_to("array"),
                    "category_names": r.table("categories")
                    .get_all(
                        r.args(
                            r.branch(
                                (priority["allowed"]["categories"] != False),
                                priority["allowed"]["categories"],
                                [],
                            )
                        )
                    )["name"]
                    .coerce_to("array"),
                    "group_names": r.table("groups")
                    .get_all(
                        r.args(
                            r.branch(
                                (priority["allowed"]["groups"] != False),
                                priority["allowed"]["groups"],
                                [],
                            )
                        )
                    )["name"]
                    .coerce_to("array"),
                    "user_names": r.table("users")
                    .get_all(
                        r.args(
                            r.branch(
                                (priority["allowed"]["users"] != False),
                                priority["allowed"]["users"],
                                [],
                            )
                        )
                    )["name"]
                    .coerce_to("array"),
                }
            )

        # Apply pluck, order_by or without

        if pluck:
            query = query.pluck(pluck)

        if order_by:
            query = query.order_by(order_by)

        if without:
            query = query.without(without)

        # Return the result

        if id and not index:
            with cls._rdb_context():
                # Single-row read; bypasses the cache (id is set)
                return _redact_table_result(table, query.run(cls._rdb_connection))
        with cls._rdb_context():
            result = _redact_table_result(table, list(query.run(cls._rdb_connection)))
        if cache_key is not None:
            _admin_table_list_cache[cache_key] = copy.deepcopy(result)
        return result

    @staticmethod
    def check_category_allowed_table(table):
        """_From api/libv2/api_admin.py check_category_allowed_table()_"""
        from isardvdi_common.helpers.error_factory import Error

        allowed_tables = [
            "users",
            "groups",
            "deployments",
            "media",
            "domains",
            "hypervisors",
            "virt_install",
            "categories",
        ]

        if table not in allowed_tables:
            raise Error(
                "forbidden",
                "Table not allowed to be listed by manager",
                traceback.format_exc(),
            )

    @staticmethod
    def get_category_limited_tables():
        """_From api/libv2/api_admin.py get_category_limited_tables()_"""
        return ["users", "groups", "deployments", "media", "domains"]

    @classmethod
    def manager_table_list(
        cls,
        table,
        category,
        order_by=None,
        pluck=None,
        without=None,
        id=None,
        index=None,
        merge=None,
    ):
        """_From api/libv2/api_admin.py manager_table_list()_

        Fetches a list of items from a table in the database. To be used by manager users.

        Filters the items by the category of the manager.

        Is limited by the table the manager is allowed to access.

        Parses the returned data to include additional information
        """

        # Define allowed tables for manager and category limited tables

        cls.check_category_allowed_table(table)

        # Reject pluck requests for sensitive fields
        _validate_pluck_safe(table, pluck)
        visible_fields = _MANAGER_VISIBLE_FIELDS_BY_TABLE.get(table)
        CATEGORY_LIMITED_TABLES = cls.get_category_limited_tables()
        query = r.table(table)

        ## Apply secondary index or primary key, if any is provided

        if table == "categories":
            query = query.get(category)
        elif id and not index:
            query = query.get(id)
        elif id and index:
            query = query.get_all(id, index=index)

        ## Check category limited tables

        if not id and not index and table in CATEGORY_LIMITED_TABLES:
            if table == "groups":
                query = query.get_all(category, index="parent_category")
            elif (
                table != "deployments"
            ):  ## deployment table does not have category index
                query = query.get_all(category, index="category")

        elif not id and index and table in CATEGORY_LIMITED_TABLES:
            if table == "groups":
                query = query.filter({"parent_category": category})
            elif (
                table != "deployments"
            ):  ## deployments do not have category field in the database
                query = query.filter({"category": category})

        ## Add merge data

        if table == "users":
            query = query.without(
                "password",
                "password_history",
                "password_reset_token",
                "email_verification_token",
                "api_key",
                "photo",
                {"vpn": {"wireguard": "keys"}},
            )

        if table == "media":
            query = query.merge(cls.parse_media_data_merge())

        if table == "deployments":
            query = (
                query.merge(cls.parse_deployment_data_merge())
                .filter({"category": category})
                .default(False)
            )

        # Apply pluck, order_by or without

        check_item_category = id and not index and table in CATEGORY_LIMITED_TABLES
        requested_fields = set(_pluck_field_names(pluck))
        if visible_fields:
            pluck = [f for f in visible_fields if f in requested_fields] or list(
                visible_fields
            )

        added_fields = []
        if pluck:
            if check_item_category:
                # The check below reads the category off the item, so ask
                # for it even when the caller didn't
                added_fields = [
                    f
                    for f in ("category", "parent_category")
                    if f not in requested_fields
                ]
                query = query.pluck(pluck, *added_fields)
            else:
                query = query.pluck(pluck)

        if order_by:
            query = query.order_by(order_by)

        if without:
            query = query.without(without)

        # Return the result

        if id and not index:
            from isardvdi_common.helpers.error_factory import Error

            with cls._rdb_context():
                item = query.run(cls._rdb_connection)
            if check_item_category:
                item_category = item.get("category") or item.get("parent_category")
                if item_category != category:
                    raise Error(
                        "forbidden",
                        "Not enough access rights to access this item",
                        traceback.format_exc(),
                    )
                for field in added_fields:
                    item.pop(field, None)

            return _redact_table_result(table, item)
        else:
            with cls._rdb_context():
                return _redact_table_result(table, list(query.run(cls._rdb_connection)))

    @classmethod
    def DesktopViewerData(cls, desktop_id):
        """_From api/libv2/api_admin.py ApiAdmin.DesktopViewerData()_

        Returns ``None`` if the desktop doesn't exist so the caller can
        translate that into a typed 404 instead of a generic 500. Wrapping
        with ``.default(None)`` before ``.pluck()`` keeps the query
        single-roundtrip.
        """
        with cls._rdb_context():
            desktop = (
                r.table("domains")
                .get(desktop_id)
                .default(None)
                .run(cls._rdb_connection)
            )
        if desktop is None:
            return None
        return {
            "guest_properties": desktop.get("guest_properties"),
            "create_dict": {
                "hardware": {
                    "interfaces": [
                        i["id"] if isinstance(i, dict) else i
                        for i in (
                            desktop.get("create_dict", {})
                            .get("hardware", {})
                            .get("interfaces", [])
                        )
                    ]
                },
                **{
                    k: v
                    for k, v in (desktop.get("create_dict") or {}).items()
                    if k != "hardware"
                },
            },
            "viewer": {
                "guest_ip": (desktop.get("viewer") or {}).get("guest_ip"),
                # RDP verification state and how the last RDP connection ended:
                # fixed words only, no credentials (see the vpn rdp checks).
                "rdp": rdp_effective(
                    (desktop.get("viewer") or {}).get("rdp"),
                    current_allowed_rdp_security(),
                ),
                "rdp_last": (desktop.get("viewer") or {}).get("rdp_last"),
            },
        }

    @classmethod
    def DesktopDetailsData(cls, desktop_id):
        """_From api/libv2/api_admin.py ApiAdmin.DesktopDetailsData()_

        Returns ``None`` for missing desktops (see DesktopViewerData).
        """
        with cls._rdb_context():
            desktop = (
                r.table("domains")
                .get(desktop_id)
                .default(None)
                .run(cls._rdb_connection)
            )
        if desktop is None:
            return None
        return {
            "detail": desktop.get("detail"),
            "description": desktop.get("description"),
        }

    @classmethod
    def list_desktops(cls, categories=None, bastion=True, placement=True):
        """_From api/libv2/api_admin.py ApiAdmin.ListDesktops()_

        ``placement`` pulls the hypervisor the desktop runs on and the one
        it is pinned to; callers serving non-admin roles leave it out.
        """
        query = r.table("categories")
        if categories:
            query = query.get_all(r.args(categories))
        query = query.eq_join("id", r.table("groups"), index="parent_category")
        query = query.map(
            lambda doc: {
                "group_id": doc["right"]["id"],
                "group_name": doc["right"]["name"],
                "category_id": doc["left"]["id"],
                "category_name": doc["left"]["name"],
            }
        )
        query = query.eq_join("group_id", r.table("domains"), index="group").filter(
            {"right": {"kind": "desktop"}}
        )
        query = query.merge(
            lambda doc: {
                "right": r.table("users")
                .get(doc["right"]["user"])
                .pluck("role", "name")
                .merge(lambda user: {"user_name": user["name"], "role": user["role"]})
                .without("name")
            }
        )

        query = query.pluck(
            {
                "right": [
                    "id",
                    {
                        "create_dict": {
                            "reservables": True,
                            "hardware": {"vcpus": True, "memory": True},
                        }
                    },
                    {"image": {"url": True}},
                    "kind",
                    "server",
                    "name",
                    "status",
                    "user",
                    "user_name",
                    "group",
                    "accessed",
                    "favourite_hyp",
                    "booking_id",
                    "role",
                    "persistent",
                    "current_action",
                    "server_autostart",
                ]
                + (["hyp_started", "forced_hyp"] if placement else []),
                "left": ["group_name", "category_name"],
            }
        ).zip()

        if bastion:
            query = query.merge(
                lambda doc: {
                    "bastion": r.branch(
                        r.table("targets")
                        .get_all(doc["id"], index="desktop_id")
                        .is_empty(),
                        None,
                        r.table("targets")
                        .get_all(doc["id"], index="desktop_id")
                        .pluck("id", "domains", "http", "ssh")
                        .nth(0),
                    ),
                }
            )

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def list_desktops_with_filters(
        cls, categories=None, filters=None, bastion=True, placement=True, negated=None
    ):
        """
        Smart index selection based on provided filters.

        ``negated`` holds the ``filters`` keys using the ``is not``
        operator: no index serves a ``!=``, so they are post-filters.

        Index priority (composite indexes preferred):
        1. status + category → kind_status_category
        2. status + user → kind_status_user
        3. status + group → kind_status_group
        4. status alone → kind_status
        5. category alone → category
        6. group alone → group
        7. user alone → user
        8. hyp_started alone → hyp_started
        9. server alone → server (pre-narrowing only, always re-checked below)
        10. fallback → kind

        _From api/libv2/api_admin.py ApiAdmin.ListDesktopsWithFilters()_
        """
        filters = filters or {}

        # Fast path: fetch specific domain IDs
        domain_ids = filters.get("domain_ids")
        if domain_ids:
            query = r.table("domains").get_all(r.args(domain_ids))
            return cls._apply_domain_joins_and_pluck(query, bastion, placement)

        query = r.table("domains")
        used_filters = set()
        negated = set(negated or ())

        def indexable(field):
            return None if field in negated else filters.get(field)

        status = indexable("status")
        category = categories[0] if categories and len(categories) == 1 else None
        user_filter = indexable("user")
        group_filter = indexable("group")

        # Select the most selective index for the available filters
        if status and category:
            query = query.get_all(
                ["desktop", status, category], index="kind_status_category"
            )
            used_filters.update(["status", "category"])
        elif status and user_filter:
            query = query.get_all(
                ["desktop", status, user_filter], index="kind_status_user"
            )
            used_filters.update(["status", "user"])
        elif status and group_filter:
            query = query.get_all(
                ["desktop", status, group_filter], index="kind_status_group"
            )
            used_filters.update(["status", "group"])
        elif status:
            query = query.get_all(["desktop", status], index="kind_status")
            used_filters.add("status")
        elif category:
            query = query.get_all(category, index="category").filter(
                lambda d: d["kind"] == "desktop"
            )
            used_filters.add("category")
        elif group_filter:
            query = query.get_all(group_filter, index="group").filter(
                lambda d: d["kind"] == "desktop"
            )
            used_filters.add("group")
        elif user_filter:
            query = query.get_all(user_filter, index="user").filter(
                lambda d: d["kind"] == "desktop"
            )
            used_filters.add("user")
        elif indexable("hyp_started"):
            query = query.get_all(filters["hyp_started"], index="hyp_started").filter(
                lambda d: d["kind"] == "desktop"
            )
            used_filters.add("hyp_started")
        elif indexable("server") in _SERVER_INDEXED_TOKENS:
            query = query.get_all(True, index="server").filter(
                lambda d: d["kind"] == "desktop"
            )
        else:
            query = query.get_all("desktop", index="kind")

        # Apply remaining filters not covered by the primary index
        if categories and len(categories) > 1 and "category" not in used_filters:
            query = query.filter(lambda d: r.expr(categories).contains(d["category"]))
        for field in ("status", "hyp_started", "user", "group"):
            if field in filters and field not in used_filters:
                query = query.filter(
                    _equals_filter(field, filters[field], field in negated)
                )
        if "server" in filters:
            server_predicate = _server_token_filter(filters["server"])
            query = query.filter(
                (lambda d: server_predicate(d).not_())
                if "server" in negated
                else server_predicate
            )
        if filters.get("name"):
            names = filters["name"]
            names = [names] if isinstance(names, str) else names
            if "name" in negated:
                query = query.filter(lambda d: r.expr(names).contains(d["name"]).not_())
            else:
                query = query.filter(lambda d: r.expr(names).contains(d["name"]))

        return cls._apply_domain_joins_and_pluck(query, bastion, placement)

    @classmethod
    def _apply_domain_joins_and_pluck(cls, query, bastion=True, placement=True):
        """Apply the standard joins + pluck (and optional bastion merge), then run.

        _From api/libv2/api_admin.py ApiAdmin._apply_domain_joins_and_pluck()_
        """
        query = query.eq_join("group", r.table("groups")).map(
            lambda doc: doc["left"].merge(
                {
                    "group_name": doc["right"]["name"],
                    "category_id": doc["right"]["parent_category"],
                }
            )
        )
        query = query.eq_join("category_id", r.table("categories")).map(
            lambda doc: doc["left"].merge({"category_name": doc["right"]["name"]})
        )
        query = query.eq_join("user", r.table("users")).map(
            lambda doc: doc["left"].merge(
                {"user_name": doc["right"]["name"], "role": doc["right"]["role"]}
            )
        )

        query = query.pluck(
            [
                "id",
                {
                    "create_dict": {
                        "reservables": True,
                        "hardware": {"vcpus": True, "memory": True},
                    }
                },
                {"image": {"url": True}},
                "kind",
                "server",
                "name",
                "status",
                "user",
                "user_name",
                "accessed",
                "favourite_hyp",
                "booking_id",
                "role",
                "persistent",
                "current_action",
                "server_autostart",
                "group",
                "group_name",
                "category_name",
            ]
            + (["hyp_started", "forced_hyp"] if placement else [])
        )

        if bastion:
            query = query.merge(
                lambda doc: {
                    "bastion": r.branch(
                        r.table("targets")
                        .get_all(doc["id"], index="desktop_id")
                        .is_empty(),
                        None,
                        r.table("targets")
                        .get_all(doc["id"], index="desktop_id")
                        .pluck("id", "domains", "http", "ssh")
                        .nth(0),
                    ),
                }
            )

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def GetTemplate(cls, template_id):
        """_From api/libv2/api_admin.py ApiAdmin.GetTemplate()_"""
        try:
            with cls._rdb_context():
                return (
                    r.table("domains")
                    .get(template_id)
                    .pluck(
                        "id",
                        "icon",
                        "image",
                        "hyp_started",
                        "name",
                        "kind",
                        "description",
                        "username",
                        "category",
                        "group",
                        "enabled",
                        "derivates",
                        "accessed",
                        "detail",
                        {
                            "create_dict": {
                                "hardware": {
                                    "video": True,
                                    "vcpus": True,
                                    "memory": True,
                                    "interfaces": True,
                                    "graphics": True,
                                    "videos": True,
                                    "boot_order": True,
                                    "forced_hyp": True,
                                    "favourite_hyp": True,
                                },
                                "origin": True,
                                "reservables": True,
                            }
                        },
                    )
                    .merge(
                        lambda domain: {
                            "derivates": r.db("isard")
                            .table("domains")
                            .get_all(template_id, index="parents")
                            .count()
                            .add(
                                r.db("isard")
                                .table("deployments")
                                .get_all(template_id, index="template")
                                .count()
                            ),
                            "category_name": r.table("categories")
                            .get(domain["category"])["name"]
                            .default(False),
                            "group_name": r.table("groups")
                            .get(domain["group"])["name"]
                            .default(False),
                            "interfaces": domain["create_dict"]["hardware"][
                                "interfaces"
                            ].keys(),
                        }
                    )
                    .run(cls._rdb_connection)
                )
        except Exception:
            from isardvdi_common.helpers.error_factory import Error

            raise Error(
                "internal_server",
                "Internal server error ",
                traceback.format_exc(),
            )

    @classmethod
    def list_templates(cls, category=None, placement=True):
        """_From api/libv2/api_admin.py ApiAdmin.ListTemplates()_

        ``placement`` pulls the hypervisor the template is pinned to;
        callers serving non-admin roles leave it out.
        """
        if not category:
            query = r.table("domains").get_all("template", index="kind")
        else:
            query = r.table("domains").get_all(
                ["template", category], index="kind_category"
            )

        query = (
            query.eq_join("group", r.table("groups"))
            .map(
                lambda template: template["left"]
                .merge(
                    {
                        "group_id": template["right"]["id"],
                        "group_name": template["right"]["name"],
                        "category_id": template["right"]["parent_category"],
                    }
                )
                .without("right")
            )
            .eq_join("category_id", r.table("categories"))
            .map(
                lambda template: template["left"]
                .merge(
                    {
                        "category_name": template["right"]["name"],
                    }
                )
                .without("right")
            )
            .eq_join("user", r.table("users"))
            .map(
                lambda template: template["left"].merge(
                    {"user_name": template["right"]["name"]}
                )
            )
            .pluck(
                [
                    "id",
                    "icon",
                    "image",
                    "name",
                    "kind",
                    "description",
                    "user_name",
                    "enabled",
                    "accessed",
                    "detail",
                    {
                        "create_dict": {
                            "origin": True,
                            "reservables": True,
                        }
                    },
                    "favourite_hyp",
                    "category",
                    "group_name",
                    "category_name",
                ]
                + (["forced_hyp"] if placement else [])
            )
            .merge(
                lambda domain: {
                    "derivates": r.table("domains")
                    .get_all(domain["id"], index="parents")
                    .distinct()
                    .count()
                    .add(
                        r.table("deployments")
                        .get_all(domain["id"], index="template")
                        .count()
                    )
                }
            )
        )
        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def domains_status_minimal(cls, status):
        """_From api/libv2/api_admin.py ApiAdmin.domains_status_minimal()_"""
        with cls._rdb_context():
            return list(
                r.table("domains")
                .get_all(["desktop", status], index="kind_status")
                .pluck(
                    "id",
                    "name",
                    "accessed",
                )
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_domain_storage(cls, domain_id):
        """_From api/libv2/api_admin.py ApiAdmin.get_domain_storage()_

        Returns ``[]`` for missing domains so the caller can translate
        the empty list into a typed 404 instead of crashing on a
        ``pluck on null`` ReqlNonExistenceError.
        """
        with cls._rdb_context():
            desktop = (
                r.table("domains").get(domain_id).default(None).run(cls._rdb_connection)
            )
        if desktop is None:
            return []
        desktop_disks = (
            (desktop.get("create_dict") or {}).get("hardware", {}).get("disks", [])
        )

        storage_ids = []
        for storage in desktop_disks:
            if isinstance(storage, dict) and storage.get("storage_id"):
                storage_ids.append(storage.get("storage_id"))

        with cls._rdb_context():
            return list(
                r.table("storage")
                .get_all(r.args(storage_ids))
                .merge(
                    lambda storage: {
                        "actual_size": storage["qemu-img-info"]["actual-size"].default(
                            0
                        )
                        / 1073741824,
                        "virtual_size": storage["qemu-img-info"][
                            "virtual-size"
                        ].default(0)
                        / 1073741824,
                    }
                )
                .run(cls._rdb_connection)
            )

    # This is the function to be called
    @classmethod
    def get_template_tree_list(cls, template_id, user_id):
        """_From api/libv2/api_admin.py ApiAdmin.get_template_tree_list()_

        Pre-validates that ``template_id`` exists so the downstream
        ``r.table("domains").get(template_id).merge(...).pluck(...)``
        chain doesn't ReqlNonExistenceError on a null pluck.
        """
        with cls._rdb_context():
            if (
                r.table("domains")
                .get(template_id)
                .default(None)
                .run(cls._rdb_connection)
            ) is None:
                from isardvdi_common.helpers.error_factory import Error

                raise Error("not_found", f"Template {template_id} not found")

        levels = {}
        derivated = cls.template_tree_list(template_id, user_id)
        for n in derivated:
            levels.setdefault(
                (
                    n["duplicate_parent_template"]
                    if n.get("duplicate_parent_template", False)
                    else n["parent"]
                ),
                [],
            ).append(n)
        recursion = cls.template_tree_recursion(template_id, levels)
        with cls._rdb_context():
            user = (
                r.table("users")
                .get(user_id)
                .pluck("id", "role")
                .run(cls._rdb_connection)
            )
        with cls._rdb_context():
            d = (
                r.table("domains")
                .get(template_id)
                .merge(
                    lambda d: {
                        "category_name": r.table("categories")
                        .get(d["category"])["name"]
                        .default(None),
                        "group_name": r.table("groups")
                        .get(d["group"])["name"]
                        .default(None),
                    }
                )
                .pluck(
                    "id",
                    "name",
                    "kind",
                    "category",
                    "category_name",
                    "duplicate_parent_template",
                    "group",
                    "group_name",
                    "user",
                    "username",
                    "status",
                    "parents",
                )
                .run(cls._rdb_connection)
            )
        root = [
            {
                "id": d["id"],
                "title": d["name"],
                "expanded": True,
                "unselectable": (
                    False
                    if user["role"] == "manager" or user["role"] == "admin"
                    else True
                ),
                "selected": True if user["id"] == d["user"] else False,
                "parent": (
                    d["parents"][-1]
                    if "parents" in d.keys() and len(d["parents"]) > 0
                    else ""
                ),
                "duplicate_parent_template": d.get("duplicate_parent_template", False),
                "user": d["username"],
                "category": d["category_name"],
                "group": d["group_name"],
                "kind": d["kind"] if d["kind"] == "desktop" else "template",
                "children": recursion,
            }
        ]
        return root

    # Call get_template_tree_list. This is a subfunction only.
    @classmethod
    def template_tree_recursion(cls, template_id, levels):
        """_From api/libv2/api_admin.py ApiAdmin.template_tree_recursion()_"""
        nodes = [dict(n) for n in levels.get(template_id, [])]
        for n in nodes:
            children = cls.template_tree_recursion(n["id"], levels)
            if children:
                n["children"] = children
        return nodes

    @classmethod
    def _derivated(cls, template_id):
        """_From api/libv2/api_admin.py ApiAdmin._derivated()_"""
        with cls._rdb_context():
            domains = list(
                r.db("isard")
                .table("domains")
                .get_all(template_id, index="parents")
                .pluck(
                    "id",
                    "duplicate_parent_template",
                    "name",
                    "kind",
                    "category",
                    "group",
                    "user",
                    "username",
                    "status",
                    "parents",
                )
                .merge(
                    lambda d: {
                        "category_name": r.table("categories")
                        .get(d["category"])["name"]
                        .default(None),
                        "group_name": r.table("groups")
                        .get(d["group"])["name"]
                        .default(None),
                    }
                )
                .run(cls._rdb_connection)
            )

        deployments = Helpers.get_template_derivated_deployments(template_id)

        return domains + deployments

    @classmethod
    def _duplicated(cls, template_id):
        """_From api/libv2/api_admin.py ApiAdmin._duplicated()_"""
        with cls._rdb_context():
            duplicated_from_original = list(
                r.table("domains")
                .get_all(template_id, index="duplicate_parent_template")
                .pluck(
                    "id",
                    "duplicate_parent_template",
                    "name",
                    "kind",
                    "category",
                    "group",
                    "user",
                    "username",
                    "status",
                    "parents",
                )
                .merge(
                    lambda d: {
                        "category_name": r.table("categories")
                        .get(d["category"])["name"]
                        .default(None),
                        "group_name": r.table("groups")
                        .get(d["group"])["name"]
                        .default(None),
                    }
                )
                .run(cls._rdb_connection)
            )

        # Recursively get templates derived from duplicated templates
        derivated_from_duplicated = []
        for d in duplicated_from_original:
            derivated_from_duplicated += cls._derivated(d["id"])
        return duplicated_from_original + derivated_from_duplicated

    # TODO: Test when changing to apiv4
    # This has no recursion. Call get_template_tree_list
    @classmethod
    def template_tree_list(cls, template_id, user_id):
        """_From api/libv2/api_admin.py ApiAdmin.template_tree_list()_"""
        with cls._rdb_context():
            user = (
                r.table("users")
                .get(user_id)
                .pluck("id", "role", "category")
                .run(cls._rdb_connection)
            )

        # Get derivated from this template (and derivated from itself)
        derivated = cls._derivated(template_id)

        # Duplicated templates should have the same parent as the original
        # Except for duplicates from root template
        duplicated = cls._duplicated(template_id)

        derivated = list(derivated) + list(duplicated)

        if user["role"] == "manager":
            derivated = [
                (
                    {
                        **d,
                        "user": "-",
                        "username": "-",
                        "category": "-",
                        "category_name": "-",
                        "group": "-",
                        "group_name": "-",
                        "unselectable": True,
                        "name": "-",
                    }
                    if d["category"] != user["category"]
                    else d
                )
                for d in derivated
            ]

        fancyd = []
        for d in derivated:
            if user["role"] == "manager" or user["role"] == "admin":
                fancyd.append(
                    {
                        "id": d["id"],
                        "title": d["name"],
                        "parent": (
                            d.get("template_id")
                            if d.get("kind") == "deployment"
                            else (
                                d["parents"][-1]
                                if d.get("parents")
                                else d["duplicate_parent_template"]
                            )
                        ),
                        "user": d["username"],
                        "category": d["category_name"],
                        "group": d["group_name"],
                        "kind": d["kind"],
                        "duplicate_parent_template": d.get(
                            "duplicate_parent_template", False
                        ),
                    }
                )
            else:
                ## It can only be an advanced user
                fancyd.append(
                    {
                        "id": d["id"],
                        "title": d["name"],
                        "parent": (
                            d.get("template_id")
                            if d.get("kind") == "deployment"
                            else (
                                d["parents"][-1]
                                if d.get("parents")
                                else d["duplicate_parent_template"]
                            )
                        ),
                        "user": d["username"],
                        "category": d["category_name"],
                        "group": d["group_name"],
                        "kind": d["kind"],
                        "duplicate_parent_template": d.get(
                            "duplicate_parent_template", False
                        ),
                    }
                )
        return fancyd

    @classmethod
    def TemplatesByTerm(cls, term):
        """_From api/libv2/api_admin.py ApiAdmin.TemplatesByTerm()_"""
        with cls._rdb_context():
            data = (
                r.table("domains")
                .get_all("template", index="kind")
                .filter(r.row["name"].match(term))
                .order_by("name")
                .pluck(
                    {
                        "id",
                        "name",
                        "kind",
                        "group",
                        "icon",
                        "user",
                        "description",
                        "category",
                    }
                )
                .run(cls._rdb_connection)
            )
        return data

    @classmethod
    def multiple_actions(cls, action, ids, agent_id):
        """Synchronously dispatch a bulk admin action.

        Originally fired ``gevent.spawn(process_bulk_action)`` so v3's
        Flask+gevent stack returned 200 immediately. Under apiv4
        (FastAPI on uvicorn/asyncio) the spawned greenlet sat on a
        libev Hub the asyncio worker never drives, so the work
        silently never ran (and risked a libev UAF SIGSEGV). Callers
        are now expected to schedule this method via FastAPI's
        ``BackgroundTasks`` (apiv4) or run it inline in a sync context.
        See APIV4_THREADING_INCIDENT_ANALYSIS.md §5.1.
        """
        if action == "soft_toggle":
            DesktopEvents.desktops_toggle(ids)

        if action == "toggle":
            DesktopEvents.desktops_toggle(ids, force=True)

        if action == "delete":
            DesktopEvents.desktops_delete(agent_id, ids)

        if action == "force_failed":
            DesktopEvents.desktops_force_failed(ids)

        if action == "shutting_down":
            DesktopEvents.desktops_stop(ids, force=False)

        if action == "stopping":
            DesktopEvents.desktops_stop(ids, force=True)

        if action == "starting_paused":
            DesktopEvents.desktops_start(ids, paused=True)

        if action == "remove_forced_hyper":
            DesktopEvents.remove_forced_hyper(ids)

        if action == "remove_favourite_hyper":
            DesktopEvents.remove_favourite_hyper(ids)

        if action == "activate_autostart":
            DesktopEvents.activate_autostart(ids)

        if action == "deactivate_autostart":
            DesktopEvents.deactivate_autostart(ids)

    @classmethod
    def get_domains_field(cls, field, kind, payload):
        """_From api/libv2/api_admin.py ApiAdmin.get_domains_field()_"""
        query = r.table("domains")

        if payload["role_id"] == "manager" and kind:
            query = query.get_all([kind, payload["category_id"]], index="kind_category")
        elif payload["role_id"] == "admin" and kind:
            query = query.get_all(kind, index="kind")
        elif payload["role_id"] == "manager" and not kind:
            query = query.get_all(payload["category_id"], index="category")

        if field in ["vcpus", "memory"]:
            values = query["create_dict"]["hardware"][field]
            if field == "memory":
                values = values.map(lambda value: value / 1048576)
        else:
            values = query[field]

        with cls._rdb_context():
            return r.expr({"field": values.distinct().coerce_to("array")}).run(
                cls._rdb_connection
            )

    @classmethod
    def search_domains_names(cls, kind, term, payload, limit=50):
        """Return up to ``limit`` distinct domain names matching ``term``.

        Lazily scans the kind/category index and stops once enough matches are
        found, so it never plucks every name like ``get_domains_field``.
        """
        if not term or len(term) < 2:
            return {"field": []}

        query = r.table("domains")
        if payload["role_id"] == "manager":
            query = query.get_all([kind, payload["category_id"]], index="kind_category")
        else:
            query = query.get_all(kind, index="kind")

        pattern = "(?i)" + re.escape(term)
        query = (
            query.filter(lambda d: d["name"].match(pattern))
            .limit(limit * 4)
            .pluck("name")["name"]
        )
        with cls._rdb_context():
            matches = list(query.run(cls._rdb_connection))

        names = []
        for name in matches:
            if name not in names:
                names.append(name)
            if len(names) >= limit:
                break
        return {"field": names}

    @classmethod
    def set_logs_desktops_old_entries_max_time(cls, max_time):
        """_From api/libv2/api_admin.py ApiAdmin.set_logs_desktops_old_entries_max_time()_"""
        with cls._rdb_context():
            r.table("config").update(
                {"logs_desktops": {"old_entries": {"max_time": max_time}}}
            ).run(cls._rdb_connection)

    @classmethod
    def set_logs_desktops_old_entries_action(cls, action):
        """_From api/libv2/api_admin.py ApiAdmin.set_logs_desktops_old_entries_action()_"""
        if action == "none":
            with cls._rdb_context():
                r.table("config").replace(
                    r.row.without({"logs_desktops": "old_entries"})
                ).run(cls._rdb_connection)
        else:
            with cls._rdb_context():
                r.table("config").update(
                    {"logs_desktops": {"old_entries": {"action": action}}}
                ).run(cls._rdb_connection)

    @classmethod
    def get_logs_desktops_old_entries_config(cls):
        """_From api/libv2/api_admin.py ApiAdmin.get_logs_desktops_old_entries_config()_"""
        try:
            with cls._rdb_context():
                return r.table("config")[0]["logs_desktops"]["old_entries"].run(
                    cls._rdb_connection
                )
        except r.ReqlNonExistenceError:
            return {"max_time": None, "action": None}

    @classmethod
    def set_logs_users_old_entries_max_time(cls, max_time):
        """_From api/libv2/api_admin.py ApiAdmin.set_logs_users_old_entries_max_time()_"""
        with cls._rdb_context():
            r.table("config").update(
                {"logs_users": {"old_entries": {"max_time": max_time}}}
            ).run(cls._rdb_connection)

    @classmethod
    def set_logs_users_old_entries_action(cls, action):
        """_From api/libv2/api_admin.py ApiAdmin.set_logs_users_old_entries_action()_"""
        if action == "none":
            with cls._rdb_context():
                r.table("config").replace(
                    r.row.without({"logs_users": "old_entries"})
                ).run(cls._rdb_connection)
        else:
            with cls._rdb_context():
                r.table("config").update(
                    {"logs_users": {"old_entries": {"action": action}}}
                ).run(cls._rdb_connection)

    @classmethod
    def get_logs_users_old_entries_config(cls):
        """_From api/libv2/api_admin.py ApiAdmin.get_logs_users_old_entries_config()_"""
        try:
            with cls._rdb_context():
                return r.table("config")[0]["logs_users"]["old_entries"].run(
                    cls._rdb_connection
                )
        except r.ReqlNonExistenceError:
            return {"max_time": None, "action": None}

    @classmethod
    def get_older_than_old_entry_max_time(cls, table, max_time_config=None):
        """_From api/libv2/api_admin.py ApiAdmin.get_older_than_old_entry_max_time()_"""
        from isardvdi_common.helpers.error_factory import Error

        if table == "logs_desktops":
            if max_time_config is None:
                max_time_config = cls.get_logs_desktops_old_entries_config().get(
                    "max_time"
                )
        elif table == "logs_users":
            if max_time_config is None:
                max_time_config = cls.get_logs_users_old_entries_config().get(
                    "max_time"
                )
        else:
            raise Error(
                "forbidden",
                "Table not allowed to delete old entries",
                traceback.format_exc(),
            )

        if max_time_config is None:
            raise Error(
                "precondition_required",
                "Max time is not set",
                traceback.format_exc(),
            )

        max_time_hours = int(max_time_config)

        query = r.table(table)

        if table == "logs_desktops":
            query = query.filter(
                (
                    (r.row.has_fields("stopped_time"))
                    & (
                        r.row["stopped_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
                | (
                    (r.row.has_fields("stopping_time"))
                    & (
                        r.row["stopping_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
                | (
                    (r.row.has_fields("started_time"))
                    & (
                        r.row["started_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
                | (
                    (r.row.has_fields("starting_time"))
                    & (
                        r.row["starting_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
            )
        elif table == "logs_users":
            query = query.filter(
                (
                    (r.row.has_fields("stopped_time"))
                    & (
                        r.row["stopped_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
                | (
                    (r.row.has_fields("started_time"))
                    & (
                        r.row["started_time"]
                        < r.now().sub(r.expr(max_time_hours * 3600))
                    )
                )
            )

        query = query.pluck("id")["id"]

        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    def get_old_entry_cutoff(cls, table, max_time_config=None):
        """Resolve the retention cutoff timestamp for ``table``.

        Returns the concrete server-side time before which log entries are
        old (``now - max_time`` hours), applying the same table/max-time
        validation as ``get_older_than_old_entry_max_time`` but WITHOUT
        scanning or materialising ids — the streamed delete keys on the
        ``started_time`` index against this cutoff. ``max_time_config == 0``
        (delete-all) yields ``now``, i.e. every existing entry.
        """
        from isardvdi_common.helpers.error_factory import Error

        if table == "logs_desktops":
            if max_time_config is None:
                max_time_config = cls.get_logs_desktops_old_entries_config().get(
                    "max_time"
                )
        elif table == "logs_users":
            if max_time_config is None:
                max_time_config = cls.get_logs_users_old_entries_config().get(
                    "max_time"
                )
        else:
            raise Error(
                "forbidden",
                "Table not allowed to delete old entries",
                traceback.format_exc(),
            )

        if max_time_config is None:
            raise Error(
                "precondition_required",
                "Max time is not set",
                traceback.format_exc(),
            )

        with cls._rdb_context():
            return (
                r.now()
                .sub(r.expr(int(max_time_config) * 3600))
                .run(cls._rdb_connection)
            )
