#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2025 Naomi Hidalgo Piñar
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


import traceback
from typing import List

from isardvdi_common.connections.rethink_base import PydanticBase, pydantic_optional
from isardvdi_common.connections.rethink_custom_base_factory import RethinkCustomBase
from isardvdi_common.helpers.alloweds import Alloweds
from isardvdi_common.helpers.caches import Caches
from isardvdi_common.helpers.log import logger
from rethinkdb import r

from ..helpers.desktop_events import DesktopEvents
from ..schemas.deployment import CreateDictDeployment
from ..schemas.shared.allowed import Allowed
from ..schemas.shared.image import Image


class DeploymentModel(PydanticBase):
    name: str = None
    description: str | None = None
    tag: str = None
    tag_visible: bool = False
    user: str = None
    allowed: Allowed = None
    co_owners: List[str] | None = None
    create_dict: List[CreateDictDeployment] = None
    user_permissions: List[str] = []
    kind: str = None
    image: Image = None
    bastion: dict | None = None


@pydantic_optional
class DeploymentUpdateModel(DeploymentModel):
    pass


class Deployment(RethinkCustomBase):
    """
    Manage Deployment Objects

    Use constructor with keyword arguments to create new Deployment Objects or
    update an existing one using id keyword. Use constructor with id as
    first argument to create an object representing an existing Deployment Object.
    """

    _rdb_table = "deployments"

    _rdb_table_schema = DeploymentModel

    def toggle_visible(self, stop_started_domains=True):
        from isardvdi_common.helpers.error_factory import Error

        # Only the "self.id not in the deployments table" case should map
        # to 404. Any other error (connection, permissions, stream
        # failure) is a real server fault and must propagate, not be
        # re-dressed as "deployment not found".
        if not self.__class__.exists(self.id):
            raise Error(
                "not_found",
                "Deployment id not found: " + str(self.id),
                description_code="not_found" + str(self.id),
            )
        try:
            visible = not self.tag_visible
            if visible:
                stop_started_domains = False
            with self._rdb_context():
                r.table("domains").get_all(self.id, index="tag").update(
                    {"tag_visible": visible}
                ).run(self._rdb_connection)
            self.tag_visible = visible
            Caches.invalidate_cache("deployments", self.id)
            # Feeds ``visible_desktops`` on the deployments LIST view with a
            # 1s TTL; without this the counter lags a full second behind.
            Caches.clear_get_cached_deployment_desktops_cache()
        except Exception:
            logger.error(
                "toggle_visible failed for deployment %s: %s",
                self.id,
                traceback.format_exc(),
            )
            raise

        if stop_started_domains:
            with self._rdb_context():
                desktops_ids = list(
                    r.table("domains")
                    .get_all(self.id, index="tag")["id"]
                    .run(self._rdb_connection)
                )
                DesktopEvents.desktops_stop(desktops_ids, force=True)

    @classmethod
    def first_tag_desktop_id(cls, deployment_id):
        """``create_dict[0].tag_desktop_id``, or ``False`` on a legacy row.

        This is the desktop upgrade.py v184/v197 backfilled onto every
        pre-release-184 domain, so it is also the one a domain still
        carrying ``tag_desktop_id: False`` belongs to.
        """
        with cls._rdb_context():
            create_dict = (
                r.table(cls._rdb_table)
                .get(deployment_id)
                .get_field("create_dict")
                .default([])
                .run(cls._rdb_connection)
            )
        if not create_dict:
            return False
        return create_dict[0].get("tag_desktop_id", False)

    @classmethod
    def recompute_tag_visible(cls, deployment_id, fallback=None):
        """Re-derive the deployment master flag from its desktops.

        ``tag_visible`` is the OR over the tagged domains: True when at least
        one desktop is visible. AND would make a partially hidden deployment
        vanish from every user's shared list (lib/deployments/deployments.py
        ``.filter({"tag_visible": True})``) and 403 them at
        dependencies/alloweds.py.

        ``fallback`` applies only when the deployment has no desktops yet, so
        a freshly created one can still be flagged visible for
        ``create_deployment_desktops`` to seed from.
        """
        with cls._rdb_context():
            counts = (
                r.table("domains")
                .get_all(deployment_id, index="tag")
                .filter({"kind": "desktop"})
                .map(
                    lambda domain: {
                        "existing": 1,
                        "visible": r.branch(domain["tag_visible"].default(False), 1, 0),
                    }
                )
                .reduce(
                    lambda a, b: {
                        "existing": a["existing"].add(b["existing"]),
                        "visible": a["visible"].add(b["visible"]),
                    }
                )
                .default({"existing": 0, "visible": 0})
                .run(cls._rdb_connection)
            )

        existing = counts["existing"]
        visible_desktops = counts["visible"]
        tag_visible = visible_desktops > 0
        if existing == 0 and fallback is not None:
            tag_visible = bool(fallback)

        with cls._rdb_context():
            r.table(cls._rdb_table).get(deployment_id).update(
                {"tag_visible": tag_visible}
            ).run(cls._rdb_connection)
        Caches.invalidate_cache("deployments", deployment_id)

        return {
            "tag_visible": tag_visible,
            "visible_desktops": visible_desktops,
            "existing_desktops": existing,
        }

    @classmethod
    def get(cls, id):
        # TODO(separate-common-classes): remove this as it will be implemented in the RethinkBase class
        """
        Get a deployment by its ID
        """
        with cls._rdb_context():
            deployment = r.table(cls._rdb_table).get(id).run(cls._rdb_connection)
        return deployment

    ##### TODO: Check the following methods for correctness and completeness #####

    def check_desktops_started(self):
        from isardvdi_common.helpers.error_factory import Error

        with self._rdb_context():
            started_desktops = list(
                r.table("domains")
                .get_all(self.id, index="tag")
                .filter(
                    lambda desktop: r.not_(
                        r.expr(["Stopped", "Failed", "Unknown"]).contains(
                            desktop["status"]
                        )
                    )
                )
                .pluck("status")
                .run(self._rdb_connection)
            )
        if len(started_desktops) > 0:
            raise Error(
                "precondition_required",
                "The deployment " + str(self.id) + " desktops must be stopped ",
                description_code="deployment_stop",
            )
        if any(
            [desktop["status"].startswith("Creating") for desktop in started_desktops]
        ):
            raise Error(
                "precondition_required",
                "The deployment " + str(self.id) + " desktops are being created",
                description_code="deployment_stop",
            )

    def get_co_owners(self):
        from isardvdi_common.helpers.error_factory import Error

        try:
            with self._rdb_context():
                deployment = (
                    r.table("deployments").get(self.id).run(self._rdb_connection)
                )
            return {
                "owner": Alloweds.get_allowed({"users": [deployment.get("user")]})[
                    "users"
                ][0],
                "co_owners": Alloweds.get_allowed(
                    {"users": deployment.get("co_owners")}
                )["users"],
            }
        except Exception:
            raise Error(
                "not_found",
                f"Not found deployment id to get co-owners: {self.id}",
                description_code="not_found",
            )

    def update_co_owners(self, co_owners: list):
        from isardvdi_common.helpers.error_factory import Error

        try:
            with self._rdb_context():
                deployment = (
                    r.table("deployments").get(self.id).run(self._rdb_connection)
                )
        except Exception:
            raise Error(
                "not_found",
                f"Not found deployment id to update co-owners: {self.id}",
                description_code="not_found",
            )

        try:
            owner = deployment.get("user")
            if owner in co_owners:
                co_owners.remove(owner)

            with self._rdb_context():
                co_owners = (
                    r.table("users")
                    .get_all(r.args(co_owners))
                    .filter(lambda doc: doc["role"].ne("user"))
                    .pluck("id")
                    .map(lambda doc: doc["id"])
                    .coerce_to("array")
                    .run(self._rdb_connection)
                )

            with self._rdb_context():
                r.table("deployments").get(self.id).update(
                    {"co_owners": co_owners}
                ).run(self._rdb_connection)
            Caches.invalidate_cache("deployments", self.id)
        except Exception:
            raise Error(
                "internal_server",
                f"Unable to update co-owners for deployment: {self.id}",
                description_code="unable_to_update",
            )

    def get_deployment_permissions(self):
        # ``Caches.get_document(..., keys=[<single>])`` returns the
        # *unwrapped* value of that single field directly, not a
        # row dict (cf. caches.py: ``return copy.deepcopy(data.get(
        # keys[0], None))``). So ``users_permissions`` is the list
        # itself (or None) — never ``{"user_permissions": [...]}``.
        #
        # The previous ``users_permissions.get(...)`` call therefore
        # crashed with AttributeError as soon as the field actually
        # contained a list. None means either the deployment doesn't
        # exist OR the field is missing on a legacy row; both cases
        # collapse to an empty list for the edit form, which is the
        # contract the old-frontend permissions store expects.
        users_permissions = Caches.get_document(
            "deployments", self.id, ["user_permissions"]
        )
        return users_permissions or []

    def get_deployment_details_hardware(self):
        with self._rdb_context():
            hardware = (
                r.table("deployments")
                .get(self.id)
                .pluck("create_dict")["create_dict"][0]
                .merge(
                    lambda domain: {
                        "video_name": domain["hardware"]["videos"].map(
                            lambda video: r.table("videos").get(video)["name"]
                        ),
                        "boot_name": domain["hardware"]["boot_order"].map(
                            lambda boot_order: r.table("boots").get(boot_order)["name"]
                        ),
                        "reservable_name": r.branch(
                            domain["reservables"]["vgpus"].default(None),
                            domain["reservables"]["vgpus"].map(
                                lambda reservable: r.table("reservables_vgpus").get(
                                    reservable
                                )["name"]
                            ),
                            False,
                        ),
                    }
                )
                .run(self._rdb_connection)
            )
        if "interfaces" in hardware["hardware"]:
            interfaces = hardware["hardware"]["interfaces"]
            hardware["hardware"]["interfaces"] = []
            # Loop instead of a get_all query to keep the interfaces array order
            for interface in interfaces:
                with self._rdb_context():
                    hardware["hardware"]["interfaces"].append(
                        r.table("interfaces")
                        .get(interface)
                        .pluck("id", "name")
                        .run(self._rdb_connection)
                    )
        if "isos" in hardware["hardware"]:
            isos = hardware["hardware"]["isos"]
            hardware["hardware"]["isos"] = []
            # Loop instead of a get_all query to keep the isos array order
            for iso in isos:
                with self._rdb_context():
                    hardware["hardware"]["isos"].append(
                        r.table("media")
                        .get(iso["id"])
                        .pluck("id", "name")
                        .run(self._rdb_connection)
                    )
        if "floppies" in hardware["hardware"]:
            with self._rdb_context():
                hardware["hardware"]["floppies"] = list(
                    r.table("media")
                    .get_all(
                        r.args([i["id"] for i in hardware["hardware"]["floppies"]]),
                        index="id",
                    )
                    .pluck("id", "name")
                    .run(self._rdb_connection)
                )
        hardware["hardware"]["memory"] = hardware["hardware"]["memory"] / 1048576
        return hardware

    def stop(self):
        from isardvdi_common.helpers.error_factory import Error

        try:
            with self._rdb_context():
                domains_ids = [
                    d["id"]
                    for d in r.table("domains")
                    .get_all(self.id, index="tag")
                    .pluck("id")
                    .run(self._rdb_connection)
                ]
        except Exception:
            raise Error(
                "not_found",
                "Deployment id not found: " + str(self.id),
                description_code="not_found" + str(self.id),
            )

        DesktopEvents.desktops_stop(domains_ids, force=True)

    @classmethod
    def get_deployments_with_resource(cls, table, item):
        """Get deployments that use a specific resource"""
        if table in ["media", "reservables_vgpus", "interfaces", "boots", "videos"]:
            indexes = {
                "media": "isos",
                "reservables_vgpus": "vgpus",
                "interfaces": "interfaces",
                "boots": "boot_order",
                "videos": "videos",
            }
            if table == "media":
                deployments = r.table("deployments").filter(
                    lambda deployment: deployment["create_dict"].contains(
                        lambda create_item: create_item["hardware"]["isos"]
                        .default([])
                        .contains(lambda media: media["id"].eq(item["id"]))
                        | create_item["hardware"]["floppies"]
                        .default([])
                        .contains(lambda media: media["id"].eq(item["id"]))
                    )
                )
            else:
                deployments = r.table("deployments").get_all(
                    item["id"], index=indexes[table]
                )
            with cls._rdb_context():
                return list(
                    deployments.eq_join("user", r.table("users"))
                    .pluck(
                        {
                            "left": {"id": True},
                            "right": {
                                "id": True,
                                "group": True,
                                "category": True,
                                "role": True,
                            },
                        }
                    )
                    .map(
                        lambda doc: {
                            "id": doc["left"]["id"],
                            "user_data": {
                                "role_id": doc["right"]["role"],
                                "category_id": doc["right"]["category"],
                                "group_id": doc["right"]["group"],
                                "user_id": doc["right"]["id"],
                            },
                        }
                    )
                    .run(cls._rdb_connection)
                )
        else:
            from isardvdi_common.helpers.error_factory import Error

            raise Error(
                "forbidden",
                "Table without deployments",
            )
