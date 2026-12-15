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


import traceback

from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.desktop_events import DesktopEvents
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.bookings.bookings import BookingsProcessed
from isardvdi_common.lib.deployments.deployment_desktops import (
    DeploymentDesktopsProcessed,
)
from isardvdi_common.models.user import User
from rethinkdb import r


class DeploymentUsers(RethinkSharedConnection):
    _rdb_table = "deployments"

    @classmethod
    def get_users_info(cls, deployment_id):
        """
        Get a list of users who have access to the deployment and the total amount of users.
        This includes their name, their last access and the amount of started desktops.
        """
        deployment_users = cls.get_users(deployment_id)

        if not deployment_users:
            return []

        with cls._rdb_context():
            users_data = list(
                r.table("users")
                .get_all(r.args(deployment_users))
                .pluck("id", "name", "username", "photo", "active")
                .run(cls._rdb_connection)
            )

        user_map = {
            user["id"]: {
                "id": user["id"],
                "name": user["name"],
                "username": user["username"],
                "photo": user.get("photo"),
                # The same truth get_selected_users filters on, so a caller can
                # mark the allowed users a recreate will skip.
                "active": user.get("active") is True,
                "desktops_statuses": [],
                "desktops": [],
                "visible": False,
                "last_access": None,
                "_statuses": {},
            }
            for user in users_data
        }

        # One flat row per desktop, grouped in Python. |rows| is
        # users x desktops, exactly what gets serialized anyway, so this
        # costs no extra transfer and saves a round-trip over grouping
        # twice in ReQL.
        from isardvdi_common.models.deployment import Deployment

        matrix_rows = (
            DeploymentDesktopsProcessed.get_deployment_desktops_visibility_matrix(
                deployment_id,
                legacy_tag_desktop_id=Deployment.first_tag_desktop_id(deployment_id),
            )
        )
        for row in matrix_rows:
            entry = user_map.get(row["user"])
            if entry is None:
                continue
            entry["desktops"].append(
                {
                    "tag_desktop_id": row["tag_desktop_id"] or None,
                    "desktop_id": row["desktop_id"],
                    "name": row["name"],
                    "visible": bool(row["visible"]),
                    "status": row["status"],
                }
            )
            entry["_statuses"][row["status"]] = (
                entry["_statuses"].get(row["status"], 0) + 1
            )
            # "At least one visible", the same aggregate this field has
            # always carried.
            if row["visible"]:
                entry["visible"] = True
            if row["accessed"] is not None:
                entry["last_access"] = max(entry["last_access"] or 0, row["accessed"])

        for entry in user_map.values():
            entry["desktops_statuses"] = [
                {"status": status, "amount": amount}
                for status, amount in entry.pop("_statuses").items()
            ]

        return list(user_map.values())

    @classmethod
    def get_users(cls, deployment_id):
        with cls._rdb_context():
            deployment = (
                r.table(cls._rdb_table)
                .get(deployment_id)
                .pluck("allowed")
                .run(cls._rdb_connection)
            )

        allowed = deployment.get("allowed", {})
        user_ids = (
            allowed.get("users") if isinstance(allowed.get("users"), list) else []
        )
        group_ids = (
            allowed.get("groups") if isinstance(allowed.get("groups"), list) else []
        )

        with cls._rdb_context():
            groups_users_ids = list(
                r.table("users")
                .get_all(r.args(group_ids), index="group")
                .union(
                    r.table("users").get_all(
                        r.args(group_ids), index="secondary_groups"
                    )
                )["id"]
                .run(cls._rdb_connection)
            )

        return list(dict.fromkeys(user_ids + groups_users_ids))

    @classmethod
    def get_selected_users(
        cls,
        payload,
        selected,
        desktop_name=None,
        deployment_id=None,
        existing_desktops_error=False,
        include_existing_desktops=False,
        excluded_deployment_id=None,
    ):
        """Check who has to be created"""
        users = []

        group_users = []

        secondary_groups_users = []
        if selected["groups"] is not False:
            query_group_users = (
                r.table("users")
                .get_all(r.args(selected["groups"]), index="group")
                .filter(lambda user: user["active"].eq(True))
                .pluck("id", "username", "category", "group")
            )
            query_secondary_groups_users = (
                r.table("users")
                .get_all(r.args(selected["groups"]), index="secondary_groups")
                .filter(lambda user: user["active"].eq(True))
                .pluck("id", "username", "category", "group")
            )
            if payload["role_id"] != "admin":
                query_group_users = query_group_users.filter(
                    {"category": payload["category_id"]}
                )
                query_secondary_groups_users = query_secondary_groups_users.filter(
                    {"category": payload["category_id"]}
                )
            with cls._rdb_context():
                group_users = list(query_group_users.run(cls._rdb_connection))

            with cls._rdb_context():
                secondary_groups_users = list(
                    query_secondary_groups_users.run(cls._rdb_connection)
                )

        user_users = []
        if selected.get("users") is not False and selected.get("users"):
            with cls._rdb_context():
                query_user_users = (
                    r.table("users")
                    .get_all(r.args(selected["users"]), index="id")
                    .filter(lambda user: user["active"].eq(True))
                    .pluck("id", "username", "category", "group")
                )
            if payload["role_id"] != "admin":
                query_user_users = query_user_users.filter(
                    {"category": payload["category_id"]}
                )
            with cls._rdb_context():
                user_users = list(query_user_users.run(cls._rdb_connection))

        users = group_users + user_users + secondary_groups_users
        # Remove duplicate user dicts in list
        users = list({u["id"]: u for u in users}.values())

        """ DOES THE USERS ALREADY HAVE A DESKTOP WITH THIS NAME? """
        users_ids = [u["id"] for u in users]

        with cls._rdb_context():
            existing_desktops_data = list(
                r.table("domains")
                .get_all(r.args(users_ids), index="user")
                .filter(
                    lambda row: (
                        row["kind"].eq("desktop")
                        & (row["tag"].eq(deployment_id) if deployment_id else True)
                        & (
                            row["tag"].ne(excluded_deployment_id)
                            if excluded_deployment_id
                            else True
                        )
                        & (row["name"].eq(desktop_name) if desktop_name else True)
                    )
                )
                .pluck("id", "user", "username")
                .run(cls._rdb_connection)
            )

        existing_desktops = [u["user"] for u in existing_desktops_data]
        if len(existing_desktops):
            if existing_desktops_error:
                raise Error(
                    "conflict",
                    "This users already have a desktop with this name: "
                    + str(existing_desktops),
                    description_code="new_desktop_name_exists",
                    params={"users": existing_desktops, "name": desktop_name},
                )
            elif not include_existing_desktops:
                users = [u for u in users if u["id"] not in existing_desktops]
        return users

    @classmethod
    def check_no_scheduled_booking(cls, deployment_id: str) -> None:
        # Read the deployment's own bookings: its first desktop, which
        # ``_parse_booking`` reads, may have no vGPUs or be gone
        if BookingsProcessed.get_cached_deployment_bookings(deployment_id):
            raise Error(
                "precondition_required",
                "Can't change the users or vGPU profiles of a deployment with a scheduled booking",
                traceback.format_exc(),
                "cant_edit_booked_deployment",
            )

    @classmethod
    def assert_recipe_templates_usable(cls, deployment, exclude_tag_desktop_ids=()):
        """Raise 428 ``template_not_ready`` if a recipe's template is not ready.

        Creating the missing desktops derives them from every recipe's
        template, so this must run before an edit writes anything. Recipes
        in ``exclude_tag_desktop_ids`` are being deleted by the same edit and
        are skipped.
        """
        # Local import avoids a cycle.
        from isardvdi_common.lib.domains.desktops.desktops import DesktopsProcessed

        for recipe in deployment.get("create_dict") or []:
            if recipe.get("tag_desktop_id") in exclude_tag_desktop_ids:
                continue
            template_id = recipe.get("template")
            template = (
                Caches.get_document("domains", template_id) if template_id else None
            )
            if template:
                DesktopsProcessed.assert_template_usable(template)

    @staticmethod
    def same_allowed(stored: dict | None, sent: dict) -> bool:
        """Whether ``sent`` grants the deployment to the same users and groups.

        The edit form sends the stored alloweds back, and the apiv4 schema
        dedups lists through a set, so lists are compared without order.
        """

        def normalize(value):
            return frozenset(value) if isinstance(value, list) else value

        stored = stored or {}
        return all(
            normalize(stored.get(key, False)) == normalize(sent.get(key, False))
            for key in ("users", "groups")
        )

    @classmethod
    def edit_deployment_users(
        cls, payload, deployment_id, allowed, *, create_desktops=True
    ) -> list[str]:
        """Save the alloweds, delete the removed users' desktops and return
        the ids of the users the edit adds.

        Only the added users get desktops: a desktop the owner deleted stays
        deleted until the deployment is recreated.
        """
        deployment = Caches.get_document("deployments", deployment_id)
        if not deployment:
            raise Error(
                "not_found",
                "Not found deployment id to edit its users: " + str(deployment_id),
                description_code="not_found",
            )
        with cls._rdb_context():
            deployment = (
                r.table("deployments").get(deployment_id).run(cls._rdb_connection)
            )

        if cls.same_allowed(deployment.get("allowed"), allowed):
            return []

        # Reject before mutating ``allowed`` below.
        cls.assert_recipe_templates_usable(deployment)

        # Local import to avoid the deployments <-> deployment_users
        # circular module dependency.
        from isardvdi_common.lib.deployments.deployments import (  # noqa: E501
            DeploymentsProcessed,
        )

        cls.check_no_scheduled_booking(deployment_id)
        with cls._rdb_context():
            r.table("deployments").get(deployment_id).update(
                {
                    "allowed": allowed,
                }
            ).run(cls._rdb_connection)
        Caches.invalidate_cache("deployments", deployment_id)

        old_users = cls.get_selected_users(
            payload,
            deployment.get("allowed"),
            deployment_id=deployment_id,
            existing_desktops_error=False,
            include_existing_desktops=True,
        )
        new_users = cls.get_selected_users(
            payload,
            allowed,
            deployment_id=deployment_id,
            existing_desktops_error=False,
            include_existing_desktops=True,
        )

        with cls._rdb_context():
            desktops_ids = list(
                r.table("domains")
                .get_all(
                    r.args(
                        [
                            ["desktop", user["id"], deployment_id]
                            for user in old_users
                            if user not in new_users
                        ]
                    ),
                    index="kind_user_tag",
                )
                .pluck("id")["id"]
                .run(cls._rdb_connection)
            )
        if len(desktops_ids):
            DesktopEvents.deployment_delete_desktops(
                agent_id=payload["user_id"],
                desktops_ids=desktops_ids,
                permanent=True,
            )

        old_user_ids = {user["id"] for user in old_users}
        added_user_ids = [
            user["id"] for user in new_users if user["id"] not in old_user_ids
        ]
        if create_desktops and added_user_ids:
            DeploymentsProcessed.create_added_desktops(
                payload, deployment_id, user_ids=added_user_ids
            )
        return added_user_ids
