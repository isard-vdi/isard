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

from isardvdi_common.schemas.shared.hardware import XmlOptions
from pydantic import BaseModel


class GuestPerfDefaults(XmlOptions):
    """Install-wide guest perf defaults; reuses XmlOptions' fields and cache<->io validator."""


class GuestPerfDefaultsSpecItem(BaseModel):
    """A guest-perf option's label and its value list."""

    label: str
    values: list[str]


class GuestPerfDefaultsResponse(BaseModel):
    """Current values plus the per-key dropdown spec."""

    values: GuestPerfDefaults
    spec: dict[str, GuestPerfDefaultsSpecItem]
