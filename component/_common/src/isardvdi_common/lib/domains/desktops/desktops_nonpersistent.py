#
#   Copyright © 2025 Pau Abril Iranzo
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
import traceback
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from isardvdi_common.connections.redis_client import socketio_writer
from isardvdi_common.connections.redis_urls import socketio_url
from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.cards import Cards
from isardvdi_common.helpers.desktop_events import DesktopEvents
from isardvdi_common.helpers.desktop_nonpersistent_events import (
    DesktopNonpersistentEvents,
)
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.helpers import Helpers
from isardvdi_common.helpers.quotas import Quotas
from isardvdi_common.helpers.rules import get_frontend_mode_rule
from isardvdi_common.helpers.scheduler import Scheduler
from isardvdi_common.lib.bookings.bookings import BookingsProcessed
from isardvdi_common.lib.domains.desktops.desktops import (
    DesktopsProcessed,
    validate_reservables_vgpus,
)
from isardvdi_common.lib.hypervisors.hypervisors import HypervisorsProcessed
from isardvdi_common.models.domain import Domain, DomainModel
from isardvdi_common.models.storage import Storage
from isardvdi_common.schemas.domains import DesktopStatusEnum
from rethinkdb import r

socketio = socketio_writer(socketio_url())

_DELETING_STATUSES = frozenset(
    status.value
    for status in (
        DesktopStatusEnum.deleting,
        DesktopStatusEnum.deleting_domain_disk,
        DesktopStatusEnum.disk_deleted,
        DesktopStatusEnum.force_deleting,
    )
)


# a desktop still being created or started is the one a second request gets too
_ON_ITS_WAY_TO_STARTED = (
    "Creating",
    "CreatingAndStarting",
    "CreatingDisk",
    "CreatingDiskFromScratch",
    "CreatingDomain",
    "StartingDomainDisposable",
    "Starting",
    "StartingPaused",
    "Started",
)


class DesktopsNonpersistentProcessed(RethinkSharedConnection):
    _rdb_table = "domains"

    @classmethod
    def new_desktop(
        cls,
        user_id,
        template_id,
        *,
        name=None,
        description=None,
        new_data=None,
        image=None,
        allow_reuse=True,
        booking_end=None,
        reservables=None,
    ):
        """_From api/libv2/api_desktops_nonpersistent.py ApiDesktopsNonPersistent.New()_

        Several per template only where the old frontend is unreachable: it maps
        each template card to a single desktop and couldn't show the rest.
        ``allow_reuse=False`` opts out of that get-or-create: a caller that
        submitted its own configuration would get it silently dropped, so a
        taken slot refuses it instead.
        """
        with cls._rdb_context():
            if r.table("users").get(user_id).run(cls._rdb_connection) is None:
                raise Error("not_found", "User not found", traceback.format_exc())

        # TODO(old-frontend-removal): drop this block, _single_desktop_per_template
        # and the single_temporal_per_template error code.
        if get_frontend_mode_rule(Helpers.gen_payload_from_user(user_id)) != "actual":
            if allow_reuse:
                return cls._single_desktop_per_template(
                    user_id,
                    template_id,
                    name,
                    description,
                    new_data,
                    image,
                    booking_end,
                    reservables,
                )
            if cls.user_template_desktops(user_id, template_id):
                raise Error(
                    "conflict",
                    "The user already has a temporal desktop from this template",
                    traceback.format_exc(),
                    description_code="single_temporal_per_template",
                )

        return cls._nonpersistent_desktop_create_and_start(
            user_id,
            template_id,
            name,
            description,
            new_data,
            image,
            booking_end,
            reservables,
        )

    @classmethod
    def user_template_desktops(cls, user_id, template_id):
        """Non-persistent desktops this user already holds from a template.

        TODO(old-frontend-removal): only the one-per-template rule reads this."""
        with cls._rdb_context():
            return list(
                r.db("isard")
                .table("domains")
                .get_all(user_id, index="user")
                .filter({"from_template": template_id, "persistent": False})
                .pluck(
                    "id",
                    "status",
                    "booking_id",
                    {"create_dict": {"reservables": "vgpus"}},
                )
                .run(cls._rdb_connection)
            )

    @classmethod
    def _single_desktop_per_template(
        cls,
        user_id,
        template_id,
        name,
        description,
        new_data=None,
        image=None,
        booking_end=None,
        reservables=None,
    ):
        """v3 ``New()``: reuse this template's desktop instead of creating a second one.
        TODO(old-frontend-removal): the whole method goes with that frontend."""
        desktops = cls.user_template_desktops(user_id, template_id)
        if len(desktops) == 1:
            desktop = desktops[0]
            if desktop["status"] in _ON_ITS_WAY_TO_STARTED:
                return desktop["id"]
            HypervisorsProcessed.check_virt_storage_pool_availability(desktop["id"])
            if ((desktop.get("create_dict") or {}).get("reservables") or {}).get(
                "vgpus"
            ) and not desktop.get("booking_id"):
                cls._require_booking_end(booking_end)
                cls._book_reservables_now(user_id, desktop["id"], booking_end)
            # No wait_seconds: wait_status polls every 2s, so v3's 1 raised a 500
            # before the VM could ever be up.
            DesktopEvents.desktop_start(desktop["id"])
            Scheduler.add_desktop_timeouts(
                Helpers.gen_payload_from_user(user_id), desktop["id"]
            )
            return desktop["id"]

        if desktops:
            # Leftovers from a period on FRONTEND_MODE=actual.
            DesktopNonpersistentEvents.desktops_non_persistent_delete(
                user_id, template_id
            )

        return cls._nonpersistent_desktop_create_and_start(
            user_id,
            template_id,
            name,
            description,
            new_data,
            image,
            booking_end,
            reservables,
        )

    @classmethod
    def delete_desktop(cls, desktop_id):
        """_From api/libv2/api_desktops_nonpersistent.py ApiDesktopsNonPersistent.Delete()_"""
        DesktopNonpersistentEvents.desktop_non_persistent_delete(desktop_id)

    @classmethod
    def enforce_single_temporal_per_template(
        cls, user_ids: list[str] | None = None
    ) -> None:
        """Delete the temporals of every template a user off ``actual`` holds several of."""
        # TODO(old-frontend-removal): goes with the one-per-template rule.
        if user_ids is not None and not user_ids:
            return

        with cls._rdb_context():
            query = r.table("domains")
            if user_ids is None:
                query = query.get_all("desktop", index="kind")
            else:
                query = query.get_all(
                    *[["desktop", user_id] for user_id in user_ids], index="kind_user"
                )
            # Only temporals reach Python: they are deleted on stop, so few exist.
            temporals = list(
                query.filter({"persistent": False})
                .pluck("user", "from_template", "status")
                .run(cls._rdb_connection)
            )

        held = Counter(
            (temporal["user"], temporal.get("from_template"))
            for temporal in temporals
            # One already on its way out no longer takes the slot.
            if temporal.get("status") not in _DELETING_STATUSES
        )
        templates_by_user = defaultdict(list)
        for (user_id, template_id), count in held.items():
            if template_id and count > 1:
                templates_by_user[user_id].append(template_id)

        for user_id, template_ids in templates_by_user.items():
            try:
                # Fresh: a bulk user update invalidates the cache before its write.
                payload = Helpers.gen_payload_from_user(user_id, invalidate_cache=True)
                if get_frontend_mode_rule(payload) == "actual":
                    continue
                for template_id in template_ids:
                    log.info(
                        "Deleting the temporal desktops of user %s from template %s:"
                        " only one per template is allowed outside the actual"
                        " frontend mode",
                        user_id,
                        template_id,
                    )
                    DesktopNonpersistentEvents.desktops_non_persistent_delete(
                        user_id, template_id
                    )
            except Exception:
                log.warning(
                    "Could not delete the extra temporal desktops of user %s",
                    user_id,
                    exc_info=True,
                )

    @classmethod
    def _require_booking_end(cls, booking_end):
        if not booking_end:
            raise Error(
                "bad_request",
                "A temporal desktop with a reservable needs a booking end time",
                traceback.format_exc(),
                description_code="temporal_reservable_needs_booking",
            )

    @classmethod
    def _book_reservables_now(cls, user_id, desktop_id, booking_end):
        """Reserve the desktop's vGPUs from now until `booking_end`."""
        BookingsProcessed.add(
            Helpers.gen_payload_from_user(user_id),
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M%z"),
            booking_end,
            "desktop",
            desktop_id,
            now=True,
        )

    @classmethod
    def _discard_uncommitted_desktop(cls, desktop_id, storage_id):
        """Undo an insert that never reached the engine."""
        try:
            BookingsProcessed.delete_item_bookings("desktop", desktop_id)
        except Exception:
            log.warning(
                "Could not delete the bookings of discarded desktop %s",
                desktop_id,
                exc_info=True,
            )
        try:
            Domain.delete_document_if(
                desktop_id, field="status", values=["CreatingAndStarting"]
            )
        except Exception:
            log.error(
                "Could not delete discarded desktop %s", desktop_id, exc_info=True
            )
        try:
            Storage.delete_document_if(
                storage_id, field="status", values=["non_existing"]
            )
        except Exception:
            log.warning(
                "Could not delete the pending storage %s of discarded desktop %s",
                storage_id,
                desktop_id,
                exc_info=True,
            )

    @classmethod
    def _unique_desktop_name(cls, user_id, base_name):
        """Suffix the template name when the user already owns a desktop called
        that: only the nameless instant-session path lands here, and the clash it
        hits is with any existing desktop, which would then fail
        ``check_user_duplicated_domain_name`` on any later create."""
        with cls._rdb_context():
            taken = set(
                r.table("domains")
                .get_all(["desktop", user_id], index="kind_user")
                .get_field("name")
                .run(cls._rdb_connection)
            )
        if base_name not in taken:
            return base_name
        suffix = 2
        while f"{base_name} ({suffix})" in taken:
            suffix += 1
        return f"{base_name} ({suffix})"

    @classmethod
    def _nonpersistent_desktop_create_and_start(
        cls,
        user_id,
        template_id,
        name=None,
        description=None,
        new_data=None,
        image=None,
        booking_end=None,
        reservables=None,
    ):
        """_From api/libv2/api_desktops_nonpersistent.py ApiDesktopsNonPersistent._nonpersistent_desktop_create_and_start()_"""
        with cls._rdb_context():
            user = r.table("users").get(user_id).run(cls._rdb_connection)
        if user == None:
            raise Error("not_found", "User not found", traceback.format_exc())
        HypervisorsProcessed.check_create_storage_pool_availability(
            user.get("category_id")
        )
        # Create the domain from that template
        desktop_id = cls._nonpersistent_desktop_from_tmpl(
            user_id,
            template_id,
            name,
            description,
            new_data,
            image,
            booking_end,
            reservables,
        )

        # Disk is created by engine and not ready yet, thus commented this check
        # check_virt_storage_pool_availability(desktop_id)
        DesktopEvents.desktop_start(desktop_id)
        payload = Helpers.gen_payload_from_user(user_id)
        Scheduler.add_desktop_timeouts(payload, desktop_id)
        return desktop_id

    @classmethod
    def _nonpersistent_desktop_from_tmpl(
        cls,
        user_id,
        template_id,
        name=None,
        description=None,
        new_data=None,
        image=None,
        booking_end=None,
        reservables=None,
    ):
        """_From api/libv2/api_desktops_nonpersistent.py ApiDesktopsNonPersistent._nonpersistent_desktop_from_tmpl()_"""
        with cls._rdb_context():
            template = r.table("domains").get(template_id).run(cls._rdb_connection)
        if not template:
            raise Error("not_found", "Template not found", traceback.format_exc())
        with cls._rdb_context():
            user = r.table("users").get(user_id).run(cls._rdb_connection)
        if not user:
            raise Error("not_found", "NewNonPersistent: user id not found.")
        with cls._rdb_context():
            group = r.table("groups").get(user["group"]).run(cls._rdb_connection)
        if not group:
            raise Error("not_found", "NewNonPersistent: group id not found.")

        # Capture the template's parent storage id BEFORE the disks array
        # is replaced below — the storage-task chain needs it as backing
        # for the new storage, and overwriting first would hide it.
        parent_storage_id = (
            template.get("create_dict", {})
            .get("hardware", {})
            .get("disks", [{}])[0]
            .get("storage_id")
        )

        # Same template + form merge the persistent create does: without it
        # everything the user configured is dropped for the template's values.
        create_dict, guest_properties = DesktopsProcessed.merge_new_data_with_template(
            template_id, new_data
        )

        if reservables is not None:
            create_dict["reservables"] = {"vgpus": reservables.get("vgpus") or None}
        create_dict["hardware"]["interfaces"] = Helpers.gen_interfaces_macs(
            create_dict["hardware"]["interfaces"]
        )

        # Path-shaped ``parent`` lineage marker is not written: see the
        # PR3 commit description. ``storage.parent`` UUID + qcow2 file
        # header are the load-bearing chain representations.
        create_dict["hardware"]["disks"] = [{"extension": "qcow2"}]

        # Pre-allocate the storage so disks[0] already carries
        # storage_id/file at insert time. Engine restart cleanup needs
        # this to trace the in-flight task via the storage_ids index.
        if not parent_storage_id:
            raise Error(
                "precondition_required",
                f"Template {template_id} has no storage_id on disk 0; "
                "cannot create non-persistent desktop via storage task.",
                description_code="template_no_storage_id",
            )
        pending_storage = Storage.new_dict(
            user_id=user_id,
            pool_usage="desktop",
            parent_id=parent_storage_id,
        )
        pending_storage.status_logs = [{"time": int(time.time()), "status": "created"}]
        create_dict["hardware"]["disks"][0].update(
            {
                "storage_id": pending_storage.id,
                "file": pending_storage.path,
            }
        )
        create_dict = Helpers._parse_media_info(create_dict)

        # Only user-submitted hardware is trimmed to the user's allowance: the
        # template-inherited path keeps the v3 behaviour the old frontend has.
        if new_data:
            create_dict = Quotas.limit_user_hardware_allowed(
                Helpers.gen_payload_from_user(user_id), create_dict
            )

        validate_reservables_vgpus(
            (create_dict.get("reservables") or {}).get("vgpus"),
            payload=Helpers.gen_payload_from_user(user_id),
        )

        # limit_user_hardware_allowed compares memory in GiB, the merge's unit.
        if create_dict["hardware"].get("memory"):
            create_dict["hardware"]["memory"] = Helpers.memory_gib_to_kib(
                create_dict["hardware"]["memory"]
            )

        reservable_vgpus = (create_dict.get("reservables") or {}).get("vgpus")
        if reservable_vgpus:
            cls._require_booking_end(booking_end)

        new_desktop = {
            "id": str(uuid.uuid4()),
            "name": name or cls._unique_desktop_name(user_id, template["name"]),
            "description": description or template["description"],
            "kind": "desktop",
            "user": user_id,
            "username": user["username"],
            "status": "CreatingAndStarting",
            "detail": None,
            "category": user["category"],
            "group": user["group"],
            "xml": None,
            "icon": template.get("icon", ""),
            "image": image or template.get("image"),
            "server": False,
            # Templates derived from from-media desktops don't carry
            # ``os`` until the engine writes it on first start.
            "os": template.get("os", ""),
            "guest_properties": guest_properties,
            "create_dict": {
                "hardware": create_dict["hardware"],
                "origin": template["id"],
                "reservables": create_dict.get("reservables") or {"vgpus": None},
            },
            "hypervisors_pools": template["hypervisors_pools"],
            "allowed": {
                "roles": False,
                "categories": False,
                "groups": False,
                "users": False,
            },
            "accessed": int(time.time()),
            "persistent": False,
            "from_template": template["id"],
            # Ancestor chain, inclusive of the direct template. Required
            # for template-disable cascade, which filters via
            # ``get_all(template_id, index="parents").filter(persistent=False)``.
            "parents": (template.get("parents") or []) + [template["id"]],
            "tag": False,
        }

        # new_desktop = _validate_item("domains", new_desktop)

        new_desktop = DomainModel(
            **new_desktop,
        ).model_dump()

        # Preserve the CreatingAndStarting status (the one Creating* value
        # the frontend collapsing keeps) while flagging the domain for
        # engine's auto-start after libvirt define. Set after model_dump
        # because DomainModel drops unknown fields.
        new_desktop["start_after_created"] = True

        with cls._rdb_context():
            r.table("domains").insert(new_desktop).run(cls._rdb_connection)

        try:
            if reservable_vgpus:
                cls._book_reservables_now(user_id, new_desktop["id"], booking_end)
            pending_storage.enqueue_disk_creation_chain_for_domain(
                domain_id=new_desktop["id"],
            )
        except Exception:
            cls._discard_uncommitted_desktop(new_desktop["id"], pending_storage.id)
            raise
        if image:
            if not image.get("file"):
                Cards.update(new_desktop["id"], image["id"], image["type"])
            else:
                Cards.upload(new_desktop["id"], image)
        return new_desktop["id"]
