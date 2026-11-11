#
#   Copyright © 2025 IsardVDI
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
import json
import traceback
from typing import Literal

from api import admin_router, manager_router
from api.schemas.admin.domains import (
    AdminDomainDetailsResponse,
    AdminDomainHardwareResponse,
    AdminDomainListItem,
    AdminDomainLiveXmlResponse,
    AdminDomainSearchInfoResponse,
    AdminDomainsFieldResponse,
    AdminDomainStatusItem,
    AdminDomainStorageItem,
    AdminDomainStoragePathData,
    AdminDomainStoragePathResponse,
    AdminDomainTemplateTreeItem,
    AdminDomainViewerDataResponse,
    AdminDomainXmlCapabilitiesResponse,
    AdminDomainXmlData,
    AdminDomainXmlOptionsData,
    AdminDomainXmlParseData,
    AdminDomainXmlResponse,
    AdminDomainXmlSectionsGetResponse,
    AdminDomainXmlSectionsParseResponse,
    AdminDomainXmlSectionsSaveData,
    AdminDomainXmlSectionsSaveResponse,
    AdminFindStoragesByStatusResponse,
    AdminListDomainsData,
    AdminMultipleActionsData,
    AdminTemplateTreeNode,
    AdminVirtInstallSaveAsData,
    AdminVirtInstallSaveResponse,
    AdminVirtInstallXmlSectionsSaveData,
    AdminVirtInstallXmlSectionsSaveResponse,
    DesktopLogRow,
    DesktopLogsViewRow,
    DomainFilterFieldEnum,
    LogsDataTablesRequest,
    LogsDataTablesResponse,
    LogsRetentionConfigResponse,
    UserLogRow,
    UserLogsViewRow,
)
from api.schemas.common import ErrorResponse
from api.services.admin.domains import AdminDomainsService
from api.services.error import Error
from fastapi import BackgroundTasks, Path, Request
from fastapi.responses import JSONResponse, Response
from isardvdi_common.schemas.domains import DomainKindEnum
from pydantic import ValidationError

tag = "admin_domains"


_XML_OPTIONS_LABELS = {
    "disk_cache": "Disk cache",
    "disk_io": "Disk I/O engine",
    "disk_discard": "Disk discard",
    "memballoon_model": "Memory balloon",
    "cpu_mode": "CPU mode",
    "cpu_migratable": "CPU migratable",
}


def _xml_option_values(key: str) -> list[str]:
    """Canonical value list of an XML option, from its field annotation."""
    from typing import get_args

    annotation = AdminDomainXmlOptionsData.model_fields[key].annotation
    return list(get_args(annotation))


def _build_xml_options_spec(caps: dict) -> dict:
    """xml_options_spec; cpu_mode is narrowed to the hypervisor's modes."""
    reported = caps.get("cpu_modes") if isinstance(caps, dict) else None
    spec = {}
    for key, label in _XML_OPTIONS_LABELS.items():
        values = _xml_option_values(key)
        if key == "cpu_mode" and reported:
            allowed = set(reported)
            values = ["default"] + [
                value for value in values if value != "default" and value in allowed
            ]
        spec[key] = {"label": label, "values": values}
    return spec


# ══════════════════════════════════════════════════════════════════════════
#  List Domains (desktops & templates)
# ══════════════════════════════════════════════════════════════════════════


@manager_router.post(
    "/admin/items/domains",
    tags=[tag],
    response_model=list[AdminDomainListItem],
    summary="List domains",
    description="List desktops or templates with optional category filter. "
    "Managers are scoped to their own category.",
    responses={
        200: {"description": "Domains list retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_list_domains(request: Request, data: AdminListDomainsData):
    try:
        if data.domain_ids:
            result = await asyncio.to_thread(
                AdminDomainsService.get_domains_by_ids,
                request.token_payload,
                data.domain_ids,
            )
        elif data.kind == "desktop":
            filters = {
                field: value
                for field, value in {
                    "status": data.status,
                    "group": data.group,
                    "user": data.user,
                    "hyp_started": data.hyp_started,
                    "server": data.server,
                    "name": data.name,
                }.items()
                if value is not None
            }
            negated = {
                field
                for field, operator in (data.operators or {}).items()
                if operator == "is-not" and field in filters
            }
            result = await asyncio.to_thread(
                AdminDomainsService.list_desktops,
                request.token_payload,
                data.categories,
                filters,
                negated,
            )
        else:
            result = await asyncio.to_thread(
                AdminDomainsService.list_templates, request.token_payload
            )
        return JSONResponse(
            content=[
                AdminDomainListItem(**item).model_dump(mode="json")
                for item in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to list domains",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Details
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/item/domain/{domain_id}/details",
    tags=[tag],
    response_model=AdminDomainDetailsResponse,
    summary="Get domain details",
    description="Returns detailed data for a specific domain.",
    responses={
        200: {"description": "Domain details retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_details(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_details, request.token_payload, domain_id
        )
        return JSONResponse(
            content=AdminDomainDetailsResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain details",
            traceback.format_exc(),
        )


@manager_router.get(
    "/admin/item/domain/{domain_id}/viewer_data",
    tags=[tag],
    response_model=AdminDomainViewerDataResponse,
    summary="Get domain viewer data",
    description="Returns viewer connection data for a domain.",
    responses={
        200: {"description": "Domain viewer data retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_viewer_data(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_viewer_data, request.token_payload, domain_id
        )
        return JSONResponse(
            content=AdminDomainViewerDataResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain viewer data",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domains by Status
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/item/domains_status/{status}",
    tags=[tag],
    response_model=list[AdminDomainStatusItem],
    summary="Get domains by status",
    description="Returns domains matching a given status. "
    "Supports 'delete_pending' and other status values.",
    responses={
        200: {"description": "Domains by status retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domains_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domains_by_status, request.token_payload, status
        )
        return JSONResponse(
            content=[
                AdminDomainStatusItem(**item).model_dump(mode="json")
                for item in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domains by status",
            traceback.format_exc(),
        )


@manager_router.put(
    "/admin/items/domains/status/{status}/find_storages",
    tags=[tag],
    response_model=AdminFindStoragesByStatusResponse,
    summary="Enqueue find tasks for storages of domains in a given status",
    description=(
        "Scans every ``desktop`` domain with the given status, collects "
        "their storage ids and enqueues a ``find`` task for each. "
        "``@is_admin_or_manager`` — managers are scoped to their own "
        "category via the ``kind_status_category`` secondary index."
    ),
    responses={
        500: {"model": ErrorResponse},
    },
)
async def admin_find_storages_by_domain_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.find_storages_by_domain_status,
            request.token_payload,
            status,
        )
        return JSONResponse(
            content=AdminFindStoragesByStatusResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to enqueue find tasks for domain storages",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Storage
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/item/domain/storage/{domain_id}",
    tags=[tag],
    response_model=list[AdminDomainStorageItem],
    summary="Get domain storage",
    description="Returns storage information for a domain.",
    responses={
        200: {"description": "Domain storage info retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_storage(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_storage, request.token_payload, domain_id
        )
        return JSONResponse(
            content=[
                AdminDomainStorageItem(**item).model_dump(mode="json")
                for item in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain storage",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain XML
# ══════════════════════════════════════════════════════════════════════════


@admin_router.get(
    "/admin/item/domain/{domain_id}/xml",
    tags=[tag],
    response_model=AdminDomainXmlResponse,
    summary="Get domain XML",
    description="Returns the XML configuration for a domain.",
    responses={
        200: {"description": "Domain XML retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_xml_get(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(AdminDomainsService.get_domain_xml, domain_id)
        return JSONResponse(
            content=AdminDomainXmlResponse(
                xml=result if isinstance(result, str) else None
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain XML",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/domain/{domain_id}/xml",
    tags=[tag],
    response_model=AdminDomainXmlResponse,
    summary="Update domain XML",
    description="Updates the XML configuration for a domain and returns the updated XML.",
    responses={
        200: {"description": "Domain XML updated"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_xml_update(
    request: Request, domain_id: str, data: AdminDomainXmlData
):
    try:
        request_data = data.model_dump(exclude_none=True)
        result = await asyncio.to_thread(
            AdminDomainsService.update_domain_xml, domain_id, request_data
        )
        return JSONResponse(
            content=AdminDomainXmlResponse(
                xml=result if isinstance(result, str) else None
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to update domain XML",
            traceback.format_exc(),
        )


@admin_router.get(
    "/admin/item/domain/{domain_id}/live_xml",
    tags=[tag],
    response_model=AdminDomainLiveXmlResponse,
    response_model_exclude_none=True,
    summary="Get a started desktop's live libvirt XML",
    description=(
        "Live libvirt XML (incl. secrets) of a started desktop, from engine "
        "RAM. Proxies to the engine's internal API; the XML is never stored "
        "in the DB. 409 when the desktop is not running; 404 when the live "
        "XML was not captured (restart the desktop to capture)."
    ),
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
        504: {"model": ErrorResponse},
    },
)
async def admin_domain_live_xml(request: Request, domain_id: str):
    try:
        return await asyncio.to_thread(
            AdminDomainsService.get_domain_live_xml, domain_id
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get live XML",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Template Tree
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/items/desktops/tree_list/{template_id}",
    tags=[tag],
    response_model=list[AdminTemplateTreeNode],
    summary="Get template tree list",
    description="Returns the template tree list for a given template.",
    responses={
        200: {"description": "Template tree list retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_desktops_tree_list(request: Request, template_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_template_tree_list,
            request.token_payload,
            template_id,
        )
        return JSONResponse(
            content=[
                AdminTemplateTreeNode(**item).model_dump(mode="json")
                for item in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get template tree list",
            traceback.format_exc(),
        )


@manager_router.get(
    "/admin/item/domain/template_tree/{desktop_id}",
    tags=[tag],
    response_model=list[AdminDomainTemplateTreeItem],
    summary="Get domain template tree",
    description="Returns the template ancestry tree for a domain.",
    responses={
        200: {"description": "Domain template tree retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_template_tree(request: Request, desktop_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_template_tree,
            request.token_payload,
            desktop_id,
        )
        return JSONResponse(
            content=[
                AdminDomainTemplateTreeItem(**item).model_dump(mode="json")
                for item in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain template tree",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Multiple Actions
# ══════════════════════════════════════════════════════════════════════════


@manager_router.post(
    "/admin/items/multiple_actions",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Perform multiple domain actions",
    description="Perform bulk actions (start, stop, delete, etc.) on multiple domains.",
    responses={
        204: {"description": "Actions performed"},
        500: {"model": ErrorResponse},
    },
)
async def admin_multiple_actions(
    request: Request,
    data: AdminMultipleActionsData,
    background_tasks: BackgroundTasks,
):
    try:
        await asyncio.to_thread(
            AdminDomainsService.multiple_actions,
            request.token_payload,
            data.action,
            data.ids,
            background_tasks,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to perform multiple actions",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Template Delete
# ══════════════════════════════════════════════════════════════════════════


@manager_router.delete(
    "/admin/item/templates/delete/{template_id}",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Delete a template",
    description="Deletes a template by ID, moving it to recycle bin.",
    responses={
        204: {"description": "Template deleted"},
        500: {"model": ErrorResponse},
    },
)
async def admin_template_delete(request: Request, template_id: str):
    try:
        await asyncio.to_thread(
            AdminDomainsService.delete_template, request.token_payload, template_id
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete template",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Name Search (typeahead)
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/items/domains/name/{kind}/search",
    tags=[tag],
    response_model=AdminDomainsFieldResponse,
    summary="Search domain names",
    description="Returns up to a few dozen distinct domain names matching the "
    "search term, for type-ahead filtering without loading every name.",
    responses={
        200: {"description": "Matching domain names retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domains_name_search(
    request: Request, kind: DomainKindEnum, q: str = ""
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.search_domains_names,
            request.token_payload,
            kind.value,
            q,
        )
        return JSONResponse(
            content=AdminDomainsFieldResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to search domain names",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Fields
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/items/domains/{field}/{kind}",
    tags=[tag],
    response_model=AdminDomainsFieldResponse,
    summary="Get domain field values",
    description="Returns distinct values for a specific field across domains of a given kind.",
    responses={
        200: {"description": "Domain field values retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domains_field(
    request: Request, field: DomainFilterFieldEnum, kind: DomainKindEnum
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domains_field,
            request.token_payload,
            field.value,
            kind.value,
        )
        return JSONResponse(
            content=AdminDomainsFieldResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain field values",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Hardware
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/item/domain/hardware/{domain_id}",
    tags=[tag],
    response_model=AdminDomainHardwareResponse,
    summary="Get domain hardware",
    description="Returns hardware details for a domain.",
    responses={
        200: {"description": "Domain hardware retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_hardware(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_hardware, request.token_payload, domain_id
        )
        return JSONResponse(
            content=AdminDomainHardwareResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain hardware",
            traceback.format_exc(),
        )


@admin_router.get(
    "/admin/item/domain/{domain_id}/xml_options",
    tags=[tag],
    response_model=AdminDomainXmlOptionsData,
    summary="Get domain XML performance options",
    description=(
        "Returns the per-domain libvirt-XML performance overrides "
        "(disk cache/io/discard, memballoon, cpu mode/migratable). "
        "Every key defaults to ``default`` (unset) when the "
        "domain has no stored override. Applied on the NEXT desktop start."
    ),
    responses={
        200: {"description": "Domain XML options retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_xml_options_get(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_xml_options,
            request.token_payload,
            domain_id,
        )
        return JSONResponse(
            content=AdminDomainXmlOptionsData(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain XML options",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/domain/{domain_id}/xml_options",
    tags=[tag],
    response_model=AdminDomainXmlOptionsData,
    summary="Set domain XML performance options",
    description=(
        "Persists the per-domain libvirt-XML performance overrides under "
        "``create_dict.hardware.xml_options``. The body is validated by the "
        "``AdminDomainXmlOptionsData`` model (a buffered disk_cache with "
        "disk_io='native' is rejected). Keys reset to ``default`` disappear "
        "from storage. Takes effect on the NEXT desktop start."
    ),
    responses={
        200: {"description": "Domain XML options saved"},
        422: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_xml_options_set(
    request: Request, domain_id: str, data: AdminDomainXmlOptionsData
):
    try:
        options = data.model_dump(mode="json")
        await asyncio.to_thread(
            AdminDomainsService.set_domain_xml_options,
            request.token_payload,
            domain_id,
            options,
        )
        return JSONResponse(
            content=AdminDomainXmlOptionsData(**options).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set domain XML options",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Bulk Status Changes
# ══════════════════════════════════════════════════════════════════════════


@admin_router.put(
    "/admin/items/desktops/{current_status}/{target_status}",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Change desktop status in bulk",
    description="Changes the status of all desktops matching the current status "
    "to the target status.",
    responses={
        204: {"description": "Status changed"},
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_desktops_status(
    request: Request, current_status: str, target_status: str
):
    try:
        await asyncio.to_thread(
            AdminDomainsService.change_desktops_status, current_status, target_status
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to change desktop status",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/items/desktops/category/{category}/status/{current_status}/{target_status}",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Change desktop status by category",
    description="Changes the status of desktops in a specific category matching "
    "the current status to the target status.",
    responses={
        204: {"description": "Status changed"},
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_desktops_status_category(
    request: Request, category: str, current_status: str, target_status: str
):
    try:
        await asyncio.to_thread(
            AdminDomainsService.change_desktops_status_category,
            category,
            current_status,
            target_status,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to change desktop status by category",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Storage Path
# ══════════════════════════════════════════════════════════════════════════


@admin_router.put(
    "/admin/item/domain/{domain_id}/storage_path",
    tags=[tag],
    response_model=AdminDomainStoragePathResponse,
    summary="Update domain storage path",
    description="Updates the storage path of a domain, replacing all occurrences "
    "of the old path with the new path.",
    responses={
        200: {"description": "Storage path updated"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_storage_path(
    request: Request, domain_id: str, data: AdminDomainStoragePathData
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.update_domain_storage_path,
            domain_id,
            data.old_path,
            data.new_path,
        )
        return JSONResponse(
            content=AdminDomainStoragePathResponse(
                id=(result or {}).get("id", domain_id)
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to update domain storage path",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Domain Search Info
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/item/domain/search-info/{domain_id}",
    tags=[tag],
    response_model=AdminDomainSearchInfoResponse,
    summary="Get domain search info",
    description="Returns domain info enriched with owner data for search results.",
    responses={
        200: {"description": "Domain search info retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_search_info(request: Request, domain_id: str):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.get_domain_search_info, request.token_payload, domain_id
        )
        return JSONResponse(
            content=AdminDomainSearchInfoResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get domain search info",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Logs Desktops Query
# ══════════════════════════════════════════════════════════════════════════


@manager_router.post(
    "/admin/items/logs_desktops",
    tags=[tag],
    response_model=LogsDataTablesResponse[DesktopLogRow],
    summary="Query desktop logs (raw)",
    description="Query desktop logs with DataTables-style parameters. "
    "Returns raw log data. Managers see their own category only.",
    responses={
        200: {"description": "Desktop logs retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_raw(request: Request, body: LogsDataTablesRequest):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.query_logs_desktops,
            body.model_dump(exclude_none=True),
            view="raw",
            payload=request.token_payload,
        )
        return JSONResponse(
            content=LogsDataTablesResponse[DesktopLogRow](
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to query desktop logs",
            traceback.format_exc(),
        )


@manager_router.post(
    "/admin/items/logs_desktops/{view}",
    tags=[tag],
    response_model=LogsDataTablesResponse[DesktopLogsViewRow],
    summary="Query desktop logs (grouped)",
    description="Query desktop logs with DataTables-style parameters. "
    "Supports views: 'raw', 'desktop_grouping', 'category_grouping'. "
    "Managers see their own category only.",
    responses={
        200: {"description": "Desktop logs retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_view(
    request: Request, body: LogsDataTablesRequest, view: str = "raw"
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.query_logs_desktops,
            body.model_dump(exclude_none=True),
            view=view,
            payload=request.token_payload,
        )
        return JSONResponse(
            content=LogsDataTablesResponse[DesktopLogsViewRow](
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to query desktop logs",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Logs Users Query
# ══════════════════════════════════════════════════════════════════════════


@manager_router.post(
    "/admin/items/logs_users",
    tags=[tag],
    response_model=LogsDataTablesResponse[UserLogRow],
    summary="Query user logs (raw)",
    description="Query user logs with DataTables-style parameters. "
    "Returns raw log data. Managers see their own category only.",
    responses={
        200: {"description": "User logs retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_raw(request: Request, body: LogsDataTablesRequest):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.query_logs_users,
            body.model_dump(exclude_none=True),
            view="raw",
            payload=request.token_payload,
        )
        return JSONResponse(
            content=LogsDataTablesResponse[UserLogRow](
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to query user logs",
            traceback.format_exc(),
        )


@manager_router.post(
    "/admin/items/logs_users/{view}",
    tags=[tag],
    response_model=LogsDataTablesResponse[UserLogsViewRow],
    summary="Query user logs (grouped)",
    description="Query user logs with DataTables-style parameters. "
    "Supports views: 'raw', 'user_grouping', 'category_grouping'. "
    "Managers see their own category only.",
    responses={
        200: {"description": "User logs retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_view(
    request: Request, body: LogsDataTablesRequest, view: str = "raw"
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.query_logs_users,
            body.model_dump(exclude_none=True),
            view=view,
            payload=request.token_payload,
        )
        return JSONResponse(
            content=LogsDataTablesResponse[UserLogsViewRow](
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to query user logs",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Logs REST List endpoints (JSON GET — simpler than DataTables POST)
# ══════════════════════════════════════════════════════════════════════════


@manager_router.get(
    "/admin/items/logs_desktops/list",
    tags=[tag],
    response_model=list[DesktopLogRow],
    summary="List desktop logs (JSON)",
    description="Simple JSON list of desktop logs with optional filters.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_logs_desktops_list(
    request: Request,
    start_date: str = None,
    end_date: str = None,
    limit: int = 100,
    offset: int = 0,
    desktop_id: str = None,
    user_id: str = None,
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.list_desktop_logs,
            request.token_payload,
            start_date,
            end_date,
            limit,
            offset,
            desktop_id,
            user_id,
        )
        return JSONResponse(
            content=[
                DesktopLogRow(**row).model_dump(mode="json") for row in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to list desktop logs",
            traceback.format_exc(),
        )


@manager_router.get(
    "/admin/items/logs_users/list",
    tags=[tag],
    response_model=list[UserLogRow],
    summary="List user logs (JSON)",
    description="Simple JSON list of user logs with optional filters.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_logs_users_list(
    request: Request,
    start_date: str = None,
    end_date: str = None,
    limit: int = 100,
    offset: int = 0,
    user_id: str = None,
    group_id: str = None,
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.list_user_logs,
            request.token_payload,
            start_date,
            end_date,
            limit,
            offset,
            user_id,
            group_id,
        )
        return JSONResponse(
            content=[
                UserLogRow(**row).model_dump(mode="json") for row in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to list user logs",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Logs Desktops Config
# ══════════════════════════════════════════════════════════════════════════


@admin_router.get(
    "/admin/item/logs_desktops/config/old_entries",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Get desktop logs old entries config",
    description="Returns the configuration for desktop logs old entries management.",
    responses={
        200: {"description": "Config retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_config(request: Request):
    try:
        result = await asyncio.to_thread(AdminDomainsService.get_logs_desktops_config)
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get desktop logs config",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/logs_desktops/config/old_entries/max_time/{max_time}",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Set desktop logs max time",
    description="Sets the maximum time (in hours) for desktop logs old entries. "
    "Minimum value is 24 hours.",
    responses={
        200: {"description": "Max time updated"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_max_time(request: Request, max_time: int):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.set_logs_desktops_max_time, max_time
        )
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set desktop logs max time",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/logs_desktops/config/old_entries/action/{action}",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Set desktop logs old entries action",
    description="Sets the action for desktop logs old entries. "
    'Valid values: "delete", "none".',
    responses={
        200: {"description": "Action updated"},
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_action(
    request: Request, action: Literal["delete", "none"]
):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.set_logs_desktops_action, action
        )
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set desktop logs action",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/items/logs_desktops/old_entries/delete",
    tags=[tag],
    response_model=int,
    summary="Delete old desktop logs",
    description="Deletes desktop logs older than the configured max time. "
    "Runs asynchronously and returns the count of logs to delete.",
    responses={
        200: {"description": "Delete initiated, returns count"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_delete(
    request: Request, background_tasks: BackgroundTasks
):
    try:
        count = await asyncio.to_thread(
            AdminDomainsService.delete_old_desktop_logs, background_tasks
        )
        return JSONResponse(content=count or 0, status_code=200)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete old desktop logs",
            traceback.format_exc(),
        )


@admin_router.delete(
    "/admin/items/logs_desktops/old_entries/delete/all",
    tags=[tag],
    response_model=int,
    summary="Delete all desktop logs",
    description="Deletes all desktop logs regardless of age. "
    "Runs asynchronously and returns the count of logs to delete.",
    responses={
        200: {"description": "Delete initiated, returns count"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_desktops_delete_all(
    request: Request, background_tasks: BackgroundTasks
):
    try:
        count = await asyncio.to_thread(
            AdminDomainsService.delete_all_desktop_logs, background_tasks
        )
        return JSONResponse(content=count or 0, status_code=200)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete all desktop logs",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  Logs Users
# ══════════════════════════════════════════════════════════════════════════


@admin_router.get(
    "/admin/item/logs_users/config/old_entries",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Get user logs old entries config",
    description="Returns the configuration for user logs old entries management.",
    responses={
        200: {"description": "Config retrieved"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_config(request: Request):
    try:
        result = await asyncio.to_thread(AdminDomainsService.get_logs_users_config)
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get user logs config",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/logs_users/config/old_entries/max_time/{max_time}",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Set user logs max time",
    description="Sets the maximum time (in hours) for user logs old entries. "
    "Minimum value is 24 hours.",
    responses={
        200: {"description": "Max time updated"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_max_time(request: Request, max_time: int):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.set_logs_users_max_time, max_time
        )
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set user logs max time",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/logs_users/config/old_entries/action/{action}",
    tags=[tag],
    response_model=LogsRetentionConfigResponse,
    summary="Set user logs old entries action",
    description="Sets the action for user logs old entries. "
    'Valid values: "delete", "none".',
    responses={
        200: {"description": "Action updated"},
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_action(request: Request, action: Literal["delete", "none"]):
    try:
        result = await asyncio.to_thread(
            AdminDomainsService.set_logs_users_action, action
        )
        return JSONResponse(
            content=LogsRetentionConfigResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set user logs action",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/items/logs_users/old_entries/delete",
    tags=[tag],
    response_model=int,
    summary="Delete old user logs",
    description="Deletes user logs older than the configured max time. "
    "Runs asynchronously and returns the count of logs to delete.",
    responses={
        200: {"description": "Delete initiated, returns count"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_delete(request: Request, background_tasks: BackgroundTasks):
    try:
        count = await asyncio.to_thread(
            AdminDomainsService.delete_old_user_logs, background_tasks
        )
        return JSONResponse(content=count or 0, status_code=200)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete old user logs",
            traceback.format_exc(),
        )


@admin_router.delete(
    "/admin/items/logs_users/old_entries/delete/all",
    tags=[tag],
    response_model=int,
    summary="Delete all user logs",
    description="Deletes all user logs regardless of age. "
    "Runs asynchronously and returns the count of logs to delete.",
    responses={
        200: {"description": "Delete initiated, returns count"},
        500: {"model": ErrorResponse},
    },
)
async def admin_logs_users_delete_all(
    request: Request, background_tasks: BackgroundTasks
):
    try:
        count = await asyncio.to_thread(
            AdminDomainsService.delete_all_user_logs, background_tasks
        )
        return JSONResponse(content=count or 0, status_code=200)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete all user logs",
            traceback.format_exc(),
        )


# ══════════════════════════════════════════════════════════════════════════
#  XML Sections Editor
# ══════════════════════════════════════════════════════════════════════════


@admin_router.get(
    "/admin/item/domains/xml_capabilities",
    tags=[tag],
    response_model=AdminDomainXmlCapabilitiesResponse,
    summary="Get XML capabilities",
    description="Returns libvirt domain XML capabilities and section definitions.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_domain_xml_capabilities(request: Request):
    try:
        from api.services.xml_sections import get_domain_capabilities

        caps = get_domain_capabilities()
        caps = dict(caps) if isinstance(caps, dict) else {}
        caps["xml_options_spec"] = _build_xml_options_spec(caps)
        return JSONResponse(
            content=AdminDomainXmlCapabilitiesResponse(root=caps).model_dump(
                mode="json"
            ),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get XML capabilities",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/domains/xml_sections/parse",
    tags=[tag],
    response_model=AdminDomainXmlSectionsParseResponse,
    summary="Parse raw XML into sections",
    description="Split raw XML into editable sections without a saved domain.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_domain_xml_sections_parse(
    request: Request, data: AdminDomainXmlParseData
):
    try:
        from api.services.xml_sections import split_xml_sections

        xml_str = data.xml
        if not xml_str.strip():
            raise await Error.create(
                request, "bad_request", "Missing or invalid 'xml' field"
            )
        sections = split_xml_sections(xml_str, [])
        return JSONResponse(
            content=AdminDomainXmlSectionsParseResponse(sections=sections).model_dump(
                mode="json"
            ),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to parse XML sections",
            traceback.format_exc(),
        )


@admin_router.get(
    "/admin/item/domains/xml_sections/{domain_id}",
    tags=[tag],
    response_model=AdminDomainXmlSectionsGetResponse,
    summary="Get domain XML sections",
    description="Split a domain's XML into editable sections.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_domain_xml_sections_get(request: Request, domain_id: str):
    try:
        from api.services.xml_sections import split_xml_sections

        domain = await asyncio.to_thread(
            AdminDomainsService.get_domain_xml_and_protected, domain_id
        )
        sections = split_xml_sections(domain["xml"], domain["protected"])
        return JSONResponse(
            content=AdminDomainXmlSectionsGetResponse(
                sections=sections,
                xml_full=domain["xml"],
                xml_protected_sections=domain["protected"],
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get XML sections",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/domains/xml_sections/{domain_id}",
    tags=[tag],
    response_model=AdminDomainXmlSectionsSaveResponse,
    summary="Save domain XML sections",
    description="Merge edited XML sections back into the domain's full XML.",
    responses={500: {"model": ErrorResponse}},
)
async def admin_domain_xml_sections_save(
    request: Request, domain_id: str, data: AdminDomainXmlSectionsSaveData
):
    try:
        new_xml = await asyncio.to_thread(
            AdminDomainsService.apply_xml_section_edits,
            domain_id,
            data.sections,
            data.protected_sections,
            data.raw_xml,
        )
        return JSONResponse(
            content=AdminDomainXmlSectionsSaveResponse(xml=new_xml).model_dump(
                mode="json"
            ),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to save XML sections",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/domains/xml_sections/{domain_id}/save_virt_install",
    tags=[tag],
    response_model=AdminVirtInstallSaveResponse,
    summary="Save domain XML sections as a new virt_install template",
    description=(
        "Merges the edited XML sections into the domain's full XML, "
        "generalises disk paths / UUIDs / runtime attributes, derives "
        "``www``/``icon``/``vers`` metadata from the libosinfo tag, and "
        "inserts a new ``virt_install`` row with a slug-of-name id."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_domain_xml_sections_save_as_virt_install(
    request: Request, domain_id: str, data: AdminVirtInstallSaveAsData
):
    try:
        from api.services.xml_sections import save_as_virt_install

        record = save_as_virt_install(domain_id, data.sections, data.name)
        return JSONResponse(
            content=AdminVirtInstallSaveResponse(
                id=record["id"], name=record["name"]
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to save XML sections as virt_install",
            traceback.format_exc(),
        )


@admin_router.get(
    "/admin/item/virt_install/xml_sections/{virt_id}",
    tags=[tag],
    response_model=AdminDomainXmlSectionsGetResponse,
    summary="Get virt_install XML sections",
    description=(
        "Split a ``virt_install`` template's XML into editable sections "
        "for the admin XML sections editor."
    ),
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_virt_install_xml_sections_get(request: Request, virt_id: str):
    try:
        from api.services.xml_sections import get_virt_install_xml_sections

        result = get_virt_install_xml_sections(virt_id)
        return JSONResponse(
            content=AdminDomainXmlSectionsGetResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get virt_install XML sections",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/item/virt_install/xml_sections/{virt_id}",
    tags=[tag],
    response_model=AdminVirtInstallXmlSectionsSaveResponse,
    summary="Save virt_install XML sections",
    description=(
        "Merge edited sections back into a ``virt_install`` template's full XML."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def admin_virt_install_xml_sections_save(
    request: Request, virt_id: str, data: AdminVirtInstallXmlSectionsSaveData
):
    try:
        from api.services.xml_sections import save_virt_install_xml_sections

        result = save_virt_install_xml_sections(virt_id, data.sections)
        return JSONResponse(
            content=AdminVirtInstallXmlSectionsSaveResponse(
                **(result if isinstance(result, dict) else {})
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to save virt_install XML sections",
            traceback.format_exc(),
        )
