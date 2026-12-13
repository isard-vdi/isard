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

"""Media-side task_results handlers ported from core_worker.

``handle_recycle_bin_update`` is the migration of the apiv4-mediated
``recycle_bin_update`` callback into change-handler. It calls
``isardvdi_common.helpers.recycle_bin.RecycleBinHelpers.update_task_status``
directly — the same function the apiv4 endpoint ultimately called
through ``RecycleBinService.update_task``. No HTTP hop, no apiv4
dependency for this transition.
"""

import logging as log

from isardvdi_common.helpers.recycle_bin import Helpers as RecycleBinHelpers
from isardvdi_common.models.media import Media

from . import storage as task_results_storage

# Register Media for storage.handle_update_status dispatch. Done at
# import time so update_status payloads with ``"media": [...]`` resolve
# without storage.py needing to import media.py.
task_results_storage.register_item_class("media", Media)

# statuses a live download chain owns; outside them an abort, delete or newer retry owns the row
_DOWNLOAD_IN_FLIGHT_STATUSES = (
    "Download",
    "DownloadStarting",
    "Downloading",
    "ResetDownloading",
)


def _update_media(media_dict):
    # update, never upsert: a media deleted while downloading must stay deleted
    data = {key: value for key, value in media_dict.items() if key != "id"}
    Media.update_document(media_dict["id"], data, validate=False)


def handle_media_update(task, **media_dict):
    """Port of core_worker.task.media_update.

    Either a direct call with ``media_dict`` (writes once) or an
    indirect call that walks the task's ``check_media_existence`` /
    ``download_url`` dependency results and applies each one.
    """
    if task.depending_status != "finished":
        return
    if media_dict:
        _update_media(media_dict)
        return
    for dependency in task.dependencies:
        if dependency.task in ("check_media_existence", "download_url"):
            # Apply each dependency result directly. Recursing back into
            # ``handle_media_update(task, ...)`` blew the stack
            # (RecursionError) whenever a dependency had an empty result:
            # the call passed no ``media_dict``, fell through to walk
            # ``task.dependencies`` again on the *same* task, and looped.
            # Skip empty (failed/aborted) results — they carry no payload.
            result = dependency.result
            if result:
                _update_media(result)


def _download_had_an_invalid_format(task):
    pending = list(task.dependencies)
    while pending:
        dependency = pending.pop()
        if "DownloadInvalidFormatError" in (dependency.exc_info or ""):
            return True
        pending.extend(dependency.dependencies)
    return False


_REASON_CARRYING_ERRORS = ("DownloadError", "DownloadInvalidFormatError")


def _download_failure_reason(task):
    pending = list(task.dependencies)
    while pending:
        dependency = pending.pop()
        lines = [line for line in (dependency.exc_info or "").splitlines() if line]
        if lines:
            error, _, message = lines[-1].partition(": ")
            if error.rsplit(".", 1)[-1] in _REASON_CARRYING_ERRORS and message:
                return message.strip()[:500]
            # other exceptions may print the whole command line, URL included
            return f"the download task failed ({error.rsplit('.', 1)[-1]})"
        pending.extend(dependency.dependencies)
    return ""


def handle_media_download_update_status(task, media_id):
    """Set media status after a download task chain completes."""
    if task.depending_status == "finished" and Media.update_document_if(
        media_id,
        {"status": "Downloaded", "detail": ""},
        field="status",
        values=_DOWNLOAD_IN_FLIGHT_STATUSES,
    ):
        return
    # an abort in this window wins: curl was killed and the partial file deleted
    Media.update_document_if(
        media_id,
        {
            "status": (
                "DownloadFailedInvalidFormat"
                if _download_had_an_invalid_format(task)
                else "DownloadFailed"
            ),
            "detail": _download_failure_reason(task),
        },
        field="status",
        values=_DOWNLOAD_IN_FLIGHT_STATUSES + ("DownloadAborting",),
    )


def handle_recycle_bin_update(task, **recycle_bin_dict):
    """Port of core_worker.task.recycle_bin_update.

    core_worker walked ``task.dependency.dependency`` to find the
    storage worker task whose status to attribute. In change-handler we
    have the dependent task directly — its ``dependency.dependency``
    walk is the same one core_worker did via
    ``Task(get_current_job().dependency.dependency.id)``.

    Calls :meth:`RecycleBinHelpers.update_task_status` directly rather
    than going through the apiv4 HTTP endpoint that used to wrap it.
    """
    recycle_bin_id = recycle_bin_dict.get("recycle_bin_id")
    if not recycle_bin_id:
        log.warning(
            "task_results.recycle_bin_update: missing recycle_bin_id in payload"
        )
        return
    # core_worker did Task(get_current_job().dependency.dependency.id) to walk
    # two RQ links back to the chain root. change-handler runs *as* the
    # dependent task, so its own first dependency is what was
    # ``dependency.dependency`` from core_worker's POV.
    dependencies = task.dependencies
    if not dependencies:
        log.warning(
            "task_results.recycle_bin_update: task %s has no dependencies",
            task.id,
        )
        return
    root_dependencies = dependencies[0].dependencies
    if not root_dependencies:
        log.warning(
            "task_results.recycle_bin_update: task %s parent has no dependencies",
            task.id,
        )
        return
    root = root_dependencies[0]
    exc_info = root.exc_info or ""
    RecycleBinHelpers.update_task_status(
        {
            "recycle_bin_id": recycle_bin_id,
            "id": root.id,
            "status": root.status,
            "blocked": "BackingInUseError" in exc_info,
            "purge_context_gone": "PurgeContextGoneError" in exc_info,
        }
    )
