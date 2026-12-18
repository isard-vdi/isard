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

import asyncio
import traceback

from api import admin_router
from api.schemas.admin.reservables import ReservablePlacementUpdateRequest
from api.schemas.common import EmptyResponse, ErrorResponse
from api.services.admin.reservables import AdminReservablesService
from api.services.error import Error
from fastapi import Request
from fastapi.responses import Response

tag = "admin-reservables-placement"


@admin_router.put(
    "/admin/reservables/vgpu/{reservable_id}/placement",
    tags=[tag],
    response_model=EmptyResponse,
    summary="Set the placement strategy of a vGPU reservable",
    description="Updates the placement field of the reservables_vgpus row; an "
    "unknown reservable id is rejected with a 404 rather than a silent no-op.",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_reservable_placement_update(
    request: Request,
    reservable_id: str,
    data: ReservablePlacementUpdateRequest,
):
    try:
        await asyncio.to_thread(
            AdminReservablesService.set_reservable_placement,
            reservable_id,
            data.placement,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set reservable placement",
            traceback.format_exc(),
        )
