# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for StorageService — partial coverage of the simpler dispatch
methods. Heavy DB-walking methods are exercised by routes/tests/.
"""

from unittest.mock import MagicMock, create_autospec, patch

import pytest
from api.services.error import Error
from api.services.storage import StorageService, check_task_priority
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.task import Task
from rq.exceptions import NoSuchJobError
from tests.services.fake_redis import FakeRedis

JWT_PAYLOAD_ADMIN = {
    "user_id": "u-admin",
    "category_id": "default",
    "group_id": "default-default",
    "role_id": "admin",
}

JWT_PAYLOAD_MANAGER = {
    "user_id": "u-mgr",
    "category_id": "cat-mgr",
    "group_id": "g-mgr",
    "role_id": "manager",
}


class TestCheckTaskPriority:
    """The governor's tier resolution is role-blind (normalize_tier never
    demotes by role). The producer must therefore NOT force a non-admin's
    task to ``low`` (which normalize_tier maps to the maintenance lane) —
    a non-admin's resize/create would be shoved behind template copies and
    PSI-deferred. Non-admins get ``default`` (the action's natural tier);
    only admins may pin a priority.
    """

    def test_non_admin_gets_action_default_not_demoted_to_low(self):
        assert check_task_priority(JWT_PAYLOAD_MANAGER, "high") == "default"
        assert check_task_priority(JWT_PAYLOAD_MANAGER, "low") == "default"
        assert check_task_priority(JWT_PAYLOAD_MANAGER, "default") == "default"

    def test_admin_may_pin_priority(self):
        assert check_task_priority(JWT_PAYLOAD_ADMIN, "high") == "high"
        assert check_task_priority(JWT_PAYLOAD_ADMIN, "low") == "low"
        assert check_task_priority(JWT_PAYLOAD_ADMIN, "default") == "default"

    def test_admin_unknown_priority_rejected(self):
        try:
            check_task_priority(JWT_PAYLOAD_ADMIN, "urgent")
            raised = None
        except Exception as exc:
            raised = exc
        assert getattr(raised, "status_code", None) == 400


class TestSetMaintenance:
    """The service forwards the ACTION, and nothing else.

    ``Storage.set_maintenance(self, action=..., exclude_domains=None)`` takes the
    action first. Passing the storage id as well binds it to ``action`` and the
    action to ``exclude_domains``: every attached domain is then stamped
    ``current_action = <storage uuid>`` and the exclusion set becomes a set of
    the action string's characters, so it excludes nothing.

    The double is bound to the real signature on purpose. A ``MagicMock``
    accepts any call, so it cannot tell a right call from a wrong one — which is
    why the previous version of this test asserted the wrong order and stayed
    green.
    """

    @staticmethod
    def _storage():
        storage = MagicMock(id="s1")
        # Spec the BOUND method, not the plain function. `Storage.set_maintenance`
        # is unbound, so a stub built from it still expects `self`: it takes
        # `set_maintenance("lock")` and files "lock" under `self`, leaving
        # `action` at its default. `assert_called_once_with("lock")` then passes
        # while `assert_called_once_with(action="lock")` fails — the assertion
        # says "exactly one positional equal to 'lock'", not "the action is
        # 'lock'" — and the day somebody writes the keyword form the stub raises
        # TypeError and turns this red on correct code. Bound, the spec is
        # `(action='system maintenance')` and both forms mean what they say.
        bound = Storage.set_maintenance.__get__(object.__new__(Storage), Storage)
        storage.set_maintenance = create_autospec(bound)
        return storage

    @patch("api.services.storage.get_storage")
    def test_forwards_the_action_and_returns_id(self, mock_get):
        storage = self._storage()
        mock_get.return_value = storage

        result = StorageService.set_maintenance(JWT_PAYLOAD_ADMIN, "s1", "lock")

        storage.set_maintenance.assert_called_once_with("lock")
        assert result == "s1"

    @patch("api.services.storage.get_storage")
    def test_never_passes_the_storage_id(self, mock_get):
        """The regression, stated as the thing that must not happen."""
        storage = self._storage()
        mock_get.return_value = storage

        StorageService.set_maintenance(JWT_PAYLOAD_ADMIN, "s1", "lock")

        (args, kwargs) = storage.set_maintenance.call_args
        assert "s1" not in args and "s1" not in kwargs.values()


class TestSetReady:
    @patch("api.services.storage.get_storage")
    def test_calls_set_ready(self, mock_get):
        storage = MagicMock(id="s1")
        mock_get.return_value = storage
        result = StorageService.set_ready(JWT_PAYLOAD_ADMIN, "s1")
        storage.set_ready.assert_called_once_with()
        assert result == "s1"


class TestBatchCheckBackingChain:
    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.get_storage")
    def test_iterates_each_id(self, mock_get, _cti):
        storage = MagicMock(status="ready", pending_actions=None)
        mock_get.return_value = storage
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1", "s2", "s3"])
        assert mock_get.call_count == 3
        assert storage.check_backing_chain.call_count == 3
        # user_id forwarded for each call
        for call in storage.check_backing_chain.call_args_list:
            assert call.kwargs["user_id"] == "u-admin"


class TestBatchesSkipRecycledDisks:
    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.get_storage")
    def test_a_recycled_disk_is_skipped(self, mock_get, _cti):
        binned = MagicMock(status="recycled")
        live = MagicMock(status="ready", pending_actions=None)
        mock_get.side_effect = [binned, live, binned, live]
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1", "s2"])
        StorageService.batch_find(JWT_PAYLOAD_ADMIN, ["s1", "s2"])
        binned.check_backing_chain.assert_not_called()
        binned.find.assert_not_called()
        live.check_backing_chain.assert_called_once()
        live.find.assert_called_once()


class TestBatchSkipsMaintenanceAndPending:
    """Reconcile re-measures through this path, and it must never touch a disk
    in maintenance or with an operation in flight (a re-measure would race it)."""

    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.get_storage")
    def test_a_maintenance_disk_is_skipped(self, mock_get, _cti):
        disk = MagicMock(status="maintenance", pending_actions=None)
        mock_get.return_value = disk
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1"])
        disk.check_backing_chain.assert_not_called()

    @patch("api.services.storage.tasks_from_ids")
    @patch("api.services.storage.current_task_id", return_value="t-live")
    @patch("api.services.storage.get_storage")
    def test_a_disk_with_a_pending_task_is_skipped(self, mock_get, _cti, mock_tasks):
        mock_tasks.return_value = [MagicMock(pending=True)]
        disk = MagicMock(status="ready", pending_actions=None)
        mock_get.return_value = disk
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1"])
        disk.check_backing_chain.assert_not_called()

    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.get_storage")
    def test_a_disk_with_pending_actions_is_skipped(self, mock_get, _cti):
        disk = MagicMock(status="ready", pending_actions={"resize": {}})
        mock_get.return_value = disk
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1"])
        disk.check_backing_chain.assert_not_called()

    @patch("api.services.storage.tasks_from_ids", return_value=[])
    @patch("api.services.storage.current_task_id", return_value="t-finished")
    @patch("api.services.storage.get_storage")
    def test_a_finished_cached_task_does_not_block(self, mock_get, _cti, _tasks):
        # a finished job's hash lingers; it is not pending, so the disk is corrected
        disk = MagicMock(status="ready", pending_actions=None)
        mock_get.return_value = disk
        StorageService.batch_check_backing_chain(JWT_PAYLOAD_ADMIN, ["s1"])
        disk.check_backing_chain.assert_called_once()


class TestBackingChainBatchReportsEveryDisk:
    @patch("api.services.storage.tasks_from_ids")
    @patch("api.services.storage.current_task_id")
    @patch("api.services.storage.get_storage")
    def test_each_skip_is_a_refusal_with_its_reason(
        self, mock_get, mock_cti, mock_tasks
    ):
        disks = {
            "bin": MagicMock(id="bin", status="recycled"),
            "maint": MagicMock(id="maint", status="maintenance"),
            "busy": MagicMock(id="busy", status="ready", pending_actions=None),
            "marked": MagicMock(id="marked", status="ready", pending_actions={"x": {}}),
            "ok": MagicMock(id="ok", status="ready", pending_actions=None),
        }
        disks["ok"].check_backing_chain.return_value = "t-ok"
        mock_get.side_effect = lambda payload, sid: disks[sid]
        mock_cti.side_effect = lambda redis, sid: "t-live" if sid == "busy" else None
        mock_tasks.return_value = [MagicMock(pending=True)]
        result = StorageService.batch_check_backing_chain(
            JWT_PAYLOAD_ADMIN, list(disks)
        )
        codes = {r["storage_id"]: r.get("description_code") for r in result["results"]}
        assert codes == {
            "bin": "storage_recycled",
            "maint": "storage_not_ready",
            "busy": "storage_pending_task",
            "marked": "storage_pending_action",
            "ok": None,
        }
        assert result["queued"] == 1

    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.StorageProcessed.get_disks_ids_by_status")
    @patch("api.services.storage.get_storage")
    def test_by_status_a_failing_disk_does_not_stop_the_rest(
        self, mock_get, mock_ids, _cti, inline_batches
    ):
        mock_ids.return_value = ["boom", "ok"]
        ok = MagicMock(status="ready", pending_actions=None)
        ok.check_backing_chain.return_value = "t-ok"

        def storage_for(payload, sid):
            if sid == "boom":
                raise RuntimeError("db")
            return ok

        mock_get.side_effect = storage_for
        result = StorageService.batch_check_backing_chain_by_status(
            JWT_PAYLOAD_ADMIN, "ready"
        )
        assert result == {"status": "ready", "accepted": 2}
        assert inline_batches.call_args.args[2] == (
            "Queued on 1 of 2 disk(s).\n1 refused: internal_server (boom)"
        )
        ok.check_backing_chain.assert_called_once()


class TestGetStorageDetail:
    @patch("api.services.storage.get_storage")
    @patch("api.services.storage.StorageProcessed.get_storage_row")
    def test_returns_raw_rethinkdb_row(self, mock_get_row, mock_get_storage):
        """``get_storage_detail`` queries the storage row directly from
        rethinkdb (bypasses ``dict(storage)``, which crashes on the
        ``RethinkCustomBase`` proxy because ``storage.keys`` resolves
        to ``None`` via ``__getattr__``). Migration moved the rdb query
        to ``StorageProcessed.get_storage_row``; the test now pins the
        new boundary.
        """
        mock_get_storage.return_value = MagicMock()
        row = {"id": "s1", "status": "ready"}
        mock_get_row.return_value = row

        result = StorageService.get_storage_detail(JWT_PAYLOAD_ADMIN, "s1")
        assert result == row
        # Access-control side-effect must run.
        mock_get_storage.assert_called_once_with(JWT_PAYLOAD_ADMIN, "s1")
        mock_get_row.assert_called_once_with("s1")

    @patch("api.services.storage.get_storage")
    @patch("api.services.storage.StorageProcessed.get_storage_row", return_value=None)
    def test_returns_empty_dict_when_row_missing(self, mock_get_row, mock_get_storage):
        """When the row is gone (race / soft-delete), the helper folds
        ``None`` to ``{}`` instead of returning ``None``."""
        mock_get_storage.return_value = MagicMock()
        result = StorageService.get_storage_detail(JWT_PAYLOAD_ADMIN, "s1")
        assert result == {}


class TestGetAllStoragesWithUuid:
    @patch(
        "api.services.storage.StorageProcessed.get_storages_with_uuid",
        return_value=[],
    )
    def test_admin_sees_all_categories(self, mock_get):
        StorageService.get_all_storages_with_uuid(JWT_PAYLOAD_ADMIN)
        kwargs = mock_get.call_args.kwargs
        assert kwargs["category_id"] is None  # admin → no scoping

    @patch(
        "api.services.storage.StorageProcessed.get_storages_with_uuid",
        return_value=[],
    )
    def test_manager_scoped_to_own_category(self, mock_get):
        StorageService.get_all_storages_with_uuid(JWT_PAYLOAD_MANAGER)
        kwargs = mock_get.call_args.kwargs
        assert kwargs["category_id"] == "cat-mgr"

    @patch(
        "api.services.storage.StorageProcessed.get_storages_with_uuid",
        return_value=[],
    )
    def test_status_filter_forwarded(self, mock_get):
        StorageService.get_all_storages_with_uuid(JWT_PAYLOAD_ADMIN, status="ready")
        assert mock_get.call_args.kwargs["status"] == "ready"


class TestHasDerivatives:
    """The endpoint is named *derivatives* but returned
    ``len(storage.children)`` — the first level only. Callers read the name
    as "the chain this disk belongs to" and gated on ``> 1`` to discount
    the disk itself, so a disk with exactly one dependent sailed through
    every client-side check and only failed later, server-side, with
    ``storage_has_children``.
    """

    @staticmethod
    def _storage(dependents):
        storage = MagicMock()
        storage.dependents.return_value = dependents
        return storage

    @patch("api.services.storage.get_storage")
    def test_counts_the_whole_subtree_not_just_the_first_level(self, mock_get):
        mock_get.return_value = self._storage(
            [MagicMock(id="child"), MagicMock(id="grandchild")]
        )

        assert StorageService.has_derivatives(JWT_PAYLOAD_ADMIN, "s1") == 2

    @patch("api.services.storage.get_storage")
    def test_one_dependent_is_reported_as_one_not_zero(self, mock_get):
        """The case the ``> 1`` gates let through: a template with a single
        derived desktop. As a gate the count is equivalent to the server's
        ``len(children) > 0`` precondition — a disk has a descendant if and
        only if it has a direct child."""
        mock_get.return_value = self._storage([MagicMock(id="only-child")])

        assert StorageService.has_derivatives(JWT_PAYLOAD_ADMIN, "s1") == 1

    @patch("api.services.storage.get_storage")
    def test_leaf_reports_zero(self, mock_get):
        mock_get.return_value = self._storage([])

        assert StorageService.has_derivatives(JWT_PAYLOAD_ADMIN, "s1") == 0


class TestStaleTaskPointer:
    """A storage row can outlive the RQ job it points at (result TTL expiry, a
    redis restart mid-chain, a job deleted while something was still writing
    its status). Building ``Task(storage.task)`` then raises ``NoSuchJobError``
    out of the service and the route turns it into a 500 — on two endpoints
    that both have a good answer available: "no task" and "nothing to abort".

    Both cases below leave the job hash *present but unloadable*, which is the
    documented shape a bare ``Task.exists`` key check waves through — so these
    pin the fetch-tolerant behaviour, not an existence check.

    Which task is current comes from the per-owner index, not from a ``task``
    field on the row, so these stub ``current_task_id`` — the seam between "who
    is the task" (owned and tested by the index) and "what the service does
    with it", which is what this class is about. Stating it as a row attribute
    stubs nothing the service reads: the answer is then always "no task", and
    the two no-op cases below pass without the tolerant path ever running.
    """

    @staticmethod
    def _current_task(task_id):
        """The index names ``task_id`` as this row's current task."""
        return patch("api.services.storage.current_task_id", return_value=task_id)

    @staticmethod
    def _unloadable_job():
        """Job hash present (``exists`` says yes) but ``fetch`` cannot load it."""
        return (
            patch("isardvdi_common.models.task.Job.exists", return_value=True),
            patch(
                "isardvdi_common.models.task.Job.fetch",
                side_effect=NoSuchJobError("No such job: t-gone"),
            ),
        )

    @patch("api.services.storage.get_storage")
    def test_get_task_answers_no_task_instead_of_raising(self, mock_get_storage):
        mock_get_storage.return_value = MagicMock()
        exists, fetch = self._unloadable_job()
        with self._current_task("t-gone"), exists, fetch:
            assert StorageService.get_task(JWT_PAYLOAD_ADMIN, "s1") is None

    @patch("api.services.storage.get_storage")
    def test_get_task_still_serialises_a_live_task(self, mock_get_storage):
        """The tolerant path must not swallow the normal answer."""
        mock_get_storage.return_value = MagicMock()
        job = MagicMock(meta={}, origin="storage.default.default.default")
        with self._current_task("t-live"), patch(
            "isardvdi_common.models.task.Job.exists", return_value=True
        ), patch(
            "isardvdi_common.models.task.Job.fetch", return_value=job
        ), patch.object(
            Task, "to_dict", return_value={"id": "t-live"}
        ):
            assert StorageService.get_task(JWT_PAYLOAD_ADMIN, "s1") == {"id": "t-live"}

    @patch("api.services.storage.get_storage")
    def test_abort_operations_is_a_no_op_instead_of_raising(self, mock_get_storage):
        """Same idempotent no-op the method already gives a storage with no
        task: there is no live job to abort and no initiator to own it."""
        storage = MagicMock()
        mock_get_storage.return_value = storage
        exists, fetch = self._unloadable_job()
        with self._current_task("t-gone"), exists, fetch:
            assert StorageService.abort_operations(JWT_PAYLOAD_MANAGER, "s1") == ""
        storage.abort_operations.assert_not_called()

    @patch("api.services.storage.get_storage")
    def test_abort_operations_still_checks_the_owner_of_a_live_task(
        self, mock_get_storage
    ):
        """The tolerant path must not weaken the ownership gate."""
        mock_get_storage.return_value = MagicMock()
        job = MagicMock(meta={"user_id": "someone-else"}, origin="storage.p.d.default")
        with self._current_task("t-live"), patch(
            "isardvdi_common.models.task.Job.exists", return_value=True
        ), patch("isardvdi_common.models.task.Job.fetch", return_value=job):
            with pytest.raises(Error) as excinfo:
                StorageService.abort_operations(JWT_PAYLOAD_MANAGER, "s1")
        assert excinfo.value.status_code == 403


class TestConvertSetsMaintenanceOnce:
    """``convert`` may only put the disk into maintenance once.

    ``Storage.convert`` opens with ``self.set_maintenance("convert")`` -- every
    action owns that transition in the model. The service was doing it too, and
    ``set_maintenance`` refuses any action outside {create, delete, download}
    unless the storage is ``ready``. So the first call flipped the disk to
    maintenance and the second call raised ``precondition_required``: convert
    could never succeed, and it left the disk stuck in maintenance, unusable.

    Reproduced against a live install: every convert answered
    ``428 ... must be Ready ... It's actual status is maintenance``.
    """

    def test_the_service_leaves_the_transition_to_the_model(self):
        origin = MagicMock(name="origin_storage")
        origin.user_id = "u-1"
        origin.directory_path = "/isard/groups"
        origin.id = "s-1"
        origin.convert.return_value = "task-1"

        with patch("api.services.storage.get_storage", return_value=origin), patch(
            "api.services.storage.Storage"
        ) as storage_cls:
            storage_cls.init_document.return_value = MagicMock(id="s-2")
            StorageService.convert(
                JWT_PAYLOAD_ADMIN,
                storage_id="s-1",
                new_storage_type="qcow2",
                new_storage_status="ready",
                compress=False,
                priority="default",
            )

        assert origin.set_maintenance.call_count == 0, (
            "the service set maintenance itself; Storage.convert sets it too, and "
            "the second call raises precondition_required because the disk is no "
            "longer ready -- convert can never succeed and the disk is left stuck"
        )
        origin.convert.assert_called_once()


class TestConvertKeepsTheDiskKind:
    """The converted row is a new row; without ``perms`` it reads as a template
    to whoever classifies by that marker, whatever the disk was."""

    @pytest.mark.parametrize("perms", [["r", "w"], ["r"]])
    def test_the_new_row_inherits_the_origins_perms(self, perms):
        origin = MagicMock(name="origin_storage")
        origin.user_id = "u-1"
        origin.directory_path = "/isard/groups"
        origin.id = "s-1"
        origin.perms = perms
        origin.convert.return_value = "task-1"

        with patch("api.services.storage.get_storage", return_value=origin), patch(
            "api.services.storage.Storage"
        ) as storage_cls:
            storage_cls.init_document.return_value = MagicMock(id="s-2")
            StorageService.convert(
                JWT_PAYLOAD_ADMIN,
                storage_id="s-1",
                new_storage_type="qcow2",
                new_storage_status="ready",
                compress=False,
                priority="default",
            )

        assert storage_cls.init_document.call_args.kwargs["perms"] == perms


class TestARefusedConvertLeavesNoRow:
    """The destination row exists before the model decides; a refusal removes it."""

    @pytest.mark.parametrize(
        "refusal",
        [
            Error("precondition_required", "not ready", description_code="x"),
            RuntimeError("lane refused"),
        ],
    )
    def test_the_destination_row_is_removed_while_still_creating(self, refusal):
        origin = MagicMock(name="origin_storage")
        origin.user_id = "u-1"
        origin.directory_path = "/isard/groups"
        origin.convert.side_effect = refusal

        with patch("api.services.storage.get_storage", return_value=origin), patch(
            "api.services.storage.Storage"
        ) as storage_cls:
            storage_cls.init_document.return_value = MagicMock(id="s-2")
            with pytest.raises(Exception):
                StorageService.convert(
                    JWT_PAYLOAD_ADMIN,
                    storage_id="s-1",
                    new_storage_type="qcow2",
                    new_storage_status="ready",
                    compress=False,
                    priority="default",
                )

        storage_cls.delete_document_if.assert_called_once_with(
            "s-2", field="status", values=("creating",)
        )


class TestDigHoles:
    @patch("api.services.storage.get_storage")
    def test_forwards_the_priority_and_returns_the_task(self, mock_get):
        storage = MagicMock()
        storage.dig_holes.return_value = "task-1"
        mock_get.return_value = storage
        assert StorageService.dig_holes(JWT_PAYLOAD_ADMIN, "s1", "low") == "task-1"
        assert storage.dig_holes.call_args.kwargs["priority"] == "low"
        assert storage.dig_holes.call_args.kwargs["verify"] is False

    @patch("api.services.storage.get_storage")
    def test_forwards_verify_when_asked(self, mock_get):
        storage = MagicMock()
        mock_get.return_value = storage
        StorageService.dig_holes(JWT_PAYLOAD_ADMIN, "s1", "low", verify=True)
        assert storage.dig_holes.call_args.kwargs["verify"] is True

    @patch("api.services.storage.get_storage")
    def test_the_button_leaves_a_base_to_the_copy_the_model_prepares(self, mock_get):
        storage = MagicMock()
        mock_get.return_value = storage
        StorageService.dig_holes(JWT_PAYLOAD_ADMIN, "s1", "low")
        assert "require_descendants_stopped" not in storage.dig_holes.call_args.kwargs

    def test_rejects_an_unknown_priority(self):
        with pytest.raises(Error):
            StorageService.dig_holes(JWT_PAYLOAD_ADMIN, "s1", "urgent")

    @patch("api.services.storage.get_storage")
    def test_a_batch_says_per_id_what_it_queued_or_why_not(self, mock_get):
        def storage_for(payload, storage_id):
            storage = MagicMock()
            storage.dig_holes.return_value = f"task-{storage_id}"
            if storage_id == "parent":
                storage.dig_holes.side_effect = Error(
                    "precondition_required",
                    "Storage parent has children",
                    description_code="storage_has_children",
                )
            if storage_id == "broken":
                storage.dig_holes.side_effect = RuntimeError("boom")
            return storage

        mock_get.side_effect = storage_for
        result = StorageService.batch_dig_holes(
            JWT_PAYLOAD_ADMIN, ["leaf", "parent", "broken", "leaf"]
        )
        assert result["queued"] == 1
        by_id = {r["storage_id"]: r for r in result["results"]}
        assert list(by_id) == ["leaf", "parent", "broken"]
        assert by_id["leaf"] == {"storage_id": "leaf", "task_id": "task-leaf"}
        assert by_id["parent"]["description_code"] == "storage_has_children"
        assert by_id["parent"]["message"] == "Storage parent has children"
        assert by_id["broken"]["description_code"] == "internal_server"

    @patch("api.services.storage.get_storage")
    def test_a_batch_forwards_verify(self, mock_get):
        storage = MagicMock()
        storage.dig_holes.return_value = "task-1"
        mock_get.return_value = storage
        StorageService.batch_dig_holes(JWT_PAYLOAD_ADMIN, ["s1"], verify=True)
        assert storage.dig_holes.call_args.kwargs["verify"] is True
        StorageService.batch_dig_holes(JWT_PAYLOAD_ADMIN, ["s1"])
        assert storage.dig_holes.call_args.kwargs["verify"] is False

    @patch("api.services.storage.get_storage")
    def test_a_batch_leaves_a_base_to_the_copy_the_model_prepares(self, mock_get):
        storage = MagicMock()
        storage.dig_holes.return_value = "task-1"
        mock_get.return_value = storage
        StorageService.batch_dig_holes(JWT_PAYLOAD_ADMIN, ["s1"])
        assert "require_descendants_stopped" not in storage.dig_holes.call_args.kwargs


class TestBaseChange:
    @patch("api.services.storage.get_storage")
    def test_apply_forwards_force(self, mock_get):
        storage = MagicMock()
        storage.apply_base_change.return_value = {"task_id": "t"}
        mock_get.return_value = storage
        out = StorageService.apply_base_change(JWT_PAYLOAD_ADMIN, "b", force=True)
        assert out == {"task_id": "t"}
        assert storage.apply_base_change.call_args.kwargs == {"force": True}

    @patch("api.services.storage.get_storage")
    def test_discard(self, mock_get):
        storage = MagicMock()
        storage.discard_base_change.return_value = "t-del"
        mock_get.return_value = storage
        assert StorageService.discard_base_change(JWT_PAYLOAD_ADMIN, "b") == "t-del"


class TestRepair:
    @patch("api.services.storage.get_storage")
    def test_forwards_what_and_returns_task_id(self, mock_get):
        storage = MagicMock()
        storage.repair.return_value = "task-1"
        mock_get.return_value = storage
        result = StorageService.repair(JWT_PAYLOAD_ADMIN, "s1", "leaks")
        assert result == "task-1"
        (args, kwargs) = storage.repair.call_args
        assert "leaks" in args
        assert kwargs.get("secondary_priority") == "high"

    def test_rejects_an_unknown_what(self):
        with pytest.raises(Error):
            StorageService.repair(JWT_PAYLOAD_ADMIN, "s1", "everything")


class TestBatchRepairLeaks:
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.Storage.pending_ids")
    @patch("api.services.storage.get_storage")
    def test_targets_ready_repair_leaks_disks_with_leaks(
        self, mock_get, mock_pending, mock_children
    ):
        mock_pending.return_value = ["s1", "s2"]
        mock_children.return_value = []  # neither disk has descendants
        storage = MagicMock()
        mock_get.return_value = storage
        result = StorageService.batch_repair_leaks(JWT_PAYLOAD_ADMIN, limit=10)
        mock_pending.assert_called_once_with("repair_leaks", status="ready", limit=10)
        assert result["queued"] == 2
        assert all(r.get("task_id") for r in result["results"])
        assert storage.repair.call_count == 2
        # the bulk path only ever repairs leaks, never attempts "all"
        for call in storage.repair.call_args_list:
            assert "leaks" in call.args

    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.Storage.pending_ids")
    @patch("api.services.storage.get_storage")
    def test_a_disk_with_descendants_is_skipped_not_repaired(
        self, mock_get, mock_pending, mock_children
    ):
        """A parent still carrying a repair_leaks mark is counted
        and left alone; only the leaf is repaired."""
        mock_pending.return_value = ["parent", "leaf"]
        child = MagicMock()
        child.parent = "parent"
        mock_children.return_value = [child]
        storage = MagicMock()
        mock_get.return_value = storage

        result = StorageService.batch_repair_leaks(JWT_PAYLOAD_ADMIN)

        assert result["queued"] == 1
        by_id = {r["storage_id"]: r for r in result["results"]}
        assert by_id["leaf"]["task_id"] is not None
        assert by_id["parent"]["description_code"] == "storage_has_children"
        # only the leaf reached get_storage / repair; the parent was refused first
        assert storage.repair.call_count == 1
        assert [c.args[1] for c in mock_get.call_args_list] == ["leaf"]


@pytest.fixture
def inline_batches(monkeypatch):
    """Storage batches on an in-memory redis, run as soon as they start; yields the notice mock."""
    from api.services import storage_batches

    redis = FakeRedis()
    notify = MagicMock()
    monkeypatch.setattr(storage_batches, "_redis", lambda: redis)
    monkeypatch.setattr(storage_batches, "_spawn", storage_batches.run)
    monkeypatch.setattr(storage_batches, "notify_admin", notify)
    return notify


class TestBulkActionsRideTheBulkLane:
    """A mass action rides the governed ``bulk`` lane, not a capped foreground one."""

    @patch("api.services.storage.StorageProcessed.get_disks_ids_by_status")
    @patch("api.services.storage.get_storage")
    def test_check_all_uses_the_bulk_tier(self, mock_get, mock_ids, inline_batches):
        mock_ids.return_value = ["s1"]
        storage = MagicMock()
        mock_get.return_value = storage
        StorageService.batch_check_integrity_by_status(JWT_PAYLOAD_ADMIN, "ready")
        assert storage.check_integrity.call_args.kwargs["priority"] == "bulk"

    @patch("api.services.storage.Storage.get_children", return_value=[])
    @patch("api.services.storage.Storage.pending_ids", return_value=["s1"])
    @patch("api.services.storage.get_storage")
    def test_repair_leaks_all_uses_the_bulk_tier(self, mock_get, _pending, _children):
        storage = MagicMock()
        mock_get.return_value = storage
        StorageService.batch_repair_leaks(JWT_PAYLOAD_ADMIN)
        assert storage.repair.call_args.kwargs["priority"] == "bulk"

    @patch("api.services.storage.get_storage")
    def test_find_all_uses_the_bulk_tier(self, mock_get):
        storage = MagicMock(status="ready")
        mock_get.return_value = storage
        StorageService.batch_find(JWT_PAYLOAD_ADMIN, ["s1"])
        assert storage.find.call_args.kwargs["priority"] == "bulk"


class TestBatchActionsReportEveryDisk:
    """A mass action answers for every disk: its task, or the refusal that kept it out."""

    @patch("api.services.storage.StorageProcessed.get_disks_ids_by_status")
    @patch("api.services.storage.get_storage")
    def test_check_all_answers_the_count_at_once_and_reports_every_disk_after(
        self, mock_get, mock_ids, monkeypatch
    ):
        from api.services import storage_batches

        mock_ids.return_value = ["a", "b", "a", "c"]
        redis, spawned, notify = FakeRedis(), [], MagicMock()
        monkeypatch.setattr(storage_batches, "_redis", lambda: redis)
        monkeypatch.setattr(storage_batches, "_spawn", lambda *a: spawned.append(a))
        monkeypatch.setattr(storage_batches, "notify_admin", notify)
        answer = StorageService.batch_check_integrity_by_status(
            JWT_PAYLOAD_ADMIN, "ready"
        )
        assert answer == {"status": "ready", "accepted": 3}
        mock_get.assert_not_called()

        def storage_for(payload, sid):
            s = MagicMock()
            s.check_integrity.return_value = f"task-{sid}"
            if sid != "a":
                s.check_integrity.side_effect = Error(
                    "precondition_required",
                    "open by a running desktop",
                    description_code="storage_open_not_checkable",
                )
            return s

        mock_get.side_effect = storage_for
        storage_batches.run(*spawned.pop())
        assert mock_get.call_count == 3
        user_id, title, text = notify.call_args.args[:3]
        assert user_id == JWT_PAYLOAD_ADMIN["user_id"]
        assert title == "Integrity checks of the ready disks"
        assert text == (
            "Queued on 1 of 3 disk(s).\n2 refused: storage_open_not_checkable (b, c)"
        )

    @pytest.mark.parametrize(
        "method, call",
        [
            ("batch_find_by_status", "find"),
            ("batch_sparsify_by_status", "sparsify"),
            ("batch_zero_scan_by_status", "zero_scan"),
            ("batch_check_backing_chain_by_status", "check_backing_chain"),
        ],
    )
    @patch("api.services.storage.current_task_id", return_value=None)
    @patch("api.services.storage.StorageProcessed.get_disks_ids_by_status")
    @patch("api.services.storage.get_storage")
    def test_every_action_by_status_runs_after_the_answer(
        self, mock_get, mock_ids, _cti, method, call, inline_batches
    ):
        mock_ids.return_value = ["s1", "s2"]
        storage = MagicMock(status="ready", pending_actions=None)
        getattr(storage, call).return_value = "t"
        mock_get.return_value = storage
        answer = getattr(StorageService, method)(JWT_PAYLOAD_ADMIN, "ready")
        assert answer == {"status": "ready", "accepted": 2}
        assert getattr(storage, call).call_count == 2
        assert inline_batches.call_args.args[2] == "Queued on 2 of 2 disk(s)."

    @patch("api.services.storage.get_storage")
    def test_find_reports_a_recycled_disk(self, mock_get):
        mock_get.side_effect = lambda payload, sid: MagicMock(status="recycled", id=sid)
        result = StorageService.batch_find(JWT_PAYLOAD_ADMIN, ["r1"])
        assert result["queued"] == 0
        assert result["results"][0]["description_code"] == "storage_recycled"

    @patch("api.services.storage.get_storage")
    def test_an_unexpected_failure_is_reported_not_swallowed(self, mock_get):
        storage = MagicMock()
        storage.sparsify.side_effect = RuntimeError("boom")
        mock_get.return_value = storage
        result = StorageService.batch_sparsify(JWT_PAYLOAD_ADMIN, ["s1"])
        assert result["results"][0]["description_code"] == "internal_server"


def _sweep_storage(payload, sid):
    storage = MagicMock()
    setattr(storage, "qemu-img-info", {"actual-size": 10})
    storage.domains = []
    return storage


class TestSweepGivesBackZeros:
    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_dig_holes_is_a_write_action_and_skips_a_parent(
        self, mock_get, mock_children, mock_enq
    ):
        child = MagicMock()
        child.parent = "parent"
        mock_children.return_value = [child]
        mock_get.side_effect = _sweep_storage
        out = StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN,
            "dig_holes",
            ["parent", "leaf"],
            {"disks": None, "bytes": None},
        )
        assert (out["selected"], out["skipped_has_descendants"]) == (1, 1)
        assert mock_enq.call_args.args[1] == "dig_holes"

    @pytest.mark.parametrize(
        "action,include_deleted",
        [("dig_holes", True), ("sparsify", False), ("repair_leaks", False)],
    )
    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_a_deleted_child_keeps_dig_holes_off_its_parent(
        self, mock_get, mock_children, mock_enq, action, include_deleted
    ):
        mock_children.return_value = []
        mock_get.side_effect = _sweep_storage
        StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN, action, ["parent"], {"disks": None, "bytes": None}
        )
        assert (
            mock_children.call_args.kwargs.get("include_deleted", False)
            is include_deleted
        )

    @pytest.mark.parametrize(
        "kind, left, selected, bases",
        [
            ("template", 0, 1, 0),
            ("template", 1, 2, 1),
            ("desktop", 1, 1, 0),
        ],
        ids=["off", "on-template-base", "on-desktop-base"],
    )
    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_a_base_only_templates_use_is_dug_only_when_turned_on(
        self, mock_get, mock_children, mock_enq, kind, left, selected, bases
    ):
        child = MagicMock()
        child.parent = "parent"
        mock_children.return_value = [child]

        def storage(payload, storage_id):
            s = _sweep_storage(payload, storage_id)
            s.domains = [MagicMock(kind=kind, status="Stopped")]
            return s

        mock_get.side_effect = storage
        budget = {"disks": None, "bytes": None}
        pool = {"left": left}
        out = StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN, "dig_holes", ["parent", "leaf"], budget, bases=pool
        )
        assert (out["selected"], out["selected_bases"]) == (selected, bases)
        assert out["skipped_has_descendants"] == 2 - selected
        assert pool["left"] == left - bases

    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_a_pass_digs_no_more_bases_than_its_cap(
        self, mock_get, mock_children, mock_enq
    ):
        children = []
        for parent in ("b1", "b2", "b3"):
            child = MagicMock()
            child.parent = parent
            children.append(child)
        mock_children.return_value = children

        def storage(payload, storage_id):
            s = _sweep_storage(payload, storage_id)
            s.domains = [MagicMock(kind="template", status="Stopped")]
            return s

        mock_get.side_effect = storage
        pool = {"left": 2}
        out = StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN,
            "dig_holes",
            ["b1", "b2", "b3"],
            {"disks": None, "bytes": None},
            bases=pool,
        )
        assert out["selected_bases"] == 2
        assert out["skipped_has_descendants"] == 1
        assert pool["left"] == 0

    @patch("api.services.storage.Storage.settle_base_changes")
    @patch("api.services.storage.StorageService._sweep_act")
    @patch("api.services.storage.Storage.pending_ids")
    @patch("api.services.storage.Config")
    def test_bases_are_off_unless_the_config_turns_them_on(
        self, mock_config, mock_pending, mock_act, mock_settle
    ):
        mock_pending.return_value = ["leaf"]
        mock_act.return_value = {"selected": 1}
        for stored, left in (
            ({"dig_holes": True}, 0),
            ({"dig_holes": True, "dig_bases_with_children": True}, 2),
            ({"dig_holes": True, "dig_bases_with_children": True, "max_bases": 5}, 5),
        ):
            mock_config.get_storage_sweep_config.return_value = stored
            StorageService.run_sweep_pass(JWT_PAYLOAD_ADMIN)
            assert mock_act.call_args.kwargs["bases"] == {"left": left}, stored

    @patch("api.services.storage.Storage.settle_base_changes")
    @patch("api.services.storage.StorageService._sweep_act")
    @patch("api.services.storage.Storage.pending_ids")
    @patch("api.services.storage.Config")
    def test_a_pass_swaps_the_prepared_bases_only_when_bases_are_on(
        self, mock_config, mock_pending, mock_act, mock_settle
    ):
        mock_pending.return_value = []
        mock_settle.return_value = {"swapped": 1}
        mock_config.get_storage_sweep_config.return_value = {"dig_holes": True}
        out = StorageService.run_sweep_pass(JWT_PAYLOAD_ADMIN)
        mock_settle.assert_not_called()
        assert "swap_base" not in out["actions"]
        mock_config.get_storage_sweep_config.return_value = {
            "dig_bases_with_children": True
        }
        out = StorageService.run_sweep_pass(JWT_PAYLOAD_ADMIN)
        assert mock_settle.call_args.kwargs == {"swap": True}
        assert out["actions"]["swap_base"] == {"swapped": 1}

    @patch("api.services.storage.Config")
    def test_the_prepared_copy_waits_a_week_unless_the_config_says_otherwise(
        self, mock_config
    ):
        mock_config.get_storage_sweep_config.return_value = {}
        assert StorageService.get_sweep_config()["pending_change_max_days"] == 7
        StorageService.set_sweep_config(
            JWT_PAYLOAD_ADMIN, {"pending_change_max_days": "3"}
        )
        mock_config.update_storage_sweep.assert_called_once_with(
            {"pending_change_max_days": 3}
        )
        with pytest.raises(Error):
            StorageService.set_sweep_config(
                JWT_PAYLOAD_ADMIN, {"pending_change_max_days": 0}
            )

    @patch("api.services.storage.Config")
    def test_the_config_accepts_the_bases_toggle_and_cap(self, mock_config):
        mock_config.get_storage_sweep_config.return_value = {}
        StorageService.set_sweep_config(
            JWT_PAYLOAD_ADMIN, {"dig_bases_with_children": 1, "max_bases": 3}
        )
        mock_config.update_storage_sweep.assert_called_once_with(
            {"dig_bases_with_children": True, "max_bases": 3}
        )

    @patch("api.services.storage.Config")
    def test_the_sweep_form_body_persists_detect_bases_and_cap(self, mock_config):
        """The full body the sweep form sends now carries detect,
        dig_bases_with_children and max_bases; the PUT persists each one and
        writes only the keys it was given, so the Config merge leaves the rest
        untouched (saving the form no longer resets them to their default)."""
        mock_config.get_storage_sweep_config.return_value = {}
        body = {
            "enabled": True,
            "hour": 4,
            "minute": 0,
            "max_disks": 50,
            "max_bytes": 0,
            "sparsify": False,
            "dig_holes": True,
            "repair_leaks": False,
            "check_integrity": False,
            "zero_scan": False,
            "detect": True,
            "desktop_disk_repairs": False,
            "check_max_age_days": 30,
            "dig_bases_with_children": True,
            "max_bases": 4,
        }
        StorageService.set_sweep_config(JWT_PAYLOAD_ADMIN, body)
        written = mock_config.update_storage_sweep.call_args.args[0]
        assert written["detect"] is True
        assert written["dig_bases_with_children"] is True
        assert written["max_bases"] == 4
        assert set(written) == set(body)

    @patch("api.services.storage.Config")
    def test_the_desktop_disk_repairs_are_off_until_the_config_turns_them_on(
        self, mock_config
    ):
        mock_config.get_storage_sweep_config.return_value = {}
        assert StorageService.get_sweep_config()["desktop_disk_repairs"] is False
        StorageService.set_sweep_config(JWT_PAYLOAD_ADMIN, {"desktop_disk_repairs": 1})
        mock_config.update_storage_sweep.assert_called_once_with(
            {"desktop_disk_repairs": True}
        )

    def test_the_enqueue_runs_a_verified_dig_holes_at_low_priority(self):
        storage = MagicMock()
        StorageService._sweep_enqueue("u1", "dig_holes", storage)
        storage.dig_holes.assert_called_once_with(
            "u1", priority="low", secondary_priority="high", verify=True
        )

    @patch("api.services.storage.Config")
    def test_the_config_accepts_the_toggle(self, mock_config):
        mock_config.get_storage_sweep_config.return_value = {}
        StorageService.set_sweep_config(JWT_PAYLOAD_ADMIN, {"dig_holes": 1})
        mock_config.update_storage_sweep.assert_called_once_with({"dig_holes": True})

    @patch("api.services.storage.StorageService._sweep_act")
    @patch("api.services.storage.Storage.pending_ids")
    @patch("api.services.storage.Config")
    def test_a_pass_reads_the_dig_holes_marks_when_enabled(
        self, mock_config, mock_pending, mock_act
    ):
        mock_config.get_storage_sweep_config.return_value = {"dig_holes": True}
        mock_pending.return_value = ["leaf"]
        mock_act.return_value = {"selected": 1}
        out = StorageService.run_sweep_pass(JWT_PAYLOAD_ADMIN)
        mock_pending.assert_called_once_with("dig_holes", status="ready", limit=500)
        assert out["actions"] == {"dig_holes": {"selected": 1}}


class TestSweepExcludesDescendants:
    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_a_write_action_skips_a_parent_and_counts_it(
        self, mock_get, mock_children, mock_enq
    ):
        """The sweep's sparsify pass never enqueues a disk that
        has descendants; it is reported under skipped_has_descendants."""
        child = MagicMock()
        child.parent = "parent"
        mock_children.return_value = [child]
        mock_get.side_effect = _sweep_storage
        budget = {"disks": None, "bytes": None}

        out = StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN, "sparsify", ["parent", "leaf"], budget
        )

        assert out["selected"] == 1
        assert out["skipped_has_descendants"] == 1
        assert mock_enq.call_count == 1  # only the leaf

    @patch("api.services.storage.StorageService._sweep_enqueue")
    @patch("api.services.storage.Storage.get_children")
    @patch("api.services.storage.get_storage")
    def test_check_integrity_runs_on_a_parent(self, mock_get, mock_children, mock_enq):
        """check_integrity is read-only, so a parent is a valid target and the
        children lookup is never even consulted."""
        mock_get.side_effect = _sweep_storage
        budget = {"disks": None, "bytes": None}

        out = StorageService._sweep_act(
            JWT_PAYLOAD_ADMIN, "check_integrity", ["parent"], budget
        )

        assert out["selected"] == 1
        assert out["skipped_has_descendants"] == 0
        mock_children.assert_not_called()


class TestRsyncToStoragePoolGuardsFirst:
    """A base with children is refused whatever the destination pool is."""

    def test_the_disk_guard_runs_before_the_destination_pool(self):
        base = MagicMock(name="base")
        base.guard.side_effect = Error(
            "precondition_required",
            "has children",
            description_code="storage_has_children",
        )
        base.path_in_pool.side_effect = AttributeError("'NoneType' has no 'get'")

        with patch("api.services.storage.get_storage", return_value=base), patch(
            "api.services.storage.StoragePool"
        ) as pools:
            pools.exists.return_value = True
            with pytest.raises(Error) as exc:
                StorageService.rsync_to_storage_pool(
                    JWT_PAYLOAD_ADMIN,
                    storage_id="base-1",
                    destination_storage_pool_id="p2",
                    bwlimit=None,
                    remove_source_file=True,
                    priority="default",
                )

        assert exc.value.status_code == 428
        assert exc.value.error["description_code"] == "storage_has_children"
        base.guard.assert_called_once_with("move")
        base.path_in_pool.assert_not_called()
        base.rsync.assert_not_called()


class TestRsyncToPathGuardsFirst:
    """A base with children answers 428 storage_has_children, as every other move does."""

    def test_a_base_with_children_is_refused_before_the_destination(self):
        base = MagicMock(name="base")
        base.status = "ready"
        base.children = ["child-1"]
        base.guard.side_effect = Error(
            "precondition_required",
            "has children",
            description_code="storage_has_children",
        )

        with patch("api.services.storage.get_storage", return_value=base), patch(
            "api.services.storage.get_storage_pool_by_path"
        ) as by_path:
            with pytest.raises(Error) as exc:
                StorageService.rsync_to_path(
                    JWT_PAYLOAD_ADMIN,
                    storage_id="base-1",
                    destination_path="/isard/storage_pools/other/templates",
                    bwlimit=None,
                    remove_source_file=True,
                    priority="default",
                )

        assert exc.value.status_code == 428
        assert exc.value.error["description_code"] == "storage_has_children"
        base.guard.assert_called_once_with("move")
        by_path.assert_not_called()
        base.rsync.assert_not_called()
