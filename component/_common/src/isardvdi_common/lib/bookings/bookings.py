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
import os
import traceback
import uuid
from datetime import datetime, timedelta

import portion as P
import pytz
from cachetools import cached
from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.bookings import Bookings as BookingsHelper
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.helpers import Helpers
from isardvdi_common.helpers.resource_lock import resource_lock
from isardvdi_common.helpers.scheduler import Scheduler as SchedulerHelper
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.lib.api_admin import ApiAdmin
from isardvdi_common.lib.bookings.reservables_planner import ReservablesPlannerProccess
from isardvdi_common.lib.bookings.reservables_planner_compute import (
    ReservablesPlannerCompute,
)
from isardvdi_common.schemas.domains import DesktopStatusEnum
from rethinkdb import r
from rethinkdb.errors import ReqlNonExistenceError

_get_cached_desktop_bookings_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=200, ttl=5
)
_get_cached_deployment_bookings_cache: SynchronizedTTLCache = SynchronizedTTLCache(
    maxsize=200, ttl=5
)


class BookingsProcessed(RethinkSharedConnection):

    _rdb_table = "bookings"
    MIN_BOOKING_MINUTES = 5  # the minimum window the booking UIs offer

    @classmethod
    @cached(cache=_get_cached_desktop_bookings_cache)
    def get_cached_desktop_bookings(cls, desktop_id):
        with cls._rdb_context():
            booking = (
                r.table(cls._rdb_table)
                .get_all(["desktop", desktop_id], index="item_type-id")
                .filter(lambda b: b["end"] > r.now())
                .order_by("start")
                .run(cls._rdb_connection)
            )
        return booking

    @classmethod
    def clear_get_cached_desktop_bookings_cache(cls):
        _get_cached_desktop_bookings_cache.clear()

    @classmethod
    @cached(cache=_get_cached_deployment_bookings_cache)
    def get_cached_deployment_bookings(cls, deployment_id):
        with cls._rdb_context():
            booking = (
                r.table(cls._rdb_table)
                .get_all(["deployment", deployment_id], index="item_type-id")
                .filter(lambda b: b["end"] > r.now())
                .order_by("start")
                .run(cls._rdb_connection)
            )
        return booking

    @classmethod
    def clear_get_cached_deployment_bookings_cache(cls):
        _get_cached_deployment_bookings_cache.clear()

    @classmethod
    def get_all(cls):
        with cls._rdb_context():
            return list(
                r.table("bookings")
                .merge(
                    lambda booking: {
                        "username": r.table("users")
                        .get(booking["user_id"])
                        .default({"username": "[Deleted]"})["username"],
                        "category": r.table("categories")
                        .get(
                            r.table("users")
                            .get(booking["user_id"])
                            .default({"category": "[Deleted]"})["category"]
                        )
                        .default({"name": "[Deleted]"})["name"],
                    }
                )
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_user_priority(cls, payload, item_type, item_id):
        reservables, units, item_name = BookingsHelper._get_reservables(
            item_type, item_id
        )
        return ReservablesPlannerCompute.payload_priority(payload, reservables)

    @classmethod
    def get_min_profile_priority(cls, item_type, item_id):
        reservables, units, item_name = BookingsHelper._get_reservables(
            item_type, item_id
        )
        return ReservablesPlannerCompute.min_profile_priority(reservables)

    @classmethod
    def get_start_now_max_minutes(
        cls, payload: dict, reservables: dict, user_priority: dict
    ) -> int:
        """Longest booking starting now that these reservables allow the user.

        The desktop card's start-now offers end times from the profiles' rule
        and the GPU pickers from the user's own, so the larger of both is the
        limit neither of them may have exceeded.
        """
        if not user_priority.get("max_time"):
            return 0

        def minutes(priority: dict) -> int:
            max_time = priority.get("max_time") or 0
            if payload.get("role_id") == "admin":
                return max_time
            return min(priority.get("forbid_time") or 0, max_time)

        max_minutes = minutes(user_priority)
        try:
            profile_priority = ReservablesPlannerCompute.min_profile_priority(
                reservables
            )
        except ReqlNonExistenceError:
            profile_priority = None
        if profile_priority:
            max_minutes = max(max_minutes, minutes(profile_priority))
        return min(max_minutes, ReservablesPlannerProccess.MAX_BOOKING_TIME)

    @classmethod
    def get_users_priorities(cls, rule_id):
        with cls._rdb_context():
            priority = list(
                r.table("bookings_priority")
                .get_all(rule_id, index="rule_id")
                .run(cls._rdb_connection)
            )
        users = []
        kind = ""
        for p in priority:
            allowed = p["allowed"]
            for key, value in allowed.items():
                if value == False:
                    continue
                if len(value) > 0:
                    if key == "users":
                        for item in value:
                            with cls._rdb_context():
                                user = (
                                    r.table("users")
                                    .get(item)
                                    .pluck(
                                        "id", "role", "category", "username", "group"
                                    )
                                    .run(cls._rdb_connection)
                                )
                            users.append(user)
                            if len(users) == 2:
                                return ReservablesPlannerCompute.compute_user_priority(
                                    users, rule_id
                                )
                    if key == "categories":
                        kind = "category"
                    if key == "groups":
                        kind = "group"
                    if key == "roles":
                        kind = "role"
                    with cls._rdb_context():
                        users = list(
                            r.table("users")
                            .filter({kind: value[0]})
                            .sample(2)
                            .pluck("id", "role", "category", "username", "group")
                            .run(cls._rdb_connection)
                        )
                    return ReservablesPlannerCompute.compute_user_priority(
                        users, rule_id
                    )

                else:
                    with cls._rdb_context():
                        users = list(
                            r.table("users")
                            .sample(2)
                            .pluck("id", "role", "category", "username", "group")
                            .run(cls._rdb_connection)
                        )
                    return ReservablesPlannerCompute.compute_user_priority(
                        users, rule_id
                    )

    @classmethod
    def delete_users_priority(cls, priority_id):
        with cls._rdb_context():
            r.table("bookings_priority").get(priority_id).delete().run(
                cls._rdb_connection
            )
        ApiAdmin.clear_admin_table_list_cache("bookings_priority")

    @classmethod
    def list_priority_rules(cls):
        with cls._rdb_context():
            return list(
                r.table("bookings_priority")
                .pluck("rule_id")
                .distinct()
                .run(cls._rdb_connection)
            )

    @classmethod
    def _invalidate_bookings_caches(cls):
        """Drop both bookings TTL caches: the desktop-start gate reads through them."""
        cls.clear_get_cached_desktop_bookings_cache()
        cls.clear_get_cached_deployment_bookings_cache()

    @staticmethod
    def _validate_booking_times(start_dt, end_dt, priorities, now):
        """Reject an incoherent, past, over-long or too-soon booking window."""
        if end_dt <= start_dt:
            raise Error(
                "bad_request",
                "Booking end must be after its start.",
                description_code="booking_end_before_start",
            )
        if end_dt <= datetime.now(pytz.UTC):
            raise Error(
                "bad_request",
                "A booking cannot be set wholly in the past.",
                description_code="booking_in_the_past",
            )
        # now:true has its own start-now limit; the minimum, forbid_time and
        # max_time gate only the scheduled path, as the browser does.
        if not now:
            if end_dt - start_dt < timedelta(
                minutes=BookingsProcessed.MIN_BOOKING_MINUTES
            ):
                raise Error(
                    "bad_request",
                    "The booking is shorter than the minimum allowed.",
                    description_code="booking_too_short",
                )
            if end_dt - start_dt > timedelta(minutes=priorities["max_time"]):
                raise Error(
                    "bad_request",
                    "The booking is longer than the user may book.",
                    description_code="booking_exceeds_max_time",
                )
            if start_dt <= datetime.now(pytz.UTC) + timedelta(
                minutes=priorities["forbid_time"]
            ):
                raise Error(
                    "bad_request",
                    "The booking starts within the user's forbid_time window.",
                    description_code="booking_within_forbid_time",
                )

    @classmethod
    def _assert_no_item_overlap(cls, item_id, start_dt, end_dt, skip_booking_id=None):
        """Refuse a second booking of the same item in an overlapping window.

        Overlap is strict (half-open): windows that merely touch at a boundary
        do not conflict, matching the browser's canCreate check.
        """
        with cls._rdb_context():
            query = r.table("bookings").get_all(item_id, index="item_id")
            query = query.filter(
                lambda b: (b["start"] < end_dt) & (b["end"] > start_dt)
            )
            if skip_booking_id:
                query = query.filter(lambda b: b["id"] != skip_booking_id)
            overlapping = query.count().run(cls._rdb_connection)
        if overlapping:
            raise Error(
                "conflict",
                "The booking overlaps another booking for this item.",
                description_code="booking_overlaps",
            )

    @classmethod
    def add(
        cls,
        payload,
        start,
        end,
        item_type,  # desktop/deployment
        item_id,  # id
        title=None,
        now=False,
    ):
        # The booking is created for payload's user, so refuse to reserve an
        # item that user cannot access. Callers are expected to gate this at
        # their own boundary too; this is the last line that always runs.
        if item_type == "deployment":
            Helpers.owns_deployment_id(payload=payload, deployment_id=item_id)
        else:
            Helpers.owns_domain_id(payload=payload, domain_id=item_id)

        # Reject a start-now deployment booking here, before anything is
        # inserted, so a refused request leaves no orphan row.
        if now and item_type == "deployment":
            raise Error(
                "bad_request",
                "Can't set a booking starting now in a deployment",
                description_code="booking_now_deployment",
            )

        # CHECK: There is still empty room for this desktop resources.

        reservables, units, item_name = BookingsHelper._get_reservables(
            item_type, item_id
        )

        # Everything from the quota count to the insert is ONE critical section,
        # for the same reason add_plan's is: both checks below read rows the
        # insert then adds to, so two simultaneous bookings each measure a world
        # without the other, both find room, and both commit. That overshoots
        # `total_units` for a profile (the capacity check) and `max_items` for a
        # user (the quota check) by exactly the number of racing requests.
        #
        # Keys are the resources actually contended, never the subsystem:
        # availability is summed per PROFILE across every card (the subitem_id
        # index in booking_provisioning), so one key per requested profile; the
        # quota is per USER, so one key for them. Two users booking two different
        # profiles never meet. `resource_lock` orders the keys, so a booking for
        # {A,B} and one for {B,A} cannot deadlock against each other.
        lock_keys = [f"bookings:quota:{payload['user_id']}"] + [
            f"bookings:capacity:{kind}:{subitem}"
            for kind, subitems in (reservables or {}).items()
            for subitem in (subitems or [])
        ]
        with resource_lock(*lock_keys):
            # Has enough quota to do another booking?
            priorities = cls.get_user_priority(payload, item_type, item_id)
            if priorities["max_items"] <= cls.get_total_user_bookings_count(
                payload["user_id"]
            ):
                raise Error(
                    "precondition_required",
                    "The user "
                    + payload["user_id"]
                    + " has reached max_items bookings.",
                    description_code="booking_max_items_exceeded",
                )

            # Parse the client-supplied dates defensively: a malformed value must
            # be a 400, not an unhandled strptime ValueError surfacing as a 500.
            try:
                start_dt = datetime.strptime(start, "%Y-%m-%dT%H:%M%z").astimezone(
                    pytz.UTC
                )
                end_dt = datetime.strptime(end, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
            except ValueError, TypeError:
                raise Error(
                    "bad_request",
                    "Invalid booking start/end date format.",
                    description_code="invalid_booking_date",
                )

            cls._validate_booking_times(start_dt, end_dt, priorities, now)
            cls._assert_no_item_overlap(item_id, start_dt, end_dt)

            # Measured from the server clock: a start-now `start` comes from the
            # browser's. The extra minute covers ends cut to the minute.
            if now and reservables:
                max_minutes = cls.get_start_now_max_minutes(
                    payload, reservables, priorities
                )
                if end_dt > datetime.now(pytz.UTC) + timedelta(minutes=max_minutes + 1):
                    raise Error(
                        "bad_request",
                        "The booking is longer than the user may book from now.",
                        description_code="booking_exceeds_max_time",
                    )

            booking = {
                "id": str(uuid.uuid4()),
                "item_id": item_id,
                "item_type": item_type,
                "units": units,
                "reservables": reservables,
                "start": start_dt,
                "end": end_dt,
                "title": title if title else item_name,
                "user_id": payload["user_id"],
            }

            # Overlap this plan with existing ones and check which ones have room from the new booking
            plans = ReservablesPlannerProccess.new_booking_plans(payload, booking)
            # new_booking_plans returns {} (or a dict with an empty list) when any
            # requested profile cannot fit, or when two profiles collide on one card.
            if not plans or any(not v for v in plans.values()):
                raise Error(
                    "conflict",
                    "The booking does not fit in requested date"
                    + ReservablesPlannerProccess.other_variant_plans_hint(booking),
                    description_code="booking_does_not_fit_date",
                )

            # We are adding all the plans for each item.
            # TODO: Check if we really need to append them. I think it's not checked/used anywhere
            priorities = priorities["priority"]
            new_planning = []
            for k, v in plans.items():
                for item in v:
                    entry = {
                        "plan_id": item["id"],
                        "item_id": item["item_id"],
                        "subitem_id": item["subitem_id"],
                        "priority": priorities[item["subitem_id"]],
                        "units_booked": item["units_booked"],
                    }
                    if item.get("item_ids"):
                        entry["item_ids"] = item["item_ids"]
                    new_planning.append(entry)

            booking["plans"] = new_planning
            with cls._rdb_context():
                r.table("bookings").insert(booking).run(cls._rdb_connection)
        if now:
            # Deployment start-now is refused up front, so now implies desktop.
            with cls._rdb_context():
                r.table("domains").get(item_id).update(
                    {"booking_id": booking["id"]}
                ).run(cls._rdb_connection)
            Caches.invalidate_cache("domains", item_id)
        cls._invalidate_bookings_caches()
        SchedulerHelper.bookings_schedule(
            booking["id"], item_type, item_id, booking["start"], booking["end"]
        )
        return {
            **booking,
            **{
                "editable": BookingsHelper.is_future(booking),
                "start": start,
                "end": end,
            },
        }

    @classmethod
    def update(
        cls,
        booking_id,
        payload,
        title,
        start,
        end,
    ):
        with cls._rdb_context():
            booking = r.table("bookings").get(booking_id).run(cls._rdb_connection)
        if booking is None:
            raise Error(
                "not_found",
                "Booking not found",
                description_code="not_found",
            )
        new_start = datetime.strptime(start, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
        new_end = datetime.strptime(end, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
        # A move is never a start-now booking, so it takes the full validation.
        priorities = cls.get_user_priority(
            payload, booking["item_type"], booking["item_id"]
        )
        cls._validate_booking_times(new_start, new_end, priorities, now=False)
        cls._assert_no_item_overlap(
            booking["item_id"], new_start, new_end, skip_booking_id=booking_id
        )
        # Same check-then-write as add(), just moving an existing booking instead
        # of creating one: the fit is measured against the other bookings, so two
        # simultaneous moves into the same window both see room that only one of
        # them can have. Locked on the profiles whose capacity is at stake -- the
        # same keys add() uses, so a create and a move contend correctly too.
        lock_keys = [
            f"bookings:capacity:{kind}:{subitem}"
            for kind, subitems in (booking.get("reservables") or {}).items()
            for subitem in (subitems or [])
        ]
        with resource_lock(*lock_keys):
            if not ReservablesPlannerProccess.existing_booking_update_fits(
                payload, booking, new_start, new_end
            ):
                raise Error(
                    "conflict",
                    "The booking update does not fit in requested date",
                    description_code="booking_does_not_fit_date",
                )

            # Rebuild the stored plans for the new window, as add() does.
            moved = {**booking, "start": new_start, "end": new_end}
            plans = ReservablesPlannerProccess.new_booking_plans(
                payload, moved, skip_booking_id=booking_id
            )
            if not plans or any(not v for v in plans.values()):
                raise Error(
                    "conflict",
                    "The booking update does not fit in requested date",
                    description_code="booking_does_not_fit_date",
                )
            new_planning = [
                {
                    "plan_id": item["id"],
                    "item_id": item["item_id"],
                    "subitem_id": item["subitem_id"],
                    "priority": priorities["priority"][item["subitem_id"]],
                    "units_booked": item["units_booked"],
                }
                for v in plans.values()
                for item in v
            ]

            with cls._rdb_context():
                r.table("bookings").get(booking_id).update(
                    {
                        "title": title,
                        "start": new_start,
                        "end": new_end,
                        "plans": new_planning,
                    }
                ).run(cls._rdb_connection)
        cls._invalidate_bookings_caches()
        # Reschedule the boundary jobs: drop and re-add, as delete() and add() do.
        SchedulerHelper.remove_scheduler_startswith_id(booking_id)
        SchedulerHelper.bookings_schedule(
            booking_id,
            booking["item_type"],
            booking["item_id"],
            new_start,
            new_end,
        )

    @classmethod
    def delete(
        cls,
        booking_id,
    ):
        with cls._rdb_context():
            booking = r.table("bookings").get(booking_id).run(cls._rdb_connection)
        if booking == None:
            raise Error(
                "not_found",
                "Booking not found",
                traceback.format_stack(),
                description_code="not_found",
            )
        # If the booking is in progress, the desktop must be stopped
        if booking.get("start") <= datetime.now(pytz.utc) and booking.get(
            "end"
        ) >= datetime.now(pytz.utc):
            if booking.get("item_type") == "desktop":
                with cls._rdb_context():
                    desktop_status = (
                        r.table("domains")
                        .get(booking.get("item_id"))
                        .pluck("status")["status"]
                        .run(cls._rdb_connection)
                    )
                if desktop_status not in [
                    DesktopStatusEnum.stopped.value,
                    DesktopStatusEnum.failed.value,
                ]:
                    raise Error(
                        "precondition_required",
                        "In order to remove a booking in progress its desktop must be stopped",
                        traceback.format_stack(),
                        description_code="booking_desktop_delete_stop",
                    )
                else:
                    with cls._rdb_context():
                        r.table("domains").get(booking.get("item_id")).update(
                            {"booking_id": False}
                        ).run(cls._rdb_connection)
                    Caches.invalidate_cache("domains", booking.get("item_id"))
                    SchedulerHelper.remove_desktop_timeouts(booking.get("item_id"))
            elif booking.get("item_type") == "deployment":
                with cls._rdb_context():
                    desktops = (
                        r.table("domains")
                        .get_all(booking.get("item_id"), index="tag")
                        .pluck("status", "id")
                        .run(cls._rdb_connection)
                    )
                if any(
                    d.get("status")
                    not in [
                        DesktopStatusEnum.stopped.value,
                        DesktopStatusEnum.failed.value,
                    ]
                    for d in desktops
                ):
                    raise Error(
                        "precondition_required",
                        "In order to remove a booking in progress the deployment desktops must be stopped",
                        traceback.format_stack(),
                        description_code="booking_deployment_delete_stop",
                    )
                else:
                    with cls._rdb_context():
                        r.table("domains").get_all(
                            booking.get("item_id"), index="tag"
                        ).update({"booking_id": False}).run(cls._rdb_connection)
                    for desktop in desktops:
                        SchedulerHelper.remove_desktop_timeouts(desktop.get("id"))

        with cls._rdb_context():
            r.table("bookings").get(booking_id).delete().run(cls._rdb_connection)

        cls._invalidate_bookings_caches()
        SchedulerHelper.remove_scheduler_startswith_id(booking_id)

    @classmethod
    def get_item_bookings(
        cls,
        payload,
        fromDate,
        toDate,
        item_type,
        item_id,
        returnType="all",
        returnUnavailable=None,
    ):
        with cls._rdb_context():
            bookings = list(
                r.table("bookings")
                .get_all(item_id, index="item_id")
                .filter(
                    r.row["start"]
                    <= datetime.strptime(toDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .filter(
                    r.row["end"]
                    >= datetime.strptime(fromDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .run(cls._rdb_connection)
            )

        reservable_plan = ReservablesPlannerProccess.get_item_availability(
            payload, item_type, item_id, fromDate, toDate, returnUnavailable
        )
        if not returnType or returnType == "all":
            return [
                {
                    **booking,
                    **{
                        "editable": BookingsHelper.is_future(booking),
                        "event_type": "event",
                        "start": booking["start"].strftime("%Y-%m-%dT%H:%M%z"),
                        "end": booking["end"].strftime("%Y-%m-%dT%H:%M%z"),
                    },
                }
                for booking in bookings
            ] + reservable_plan
        if returnType == "event":
            return [
                {
                    **booking,
                    **{
                        "editable": BookingsHelper.is_future(booking),
                        "event_type": "event",
                        "start": booking["start"].strftime("%Y-%m-%dT%H:%M%z"),
                        "end": booking["end"].strftime("%Y-%m-%dT%H:%M%z"),
                    },
                }
                for booking in bookings
            ]
        if returnType == "availability":
            return reservable_plan

    @classmethod
    def delete_item_bookings(cls, item_type, item_id):
        with cls._rdb_context():
            if not Helpers._check(
                r.table("bookings")
                .get_all([item_type, item_id], index="item_type-id")
                .delete()
                .run(cls._rdb_connection),
                "deleted",
            ):
                raise Error(
                    "internal_server",
                    "Unable to delete item bookings",
                    traceback.format_stack(),
                )
        SchedulerHelper.bookings_remove_scheduled_jobs(item_id)

    @classmethod
    def get_user_bookings(cls, fromDate, toDate, user_id):
        with cls._rdb_context():
            bookings = list(
                r.table("bookings")
                .get_all(["desktop", user_id], index="item_type_user")
                .filter(
                    r.row["start"]
                    <= datetime.strptime(toDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .filter(
                    r.row["end"]
                    >= datetime.strptime(fromDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .run(cls._rdb_connection)
            )

        with cls._rdb_context():
            deployment_ids = {
                deployment_id
                for index in ("user", "co_owners")
                for deployment_id in r.table("deployments")
                .get_all(user_id, index=index)["id"]
                .run(cls._rdb_connection)
            }
        # Deployments the user is a member of: one of their desktops carries the
        # deployment id as its tag.
        with cls._rdb_context():
            deployment_ids.update(
                r.table("domains")
                .get_all(["desktop", user_id], index="kind_user")
                .filter(lambda desktop: r.not_(desktop["tag"] == False))["tag"]
                .run(cls._rdb_connection)
            )
        with cls._rdb_context():
            bookings.extend(
                r.table("bookings")
                .get_all(
                    *[["deployment", id] for id in deployment_ids],
                    index="item_type-id",
                )
                .filter(
                    r.row["start"]
                    <= datetime.strptime(toDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .filter(
                    r.row["end"]
                    >= datetime.strptime(fromDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .run(cls._rdb_connection)
            )
        # Bookings the user created, in case they no longer own the deployment.
        with cls._rdb_context():
            bookings.extend(
                r.table("bookings")
                .get_all(["deployment", user_id], index="item_type_user")
                .filter(
                    r.row["start"]
                    <= datetime.strptime(toDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .filter(
                    r.row["end"]
                    >= datetime.strptime(fromDate, "%Y-%m-%dT%H:%M%z").astimezone(
                        pytz.UTC
                    )
                )
                .run(cls._rdb_connection)
            )
        # A booking the user created in a deployment they own matches twice.
        bookings = list({booking["id"]: booking for booking in bookings}.values())
        return [
            {
                **booking,
                **{
                    "editable": BookingsHelper.is_future(booking),
                    "event_type": "event",
                    "start": booking["start"].strftime("%Y-%m-%dT%H:%M%z"),
                    "end": booking["end"].strftime("%Y-%m-%dT%H:%M%z"),
                },
            }
            for booking in bookings
        ]

    @classmethod
    def get_total_user_bookings_count(cls, user_id):
        start = datetime.now(pytz.utc)
        # Count the bookings the user already has
        with cls._rdb_context():
            return (
                r.table("bookings")
                .get_all(user_id, index="user_id")
                .filter(r.row["start"] > start)
                .count()
                .run(cls._rdb_connection)
            )

    @classmethod
    def get_booking_plans(cls, booking_id):
        with cls._rdb_context():
            booking = (
                r.table("bookings")
                .get(booking_id)
                .pluck("plans")
                .default(None)
                .run(cls._rdb_connection)
            )
        # pluck, not ["plans"]: a booking without plans is [], not a missing booking.
        if booking is None:
            raise Error(
                "not_found",
                "Booking id not found: " + str(booking_id),
                description_code="not_found",
            )
        plan_ids = [plan["plan_id"] for plan in booking.get("plans", [])]
        with cls._rdb_context():
            return list(
                r.db("isard")
                .table("resource_planner")
                .get_all(*plan_ids)
                .merge(
                    lambda plan: {
                        "item": r.table("gpus")
                        .get_all(r.args(plan["item_ids"].default([plan["item_id"]])))[
                            "name"
                        ]
                        .coerce_to("array")
                        .reduce(lambda a, b: a.add(" + ", b))
                        .default("[DELETED]")
                    }
                )
                .run(cls._rdb_connection)
            )

    """
      Orchestrator provisioning
    """

    @classmethod
    def get_booking_profile_count_within_one_hour(cls):
        power_on_minutes = int(os.environ.get("BOOKINGS_GPU_POWER_ON_MINUTES") or 30)
        power_off_minutes = int(os.environ.get("BOOKINGS_GPU_POWER_OFF_MINUTES") or 60)
        with cls._rdb_context():
            forecast_0 = list(
                r.table("bookings")
                .filter(r.row["start"] <= r.now())
                .filter(r.row["end"] >= r.now())
                .concat_map(
                    lambda booking: booking["reservables"]["vgpus"]
                    .default([])
                    .map(lambda p: booking.merge({"profile": p}))
                )
                .pluck(
                    "id",
                    "units",
                    "profile",
                    "start",
                    "end",
                )
                .group("profile")
                .ungroup()
                .run(cls._rdb_connection)
            )

        with cls._rdb_context():
            forecast_30 = list(
                r.table("bookings")
                .filter(r.row["start"] <= r.now().add(60 * power_on_minutes))
                .filter(r.row["end"] >= r.now())
                .concat_map(
                    lambda booking: booking["reservables"]["vgpus"]
                    .default([])
                    .map(lambda p: booking.merge({"profile": p}))
                )
                .pluck(
                    "id",
                    "units",
                    "profile",
                    "start",
                    "end",
                )
                .group("profile")
                .ungroup()
                .run(cls._rdb_connection)
            )

        with cls._rdb_context():
            forecast_60 = list(
                r.table("bookings")
                .filter(r.row["start"] <= r.now().add(60 * power_off_minutes))
                .filter(r.row["end"] >= r.now())
                .concat_map(
                    lambda booking: booking["reservables"]["vgpus"]
                    .default([])
                    .map(lambda p: booking.merge({"profile": p}))
                )
                .pluck(
                    "id",
                    "units",
                    "profile",
                    "start",
                    "end",
                )
                .group("profile")
                .ungroup()
                .run(cls._rdb_connection)
            )

        # We get the full list of profiles from the largest forecast
        profiles = [p["group"] for p in forecast_60]

        profiles_forecast = []
        for profile in profiles:
            forecast_0_plans = [
                fp["reduction"] for fp in forecast_0 if fp["group"] == profile
            ]
            forecast_0_plans = forecast_0_plans[0] if forecast_0_plans else []
            forecast_30_plans = [
                fp["reduction"] for fp in forecast_30 if fp["group"] == profile
            ]
            forecast_30_plans = forecast_30_plans[0] if forecast_30_plans else []
            forecast_60_plans = [
                fp["reduction"] for fp in forecast_60 if fp["group"] == profile
            ]
            forecast_60_plans = forecast_60_plans[0] if forecast_60_plans else []
            # brand-model-suffix(+optional "~<variant>"); front-indexed split so a
            # dash-form MIG suffix (1-2Q) and an "~<variant>" qualifier stay intact
            # in the suffix instead of being mis-split by a back-indexed split.
            _bmp = profile.split("-", 2)
            profile = {
                "brand": _bmp[0] if len(_bmp) == 3 else profile,
                "model": _bmp[1] if len(_bmp) == 3 else "",
                "profile": _bmp[2] if len(_bmp) == 3 else "",
                "now": {
                    "units": cls.bookings_max_units(forecast_0_plans),
                    "date": datetime.now().astimezone().isoformat(),
                },
                "to_create": {
                    "units": cls.bookings_max_units(forecast_30_plans),
                    "date": (
                        datetime.now().astimezone()
                        + timedelta(minutes=power_on_minutes)
                    ).isoformat(),
                },
                "to_destroy": {
                    "units": cls.bookings_max_units(forecast_60_plans),
                    "date": (
                        datetime.now().astimezone()
                        + timedelta(minutes=power_off_minutes)
                    ).isoformat(),
                },
            }
            profiles_forecast.append(profile)
        return profiles_forecast

    @classmethod
    def empty_planning(cls, plan_id):
        bookings = ReservablesPlannerProccess.get_plan_bookings(plan_id)
        for b in bookings:
            cls.delete(b["id"])

    @staticmethod
    def bookings_max_units(bookings):
        # Was ``@classmethod`` with a single ``bookings`` parameter, which
        # silently bound ``cls`` as ``bookings`` on every call (the three
        # call sites in ``get_booking_profile_count_within_one_hour``
        # passed a list as the only positional arg, so Python passed two
        # args to a one-arg signature → TypeError before the body ever
        # ran). The function only operates on its argument, so
        # ``@staticmethod`` is the right shape. Tracked as Bug 33 in
        # APIV4_LOAD_TESTING_BUGS_FOUND.md (root cause was misdiagnosed
        # as a response-model mismatch in the load-testing report —
        # actual cause is this decorator/signature mismatch).
        if not len(bookings):
            return 0
        # We need to use portions library to get bookings intersections max units
        join_plan_op = lambda x, y: {
            "units": x["units"] + y["units"],
            "id": x["id"] + "/" + y["id"],
        }

        output = P.IntervalDict()
        for interval in bookings:
            i = P.closed(interval["start"], interval["end"])
            d = P.IntervalDict({i: {"units": interval["units"], "id": interval["id"]}})
            output = output.combine(d, how=join_plan_op)

        # We could maybe just get the max from value["units"]??
        items = []
        for interval, value in output.items():
            for atomic in interval:
                items.append((atomic, value))

        # get max units for all items:
        return max([item[1]["units"] for item in items])

    @classmethod
    def check_all_bookings(cls, batch_size=250):
        log.info("check_all_bookings Started")

        # filter all desktops with an old booking
        with cls._rdb_context():
            desktops = list(
                r.table("domains")
                .get_all("desktop", index="kind")
                .eq_join("booking_id", r.table("bookings"))
                .filter(lambda booking: booking["right"]["end"] < r.now())["left"]["id"]
                .run(cls._rdb_connection)
            )
        log.info(
            f"check_all_bookings Updating {len(desktops)} desktops with old bookings"
        )
        for i in range(0, len(desktops), batch_size):
            batch_ids = desktops[i : i + batch_size]
            with cls._rdb_context():
                r.table("domains").get_all(r.args(batch_ids)).update(
                    {"booking_id": False}
                ).run(cls._rdb_connection)

        # filter all desktops with a non existing booking
        with cls._rdb_context():
            bookings = list(
                r.table("domains")
                .get_all("desktop", index="kind_valid_booking")
                .filter(lambda desktop: desktop["booking_id"] != False)
                .pluck("booking_id")["booking_id"]
                .run(cls._rdb_connection)
            )
        with cls._rdb_context():
            existing_bookings = list(
                r.table("bookings")
                .get_all(r.args(bookings))["id"]
                .run(cls._rdb_connection)
            )
        nonexistent_bookings = [b for b in bookings if b not in existing_bookings]
        log.info(
            f"check_all_bookings Updating {len(nonexistent_bookings)} desktops with nonexistent bookings"
        )

        for i in range(0, len(nonexistent_bookings), batch_size):
            batch_ids = nonexistent_bookings[i : i + batch_size]
            with cls._rdb_context():
                r.table("domains").get_all(
                    r.args(batch_ids), index="booking_id"
                ).update({"booking_id": False}).run(cls._rdb_connection)

        # update desktops with current booking
        with cls._rdb_context():
            current_bookings = list(
                r.table("bookings")
                .get_all("desktop", index="item_type")
                .filter(
                    lambda booking: booking["start"] < r.now()
                    and booking["end"] > r.now()
                )
                .run(cls._rdb_connection)
            )
        for booking in current_bookings:
            with cls._rdb_context():
                r.table("domains").get(booking["item_id"]).update(
                    {"booking_id": booking["id"]}
                ).run(cls._rdb_connection)

        # update deployment desktops with current booking
        with cls._rdb_context():
            current_bookings = list(
                r.table("bookings")
                .get_all("deployment", index="item_type")
                .filter(
                    lambda booking: booking["start"] < r.now()
                    and booking["end"] > r.now()
                )
                .run(cls._rdb_connection)
            )
        for booking in current_bookings:
            with cls._rdb_context():
                r.table("domains").get_all(booking["item_id"], index="tag").update(
                    {"booking_id": booking["id"]}
                ).run(cls._rdb_connection)

        log.info("check_all_bookings Finished")
