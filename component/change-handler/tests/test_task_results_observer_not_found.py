# SPDX-License-Identifier: AGPL-3.0-or-later

"""An observer refresh that cannot find the file flags a search, never a deletion (#8797).

When an OBSERVER ``qemu_img_info_backing_chain`` refresh reports ``deleted`` (its
captured path has gone -- typically because the migration moved the disk out from
under it), ``Storage.write_reading`` refuses to delete a live row (see the
_common suite) and returns the row's real status. The change-handler must then
record that the file was not where it looked -- a ``find`` pending action -- and
must NOT mark the disk's desktops ``Failed``.

On ``main`` the change-handler has no such branch: nothing flags ``find``, and the
only reason a ``ready`` row's desktops survive here is that this test already
assumes the fixed ``write_reading`` contract. The production path, with the old
``write_reading``, wrote ``deleted`` and Failed every desktop -- which is the bug.

A NON-observer reading (a real ``find``, an admin check) that reports ``deleted``
still deletes and still Fails, unchanged.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _task(dependencies):
    return SimpleNamespace(
        id="t1", user_id="u1", depending_status="finished", dependencies=dependencies
    )


async def _update(result, *, row_status, observer):
    """Drive a storage_update carrying ``result`` and return the fake Storage
    class plus the disk's domain object, so the test can assert on both."""
    from isardvdi_change_handler.task_results import storage

    dep = SimpleNamespace(task="qemu_img_info_backing_chain", result=result)
    domain_obj = MagicMock(status="Stopped")
    storage_obj = MagicMock(domains=[domain_obj])
    storage_obj.domains_dependents.return_value = []
    storage_obj.dependents.return_value = []
    with (
        patch.object(storage, "Storage") as mock_storage_cls,
        patch.object(storage, "send_status_socket", new=AsyncMock()),
    ):
        mock_storage_cls.exists.return_value = True
        # The post-fix write_reading contract: an observer never deletes a live
        # row, so it hands back the row's real status.
        mock_storage_cls.write_reading.return_value = row_status
        mock_storage_cls.return_value = storage_obj
        await storage.handle_storage_update(
            AsyncMock(), _task([dep]), observer=observer
        )
    return mock_storage_cls, domain_obj


def _find_flags(storage_cls):
    return [
        call
        for call in storage_cls.flag_pending.call_args_list
        if len(call.args) >= 2 and call.args[1] == "find"
    ]


@pytest.mark.asyncio
async def test_an_observer_that_found_no_file_flags_find_and_fails_no_desktop():
    """The bug. The observer reported ``deleted`` but the row survived as
    ``ready``; the change-handler must flag ``find`` and leave the desktop
    Stopped. Fails on ``main``: nothing flags ``find``."""
    storage_cls, domain_obj = await _update(
        {"id": "s1", "status": "deleted"}, row_status="ready", observer=True
    )

    assert _find_flags(storage_cls), "the disk was not flagged for a find"
    assert domain_obj.status == "Stopped", "a desktop was Failed by an observer read"


@pytest.mark.asyncio
async def test_a_non_observer_deletion_still_fails_the_desktops():
    """Control. A real ``find``/check that reports ``deleted`` still deletes and
    still Fails the desktops, and does not flag ``find``. Passes on ``main`` and
    after the fix."""
    storage_cls, domain_obj = await _update(
        {"id": "s1", "status": "deleted"}, row_status="deleted", observer=False
    )

    assert domain_obj.status == "Failed"
    assert not _find_flags(storage_cls), "a genuine deletion should not flag find"
