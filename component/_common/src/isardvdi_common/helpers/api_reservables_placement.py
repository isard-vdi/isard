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

from rethinkdb import r

from ..connections.rethink_connection_factory import RethinkSharedConnection
from ..lib.api_admin import ApiAdmin


class ReservablesPlacement(RethinkSharedConnection):

    @classmethod
    def set_placement(cls, reservable_id, placement):
        """Set a reservable's placement and clear the admin table-list cache."""
        with cls._rdb_context():
            r.table("reservables_vgpus").get(reservable_id).update(
                {"placement": placement}
            ).run(cls._rdb_connection)
        ApiAdmin.clear_admin_table_list_cache("reservables_vgpus")
