# SPDX-License-Identifier: AGPL-3.0-or-later

"""Behavioural ports of core_worker handler tests onto the task_results modules.

These tests pin the depending_status guards, dispatch routing in the
indirect-call branches, and the recycle_bin → ``_common`` shortcut.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _task(depending_status="finished", **attrs):
    base = dict(
        id=attrs.pop("id", "t1"),
        user_id=attrs.pop("user_id", "u1"),
        depending_status=depending_status,
        dependencies=attrs.pop("dependencies", []),
    )
    base.update(attrs)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------------------
# storage.handle_storage_update
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_storage_update_skips_when_depending_status_not_finished():
    """Mirror of core_worker.task.storage_update's first guard."""
    from isardvdi_change_handler.task_results import storage

    redis_manager = AsyncMock()
    task = _task(depending_status="failed")

    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        await storage.handle_storage_update(
            redis_manager, task, id="s1", status="ready"
        )
    mock_storage_cls.write_reading.assert_not_called()
    mock_send.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_chain_fails_no_desktop_and_orphans_no_child():
    """A check that could not read the chain fails its job; storage_update
    must then leave the disk, its desktops and its children as they were."""
    from isardvdi_change_handler.task_results import storage

    dep = SimpleNamespace(task="qemu_img_info_backing_chain", result=None)
    domain_obj = MagicMock(status="Stopped")
    child_obj = MagicMock(status="ready")
    storage_obj = MagicMock(domains=[domain_obj])
    storage_obj.domains_dependents.return_value = []
    storage_obj.dependents.return_value = [child_obj]
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(
            AsyncMock(), _task(depending_status="failed", dependencies=[dep])
        )
        await storage.handle_storage_update(
            AsyncMock(), _task(dependencies=[dep]), observer=True
        )

    mock_storage_cls.write_reading.assert_not_called()
    mock_send.assert_not_awaited()
    assert domain_obj.status == "Stopped"
    assert child_obj.status == "ready"


@pytest.mark.asyncio
async def test_a_chain_step_reading_without_status_changes_nothing():
    """A chain step that could not read the chain finishes with only the id, so
    the chain goes on and storage_update writes no status and cascades nothing."""
    from isardvdi_change_handler.task_results import storage

    dep = SimpleNamespace(task="qemu_img_info_backing_chain", result={"id": "s1"})
    domain_obj = MagicMock(status="CreatingTemplate")
    child_obj = MagicMock(status="ready")
    storage_obj = MagicMock(domains=[domain_obj])
    storage_obj.domains_dependents.return_value = [domain_obj]
    storage_obj.dependents.return_value = [child_obj]
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()),
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "maintenance"
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(AsyncMock(), _task(dependencies=[dep]))

    (reading,), _ = mock_storage_cls.write_reading.call_args
    assert reading == {"id": "s1"}
    assert domain_obj.status == "CreatingTemplate"
    assert child_obj.status == "ready"


@pytest.mark.asyncio
async def test_storage_update_indirect_walks_qemu_img_info_dependency():
    """No storage_dict → look at task.dependencies for a qemu_img_info result."""
    from isardvdi_change_handler.task_results import storage

    dep = SimpleNamespace(
        task="qemu_img_info_backing_chain",
        result={"id": "s1", "status": "ready"},
    )
    task = _task(dependencies=[dep])
    redis_manager = AsyncMock()

    storage_obj = MagicMock()
    storage_obj.domains = []
    storage_obj.domains_derivatives = []
    storage_obj.derivatives = []
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "ready"
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(redis_manager, task)

    mock_storage_cls.write_reading.assert_called_once_with(
        {"id": "s1", "status": "ready"}, observer=False, read_at=None
    )
    mock_send.assert_awaited_once_with(redis_manager, "s1", "ready", "u1")


@pytest.mark.asyncio
async def test_a_check_writes_its_reading_as_an_observer_from_when_it_started():
    from datetime import datetime

    from isardvdi_change_handler.task_results import storage

    started = datetime(2026, 9, 26, 12, 0, 0)
    dep = SimpleNamespace(
        task="qemu_img_info_backing_chain",
        result={"id": "s1", "status": "ready"},
        job=SimpleNamespace(started_at=started),
    )
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()),
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "maintenance"
        mock_storage_cls.return_value = MagicMock(domains=[])
        await storage.handle_storage_update(
            AsyncMock(), _task(dependencies=[dep]), observer=True
        )
    kwargs = mock_storage_cls.write_reading.call_args.kwargs
    assert kwargs["observer"] is True
    assert kwargs["read_at"] == 1790424000.0


@pytest.mark.asyncio
async def test_a_refused_deleted_reading_fails_no_desktop():
    from isardvdi_change_handler.task_results import storage

    domain_obj = MagicMock(status="Stopped")
    storage_obj = MagicMock(domains=[domain_obj])
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()),
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "recycled"
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(
            AsyncMock(), _task(), id="s1", status="deleted"
        )
    assert domain_obj.status == "Stopped"


@pytest.mark.asyncio
async def test_storage_update_reports_the_status_the_row_kept():
    """A disk sent to the recycle bin while its task read it stays recycled:
    the socket says so, and no desktop is promoted to Stopped for it."""
    from isardvdi_change_handler.task_results import storage

    task = _task()
    redis_manager = AsyncMock()
    domain_obj = MagicMock(status="Maintenance")
    storage_obj = MagicMock()
    storage_obj.domains = [domain_obj]
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "recycled"
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(
            redis_manager, task, id="s1", status="ready"
        )

    mock_send.assert_awaited_once_with(redis_manager, "s1", "recycled", "u1")
    assert domain_obj.status == "Maintenance"


@pytest.mark.asyncio
async def test_storage_update_writes_nothing_once_the_row_is_gone():
    from isardvdi_change_handler.task_results import storage

    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = None
        await storage.handle_storage_update(
            AsyncMock(), _task(), id="s1", status="ready"
        )

    mock_storage_cls.assert_not_called()
    mock_send.assert_not_awaited()


# ---------------------------------------------------------------------------
# storage.handle_update_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_status_applies_all_branch_and_storage_socket():
    """``_all`` overrides apply regardless of depending_status; storage rows emit."""
    from isardvdi_change_handler.task_results import storage

    statuses = {
        "_all": {"ready": {"storage": ["s1"]}},
    }
    task = _task(depending_status="failed")  # _all still applies
    redis_manager = AsyncMock()

    fake_storage_model = MagicMock()
    fake_media_model = MagicMock()
    fake_domain_model = MagicMock()
    fake_map = {
        "storage": fake_storage_model,
        "media": fake_media_model,
        "domain": fake_domain_model,
    }
    with (
        patch.object(storage, "_ITEM_CLASS_MAP", fake_map),
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.write_status.return_value = "ready"
        await storage.handle_update_status(redis_manager, task, statuses=statuses)

    mock_storage_cls.write_status.assert_called_once_with("s1", "ready")
    fake_storage_model.insert_document.assert_not_called()
    mock_send.assert_awaited_once_with(redis_manager, "s1", "ready")


@pytest.mark.asyncio
async def test_update_status_dispatches_per_depending_status():
    """Per-status branch (``failed``) fires when task.depending_status matches."""
    from isardvdi_change_handler.task_results import storage

    statuses = {
        "failed": {"maintenance": {"storage": ["s2"]}},
    }
    task = _task(depending_status="failed")
    redis_manager = AsyncMock()
    fake_storage_model = MagicMock()
    fake_map = {"storage": fake_storage_model}
    with (
        patch.object(storage, "_ITEM_CLASS_MAP", fake_map),
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()),
    ):
        mock_storage_cls.write_status.return_value = "maintenance"
        await storage.handle_update_status(redis_manager, task, statuses=statuses)
    mock_storage_cls.write_status.assert_called_once_with("s2", "maintenance")


@pytest.mark.asyncio
async def test_update_status_reports_the_status_a_binned_row_kept():
    from isardvdi_change_handler.task_results import storage

    statuses = {"_all": {"ready": {"storage": ["s1"]}, "Stopped": {"domain": ["d1"]}}}
    fake_domain_model = MagicMock()
    with (
        patch.object(
            storage,
            "_ITEM_CLASS_MAP",
            {"storage": MagicMock(), "domain": fake_domain_model},
        ),
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.write_status.return_value = "recycled"
        await storage.handle_update_status(AsyncMock(), _task(), statuses=statuses)
    mock_send.assert_awaited_once()
    assert mock_send.await_args.args[1:] == ("s1", "recycled")
    fake_domain_model.update_document.assert_called_once_with(
        "d1", {"status": "Stopped"}, validate=False
    )
    fake_domain_model.insert_document.assert_not_called()


@pytest.mark.asyncio
async def test_update_status_emits_nothing_for_a_row_that_is_gone():
    from isardvdi_change_handler.task_results import storage

    with (
        patch.object(storage, "_ITEM_CLASS_MAP", {"storage": MagicMock()}),
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()) as mock_send,
    ):
        mock_storage_cls.write_status.return_value = None
        await storage.handle_update_status(
            AsyncMock(), _task(), statuses={"_all": {"ready": {"storage": ["s1"]}}}
        )
    mock_send.assert_not_awaited()


# ---------------------------------------------------------------------------
# media.handle_media_update
# ---------------------------------------------------------------------------


def test_media_update_skips_when_depending_status_not_finished():
    from isardvdi_change_handler.task_results import media

    task = _task(depending_status="failed")
    with patch.object(media, "Media") as mock_media_cls:
        media.handle_media_update(task, id="m1", status="ready")
    mock_media_cls.update_document.assert_not_called()


def test_media_update_direct_writes_payload():
    from isardvdi_change_handler.task_results import media

    task = _task()
    with patch.object(media, "Media") as mock_media_cls:
        media.handle_media_update(task, id="m1", status="ready")
    mock_media_cls.update_document.assert_called_once_with(
        "m1", {"status": "ready"}, validate=False
    )
    mock_media_cls.insert_document.assert_not_called()


def test_media_update_indirect_walks_check_media_existence():
    from isardvdi_change_handler.task_results import media

    dep = SimpleNamespace(
        task="check_media_existence",
        result={"id": "m1", "status": "ready"},
    )
    task = _task(dependencies=[dep])
    with patch.object(media, "Media") as mock_media_cls:
        media.handle_media_update(task, **{})
    mock_media_cls.update_document.assert_called_once_with(
        "m1", {"status": "ready"}, validate=False
    )
    mock_media_cls.insert_document.assert_not_called()


def test_media_update_indirect_skips_empty_dependency_result_without_recursing():
    """A failed/aborted download dependency carries no payload.

    The old code recursed ``handle_media_update(task, **(dep.result or {}))``
    which, with an empty result, fell through to walk ``task.dependencies``
    again on the *same* task and blew the stack (RecursionError). The fix
    applies each result directly and skips empty ones.
    """
    from isardvdi_change_handler.task_results import media

    empty = SimpleNamespace(task="download_url", result=None)
    populated = SimpleNamespace(
        task="download_url", result={"id": "m2", "status": "ready"}
    )
    task = _task(dependencies=[empty, populated])
    with patch.object(media, "Media") as mock_media_cls:
        media.handle_media_update(task, **{})
    # only the populated dependency is applied; the empty one is skipped
    mock_media_cls.update_document.assert_called_once_with(
        "m2", {"status": "ready"}, validate=False
    )
    mock_media_cls.insert_document.assert_not_called()


# ---------------------------------------------------------------------------
# media.handle_media_download_update_status
# ---------------------------------------------------------------------------


def _media_over(store):
    """A Media class whose guarded write is honoured against ``store``."""

    class _Media:
        @staticmethod
        def exists(media_id):
            return media_id in store

        def __init__(self, media_id):
            object.__setattr__(self, "_id", media_id)

        @property
        def status(self):
            return store[self._id]["status"]

        def __setattr__(self, name, value):
            store[self._id][name] = value

        @staticmethod
        def update_document_if(doc_id, update_data, *, field, values, validate=True):
            row = store.get(doc_id)
            if row is None or row.get(field) not in values:
                return False
            row.update(update_data)
            return True

    return _Media


def _settle(store, depending_status="finished", media_id="m1"):
    from isardvdi_change_handler.task_results import media

    with patch.object(media, "Media", _media_over(store)):
        media.handle_media_download_update_status(
            _task(depending_status=depending_status), media_id=media_id
        )


def test_media_download_update_status_downloaded_when_no_abort():
    """depending_status=finished + media not aborting → Downloaded."""
    store = {"m1": {"status": "Downloading"}}
    _settle(store)
    assert store["m1"]["status"] == "Downloaded"


def test_media_download_update_status_failed_when_aborting():
    """Even if depending_status=finished, DownloadAborting → DownloadFailed.

    Pins the race condition: curl may have finished successfully just as
    the user aborted. The media row's current status is the only authority
    here, not the chain's depending_status.
    """
    store = {"m1": {"status": "DownloadAborting"}}
    _settle(store)
    assert store["m1"]["status"] == "DownloadFailed"


def test_media_download_update_status_invalid_format_when_the_file_is_not_media():
    from isardvdi_change_handler.task_results import media

    download = SimpleNamespace(
        exc_info="Traceback ...\nisardvdi_storage.task.DownloadInvalidFormatError: "
        "the downloaded file is not a valid iso image\n",
        dependencies=[],
    )
    media_update = SimpleNamespace(exc_info=None, dependencies=[download])
    task = _task(depending_status="failed", dependencies=[media_update])
    store = {"m1": {"status": "Downloading"}}
    with patch.object(media, "Media", _media_over(store)):
        media.handle_media_download_update_status(task, media_id="m1")
    assert store["m1"]["status"] == "DownloadFailedInvalidFormat"


def test_media_download_update_status_failed_when_the_transfer_itself_failed():
    from isardvdi_change_handler.task_results import media

    download = SimpleNamespace(
        exc_info="subprocess.CalledProcessError: returned non-zero exit status 6",
        dependencies=[],
    )
    media_update = SimpleNamespace(exc_info=None, dependencies=[download])
    task = _task(depending_status="failed", dependencies=[media_update])
    store = {"m1": {"status": "Downloading"}}
    with patch.object(media, "Media", _media_over(store)):
        media.handle_media_download_update_status(task, media_id="m1")
    assert store["m1"]["status"] == "DownloadFailed"


def _fail_with(exc_info, store):
    from isardvdi_change_handler.task_results import media

    download = SimpleNamespace(exc_info=exc_info, dependencies=[])
    media_update = SimpleNamespace(exc_info=None, dependencies=[download])
    task = _task(depending_status="failed", dependencies=[media_update])
    with patch.object(media, "Media", _media_over(store)):
        media.handle_media_download_update_status(task, media_id="m1")


def test_media_download_update_status_writes_the_failure_reason_to_detail():
    store = {"m1": {"status": "Downloading", "detail": ""}}
    _fail_with(
        "Traceback ...\nisardvdi_storage.task.DownloadError: the download timed out "
        "(curl exit 28): curl: (28) Connection timed out after 30001 milliseconds\n",
        store,
    )
    assert store["m1"]["status"] == "DownloadFailed"
    assert store["m1"]["detail"] == (
        "the download timed out (curl exit 28): "
        "curl: (28) Connection timed out after 30001 milliseconds"
    )


def test_media_download_update_status_names_an_unexpected_error_without_its_text():
    store = {"m1": {"status": "Downloading", "detail": ""}}
    _fail_with(
        "Traceback ...\nsubprocess.CalledProcessError: Command '['curl', "
        "'https://user:secret@example.org/x.iso']' returned non-zero exit status 6.\n",
        store,
    )
    assert store["m1"]["detail"] == "the download task failed (CalledProcessError)"


def test_media_download_update_status_clears_a_previous_reason_on_success():
    store = {"m1": {"status": "Downloading", "detail": "the download timed out"}}
    _settle(store)
    assert store["m1"]["status"] == "Downloaded"
    assert store["m1"]["detail"] == ""


def test_media_download_update_status_failed_when_chain_failed():
    """depending_status=failed → DownloadFailed regardless of media row."""
    store = {"m1": {"status": "Downloading"}}
    _settle(store, depending_status="failed")
    assert store["m1"]["status"] == "DownloadFailed"


def test_media_download_update_status_skips_missing_media():
    """A row that is not there gets no write."""
    store = {}
    _settle(store, media_id="missing")
    assert store == {}


# ---------------------------------------------------------------------------
# media.handle_recycle_bin_update
# ---------------------------------------------------------------------------


def test_recycle_bin_update_calls_common_helper_with_root_status():
    """change-handler shortcuts the apiv4 hop and calls _common directly with the chain root's status."""
    from isardvdi_change_handler.task_results import media

    root = SimpleNamespace(id="root-task", status="finished", exc_info=None)
    parent = SimpleNamespace(dependencies=[root])
    task = SimpleNamespace(id="dep-task", dependencies=[parent])

    with patch.object(media, "RecycleBinHelpers") as mock_helpers:
        media.handle_recycle_bin_update(task, recycle_bin_id="rb-42")
    mock_helpers.update_task_status.assert_called_once_with(
        {
            "recycle_bin_id": "rb-42",
            "id": "root-task",
            "status": "finished",
            "blocked": False,
            "purge_context_gone": False,
        }
    )


@pytest.mark.parametrize(
    "exc_info, blocked",
    [
        (
            "Traceback ...\ntask.BackingInUseError: refusing to delete /p.qcow2",
            True,
        ),
        ("Traceback ...\nOSError: [Errno 5] Input/output error", False),
    ],
)
def test_recycle_bin_update_flags_a_purge_refused_by_a_live_child(exc_info, blocked):
    from isardvdi_change_handler.task_results import media

    root = SimpleNamespace(id="root-task", status="failed", exc_info=exc_info)
    task = SimpleNamespace(
        id="dep-task", dependencies=[SimpleNamespace(dependencies=[root])]
    )
    with patch.object(media, "RecycleBinHelpers") as mock_helpers:
        media.handle_recycle_bin_update(task, recycle_bin_id="rb-42")
    assert mock_helpers.update_task_status.call_args.args[0]["blocked"] is blocked


@pytest.mark.parametrize(
    "exc_info, gone, blocked",
    [
        pytest.param(
            "Traceback ...\ntask.PurgeContextGoneError: refusing to delete: the purge"
            " pass lists are gone (purge context r1 is gone)",
            True,
            False,
            id="lists-gone",
        ),
        pytest.param(
            "Traceback ...\ntask.BackingInUseError: refusing to delete /p.qcow2",
            False,
            True,
            id="live-child",
        ),
        pytest.param(
            "Traceback ...\nOSError: [Errno 5] Input/output error",
            False,
            False,
            id="io-error",
        ),
    ],
)
def test_recycle_bin_update_flags_a_purge_whose_lists_are_gone(exc_info, gone, blocked):
    from isardvdi_change_handler.task_results import media

    root = SimpleNamespace(id="root-task", status="failed", exc_info=exc_info)
    task = SimpleNamespace(
        id="dep-task", dependencies=[SimpleNamespace(dependencies=[root])]
    )

    with patch.object(media, "RecycleBinHelpers") as mock_helpers:
        media.handle_recycle_bin_update(task, recycle_bin_id="rb-42")

    report = mock_helpers.update_task_status.call_args.args[0]
    assert report["purge_context_gone"] is gone
    assert report["blocked"] is blocked


def test_recycle_bin_update_skips_when_recycle_bin_id_missing():
    from isardvdi_change_handler.task_results import media

    task = SimpleNamespace(id="dep-task", dependencies=[])
    with patch.object(media, "RecycleBinHelpers") as mock_helpers:
        media.handle_recycle_bin_update(task)  # no recycle_bin_id
    mock_helpers.update_task_status.assert_not_called()


# ---------------------------------------------------------------------------
# domain.handle_domain_creating_disk / handle_domain_change_storage
# ---------------------------------------------------------------------------


def test_domain_creating_disk_only_advances_allow_listed_statuses():
    from isardvdi_change_handler.task_results import domain

    task = _task()
    fake_domain = MagicMock()
    fake_domain.status = "Started"
    with patch.object(domain, "Domain") as mock_domain_cls:
        mock_domain_cls.exists.return_value = True
        mock_domain_cls.return_value = fake_domain
        mock_domain_cls.build.return_value = fake_domain
        domain.handle_domain_creating_disk(task, domain_id="d1")
    # Started is NOT in the allow set → status stays put.
    assert fake_domain.status == "Started"


def test_domain_creating_disk_flips_creating_to_creating_disk():
    from isardvdi_change_handler.task_results import domain

    task = _task()
    fake_domain = MagicMock()
    fake_domain.status = "Creating"
    with patch.object(domain, "Domain") as mock_domain_cls:
        mock_domain_cls.exists.return_value = True
        mock_domain_cls.return_value = fake_domain
        mock_domain_cls.build.return_value = fake_domain
        domain.handle_domain_creating_disk(task, domain_id="d1")
    assert fake_domain.status == "CreatingDisk"


def test_domain_change_storage_fails_rows_in_place_when_storage_not_ready():
    """When the chain failed upstream (storage not ready + domain still in a
    create state), the handler must NOT raise. A raise leaves the stream entry
    unACKed → redelivered MAX_DELIVERIES times → dead-lettered, for a normal
    terminal condition (the upstream create produced a non-ready disk that
    will never recover). Instead it fails both rows in place — exactly what
    the trailing update_status FAILED branch would do — and returns so the
    entry is ACKed and the chain finalises cleanly. See #2307."""
    from isardvdi_change_handler.task_results import domain

    task = _task()
    fake_domain = MagicMock()
    fake_domain.status = "Creating"
    fake_storage = MagicMock()
    fake_storage.status = "broken_chain"
    with (
        patch.object(domain, "Domain") as mock_domain_cls,
        patch.object(domain, "Storage") as mock_storage_cls,
    ):
        mock_domain_cls.exists.return_value = True
        mock_storage_cls.exists.return_value = True
        mock_domain_cls.return_value = fake_domain
        mock_domain_cls.build.return_value = fake_domain
        mock_storage_cls.return_value = fake_storage
        mock_storage_cls.build.return_value = fake_storage
        # Must NOT raise.
        domain.handle_domain_change_storage(task, domain_id="d1", storage_id="s1")

    assert fake_domain.status == "Failed"
    assert fake_storage.status == "Failed"


# ``handle_domain_change_storage`` updates the domain's disks[0] with
# the new storage's id and on-disk file path. It no longer writes
# ``disk["parent"]`` — see PR3: the path-shaped lineage marker has no
# runtime consumer on this branch (engine reads ``disk["file"]`` for
# libvirt and ``storage.parent`` UUID for storage chain; the cascade
# walks ``domain.parents``; the qcow2 header is the on-disk ground
# truth). Tests below pin the new contract: only storage_id and file
# are written; the field formerly populated by the handler is left
# untouched.


def test_domain_change_storage_writes_storage_id_and_file_only():
    """Pin the post-PR3 contract: only ``storage_id`` and ``file`` are
    written. ``disk["parent"]`` MUST NOT be touched (no consumer of the
    path-shaped lineage marker remains)."""
    from isardvdi_change_handler.task_results import domain

    task = _task()
    fake_domain = MagicMock()
    fake_domain.status = "Stopped"
    fake_domain.create_dict = {
        "hardware": {
            "disks": [
                {
                    "storage_id": "old-storage",
                    "file": "/isard/groups/old-storage.qcow2",
                    "parent": "stale-leftover-from-an-earlier-write",
                }
            ]
        }
    }
    fake_storage = MagicMock()
    fake_storage.status = "ready"
    fake_storage.path = "/isard/groups/new-storage.qcow2"
    fake_storage.parent = "ignored-by-this-handler-now"

    with (
        patch.object(domain, "Domain") as mock_domain_cls,
        patch.object(domain, "Storage") as mock_storage_cls,
    ):
        mock_domain_cls.exists.return_value = True
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.return_value = fake_storage
        mock_storage_cls.build.return_value = fake_storage
        mock_domain_cls.return_value = fake_domain
        mock_domain_cls.build.return_value = fake_domain

        domain.handle_domain_change_storage(
            task, domain_id="d1", storage_id="new-storage"
        )

    disk = fake_domain.create_dict["hardware"]["disks"][0]
    assert disk["storage_id"] == "new-storage"
    assert disk["file"] == "/isard/groups/new-storage.qcow2"
    # Stale leftover survives — handler does not touch the field.
    assert disk["parent"] == "stale-leftover-from-an-earlier-write"


def test_domain_change_storage_does_not_call_storage_parent_resolution():
    """Defensive: ensure the handler does not even dereference
    ``storage.parent`` (which would create needless rdb load on every
    storage change). The earlier version called ``Storage.exists`` and
    constructed ``Storage(storage.parent)`` to resolve a path; PR3
    removed that."""
    from isardvdi_change_handler.task_results import domain

    task = _task()
    fake_domain = MagicMock()
    fake_domain.status = "Stopped"
    fake_domain.create_dict = {
        "hardware": {"disks": [{"storage_id": "old", "file": "old.qcow2"}]}
    }
    fake_storage = MagicMock()
    fake_storage.status = "ready"
    fake_storage.path = "/isard/groups/new.qcow2"
    # If the handler tried to read storage.parent we'd see it via the
    # mock attribute access record below.
    fake_storage.parent = "should-not-be-read"

    with (
        patch.object(domain, "Domain") as mock_domain_cls,
        patch.object(domain, "Storage") as mock_storage_cls,
    ):
        mock_domain_cls.exists.return_value = True
        # If the handler still tried to do Storage.exists(storage.parent)
        # OR Storage(storage.parent), the second mock_storage_cls call
        # would happen. Pin exists called only for the precondition
        # check (if any) — see below.
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.return_value = fake_storage
        mock_storage_cls.build.return_value = fake_storage
        mock_domain_cls.return_value = fake_domain
        mock_domain_cls.build.return_value = fake_domain

        domain.handle_domain_change_storage(
            task, domain_id="d1", storage_id="new-storage"
        )

    # Storage(...) constructor should be called EXACTLY ONCE (for the
    # new storage). The old behaviour also called it a second time to
    # resolve storage.parent into a path.
    # The handler reads the row through ``build`` now: one read instead of the
    # exists-probe-plus-constructor pair.
    assert mock_storage_cls.build.call_count == 1
    mock_storage_cls.build.assert_called_once_with("new-storage")


# ---------------------------------------------------------------------------
# storage.send_status_socket de-duplication
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_status_socket_dedups_identical_within_scope():
    """Inside a ``dedup_status_emits`` scope, a repeated identical
    ``(storage_id, status)`` emit is collapsed to a single fan-out; a
    different status still emits."""
    from isardvdi_change_handler.task_results import storage

    rm = AsyncMock()
    with patch.object(storage, "_resolve_user_category", return_value=None):
        with storage.dedup_status_emits():
            await storage.send_status_socket(rm, "s1", "ready")
            await storage.send_status_socket(rm, "s1", "ready")  # duplicate → skipped
            await storage.send_status_socket(rm, "s1", "deleted")  # new → emits

    # admins-room emit fires once per non-deduped call: 2 (ready + deleted).
    admin_emits = [
        c for c in rm.emit.await_args_list if c.kwargs.get("room") == "admins"
    ]
    assert len(admin_emits) == 2


@pytest.mark.asyncio
async def test_send_status_socket_no_dedup_without_scope():
    """Outside a scope the de-dup is inert — every call emits (back-compat)."""
    from isardvdi_change_handler.task_results import storage

    rm = AsyncMock()
    with patch.object(storage, "_resolve_user_category", return_value=None):
        await storage.send_status_socket(rm, "s1", "ready")
        await storage.send_status_socket(rm, "s1", "ready")

    admin_emits = [
        c for c in rm.emit.await_args_list if c.kwargs.get("room") == "admins"
    ]
    assert len(admin_emits) == 2


# ---------------------------------------------------------------------------
# storage._apply_storage_update — the orphan/Failed propagation
# ---------------------------------------------------------------------------


def _propagation_storage(dependents, domains=(), domains_derivatives=()):
    """A Storage stub for the deleted/orphan/broken_chain branch.

    ``dependents`` is recorded with the flag it was asked with, because the
    whole point is that this call site needs the deleted-inclusive walk.
    """
    storage_obj = MagicMock()
    storage_obj.domains = list(domains)
    storage_obj.asked_with = []

    def _dependents(include_deleted=False):
        storage_obj.asked_with.append(include_deleted)
        return list(dependents)

    storage_obj.dependents.side_effect = _dependents
    # Stub it explicitly: a bare MagicMock is iterable and would let the
    # domain half of the cascade pass without ever being exercised.
    storage_obj.domains_dependents.side_effect = lambda include_deleted=False: list(
        domains_derivatives
    )
    return storage_obj


def test_orphan_propagation_walks_through_already_deleted_rows():
    """A purge run with ``move`` renames the qcow2 into ``deleted/`` rather
    than unlinking it, so a live disk can sit *behind* a row that already
    reads ``deleted``. The default walk stops at such a row, which used to
    hide every descendant below it — the disk kept reading ``ready`` with a
    backing file that no longer resolved, and the desktop stayed startable
    in the UI until qemu refused it."""
    from isardvdi_change_handler.task_results import storage

    bin_copy = MagicMock(status="deleted")
    live_below = MagicMock(status="ready")
    storage_obj = _propagation_storage([bin_copy, live_below])

    with patch.object(storage, "Storage") as mock_storage_cls:
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "orphan"
        mock_storage_cls.return_value = storage_obj
        storage._apply_storage_update({"id": "s1", "status": "orphan"})
        orphaned = mock_storage_cls.update_document_if

    assert storage_obj.asked_with == [True]
    # both are asked; the server leaves the one already deleted alone
    assert [c.args[0] for c in orphaned.call_args_list] == [bin_copy.id, live_below.id]
    for c in orphaned.call_args_list:
        assert c.args[1] == {"status": "orphan"}
        assert c.kwargs["field"] == "status"
        assert c.kwargs["excluding"] == ("deleted",)


def test_orphan_propagation_is_skipped_for_a_healthy_status():
    from isardvdi_change_handler.task_results import storage

    child = MagicMock(status="ready")
    storage_obj = _propagation_storage([child])

    with patch.object(storage, "Storage") as mock_storage_cls:
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "maintenance"
        mock_storage_cls.return_value = storage_obj
        storage._apply_storage_update({"id": "s1", "status": "maintenance"})

    assert storage_obj.asked_with == []
    assert child.status == "ready"


def test_orphan_propagation_fails_domains_behind_a_deleted_row():
    """The disk half and the domain half must reach the same distance. When
    only the disk half walked through already-deleted rows, a disk behind a
    recycle-bin copy was marked ``orphan`` while the desktop on it kept
    reading ``Stopped`` — the half-fix looks worse than no fix, because the
    storage table says broken and the desktop list says startable."""
    from isardvdi_change_handler.task_results import storage

    live = MagicMock(status="ready")
    dom_live = MagicMock()
    storage_obj = MagicMock()
    storage_obj.domains = []
    storage_obj.asked_with = []

    def _dependents(include_deleted=False):
        storage_obj.asked_with.append(("storages", include_deleted))
        return [MagicMock(status="deleted"), live]

    def _domains(include_deleted=False):
        storage_obj.asked_with.append(("domains", include_deleted))
        return [dom_live]

    storage_obj.dependents.side_effect = _dependents
    storage_obj.domains_dependents.side_effect = _domains

    with patch.object(storage, "Storage") as mock_storage_cls:
        mock_storage_cls.exists.return_value = True
        mock_storage_cls.write_reading.return_value = "orphan"
        mock_storage_cls.return_value = storage_obj
        storage._apply_storage_update({"id": "s1", "status": "orphan"})
        orphaned = mock_storage_cls.update_document_if

    assert ("domains", True) in storage_obj.asked_with
    assert ("storages", True) in storage_obj.asked_with
    assert live.id in [c.args[0] for c in orphaned.call_args_list]
    assert dom_live.status == "Failed"


@pytest.mark.asyncio
async def test_update_status_never_upserts_a_row_deleted_meanwhile():
    """The write itself must not be able to create the row, whatever was read before."""
    from isardvdi_change_handler.task_results import storage

    fake_domain_model = MagicMock()
    fake_domain_model.exists.return_value = True
    with patch.object(storage, "_ITEM_CLASS_MAP", {"domain": fake_domain_model}):
        await storage.handle_update_status(
            AsyncMock(), _task(), statuses={"_all": {"Failed": {"domain": ["d1"]}}}
        )
    fake_domain_model.insert_document.assert_not_called()
    fake_domain_model.update_document.assert_called_once_with(
        "d1", {"status": "Failed"}, validate=False
    )


# ---------------------------------------------------------------------------
# storage.handle_storage_update_parent — never writes the parent's status
# ---------------------------------------------------------------------------


def _parent_handler_scenario(
    mock_storage_cls,
    *,
    child_status,
    parent_status,
    backing="/pool/p.qcow2",
    domains=(),
):
    """Wire ``Storage`` so the handler sees a child whose backing resolves to a
    parent row of the given status."""
    child = MagicMock(
        id="child", status=child_status, status_logs=[], pending_actions=None
    )
    child.domains = list(domains)
    setattr(child, "qemu-img-info", {"full-backing-filename": backing})
    parent = MagicMock(id="parent", status=parent_status)
    mock_storage_cls.exists.return_value = True
    mock_storage_cls.return_value = child
    mock_storage_cls.get_by_path.return_value = parent
    return child, parent


def test_storage_update_parent_never_deletes_a_ready_parent_and_flags_the_child():
    """An orphan child must never flip its ready parent to ``deleted`` (on main
    the handler wrote ``backing_storage.status = "deleted"``). And it must not be
    trusted back to ready on the parent's row alone: the child was just measured
    with a chain that did not open, so it is left orphan and flagged
    review_damage, and its domain is not touched."""
    from isardvdi_change_handler.task_results import storage

    dom = MagicMock(status="Failed")
    with patch.object(storage, "Storage") as cls:
        child, parent = _parent_handler_scenario(
            cls, child_status="orphan", parent_status="ready", domains=[dom]
        )
        storage.handle_storage_update_parent(_task(), "child")

    # the whole bug: the parent's status must never be assigned
    assert parent.status == "ready"
    # the child is flagged, not restored — no status write, domain untouched
    doc_id, update = cls.update_document.call_args.args
    assert doc_id == "child"
    assert "status" not in update
    review = update["pending_actions"]["review_damage"]
    assert review["found_by"] == "storage_update_parent"
    assert "did not open" in review["detail"]
    assert dom.status == "Failed"


def test_storage_update_parent_flags_review_when_parent_not_ready():
    """When the backing resolves to a parent that is not ready the orphan child
    stays orphan and is flagged ``pending_actions.review_damage`` — and the
    parent is still never written."""
    from isardvdi_change_handler.task_results import storage

    with patch.object(storage, "Storage") as cls:
        child, parent = _parent_handler_scenario(
            cls, child_status="orphan", parent_status="maintenance"
        )
        storage.handle_storage_update_parent(_task(), "child")

    assert parent.status == "maintenance"
    doc_id, update = cls.update_document.call_args.args
    assert doc_id == "child"
    assert update["pending_actions"]["review_damage"]["found_by"] == (
        "storage_update_parent"
    )
    assert "status" not in update


def _flat_or_backed_child(cls, backing):
    child = MagicMock(id="child", status="ready", status_logs=[], pending_actions=None)
    info = {"full-backing-filename": backing} if backing else {}
    setattr(child, "qemu-img-info", info)
    cls.exists.return_value = True
    cls.return_value = child
    cls.get_by_path.return_value = MagicMock(id="parent", status="ready")
    return child


@pytest.mark.parametrize(
    "backing, disconnected, pruned",
    [
        (None, True, True),
        (None, False, False),
        ("/pool/p.qcow2", True, False),
    ],
)
def test_storage_update_parent_prunes_lineage_only_for_a_disconnect_left_flat(
    backing, disconnected, pruned
):
    from isardvdi_change_handler.task_results import storage

    with (
        patch.object(storage, "Storage") as cls,
        patch.object(storage, "Domain") as domain,
    ):
        child = _flat_or_backed_child(cls, backing)
        storage.handle_storage_update_parent(
            _task(), "child", disconnected=disconnected
        )

    assert child.parent == ("parent" if backing else None)
    assert domain.prune_parents_after_disconnect.called is pruned


def test_storage_update_parent_surfaces_a_prune_failure_for_redelivery():
    from isardvdi_change_handler.task_results import storage

    with (
        patch.object(storage, "Storage") as cls,
        patch.object(storage, "Domain") as domain,
    ):
        child = _flat_or_backed_child(cls, None)
        domain.prune_parents_after_disconnect.side_effect = RuntimeError("db")
        with pytest.raises(RuntimeError):
            storage.handle_storage_update_parent(_task(), "child", disconnected=True)
    assert child.parent is None


def test_storage_update_parent_skips_when_depending_status_not_finished():
    """Mirror of the first guard: nothing is read or written on a failed dep."""
    from isardvdi_change_handler.task_results import storage

    with patch.object(storage, "Storage") as cls:
        storage.handle_storage_update_parent(_task(depending_status="failed"), "child")
    cls.assert_not_called()
    cls.update_document.assert_not_called()


# ---------------------------------------------------------------------------
# storage._apply_storage_update — the orphan cascade return path
# ---------------------------------------------------------------------------


def _orphan_child(cid, backing, status="orphan", domains=()):
    child = MagicMock(id=cid, status=status, status_logs=[], path=f"/pool/{cid}.qcow2")
    child.domains = list(domains)
    child.children = []
    setattr(child, "qemu-img-info", {"full-backing-filename": backing})
    return child


def test_ready_cascade_recovers_orphan_children_whose_backing_resolves():
    """Return path: when a disk goes ready, an orphan child whose backing
    still resolves to it comes back to ready; a child whose backing resolves
    elsewhere is left orphan. Its failed domain stays failed, like any domain a
    disk becoming ready cannot know the failure of. On main the ready branch of
    _apply_storage_update had no return path, so both stayed orphan."""
    from isardvdi_change_handler.task_results import storage

    dom = MagicMock(status="Failed")
    resolving = _orphan_child("c1", "/pool/parent.qcow2", domains=[dom])
    stale = _orphan_child("c2", "/pool/elsewhere.qcow2")
    parent = MagicMock(id="parent", path="/pool/parent.qcow2")
    parent.domains = []
    parent.children = [resolving, stale]

    with patch.object(storage, "Storage") as cls, patch.object(storage, "r") as rdb:
        cls.exists.return_value = True
        cls.return_value = parent
        cls.write_reading.return_value = "ready"
        rdb.table.return_value.get.return_value.update.return_value.run.return_value = {
            "replaced": 1
        }
        storage._apply_storage_update({"id": "parent", "status": "ready"})

    assert [c.args[0] for c in rdb.table.return_value.get.call_args_list] == ["c1"]
    assert dom.status == "Failed"


def test_an_orphan_child_the_conditional_write_skips_is_not_lifted():
    """A child that stopped being orphan meanwhile (e.g. sent to the recycle
    bin) is not moved, and its failed desktop stays failed."""
    from isardvdi_change_handler.task_results import storage

    dom = MagicMock(status="Failed")
    child = _orphan_child("c1", "/pool/parent.qcow2", domains=[dom])
    parent = MagicMock(id="parent", path="/pool/parent.qcow2")
    parent.domains = []
    parent.children = [child]

    with patch.object(storage, "Storage") as cls, patch.object(storage, "r") as rdb:
        cls.exists.return_value = True
        cls.return_value = parent
        cls.write_reading.return_value = "ready"
        rdb.table.return_value.get.return_value.update.return_value.run.return_value = {
            "replaced": 0
        }
        storage._apply_storage_update({"id": "parent", "status": "ready"})

    assert dom.status == "Failed"
