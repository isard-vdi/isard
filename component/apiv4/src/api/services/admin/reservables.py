#
#   Copyright © 2026 IsardVDI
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

from api.services.error import Error
from isardvdi_common.helpers.api_reservables_placement import ReservablesPlacement
from isardvdi_common.lib.api_admin import ApiAdmin


class AdminReservablesService:

    @staticmethod
    def set_reservable_placement(reservable_id: str, placement: str) -> None:
        # get().update() on a missing row is a silent no-op, so 404 instead of a misleading 204.
        if ApiAdmin.get_table_item("reservables_vgpus", reservable_id) is None:
            raise Error(
                "not_found",
                f"Reservable {reservable_id} not found",
                description_code="reservable_not_found",
            )
        ReservablesPlacement.set_placement(reservable_id, placement)
