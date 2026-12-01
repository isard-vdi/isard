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

import json
from pathlib import Path
from uuid import uuid4

import gevent
import pytz
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs
from isardvdi_common.lib.storage.migration_run import serve_drive_requests
from rethinkdb import RethinkDB

from scheduler import app

from .log import log

r = RethinkDB()

from .flask_rethink import RDB

db = RDB(app)
db.init_app(app)

from datetime import datetime, timedelta
from inspect import getmembers, isfunction

from .actions import Actions
from .exceptions import Error
from .resilient_scheduler import ResilientGeventScheduler
from .rethink_jobstore import ReconnectingRethinkDBJobStore

# add_jobstore's signature is (jobstore, alias, **opts), so the store must be
# the first argument and the alias a plain string.
JOBSTORE_ALIAS = "rethinkdb"


class Scheduler:
    def __init__(self):
        """
        JOB SCHEDULER
        """
        connect_kwargs = rethink_connect_kwargs(
            host=app.config["RETHINKDB_HOST"], port=app.config["RETHINKDB_PORT"]
        )
        # The store passes its own database to every connect
        del connect_kwargs["db"]
        self.rStore = ReconnectingRethinkDBJobStore(
            database="isard", table="scheduler_jobs", **connect_kwargs
        )

        self.scheduler = ResilientGeventScheduler(
            timezone=pytz.timezone("UTC"),
            job_defaults={
                "misfire_grace_time": 3600,
                "coalesce": True,
                "max_instances": 1,
            },
        )
        log.info("Attaching to rethinkdb job store")
        self.scheduler.add_jobstore(self.rStore, JOBSTORE_ALIAS)
        # self.scheduler.remove_all_jobs()
        # self.scheduler.add_job(alarm, 'date', run_date=alarm_time, args=[datetime.now()])
        # app.sched.shutdown(wait=False)
        # self.add_scheduler('interval','stop_shutting_down_desktops','0','1')

        self.clean_bad_jobs()
        for job in self.load_jobs():
            if job.get("kind") == "date" and job.get("kwargs", {}).get("plan_id"):
                log.info(
                    "LOADING RESERVATION DATE JOB: -> Plan Id: {}, ITEM id: {}, Subitem id: {}".format(
                        job["kwargs"]["plan_id"],
                        job["kwargs"]["item_id"],
                        job["kwargs"]["subitem_id"],
                    )
                )
            else:
                log.info(
                    "LOADING JOBS: Job {} is a {} job".format(job["name"], job["kind"])
                )
        self.turnOn()
        # log.info('Adding default shutting_down_desktops job')
        # self.add_scheduler("interval", "stop_shutting_down_desktops", "0", "1")

        ## DEFAULT RECYCLED PERMANENT DELETE 1 HOUR
        with app.app_context():
            job = (
                r.table("scheduler_jobs")
                .get("admin.recycle_bin_delete_admin")
                .run(db.conn)
            )
            new_job = (
                r.table("scheduler_jobs")
                .get("system.recycle_bin_cutoff_time_system_delete")
                .run(db.conn)
            )

        if not new_job or (job and job.get("hour") != "23"):
            if job:
                self.remove_job("admin.recycle_bin_delete_admin")
            self.add_job(
                "system",
                "cron",
                "recycle_bin_cutoff_time_system_delete",
                "23",
                "00",
                id="system.recycle_bin_cutoff_time_system_delete",
            )

        with app.app_context():
            unused_item = (
                r.table("scheduler_jobs")
                .get("system.send_unused_items_to_recycle_bin")
                .run(db.conn)
            )
        if not unused_item:
            self.add_job(
                "system",
                "cron",
                "send_unused_items_to_recycle_bin",
                "23",
                "30",
                "system.send_unused_items_to_recycle_bin",
            )

        with app.app_context():
            delete_expired_notifications_data = (
                r.table("scheduler_jobs")
                .get("system.delete_expired_notifications_data")
                .run(db.conn)
            )
        if not delete_expired_notifications_data:
            # By default remove the expired notifications data
            self.add_job(
                "system",
                "cron",
                "delete_expired_notifications_data",
                "23",
                "15",
                id="system.delete_expired_notifications_data",
                kwargs=None,
            )

        ## DEFAULT STORAGE-DISK MIGRATION RECONCILER (drives MigrationRunner.tick)
        ## Singleton orchestrator; interval job, no leader lock.
        with app.app_context():
            storage_migration_tick = (
                r.table("scheduler_jobs")
                .get("system.storage_migration_tick")
                .run(db.conn)
            )
        if not storage_migration_tick:
            self.add_job(
                "system",
                "interval",
                "storage_migration_tick",
                "0",
                "1",
                id="system.storage_migration_tick",
            )
        # drives each migration a task result woke, off the result-stream consumer
        gevent.spawn(serve_drive_requests)

        ## Nightly storage reconciliation (seeded once, by ACTION).
        self._seed_default_reconcile_job()

        ## DEFAULT LOG RETENTION JOBS
        ## If admin has configured log retention, ensure the scheduler jobs exist
        for log_table, hour, minute, job_name in [
            ("logs_desktops", "22", "30", "logs_desktops_old_entries_action_delete"),
            ("logs_users", "00", "30", "logs_users_old_entries_action_delete"),
        ]:
            try:
                with app.app_context():
                    config = r.table("config")[0][log_table]["old_entries"].run(db.conn)
                    job_exists = (
                        r.table("scheduler_jobs").get(f"system.{job_name}").run(db.conn)
                    )
                if (
                    config
                    and config.get("action") == "delete"
                    and config.get("max_time")
                    and not job_exists
                ):
                    log.info(f"Restoring {job_name} scheduler job from config")
                    self.add_job(
                        "system",
                        "cron",
                        job_name,
                        hour,
                        minute,
                        job_name,
                        kwargs={},
                    )
            except Exception:
                pass

        ## STORAGE PENDING-ACTIONS SWEEP (opt-in, off by default)
        ## Register the nightly cron only while the admin has it enabled, at the
        ## configured hour; the /scheduler/storage_sweep toggle adds/removes it live.
        try:
            with app.app_context():
                sweep = (
                    r.table("config")
                    .get(1)
                    .get_field("storage_sweep")
                    .default({})
                    .run(db.conn)
                )
                sweep_job = (
                    r.table("scheduler_jobs")
                    .get("system.storage_pending_actions_sweep")
                    .run(db.conn)
                )
            if sweep.get("enabled") and not sweep_job:
                self.add_job(
                    "system",
                    "cron",
                    "storage_pending_actions_sweep",
                    str(sweep.get("hour", 4)),
                    str(sweep.get("minute", 0)),
                    id="system.storage_pending_actions_sweep",
                    kwargs={},
                )
        except Exception:
            pass

    def _seed_default_reconcile_job(self):
        """Seed the nightly storage_reconcile job once, keyed by action not id."""
        with app.app_context():
            storage_reconcile_jobs = (
                r.table("scheduler_jobs")
                .filter({"action": "storage_reconcile"})
                .count()
                .run(db.conn)
            )
        if not storage_reconcile_jobs:
            self.add_job(
                "system",
                "cron",
                "storage_reconcile",
                "3",
                "0",
                id="system.storage_reconcile",
            )

    def clean_bad_jobs(self):
        with app.app_context():
            result = (
                r.table("scheduler_jobs")
                .filter(r.row.has_fields("name").not_())
                .delete()
                .run(db.conn)
            )

    def load_jobs(self, job_id=None):
        if job_id:
            with app.app_context():
                job = (
                    r.table("scheduler_jobs")
                    .get(job_id)
                    .without("job_state")
                    .default(None)
                    .run(db.conn)
                )
            if not job:
                raise Error("not_found")
            return job
        else:
            with app.app_context():
                return list(r.table("scheduler_jobs").without("job_state").run(db.conn))

    def list_actions(self):
        actions = [action[0] for action in getmembers(Actions, isfunction)]
        return [
            {"id": f, "name": f.replace("_", " ")}
            for f in actions
            if not f.endswith("_kwargs") and f + "_kwargs" in actions
        ]

    def get_action_kwargs(self, action):
        try:
            function = getattr(Actions, action + "_kwargs")
        except:
            raise Error("bad_request", "Action not implemented")
        return function()

    def add_job(self, type, kind, action, hour, minute, id=None, kwargs=None):
        if type not in ["system", "bookings", "alerts"]:
            raise Error("bad_request", "Type not in system, bookings or alerts")
        if kind not in ["cron", "interval", "date"]:
            raise Error("bad_request", "Kind not in cron, interval or date")
        if int(hour) not in range(0, 24):
            raise Error("bad_request", "Hour range must be within 0-24")
        if int(minute) not in range(0, 60):
            raise Error("bad_request", "Minute range must be within 0-60")
        if not id:
            id = str(uuid4())
        with app.app_context():
            if r.table("scheduler_jobs").get(id).run(db.conn):
                raise Error("conflict", "Same job id already exists")
        try:
            function = getattr(Actions, action)
        except:
            raise Error("bad_request", "Action not implemented")
        if kind == "cron":
            self.scheduler.add_job(
                function,
                kind,
                hour=int(hour),
                minute=int(minute),
                jobstore=JOBSTORE_ALIAS,
                replace_existing=True,
                id=id,
                kwargs=kwargs,
            )
        if kind == "interval":
            self.scheduler.add_job(
                function,
                kind,
                hours=int(hour),
                minutes=int(minute),
                jobstore=JOBSTORE_ALIAS,
                replace_existing=True,
                id=id,
                kwargs=kwargs,
            )
        if kind == "date":
            alarm_time = datetime.now(pytz.utc) + timedelta(
                hours=int(hour), minutes=int(minute)
            )
            self.scheduler.add_job(
                function,
                kind,
                run_date=alarm_time,
                jobstore=JOBSTORE_ALIAS,
                replace_existing=True,
                id=id,
                kwargs=kwargs,
            )
        with app.app_context():
            r.table("scheduler_jobs").get(id).update(
                {
                    "type": type,
                    "kind": kind,
                    "action": action,
                    "name": action.replace("_", " "),
                    "hour": hour,
                    "minute": minute,
                    "kwargs": kwargs,
                }
            ).run(db.conn)
        return id

    def add_advanced_interval_job(self, type, action, data, id=None, kwargs=None):
        try:
            function = getattr(Actions, action)
        except:
            raise Error("bad_request", "Action not implemented")
        if type not in ["system", "bookings", "alerts"]:
            raise Error("bad_request", "Type not in system, bookings or alerts")
        if not id:
            id = str(uuid4())

        self.scheduler.add_job(
            function,
            "interval",
            weeks=data["weeks"],
            days=data["days"],
            hours=data["hours"],
            minutes=data["minutes"],
            seconds=data["seconds"],
            start_date=data["start_date"],
            end_date=data["end_date"],
            timezone=data["timezone"],
            jitter=data["jitter"],
            id=id,
            kwargs=kwargs,
        )
        with app.app_context():
            r.table("scheduler_jobs").get(id).update(
                {
                    "type": type,
                    "kind": "interval",
                    "action": action,
                    "name": action.replace("_", " "),
                    "hour": "interval",
                    "minute": "interval",
                    "kwargs": kwargs,
                }
            ).run(db.conn)

    def add_advanced_date_job(self, type, action, date, id=None, kwargs=None):
        try:
            function = getattr(Actions, action)
        except:
            raise Error("bad_request", "Action not implemented")

        if not id:
            id = str(uuid4())
        date = datetime.strptime(date, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
        self.scheduler.add_job(
            function,
            "date",
            run_date=date,
            jobstore=JOBSTORE_ALIAS,
            replace_existing=True,
            id=id,
            kwargs=kwargs,
            # APScheduler's default misfire_grace_time (1s) silently skips a
            # date job whose run_date is already past - e.g. the plan-boundary
            # gpu_profile_set registered at "start - 1m" for a plan created
            # mid-window, or any job due while the scheduler restarts. Allow a
            # bounded lateness so those still run, without resurrecting jobs
            # that are hours stale after a long outage.
            misfire_grace_time=300,
        )
        with app.app_context():
            r.table("scheduler_jobs").get(id).update(
                {
                    "type": type,
                    "kind": "date",
                    "action": action,
                    "name": action.replace("_", " "),
                    "date": date,
                    "kwargs": kwargs,
                }
            ).run(db.conn)

    def remove_job(self, job_id):
        try:
            self.scheduler.remove_job(job_id)
        except:
            return

    def remove_job_startswith(self, job_id):
        with app.app_context():
            jobs = (
                r.table("scheduler_jobs")
                .filter(lambda job: job["id"].match("^" + job_id))
                .run(db.conn)
            )
        for job in jobs:
            try:
                self.remove_job(job["id"])
            except:
                log.info(
                    "Job id "
                    + str(job["id"])
                    + " not found. Probably was already deleted"
                )

    def remove_job_action(self, action, category_id=None):
        if category_id:
            with app.app_context():
                jobs = (
                    r.table("scheduler_jobs")
                    .get(category_id + ".recycle_bin_delete")
                    .run(db.conn)
                )
        else:
            with app.app_context():
                jobs = (
                    r.table("scheduler_jobs")
                    .get_all(action, index="action")
                    .run(db.conn)
                )
        for job in jobs:
            self.remove_job(job["id"])

    def turnOff(self):
        self.scheduler.shutdown()

    def turnOn(self):
        self.scheduler.start()

    def removeJobs(self):
        self.scheduler.remove_all_jobs()
