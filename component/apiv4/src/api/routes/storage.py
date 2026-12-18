#
#   Copyright © 2025 Naomi Hidalgo Piñar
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

from api import admin_router, advanced_router, manager_router, token_router
from api.schemas.common import (
    DeleteResponse,
    EmptyResponse,
    ErrorResponse,
    SimpleResponse,
)
from api.schemas.storage import (
    Qcow2GeometryResponse,
    StorageBaseChangeApplyResponse,
    StorageBatchAcceptedResponse,
    StorageBatchIdsRequest,
    StorageBatchResponse,
    StorageConvertRequest,
    StorageConvertResponse,
    StorageCreateRequest,
    StorageCreateResponse,
    StorageDerivativesResponse,
    StorageDetailResponse,
    StorageDigHolesBatchRequest,
    StorageDigHolesBatchResponse,
    StorageItem,
    StorageMaintenanceRequest,
    StorageMoveByPathRequest,
    StoragePathRequest,
    StorageReadyResponse,
    StorageRecreateRequest,
    StorageRsyncToPathRequest,
    StorageRsyncToStoragePoolRequest,
    StorageStatusesResponse,
    StorageSweepConfigRequest,
    StorageSweepConfigResponse,
    StorageSweepRunRequest,
    StorageSweepRunResponse,
    StoragesWithUuidEntry,
    StorageVirtWinRegRequest,
    TaskIdResponse,
)
from api.schemas.tasks import OwnerTaskItem
from api.services.error import Error
from api.services.storage import StorageService
from fastapi import Request
from fastapi.responses import JSONResponse, Response

tag = "storage"


# ── STATUS MANAGEMENT (admin_router) ──────────────────────────────────


@admin_router.put(
    "/item/storage/{storage_id}/status/maintenance",
    tags=[tag],
    response_model=SimpleResponse,
    summary="Set storage to maintenance status",
    description="Sets a storage item to maintenance status.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def set_storage_maintenance(
    request: Request,
    storage_id: str,
    body: StorageMaintenanceRequest,
):
    try:
        result_id = await asyncio.to_thread(
            StorageService.set_maintenance,
            request.token_payload,
            storage_id,
            body.action,
        )
        return JSONResponse(
            content=SimpleResponse(id=result_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set storage to maintenance",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/status/ready",
    tags=[tag],
    response_model=SimpleResponse,
    summary="Set storage to ready status",
    description="Sets a storage item to ready status.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def set_storage_ready(request: Request, storage_id: str):
    try:
        result_id = await asyncio.to_thread(
            StorageService.set_ready, request.token_payload, storage_id
        )
        return JSONResponse(
            content=SimpleResponse(id=result_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set storage to ready",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/status",
    tags=[tag],
    response_model=StorageBatchResponse,
    summary="Batch check backing chain",
    description="Check backing chain for a batch of storages by their IDs; returns a result per disk (its task, or why it was refused).",
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def batch_check_backing_chain(
    request: Request,
    body: StorageBatchIdsRequest,
):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_check_backing_chain, request.token_payload, body.ids
        )
        return JSONResponse(
            content=StorageBatchResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch check backing chain",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/status/{status}",
    tags=[tag],
    response_model=StorageBatchAcceptedResponse,
    status_code=202,
    summary="Batch check backing chain by status",
    description=(
        "Answers at once with how many disks have the given status, then checks their backing chains "
        "in the background; a notice to the admin says how many were queued and "
        "why any was refused."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def batch_check_backing_chain_by_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_check_backing_chain_by_status,
            request.token_payload,
            status,
        )
        return JSONResponse(
            content=StorageBatchAcceptedResponse(**result).model_dump(mode="json"),
            status_code=202,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch check backing chain by status",
            traceback.format_exc(),
        )


# ── CRUD ──────────────────────────────────────────────────────────────


@token_router.get(
    "/item/storage/{storage_id}",
    tags=[tag],
    response_model=StorageDetailResponse,
    summary="Get storage details",
    description="Returns details of a storage item.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage(request: Request, storage_id: str):
    try:
        storage = await asyncio.to_thread(
            StorageService.get_storage_detail, request.token_payload, storage_id
        )
        # TODO*: This endpoint calls a function that does not exsist
        return JSONResponse(
            content=StorageDetailResponse(**(storage or {})).model_dump(
                mode="json", by_alias=True
            ),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storage",
            traceback.format_exc(),
        )


@token_router.get(
    "/item/storage/{storage_id}/tasks",
    tags=[tag],
    response_model=list[OwnerTaskItem],
    summary="Get the tasks a storage has had",
    description=(
        "Returns the tasks this storage item has had, newest first, read from "
        "the per-owner task index. Bounded: the index keeps the newest entries "
        "per row, and an entry whose job has expired is dropped on read rather "
        "than returned. Same ownership rules as every other per-item storage "
        "route."
    ),
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_tasks(request: Request, storage_id: str):
    try:
        tasks = await asyncio.to_thread(
            StorageService.get_tasks, request.token_payload, storage_id
        )
        return JSONResponse(
            content=[
                OwnerTaskItem(**task).model_dump(mode="json") for task in (tasks or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storage tasks",
            traceback.format_exc(),
        )


@token_router.get(
    "/items/storage/ready",
    tags=[tag],
    response_model=list[StorageItem],
    summary="Get user's ready disks",
    description="Returns a list of ready storage items for the authenticated user.",
    responses={
        500: {"model": ErrorResponse},
    },
)
async def get_user_ready_storages(request: Request):
    # DELETE: Duplicate of /items/storage/get-ready
    try:
        disks = await asyncio.to_thread(
            StorageService.get_user_ready_storages, request.token_payload["user_id"]
        )
        return JSONResponse(
            content=[
                StorageItem(**disk).model_dump(mode="json") for disk in (disks or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve ready storages",
            traceback.format_exc(),
        )


@manager_router.get(
    "/storage/qcow2-geometry",
    tags=[tag],
    response_model=Qcow2GeometryResponse,
    summary="Get the installation qcow2 geometry policy",
    description=(
        "Returns the installation-wide qcow2 geometry policy (cluster_size, "
        "extended_l2, lazy_refcounts, preallocation) that apiv4 resolves from its "
        "environment and carries in every disk task payload. Read-only. Used by "
        "the storage admin CLI, whose container no longer holds the QCOW2_* vars, "
        "so its own qcow2 writers (recover --fix, --compress) can write disks "
        "coherent with the install policy instead of qemu-img defaults."
    ),
    responses={
        500: {"model": ErrorResponse},
    },
)
async def get_qcow2_geometry(request: Request):
    from isardvdi_common.helpers import qcow2_geometry

    try:
        return Qcow2GeometryResponse(**qcow2_geometry.policy())
    except qcow2_geometry.Qcow2PolicyError as exc:
        raise await Error.create(
            request,
            "internal_server",
            f"qcow2 geometry policy is invalid: {exc}",
            traceback.format_exc(),
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to resolve the qcow2 geometry policy",
            traceback.format_exc(),
        )


@admin_router.post(
    "/item/storage/priority/{priority}",
    tags=[tag],
    response_model=StorageCreateResponse,
    summary="Create a new storage",
    description="Creates a new storage with the given specifications.",
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def create_storage(
    request: Request,
    priority: str,
    body: StorageCreateRequest,
):
    try:
        result = await asyncio.to_thread(
            StorageService.create_storage,
            payload=request.token_payload,
            usage=body.usage,
            storage_type=body.storage_type,
            parent=body.parent,
            size=body.size,
            user_id=body.user_id,
            priority=priority,
        )
        return JSONResponse(
            content=StorageCreateResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to create storage",
            traceback.format_exc(),
        )


@admin_router.delete(
    "/item/storage/{storage_id}",
    tags=[tag],
    response_model=DeleteResponse,
    status_code=202,
    summary="Delete a storage",
    description="Deletes a storage item and returns the task ID.",
    responses={
        202: {"model": DeleteResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def delete_storage(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.delete_storage, request.token_payload, storage_id
        )
        return JSONResponse(
            content=DeleteResponse(
                message="Task to delete storage queued",
                message_code="item.queued",
                tasks_ids=[task_id] if isinstance(task_id, str) else None,
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete storage",
            traceback.format_exc(),
        )


# ── STORAGE INFO ──────────────────────────────────────────────────────


@manager_router.get(
    "/item/storage/{storage_id}/parents",
    tags=[tag],
    response_model=list[dict],
    summary="Get storage parent chain",
    description="Returns the parent chain of a storage item.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_parents(request: Request, storage_id: str):
    try:
        parents = await asyncio.to_thread(
            StorageService.get_parents, request.token_payload, storage_id
        )
        return JSONResponse(content=parents or [], status_code=200)
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storage parents",
            traceback.format_exc(),
        )


@manager_router.get(
    "/item/storage/{storage_id}/task",
    tags=[tag],
    response_model=dict,
    summary="Get storage task",
    description="Returns the task associated with a storage item.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_task(request: Request, storage_id: str):
    try:
        task = await asyncio.to_thread(
            StorageService.get_task, request.token_payload, storage_id
        )
        return JSONResponse(
            content=task if isinstance(task, dict) else {}, status_code=200
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storage task",
            traceback.format_exc(),
        )


@admin_router.get(
    "/item/storage/{storage_id}/statuses",
    tags=[tag],
    response_model=StorageStatusesResponse,
    summary="Get storage and domain statuses",
    description="Returns the status of a storage and its associated domains.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_statuses(request: Request, storage_id: str):
    try:
        statuses = await asyncio.to_thread(
            StorageService.get_statuses, request.token_payload, storage_id
        )
        return JSONResponse(content=statuses or {}, status_code=200)
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storage statuses",
            traceback.format_exc(),
        )


@manager_router.get(
    "/item/storage/{storage_id}/has-derivatives",
    tags=[tag],
    response_model=StorageDerivativesResponse,
    summary="Check if storage has derivatives",
    description=(
        "Returns how many disks depend on this one as a backing file, "
        "counting the whole subtree and not just the direct children."
    ),
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_has_derivatives(request: Request, storage_id: str):
    try:
        count = await asyncio.to_thread(
            StorageService.has_derivatives, request.token_payload, storage_id
        )
        return JSONResponse(
            content=StorageDerivativesResponse(derivatives=count).model_dump(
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
            "Failed to check storage derivatives",
            traceback.format_exc(),
        )


# ── DISK OPERATIONS ──────────────────────────────────────────────────


@admin_router.put(
    "/item/storage/{storage_id}/sparsify/priority/{priority}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Sparsify a storage",
    description="Creates a task to sparsify a storage qcow2 image.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def sparsify_storage(request: Request, storage_id: str, priority: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.sparsify, request.token_payload, storage_id, priority
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to sparsify storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/sparsify",
    tags=[tag],
    response_model=StorageBatchResponse,
    summary="Batch sparsify storages",
    description="Sparsify multiple storages by their IDs; returns a result per disk (its task, or why it was refused).",
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def batch_sparsify_storages(
    request: Request,
    body: StorageBatchIdsRequest,
):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_sparsify, request.token_payload, body.ids
        )
        return JSONResponse(
            content=StorageBatchResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch sparsify storages",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/sparsify/{status}",
    tags=[tag],
    response_model=StorageBatchAcceptedResponse,
    status_code=202,
    summary="Batch sparsify storages by status",
    description=(
        "Answers at once with how many disks have the given status, then sparsifies them "
        "in the background; a notice to the admin says how many were queued and "
        "why any was refused."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def batch_sparsify_storages_by_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_sparsify_by_status, request.token_payload, status
        )
        return JSONResponse(
            content=StorageBatchAcceptedResponse(**result).model_dump(mode="json"),
            status_code=202,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch sparsify storages by status",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/dig-holes/priority/{priority}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Give back the zero blocks of a storage",
    description=(
        "Creates a task that punches holes where whole blocks of the disk file are "
        "zeros (fallocate --dig-holes). The content does not change. With "
        "verify=true the task also compares a digest of the content before and "
        "after, and a disk that reads back differently is left damaged for review. "
        "The leaf disk of a stopped desktop or of a template is dug in place, parked "
        "in maintenance for the task. A base other disks read is never written: its "
        "dug copy is prepared and verified beside it while its descendants keep "
        "running, and waits as the swap_base pending action. Refused with "
        "428 and the reason: not ready (storage_not_ready), read-only and not a "
        "template's (storage_read_only), used by no domain "
        "(storage_not_used_by_any_domain), open by a running desktop "
        "(storage_open_by_running_desktop), desktops not stopped "
        "(desktops_not_stopped), or any disk, deleted ones included, backed on it "
        "(storage_has_children). The task re-checks when it runs."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def dig_holes_storage(
    request: Request, storage_id: str, priority: str, verify: bool = False
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.dig_holes,
            request.token_payload,
            storage_id,
            priority,
            verify=verify,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to give back the zero blocks of the storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/base-change/apply",
    tags=[tag],
    response_model=StorageBaseChangeApplyResponse,
    summary="Swap a base's prepared copy in",
    description=(
        "Renames the verified copy of a base (its swap_base pending action) over "
        "the base, with the base and every disk reading it, by database and by "
        "qcow2 header, parked for the seconds it takes. Refused with 428, and left "
        "pending, while any of their domains is not Stopped or Failed "
        "(storage_descendants_not_stopped), while a disk reads it without a row "
        "(storage_unknown_dependents) or when there is no copy "
        "(storage_no_base_change). An expired copy is discarded "
        "(storage_base_change_expired). With force=true the running desktops are "
        "stopped first and their ids returned; the swap follows once they stop."
    ),
    responses={
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def apply_base_change_storage(
    request: Request, storage_id: str, force: bool = False
):
    try:
        result = await asyncio.to_thread(
            StorageService.apply_base_change,
            request.token_payload,
            storage_id,
            force=force,
        )
        return JSONResponse(
            content=StorageBaseChangeApplyResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to swap the prepared copy in",
            traceback.format_exc(),
        )


@admin_router.delete(
    "/item/storage/{storage_id}/base-change",
    tags=[tag],
    response_model=StorageBaseChangeApplyResponse,
    summary="Discard a base's prepared copy",
    description="Deletes the prepared copy of a base and drops its swap_base pending action.",
    responses={
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def discard_base_change_storage(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.discard_base_change, request.token_payload, storage_id
        )
        return JSONResponse(
            content=StorageBaseChangeApplyResponse(task_id=task_id).model_dump(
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
            "Failed to discard the prepared copy",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/dig-holes",
    tags=[tag],
    response_model=StorageDigHolesBatchResponse,
    summary="Batch give back zero blocks",
    description=(
        "dig_holes on the given storages, at most 50. Each id gets its task, or the "
        "description_code and message of the refusal that kept it out."
    ),
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def batch_dig_holes_storages(request: Request, body: StorageDigHolesBatchRequest):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_dig_holes, request.token_payload, body.ids, body.verify
        )
        return JSONResponse(
            content=StorageDigHolesBatchResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch give back zero blocks",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/repair/{what}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Repair a storage",
    description=(
        "Creates a task to repair a damaged or leaky qcow2 with "
        "`qemu-img check -r <what>` (what is `leaks` or `all`). Admitted only for "
        "a disk that is damaged or still carries a repair_leaks mark."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def repair_storage(request: Request, storage_id: str, what: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.repair, request.token_payload, storage_id, what
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to repair storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/repair/leaks",
    tags=[tag],
    response_model=StorageBatchResponse,
    summary="Batch repair all pending leaks",
    description=(
        "Repairs every ready disk still carrying a repair_leaks mark, oldest "
        "first, bounded by an optional `limit`. Returns a result per disk: its "
        "task, or the refusal that kept it out (a disk with children is refused)."
    ),
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def batch_repair_pending_leaks(request: Request, limit: int | None = None):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_repair_leaks, request.token_payload, limit
        )
        return JSONResponse(
            content=StorageBatchResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch repair pending leaks",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/storage/{storage_id}/check",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Check a storage's integrity",
    description=(
        "Enqueues a read-only qemu-img integrity check for one disk outside a "
        "migration. The result marks the row damaged on corruption, brings a "
        "damaged row back to ready on a sound verdict, flags repair_leaks on "
        "leaks, and records last_checked_at. A check that reaches no verdict "
        "(timeout, image that cannot be opened) changes no status and flags "
        "check_inconclusive. Refused for a disk a running desktop holds open."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def check_storage(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.check_integrity, request.token_payload, storage_id
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to check storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/items/storage/check/{status}",
    tags=[tag],
    response_model=StorageBatchAcceptedResponse,
    status_code=202,
    summary="Batch check integrity by status",
    description=(
        "Answers at once with how many disks have the given status, then checks them "
        "in the background; a notice to the admin says how many were queued and "
        "why any was refused."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def batch_check_storage_by_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_check_integrity_by_status,
            request.token_payload,
            status,
        )
        return JSONResponse(
            content=StorageBatchAcceptedResponse(**result).model_dump(mode="json"),
            status_code=202,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch check storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/item/storage/{storage_id}/zero-scan",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Count a storage's zeros",
    description=(
        "Enqueues a read-only exact count of the zeros the disk's file allocates: "
        "unwritten extents plus written blocks that read all zeros. The result is "
        "recorded in health.checks.zeros and flags dig_holes when a dig would give "
        "back enough. Refused for a disk that is not ready or that a running "
        "desktop holds open."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def zero_scan_storage(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.zero_scan, request.token_payload, storage_id
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to scan the storage for zeros",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/items/storage/zero-scan/{status}",
    tags=[tag],
    response_model=StorageBatchAcceptedResponse,
    status_code=202,
    summary="Batch count zeros by status",
    description=(
        "Answers at once with how many disks have the given status, then zero-scans them "
        "in the background; a notice to the admin says how many were queued and "
        "why any was refused."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def batch_zero_scan_storage_by_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_zero_scan_by_status, request.token_payload, status
        )
        return JSONResponse(
            content=StorageBatchAcceptedResponse(**result).model_dump(mode="json"),
            status_code=202,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch scan storage for zeros",
            traceback.format_exc(),
        )


@admin_router.get(
    "/admin/storage/sweep/config",
    tags=[tag],
    response_model=StorageSweepConfigResponse,
    summary="Get the storage sweep config",
    responses={500: {"model": ErrorResponse}},
)
async def get_storage_sweep_config(request: Request):
    try:
        config = await asyncio.to_thread(StorageService.get_sweep_config)
        return JSONResponse(
            content=StorageSweepConfigResponse(**config).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get storage sweep config",
            traceback.format_exc(),
        )


@admin_router.put(
    "/admin/storage/sweep/config",
    tags=[tag],
    response_model=StorageSweepConfigResponse,
    summary="Update the storage sweep config",
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
async def update_storage_sweep_config(
    request: Request, body: StorageSweepConfigRequest
):
    try:
        config = await asyncio.to_thread(
            StorageService.set_sweep_config,
            request.token_payload,
            body.model_dump(exclude_unset=True),
        )
        return JSONResponse(
            content=StorageSweepConfigResponse(**config).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to update storage sweep config",
            traceback.format_exc(),
        )


@admin_router.post(
    "/admin/storage/sweep/run",
    tags=[tag],
    response_model=StorageSweepRunResponse,
    summary="Run one storage sweep pass now",
    description=(
        "Runs a single sweep pass and returns per-action selected/skipped counts. "
        "Body keys override the stored budget/actions for this pass only."
    ),
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
async def run_storage_sweep(request: Request, body: StorageSweepRunRequest):
    try:
        summary = await asyncio.to_thread(
            StorageService.run_sweep_pass,
            request.token_payload,
            body.model_dump(exclude_none=True),
        )
        return JSONResponse(
            content=StorageSweepRunResponse(**summary).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to run storage sweep",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/disconnect/priority/{priority}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Disconnect storage from backing chain",
    description="Creates a task to disconnect a storage from its backing chain.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def disconnect_storage(request: Request, storage_id: str, priority: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.disconnect, request.token_payload, storage_id, priority
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to disconnect storage",
            traceback.format_exc(),
        )


@manager_router.put(
    "/item/storage/{storage_id}/check-backing-chain",
    tags=[tag],
    response_model=dict,
    summary="Check storage backing chain",
    description="Creates a task to check the backing chain of a storage.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def check_storage_backing_chain(request: Request, storage_id: str):
    try:
        result = await asyncio.to_thread(
            StorageService.check_backing_chain, request.token_payload, storage_id
        )
        return JSONResponse(
            content=result if isinstance(result, dict) else {}, status_code=200
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to check backing chain",
            traceback.format_exc(),
        )


@admin_router.post(
    "/item/storage/{storage_id}/convert",
    tags=[tag],
    response_model=StorageConvertResponse,
    summary="Convert a storage",
    description="Creates a task to convert a storage to a new format.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def convert_storage(
    request: Request,
    storage_id: str,
    body: StorageConvertRequest,
):
    try:
        result = await asyncio.to_thread(
            StorageService.convert,
            payload=request.token_payload,
            storage_id=storage_id,
            new_storage_type=body.new_storage_type,
            new_storage_status=body.new_storage_status,
            compress=body.compress,
            priority=body.priority,
        )
        return JSONResponse(
            content=StorageConvertResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to convert storage",
            traceback.format_exc(),
        )


@manager_router.post(
    "/item/storage/{storage_id}/recreate",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Recreate a storage",
    description="Recreates a storage with the same specifications and parent.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def recreate_storage(
    request: Request,
    storage_id: str,
    body: StorageRecreateRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.recreate,
            payload=request.token_payload,
            storage_id=storage_id,
            priority=body.priority,
            retry=body.retry,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to recreate storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/virt-win-reg/priority/{priority}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Apply Windows registry patch",
    description="Applies a registry patch to a storage qcow2 image.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def virt_win_reg_storage(
    request: Request,
    storage_id: str,
    priority: str,
    body: StorageVirtWinRegRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.virt_win_reg,
            payload=request.token_payload,
            storage_id=storage_id,
            registry_patch=body.registry_patch,
            priority=priority,
            retry=body.retry,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to apply registry patch",
            traceback.format_exc(),
        )


# ── MOVEMENT (admin_router) ──────────────────────────────────────────


@admin_router.put(
    "/item/storage/{storage_id}/move/by-path",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Move storage by path",
    description="Creates a task to move a storage to a new path.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def move_storage_by_path(
    request: Request,
    storage_id: str,
    body: StorageMoveByPathRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.move_by_path,
            payload=request.token_payload,
            storage_id=storage_id,
            dest_path=body.dest_path,
            priority=body.priority,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to move storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/rsync/to-path",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Rsync storage to path",
    description="Creates a task to rsync a storage to a destination path.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def rsync_storage_to_path(
    request: Request,
    storage_id: str,
    body: StorageRsyncToPathRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.rsync_to_path,
            payload=request.token_payload,
            storage_id=storage_id,
            destination_path=body.destination_path,
            bwlimit=body.bwlimit,
            remove_source_file=body.remove_source_file,
            priority=body.priority,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to rsync storage to path",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/rsync/to-storage-pool",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Rsync storage to storage pool",
    description="Creates a task to rsync a storage to a storage pool.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def rsync_storage_to_storage_pool(
    request: Request,
    storage_id: str,
    body: StorageRsyncToStoragePoolRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.rsync_to_storage_pool,
            payload=request.token_payload,
            storage_id=storage_id,
            destination_storage_pool_id=body.destination_storage_pool_id,
            bwlimit=body.bwlimit,
            remove_source_file=body.remove_source_file,
            priority=body.priority,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to rsync storage to storage pool",
            traceback.format_exc(),
        )


# ── MANAGEMENT ────────────────────────────────────────────────────────


@manager_router.put(
    "/item/storage/{storage_id}/stop",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Stop desktops using storage",
    description="Stops all desktops that are using the specified storage.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def stop_storage_desktops(request: Request, storage_id: str):
    try:
        await asyncio.to_thread(
            StorageService.stop_desktops, request.token_payload, storage_id
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to stop desktops",
            traceback.format_exc(),
        )


@token_router.put(
    "/item/storage/{storage_id}/abort-operations",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Abort storage operations",
    description="Aborts ongoing operations for a storage item.",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def abort_storage_operations(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.abort_operations, request.token_payload, storage_id
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to abort storage operations",
            traceback.format_exc(),
        )


@admin_router.put(
    "/item/storage/{storage_id}/path",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Set storage path",
    description="Sets the path for a storage item.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def set_storage_path(
    request: Request,
    storage_id: str,
    body: StoragePathRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.set_path,
            payload=request.token_payload,
            storage_id=storage_id,
            path=body.path,
            priority=body.priority,
            retry=body.retry,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set storage path",
            traceback.format_exc(),
        )


@admin_router.delete(
    "/item/storage/{storage_id}/path",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Delete storage path",
    description="Deletes the path for a storage item.",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def delete_storage_path(
    request: Request,
    storage_id: str,
    body: StoragePathRequest,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.delete_path,
            payload=request.token_payload,
            storage_id=storage_id,
            path=body.path,
            priority=body.priority,
            retry=body.retry,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to delete storage path",
            traceback.format_exc(),
        )


# ── DISCOVERY (admin_router) ─────────────────────────────────────────


@admin_router.get(
    "/item/storage/{storage_id}/find",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Find a storage on disk",
    description="Schedules a ``find`` task to locate a storage item on disk and returns the task ID.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def find_storage(request: Request, storage_id: str):
    try:
        task_id = await asyncio.to_thread(
            StorageService.find, request.token_payload, storage_id
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to find storage",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/find",
    tags=[tag],
    response_model=StorageBatchResponse,
    summary="Batch find storages",
    description="Finds multiple storages on disk by their IDs; returns a result per disk (its task, or why it was refused).",
    responses={
        400: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def batch_find_storages(
    request: Request,
    body: StorageBatchIdsRequest,
):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_find, request.token_payload, body.ids
        )
        return JSONResponse(
            content=StorageBatchResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch find storages",
            traceback.format_exc(),
        )


@admin_router.put(
    "/items/storage/find/{status}",
    tags=[tag],
    response_model=StorageBatchAcceptedResponse,
    status_code=202,
    summary="Batch find storages by status",
    description=(
        "Answers at once with how many disks have the given status, then finds them on disk "
        "in the background; a notice to the admin says how many were queued and "
        "why any was refused."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def batch_find_storages_by_status(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.batch_find_by_status, request.token_payload, status
        )
        return JSONResponse(
            content=StorageBatchAcceptedResponse(**result).model_dump(mode="json"),
            status_code=202,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to batch find storages by status",
            traceback.format_exc(),
        )


# ── EXISTING ENDPOINTS (preserved) ───────────────────────────────────


@token_router.get(
    "/items/storage/get-ready",
    tags=[tag],
    response_model=StorageReadyResponse,
    summary="Get ready storage items",
    description=(
        "Returns the list of storage items in the ``ready`` state that "
        "belong to the calling user. ``@has_token``."
    ),
    responses={
        500: {"model": ErrorResponse},
    },
)
async def get_storage_ready(request: Request):
    try:
        items = await asyncio.to_thread(
            StorageService.get_user_ready_storages, request.token_payload["user_id"]
        )
        return JSONResponse(
            content=StorageReadyResponse(items=items).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve ready storage items",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/storage/{storage_id}/priority/{priority}/increase/{increment}",
    tags=[tag],
    response_model=TaskIdResponse,
    summary="Increase storage size",
    description=(
        "Schedules a task to increase a storage's virtual size by "
        "``{increment}`` GB. ``@is_not_user``."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def increase_storage_size(
    request: Request,
    storage_id: str,
    priority: str,
    increment: int,
):
    try:
        task_id = await asyncio.to_thread(
            StorageService.increase_size,
            payload=request.token_payload,
            storage_id=storage_id,
            increment=increment,
            priority=priority,
        )
        return JSONResponse(
            content=TaskIdResponse(task_id=task_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to increase storage size",
            traceback.format_exc(),
        )


# ── storages_with_uuid (admin storage diagnostics) ──────────────────────


@manager_router.get(
    "/item/storage/{storage_id}/storages_with_uuid",
    tags=[tag],
    response_model=list[StoragesWithUuidEntry],
    summary="Get phantom storages registered against a single storage",
    description=(
        "Returns the ``storages_with_uuid`` field of a single storage. "
        "``@is_admin_or_manager``."
    ),
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_storage_storages_with_uuid(request: Request, storage_id: str):
    try:
        result = await asyncio.to_thread(
            StorageService.get_storage_storages_with_uuid,
            request.token_payload,
            storage_id,
        )
        return JSONResponse(
            content=[
                StoragesWithUuidEntry(**entry).model_dump(mode="json")
                for entry in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storages_with_uuid for storage",
            traceback.format_exc(),
        )


@manager_router.get(
    "/items/storage/storages_with_uuid",
    tags=[tag],
    response_model=list[StoragesWithUuidEntry],
    summary="List all storages_with_uuid entries",
    description=(
        "Returns the union of every ``storages_with_uuid`` row in the "
        "storage table. Manager-role callers are scoped to their own "
        "category; admins see everything."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def list_all_storages_with_uuid(request: Request):
    try:
        result = await asyncio.to_thread(
            StorageService.get_all_storages_with_uuid, request.token_payload
        )
        return JSONResponse(
            content=[
                StoragesWithUuidEntry(**entry).model_dump(mode="json")
                for entry in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storages_with_uuid",
            traceback.format_exc(),
        )


@manager_router.get(
    "/items/storage/storages_with_uuid/status",
    tags=[tag],
    response_model=list[StoragesWithUuidEntry],
    summary="Get per-status counts of storages_with_uuid",
    description=(
        "Returns the per-status counts of phantom ``storages_with_uuid`` "
        "rows. Manager-role callers are scoped to their own category."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def list_all_storages_with_uuid_status(request: Request):
    try:
        result = await asyncio.to_thread(
            StorageService.get_all_storages_with_uuid_status, request.token_payload
        )
        return JSONResponse(
            content=[
                StoragesWithUuidEntry(**entry).model_dump(mode="json")
                for entry in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storages_with_uuid status counts",
            traceback.format_exc(),
        )


@manager_router.get(
    "/items/storage/storages_with_uuid/{status}",
    tags=[tag],
    response_model=list[StoragesWithUuidEntry],
    summary="List storages_with_uuid filtered by status",
    description=(
        "Returns the ``storages_with_uuid`` rows matching the given ``status``."
    ),
    responses={500: {"model": ErrorResponse}},
)
async def list_all_storages_with_uuid_filtered(request: Request, status: str):
    try:
        result = await asyncio.to_thread(
            StorageService.get_all_storages_with_uuid,
            request.token_payload,
            status=status,
        )
        return JSONResponse(
            content=[
                StoragesWithUuidEntry(**entry).model_dump(mode="json")
                for entry in (result or [])
            ],
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve storages_with_uuid for status",
            traceback.format_exc(),
        )
