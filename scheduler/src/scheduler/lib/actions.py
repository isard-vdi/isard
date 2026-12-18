#
#   Copyright © 2022 Josep Maria Viñolas Auquer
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

import time

from rethinkdb import RethinkDB

from scheduler import app

r = RethinkDB()
import os
import pickle
import tarfile
import traceback

from .flask_rethink import RDB
from .log import log

db = RDB(app)
db.init_app(app)

from datetime import datetime, timedelta

BATCH_SIZE = 50000

from isardvdi_apiv4_client.api.role_admin import (
    admin_delete_old_tasks_auto,
    admin_logs_desktops_delete,
    admin_logs_users_delete,
    admin_notify_desktop,
    admin_notify_user_desktop,
    admin_storage_reconcile,
    admin_storage_refresh_running_sizes,
    admin_usage_consolidate,
    convert_storage,
    delete_cutoff_time_surpassed,
)
from isardvdi_apiv4_client.api.role_admin import (
    delete_expired_user_notifications_data as delete_expired_notifications,
)
from isardvdi_apiv4_client.api.role_admin import (
    delete_old_entries,
    move_storage_by_path,
    recycle_bin_add_unused_items,
    retry_all_failed_tasks,
    rsync_storage_to_path,
)
from isardvdi_apiv4_client.api.role_advanced import (
    increase_storage_size,
    stop_all_desktops_in_deployment,
)
from isardvdi_apiv4_client.api.role_user import delete_desktop, stop_desktop
from isardvdi_apiv4_client.models import (
    AdminStorageReconcileRequest,
    NotifyDesktopRequest,
    NotifyDesktopRequestParamsType0,
    NotifyUserDesktopRequest,
    NotifyUserDesktopRequestParamsType0,
    StorageConvertRequest,
    StorageMoveByPathRequest,
    StorageRsyncToPathRequest,
)
from isardvdi_apiv4_client_auth import ApiV4Error, build_client, raise_for_status
from isardvdi_common.lib.gpu_pool_policy import canonical_suffix, profile_suffix_from_id
from isardvdi_common.lib.storage.migration_run import (
    advance as storage_migration_advance,
)
from isardvdi_common.models.storage_migration import MigrationStatus, StorageMigration

from .api_client import ApiClient
from .desktop_messages import format_message, saved_lang
from .exceptions import Error

engine_client = ApiClient("engine")
scheduler_client = ApiClient("scheduler")

#: F2: bound the recurring storage-action retry so a desktop that never stops
#: cannot keep a storage action (move/convert/...) pending forever. After this
#: many `desktops_not_stopped` deferrals the action is abandoned and surfaced.
STG_ACTION_MAX_ATTEMPTS = 60


GPU_NOTIFY_DEFAULT_MESSAGE = "This desktop will be stopped soon"


def _qmp_notify(desktop_id, message):
    engine_client.post(
        "/engine/qmp/notify/" + desktop_id,
        {"desktop_id": desktop_id, "message": message},
    )


def _card_keeps_profile(engine_profile, subitem_id):
    """True when a plan boundary leaves the card on the profile it already runs."""
    if not subitem_id or not isinstance(engine_profile, dict):
        return False
    current = engine_profile.get("vgpu_profile")
    if not current:
        return False
    return canonical_suffix(current) == profile_suffix_from_id(subitem_id)


def _stg_action_should_abandon(attempts, max_attempts=STG_ACTION_MAX_ATTEMPTS):
    """Whether a storage action has been deferred too many times to keep
    retrying (pure)."""
    return attempts is not None and attempts >= max_attempts


def _bump_stg_action_attempts(job_id):
    """Increment and return the desktops_not_stopped retry count stored on the
    storage-action job row, or ``None`` if the job row is gone."""
    with app.app_context():
        updated = (
            r.table("scheduler_jobs")
            .get(job_id)
            .update(
                {"stg_attempts": r.row["stg_attempts"].default(0).add(1)},
                return_changes=True,
            )
            .run(db.conn)
        )
    try:
        return updated["changes"][0]["new_val"]["stg_attempts"]
    except (KeyError, IndexError, TypeError):
        return None


def _user_lang(user_id):
    """Return the language saved by the user, or None when unset or unreadable."""

    def read():
        with app.app_context():
            return r.table("users").get(user_id).pluck("lang").run(db.conn)

    return saved_lang(read, user_id)


class Actions:
    def consolidate_consumptions_kwargs():
        return []

    def consolidate_consumptions():
        with build_client("isard-scheduler") as client:
            resp = admin_usage_consolidate.sync_detailed(client=client)
            raise_for_status(resp)

    def storage_migration_tick_kwargs(**kwargs):
        return []

    def storage_migration_tick(**kwargs):
        """Drive every RUNNING storage-disk migration one drain-cycle forward.

        Registered as a recurring interval job (no leader lock — the scheduler
        is the singleton orchestrator that owns this loop). Each invocation
        advances every running job past all immediately-doable steps and stops
        as soon as every tree is only waiting on an in-flight RQ task; the next
        invocation resumes once those finish. The ledger is the source of truth,
        so this is crash-safe and idempotent across invocations.

        window_closed jobs are ticked too: the tick re-evaluates the window each
        time and flips them back to running once the window reopens.
        finishing_tree (canceling) jobs are ticked so the in-flight tree drains
        and the job becomes canceled. scheduled (recurring, between occurrences)
        jobs are ticked so the reconciler can detect the next occurrence, re-scan
        and drain — a scheduled job never self-terminates, only Cancel ends it.
        """
        try:
            running = (
                StorageMigration.ids_by_status(MigrationStatus.RUNNING.value)
                + StorageMigration.ids_by_status(MigrationStatus.WINDOW_CLOSED.value)
                + StorageMigration.ids_by_status(MigrationStatus.FINISHING_TREE.value)
                + StorageMigration.ids_by_status(MigrationStatus.SCHEDULED.value)
                + StorageMigration.ids_by_status(MigrationStatus.BUDGET_REACHED.value)
                # paused too: a load-paused adaptive job auto-resumes when load
                # clears; advance() skips a manual/failure pause as not_drivable.
                + StorageMigration.ids_by_status(MigrationStatus.PAUSED.value)
            )
        except Exception:
            log.error(
                "storage_migration_tick: cannot list running migrations: "
                + traceback.format_exc()
            )
            return
        for mid in running:
            try:
                # The reconciler drain now lives in migration_run.advance(), which
                # owns the per-migration lease + bounded drain and is the single
                # serialized entry point. This periodic sweep is the crash-safety
                # BACKSTOP, so it enables dead-worker resume detection
                # (check_abandon=True).
                storage_migration_advance(mid, check_abandon=True)
            except Exception:
                log.error(
                    f"storage_migration_tick: migration {mid} failed: "
                    + traceback.format_exc()
                )

    def storage_pending_actions_sweep_kwargs(**kwargs):
        return []

    def storage_pending_actions_sweep(**kwargs):
        """Opt-in nightly pass over disks carrying a pending action. The cron is
        only registered while the admin has it enabled; re-checked here so a
        stale job no-ops. Delegates one pass to apiv4, which selects ready disks
        by index within the configured budget and enqueues the matching tasks."""
        try:
            with app.app_context():
                config = (
                    r.table("config")
                    .get(1)
                    .get_field("storage_sweep")
                    .default({})
                    .run(db.conn)
                )
        except Exception:
            config = {}
        if not config.get("enabled"):
            log.info("storage_pending_actions_sweep: disabled, nothing to do")
            return
        try:
            with build_client("isard-scheduler") as client:
                resp = client.get_httpx_client().request(
                    "post", "/api/v4/admin/storage/sweep/run", json={}
                )
                raise_for_status(resp)
                summary = resp.json() if resp.content else {}
            log.info("storage_pending_actions_sweep summary: %s", summary)
        except Exception:
            log.error("storage_pending_actions_sweep failed: " + traceback.format_exc())

    def refresh_running_storage_sizes_kwargs():
        return []

    def refresh_running_storage_sizes():
        # Re-measure qemu-img-info for the disks of currently-running
        # desktops, so a long-running desktop's stored actual-size does
        # not stay frozen at its last stop. Best-effort, lowest priority.
        with build_client("isard-scheduler") as client:
            resp = admin_storage_refresh_running_sizes.sync_detailed(client=client)
            raise_for_status(resp)

    def storage_reconcile_kwargs():
        return [{"name": "apply", "type": "boolean"}]

    def storage_reconcile(**kwargs):
        # apply comes from the job kwargs so an admin flips report->correct from
        # the scheduler view (apply: true); absent means report + metrics only.
        apply = bool(kwargs.get("apply", False))
        with build_client("isard-scheduler") as client:
            resp = admin_storage_reconcile.sync_detailed(
                client=client, body=AdminStorageReconcileRequest(apply=apply)
            )
            raise_for_status(resp)

    def desktop_notify(**kwargs):
        # Send to frontend
        with build_client("isard-scheduler") as client:
            resp = admin_notify_user_desktop.sync_detailed(
                client=client,
                body=NotifyUserDesktopRequest(
                    user_id=kwargs["user_id"],
                    type_=kwargs["msg"]["type"],
                    msg_code=kwargs["msg"]["msg_code"],
                    params=NotifyUserDesktopRequestParamsType0.from_dict(
                        kwargs["msg"]["params"]
                    ),
                ),
            )
            raise_for_status(resp)

            resp = admin_notify_desktop.sync_detailed(
                client=client,
                body=NotifyDesktopRequest(
                    desktop_id=kwargs["desktop_id"],
                    type_=kwargs["msg"]["type"],
                    msg_code=kwargs["msg"]["msg_code"],
                    params=NotifyDesktopRequestParamsType0.from_dict(
                        kwargs["msg"]["params"]
                    ),
                ),
            )
            raise_for_status(resp)

        # Send to QMP
        engine_client.post(
            "/engine/qmp/notify/" + kwargs["desktop_id"],
            {
                "desktop_id": kwargs["desktop_id"],
                "message": format_message(
                    kwargs["msg"]["msg_code"],
                    _user_lang(kwargs["user_id"]),
                    kwargs["msg"]["params"],
                ),
            },
        )

    def desktop_stop(**kwargs):
        try:
            with build_client("isard-scheduler") as client:
                resp = stop_desktop.sync_detailed(
                    client=client, desktop_id=kwargs["desktop_id"]
                )
                raise_for_status(resp)
        except:
            log.error(
                "Exception when stopping desktop "
                + kwargs["desktop_id"]
                + ": "
                + traceback.format_exc()
            )

    def stop_domains():
        with app.app_context():
            r.table("domains").get_all("Started", index="status").update(
                {"status": "Stopping"}
            ).run(db.conn)

    def stop_domains_without_viewer_kwargs():
        return []

    def stop_domains_without_viewer():
        with app.app_context():
            r.table("domains").get_all("Started", index="status").filter(
                {"viewer": {"client_since": False}}
            ).update({"status": "Stopping"}).run(db.conn)

    def stop_shutting_down_desktops_kwargs():
        return []

    def stop_shutting_down_desktops():
        with app.app_context():
            domains = (
                r.table("domains")
                .get_all("Shutting-down", index="status")
                .pluck("id", "accessed")
                .run(db.conn)
            )
        t = int(time.time())

        ids_list = [d["id"] for d in domains if d["accessed"] + 1.9 * 60 < t]
        for i in range(0, len(ids_list), BATCH_SIZE):
            batch_ids = ids_list[i : i + BATCH_SIZE]
            with app.app_context():
                r.table("domains").get_all(r.args(batch_ids)).update(
                    {"status": "Stopping", "accessed": int(time.time())}
                ).run(db.conn)

    def check_ephimeral_status_kwargs():
        return []

    def check_ephimeral_status():
        with app.app_context():
            domains = (
                r.table("domains")
                .get_all("Started", index="status")
                .has_fields("ephimeral")
                .pluck("id", "ephimeral", "history_domain")
                .run(db.conn)
            )
        t = int(time.time())
        ids_list = [
            d["id"]
            for d in domains
            if d["history_domain"][0]["when"] + int(d["ephimeral"]["minutes"]) * 60 < t
        ]
        for i in range(0, len(ids_list), BATCH_SIZE):
            batch_ids = ids_list[i : i + BATCH_SIZE]
            with app.app_context():
                r.table("domains").get_all(r.args(batch_ids)).update(
                    {"status": d["ephimeral"]["action"]}
                ).run(db.conn)

    def domain_qmp_notification_kwargs(**kwargs):
        return [
            {
                "id": "domain_id",
                "name": "Domain ID",
                "placeholder": "Domain to be notified",
                "element": "select2",
                "ajax": {
                    "type": "POST",
                    "url": "/items/alloweds/term/domains",
                    "url_id": None,
                    "data": {"pluck": ["id", "name"]},
                    "ids": "id",
                    "values": "name",
                },
            },
            {
                "id": "message",
                "name": "Message",
                "placeholder": "Message to be sent",
                "element": "textarea",
            },
        ]

    def domain_qmp_notification(**kwargs):
        _qmp_notify(kwargs["domain_id"], kwargs["message"])

    def deployment_qmp_notification_kwargs(**kwargs):
        return [
            {
                "id": "deployment_id",
                "name": "Deployment ID",
                "placeholder": "Deployment desktops to be notified",
                "element": "select2",
                "ajax": {
                    "type": "POST",
                    "url": "/items/alloweds/term/deployments",
                    "url_id": None,
                    "data": {"pluck": ["id", "name"]},
                    "ids": "id",
                    "values": "name",
                },
            },
            {
                "id": "message",
                "name": "Message",
                "placeholder": "Message to be sent",
                "element": "textarea",
            },
        ]

    def deployment_qmp_notification(**kwargs):
        with app.app_context():
            deployment = (
                r.table("deployments").get(kwargs["deployment_id"]).run(db.conn)
            )
        if not deployment:
            log.error("Deployment id " + kwargs["deployment_id"] + " not found")
            raise Error(
                "not_found", "Deployment id " + kwargs["deployment_id"] + " not found"
            )
        with app.app_context():
            domains_ids = (
                r.table("domains")
                .get_all(kwargs["deployment_id"], index="tag")["id"]
                .coerce_to("array")
                .run(db.conn)
            )
        for domain_id in domains_ids:
            _qmp_notify(domain_id, kwargs["message"])

    ### GPUS SPECIFICS
    def gpu_desktops_notify_kwargs(**kwargs):
        return [
            {
                "id": "item_id",
                "name": "GPU phy id",
                "placeholder": "gpu physical_device",
                "element": "input",
                "ajax": {
                    "type": "GET",
                    "url": "/admin/reservables/gpus",
                    "url_id": None,
                    "data": {},
                    "ids": "physical_device",
                    "values": "name",
                },
            },
            {
                "id": "message",
                "name": "Message",
                "placeholder": "message to send to domains using this gpu",
                "element": "textarea",
            },
        ]

    def gpu_desktops_notify(**kwargs):
        with app.app_context():
            gpu_device = (
                r.table("gpus")
                .get(kwargs["item_id"])
                .pluck("physical_device")
                .run(db.conn)["physical_device"]
            )
        if not gpu_device:
            raise Error(
                "bad_request",
                "The gpu "
                + kwargs["item_id"]
                + " has no associated physical_device right now!",
                traceback.format_exc(),
            )

        if kwargs.get("subitem_id") and _card_keeps_profile(
            engine_client.get("/engine/profile/gpu/" + gpu_device),
            kwargs["subitem_id"],
        ):
            log.info(
                "-> Gpu "
                + gpu_device
                + " keeps profile "
                + str(kwargs["subitem_id"])
                + ", desktops not notified."
            )
            return
        domains_ids = engine_client.get(
            "/engine/profile/gpu/started_domains/" + gpu_device
        )
        log.debug("-> We got " + str(domains_ids) + " domains id to be notified...")
        message = kwargs.get("message") or GPU_NOTIFY_DEFAULT_MESSAGE
        for domain_id in domains_ids:
            try:
                _qmp_notify(domain_id, message)
            except Exception:
                log.error(
                    "Could not notify desktop "
                    + domain_id
                    + ": "
                    + traceback.format_exc()
                )

    def gpu_desktops_destroy_kwargs(**kwargs):
        return [
            {
                "id": "item_id",
                "name": "GPU name",
                "placeholder": "gpu physical_device to destroy domains using it",
                "element": "select",
                "ajax": {
                    "type": "GET",
                    "url": "/admin/reservables/gpus",
                    "url_id": None,
                    "data": {},
                    "ids": "id",
                    "values": "name",
                },
            },
        ]

    def gpu_desktops_destroy(**kwargs):
        with app.app_context():
            gpu_device = (
                r.table("gpus")
                .get(kwargs["item_id"])
                .pluck("physical_device")
                .run(db.conn)["physical_device"]
            )
        if not gpu_device:
            raise Error(
                "bad_request",
                "The gpu "
                + kwargs["item_id"]
                + " has no associated physical_device right now!",
                traceback.format_exc(),
            )

        if kwargs.get("subitem_id") and _card_keeps_profile(
            engine_client.get("/engine/profile/gpu/" + gpu_device),
            kwargs["subitem_id"],
        ):
            log.info(
                "-> Gpu "
                + gpu_device
                + " keeps profile "
                + str(kwargs["subitem_id"])
                + ", desktops left running."
            )
            return
        domains_ids = engine_client.get(
            "/engine/profile/gpu/started_domains/" + gpu_device
        )
        log.debug("-> We got " + str(domains_ids) + " domains id to be destroyed...")

        for domain_id in domains_ids:
            try:
                with build_client("isard-scheduler") as client:
                    resp = stop_desktop.sync_detailed(
                        client=client, desktop_id=domain_id
                    )
                    raise_for_status(resp)
                    log.debug(
                        "-> Stopping domain " + domain_id + ": " + str(resp.parsed)
                    )
            except:
                log.error(
                    "Exception when stopping domain "
                    + domain_id
                    + ": "
                    + traceback.format_exc()
                )

    def gpu_profile_set_kwargs(**kwargs):
        return [
            {
                "id": "item_id",
                "name": "GPU phy ID",
                "placeholder": "GPU physical id to set profile",
                "element": "select",
                "ajax": {
                    "type": "GET",
                    "url": "/admin/reservables/gpus",
                    "url_id": None,
                    "data": {},
                    "ids": "physical_device",
                    "values": "name",
                },
            },
            {
                "id": "subitem_id",
                "name": "GPU profile ID",
                "placeholder": "GPU profile to be set",
                "element": "select",
                "ajax": {
                    "type": "GET",
                    "url": "/admin/reservables/enabled/gpus",
                    "url_id": "item_id",
                    "data": {},
                    "ids": "id",
                    "values": "name",
                },
            },
        ]

    def gpu_profile_set(**kwargs):
        # Will set profile_id on selected card.
        with app.app_context():
            gpu_device = (
                r.table("gpus")
                .get(kwargs["item_id"])
                .pluck("physical_device")
                .run(db.conn)["physical_device"]
            )
        if not gpu_device:
            log.error(
                "The gpu "
                + kwargs["item_id"]
                + " has no associated physical_device right now!"
            )
            return

        answer = engine_client.get("/engine/profile/gpu/" + gpu_device)
        # Compare the card's applied profile to the booked reservable's BARE
        # suffix: drop any "~<variant>" qualifier and canonicalize (a plain
        # split("-")[-1] would keep "1_24Q~lab" / mis-split dash-form "1-2Q",
        # falsely differ from the card's "1_24Q", and trigger a needless re-carve
        # that empties the mdev pool and races the desktop start).
        if answer.get("vgpu_profile") and canonical_suffix(
            answer["vgpu_profile"]
        ) == profile_suffix_from_id(kwargs["subitem_id"]):
            raise Error(
                "bad_request",
                "-> The actual profile at vgpu is the same we want to put: "
                + str(kwargs["subitem_id"])
                + ", so doing nothing.",
            )

        answer = engine_client.put(
            "/engine/profile/gpu/" + gpu_device,
            {"profile_id": kwargs["subitem_id"]},
        )
        log.debug(
            "-> Profile "
            + kwargs["subitem_id"]
            + " set to gpu "
            + gpu_device
            + ": "
            + str(answer)
        )

    def domain_reservable_set_kwargs(**kwargs):
        return []

    def domain_reservable_set(**kwargs):
        if kwargs["item_type"] == "deployment":
            with app.app_context():
                r.table("domains").get_all(kwargs["item_id"], index="tag").update(
                    {"booking_id": kwargs["booking_id"]}
                ).run(db.conn)
            if not kwargs["booking_id"]:
                try:
                    with build_client("isard-scheduler") as client:
                        resp = stop_all_desktops_in_deployment.sync_detailed(
                            client=client, deployment_id=kwargs["item_id"]
                        )
                        raise_for_status(resp)
                        log.debug(
                            "-> Stopping deployment "
                            + kwargs["item_id"]
                            + " desktops: "
                            + str(resp.parsed)
                        )
                except:
                    log.error(
                        "Exception when stopping deployment "
                        + kwargs["item_id"]
                        + " desktops: "
                        + traceback.format_exc()
                    )

        if kwargs["item_type"] == "desktop":
            with app.app_context():
                r.table("domains").get(kwargs["item_id"]).update(
                    {"booking_id": kwargs["booking_id"]}
                ).run(db.conn)
            if not kwargs["booking_id"]:
                try:
                    with build_client("isard-scheduler") as client:
                        resp = stop_desktop.sync_detailed(
                            client=client, desktop_id=kwargs["item_id"]
                        )
                        raise_for_status(resp)
                        log.debug(
                            "-> Stopping desktop "
                            + kwargs["item_id"]
                            + ": "
                            + str(resp.parsed)
                        )
                except:
                    log.error(
                        "Exception when stopping desktop "
                        + kwargs["item_id"]
                        + ": "
                        + traceback.format_exc()
                    )

        # At booking start, re-align each booked card to the booked profile.
        # The card profile is normally carved by the plan-boundary
        # gpu_profile_set job (plan start - 1m, registered at plan creation),
        # but the card can diverge afterwards: an admin force, a hypervisor
        # restart or re-registration normalizing idle cards to passthrough,
        # or a plan created mid-window whose past-dated job misfired. Without
        # this, every later booking in the plan window finds a wrong-profile
        # card and the desktop cannot start.
        if kwargs["booking_id"]:
            Actions.booking_gpu_profiles_align(kwargs["booking_id"])

    @staticmethod
    def booking_gpu_profiles_align(booking_id):
        """Set every card referenced by the booking's plans to its booked
        profile via gpu_profile_set. No-op when a card already runs the
        requested profile; failures are logged and do not break the
        booking-start flow."""
        with app.app_context():
            booking = r.table("bookings").get(booking_id).run(db.conn)
        if not booking:
            log.error(
                "booking_gpu_profiles_align: booking " + str(booking_id) + " not found"
            )
            return
        for plan in booking.get("plans") or []:
            item_id = plan.get("item_id")
            subitem_id = plan.get("subitem_id")
            if not item_id or not subitem_id:
                continue
            try:
                Actions.gpu_profile_set(item_id=item_id, subitem_id=subitem_id)
                log.info(
                    "-> Booking "
                    + booking_id
                    + " start: card "
                    + item_id
                    + " aligned to profile "
                    + subitem_id
                )
            except Error:
                # gpu_profile_set raises when the card is already on the
                # requested profile - the expected steady-state no-op.
                log.debug(
                    "-> Booking "
                    + booking_id
                    + " start: card "
                    + item_id
                    + " already on profile "
                    + subitem_id
                )
            except Exception:
                log.error(
                    "Exception aligning gpu "
                    + item_id
                    + " to profile "
                    + subitem_id
                    + " at booking "
                    + booking_id
                    + " start: "
                    + traceback.format_exc()
                )

    def recycle_bin_cutoff_time_system_delete():
        with build_client("isard-scheduler") as client:
            resp = delete_cutoff_time_surpassed.sync_detailed(client=client)
            raise_for_status(resp)

    def send_unused_items_to_recycle_bin(**kwargs):
        try:
            with build_client("isard-scheduler") as client:
                resp = recycle_bin_add_unused_items.sync_detailed(client=client)
                raise_for_status(resp)
        except:
            log.error(
                "Exception when sending to recycle bin unused items: "
                + traceback.format_exc()
            )

    def delete_expired_notifications_data(**kwargs):
        try:
            with build_client("isard-scheduler") as client:
                resp = delete_expired_notifications.sync_detailed(client=client)
                raise_for_status(resp)
        except:
            log.error(
                "Exception when deleting expired notifications: "
                + traceback.format_exc()
            )

    # def recycle_bin_old_entries_action_archive(**kwargs):
    #     return []

    # def recycle_bin_old_entries_action_archive(**kwargs):
    #     api_client.put("/recycle_bin/old_entries/archive")

    def recycle_bin_old_entries_action_delete_kwargs(**kwargs):
        return []

    def recycle_bin_old_entries_action_delete(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = delete_old_entries.sync_detailed(client=client)
            raise_for_status(resp)

    def wait_desktops_to_do_storage_action_kwargs(**kwargs):
        return []

    def wait_desktops_to_do_storage_action(**kwargs):
        response = None
        try:
            with build_client("isard-scheduler") as client:
                if kwargs["action"] == "move":
                    if kwargs.get("rsync"):
                        rsync_body = StorageRsyncToPathRequest(
                            destination_path=kwargs["destination_path"],
                            priority=kwargs["priority"],
                        )
                        # F3: forward the per-job bandwidth limit (KB/s) when
                        # set. bwlimit is already threaded end-to-end through the
                        # apiv4 rsync endpoint; this was the only missing hop.
                        if kwargs.get("bwlimit"):
                            rsync_body.bwlimit = kwargs["bwlimit"]
                        resp = rsync_storage_to_path.sync_detailed(
                            client=client,
                            storage_id=kwargs["storage_id"],
                            body=rsync_body,
                        )
                    else:
                        resp = move_storage_by_path.sync_detailed(
                            client=client,
                            storage_id=kwargs["storage_id"],
                            body=StorageMoveByPathRequest(
                                dest_path=kwargs["destination_path"],
                                priority=kwargs["priority"],
                            ),
                        )
                elif kwargs["action"] == "virt_win_reg":
                    # ---------------------------------------------------------
                    # Deliberate escape hatch.
                    #
                    # The apiv4 endpoint PUT /item/storage/{id}/virt-win-reg/
                    # priority/{priority} declares StorageVirtWinRegRequest
                    # (with a required `registry_patch` field) as its body.
                    # The scheduler path has never carried a patch payload —
                    # it only schedules the priority change — so the typed
                    # method virt_win_reg_storage.sync_detailed() cannot be
                    # called without fabricating a payload the server will
                    # later have to reject or misinterpret.
                    #
                    # Do not migrate to the typed client without first
                    # splitting the endpoint (or making the body optional
                    # with a documented semantics for the no-body case).
                    # ---------------------------------------------------------
                    resp = client.get_httpx_client().request(
                        "put",
                        f"/api/v4/item/storage/{kwargs['storage_id']}/virt-win-reg/priority/{kwargs['priority']}",
                    )
                elif kwargs["action"] == "convert":
                    resp = convert_storage.sync_detailed(
                        client=client,
                        storage_id=kwargs["storage_id"],
                        body=StorageConvertRequest(
                            new_storage_type=kwargs["new_storage_type"],
                            new_storage_status=kwargs.get(
                                "new_storage_status", "downloadable"
                            ),
                            compress=bool(kwargs.get("compress")),
                            priority=kwargs["priority"],
                        ),
                    )
                elif kwargs["action"] == "increase":
                    resp = increase_storage_size.sync_detailed(
                        client=client,
                        storage_id=kwargs["storage_id"],
                        priority=kwargs["priority"],
                        increment=kwargs["increment"],
                    )
                else:
                    return
                raise_for_status(resp)
                response = resp.parsed if hasattr(resp, "parsed") else True
            if response:
                scheduler_client.delete(f"/{kwargs['storage_id']}.stg_action")
        except ApiV4Error as e:
            if e.description_code == "desktops_not_stopped":
                # F2: bound + surface this retry instead of looping silently
                # forever. Each deferral bumps a counter on the job row; once it
                # crosses the cap the action is abandoned (job removed) and the
                # give-up is logged so a stuck force-stop is visible.
                job_id = f"{kwargs['storage_id']}.stg_action"
                attempts = _bump_stg_action_attempts(job_id)
                log.warning(
                    "storage action '%s' for %s deferred: desktops not stopped "
                    "(attempt %s/%s)",
                    kwargs.get("action"),
                    kwargs["storage_id"],
                    attempts,
                    STG_ACTION_MAX_ATTEMPTS,
                )
                if _stg_action_should_abandon(attempts):
                    log.error(
                        "storage action '%s' for %s abandoned after %s attempts: "
                        "desktops never stopped",
                        kwargs.get("action"),
                        kwargs["storage_id"],
                        attempts,
                    )
                    scheduler_client.delete(f"/{job_id}")
            elif (
                e.description_code in ["storage_not_ready", "storage_not_found"]
                or e.status_code == 400
            ):  ## storage is deleted or kwargs are not valid
                scheduler_client.delete(f"/{kwargs['storage_id']}.stg_action")

    def logs_desktops_old_entries_action_delete_kwargs(**kwargs):
        return []

    def logs_desktops_old_entries_action_delete(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = admin_logs_desktops_delete.sync_detailed(client=client)
            raise_for_status(resp)

    def logs_users_old_entries_action_delete_kwargs(**kwargs):
        return []

    def logs_users_old_entries_action_delete(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = admin_logs_users_delete.sync_detailed(client=client)
            raise_for_status(resp)

    def nonpersistent_delete_timeout(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = delete_desktop.sync_detailed(
                client=client, desktop_id=kwargs["desktop_id"], permanent=True
            )
            raise_for_status(resp)

    def queues_old_tasks_action_delete_kwargs(**kwargs):
        return []

    def queues_old_tasks_action_delete(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = admin_delete_old_tasks_auto.sync_detailed(client=client)
            raise_for_status(resp)

    def retry_failed_tasks_kwargs(**kwargs):
        return []

    def retry_failed_tasks(**kwargs):
        with build_client("isard-scheduler") as client:
            resp = retry_all_failed_tasks.sync_detailed(client=client)
            raise_for_status(resp)
