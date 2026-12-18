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

"""Maps RQ chain dependent task names to change-handler-side handlers.

The consumer reads ``stream:task-results``, hydrates the matching RQ
:class:`Task`, walks its dependent tree, and for each dependent whose
queue starts with ``core`` calls the handler registered here. Handlers
return ``None`` and may raise — the consumer logs and continues.

Handlers come in two flavours:
- *async* (require :class:`AsyncRedisManager` for SocketIO emits)
- *sync*  (pure rethink writes; the consumer wraps the call in
  :func:`asyncio.to_thread` to keep the event loop healthy).

Each registry entry is ``(handler, is_async)``.
"""

from . import domain, media, storage

ASYNC = True
SYNC = False

HANDLERS = {
    # storage
    "storage_update": (storage.handle_storage_update, ASYNC),
    "storage_update_parent": (storage.handle_storage_update_parent, SYNC),
    "storage_update_pool": (storage.handle_storage_update_pool, ASYNC),
    "storage_update_dict": (storage.handle_storage_update_dict, ASYNC),
    "storage_add": (storage.handle_storage_add, SYNC),
    "storage_delete": (storage.handle_storage_delete, SYNC),
    "convert_discard_destination": (
        storage.handle_convert_discard_destination,
        SYNC,
    ),
    "clear_pending_action": (storage.handle_clear_pending_action, SYNC),
    "dig_holes_result": (storage.handle_dig_holes_result, SYNC),
    "zero_scan_result": (storage.handle_zero_scan_result, SYNC),
    "base_change_prepared": (storage.handle_base_change_prepared, SYNC),
    "base_change_swapped": (storage.handle_base_change_swapped, SYNC),
    "storage_repair_result": (storage.handle_storage_repair_result, ASYNC),
    "storage_repair_size": (storage.handle_storage_repair_size, SYNC),
    "storage_check_result": (storage.handle_storage_check_result, SYNC),
    "update_status": (storage.handle_update_status, ASYNC),
    "release_maintenance": (storage.handle_release_maintenance, SYNC),
    # media
    "media_update": (media.handle_media_update, SYNC),
    "media_download_update_status": (
        media.handle_media_download_update_status,
        SYNC,
    ),
    "recycle_bin_update": (media.handle_recycle_bin_update, SYNC),
    # domain
    "domain_creating_disk": (domain.handle_domain_creating_disk, SYNC),
    "domain_change_storage": (domain.handle_domain_change_storage, SYNC),
    "template_move_failed": (domain.handle_template_move_failed, SYNC),
}
