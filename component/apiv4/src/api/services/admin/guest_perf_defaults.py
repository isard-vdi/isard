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

from isardvdi_common.models.config import Config


class AdminGuestPerfDefaultsService:

    @staticmethod
    def get_guest_perf_defaults() -> dict:
        """Persisted guest perf defaults plus the per-key dropdown spec."""
        # Lazy import avoids a routes<->services import cycle.
        from api.routes.admin.domains import _build_xml_options_spec

        return {
            "values": Config.get_guest_perf_defaults(),
            "spec": _build_xml_options_spec({}),
        }

    @staticmethod
    def set_guest_perf_defaults(data: dict) -> dict:
        """Persist the guest perf defaults (validated at the route); next start applies them."""
        return Config.set_guest_perf_defaults(data)
