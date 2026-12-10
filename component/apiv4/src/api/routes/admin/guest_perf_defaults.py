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
from api.schemas.admin.guest_perf_defaults import (
    GuestPerfDefaults,
    GuestPerfDefaultsResponse,
)
from api.schemas.common import ErrorResponse
from api.services.admin.guest_perf_defaults import AdminGuestPerfDefaultsService
from api.services.error import Error
from fastapi import Request
from fastapi.responses import JSONResponse

tag = "admin-guest-perf-defaults"


@admin_router.get(
    "/admin/items/guest-perf-defaults",
    tags=[tag],
    response_model=GuestPerfDefaultsResponse,
    summary="Get install-wide guest performance defaults",
    description="Returns the install-wide default guest libvirt-XML perf "
    "options the engine applies to every desktop at start (per-domain "
    "``xml_options`` overrides these). ``values`` holds all 7 keys, each "
    "``'default'`` when unset; ``spec`` holds the per-key dropdown "
    "``{label, values}`` reused from the per-domain xml_options feature.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_guest_perf_defaults_get(request: Request):
    try:
        result = await asyncio.to_thread(
            AdminGuestPerfDefaultsService.get_guest_perf_defaults
        )
        return JSONResponse(
            content=GuestPerfDefaultsResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get guest performance defaults",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/guest-perf-defaults",
    tags=[tag],
    response_model=GuestPerfDefaults,
    summary="Update install-wide guest performance defaults",
    description="Persists the install-wide default guest libvirt-XML perf "
    "options. The body is validated by the ``GuestPerfDefaults`` model (a "
    "buffered ``disk_cache`` with ``disk_io='native'`` is rejected). Any "
    "subset of the 7 keys may be sent; omitted keys reset to ``'default'``. "
    "Takes effect on the NEXT desktop start.",
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_guest_perf_defaults_set(request: Request, data: GuestPerfDefaults):
    try:
        result = await asyncio.to_thread(
            AdminGuestPerfDefaultsService.set_guest_perf_defaults,
            data.model_dump(mode="json"),
        )
        return JSONResponse(
            content=GuestPerfDefaults(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to update guest performance defaults",
            traceback.format_exc(),
        )
