#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2026 IsardVDI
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

"""Executor for the per-disk storage-migration saga (the reconciler).

A crash-safe, idempotent reconciliation loop. Each :meth:`MigrationRunner.tick`
advances every tree by at most one step, driven by the pure
:func:`isardvdi_common.lib.storage.migration.tree_next` decision and the live
RQ task statuses. Because the ledger (state + task ids) is the source of truth
and is re-read every tick, a crash simply resumes from the last persisted
boundary.

Physical disk ops (``move`` rsync, ``rebase``, ``move_delete``) run on the
isard-storage RQ worker; this runner only enqueues them, observes their RQ
status, and performs the DB-write / release half — so it needs NO disks mounted
and is safe to host in isard-scheduler (the singleton orchestrator).
"""

import logging
from datetime import datetime, timezone
from functools import partial
from os.path import basename, dirname, join
from time import sleep, time
from uuid import uuid4

try:  # py3.9+ stdlib; always present on our 3.13 images
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from isardvdi_common.connections.redis_client import shared_client
from isardvdi_common.connections.redis_urls import rq_url
from isardvdi_common.helpers import task_streams
from isardvdi_common.helpers.desktop_events import DesktopEvents
from isardvdi_common.lib import queue_coverage, queue_tiers
from isardvdi_common.lib.storage import migration as mig
from isardvdi_common.lib.storage.paths import RECYCLE_BIN_DIR
from isardvdi_common.lib.task_index import index_task, owner_task_ids
from isardvdi_common.models.domain import Domain
from isardvdi_common.models.media import Media
from isardvdi_common.models.storage import Storage, get_queue_from_storage_pools
from isardvdi_common.models.storage_migration import (
    MigrationItemState,
    MigrationStatus,
    StorageMigration,
    StorageMigrationItem,
    StorageMigrationItemModel,
    totals_delta,
)
from isardvdi_common.models.storage_pool import StoragePool
from isardvdi_common.models.task import Task
from redis.exceptions import LockError, RedisError
from rethinkdb import r
from rq.job import Job
from rq.registry import StartedJobRegistry

log = logging.getLogger(__name__)


class LeaseLost(Exception):
    """The advance lease could not be renewed mid-pass; abort before writing."""


DEFAULT_PRIORITY = "default"
RSYNC_TIMEOUT = 43200  # 12h, matching Storage.rsync
#: Refresh the destination free-space reading (pool_free_space probe) at least
#: this often; below the 60s tick so every tick sees a reading no older than one.
FREE_SPACE_STALE_S = 45
#: cap on the per-job load decision log so an adaptive campaign cannot grow it
#: without bound; only real changes (not holds) are appended.
LOAD_LOG_CAP = 200
#: stream the change-handler consumes; XADD a migration progress event here so
#: how many ticks a force-stopped desktop may stay un-Stopped before the disk
#: is failed — surfaces a stuck force-stop instead of looping forever (the
#: study's "bound the desktops_not_stopped retry; no silent pass").
QUIESCE_MAX_ATTEMPTS = 60
#: A STARTED storage job whose worker DIED keeps its rq status STARTED until the
#: 12h task timeout — rq never flips it, because the only thing that changes is
#: that its StartedJobRegistry heartbeat score stops being refreshed. Treat such
#: a job as ABANDONED only once that score expired at least ABANDON_GRACE_S ago,
#: so a momentarily-stalled LIVE worker (a GC/IO pause) is never misjudged (no
#: false positive). rq refreshes the score ~every job_monitoring_interval to
#: now+~90s, so a live worker's score is always well in the future.
ABANDON_GRACE_S = 30
#: Bound the orphan-RESUME: after this many abandonment-driven re-enqueues of a
#: single disk's task, terminalize instead of resuming forever (a task whose
#: worker keeps dying — e.g. a poisoned host — must not loop). Mirrors the
#: QUIESCE_MAX_ATTEMPTS retry-bound pattern; resume is the default, this is the
#: safety net, so the first abandonment always RESUMES.
MAX_ABANDON_RESTARTS = 10

#: a disk in one of these no longer needs its desktops' autostart held off
_SETTLED_FOR_AUTOSTART = frozenset(
    str(s)
    for s in (
        MigrationItemState.RELEASED,
        MigrationItemState.SKIPPED,
        MigrationItemState.FAILED,
        MigrationItemState.QUARANTINED,
    )
)
#: steps one event may take on its tree before handing back
TREE_MAX_STEPS = 50

#: throttle migration progress XADDs to one per migration per this many seconds;
#: a status change or a pause/park forces one through so the admin never waits.
PROGRESS_THROTTLE_S = 5


def _xadd_migration_event(conn, migration_id, wake=False):
    # MAXLEN is STREAM-WIDE: a hardcoded cap here re-trims the shared result
    # stream for every producer, so ask task_streams for the sanctioned value.
    fields = {"kind": "migration", "migration_id": migration_id}
    if wake:
        # the runner's own progress events must not wake it again
        fields["wake"] = "1"
    conn.xadd(
        task_streams.RESULT_STREAM,
        fields,
        maxlen=task_streams.maxlen_for_stream(task_streams.RESULT_STREAM),
        approximate=True,
    )


def publish_migration_event(migration_id):
    """Best-effort XADD of a ``kind=migration`` event onto the result stream so
    the change-handler refreshes the admin socket and drains the job at once —
    for the API to call after an admin action, whose effect would otherwise wait
    for the periodic backstop and leave other admins' tabs stale. Never raises."""
    try:
        _xadd_migration_event(shared_client(rq_url()), migration_id, wake=True)
    except Exception:
        log.exception("migration: could not publish event for %s", migration_id)


def job_status(task_id, *, check_abandon=True):
    """Failure-aware RQ status of a migration task id, or ``None`` if absent.

    ``check_abandon`` (default True) enables the dead-worker detection below. The
    edge-triggered path (``advance(check_abandon=False)``) turns it OFF so a
    still-STARTED job of a momentarily-starved live worker is not sampled as GONE
    on every sibling's completion event — the abandoned-worker resume stays the
    responsibility of the periodic backstop, keeping its sampling frequency
    exactly as before.

    A storage task can fail in TWO ways that rq's ``Job.get_status()`` does not
    report as ``failed`` — both caused silent data loss until handled here:

    1. **Raised.** The worker preserves the traceback in ``job.exc_info`` and
       publishes the failure on ``stream:task-results``, but ``get_status()``
       still returns ``finished`` (verified live: a raising ``task.move`` ends
       ``status=finished, exc_info set``). So any job carrying ``exc_info`` is a
       failure.

    2. **Non-zero return without raising.** ``move`` runs rsync via
       ``run_with_progress``, which RETURNS the process exit code on a non-cancel
       non-zero exit (e.g. the destination pool fills mid-copy -> rc 11/23)
       instead of raising. The job is then ``finished``/``exc_info=None`` with a
       non-zero int return value — a failed move that would otherwise be marked
       ``moved`` and (for a ROOT disk, which skips the rebase check) reach release
       and ``move_delete`` the live source against an absent/partial destination.
       So a finished task whose return value is a non-zero int is a failure too.
       ``rebase``/``migration_verify_destination`` only ever return 0 or raise,
       so this never false-positives on them; and ``job_status`` is migration-
       only, so shared ``move`` behaviour for other callers is untouched.

    Classifying both as ``"failed"`` makes ``_job_failed`` fire so the tree
    terminalizes (sources retained). The unconditional pre-release destination
    gate (``migration_verify_destination``) is the backstop for any move that
    still reports success against a bad destination.

    A THIRD case needs ``None`` (not ``failed``): a STARTED job whose WORKER
    DIED. rq keeps it STARTED until the 12h task timeout (only its heartbeat
    score stops refreshing), so the saga would wedge. Reporting it GONE
    (``None``) makes ``decide_item_action`` / ``verify_gate_state`` re-enqueue
    the idempotent task — orphan RESUME — exactly as for a redis-expired job.
    Resume is migration-scoped (the move/rebase/verify tasks are idempotent);
    a general resume reaper would be unsafe for relative-resize / in-place
    convert/sparsify tasks, so this lives only here.

    BEST-EFFORT: this detection races rq's own ``StartedJobRegistry.cleanup``,
    which a LIVE worker runs during periodic maintenance (<= ~600s) and which
    flips an abandoned STARTED job to ``failed`` (moving it to the
    FailedJobRegistry). Whichever fires first wins: if we observe ``None`` first
    the disk RESUMES; if rq's cleanup wins, the job reads ``failed`` here and the
    tree terminalizes (sources retained) — the bounded-resume terminalize branch
    is the deliberate SAFE FALLBACK, not a bug. Either outcome is data-loss-safe.
    """
    if not task_id:
        return None
    try:
        if not Task.exists(task_id):
            return None
        task = Task(task_id)
        # exc_info is populated only when the task function raised; that is the
        # reliable failure signal regardless of the (misleading) rq status.
        if task.exc_info:
            return "failed"
        status = task.job_status
        # A move that rsync-failed returned a non-zero rc WITHOUT raising.
        if mig._job_finished(status):
            result = task.result
            if isinstance(result, int) and not isinstance(result, bool) and result != 0:
                return "failed"
            return status
        # A STARTED job whose worker died is abandoned -> report it GONE so the
        # reconciler RESUMES (re-enqueues) it rather than waiting out the 12h
        # timeout. Only STARTED can be orphaned; queued/deferred just wait.
        if check_abandon and status == "started" and _job_abandoned(task):
            return None
        return status
    except Exception:
        return None


def _job_abandoned(task):
    """True when a STARTED job's worker has DIED.

    rq's worker refreshes each running job's score in the per-queue
    ``StartedJobRegistry`` every monitoring interval; when the worker dies the
    score stops moving and slips into the past. ``get_expired_job_ids(cutoff)``
    returns jobs whose score is below ``cutoff``; using ``now - ABANDON_GRACE_S``
    means the job must have been expired for at least the grace margin, so a
    briefly-stalled LIVE worker is never flagged. Uses the same redis-from-url
    pattern as the change-handler reconciler.

    BEST-EFFORT and racy by design: rq's own ``StartedJobRegistry.cleanup`` (run
    by a live worker's periodic maintenance, <= ~600s) reaps the same expired
    score into the FailedJobRegistry. If it wins, ``job_status`` reads the job as
    ``failed`` and the tree terminalizes via the bounded-resume fallback instead
    of resuming — still data-loss-safe (sources retained), so the race is benign.
    """
    try:
        conn = shared_client(rq_url())
        registry = StartedJobRegistry(task.job.origin, connection=conn)
        cutoff = time() - ABANDON_GRACE_S
        return task.id in registry.get_expired_job_ids(cutoff)
    except Exception:
        # Never let a redis/registry hiccup flip a live job to GONE.
        return False


class MigrationRunner:
    #: the ledger as read once per tick, kept in step by every write the runner makes
    _snapshot = None
    #: per-event driving: keep the job totals by delta instead of a full recompute
    _incremental = False
    #: the tree being driven, echoed on its tasks' result events
    _driving_tree = None
    #: items whose autostart this tick already restored
    _restored = frozenset()

    def __init__(
        self,
        migration_id,
        *,
        job_status_fn=job_status,
        free_space_fn=None,
        load_sample_fn=None,
    ):
        self.migration_id = migration_id
        self.migration = StorageMigration(migration_id)
        selection = self.migration.selection or {}
        self.dst_pool = StoragePool(selection["dst_pool_id"])
        self.config = self.migration.config or {}
        self.user_id = self.migration.created_by or "admin"
        self.job_status_fn = job_status_fn
        # (free_bytes, total_bytes)|None for the min_free_pct floor; the default
        # reads the destination via an async pool_free_space task (no mounts here).
        self.free_space_fn = free_space_fn or self._probe_free_space
        # the load sampler is injectable so a test drives the loop with a fixed
        # sample; the default reads real signals (and a ledger sample_override).
        self._load_sample_fn = load_sample_fn or self._sample_load

    # -- helpers ----------------------------------------------------------- #
    def _held(self):
        """Paused by an admin or a failure: finish the trees in flight, start none."""
        return str(
            self.migration.status
        ) == MigrationStatus.PAUSED.value and self.migration.pause_reason not in (
            "load",
            "space",
        )

    def _items(self):
        if self._snapshot is None:
            self._snapshot = StorageMigrationItem.ledger_rows(self.migration_id)
        return self._snapshot

    def _set(self, item, **fields):
        """Idempotent ledger write keyed by item id (at-least-once safe)."""
        state_changed = "state" in fields and str(fields["state"]) != str(
            item.get("state")
        )
        old_state = item.get("state")
        StorageMigrationItem.update_document(item["id"], fields, validate=False)
        item.update(fields)
        if state_changed:
            self._progressed = True
            if self._incremental:
                self.migration.record_activity(
                    totals_delta(old_state, fields["state"], item.get("size_bytes"))
                )
            else:
                self._touch()

    def _renew_lease(self):
        """Renew the drain's lease (rate-limited); raise LeaseLost if it cannot."""
        lease = getattr(self, "_lease", None)
        if lease is None:
            return
        now = time()
        if now - getattr(self, "_last_renew", 0.0) < LEASE_RENEW_INTERVAL:
            return
        try:
            lease.reacquire()
        except RedisError as exc:
            raise LeaseLost(type(exc).__name__) from exc
        self._last_renew = now

    def _touch(self):
        """Stamp job-level last activity. ``updated_at`` is written only by API
        actions, so it never reflects the runner's disk-by-disk progress; the
        list/table needs a field that does. Best-effort denormalization: the item
        ledger is the source of truth, so a write path with no job aggregate
        loaded skips the stamp rather than failing the ledger write."""
        migration = getattr(self, "migration", None)
        if migration is not None:
            migration.last_activity_at = time()

    def _move_queue(self, src_path):
        """Cross-pool move lane for this disk, tiered by the tier RULES.

        The runner enqueues the task itself and so never passes through
        ``create_task``: nothing else would apply the hard floor that puts a
        whole-disk move on a PSI-paced heavy tier. Hand-building the tier here
        left every migration rsync on ``default`` -- governed by neither the PSI
        defer nor the max-heavy cap, for a copy that runs for hours.
        """
        src_pool = self._pool_of(src_path)
        key = get_queue_from_storage_pools(src_pool, self.dst_pool)
        return queue_tiers.retier_queue(f"storage.{key}.{DEFAULT_PRIORITY}", "move")

    def _pool_queue(self, path, action):
        """Single-pool lane for this disk, tiered by the tier RULES.

        Same reasoning as :meth:`_move_queue`, for the steps that stay inside one
        pool. ``action`` is not optional: every task this runner enqueues has a
        hard floor, and hand-building the tier here left rebase and verify on
        ``default`` -- a lane that is neither fair-scheduled nor PSI-deferred --
        while the release's ``move_delete`` skipped the reclaim floor entirely.
        """
        return queue_tiers.retier_queue(
            f"storage.{self._pool_of(path).id}.{DEFAULT_PRIORITY}", action
        )

    def _pool_of(self, path):
        pools = StoragePool.get_by_path(dirname(path))
        return pools[0] if pools else self.dst_pool

    @staticmethod
    def lane_is_drainable(conn, queue):
        """Whether ``queue`` has a live consumer right now.

        The runner is the one storage producer that never passes through
        ``create_task``, so it is also the one that never consulted
        ``queue_coverage`` -- which that module documents as MANDATORY on every
        producer. Without it a move handed to an unserved lane sits queued for
        ever: no worker takes it, nothing raises, no timeout fires, and the job
        reports running while not a single disk moves.

        Returns True on ANY uncertainty. That is the gate's own posture, and it
        matters here: a storage node restarting must delay a migration, never
        stall it. A False answer is transient by nature, so the caller leaves the
        disk pending for the next tick rather than failing it -- terminalizing a
        tree over a worker restart would be a far worse trade.
        """
        try:
            decision, ctx = queue_coverage.lane_shed_decision(conn, queue)
        except Exception:
            return True
        return not (decision == "reject" and ctx.get("reason") == "no_consumer")

    def _enqueue(self, task, queue, kwargs, timeout=None):
        # Stamp the migration id into the RQ job meta (the single chokepoint) so
        # the storage worker echoes it on the stream:task-results completion event
        # and an edge-triggered consumer can route a wake to advance(this
        # migration). Task.__init__ setdefaults + persists meta, so a pre-existing
        # meta dict is preserved; harmless when edge-triggering is off.
        meta = {"migration_id": self.migration_id}
        if self._driving_tree:
            meta["migration_tree_id"] = self._driving_tree
        job_kwargs = {"kwargs": kwargs, "meta": meta}
        if timeout:
            job_kwargs["timeout"] = timeout
        return Task(
            task=task,
            queue=queue,
            user_id=self.user_id,
            job_kwargs=job_kwargs,
        ).id

    # -- autostart guard / quiesce ----------------------------------------- #
    @staticmethod
    def _is_media(item):
        return item.get("kind") == "media"

    @staticmethod
    def _media_held_by_started(media_id):
        """Started domains with this media mounted. Only Started matters: a
        stopped one re-resolves the path from the row on its next boot."""
        try:
            held = []
            for d in Domain.get_index(["Started"], index="status"):
                hw = (d.create_dict or {}).get("hardware", {})
                for key in ("isos", "floppies"):
                    if any(m.get("id") == media_id for m in hw.get(key) or []):
                        held.append(d.id)
                        break
            return held
        except Exception:
            log.exception("migration: could not read holders of media %s", media_id)
            return None

    def _domains(self, storage_id):
        try:
            return Domain.get_with_storage(Storage(storage_id))
        except Exception:
            log.exception("migration: could not read domains of %s", storage_id)
            return []

    def prepare(self, items=None):
        """Deactivate autostart for the desktops of ``items`` (the whole ledger
        by default) before their tree moves: the ~10s autostart loop must never
        beat the move. The prior ``server_autostart`` of each domain is recorded
        in the ledger so re-activation is crash-safe.

        Crash-safe ordering (qcow-2): persist the ledger records FIRST (was_on =
        the current live value), and only THEN deactivate. Deactivating before
        persisting would let a crash in between re-read the now-False field and
        record was_on=False -> permanent autostart loss. A recorded domain that is
        still on is suppressed again, so a crash between persist and deactivate
        re-suppresses on resume without re-firing for domains already off.
        """
        writes, to_deactivate = mig.plan_autostart_deactivation(
            self._items() if items is None else items, self._domains
        )
        for item, records in writes:
            self._set(item, autostart_domains=records)
        if to_deactivate:
            DesktopEvents.deactivate_autostart(to_deactivate)

    def reactivate(self, items=None):
        """Re-activate autostart for the domains recorded ``was_on`` in ``items``
        (the whole ledger by default). Crash-safe + idempotent: re-derived from
        the ledger. A domain with a disk still moving elsewhere is handed over."""
        if items is None:
            # a tree that settled this tick already got its autostart back
            items = [it for it in self._items() if it["id"] not in self._restored]
        else:
            self._restored = {*self._restored, *(it["id"] for it in items)}
        to_activate = []
        for item in items:
            for rec in item.get("autostart_domains") or []:
                if rec.get("was_on") and rec["id"] not in to_activate:
                    to_activate.append(rec["id"])
        mine = {it["id"] for it in items}
        to_activate = [d for d in to_activate if not self._hand_over(d, mine)]
        if to_activate:
            DesktopEvents.activate_autostart(to_activate)

    def _hand_over(self, domain_id, mine):
        """Whether another tree still moving one of ``domain_id``'s disks now owns
        its autostart restore; that tree's record is marked ``was_on``."""
        try:
            disks = (Domain(domain_id).create_dict or {}).get("hardware", {})
            storage_ids = [
                d["storage_id"] for d in disks.get("disks") or [] if "storage_id" in d
            ]
        except Exception:
            log.exception("migration: could not read the disks of %s", domain_id)
            return False
        for sid in storage_ids:
            for other in StorageMigrationItem.dicts_by_storage(sid):
                records = other.get("autostart_domains")
                if (
                    other["id"] in mine
                    or records is None
                    or str(other.get("state")) in _SETTLED_FOR_AUTOSTART
                ):
                    continue
                StorageMigrationItem.update_document(
                    other["id"],
                    {
                        "autostart_domains": [
                            {
                                **rec,
                                "was_on": rec.get("was_on") or rec["id"] == domain_id,
                            }
                            for rec in records
                        ]
                    },
                    validate=False,
                )
                return True
        return False

    # -- window / EWMA-ETA admission (P2.2) -------------------------------- #
    def _now(self, tz):
        if ZoneInfo is not None:
            try:
                return datetime.now(ZoneInfo(tz))
            except Exception:
                pass
        return datetime.now(timezone.utc)

    def _window_state(self):
        """Return ``(has_window, is_open, remaining_seconds)`` for the job's
        configured maintenance window, honouring selected weekdays. A window
        exists when it has a time range and/or a day filter; with neither the job
        is always open/unbounded. Empty ``days`` imposes no day restriction, so a
        pre-schedule (time-only) job behaves exactly as before."""
        window = (self.config or {}).get("window") or {}
        start = mig.parse_hhmm(window.get("start"))
        end = mig.parse_hhmm(window.get("end"))
        days = window.get("days") or []
        dset = mig.normalize_days(days)
        has_window = (start is not None and end is not None) or dset is not None
        if not has_window:
            return False, True, float("inf")
        now = self._now(window.get("tz") or "UTC")
        now_min = now.hour * 60 + now.minute
        weekday = now.weekday()
        return (
            True,
            mig.window_is_open_days(start, end, days, weekday, now_min),
            mig.window_remaining_seconds_days(start, end, days, weekday, now_min),
        )

    def _next_run_seconds(self):
        """Seconds until the window next opens on a selected weekday (admin-table
        lookahead), in the window's timezone. ``None`` when there is no
        schedule."""
        window = (self.config or {}).get("window") or {}
        if not window:
            return None
        now = self._now(window.get("tz") or "UTC")
        return mig.next_run_for_window(window, now)

    # -- recurring re-scan (cadence + failure policy are per-job config) ---- #
    def _maybe_rescan_occurrence(self):
        """RECURRING re-scan. Returns True if it re-scanned this tick.

        Fires per the job's ``rescan_cadence`` (``mig.should_rescan``): ``edge``
        only at the occurrence edge, ``edge_on_drain`` also once the batch has
        drained. An OCCURRENCE-EDGE re-scan
        additionally re-arms failed/skipped in-scope disks (and quarantines per
        the failure policy — see ``_rearm_for_occurrence``); a between-edges
        re-scan only inserts newly-matching disks (never disturbs in-flight)."""
        if not bool(self.config.get("recurring")):
            return False
        window = (self.config or {}).get("window") or {}
        start = mig.parse_hhmm(window.get("start"))
        end = mig.parse_hhmm(window.get("end"))
        days = window.get("days") or []
        now = self._now(window.get("tz") or "UTC")
        now_min = now.hour * 60 + now.minute
        if not mig.window_is_open_days(start, end, days, now.weekday(), now_min):
            return False
        key = mig.occurrence_key(now, start, end)
        last = self.migration.last_occurrence or None
        is_edge = key != last
        cadence = self.config.get("rescan_cadence") or "edge_on_drain"
        if not mig.should_rescan(cadence, key, last, self.is_complete(), True):
            return False
        if is_edge:
            # one re-arm per occurrence: only the atomic-marker winner runs it
            if not self.migration.claim_occurrence(key):
                return False
            try:
                self._rearm_for_occurrence(key)
            except Exception:
                # roll the marker back so the occurrence is not skipped for ever
                self.migration.release_occurrence(key, last)
                raise
        else:
            # Same occurrence, batch drained: pick up new disks only.
            self._rescan_insert_new()
        return True

    def _rescan_insert_new(self):
        """Re-resolve the selection and upsert ONLY disks not already in the
        ledger (state ``pending``). Deterministic item ids mean an
        already-migrated/terminal disk is never reset back to pending; and a
        pool/path/category source scope naturally excludes disks that already left
        it, so a re-scan only ever ADDS newly-matching disks."""
        selection = self.migration.selection or {}
        roots = mig.roots_for_selection(selection)
        items, _ = mig.build_plan_for_roots(
            self.migration_id,
            roots,
            self.dst_pool,
            item_kinds=selection.get("item_kinds"),
            order=self.config.get("order"),
            # the usage-age threshold is re-evaluated against the CURRENT
            # time (default now) every re-scan — that is what makes a recurring
            # job's age-based split follow real usage as disks warm and cool.
            usage_age_days=self.config.get("usage_age_days"),
            include_never_used=bool(self.config.get("include_never_used")),
            heartbeat=self._renew_lease,
        )
        self._skip_stale_trees({it["storage_id"] for it in items})
        existing = {it["storage_id"] for it in self._items()}
        for item in items:
            self._renew_lease()
            if item["storage_id"] not in existing:
                StorageMigrationItem.insert_absent(item)
                self._snapshot = None

    def _skip_stale_trees(self, planned_sids):
        """Skip not-started trees that left the selection; re-armed if it returns."""
        trees = {}
        for it in self._items():
            trees.setdefault(it["tree_id"], []).append(it)
        for tree_items in trees.values():
            self._renew_lease()
            if mig.tree_phase([it["state"] for it in tree_items]) != "not_started":
                continue
            if any(it["storage_id"] in planned_sids for it in tree_items):
                continue
            if not all(self._storage_ready(it["storage_id"]) for it in tree_items):
                continue
            self._skip_tree(
                tree_items,
                MigrationItemState.SKIPPED.value,
                "no longer matches the selection",
            )

    @staticmethod
    def _storage_ready(storage_id):
        return Storage.exists(storage_id) and str(Storage(storage_id).status) == "ready"

    def _rearm_for_occurrence(self, occurrence_key):
        """New-occurrence re-scan: insert newly-matching disks AND re-arm the
        prior occurrence's failed/skipped in-scope disks so they retry, applying
        the failure policy per tree (``mig.plan_tree_rearm``): a disk that hits the
        ``retry_quarantine`` budget is quarantined and its tree left dead; other
        failed/skipped disks are reset to pending. A released disk the re-plan finds
        on the source again starts over as a fresh item; in-flight disks are left
        untouched."""
        selection = self.migration.selection or {}
        roots = mig.roots_for_selection(selection)
        planned, _ = mig.build_plan_for_roots(
            self.migration_id,
            roots,
            self.dst_pool,
            item_kinds=selection.get("item_kinds"),
            order=self.config.get("order"),
            # re-evaluated against the current time each occurrence, so a
            # disk that has warmed (or cooled) since the last pass moves into or
            # out of the age-based selection accordingly.
            usage_age_days=self.config.get("usage_age_days"),
            include_never_used=bool(self.config.get("include_never_used")),
            heartbeat=self._renew_lease,
        )
        self._skip_stale_trees({p["storage_id"] for p in planned})
        existing = {it["storage_id"]: it for it in self._items()}
        policy = self.config.get("failure_policy") or "retry_quarantine"
        qafter = int(self.config.get("quarantine_after") or 3)
        # Group the re-planned disks by tree so quarantine/re-arm is tree-aware.
        by_tree = {}
        for item in planned:
            by_tree.setdefault(item["tree_id"], []).append(item)
        planned_by_sid = {p["storage_id"]: p for p in planned}
        for planned_items in by_tree.values():
            self._renew_lease()
            ledger = [
                existing[p["storage_id"]]
                for p in planned_items
                if p["storage_id"] in existing
            ]
            for item in mig.plan_tree_return(ledger):
                self._rearm_returned(item, planned_by_sid[item["storage_id"]])
            to_quarantine, to_rearm = mig.plan_tree_rearm(ledger, policy, qafter)
            for item, occ in to_quarantine:
                self._set(
                    item,
                    state=MigrationItemState.QUARANTINED.value,
                    occurrence_failures=occ,
                    error=f"quarantined after {occ} consecutive occurrence failures",
                )
                self._audit(item, "quarantined")
            for item, occ in to_rearm:
                self._rearm_item(item, occ)
            # Insert genuinely new disks in this tree (or a brand-new tree).
            for p in planned_items:
                if p["storage_id"] not in existing:
                    StorageMigrationItem.insert_absent(p)
                    self._snapshot = None

    def _rearm_returned(self, item, planned):
        """A released disk back on the source: a fresh item from the re-plan,
        keeping only the audit trail."""
        fresh = {
            name: field.get_default(call_default_factory=True)
            for name, field in StorageMigrationItemModel.model_fields.items()
        }
        fresh.update(planned)
        fresh.pop("id", None)
        fresh.pop("audit", None)
        self._set(item, **fresh)
        self._rearm_item(item, 0)

    def _rearm_item(self, item, occurrence_failures):
        """Reset a failed/skipped disk to pending for another occurrence attempt:
        clear the per-attempt task ids / maintenance marker / autostart record so
        the next attempt starts clean, preserving the append-only ``audit`` and the
        occurrence-failure count."""
        self._set(
            item,
            state=MigrationItemState.PENDING.value,
            occurrence_failures=int(occurrence_failures),
            preflight_task_id=None,
            move_task_id=None,
            move_started_at=None,
            rebase_task_id=None,
            verify_task_id=None,
            verify_passed=False,
            move_delete_task_id=None,
            dst_owned=False,
            storage_orig_status=None,
            maintenance_domains=None,
            autostart_domains=None,
            abandon_restarts=0,
            attempts=0,
            error=None,
            # The failed attempt may have left a full-looking copy on the
            # destination; move() would take it as done and the retry would be a
            # no-op that fails the same way.
            recopy=True,
        )

    def _audit(self, item, result):
        """Append one AUDIT record (this occurrence's outcome for the disk) to the
        item's append-only ``audit`` list, for the downloadable log. Recurring
        history is preserved across re-arms because records are appended, never
        overwritten. ``occurrence`` is the current occurrence key (or "initial"
        for a one-shot / pre-first-occurrence run)."""
        migration = getattr(self, "migration", None)
        occurrence = getattr(migration, "last_occurrence", None) or "initial"
        record = mig.build_audit_record(item, result, occurrence, time())
        StorageMigrationItem.append_audit(item["id"], record)
        item["audit"] = [*(item.get("audit") or []), record]
        if (
            self._incremental
            and result in mig._BUDGET_SPENDING_RESULTS
            and int(self.config.get("max_bytes_per_occurrence") or 0)
        ):
            self.migration.add_budget_spent(occurrence, record.get("size_bytes") or 0)

    def _failure_reason(self, item):
        """What the disk's failing task actually said, or None.

        The three task slots are checked newest-phase-first because that is the
        one that just failed; a task that raised keeps its traceback in
        ``exc_info``, whose last line is the actionable sentence (e.g. a move
        refused because the destination would drop below its free-space floor).
        Best-effort by design: a missing or expired task must not stop the tree
        from terminalizing, so anything unreadable falls back to the generic
        wording rather than raising here.
        """
        for slot in ("verify_task_id", "rebase_task_id", "move_task_id"):
            task_id = item.get(slot)
            if not task_id:
                continue
            try:
                if not Task.exists(task_id):
                    continue
                exc_info = Task(task_id).exc_info
            except Exception:
                continue
            if exc_info:
                return mig.task_error_line(exc_info, None)
        return None

    def _tree_key(self, tree_items):
        """EWMA throughput key for a tree: ``<src_pool>:<dst_pool>`` using the
        tree root's source pool."""
        root = min(tree_items, key=lambda it: it.get("topo_index", 0))
        return f"{self._pool_of(root['src_path']).id}:{self.dst_pool.id}"

    def _admit_tree(self, tree_items, win_open, remaining_s):
        """Whether a not-yet-started tree may begin now (window + ETA)."""
        if not win_open:
            return False
        mbps = (self.migration.throughput_ewma or {}).get(self._tree_key(tree_items))
        remaining_bytes = sum(int(it.get("size_bytes") or 0) for it in tree_items)
        tree_eta = mig.tree_eta_seconds(remaining_bytes, mbps)
        max_disk = max((int(it.get("size_bytes") or 0) for it in tree_items), default=0)
        max_disk_eta = mig.tree_eta_seconds(max_disk, mbps)
        return mig.tree_admitted(tree_eta, max_disk_eta, remaining_s, RSYNC_TIMEOUT)

    def _record_throughput(self, item):
        """Fold this disk's observed MB/s into the per-pool-pair EWMA, so the
        ETA estimate self-corrects as the run proceeds."""
        started = item.get("move_started_at")
        size = int(item.get("size_bytes") or 0)
        if not started or size <= 0:
            return
        elapsed = max(time() - float(started), 0.001)
        mbps = size / elapsed / 1_000_000
        key = f"{self._pool_of(item['src_path']).id}:{self.dst_pool.id}"
        ewma = dict(self.migration.throughput_ewma or {})
        ewma[key] = mig.ewma_update(ewma.get(key), mbps)
        self.migration.throughput_ewma = ewma

    def _record_job_rate(self, active, bytes_done=None):
        if bytes_done is None:
            bytes_done = (getattr(self.migration, "totals", None) or {}).get(
                "bytes_done"
            )
        self.migration.job_rate = mig.job_rate_update(
            getattr(self.migration, "job_rate", None),
            int(bytes_done or 0),
            active,
            time(),
        )

    # -- free-space percentage floor (start gate is in the apiv4 service) ---- #
    def _probe_free_space(self):
        """``(free_bytes, total_bytes)`` for the destination, or ``None`` until a
        reading is available. The runner has no pool mounts, so space is read via
        an async ``pool_free_space`` storage task: read a finished probe's result,
        (re-)enqueue a fresh one when the last reading is missing or stale, and
        cache it on the migration so the reading survives across 60s ticks."""
        probe = dict(getattr(self.migration, "space_probe", None) or {})
        task_id = probe.get("task_id")
        if task_id and Task.exists(task_id):
            try:
                task = Task(task_id)
                status = task.job_status
            except Exception:
                status, task = None, None
            if status and mig._job_finished(status):
                result = (task.result if task else None) or {}
                probe = {
                    "free_bytes": result.get("free_bytes"),
                    "total_bytes": result.get("total_bytes"),
                    "source": result.get("source"),
                    "at": time(),
                    "task_id": None,
                }
                self.migration.space_probe = probe
            elif status and mig._job_failed(status):
                probe["task_id"] = None
                self.migration.space_probe = probe
        probe = dict(getattr(self.migration, "space_probe", None) or {})
        if not probe.get("task_id"):
            at = probe.get("at")
            if at is None or (time() - at) > FREE_SPACE_STALE_S:
                path = self.dst_pool.mountpoint
                queue = self._pool_queue(path, "pool_free_space")
                if self.lane_is_drainable(Task._redis, queue):
                    probe["task_id"] = self._enqueue(
                        "pool_free_space", queue, {"path": path}
                    )
                    self.migration.space_probe = probe
        free, total = probe.get("free_bytes"), probe.get("total_bytes")
        return None if free is None else (free, total)

    def _paused_for_space(self):
        return (
            str(self.migration.status) == MigrationStatus.PAUSED.value
            and getattr(self.migration, "pause_reason", None) == "space"
        )

    def _space_floor_state(self, admitting=False, reserve_bytes=0):
        """True below the floor, False above it, None with no reading; ``reserve_bytes`` comes off ``free`` first to match the worker's free-needed guard."""
        min_free_pct = int(self.config.get("min_free_pct") or 0)
        min_free_bytes = int(self.config.get("min_free_bytes") or 0)
        if not (min_free_pct or min_free_bytes):
            return False
        if not admitting:
            if (
                str(self.migration.status)
                not in (
                    MigrationStatus.RUNNING.value,
                    MigrationStatus.WINDOW_CLOSED.value,
                )
                and not self._paused_for_space()
            ):
                return False
            if self.is_complete():
                return False
        reading = self.free_space_fn()
        if reading is None:
            return None
        free, total = reading
        return mig.space_floor_breached(
            free - int(reserve_bytes or 0), total, min_free_pct, min_free_bytes
        )

    def _space_floor_breached(self):
        """Whether the destination has dropped below the free-space floor
        (percentage and/or bytes). Only for an actively-moving job; a complete or
        idle one has nothing to protect, and an unknown reading never breaches."""
        return self._space_floor_state() is True

    def _pause_for_space(self):
        """Pause the job and record why in the durable log. No more moves are
        enqueued (the scheduler stops driving a paused job); in-flight moves
        finish on the worker and the admin resumes once space is reclaimed."""
        probe = getattr(self.migration, "space_probe", None) or {}
        free, total = probe.get("free_bytes"), probe.get("total_bytes")
        pct = mig.free_pct(free, total)
        min_free_pct = int(self.config.get("min_free_pct") or 0)
        min_free_bytes = int(self.config.get("min_free_bytes") or 0)
        self._log(
            "paused_min_free",
            f"destination below the free-space floor "
            f"({mig.describe_space_floor(free, total, min_free_pct, min_free_bytes)})"
            "; pausing, no more trees started until it clears",
            free_bytes=free,
            total_bytes=total,
            free_pct=pct,
            min_free_pct=min_free_pct,
            min_free_bytes=min_free_bytes,
        )
        self._claim_status(
            str(self.migration.status),
            MigrationStatus.PAUSED.value,
            pause_reason="space",
        )

    def _resume_after_space(self):
        # Returns whether it resumed (see _claim_resume); False if an admin pause won.
        if not self._claim_resume():
            return False
        probe = getattr(self.migration, "space_probe", None) or {}
        free, total = probe.get("free_bytes"), probe.get("total_bytes")
        min_free_pct = int(self.config.get("min_free_pct") or 0)
        min_free_bytes = int(self.config.get("min_free_bytes") or 0)
        self._log(
            "resumed_min_free",
            f"destination back above the free-space floor "
            f"({mig.describe_space_floor(free, total, min_free_pct, min_free_bytes)})"
            "; resuming",
            free_bytes=free,
            total_bytes=total,
            free_pct=mig.free_pct(free, total),
            min_free_pct=min_free_pct,
            min_free_bytes=min_free_bytes,
        )
        return True

    def _log(self, event, message, **data):
        """Append one entry to the migration's durable ``logs`` list."""
        entry = {"at": time(), "event": event, "message": message}
        entry.update({k: v for k, v in data.items() if v is not None})
        self.migration.logs = list(self.migration.logs or []) + [entry]

    def _publish_progress(self, force=False):
        """Best-effort XADD of a migration progress event so the change-handler
        emits the aggregate ``storage:migration`` SocketIO event. Never fails
        the tick — the ledger (not the socket) is the source of truth.

        Throttled per migration to one event per ``PROGRESS_THROTTLE_S`` so a
        burst of settling disks coalesces into one socket refresh; ``force``
        bypasses it for a status change or a pause/park, which the admin must see
        at once."""
        try:
            conn = shared_client(rq_url())
            if not force and not conn.set(
                f"migration:progress:{self.migration_id}",
                1,
                nx=True,
                ex=PROGRESS_THROTTLE_S,
            ):
                return
            _xadd_migration_event(conn, self.migration_id)
        except Exception:
            log.exception(
                "migration: could not publish progress event for %s",
                self.migration_id,
            )

    def _skip_tree(self, tree_items, state, reason):
        for it in tree_items:
            self._set(it, state=state, error=reason)
            self._audit(
                it, "skipped" if state == MigrationItemState.SKIPPED.value else "failed"
            )

    def _cancel_skip_tree(self, tree_items, reason):
        """Skip an UNCOMMITTED in-flight tree on cancel: take every disk out of
        maintenance back to its ORIGINAL status and mark it skipped — sources
        retained byte-identical, nothing move_deleted. Unlike the never-started
        cancel, these disks may already be in maintenance (a move was enqueued),
        so the status restore is mandatory; then ``is_complete`` -> ``reactivate``
        restores autostart and the job flips to canceled."""
        for it in tree_items:
            self._restore_storage_status(it)
            self._discard_destination(it)
            self._set(it, state=MigrationItemState.SKIPPED.value, error=reason)
            self._audit(it, "skipped")

    #: states in which the disk has (part of) a copy on the destination while
    #: its row still points at the source
    _COPIED_UNCOMMITTED = (
        MigrationItemState.MOVING.value,
        MigrationItemState.MOVED.value,
        MigrationItemState.REBASED.value,
    )

    def _discard_destination(self, item):
        """Place the removal of a copy the saga abandoned on the destination.

        Only a disk whose row does NOT point at the destination is touched: a
        committed ancestor abandoned by a failing tree keeps its new location.
        Same disposition and same lane rules as the source at release."""
        if str(item.get("state")) not in self._COPIED_UNCOMMITTED:
            return
        dst_path = item.get("dst_path")
        if not dst_path:
            return
        # without the preflight's proof the file may be the disk's only copy
        if not item.get("dst_owned"):
            log.warning(
                "migration %s: not discarding %s for %s: not proven written by "
                "this attempt",
                self.migration_id,
                dst_path,
                item["storage_id"],
            )
            self._set(item, dst_retained=True, dst_retained_path=dst_path)
            return
        sid = item["storage_id"]
        if self._is_media(item):
            try:
                if Media.exists(sid) and Media(sid).path == dst_path:
                    return
            except Exception:
                return
        else:
            if Storage.exists(sid) and Storage(sid).directory_path == item.get(
                "dst_dir"
            ):
                return
        action, reason = self._source_action()
        queue = self._pool_queue(dst_path, action)
        if not self.lane_is_drainable(Task._redis, queue):
            log.warning(
                "migration %s: no consumer for %s, retaining destination copy %s",
                self.migration_id,
                queue,
                dst_path,
            )
            self._set(item, dst_retained=True, dst_retained_path=dst_path)
            return
        task_id = self._enqueue(action, queue, {"path": dst_path})
        self._set(
            item, dst_action=action, dst_action_reason=reason, dst_task_id=task_id
        )

    def _unmovable_disk(self, tree_items):
        """Why the tree must not start, if one of its disks left ``ready`` since the plan."""
        for it in tree_items:
            if self._is_media(it):
                continue
            sid = it["storage_id"]
            status = Storage(sid).status if Storage.exists(sid) else None
            if status == "recycled":
                return f"disk {sid} is in the recycle bin"
            if status != "ready":
                return f"disk {sid} is {status or 'gone'}, not ready"
        return None

    def _gate_tree(self, tree_items):
        """Tree-level quiesce gate, evaluated BEFORE the tree starts moving.

        A running disk pins its whole tree: moving an ancestor would orphan the
        running disk's backing chain, and the running disk itself cannot rebase.
        So if ANY disk in the tree is not quiescable we must decide for the
        WHOLE tree up front (never partially migrate). Returns True when the
        tree is fully stopped and phase A may proceed.
        """
        # Only gate before the tree has started; once moving, never re-gate.
        if any(
            str(it["state"]) != MigrationItemState.PENDING.value for it in tree_items
        ):
            return True
        unmovable = self._unmovable_disk(tree_items)
        if unmovable:
            self._skip_tree(tree_items, MigrationItemState.SKIPPED.value, unmovable)
            return False
        force = bool(self.config.get("force_stop_desktops"))
        running = []
        for it in tree_items:
            for d in self._domains(it["storage_id"]):
                if mig.quiesce_decision(d.status, force) != "ok":
                    running.append(d)
        if not running:
            return True
        if not force:
            self._skip_tree(
                tree_items,
                MigrationItemState.SKIPPED.value,
                "tree has a running desktop and force-stop was not requested",
            )
            return False
        # force-stop: request a stop on every still-running domain, bounded so a
        # desktop that never stops fails the tree instead of looping forever.
        for d in running:
            if d.status == "Started":
                try:
                    d.status = "Stopping"
                except Exception:
                    log.exception("migration: force-stop failed on domain %s", d.id)
        attempts = max(int(it.get("attempts") or 0) for it in tree_items) + 1
        if attempts > QUIESCE_MAX_ATTEMPTS:
            self._skip_tree(
                tree_items,
                MigrationItemState.FAILED.value,
                "force-stop did not stop the tree's desktops in time",
            )
            return False
        for it in tree_items:
            self._set(it, attempts=attempts)
        return False

    # -- per-disk actions -------------------------------------------------- #
    def _claim_storage_task(self, item, task_id):
        """Record the saga task working this disk in the per-owner task index.

        The reconciler's Pass 2 lists every ``maintenance`` row and, when
        ``_task_alive`` finds no live task, finalizes it to ``ready`` and promotes
        its domains -- a disk we set to maintenance but never claimed would lose
        its durable start-block after one 90s sweep, WHILE rsync is still copying
        it. ``_task_alive`` (and ``abort_operations``, and the 428 gate) resolve
        liveness through the index, not the retired ``task`` scalar, so the claim
        MUST land in the index: the runner enqueues its tasks directly (see
        ``_enqueue``) and so never passes through ``create_task``, the one other
        place that indexes. Re-stamped at every phase so the claim does not lapse.
        """
        storage_id = item.get("storage_id")
        if not task_id or not storage_id:
            return
        try:
            index_task(
                Task._redis,
                Job.fetch(task_id, connection=Task._redis),
                [storage_id],
                kind="storage",
            )
        except Exception:
            log.exception(
                "migration: could not claim storage %s for task %s",
                storage_id,
                task_id,
            )

    def _park_domains(self, item):
        """Park the disk's STOPPED domains in ``Maintenance`` while their image
        moves, recording them in the ledger FIRST so a crash can still restore
        them.

        Parking is only safe once the storage carries a live task claim: the
        change-handler's stuck-domain sweep promotes a maintenance domain whose
        storage has none. ``None`` means never parked; the empty list is a
        settled answer.
        """
        if item.get("maintenance_domains") is not None or self._is_media(item):
            return
        parked = [d for d in self._domains(item["storage_id"]) if d.status == "Stopped"]
        self._set(item, maintenance_domains=[d.id for d in parked])
        for d in parked:
            try:
                d.current_action = "move"
                d.status = "Maintenance"
            except Exception:
                log.exception(
                    "migration: could not park domain %s of %s",
                    d.id,
                    item["storage_id"],
                )

    def _restore_domains(self, item):
        """Take the parked domains back to ``Stopped``. One that is no longer in
        ``Maintenance`` belongs to whatever moved it on: re-stopping it could
        yank a VM the engine has since started."""
        for domain_id in item.get("maintenance_domains") or []:
            try:
                domain = Domain(domain_id)
                if domain.status == "Maintenance":
                    domain.status = "Stopped"
                    domain.current_action = None
            except Exception:
                log.exception("migration: could not restore domain %s", domain_id)

    def _restore_storage_status(self, item):
        """Put a disk back the way we found it: its domains out of maintenance,
        and its storage to the status it held BEFORE we set it to maintenance
        (recorded at move start). Only disks we actually put into
        maintenance carry a recorded original, so an untouched disk (a
        never-started pending one) is left alone — never blindly forced to
        ``ready``, which would un-bin a ``recycled`` disk (saga-5).

        Nothing releases a claim here any more. We claim through the task index,
        which reclaims its own dangling members, so there is no counterpart to
        undo; and the row's ``task`` field is retired, kept only so a rollback
        can still read it, which is exactly why this must not write to it."""
        # Before the early return: a disk can carry parked domains and no
        # recorded original.
        self._restore_domains(item)
        orig = item.get("storage_orig_status")
        if orig is None or self._is_media(item):
            return
        try:
            Storage.update_document(
                item["storage_id"], {"status": orig}, validate=False
            )
        except Exception:
            log.exception(
                "migration: could not restore status on %s", item["storage_id"]
            )

    def _abandon_resume_blocked(self, item):
        """Bound the orphan-RESUME: count abandonment-driven re-enqueues of a
        disk's task and, once past MAX_ABANDON_RESTARTS, terminalize the tree
        instead of resuming again (a task whose worker keeps dying must not loop
        forever). Returns True when the budget is spent (caller must NOT
        re-enqueue); the first abandonment always resumes.

        The increment is a server-side atomic ``incr`` (not read-modify-write) so
        two concurrent drivers can never lose an update and defeat the bound."""
        n = StorageMigrationItem.incr(item["id"], "abandon_restarts")
        if n is None:  # item vanished
            return True
        item["abandon_restarts"] = n
        if n > MAX_ABANDON_RESTARTS:
            self._terminalize_tree_failure(item)
            return True
        return False

    def _start_preflight(self, item):
        # Read-only destination-clear check on the destination pool's worker (the
        # runner cannot see the pools). Before the claim, so a deferred tick
        # leaves no fence behind; idempotent, so a lost job re-enqueues.
        queue = self._pool_queue(
            item["dst_path"], "migration_verify_destination_absent"
        )
        if not self.lane_is_drainable(Task._redis, queue):
            log.warning(
                "migration %s: no consumer for %s, deferring preflight of %s",
                self.migration_id,
                queue,
                item["storage_id"],
            )
            return
        observed = item.get("preflight_task_id")
        # Atomic single-writer claim: fence preflight_task_id (None fresh / the
        # gone id on resume) so exactly one driver (re-)enqueues. State stays pending.
        fence = f"claim:{uuid4().hex}"
        if not StorageMigrationItem.claim(
            item["id"],
            when={
                "state": MigrationItemState.PENDING.value,
                "preflight_task_id": observed,
            },
            set_fields={"preflight_task_id": fence},
        ):
            return
        item["preflight_task_id"] = fence
        # A real (non-fence) prior id is an abandoned check we re-drive: bound the
        # resume. A fence is a reserved slot, not an abandonment, so never charged.
        observed_real = observed and not str(observed).startswith("claim:")
        if observed_real and self._abandon_resume_blocked(item):
            return
        task_id = self._enqueue(
            "migration_verify_destination_absent",
            queue,
            {"dst_path": item["dst_path"]},
        )
        self._claim_storage_task(item, task_id)
        self._set(item, preflight_task_id=task_id)

    def _destination_exists(self, item):
        # The destination holds an orphan a prior run left. Refuse the disk
        # without touching it (it never left pending) and record the path for the
        # census; the tree terminalizes and failure_policy decides the job.
        self._set(item, dst_retained_path=item["dst_path"])
        self._terminalize_tree_failure(
            item, reason=f"destination_exists: {item['dst_path']}"
        )

    def _start_move(self, item):
        observed = item.get("move_task_id")
        # Atomic single-writer claim: exactly one driver may (re-)enqueue this
        # move, so two overlapping drains can never launch two rsyncs onto the
        # same destination file (the one genuinely corrupting double-submit).
        # FRESH (pending): flip pending->moving AND reserve move_task_id with a
        # unique fence in ONE atomic update, so state==moving ALWAYS carries a task
        # id (no wedge window where a crash leaves moving+no-task-id unresumable).
        # RESUME (a gone/fenced move_task_id): re-fence the observed id.
        fence = f"claim:{uuid4().hex}"
        if observed is None:
            won = StorageMigrationItem.claim(
                item["id"],
                when={"state": MigrationItemState.PENDING.value},
                set_fields={
                    "state": MigrationItemState.MOVING.value,
                    "move_task_id": fence,
                    # a fresh move only ever follows a clear preflight
                    "dst_owned": True,
                },
            )
        else:
            # Guard the DISPATCHING state (moving), matching _start_rebase/_start_verify:
            # _mark_moved / _fail / _terminalize_tree_failure advance state OUT of moving
            # while leaving move_task_id unchanged, so a driver holding a stale
            # moving-snapshot must NOT win a resume claim after the disk already left
            # moving -- else it would regress MOVED->MOVING or resurrect a terminalized
            # FAILED/SKIPPED disk. The state guard makes any such stale claim fail.
            won = StorageMigrationItem.claim(
                item["id"],
                when={
                    "state": MigrationItemState.MOVING.value,
                    "move_task_id": observed,
                },
                set_fields={"move_task_id": fence},
            )
        if not won:
            return  # another driver won the claim; do not double-submit the rsync
        if observed is None:
            item["dst_owned"] = True
        item["state"] = MigrationItemState.MOVING.value
        item["move_task_id"] = fence
        # RESUME of a gone move -> bound the orphan-resume (only the winner counts).
        # A fence ("claim:<uuid>") is a slot we reserved but whose worker never ran
        # (e.g. a scheduler crash between the claim and the enqueue), NOT an abandoned
        # task -- re-driving it must not spend the MAX_ABANDON_RESTARTS budget meant
        # to bound genuine worker deaths.
        observed_real = observed and not str(observed).startswith("claim:")
        if observed_real and self._abandon_resume_blocked(item):
            return
        # A media has no storage row and blocks no desktop: read-only, and a
        # running guest holds its own open file. Nothing to record or park.
        if not self._is_media(item) and not self._prepare_disk_for_move(item):
            return
        queue = self._move_queue(item["src_path"])
        if not self.lane_is_drainable(Task._redis, queue):
            log.warning(
                "migration %s: no consumer for %s, deferring move of %s",
                self.migration_id,
                queue,
                item["storage_id"],
            )
            return
        bwlimit = int(self.config.get("bwlimit_kbs") or 0)
        task_id = self._enqueue(
            "move",
            queue,
            {
                "origin_path": item["src_path"],
                "destination_path": item["dst_path"],
                "method": "rsync",
                "bwlimit": bwlimit,
                "remove_source_file": False,  # keep source until release
                "trust_existing_destination": not item.get("recopy"),
                # worker-side floor: only the storage worker can see the pool
                # mounts, and only immediately before the copy is the figure true
                "min_free_bytes": int(self.config.get("min_free_bytes") or 0),
            },
            timeout=RSYNC_TIMEOUT,
        )
        self._claim_storage_task(item, task_id)
        self._set(
            item,
            state=MigrationItemState.MOVING.value,
            move_task_id=task_id,
            move_started_at=time(),
        )

    def _reconcile_regressed_pending(self, item):
        """Settle a pending disk that still carries a move id where it really is."""
        sid = item["storage_id"]
        if item.get("verify_passed") and self._row_at_destination(item):
            # an unhandled source goes back through release, never skipped
            if self._source_step_done(item):
                target = MigrationItemState.RELEASED.value
            else:
                target = MigrationItemState.DB_UPDATED.value
            log.warning(
                "migration %s: disk %s was pending with a stale move id but its row "
                "already points at the verified destination; settling it %s",
                self.migration_id,
                sid,
                target,
            )
            self._set(item, state=target, move_task_id=None)
            return
        # A live move id on a row a re-scan rewound to pending means the copy is
        # already on the destination: rejoin the saga where the move left it and let
        # the verify gate settle it. Clearing + re-preflighting trips destination_exists.
        move_status = (
            self.job_status_fn(item["move_task_id"])
            if item.get("move_task_id")
            else None
        )
        if mig._job_finished(move_status):
            log.warning(
                "migration %s: disk %s was rewound to pending but its move had "
                "finished; rejoining the saga at moved",
                self.migration_id,
                sid,
            )
            self._set(item, state=MigrationItemState.MOVED.value)
            return
        if move_status is not None and not mig._job_failed(move_status):
            log.warning(
                "migration %s: disk %s was rewound to pending while its move was in "
                "flight; restoring moving",
                self.migration_id,
                sid,
            )
            self._set(item, state=MigrationItemState.MOVING.value)
            return
        log.warning(
            "migration %s: clearing a stale move id left on pending disk %s by a "
            "re-scan; it will restart cleanly",
            self.migration_id,
            sid,
        )
        self._restore_storage_status(item)
        self._set(
            item,
            preflight_task_id=None,
            move_task_id=None,
            move_started_at=None,
            move_delete_task_id=None,
            verify_task_id=None,
            verify_passed=False,
            dst_owned=False,
            storage_orig_status=None,
            maintenance_domains=None,
        )

    def _source_step_done(self, item):
        """Whether the source has been handled (parked/deleted or retained)."""
        if item.get("source_retained"):
            return True
        task = item.get("move_delete_task_id")
        return bool(task) and mig._job_finished(self.job_status_fn(task))

    def _row_at_destination(self, item):
        sid = item["storage_id"]
        if self._is_media(item):
            return Media.exists(sid) and Media(sid).path == item.get("dst_path")
        return Storage.exists(sid) and Storage(sid).directory_path == item.get(
            "dst_dir"
        )

    #: the item fields naming the tasks the runner itself enqueued on the disk
    _OWN_TASK_FIELDS = (
        "preflight_task_id",
        "move_task_id",
        "rebase_task_id",
        "verify_task_id",
        "move_delete_task_id",
    )

    @classmethod
    def _has_foreign_pending_task(cls, item):
        """Whether a task that is not the item's own is still working its disk.

        Every task of the index is read, not only the newest: the item's own
        preflight is newer than a foreign read and would hide it. Unreadable
        counts as busy.
        """
        own = {item.get(field) for field in cls._OWN_TASK_FIELDS}
        try:
            for task_id in owner_task_ids(Task._redis, item["storage_id"], strict=True):
                if task_id in own or str(task_id).startswith("claim:"):
                    continue
                if Task.exists(task_id) and Task(task_id).pending:
                    return True
            return False
        except Exception:
            log.exception(
                "migration: could not read the tasks of %s", item["storage_id"]
            )
            return True

    def _prepare_disk_for_move(self, item):
        # Record the storage's pre-migration status ONCE (before maintenance) so
        # release/failure restore the ORIGINAL status rather than a hardcoded
        # "ready" that would un-bin a recycled disk (saga-5).
        first_park = item.get("storage_orig_status") is None
        if first_park and self._has_foreign_pending_task(item):
            log.info(
                "migration: %s has a pending task, leaving it for the next pass",
                item["storage_id"],
            )
            return False
        if first_park:
            try:
                cur = Storage(item["storage_id"]).status
            except Exception:
                cur = None
            if cur and cur != "maintenance":
                self._set(item, storage_orig_status=cur)
            else:
                # Without a recorded original we could not put the disk back:
                # release would leave it in maintenance for the reconciler to
                # finalize to "ready", which UN-BINS a recycled disk -- the exact
                # outcome the record exists to prevent. Refuse this disk instead
                # of moving it and losing where it belonged.
                self._set(
                    item,
                    error=(
                        "cannot record the disk's pre-migration status; refusing "
                        "to move it rather than risk restoring the wrong one"
                    ),
                )
                self._fail(item)
                return False
        # Per-disk maintenance marker (durable storage-layer start-block).
        # NOT set_maintenance("move") — that refuses a parent-with-children;
        # migration legitimately moves parents (children rebase afterwards).
        # a task that parked the disk in between (a dig of a base) keeps it
        try:
            if first_park:
                parked = Storage.update_document_if(
                    item["storage_id"],
                    {"status": "maintenance"},
                    field="status",
                    values=(item["storage_orig_status"],),
                    validate=False,
                )
            else:
                parked = True
                Storage.update_document(
                    item["storage_id"], {"status": "maintenance"}, validate=False
                )
        except Exception:
            parked = True
            log.exception(
                "migration: could not set maintenance on %s", item["storage_id"]
            )
        if not parked:
            self._set(
                item,
                error="another task parked the disk before the migration could",
            )
            self._fail(item)
            return False
        # ...and the domains follow their disk in, as set_maintenance would have
        # done for us.
        self._park_domains(item)
        # parked, so nothing new derives from it: whatever reads it now is final
        stray = self._unplanned_children(item) if first_park else []
        if stray:
            self._fail(
                item,
                reason=f"disks this migration does not move read through it: {stray[:3]}",
            )
            return False
        return True

    def _tree_src_paths(self, item):
        return [
            it["src_path"] for it in self._items() if it["tree_id"] == item["tree_id"]
        ]

    def _unplanned_children(self, item):
        """Children of the disk, in the database or on disk, that the plan does not move."""
        from isardvdi_common.lib.storage.storage import StorageProcessed

        tree = [it for it in self._items() if it["tree_id"] == item["tree_id"]]
        planned = {it["storage_id"] for it in tree}
        try:
            stray = [
                child.id
                for child in Storage.get_children([item["storage_id"]])
                if child.id not in planned
            ]
        except Exception:
            log.exception(
                "migration: cannot read the children of %s", item["storage_id"]
            )
            return ["children unreadable"]
        scan = StorageProcessed.scan_on_disk_dependents(item["src_path"])
        if not scan["ok"]:
            return [f"on-disk children unverified ({scan.get('reason')})"]
        moved = {it["src_path"] for it in tree}
        return stray + [
            path
            for path in scan["dependents"] + scan["unreadable"]
            if path not in moved
        ]

    def _mark_moved(self, item):
        self._record_throughput(item)
        # Clean phase advance: reset the orphan-resume bound so abandon_restarts
        # counts CONSECUTIVE abandonments per phase, not cumulatively across the
        # disk's whole move->rebase->db lifetime (kinder to a flaky host).
        self._set(
            item,
            state=MigrationItemState.MOVED.value,
            abandon_restarts=0,
            recopy=False,
        )

    def _skip_move(self, item):
        # dst == src (same-pool, or already in the destination pool): the file is
        # already at its destination. Skip the rsync entirely — and the
        # maintenance marker, since nothing physically moves (the job-wide
        # autostart guard and the quiesce gate already protect the disk). Advance
        # straight to moved so any rebase/db_update still runs.
        self._set(item, state=MigrationItemState.MOVED.value)

    def _start_rebase(self, item):
        # Before the claim, so a deferred tick leaves no fence behind and charges
        # no abandon.
        queue = self._pool_queue(item["dst_path"], "rebase")
        if not self.lane_is_drainable(Task._redis, queue):
            log.warning(
                "migration %s: no consumer for %s, deferring %s of %s",
                self.migration_id,
                queue,
                "rebase",
                item["storage_id"],
            )
            return
        observed = item.get("rebase_task_id")
        # Atomic single-writer claim: fence rebase_task_id (None fresh / the gone
        # id on resume) so exactly one driver (re-)enqueues. State stays ``moved``.
        fence = f"claim:{uuid4().hex}"
        if not StorageMigrationItem.claim(
            item["id"],
            when={"state": MigrationItemState.MOVED.value, "rebase_task_id": observed},
            set_fields={"rebase_task_id": fence},
        ):
            return
        item["rebase_task_id"] = fence
        # rebase_task_id already set -> RE-ENQUEUE of a lost/abandoned rebase
        # (rebase -u is idempotent) -> resume, bounded. A fence ("claim:<uuid>") is
        # a reserved-but-never-run slot, not an abandoned task -> don't charge it.
        observed_real = observed and not str(observed).startswith("claim:")
        if observed_real and self._abandon_resume_blocked(item):
            return
        task_id = self._enqueue(
            "rebase",
            queue,
            {
                "child_path": item["dst_path"],
                "new_backing_path": item["parent_dst_path"],
                # qemu_img_check the rebased chain before advancing (the disks
                # live on the storage worker, so the verify runs there).
                "verify": bool(self.config.get("verify", True)),
            },
        )
        self._claim_storage_task(item, task_id)
        self._set(item, rebase_task_id=task_id)

    def _mark_rebased(self, item):
        # Clean phase advance -> reset the orphan-resume bound (see _mark_moved).
        self._set(item, state=MigrationItemState.REBASED.value, abandon_restarts=0)

    def _skip_rebase(self, item):
        self._set(item, state=MigrationItemState.REBASED.value, abandon_restarts=0)

    def _db_update(self, item):
        if self._is_media(item):
            # The domain stores only the media id and the engine resolves the
            # path at every boot, so this one write moves every consumer at once.
            Media.update_document(
                item["storage_id"], {"path_downloaded": item["dst_path"]}
            )
            self._set(
                item, state=MigrationItemState.DB_UPDATED.value, abandon_restarts=0
            )
            return
        # Re-point the storage row at the disk's new location. RethinkDB
        # deep-merges, so the qemu-img-info update preserves actual-size /
        # virtual-size.
        info = {"filename": item["dst_path"]}
        # saga-3: a non-root disk was rebased onto its parent's NEW path, so the
        # DB backing fields must follow too — otherwise backing-filename /
        # full-backing-filename keep pointing at the deleted old parent and
        # DB-based chain audits flag a disk/DB mismatch. The root's backing is
        # outside the migrated tree (unchanged), so leave it alone.
        if item.get("parent_dst_path"):
            info["backing-filename"] = item["parent_dst_path"]
            info["full-backing-filename"] = item["parent_dst_path"]
        Storage.update_document(
            item["storage_id"],
            {"directory_path": item["dst_dir"], "qemu-img-info": info},
            validate=False,
        )
        # Clean phase advance -> reset the orphan-resume bound so the verify
        # phase starts the consecutive-abandonment count fresh (see _mark_moved).
        self._set(item, state=MigrationItemState.DB_UPDATED.value, abandon_restarts=0)

    def _start_verify(self, item):
        # UNCONDITIONAL pre-release destination gate: prove the destination is
        # sound (exists + qemu-img check +, for a non-root, backing repointed to
        # the parent's NEW path) BEFORE the source is ever deleted. Runs on the
        # destination pool's worker (where the file lives). Read-only, so a lost
        # job is safe to re-enqueue. A root has no in-tree parent, so no backing
        # expectation; a non-root must back onto parent_dst_path.
        # Before the claim, so a deferred tick leaves no fence behind and charges
        # no abandon.
        queue = self._pool_queue(item["dst_path"], "migration_verify_destination")
        if not self.lane_is_drainable(Task._redis, queue):
            log.warning(
                "migration %s: no consumer for %s, deferring %s of %s",
                self.migration_id,
                queue,
                "verify",
                item["storage_id"],
            )
            return
        observed = item.get("verify_task_id")
        # Atomic single-writer claim: fence verify_task_id (None fresh / the gone
        # id on resume) so exactly one driver (re-)enqueues. State stays ``rebased``.
        fence = f"claim:{uuid4().hex}"
        if not StorageMigrationItem.claim(
            item["id"],
            when={
                "state": MigrationItemState.REBASED.value,
                "verify_task_id": observed,
            },
            set_fields={"verify_task_id": fence},
        ):
            return
        item["verify_task_id"] = fence
        # verify_task_id already set -> RE-ENQUEUE of a lost/abandoned verify
        # (read-only, idempotent) -> resume, bounded. A fence ("claim:<uuid>") is
        # a reserved-but-never-run slot, not an abandoned task -> don't charge it.
        observed_real = observed and not str(observed).startswith("claim:")
        if observed_real and self._abandon_resume_blocked(item):
            return
        task_id = self._enqueue(
            "migration_verify_destination",
            queue,
            {
                "dst_path": item["dst_path"],
                "expect_backing": item.get("parent_dst_path"),
                # A media is verified by size: no qcow2 header, no chain.
                "expect_bytes": (
                    item.get("size_bytes") if self._is_media(item) else None
                ),
                "src_path": item.get("src_path"),
            },
        )
        self._claim_storage_task(item, task_id)
        self._set(item, verify_task_id=task_id)

    def _mark_verified(self, item):
        # Persist a passed pre-release gate. The disk stays ``rebased`` (db_update
        # is deferred to Phase B2, after the WHOLE tree's gate passes), so — unlike
        # move/rebase, whose finished job is recorded as a state transition — the
        # pass has no state to live in and would otherwise survive only in the
        # ephemeral rq job result, which expires between ticks on a many-disk tree
        # and made the gate re-verify forever. Flagging it makes the pass durable.
        self._set(item, verify_passed=True)
        self._flag_leaks(item)

    def _flag_leaks(self, item):
        """A gate that passed with leaked clusters leaves the mark on the disk;
        the job result may already be gone, and then the mark is simply not
        made -- the check is repeatable."""
        if self._is_media(item):
            return
        try:
            result = Task(item["verify_task_id"]).result
            leaks = (
                int((result or {}).get("leaks") or 0) if isinstance(result, dict) else 0
            )
        except Exception:
            return
        if leaks:
            self._flag(item, "repair_leaks", {"leaks": leaks})

    def _flag(self, item, action, detail):
        try:
            Storage.flag_pending(
                item["storage_id"],
                action,
                f"migration:{self.migration_id}",
                detail,
            )
        except Exception:
            log.exception(
                "migration: could not flag %s on %s", action, item["storage_id"]
            )

    def _release(self, item):
        # Whole tree is committed AND every destination has passed the pre-release
        # verify gate by now (tree_next only reaches release once a disk is
        # db_updated and its verify task finished), so deleting the source cannot
        # orphan a not-yet-rebased child or strand a disk on a bad destination.
        # Restore the storage to its ORIGINAL status (saga-5: not hardcoded
        # "ready"), then delete the source LAST.
        self._restore_storage_status(item)
        # A media the guest still has open must keep its source: the row already
        # points at the copy, both files are identical, and deleting the one a
        # running qemu holds buys nothing. An unreadable holder list retains too.
        if self._is_media(item):
            holders = self._media_held_by_started(item["storage_id"])
            if holders is None or holders:
                self._set(
                    item,
                    state=MigrationItemState.RELEASED.value,
                    move_delete_task_id=None,
                    source_retained=True,
                    source_retained_path=item["src_path"],
                )
                self._audit(item, "moved_ok")
                return
        action, reason = self._source_action()
        queue = self._pool_queue(item["src_path"], action)
        if not self.lane_is_drainable(Task._redis, queue):
            # Mark, never defer: the tree is already committed, and holding the
            # release hostage to a pool outage would keep its desktops down.
            log.warning(
                "migration %s: no consumer for %s, retaining source %s",
                self.migration_id,
                queue,
                item["src_path"],
            )
            self._set(
                item,
                state=MigrationItemState.RELEASED.value,
                move_delete_task_id=None,
                source_retained=True,
                source_retained_path=item["src_path"],
            )
            self._audit(item, "moved_ok")
            return
        if reason:
            log.warning(
                "migration %s: %s for %s, parking the source instead of deleting",
                self.migration_id,
                reason,
                item["src_path"],
            )
        del_task_id = self._enqueue(
            action,
            queue,
            {"path": item["src_path"], "covered_paths": self._tree_src_paths(item)},
        )
        self._set(
            item,
            state=MigrationItemState.RELEASED.value,
            move_delete_task_id=del_task_id,
            source_action=action,
            source_action_reason=reason,
        )
        # move_delete parks the source under <dir>/deleted/ with no row pointing
        # there; mark the orphan so pending_ids("delete_backup") finds it (the
        # sweep never deletes a backup automatically).
        src_dir = dirname(item["src_path"])
        self._flag(
            item,
            "delete_backup",
            {
                "path": join(src_dir, RECYCLE_BIN_DIR, basename(item["src_path"])),
                "src_dir": src_dir,
            },
        )
        self._audit(item, "moved_ok")

    def _source_action(self):
        """The task to place for a committed disk's source, and why it differs
        from what the job asked for (None when it does not)."""
        # no value == created before the knob: keep parking, as it always did
        disposition = self.config.get("source_disposition") or "recycle_bin"
        if disposition == "recycle_bin":
            return "move_delete", None
        if disposition == "system":
            try:
                if self._system_delete_action() != "delete":
                    return "move_delete", None
            except Exception:
                return "move_delete", "system_action_unreadable"
        if not bool(self.config.get("verify", True)):
            return "move_delete", "verify_off"
        return "delete", None

    @staticmethod
    def _system_delete_action():
        # lazy: the recycle-bin helper imports half the product
        from isardvdi_common.helpers.recycle_bin import Helpers as RecycleBinHelpers

        return RecycleBinHelpers.get_delete_action()

    def _skip_release(self, item):
        # dst == src: there is no separate source to delete — move_delete would
        # destroy the live disk in place. The disk was never moved (so never set
        # to maintenance), so restore has nothing to put back; it runs anyway for
        # the case where a parent's move did record one.
        self._set(item, state=MigrationItemState.RELEASED.value)
        self._restore_storage_status(item)
        self._audit(item, "in_place")

    def _terminalize_tree_failure(self, item, reason=None):
        """A disk's move/rebase failed (action ``fail``) or it is already failed
        and blocks its tree (action ``blocked``). Terminalize the WHOLE tree so
        the job can finish and ``reactivate()`` runs (autostart restored),
        instead of wedging: the failed disk -> failed, its descendants and the
        rest of the tree -> skipped (abandoned, sources retained). Each affected
        disk's storage is taken out of maintenance back to its original status
        (qcow-1 / scheduler-1 / qcow-3 / saga-5)."""
        tree_items = [it for it in self._items() if it["tree_id"] == item["tree_id"]]
        # Idempotent: a tree with a failed disk keeps yielding ``blocked`` every
        # tick until the whole JOB completes, so once the tree is fully
        # terminalized do nothing — neither re-audit nor re-restore.
        if all(str(it["state"]) in mig._TERMINAL_STATES for it in tree_items):
            return
        # The triggering disk may already be `failed` (set by the generic
        # exception handler), which plan_tree_failure leaves untouched — reset
        # its storage explicitly so it never stays stuck in maintenance.
        self._restore_storage_status(item)
        reason = reason if reason is not None else self._failure_reason(item)
        damage = mig.damage_from_reason(reason)
        changes = mig.plan_tree_failure(tree_items, item["storage_id"], reason=reason)
        changed_ids = {it["id"] for it, _s, _r in changes}
        # The triggering disk may already be ``failed`` (generic exception
        # handler), so plan_tree_failure leaves it untouched and out of ``changes``
        # — audit it here so its failure is still recorded exactly once.
        if item["id"] not in changed_ids and str(item["state"]) == "failed":
            if damage is not None:
                self._mark_damaged(item, damage)
            self._audit(item, "failed")
        for it, new_state, why in changes:
            self._restore_storage_status(it)
            self._discard_destination(it)
            # after the restore, so damaged is the status that stays
            if damage is not None and it["id"] == item["id"]:
                self._mark_damaged(it, damage)
            self._set(it, state=new_state, error=why)
            # AUDIT: the triggering disk -> failed, the rest of the tree -> skipped.
            self._audit(it, "failed" if new_state == "failed" else "skipped")

    def _mark_damaged(self, item, reason):
        """The source failed qemu-img check: leave the disk in a state that says
        so instead of the ``ready`` it came from, and remember it on the item so
        the job can decide between pausing and going on."""
        self._set(item, damaged=True, damage_reason=reason)
        if self._is_media(item):
            return
        try:
            Storage.update_document(
                item["storage_id"],
                {"status": "damaged", "damage_reason": reason},
                validate=False,
            )
        except Exception:
            log.exception("migration: could not mark %s damaged", item["storage_id"])
        self._flag(item, "review_damage", {"reason": reason})

    def _fail(self, item, reason=None):
        if reason is None and str(item.get("state")) == MigrationItemState.MOVING.value:
            reason = self._failure_reason(item)
            if mig.is_space_floor_refusal(reason):
                self._defer_for_space(item, reason)
                return
        # on_damaged=repair_*: a destination that failed verify on repairable
        # damage gets ONE repair attempt (the repair task) before terminalizing;
        # a clean re-verify then lets the disk continue in the batch -- but never
        # a disk with descendants (a repair rewrites the qcow2 they back onto).
        on_damaged = self.config.get("on_damaged") or "pause"
        if (
            on_damaged in ("repair_leaks", "repair_all")
            and not item.get("repair_attempted")
            and not self._is_media(item)
            and mig.damage_from_reason(self._failure_reason(item)) is not None
        ):
            if self._has_descendants(item):
                self._skip_repair_has_descendants(item)
                return
            if self._try_repair(
                item, "leaks" if on_damaged == "repair_leaks" else "all"
            ):
                return
        self._terminalize_tree_failure(item, reason)

    def _defer_for_space(self, item, reason):
        """Put a disk the worker refused for lack of room back to pending, uncounted."""
        self._restore_storage_status(item)
        self._set(
            item,
            state=MigrationItemState.PENDING.value,
            move_task_id=None,
            dst_owned=False,
            maintenance_domains=None,
            storage_orig_status=None,
            error=reason,
            space_deferrals=int(item.get("space_deferrals") or 0) + 1,
        )
        self._audit(item, "deferred_space")
        self._space_deferred = True

    def _has_descendants(self, item):
        """Whether the disk has children. Fail-safe: an unreadable graph counts as
        having them, so a repair is never risked on a parent."""
        try:
            return bool(Storage(item["storage_id"]).children)
        except Exception:
            log.exception(
                "migration: could not read children of %s; refusing in-flight repair",
                item["storage_id"],
            )
            return True

    def _skip_repair_has_descendants(self, item):
        """Refuse the repair, record it, terminalize (which pauses the job by the
        on_damaged knob), then point review_damage at the manual procedure."""
        reason = self._failure_reason(item)
        self._set(item, repair_action="skipped_has_descendants", repair_attempted=True)
        self._audit(item, "repair_skipped_has_descendants")
        self._terminalize_tree_failure(item)
        # Enriches the review_damage flag terminalize just wrote (last write wins).
        self._flag(
            item,
            "review_damage",
            {
                "reason": reason,
                "note": "template with descendants: manual repair procedure",
            },
        )

    def _try_repair(self, item, what):
        """Enqueue the repair on the damaged destination and move the disk
        into ``repairing``; return False (fall through to terminalize) when the
        lane has no consumer. The disk is already in maintenance with its
        desktops stopped and its children not yet moved, so the repair's
        preconditions hold by construction."""
        queue = self._pool_queue(item["dst_path"], "qemu_img_check_repair")
        if not self.lane_is_drainable(Task._redis, queue):
            return False
        task_id = self._enqueue(
            "qemu_img_check_repair",
            queue,
            {"storage_path": item["dst_path"], "what": what},
        )
        self._set(
            item,
            state=MigrationItemState.REPAIRING.value,
            repair_task_id=task_id,
            repair_action=what,
            repair_attempted=True,
        )
        self._audit(item, "repair_started")
        return True

    def _mark_repaired(self, item):
        """The in-flight repair finished: record its result and send the disk back
        through the verify gate (rebased, verify cleared). A clean re-verify lets
        it continue; a still-damaged one terminalizes (repair_attempted is set)."""
        try:
            result = Task(item["repair_task_id"]).result
        except Exception:
            result = None
        self._set(
            item,
            state=MigrationItemState.REBASED.value,
            repair_result=result,
            verify_passed=False,
            verify_task_id=None,
        )
        self._audit(item, "repaired")

    def _repair_failed(self, item):
        self._terminalize_tree_failure(item)

    def _blocked(self, item):
        self._terminalize_tree_failure(item)

    _ACTIONS = {
        "start_preflight": _start_preflight,
        "destination_exists": _destination_exists,
        "reconcile_pending": _reconcile_regressed_pending,
        "start_move": _start_move,
        "skip_move": _skip_move,
        "mark_moved": _mark_moved,
        "start_rebase": _start_rebase,
        "mark_rebased": _mark_rebased,
        "skip_rebase": _skip_rebase,
        "db_update": _db_update,
        "start_verify": _start_verify,
        "mark_verified": _mark_verified,
        "release": _release,
        "skip_release": _skip_release,
        "mark_repaired": _mark_repaired,
        "repair_failed": _repair_failed,
        "fail": _fail,
        "blocked": _blocked,
    }

    def _claim_status(self, expected, target, **fields):
        """Move the status only while the row still reads ``expected``; apiv4's set_action takes no lease."""
        data = {"status": target, **fields}
        claimed = StorageMigration.update_document_if(
            self.migration.id,
            data,
            field="status",
            values=(expected,),
            validate=False,
        )
        if claimed:
            self.migration._update_cache(**data)
        else:
            self.migration.fresh_status()
            log.info(
                "migration %s: status changed under the tick, keeping %s (wanted %s)",
                self.migration_id,
                self.migration.status,
                target,
            )
        return claimed

    def _claim_resume(self):
        # Resume keyed on pause_reason, NOT status (a manual/failure pause shares
        # status="paused", so a status key would clobber an admin pause that raced in).
        data = {"status": MigrationStatus.RUNNING.value, "pause_reason": None}
        claimed = StorageMigration.update_document_if(
            self.migration.id,
            data,
            field="pause_reason",
            values=("load", "space"),
            validate=False,
        )
        if claimed:
            self.migration._update_cache(**data)
        else:
            self.migration.fresh_status()
            log.info(
                "migration %s: pause became %s under the tick; not resuming",
                self.migration_id,
                self.migration.pause_reason,
            )
        return claimed

    # -- adaptive load policy ---------------------------------------------- #
    def _started_desktops_count(self):
        """Cheapest honest signal of "the system is in use". None on any error,
        so a DB blip abstains rather than reading as idle."""
        try:
            with Domain._rdb_context():
                return int(
                    r.table(Domain._rdb_table)
                    .get_all("Started", index="status")
                    .count()
                    .run(Domain._rdb_connection)
                )
        except Exception:
            log.exception("migration: could not count Started desktops")
            return None

    def _governor_busy(self):
        """True if any governed worker is at its heavy cap or deferring; None
        when no worker publishes status (signal absent) or on error."""
        try:
            conn = shared_client(
                rq_url(),
                decode_responses=True,
                socket_timeout=5,
                socket_connect_timeout=5,
            )
            keys = list(conn.scan_iter(match="governor:worker:*", count=100))
            if not keys:
                return None
            for key in keys:
                if any(v == "1" for v in conn.hmget(key, "deferring", "at_cap")):
                    return True
            return False
        except Exception:
            log.exception("migration: could not read governor worker status")
            return None

    def _sample_load(self):
        """Real-load signals (best-effort; an absent one abstains in
        classify_load): Started desktops always, the governor when workers
        publish it. A ledger ``load_state.sample_override`` forces the sample for
        a live reproduction."""
        override = (self.migration.load_state or {}).get("sample_override")
        if isinstance(override, dict):
            return dict(override)
        sample = {}
        started = self._started_desktops_count()
        if started is not None:
            sample["desktops_started"] = started
        governor = self._governor_busy()
        if governor is not None:
            sample["governor_busy"] = governor
        return sample

    def _append_load_log(self, action, reason, parallelism, sample, at):
        entry = {
            "at": at,
            "event": f"load_{action}",
            "reason": reason,
            "parallelism": parallelism,
            "sample": sample,
        }
        logs = list(self.migration.logs or [])
        logs.append(entry)
        self.migration.logs = logs[-LOAD_LOG_CAP:]

    def _apply_load_policy(self):
        """Sample load, run the pure decision, apply it: write ONLY parallelism
        (merged over the current config, never resetting the rest), or soft-pause
        / resume by load. Returns True if the job is load-paused after this tick
        (the caller then drives no trees)."""
        status = str(self.migration.status)
        paused_by_load = (
            status == MigrationStatus.PAUSED.value
            and self.migration.pause_reason == "load"
        )
        if not paused_by_load:
            # the loop only throttles a running job and only resumes its own
            # pause; a manual/failure pause and every other parked status are left.
            if status != MigrationStatus.RUNNING.value:
                return False
        load_state = dict(self.migration.load_state or {})
        sample = self._load_sample_fn()
        state = {
            "parallelism": int(self.config.get("parallelism") or 1),
            "clean_ticks": int(load_state.get("clean_ticks") or 0),
            "paused_by_load": paused_by_load,
        }
        decision = mig.decide(sample, state, self.config.get("load_policy"))
        now = time()
        if decision.action in ("lower", "raise"):
            # write ONLY parallelism (rethinkdb deep-merges nested objects) so a
            # concurrent update_config of another field is not clobbered here
            self.migration.update_document(
                self.migration.id,
                {"config": {"parallelism": decision.parallelism}},
                validate=False,
            )
            self.config["parallelism"] = decision.parallelism
            self._append_load_log(
                decision.action, decision.reason, decision.parallelism, sample, now
            )
        elif decision.action == "pause":
            self._claim_status(
                status, MigrationStatus.PAUSED.value, pause_reason="load"
            )
            self._append_load_log(
                decision.action, decision.reason, decision.parallelism, sample, now
            )
        elif decision.action == "resume":
            if self._claim_resume():
                self._append_load_log(
                    decision.action, decision.reason, decision.parallelism, sample, now
                )
        load_state.update(
            clean_ticks=decision.clean_ticks,
            last_action=decision.action,
            last_reason=decision.reason,
            effective_parallelism=decision.parallelism,
            sample=sample,
            at=now,
        )
        self.migration.load_state = load_state
        return str(self.migration.status) == MigrationStatus.PAUSED.value

    @staticmethod
    def _tree_settled(tree_items):
        return mig.tree_phase([it["state"] for it in tree_items]) == "done"

    def _step_tree(self, tree_id, tree_items, finishing, results):
        """Advance one tree by one step; appends its ``(tree, item, action)`` to
        ``results`` and returns ``(failed, space_deferred)``."""
        if not self._gate_tree(tree_items):
            results.append((tree_id, None, "gated"))
            return False, False
        item, action = mig.tree_next(tree_items, self.job_status_fn)
        # R2 cancel-aware skip: under cancel (finishing_tree), never START or
        # RESUME an un-started — possibly large — move/rebase/verify on a tree
        # that has committed no disk yet. Discard the in-progress work and
        # skip the tree cleanly (sources retained byte-identical, storage
        # status restored), driving the job to canceled. A tree that already
        # committed a disk still finishes normally.
        if mig.cancel_skips_tree(tree_items, action, finishing):
            self._cancel_skip_tree(tree_items, "canceled before tree committed")
            results.append((tree_id, None, "canceled"))
            return False, False
        results.append((tree_id, item["id"] if item else None, action))
        handler = self._ACTIONS.get(action)
        if handler is None:
            return False, False
        failed = False
        deferred_before = self._space_deferred
        self._driving_tree = tree_id
        try:
            handler(self, item)
        except Exception:
            log.exception(
                "migration: action %s failed on item %s",
                action,
                item.get("id") if item else None,
            )
            if item:
                self._set(
                    item,
                    state=MigrationItemState.FAILED.value,
                    error=f"action {action} raised",
                )
                failed = True
        finally:
            self._driving_tree = None
        if self._space_deferred and not deferred_before:
            results[-1] = (tree_id, results[-1][1], "space_deferred")
            return failed, True
        return failed, False

    # -- tick -------------------------------------------------------------- #
    def tick(self):
        """Advance every tree by at most one step. Returns a list of
        ``(tree_id, item_id|None, action)`` describing what happened."""
        self._incremental = False
        self._snapshot = None
        self._progressed = False
        self._restored = set()
        self.migration.fresh_status()
        # re-read config so a mid-drain update_config edit is honoured this tick
        self.config = self.migration.fresh_config()
        # Adaptive load policy runs BEFORE the tree-driving reads parallelism; a
        # job parked by load drives no trees and resumes on a later clean tick.
        if mig.load_policy_is_adaptive(self.config):
            if self._apply_load_policy():
                self._record_job_rate(False)
                self._publish_progress(force=True)
                return []
        # Cancel = finish-current-tree (P2.4): once an admin cancels, the job is
        # in finishing_tree — stop starting new trees (skip the not-started
        # ones), let in-flight trees finish, then flip to canceled.
        finishing = str(self.migration.status) == MigrationStatus.FINISHING_TREE.value
        held = self._held()

        # Window + ETA admission gate (P2.2): a not-yet-started tree only begins
        # inside the window and only if its ETA fits; in-flight trees always run
        # to completion (respecting the 12h move-task timeout), never abandoned
        # mid-chain when the window closes. Computed first: it gates the re-scan
        # and the autostart suppression below.
        has_window, win_open, remaining_s = self._window_state()

        # Free-space floor (min_free_pct): a running job whose destination has
        # dropped below the floor is PAUSED before any more moves are enqueued
        # (in-flight ones finish). Checked while the window is open, when trees
        # would otherwise start/advance; the start gate is the apiv4 service's.
        space_paused = self._paused_for_space()
        if not finishing and win_open and not held:
            if space_paused:
                if self._space_floor_state() is False:
                    if self._resume_after_space():
                        space_paused = False
                    else:
                        # an admin pause won the resume race: honour it this tick
                        held = self._held()
            elif self._space_floor_breached():
                self._pause_for_space()
                self._record_job_rate(False)
                self._publish_progress(force=True)
                return [("__space__", None, "paused_min_free")]

        # RECURRING re-scan (per rescan_cadence): re-resolve the selection and add
        # newly-matching disks (occurrence edge also re-arms failed/skipped disks
        # + quarantines per failure_policy). Runs BEFORE reading items so fresh
        # pending rows drain this same tick. No-op for a one-shot job.
        if not finishing and not space_paused and not held:
            self._maybe_rescan_occurrence()

        items = self._items()
        trees = {}
        for it in items:
            trees.setdefault(it["tree_id"], []).append(it)
        # The order the PLAN froze, not the ledger's: under a byte budget the
        # tail does not move, so it must be the order the admin approved.
        trees = {
            tid: trees[tid]
            for tid in mig.sort_tree_ids(
                {tid: tis[0].get("tree_order_key") for tid, tis in trees.items()},
                self.config.get("order"),
            )
        }

        # Parallelism gate (P2.3): bound concurrent trees to config.parallelism
        # so the storage worker is not oversubscribed. In-flight trees keep
        # advancing; only STARTING a new tree consumes a slot.
        phases = {
            tid: mig.tree_phase([it["state"] for it in tis])
            for tid, tis in trees.items()
        }
        slots = mig.admission_slots(
            list(phases.values()), self.config.get("parallelism")
        )
        # a scheduled job at its window opening skips the check above
        if (
            not finishing
            and win_open
            and not space_paused
            and slots > 0
            and any(p == "not_started" for p in phases.values())
            and self._space_floor_state(admitting=True) is True
        ):
            self._pause_for_space()
            self._record_job_rate(False)
            self._publish_progress(force=True)
            return [("__space__", None, "paused_min_free")]
        # Per-occurrence byte budget: stop STARTING trees once spent. A tree in
        # flight always finishes -- stopping mid-tree would strand a half-moved
        # backing chain. Operator-set, because on a thin-provisioned pool no
        # free-space probe can size this safely.
        budget = int(self.config.get("max_bytes_per_occurrence") or 0)
        occurrence = self.migration.last_occurrence or "initial"

        def _budget_spent():
            # Re-read every time a tree is about to start: a tree that committed
            # earlier in THIS tick has already spent its bytes, so a single
            # top-of-tick decision would overshoot by parallelism x tree.
            return not mig.budget_allows_new_tree(
                StorageMigrationItem.occurrence_bytes_moved(
                    self.migration_id, occurrence, mig._BUDGET_SPENDING_RESULTS
                ),
                budget,
            )

        budget_spent = bool(budget) and _budget_spent()
        if budget_spent:
            slots = 0

        results = []
        failed_this_tick = False
        self._space_deferred = False
        for tree_id, tree_items in trees.items():
            self._renew_lease()
            if phases[tree_id] == "not_started":
                if finishing:
                    # Canceling: a tree that has not moved any disk is skipped
                    # cleanly rather than started.
                    self._skip_tree(
                        tree_items,
                        MigrationItemState.SKIPPED.value,
                        "canceled before tree started",
                    )
                    results.append((tree_id, None, "canceled"))
                    continue
                if (
                    space_paused
                    or held
                    or slots <= 0
                    or not self._admit_tree(tree_items, win_open, remaining_s)
                ):
                    results.append((tree_id, None, "deferred"))
                    continue
                slots -= 1  # this tree starts now, consuming a slot
            # Autostart guard: only while trees may start, so a recurring job never
            # re-suppresses between occurrences what it already restored.
            if phases[tree_id] != "done" and not finishing and win_open and not held:
                self.prepare(tree_items)
            failed, deferred = self._step_tree(tree_id, tree_items, finishing, results)
            failed_this_tick = failed_this_tick or failed
            space_paused = space_paused or deferred
            if phases[tree_id] != "done" and self._tree_settled(tree_items):
                self.reactivate(tree_items)
        if self._space_deferred and not finishing:
            self._log(
                "paused_min_free",
                "the storage worker refused a copy below the destination's "
                "free-space floor; pausing, the disk stays pending",
            )
            # CAS on the tick-start status (like _pause_for_space): an admin
            # cancel/pause that raced in loses, so the admin's state stands.
            self._claim_status(
                str(self.migration.status),
                MigrationStatus.PAUSED.value,
                pause_reason="space",
            )
            self._record_job_rate(False)
            self._touch()
            self._publish_progress(force=True)
            return results
        if any(
            action in ("fail", "blocked", "destination_exists")
            for (_t, _i, action) in results
        ):
            failed_this_tick = True
        totals = self.migration.recompute_totals(self._items()) or {}

        recurring = bool(self.config.get("recurring"))
        policy = self.config.get("failure_policy") or "retry_quarantine"
        fresh = self._items()
        # a damaged disk pauses or not by its own knob, whatever failure_policy
        # says about copy failures; the flag is set by _mark_damaged this tick
        touched = {i for (_t, i, _a) in results if i}
        damaged_this_tick = any(
            it.get("damaged") and it["id"] in touched for it in fresh
        )
        on_damaged = self.config.get("on_damaged") or "pause"
        # A disk that ends up damaged pauses unless the knob is "continue":
        # repair_* fell through here only after its one repair failed, so it
        # falls back to pause (the secondary policy).
        pause_now = not finishing and (
            (damaged_this_tick and on_damaged != "continue")
            or (policy == "pause" and failed_this_tick and not damaged_this_tick)
        )
        any_failed = any(
            str(it["state"]) == MigrationItemState.FAILED.value for it in fresh
        )
        # a tree the plan could not place (e.g. a destination with no path for
        # its usage) has no item at all, yet its disks stayed on the source
        any_skipped = any(
            str(it["state"]) == MigrationItemState.SKIPPED.value for it in fresh
        ) or bool(totals.get("excluded_disks_total"))
        # in-flight == a disk mid-saga (not pending, not terminal): keeps a
        # recurring job "running" even once the window closed, so it finishes
        # cleanly rather than dropping to idle mid-chain.
        _settled = {
            MigrationItemState.PENDING.value,
            MigrationItemState.RELEASED.value,
            MigrationItemState.SKIPPED.value,
            MigrationItemState.FAILED.value,
            MigrationItemState.QUARANTINED.value,
        }
        any_in_flight = any(str(it["state"]) not in _settled for it in fresh)
        self._record_job_rate(any_in_flight, totals.get("bytes_done"))

        cur = str(self.migration.status)
        if held:
            # stays paused; only the trees already moving were driven this tick
            pass
        elif pause_now:
            # stop driving and wait for the admin. The driver does not tick paused
            # jobs; a resume (start) continues, and a recurring job re-arms the
            # failed disk next occurrence. Autostart stays suppressed (a
            # mid-migration disk must not autostart) until the job truly
            # completes or is canceled.
            if cur != MigrationStatus.PAUSED.value or space_paused:
                # tag the reason so the adaptive loop never mistakes a failure
                # pause for its own load pause and auto-resumes it.
                self._claim_status(
                    cur, MigrationStatus.PAUSED.value, pause_reason="failure"
                )
        elif self.is_complete():
            # Set the next status only on the TRANSITION (a recurring job stays in
            # ``scheduled`` across many ticks, so guard against re-reactivating /
            # re-writing every tick): finishing -> canceled; recurring -> scheduled
            # (idle, never self-completes); one-shot -> failed /
            # completed_with_skips / completed.
            target = mig.recurring_status_target(
                True,
                any_in_flight,
                win_open,
                finishing,
                any_failed,
                recurring,
                any_skipped=any_skipped,
            )
            if cur != target:
                self.reactivate()  # crash-safe autostart restore, once per settle
                if space_paused:
                    self._claim_status(cur, target, pause_reason=None)
                else:
                    self._claim_status(cur, target)
        elif not space_paused:
            target = mig.recurring_status_target(
                False,
                any_in_flight,
                win_open,
                finishing,
                any_failed,
                recurring,
                any_skipped=any_skipped,
            )
            if target is None:
                # one-shot: flip running<->window_closed by the window; never
                # clobber a paused/finishing/terminal status.
                if cur in (
                    MigrationStatus.RUNNING.value,
                    MigrationStatus.WINDOW_CLOSED.value,
                    MigrationStatus.BUDGET_REACHED.value,
                ):
                    target = (
                        MigrationStatus.WINDOW_CLOSED.value
                        if (has_window and not win_open)
                        else MigrationStatus.RUNNING.value
                    )
            # A spent budget with nothing left in flight is reported for EVERY
            # job kind, recurring included: recurring_status_target never returns
            # None for a recurring job, so gating this on ``target is None`` hid
            # the status from the only kind that has occurrences -- leaving it
            # sitting in ``running`` with nothing moving, which is exactly the
            # wedge-shaped silence the status exists to break.
            if (
                budget_spent
                and not any_in_flight
                and not finishing
                and target
                in (MigrationStatus.RUNNING.value, MigrationStatus.SCHEDULED.value)
            ):
                target = MigrationStatus.BUDGET_REACHED.value
            # recurring: running (in-window/in-flight) or scheduled (idle).
            if target is not None and cur != target:
                if (
                    cur == MigrationStatus.PAUSED.value
                    and target == MigrationStatus.RUNNING.value
                ):
                    # load/space resume only (held never reaches here); _claim_resume
                    self._claim_resume()
                else:
                    self._claim_status(cur, target)
        # Surface the live window for the admin UI (incl. the next-run lookahead
        # for a scheduled/recurring job).
        self.migration.current_window = {
            "has_window": has_window,
            "open": win_open,
            "remaining_seconds": (
                None if remaining_s == float("inf") else int(remaining_s)
            ),
            "next_run_seconds": self._next_run_seconds(),
        }
        # A job-status transition is activity too (e.g. running -> window_closed),
        # not just a disk moving; item-state changes already touched via _set.
        if str(self.migration.status) != cur:
            self._touch()
        fresh_trees = {}
        for it in fresh:
            fresh_trees.setdefault(it["tree_id"], []).append(str(it["state"]))
        active_count = sum(
            1
            for states in fresh_trees.values()
            if mig.tree_phase(states) == "in_flight"
        )
        if (
            not finishing
            and not held
            and not space_paused
            and win_open
            and not self.is_complete()
            and mig.drive_is_stalled(
                active_count,
                self.config.get("parallelism"),
                progressed=self._progressed,
                awaiting=any(a == "wait" for (_t, _i, a) in results),
            )
        ):
            log.warning(
                "migration %s: a drive pass filled every slot (parallelism=%s) but no "
                "disk advanced and none awaits a task, so it is not making progress",
                self.migration_id,
                self.config.get("parallelism"),
            )
        # Signal the change-handler to broadcast the aggregate to admins; a
        # status change this tick forces past the throttle.
        self._publish_progress(force=str(self.migration.status) != cur)
        return results

    def is_complete(self):
        """True when every item is terminal (released/skipped/failed/quarantined)."""
        if self._incremental:
            # per-event driving never reads the ledger; the full pass decides
            return False
        items = self._items()
        return all(
            str(it["state"])
            in (
                MigrationItemState.RELEASED.value,
                MigrationItemState.SKIPPED.value,
                MigrationItemState.FAILED.value,
                MigrationItemState.QUARANTINED.value,
            )
            for it in items
        )

    # -- per-event driving: a result drives its own tree; tick() only on the edges
    def _order_key(self):
        return f"migration:order:{self.migration_id}"

    @staticmethod
    def _redis():
        return shared_client(rq_url(), socket_timeout=5, socket_connect_timeout=5)

    def _occurrence_now(self):
        """The occurrence key while a recurring job's window is open, else None."""
        if not bool(self.config.get("recurring")):
            return None
        window = (self.config or {}).get("window") or {}
        start = mig.parse_hhmm(window.get("start"))
        end = mig.parse_hhmm(window.get("end"))
        now = self._now(window.get("tz") or "UTC")
        now_min = now.hour * 60 + now.minute
        if not mig.window_is_open_days(
            start, end, window.get("days") or [], now.weekday(), now_min
        ):
            return None
        return mig.occurrence_key(now, start, end)

    def needs_full_pass(self):
        """Whether the next drive must read the whole ledger."""
        drive = self.migration.fresh_drive()
        self.config = self.migration.config or {}
        if drive is None:
            return True
        status = str(self.migration.status)
        if status == MigrationStatus.FINISHING_TREE.value and not drive.get(
            "finishing"
        ):
            return True
        _has_window, win_open, _remaining = self._window_state()
        if win_open and not drive.get("window_open"):
            return True
        occurrence = self._occurrence_now()
        if occurrence is not None and occurrence != drive.get("occurrence"):
            return True
        if drive.get("active") or drive.get("drained"):
            return False
        # a cancel admits nothing, so only a full pass can skip the waiting trees
        if status == MigrationStatus.FINISHING_TREE.value:
            return True
        try:
            return not self._redis().llen(self._order_key())
        except RedisError:
            return True

    def save_drive(self):
        """Persist what a full pass leaves: the trees in flight and, in a redis
        list, the not-started trees in the order the plan froze."""
        self._incremental = False
        trees = {}
        for it in self._items():
            trees.setdefault(it["tree_id"], []).append(it)
        order = mig.sort_tree_ids(
            {tid: tis[0].get("tree_order_key") for tid, tis in trees.items()},
            self.config.get("order"),
        )
        active, waiting = [], []
        for tid in order:
            phase = mig.tree_phase([it["state"] for it in trees[tid]])
            # a tree waiting for its desktops to stop already holds a slot
            gated = any(int(it.get("attempts") or 0) for it in trees[tid])
            if phase == "in_flight" or (phase == "not_started" and gated):
                active.append(tid)
            elif phase == "not_started":
                waiting.append(tid)
        pipe = self._redis().pipeline()
        pipe.delete(self._order_key())
        for i in range(0, len(waiting), 1000):
            pipe.rpush(self._order_key(), *waiting[i : i + 1000])
        pipe.execute()
        _has_window, win_open, _remaining = self._window_state()
        self.migration.set_drive(
            {
                "active": active,
                "window_open": win_open,
                "finishing": str(self.migration.status)
                == MigrationStatus.FINISHING_TREE.value,
                "drained": not active and not waiting,
                "occurrence": self._occurrence_now(),
            }
        )
        if int(self.config.get("max_bytes_per_occurrence") or 0):
            occurrence = self.migration.last_occurrence or "initial"
            self.migration.set_budget_spent(
                occurrence,
                int(
                    StorageMigrationItem.occurrence_bytes_moved(
                        self.migration_id, occurrence, mig._BUDGET_SPENDING_RESULTS
                    )
                    or 0
                ),
            )

    def _budget_spent_now(self):
        spent = getattr(self.migration, "budget_spent", None) or {}
        if spent.get("occurrence") != (self.migration.last_occurrence or "initial"):
            return 0
        return int(spent.get("bytes") or 0)

    def _drive_tree(self, tree_id, tree_items, finishing, results):
        """Step one tree until it waits on a task; a settled tree gets its
        desktops' autostart back and leaves the active set."""
        failed = deferred = False
        for _ in range(TREE_MAX_STEPS):
            failed, deferred = self._step_tree(tree_id, tree_items, finishing, results)
            if failed or deferred or results[-1][2] not in mig.PROGRESS_ACTIONS:
                break
        self._touched.extend(tree_items)
        if not tree_items or self._tree_settled(tree_items):
            self.reactivate(tree_items)
            self.migration.drive_active(remove=[tree_id])
        return failed, deferred

    def _admit(self, win_open, remaining_s, results):
        """Start not-started trees, in the frozen order, into the free slots."""
        budget = int(self.config.get("max_bytes_per_occurrence") or 0)
        conn = self._redis()
        while True:
            active = (self.migration.drive or {}).get("active") or []
            if len(active) >= max(1, int(self.config.get("parallelism") or 1)):
                return
            if budget and not mig.budget_allows_new_tree(
                self._budget_spent_now(), budget
            ):
                return
            tree_id = conn.lpop(self._order_key())
            if tree_id is None:
                return
            if isinstance(tree_id, bytes):
                tree_id = tree_id.decode()
            tree_items = StorageMigrationItem.tree_rows(self.migration_id, tree_id)
            if (
                mig.tree_phase([it["state"] for it in tree_items]) != "not_started"
                # one that does not fit the window waits for its next opening
                or not self._admit_tree(tree_items, win_open, remaining_s)
            ):
                continue
            reserve = sum(int(it.get("size_bytes") or 0) for it in tree_items)
            if self._space_floor_state(admitting=True, reserve_bytes=reserve) is True:
                conn.lpush(self._order_key(), tree_id)
                self._pause_for_space()
                results.append(("__space__", None, "paused_min_free"))
                return
            self.migration.drive_active(add=[tree_id])
            self.prepare(tree_items)
            _failed, deferred = self._drive_tree(tree_id, tree_items, False, results)
            if deferred:
                return

    def _park_space_deferred_trees(self, periodic, tree_ids):
        """Move not-started trees (a disk refused for space is back to pending) out of drive.active to the head of the frozen order; in-flight trees stay."""
        active = (self.migration.drive or {}).get("active") or []
        scope = active if periodic else [t for t in (tree_ids or []) if t in active]
        parked = [
            tid
            for tid in scope
            if mig.tree_phase(
                [
                    it["state"]
                    for it in StorageMigrationItem.tree_rows(self.migration_id, tid)
                ]
            )
            == "not_started"
        ]
        if not parked:
            return
        self.migration.drive_active(remove=parked)
        conn = self._redis()
        for tid in reversed(parked):
            conn.lpush(self._order_key(), tid)

    def _next_tree_reserve(self):
        """Bytes the order-list head tree will copy (0 when nothing waits), to reserve on a space resume or admission."""
        try:
            head = self._redis().lrange(self._order_key(), 0, 0)
        except RedisError:
            return 0
        if not head:
            return 0
        tid = head[0]
        if isinstance(tid, bytes):
            tid = tid.decode()
        return sum(
            int(it.get("size_bytes") or 0)
            for it in StorageMigrationItem.tree_rows(self.migration_id, tid)
        )

    def drive_trees(self, tree_ids=None):
        """Drive the trees whose task just finished (every tree in flight when
        ``tree_ids`` is None), then admit trees into the freed slots. Reads the
        job row and those trees, never the whole ledger."""
        self._incremental = True
        self._space_deferred = False
        self._touched = []
        periodic = tree_ids is None
        if periodic and mig.load_policy_is_adaptive(self.config):
            if self._apply_load_policy():
                self._record_job_rate(False)
                self._publish_progress(force=True)
                return []
        finishing = str(self.migration.status) == MigrationStatus.FINISHING_TREE.value
        held = self._held()
        has_window, win_open, remaining_s = self._window_state()
        space_paused = self._paused_for_space()
        # a space-deferred tree (now pending) must leave drive.active, not be re-driven
        if space_paused:
            self._park_space_deferred_trees(periodic, tree_ids)
        if periodic and not finishing and win_open and not held:
            if space_paused:
                # reserve the next tree's bytes so a resume matches the worker guard
                if (
                    self._space_floor_state(reserve_bytes=self._next_tree_reserve())
                    is False
                ):
                    if self._resume_after_space():
                        space_paused = False
                    else:
                        held = self._held()
            elif self._space_floor_breached():
                self._pause_for_space()
                self._publish_progress(force=True)
                return [("__space__", None, "paused_min_free")]

        results = []
        failed_any = False
        active = (self.migration.drive or {}).get("active") or []
        for tree_id in active if periodic else [t for t in tree_ids if t in active]:
            tree_items = StorageMigrationItem.tree_rows(self.migration_id, tree_id)
            failed, deferred = self._drive_tree(tree_id, tree_items, finishing, results)
            failed_any = failed_any or failed
            if deferred:
                space_paused = True
                break
        if not (finishing or held or space_paused) and win_open:
            self._admit(win_open, remaining_s, results)
            # keep an _admit space re-pause so _settle_drive does not resume it
            if any(t == "__space__" for (t, _i, _a) in results):
                space_paused = True
        return self._settle_drive(
            results,
            failed_any,
            finishing,
            held,
            space_paused,
            (has_window, win_open, remaining_s),
            periodic,
        )

    def _settle_drive(
        self, results, failed_any, finishing, held, space_paused, window, periodic
    ):
        """The job status after a per-event drive. Completion is left to the full
        pass that follows once nothing is in flight or waiting."""
        has_window, win_open, remaining_s = window
        cur = str(self.migration.status)
        if self._space_deferred and not finishing:
            self._log(
                "paused_min_free",
                "the storage worker refused a copy below the destination's "
                "free-space floor; pausing, the disk stays pending",
            )
            self._claim_status(cur, MigrationStatus.PAUSED.value, pause_reason="space")
            self._publish_progress(force=True)
            return results
        touched = {i for (_t, i, _a) in results if i}
        damaged = any(it.get("damaged") and it["id"] in touched for it in self._touched)
        failed = failed_any or any(
            action in ("fail", "blocked", "destination_exists")
            for (_t, _i, action) in results
        )
        policy = self.config.get("failure_policy") or "retry_quarantine"
        on_damaged = self.config.get("on_damaged") or "pause"
        pause_now = not finishing and (
            (damaged and on_damaged != "continue")
            or (policy == "pause" and failed and not damaged)
        )
        drive = dict(self.migration.drive or {})
        in_flight = bool(drive.get("active"))
        if held:
            pass
        elif pause_now:
            if cur != MigrationStatus.PAUSED.value or space_paused:
                self._claim_status(
                    cur, MigrationStatus.PAUSED.value, pause_reason="failure"
                )
        elif not space_paused:
            target = mig.recurring_status_target(
                False,
                in_flight,
                win_open,
                finishing,
                False,
                bool(self.config.get("recurring")),
            )
            if target is None and cur in (
                MigrationStatus.RUNNING.value,
                MigrationStatus.WINDOW_CLOSED.value,
                MigrationStatus.BUDGET_REACHED.value,
            ):
                target = (
                    MigrationStatus.WINDOW_CLOSED.value
                    if (has_window and not win_open)
                    else MigrationStatus.RUNNING.value
                )
            budget = int(self.config.get("max_bytes_per_occurrence") or 0)
            if (
                budget
                and not in_flight
                and not finishing
                and not mig.budget_allows_new_tree(self._budget_spent_now(), budget)
                and target
                in (MigrationStatus.RUNNING.value, MigrationStatus.SCHEDULED.value)
            ):
                target = MigrationStatus.BUDGET_REACHED.value
            if target is not None and cur != target:
                if (
                    cur == MigrationStatus.PAUSED.value
                    and target == MigrationStatus.RUNNING.value
                ):
                    self._claim_resume()
                else:
                    self._claim_status(cur, target)
        if bool(drive.get("window_open")) != win_open:
            drive["window_open"] = win_open
            self.migration.set_drive(drive)
        if periodic:
            # the admin's window and rate readings refresh once a minute, not per result
            self._record_job_rate(in_flight)
            self.migration.current_window = {
                "has_window": has_window,
                "open": win_open,
                "remaining_seconds": (
                    None if remaining_s == float("inf") else int(remaining_s)
                ),
                "next_run_seconds": self._next_run_seconds(),
            }
        changed = str(self.migration.status) != cur
        if changed:
            self._touch()
        self._publish_progress(force=changed)
        return results


# --------------------------------------------------------------------------- #
# advance() — the ONE serialized entry point that runs the reconciler
# --------------------------------------------------------------------------- #
#: statuses a migration can be driven from (mirrors the scheduler enumeration in
#: scheduler.lib.actions.storage_migration_tick).
_DRIVABLE_STATUSES = {
    MigrationStatus.RUNNING.value,
    MigrationStatus.WINDOW_CLOSED.value,
    MigrationStatus.FINISHING_TREE.value,
    MigrationStatus.SCHEDULED.value,
    #: budget-parked jobs MUST stay drivable: a recurring one resumes when its
    #: next occurrence resets the spend, and a one-shot resumes the moment an
    #: admin raises the budget. Leaving it out made the status a dead end that
    #: only a manual Start could leave.
    MigrationStatus.BUDGET_REACHED.value,
}
#: Per-migration advance lease TTL. MUST exceed the worst-case SINGLE tick(): a
#: tick can block on the rethink pool-acquire timeout (~30s) plus redis
#: round-trips, and gevent cannot preempt between the top-of-loop reacquire()
#: calls — so the safety bound is per-tick, not per-drain. 90s leaves generous
#: headroom over the 30s pool timeout. (Calibrate against measured p99 before the
#: multi-driver Stage 2 turns the lease into a load-bearing efficiency guard.)
ADVANCE_LOCK_TTL = 90
#: Seconds between real redis renewals of the mid-pass heartbeat.
LEASE_RENEW_INTERVAL = 10
#: Bounded backstop against a runaway drain (mirrors the historical 500-cap in
#: scheduler.lib.actions); a normal drain breaks out after 1-2 iterations once
#: every tree is waiting on an in-flight RQ task.
ADVANCE_MAX_ITERATIONS = 500


def _has_in_flight(migration_id, drive=None):
    if drive is not None:
        return bool(drive.get("active"))
    counts = StorageMigrationItem.state_counts(migration_id) or {}
    settled = {
        MigrationItemState.PENDING.value,
        MigrationItemState.RELEASED.value,
        MigrationItemState.SKIPPED.value,
        MigrationItemState.FAILED.value,
        MigrationItemState.QUARANTINED.value,
    }
    return any(n for state, n in counts.items() if str(state) not in settled)


def advance(migration_id, *, check_abandon=True, tree_ids=None):
    """Drive ONE migration forward through a single, serialized drain.

    The ONLY entry point that runs the reconciler: the scheduler backstop calls
    it (and, in a later edge-triggered stage, an orchestrator will too); nothing
    calls ``MigrationRunner.tick()`` directly. Returns a short status string
    (``"gone"`` / ``"not_drivable"`` / ``"busy"`` / ``"done"`` / ``"aborted"``),
    where ``"aborted"`` (distinct from a clean ``"done"``) means the drain gave up
    its lease mid-flight so an edge caller knows to re-wake.

    Single-writer-per-MIGRATION is enforced here by the per-migration redis lease
    (this is the load-bearing guarantee, in code — not the deployment accident of
    one scheduler process). The atomic ``StorageMigrationItem.claim`` in every
    enqueue action is a second, per-disk defense-in-depth layer that makes the
    *_task_id transitions themselves atomic; note it does NOT by itself close the
    fence-observable-as-gone window against a genuinely concurrent second driver
    (that is a Stage-2 requirement — make a fresh "claim:" fence non-resumable
    within a bounded window), so today the lease is what keeps drains disjoint.
    A watchdog ``reacquire()`` at the TOP of each iteration keeps a long drain's
    lease alive; if it can no longer be renewed the drain aborts and the periodic
    backstop resumes from the ledger.

    Gevent discipline (this runs inside the GeventScheduler greenlet, verified
    safe by the gevent-safety audit): a NON-BLOCKING acquire (never stall the
    drain on contention — skip and let the next pass retry); acquire / reacquire /
    release all stay in THIS greenlet (the redis-py Lock token is greenlet-local);
    ``ADVANCE_LOCK_TTL`` >> worst-case tick; and the release lives in a ``finally``
    that runs even on ``GreenletExit`` (a ``BaseException`` raised on scheduler
    shutdown, which a bare ``except Exception`` would miss and leak the lease),
    owner-guarded so a TTL-expired-then-re-taken lock is never stolen-released.

    ``check_abandon`` gates the dead-worker resume detection: the periodic
    backstop passes True; an edge-triggered caller passes False so a still-STARTED
    job is not sampled as GONE on every sibling's completion event.

    ``tree_ids`` names the trees whose task just finished; None drives every tree
    in flight. A caller that finds the lease taken leaves its trees in a wake set
    that the holder drains before letting go, so no result is lost to ``busy``.
    """
    if not StorageMigration.exists(migration_id):
        return "gone"
    m = StorageMigration(migration_id)
    status = str(m.status)
    # A load- or space-paused job stays drivable so the tick can re-sample and
    # resume it; a manual/failure pause only while its trees in flight finish.
    if status not in _DRIVABLE_STATUSES and not (
        status == MigrationStatus.PAUSED.value
        and (
            m.pause_reason in ("load", "space")
            or _has_in_flight(migration_id, getattr(m, "drive", None))
        )
    ):
        return "not_drivable"
    # the socket timeout makes a stalled redis raise instead of hanging past the lease TTL
    conn = shared_client(rq_url(), socket_timeout=5, socket_connect_timeout=5)
    wake_key = _wake_key(migration_id)
    conn.sadd(wake_key, *(tree_ids or [_ALL_TREES]))
    jf = partial(job_status, check_abandon=check_abandon)
    outcome = "busy"
    for _ in range(ADVANCE_MAX_ITERATIONS):
        lock = conn.lock(
            f"lock:migration:advance:{migration_id}",
            timeout=ADVANCE_LOCK_TTL,
            blocking_timeout=0,  # never spin on contention — the holder drains our wake
            thread_local=True,  # token is greenlet-local; acquire+release same greenlet
        )
        if not lock.acquire():
            return outcome
        try:
            outcome = _drain(lock, conn, wake_key, migration_id, jf)
        finally:
            # Runs on GreenletExit too. Owner-guarded release: release() raises
            # LockNotOwnedError if our lease lapsed and was re-taken; a stalled
            # redis raises TimeoutError. Swallow BOTH (RedisError) -- the lease
            # expires via its TTL regardless.
            try:
                lock.release()
            except RedisError:
                pass
        # a wake that landed between the last drain and the release
        if outcome == "aborted" or not conn.exists(wake_key):
            break
    return outcome


#: the wake-set member that means "every tree in flight"
_ALL_TREES = "*"
#: migrations with a recorded wake, waiting for the driver
DRIVE_REQUESTS_KEY = "migration:drive_requests"


def _wake_key(migration_id):
    return f"migration:wake:{migration_id}"


def request_drive(migration_id, tree_ids=None):
    """Record a wake for the migration driver without running the reconciler."""
    conn = shared_client(rq_url(), socket_timeout=5, socket_connect_timeout=5)
    pipe = conn.pipeline()
    pipe.sadd(_wake_key(migration_id), *(tree_ids or [_ALL_TREES]))
    pipe.rpush(DRIVE_REQUESTS_KEY, migration_id)
    pipe.execute()


def _take_drive_requests(conn, block_s):
    """Block for the next request, then take every queued one, deduplicated."""
    popped = conn.blpop(DRIVE_REQUESTS_KEY, timeout=block_s)
    if not popped:
        return []
    pipe = conn.pipeline()
    pipe.lrange(DRIVE_REQUESTS_KEY, 0, -1)
    pipe.delete(DRIVE_REQUESTS_KEY)
    rest, _deleted = pipe.execute()
    ids = [popped[1], *(rest or ())]
    return list(dict.fromkeys(i.decode() if isinstance(i, bytes) else i for i in ids))


def serve_drive_requests(block_s=5, stop=None):
    """Drive each migration a task result woke, until ``stop()`` is true.

    Runs in the scheduler so a full pass never holds the result-stream consumer;
    a request lost to a crash is picked up by the periodic backstop."""
    conn = shared_client(rq_url(), socket_timeout=block_s + 5, socket_connect_timeout=5)
    while not (stop and stop()):
        try:
            migration_ids = _take_drive_requests(conn, block_s)
        except RedisError:
            log.exception("migration: could not read the drive requests")
            sleep(1)
            continue
        for migration_id in migration_ids:
            try:
                advance(migration_id, check_abandon=False)
            except Exception:
                log.exception("migration: driving %s failed", migration_id)


def _take_wakes(conn, wake_key):
    pipe = conn.pipeline()
    pipe.smembers(wake_key)
    pipe.delete(wake_key)
    members, _deleted = pipe.execute()
    return {m.decode() if isinstance(m, bytes) else m for m in members or ()}


def _drain(lock, conn, wake_key, migration_id, job_status_fn):
    """Run full passes or per-tree drives until nothing is left to do."""
    runner = MigrationRunner(migration_id, job_status_fn=job_status_fn)
    # the runner renews it inside a long pass too, not only between passes
    runner._lease = lock
    runner._last_renew = time()
    planned = False
    for _ in range(ADVANCE_MAX_ITERATIONS):
        # Watchdog at the TOP of the loop: renew the lease BEFORE doing work, so
        # the exclusion guarantee is per-step. If we can no longer renew -- lease
        # lost/re-taken (LockError) OR a stalled redis (Timeout/ConnectionError,
        # both RedisError) -- abort at once; the backstop resumes from the ledger.
        try:
            lock.reacquire()
        except RedisError as exc:
            log.warning(
                "migration: advance could not renew its lease mid-drain for "
                "%s (%s); aborting (backstop will resume)",
                migration_id,
                type(exc).__name__,
            )
            return "aborted"
        try:
            # a full pass repeats only after a per-tree drive, never back to back
            if not planned and runner.needs_full_pass():
                _take_wakes(conn, wake_key)
                results = runner.tick()
                if not runner.is_complete() and mig.tick_made_progress(results):
                    continue
                runner.save_drive()
                planned = True
            wakes = _take_wakes(conn, wake_key)
            if not wakes:
                break
            runner.drive_trees(None if _ALL_TREES in wakes else sorted(wakes))
            planned = False
        except LeaseLost:
            log.warning(
                "migration: advance lost its lease mid-pass for %s; aborting "
                "(backstop will resume)",
                migration_id,
            )
            return "aborted"
    return "done"
