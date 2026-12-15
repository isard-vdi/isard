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

import base64
import json
import logging as log
import os
import secrets
import time
import traceback
import urllib
import uuid
from datetime import datetime, timedelta
from typing import List, Literal, Optional
from uuid import uuid4

import pytz
from cachetools import cached
from isardvdi_common.connections.rethink_base import PydanticBase, pydantic_optional
from isardvdi_common.connections.rethink_custom_base_factory import RethinkCustomBase
from isardvdi_common.helpers.alloweds import Alloweds
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.default_storage_pool import DEFAULT_STORAGE_POOL_ID
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.helpers import Helpers
from isardvdi_common.helpers.isard_viewer import IsardViewer
from isardvdi_common.helpers.quotas import Quotas
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.models.category import Category
from isardvdi_common.models.group import Group
from pydantic import BaseModel
from pydantic.experimental.missing_sentinel import MISSING
from rethinkdb import r

from ..schemas.domains import *
from ..schemas.shared.allowed import Allowed
from ..schemas.shared.hardware import GuestProperties, Hardware
from ..schemas.shared.image import Image
from . import storage

isard_viewer = IsardViewer()

_get_cached_available_domain_storage_pool_id_cache: SynchronizedTTLCache = (
    SynchronizedTTLCache(maxsize=200, ttl=10)
)


class DomainModel(PydanticBase):
    accessed: float | None = None
    allowed: Allowed | None = None
    booking_id: str | bool | None = False
    category: str
    create_dict: CreateDictDomain | None = None
    description: str | None = ""
    detail: str | None = ""
    disks_info: list[dict] | None = None
    favourite_hyp: bool | list[str] | None = False
    forced_hyp: bool | list[str] | None = False
    from_template: str | None = None
    group: str
    guest_properties: GuestProperties | None = None
    hardware: Hardware | None = None
    hardware_from_xml: dict | None = None
    history_domain: list[dict] | None = []
    hw_stats: dict | None = None
    hyp_started: str | bool | None = False
    hypervisors_pools: list[str] | None = None
    icon: str | None = None
    image: Image | None = None
    kind: DomainKindEnum
    name: str
    options: dict | None = None
    os: str | None = None
    parents: list[str] | None = None
    persistent: bool
    # ``progress`` is written by the storage worker's
    # ``download_url_for_domain`` task on registry desktop downloads
    # so the same frontend keys (received / total_percent /
    # speed_current / time_left) the media-download path renders work
    # for the desktop card too. Optional: only registry-download
    # desktops carry it during the curl run.
    progress: dict | None = None
    server: bool | str | None = None
    status: DesktopStatusEnum
    tag: str | bool | None = False
    tag_desktop_id: str | bool | None = False
    tag_visible: bool | None = False
    user: str | None = None
    username: str | None = None
    xml: str | None = None
    id: str = str(uuid4())


@pydantic_optional
class DomainUpdateModel(DomainModel):
    pass


# TODO: Use a Pydantic model before all inserts/updates to the DB.
#       If none exists, create one in ..schemas/domains.py (can inherit DomainModel)
#       For updates, use .model_dump(exclude_unset=True); # for inserts, use .model_dump().
#       Modify existing functions only—don’t create new ones.


def _ancestor_ids(domain):
    parents = domain.get("parents")
    return [p for p in parents if p] if isinstance(parents, list) else []


def _disk_ids(domain):
    disks = ((domain.get("create_dict") or {}).get("hardware") or {}).get("disks")
    return [disk.get("storage_id") for disk in disks or []]


def _reached_disks(domain, backing):
    """The disks this domain's chains cross, or None when a chain cannot be read."""
    disks = _disk_ids(domain)
    if not disks or not all(disks):
        return None
    reached = set()
    for disk in disks:
        while disk and disk not in reached:
            if disk not in backing:
                return None
            reached.add(disk)
            disk = backing[disk]
    return reached


def stale_ancestors(domains, candidates, ancestors, backing):
    """``(domain_id, [ancestors])`` to drop, in the order of ``domains``. A domain
    whose chain cannot be read keeps them all."""
    disks_of = {a["id"]: set(_disk_ids(a)) for a in ancestors}
    result = []
    for domain in domains:
        reached = _reached_disks(domain, backing)
        if reached is None:
            continue
        stale = [
            p
            for p in _ancestor_ids(domain)
            if p in candidates and not disks_of.get(p, set()) & reached
        ]
        if stale:
            result.append((domain["id"], stale))
    return result


class Domain(RethinkCustomBase):
    """
    Manage Domain Objects

    Use constructor with keyword arguments to create new Domain Objects or
    update an existing one using id keyword. Use constructor with id as
    first argument to create an object representing an existing Domain Object.
    """

    _rdb_table = "domains"

    @property
    def storages(self):
        """
        Returns domain Storages.
        """
        return [
            storage.Storage(disk["storage_id"])
            for disk in self.create_dict.get("hardware", {}).get("disks", [])
            if "storage_id" in disk and storage.Storage.exists(disk["storage_id"])
        ]

    @property
    def storage_ready(self):
        """
        Returns True if storages are ready, otherwise False
        """
        for storage in self.storages:
            if storage.status != "ready":
                return False
        return True

    def start_refusal(self):
        """``(description_code, detail)`` that keeps this desktop off its disks, or None."""
        for disk in self.storages:
            if any(getattr(d, "kind", None) == "template" for d in disk.domains):
                return (
                    "desktop_disk_not_its_own",
                    f"Desktop disk {disk.id} is also a template's disk",
                )
        return None

    @classmethod
    def get_with_storage(cls, storage):
        """
        Get domains with specific Storage
        """
        return cls.get_with_storages([storage.id])

    @classmethod
    def get_with_storages(cls, storage_ids):
        """
        Get the domains using any of ``storage_ids``, in a single indexed
        query rather than one per storage.

        ``storage_ids`` is a multi index, so a domain holding two of the
        queried ids comes back once per match — de-duplicate, or a caller
        counting domains double-counts the multi-disk ones.

        :param storage_ids: Storage ids to look up
        :type storage_ids: list
        :return: List of Domain objects
        :rtype: list
        """
        storage_ids = list(dict.fromkeys(storage_ids))
        if not storage_ids:
            return []
        seen = set()
        domains = []
        for found in cls.get_index(storage_ids, index="storage_ids"):
            if found.id in seen:
                continue
            seen.add(found.id)
            domains.append(found)
        return domains

    @classmethod
    def accessed_by_storage(cls, storage_ids):
        """Map storage id -> the most recent ``accessed`` of any domain on it.

        ``accessed`` is the only genuine usage signal in the estate: the storage
        row has no usage field, its ``status_time`` is the last STATE change (a
        disk untouched for a year and one used daily read alike), and the pool
        filesystems are mounted ``noatime`` so the filesystem's own atime never
        advances. It is stamped on create-from-template, on start, on all three
        stop transitions and on opening the viewer, from the shared library, so
        both frontends feed it.

        One indexed query, and plucked rather than built into Domain objects:
        the migration planner asks this for every disk of a plan (thousands),
        where a model per row would dominate the cost.

        Two traps, both silent. ``storage_ids`` is a MULTI index and not a
        stored field, so ``pluck("storage_ids")`` returns nothing and a mapping
        built from it comes back empty with no error; the disk ids have to be
        read back out of ``create_dict.hardware.disks``. And a domain holding
        two of the queried disks matches twice, so take the max per disk rather
        than counting rows.

        :param storage_ids: Storage ids to look up
        :type storage_ids: list
        :return: ``{storage_id: accessed}``, absent when never accessed
        :rtype: dict
        """
        storage_ids = list(dict.fromkeys(storage_ids))
        if not storage_ids:
            return {}
        wanted = set(storage_ids)
        out = {}
        with cls._rdb_context():
            rows = (
                r.table(cls._rdb_table)
                .get_all(r.args(storage_ids), index="storage_ids")
                .pluck("accessed", {"create_dict": {"hardware": "disks"}})
                .run(cls._rdb_connection)
            )
            for row in rows:
                accessed = row.get("accessed")
                if not accessed:
                    continue
                disks = ((row.get("create_dict") or {}).get("hardware") or {}).get(
                    "disks"
                ) or []
                for disk in disks:
                    sid = disk.get("storage_id")
                    if sid in wanted and accessed > out.get(sid, 0):
                        out[sid] = accessed
        return out

    @classmethod
    def prune_parents_after_disconnect(cls, storage_id):
        """Drop from ``parents`` of the domains on this flattened disk, and of
        their descendants, the ancestors none of their disks backs onto now."""
        fields = (
            "id",
            "parents",
            {"create_dict": {"hardware": {"disks": ["storage_id"]}}},
        )
        with cls._rdb_context():
            roots = list(
                r.table(cls._rdb_table)
                .get_all(storage_id, index="storage_ids")
                .pluck(*fields)
                .distinct()
                .run(cls._rdb_connection)
            )
        root_ids = [root["id"] for root in roots]
        candidates = {p for root in roots for p in _ancestor_ids(root)}
        if not candidates:
            return
        with cls._rdb_context():
            descendants = list(
                r.table(cls._rdb_table)
                .get_all(r.args(root_ids), index="parents")
                .pluck(*fields)
                .distinct()
                .run(cls._rdb_connection)
            )
            ancestors = list(
                r.table(cls._rdb_table)
                .get_all(r.args(list(candidates)))
                .pluck(*fields)
                .run(cls._rdb_connection)
            )
        # Roots last: their parents are what a redelivery rebuilds the candidates from.
        domains = [d for d in descendants if d["id"] not in root_ids] + roots
        backing = cls._backing_of_disks(domains)
        for domain_id, stale in stale_ancestors(
            domains, candidates, ancestors, backing
        ):
            cls._drop_parents(domain_id, stale)
            log.info("Domain %s: dropped stale parents %s", domain_id, stale)

    @classmethod
    def _backing_of_disks(cls, domains):
        """``{storage_id: parent}`` for every row in the domains' backing chains."""
        backing = {}
        frontier = {sid for domain in domains for sid in _disk_ids(domain)}
        while frontier:
            with cls._rdb_context():
                rows = list(
                    r.table("storage")
                    .get_all(r.args(list(frontier)))
                    .pluck("id", "parent")
                    .run(cls._rdb_connection)
                )
            backing.update({row["id"]: row.get("parent") for row in rows})
            frontier = {row["parent"] for row in rows if row.get("parent")} - set(
                backing
            )
        return backing

    @classmethod
    def _drop_parents(cls, domain_id, stale):
        with cls._rdb_context():
            r.table(cls._rdb_table).get(domain_id).update(
                lambda d: {
                    "parents": d["parents"].filter(
                        lambda parent: r.expr(stale).contains(parent).not_()
                    )
                }
            ).run(cls._rdb_connection)

    def toggle_user_visible(self):
        """
        Returns True if the domain is visible to the user, otherwise False
        """
        if not self.tag:
            raise ValueError("Domain is not from a deployment")
        self.tag_visible = not self.tag_visible

    @classmethod
    def get_desktops(
        cls,
        start_after: str | int = None,
        page_size: int = 20,
        sort_order: str = "desc",
        index: str = "kind_user_accessed",
        index_value: List = ["desktop"],
        search: Optional[str] = None,
        search_field: str = "name",
        filters: Optional[dict] = None,
    ) -> List[dict]:
        return cls.query_paginated_raw(
            start_after=start_after,
            page_size=page_size,
            sort_order=sort_order,
            index=index,
            index_value=index_value,
            search=search,
            search_field=search_field,
            filters=filters,
            # TODO: Evaluate if python or RethinkDB is better for this
            # Currently, it is done in python through the _parse_desktop function
            # merge_fn=lambda desktop: {
            #     "group_name": (
            #         r.table(GroupsProcessed._rdb_table)
            #         .get(desktop["group"])
            #         .pluck("name")
            #         .default({"name": "DELETED"})["name"]
            #     ),
            #     "viewers": desktop["guest_properties"]["viewers"].keys(),
            #     "reservables": desktop["create_dict"]["reservables"].default(
            #         {"vgpus": None}
            #     ),
            #     "create_dict": r.literal(),
            #     "guest_properties": r.literal(),
            #     "ip": desktop["viewer"]["guest_ip"].default(None),
            #     "booking": {
            #         "id": desktop["booking_id"].default(None),
            #         "required": desktop["reservables"]["vgpus"] is not None,
            #     },
            # },
            pluck=[
                "id",
                "accessed",
                "name",
                "icon",
                "image",
                "user",
                "group",
                "category",
                "status",
                "description",
                "parents",
                "persistent",
                "os",
                "guest_properties",
                "tag",
                "tag_visible",
                {"viewer": {"guest_ip", "passwd", "rdp", "rdp_last"}},
                {
                    "create_dict": {
                        "hardware": ["interfaces", "videos", "disks"],
                        "reservables": True,
                    }
                },
                "server",
                "progress",
                "booking_id",
                "scheduled",
                "tag",
                "current_action",
            ],
        )

    @classmethod
    def get_all_desktops(
        cls,
        start_after: str | int = None,
        page_size: int = 20,
        sort_order: str = "desc",
        index: str = "kind",
        index_value: List = ["desktop"],
        search: Optional[str] = None,
        search_field: str = "name",
        # filters: Optional[dict] = None,
    ) -> List[dict]:
        return cls.query_paginated_raw(
            start_after=start_after,
            page_size=page_size,
            sort_order=sort_order,
            index=index,
            index_value=index_value,
            search=search,
            search_field=search_field,
            # filters=filters,
            merge_fn=lambda desktop: {
                "category_name": r.table(Category._rdb_table)
                .get(desktop["category"])
                .pluck("name")
                .default({"name": "DELETED"})["name"],
                "group_name": (
                    r.table(Group._rdb_table)
                    .get(desktop["group"])
                    .pluck("name")
                    .default({"name": "DELETED"})["name"]
                ),
                "reservables": desktop["create_dict"]["reservables"].default(
                    {"vgpus": None}
                ),
                "create_dict": r.literal(),
                "guest_properties": r.literal(),
            },
            pluck=[
                "id",
                {"image": ["id", "type", "url"]},
                "name",
                "status",
                "ip",
                "description",
                "tag_visible",
                "accessed",
                "user_id",
                "viewers",
                "category_name",
                "group_name",
                "guest_properties",
            ],
        )

    @classmethod
    def get_templates(
        cls,
        start_after: str | int = None,
        page_size: int = 20,
        sort_order: str = "desc",
        index: str = "kind_user_accessed",
        index_value: List = ["template"],
        search: Optional[str] = None,
        search_field: str = "name",
        filters: Optional[dict] = None,
    ) -> List[dict]:
        return cls.query_paginated_raw(
            start_after=start_after,
            page_size=page_size,
            sort_order=sort_order,
            index=index,
            index_value=index_value,
            search=search,
            search_field=search_field,
            filters=filters,
            pluck=[
                "id",
                "name",
                "image",
                "description",
                "enabled",
                "status",
                "progress",
            ],
        )

    @classmethod
    def get_user_allowed_templates(
        cls,
        user_id: str,
        user_category: str,
        user_group: str,
        user_role: str,
        start_after: str | int = None,
        page_size: int = 20,
        sort_order: str = "desc",
        index: str = "enabled_kind_accessed",
        index_value: List = [True, DomainKindEnum.template.value],
        search: Optional[str] = None,
        search_field: str = "name",
        filters: Optional[dict] = None,
    ) -> List[dict]:

        build_shared_templates_filter = Alloweds.build_shared_items_filter(
            user_role=user_role,
            user_category=user_category,
            user_group=user_group,
            user_id=user_id,
            consider_user_role=True,
        )

        # Combine with additional filters if provided
        combined_filters = None
        if filters:

            def combined_filter_func(template):
                return r.and_(
                    build_shared_templates_filter(template),
                    filters(template) if callable(filters) else filters,
                )

            combined_filters = combined_filter_func
        else:
            combined_filters = build_shared_templates_filter

        rows = cls.query_paginated_raw(
            start_after=start_after,
            page_size=page_size,
            sort_order=sort_order,
            index=index,
            index_value=index_value,
            search=search,
            search_field=search_field,
            filters=combined_filters,
            pluck=[
                "id",
                "name",
                "image",
                "description",
                "category",
                "group",
                "accessed",
                "user",
                "username",
                "allowed",
            ],
            merge_fn=lambda template: {
                "category_name": r.table("categories")
                .get(template["category"])
                .pluck("name")
                .default({"name": "DELETED"})["name"],
                "group_name": r.table("groups")
                .get(template["group"])
                .pluck("name")
                .default({"name": "DELETED"})["name"],
                "user_name": r.table("users")
                .get(template["user"])
                .pluck("name")
                .default({"name": "DELETED"})["name"],
            },
        )

        total = cls.query_count_raw(
            index=index,
            index_value=index_value,
            search=search,
            search_field=search_field,
            filters=combined_filters,
        )

        return {
            "rows": rows,
            "total": total,
        }

    @classmethod
    @cached(cache=_get_cached_available_domain_storage_pool_id_cache)
    def get_cached_available_domain_storage_pool_id(cls, domain_id):
        # Used to virtualize the storage pool for the domain
        # No virtualitzation for a disabled storage_pool should be available
        if Domain.exists(domain_id):
            domain_obj = Domain(domain_id)
        else:
            raise Error(
                "not_found",
                f"Domain {domain_id} not found",
                description_code="not_found",
            )
        if not domain_obj.storage_ready:
            raise Error(
                "precondition_required",
                f"Domain {domain_id} storage not ready",
                description_code="desktop_storage_not_ready",
            )
        domain_storage_objs = domain_obj.storages
        if len(domain_storage_objs) == 0:
            raise Error(
                "precondition_required",
                f"Domain {domain_id} storage not found",
                description_code="storage_not_found",
            )
        domain_storage_pool_obj = domain_storage_objs[0].pool
        if not domain_storage_pool_obj:
            ## This can only happen if we created it in an storage pool that has been deleted
            # Default storage pool is used if no storage pool matches the domain storage_id,
            # but likely will fail
            # This can lead to allowing a domain to be started in any hypervisor with default storage pool
            virt_pool_id = DEFAULT_STORAGE_POOL_ID
        else:
            virt_pool_id = domain_storage_pool_obj.id

        # Check if the virt_pool is enabled
        log.debug(f"Checking if virt_pool {virt_pool_id} is enabled")
        if virt_pool_id not in [
            esp["id"] for esp in Caches.get_cached_enabled_virt_pools()
        ]:
            raise Error(
                "precondition_required",
                f"Virt pool {virt_pool_id} is disabled so no storage pool available for domain {domain_id}",
                description_code="storage_pool_disabled",
            )
        return virt_pool_id

    @classmethod
    def clear_get_cached_available_domain_storage_pool_id_cache(cls):
        _get_cached_available_domain_storage_pool_id_cache.clear()
