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

from api import advanced_router, manager_router, token_router
from api.dependencies.alloweds import (
    can_book_deployment,
    deployment_user_sees_only_visible,
    is_allowed_deployment_id_and_user_id,
    is_allowed_template_ids_body,
    owns_deployment_id,
    owns_domain_id,
)
from api.dependencies.bastion import can_use_bastion
from api.dependencies.domains import (
    deployment_has_no_started_desktops,
    tag_desktop_ids_belong_to_deployment,
)
from api.dependencies.quotas import can_create_deployment
from api.dependencies.shared_storage_stall import refuse_during_shared_storage_stall
from api.dependencies.storage_pools import check_create_storage_pool_availability
from api.schemas.allowed import AllowedResponse
from api.schemas.bastion import BastionActiveResponse
from api.schemas.common import (
    DeleteResponse,
    DesktopNameExistsErrorResponse,
    EmptyResponse,
    ErrorResponse,
    SimpleResponse,
)
from api.schemas.deployments import (
    BulkDeleteDeploymentsErrorResponse,
    BulkDeleteDeploymentsRequest,
    CheckQuotaRequest,
    CoOwnersRequest,
    CoOwnersResponse,
    CreateDeploymentRequest,
    DeploymentBastionConfig,
    DeploymentCsvResponse,
    DeploymentEditData,
    DeploymentEditRequest,
    DeploymentEditUsersRequest,
    DeploymentHardwareResponse,
    DeploymentInfoResponse,
    DeploymentPermissions,
    DeploymentRecreateCountResponse,
    DeploymentResponse,
    DeploymentStopRequest,
    DeploymentVideowallResponse,
    DeploymentVisibilityResponse,
    FullDeploymentInfoResponse,
    OwnedDeploymentsResponse,
    SetDeploymentVisibilityRequest,
    SharedDeploymentsResponse,
    ToggleVisibilityRequest,
    UserDeploymentResponse,
)
from api.schemas.domains.desktops import DesktopDetailsResponse
from api.services.deployments import DeploymentService
from api.services.error import Error
from fastapi import Body, Depends, Query, Request, Security
from fastapi.responses import JSONResponse, Response
from fastapi.security.api_key import APIKeyHeader
from isardvdi_common.models.deployment import Deployment as RethinkDeployment

tag = "deployments"


@advanced_router.get(
    "/items/deployments",
    tags=[tag],
    summary="Get all owned deployments",
    response_model=OwnedDeploymentsResponse,
    description="Returns all the deployments that the user in the payload is owner or co-owner.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_all_deployments(request: Request):
    try:
        return JSONResponse(
            content=OwnedDeploymentsResponse(
                deployments=await asyncio.to_thread(
                    DeploymentService.get_owned_deployments, request.token_payload
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployments",
            traceback.format_exc(),
        )


# NOTE: /item/deployment/check-quota MUST be declared before
# /item/deployment/{deployment_id} — otherwise the catch-all matches
# "check-quota" as the deployment_id and the literal is unreachable.
@advanced_router.get(
    "/item/deployment/check-quota",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Check deployment creation quota",
    description="Checks if the user has enough quota to create a new deployment.",
    responses={
        500: {"model": ErrorResponse},
    },
)
async def check_deployment_quota_get(request: Request):
    try:
        await asyncio.to_thread(
            DeploymentService.check_quota, request.token_payload["user_id"]
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to check deployment quota",
            traceback.format_exc(),
        )


@advanced_router.post(
    "/item/deployment/check-quota",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Check deployment creation quota with allowed users",
    description="Checks if the user has enough quota to create a new deployment with the given allowed users.",
    responses={
        500: {"model": ErrorResponse},
    },
)
async def check_deployment_quota_post(
    request: Request,
    data: CheckQuotaRequest,
):
    try:
        users = []
        if data.allowed:
            users = await asyncio.to_thread(
                DeploymentService.get_selected_users,
                request.token_payload,
                data.allowed.model_dump(),
            )
        await asyncio.to_thread(
            DeploymentService.check_quota, request.token_payload["user_id"], users
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to check deployment quota",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}",
    tags=[tag],
    response_model=DeploymentResponse,
    summary="Get details of a deployment",
    description="Returns a deployment based on an ID.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment(
    deployment_id: str,
    request: Request,
):
    try:
        return JSONResponse(
            content=DeploymentResponse(
                **await asyncio.to_thread(
                    DeploymentService.get_deployment,
                    deployment_id,
                    request.token_payload["user_id"],
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error as e:
        raise e
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/get-info",
    tags=[tag],
    response_model=DeploymentInfoResponse,
    summary="Get info of a deployment",
    description="Returns a deployment and it's desktops info based on an ID.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_info(
    deployment_id: str,
    request: Request,
):
    try:
        return JSONResponse(
            content=DeploymentInfoResponse(
                **await asyncio.to_thread(
                    DeploymentService.get_deployment_info,
                    deployment_id,
                    request.token_payload,
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error as e:
        raise e
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment",
            traceback.format_exc(),
        )


@advanced_router.delete(
    "/item/deployment/{deployment_id}",
    tags=[tag],
    summary="Delete a deployment",
    description="Deletes a deployment and all it's desktops permanently.",
    response_model=DeleteResponse,
    responses={
        200: {"model": DeleteResponse},
        202: {"model": DeleteResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id(check_co_owner=False)),
        Depends(deployment_has_no_started_desktops),
    ],
)
async def delete_deployment(
    request: Request,
    response: Response,
    deployment_id: str,
    permanent: bool = Query(
        False, description="Whether to permanently delete the desktop"
    ),
):
    try:
        tasks = await asyncio.to_thread(
            DeploymentService.delete_deployment,
            deployment_id,
            request.token_payload["user_id"],
            permanent=permanent,
        )
        if tasks is None:
            return JSONResponse(
                content=DeleteResponse(
                    message="Item sent to recycle bin", message_code="item.recycled"
                ).model_dump(mode="json"),
                status_code=200,
            )

        return JSONResponse(
            content=DeleteResponse(
                message="Task queued to delete deployment",
                message_code="item.queued",
                tasks_ids=[t["id"] for t in tasks],
            ).model_dump(mode="json"),
            status_code=202,
        )

    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to delete deployment {deployment_id}",
            traceback.format_exc(),
        )


@advanced_router.post(
    "/item/deployment",
    tags=[tag],
    summary="Create a new deployment",
    description="Creates a new deployment with the provided data.",
    response_model=SimpleResponse,
    status_code=201,
    responses={
        201: {"description": "Deployment created successfully"},
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": DesktopNameExistsErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(check_create_storage_pool_availability),
        Depends(can_create_deployment),
        Depends(is_allowed_template_ids_body()),
    ],
)
async def create_deployment(
    request: Request,
    data: CreateDeploymentRequest,
):
    return JSONResponse(
        content=SimpleResponse(
            id=await asyncio.to_thread(
                DeploymentService.create_deployment,
                data.model_dump(exclude_unset=True),
                request.token_payload,
            )
        ).model_dump(mode="json"),
        status_code=201,
    )


@advanced_router.put(
    "/item/deployment/{deployment_id}/stop",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Stop all desktops from a deployment",
    description="Stop all started desktops from a deployment.",
    responses={
        204: {"description": "Desktops stopped successfully"},
        404: {"model": ErrorResponse, "description": "No dekstops found in deployment"},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
    ],
)
async def stop_all_desktops_in_deployment(
    request: Request,
    deployment_id: str,
    deployment_stop_request: DeploymentStopRequest = Body(
        default_factory=DeploymentStopRequest
    ),
):
    try:
        await asyncio.to_thread(
            DeploymentService.stop_all_desktops,
            deployment_id,
            deployment_stop_request.force,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to stop desktops for deployment {deployment_id}",
            traceback.format_exc(),
        )


@token_router.put(
    "/item/deployment/{deployment_id}/user/{user_id}/stop",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Stop all desktops from a user in a deployment",
    description="Stop all started desktops from a user in a deployment.",
    responses={
        204: {"description": "Desktops stopped successfully"},
        403: {
            "model": ErrorResponse,
            "description": "User not allowed or not a member of the deployment",
        },
        404: {"model": ErrorResponse, "description": "No dekstops found for user"},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(is_allowed_deployment_id_and_user_id),
    ],
)
async def stop_user_desktops_in_deployment(
    request: Request,
    deployment_id: str,
    user_id: str,
    deployment_stop_request: DeploymentStopRequest = Body(
        default_factory=DeploymentStopRequest
    ),
):
    try:
        await asyncio.to_thread(
            DeploymentService.stop_user_desktops,
            deployment_id,
            user_id,
            deployment_stop_request.force,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to stop desktops for user {user_id} in deployment {deployment_id}",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/toggle-visibility",
    tags=[tag],
    summary="Toggle deployment visibility",
    response_model=SimpleResponse,
    description="Toggles the visibility of the deployment with the given ID.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def toggle_deployment_visibility(
    deployment_id: str,
    request: Request,
    body: ToggleVisibilityRequest | None = None,
    owns_deployment_id=Depends(owns_deployment_id()),
):
    try:
        stop_started_domains = body.stop_started_domains if body is not None else True
        await asyncio.to_thread(
            DeploymentService.toggle_visibility, deployment_id, stop_started_domains
        )
        return JSONResponse(
            content=SimpleResponse(id=deployment_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to update deployment visibility",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/visibility",
    tags=[tag],
    summary="Set deployment desktop visibility",
    response_model=DeploymentVisibilityResponse,
    description=(
        "Idempotently sets ``tag_visible`` on the deployment's desktops. "
        "Omit every selector for the whole deployment, pass ``users`` for one "
        "row, ``tag_desktop_ids`` for one desktop column, both for a single "
        "cell, or ``desktop_ids`` for an arbitrary set."
    ),
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def set_deployment_visibility(
    deployment_id: str,
    body: SetDeploymentVisibilityRequest,
    request: Request,
):
    try:
        result = await asyncio.to_thread(
            DeploymentService.set_visibility,
            deployment_id,
            body.visible,
            body.users,
            body.tag_desktop_ids,
            body.desktop_ids,
            body.stop_started_domains,
        )
        return JSONResponse(
            content=DeploymentVisibilityResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set deployment visibility",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/edit",
    tags=[tag],
    summary="Edit an existing deployment. Designed to be used via form",
    description="Edits an existing deployment with the provided data.",
    response_model=SimpleResponse,
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(deployment_has_no_started_desktops),
        Depends(is_allowed_template_ids_body("desktops_to_create")),
    ],
)
async def edit_deployment(
    request: Request,
    deployment_id: str,
    deployment_data: DeploymentEditRequest,
):
    try:
        tag_desktop_ids_belong_to_deployment(
            deployment_id, deployment_data.model_dump(mode="json")["desktops_to_delete"]
        )
        tag_desktop_ids_belong_to_deployment(
            deployment_id,
            [
                dktp["tag_desktop_id"]
                for dktp in deployment_data.model_dump(mode="json")["desktops_to_edit"]
            ],
        )

        await asyncio.to_thread(
            DeploymentService.update_deployment,
            payload=request.token_payload,
            deployment_id=deployment_id,
            deployment_data=deployment_data.model_dump(mode="json", exclude_unset=True),
        )
        return JSONResponse(
            content=SimpleResponse(id=deployment_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        # Bug 24 diagnosis aid: include the underlying exception type
        # in the description so the next probe identifies the real
        # blocker (KeyError on a missing field, TypeError on a None
        # cache miss, etc.) instead of stopping at "Failed to update
        # deployment". The full traceback still goes to the structured
        # log via the ``traceback.format_exc()`` argument below.
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to update deployment {deployment_id}: {type(e).__name__}: {e}",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/download-csv",
    tags=[tag],
    response_class=Response,
    summary="Export direct viewer URLs as CSV",
    description="Generates a CSV file with direct viewer URLs for all desktops in the deployment",
    responses={
        200: {
            "description": "CSV file with direct-viewer URLs",
            "content": {"text/csv": {}},
        },
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_deployment_csv(
    deployment_id: str,
    request: Request,
    regenerate: bool = Query(
        False, description="Regenerate all direct viewer links before exporting"
    ),
    owns_deployment_id=Depends(owns_deployment_id()),
):
    csv_content = await asyncio.to_thread(
        DeploymentService.direct_viewer_csv, deployment_id, regenerate
    )
    try:
        # TODO: probably should use FileResponse
        return Response(
            content=csv_content,
            status_code=200,
            media_type="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename={deployment_id}_direct_viewer.csv"
            },
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to generate CSV",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/recreate/count",
    tags=[tag],
    summary="Count the desktops a deployment recreate would create",
    response_model=DeploymentRecreateCountResponse,
    description="Returns how many desktops a recreate would create, so the confirmation shown to the user matches what will actually be created.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def count_recreate_deployment_desktops(
    deployment_id: str,
    request: Request,
    owns_deployment_id=Depends(owns_deployment_id()),
):
    try:
        desktops_to_create = await asyncio.to_thread(
            DeploymentService.count_recreate_desktops,
            request.token_payload,
            deployment_id,
        )
        return JSONResponse(
            content=DeploymentRecreateCountResponse(
                desktops_to_create=desktops_to_create
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to count deployment recreate desktops: {type(e).__name__}: {e}",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/recreate",
    tags=[tag],
    summary="Recreate a deployment",
    response_model=SimpleResponse,
    description="Creates the desktops that are missing for the deployment's currently allowed users. Existing desktops are left untouched.",
    responses={
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def recreate_deployment(
    deployment_id: str,
    request: Request,
    owns_deployment_id=Depends(owns_deployment_id()),
):
    try:
        await asyncio.to_thread(
            DeploymentService.recreate_desktops,
            request.token_payload,
            deployment_id,
        )
        return JSONResponse(
            content=SimpleResponse(id=deployment_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to recreate deployment: {type(e).__name__}: {e}",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/bastion",
    tags=[tag, "bastion"],
    response_model=DeploymentBastionConfig,
    summary="Get deployment bastion configuration",
    description="Returns the deployment-level bastion configuration (ssh/http enable + ports).",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(can_use_bastion),
    ],
)
async def get_deployment_bastion(deployment_id: str, request: Request):
    try:
        return JSONResponse(
            content=DeploymentBastionConfig(
                **await asyncio.to_thread(
                    DeploymentService.get_deployment_bastion, deployment_id
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get deployment bastion configuration",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/bastion",
    tags=[tag, "bastion"],
    status_code=204,
    response_class=Response,
    summary="Set deployment bastion configuration",
    description="Persists the deployment-level bastion configuration and applies it (ssh/http "
    "enable + ports) to every desktop in the deployment. Each user's profile SSH key is added "
    "automatically when their desktop starts.",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(can_use_bastion),
    ],
)
async def set_deployment_bastion(
    deployment_id: str, data: DeploymentBastionConfig, request: Request
):
    try:
        await asyncio.to_thread(
            DeploymentService.set_deployment_bastion,
            deployment_id,
            data.model_dump(mode="json"),
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to set deployment bastion configuration",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/bastion/csv",
    tags=[tag, "bastion"],
    response_class=Response,
    summary="Export deployment bastion data as CSV",
    description="Generates a CSV with bastion connection info for every desktop in the deployment.",
    responses={
        200: {"description": "CSV file with bastion data", "content": {"text/csv": {}}},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(can_use_bastion),
    ],
)
async def get_deployment_bastion_csv(deployment_id: str, request: Request):
    try:
        csv_content = await asyncio.to_thread(
            DeploymentService.bastion_csv, deployment_id
        )
        return Response(
            content=csv_content,
            status_code=200,
            media_type="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename={deployment_id}_bastion.csv"
            },
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to generate deployment bastion CSV",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/desktop/{desktop_id}/bastion",
    tags=[tag, "bastion"],
    response_model=BastionActiveResponse,
    summary="Get a deployment desktop's bastion status",
    description="Read-only bastion status of a single desktop in the deployment, for the "
    "deployment owner and co-owners (who are not the desktop's own owner).",
    operation_id="get_deployment_desktop_bastion",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(can_use_bastion),
    ],
)
async def get_deployment_desktop_bastion(
    deployment_id: str, desktop_id: str, request: Request
):
    try:
        return JSONResponse(
            content=BastionActiveResponse(
                **await asyncio.to_thread(
                    DeploymentService.get_deployment_desktop_bastion,
                    deployment_id,
                    desktop_id,
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to get deployment desktop bastion status",
            traceback.format_exc(),
        )


@token_router.get(
    "/items/deployments/get-shared",
    tags=[tag],
    summary="Get all shared deployments",
    response_model=SharedDeploymentsResponse,
    description="Returns all the deployments shared to the user in payload.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_all_shared_deployments(request: Request):
    try:
        return JSONResponse(
            content=SharedDeploymentsResponse(
                deployments=await asyncio.to_thread(
                    DeploymentService.get_shared_deployments, request.token_payload
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to get deployments",
            traceback.format_exc(),
        )


@token_router.get(
    "/item/deployment/{deployment_id}/desktops/user/{user_id}",
    tags=[tag],
    summary="Get all desktops in a deployment for a user",
    response_model=UserDeploymentResponse,
    description="Returns all desktops in a deployment for a specific user.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_deployment_user_desktops(
    deployment_id: str,
    user_id: str,
    request: Request,
    only_visible: bool = Depends(deployment_user_sees_only_visible),
    can_book: bool = Depends(can_book_deployment),
):
    """
    Get all desktops in a deployment for a specific user.
    """
    try:
        user_deployment = await asyncio.to_thread(
            DeploymentService.get_deployment_user_desktops,
            deployment_id,
            user_id,
            only_visible,
        )
        user_deployment["info"]["can_book"] = can_book
        return JSONResponse(
            content=UserDeploymentResponse(**user_deployment).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve desktops for user in deployment {deployment_id}",
            traceback.format_exc(),
        )


@token_router.get(
    "/item/deployment/{deployment_id}/desktops/user/{user_id}/detail",
    tags=[tag],
    summary="Get desktop details in a deployment for a user",
    response_model=list[DesktopDetailsResponse],
    description="Returns the hardware, access, and configuration details of each desktop "
    "in a deployment for a specific user.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def get_deployment_user_desktops_detail(
    deployment_id: str,
    user_id: str,
    request: Request,
    only_visible: bool = Depends(deployment_user_sees_only_visible),
):
    try:
        return JSONResponse(
            content=[
                DesktopDetailsResponse(**d).model_dump(mode="json")
                for d in await asyncio.to_thread(
                    DeploymentService.get_deployment_user_desktops_detail,
                    deployment_id,
                    user_id,
                    only_visible,
                )
            ],
            status_code=200,
        )

    except Error as e:
        raise e
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve desktop details for user in deployment {deployment_id}",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/videowall",
    tags=[tag],
    response_model=DeploymentVideowallResponse,
    summary="Get deployment with videowall support",
    description="Returns a deployment with its desktops for videowall (lab) display.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_videowall(
    deployment_id: str,
    request: Request,
):
    try:
        result = await asyncio.to_thread(
            DeploymentService.get_deployment_videowall, deployment_id
        )
        return JSONResponse(
            # JSONResponse skips FastAPI's response_model serialisation, so the
            # aliases the schema declares only reach the wire if we ask for them.
            content=DeploymentVideowallResponse(**result).model_dump(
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
            "Failed to retrieve deployment videowall",
            traceback.format_exc(),
        )


@advanced_router.delete(
    "/items/deployments",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Bulk delete deployments",
    description="Deletes multiple deployments. Optionally permanently.",
    responses={
        204: {"description": "Deployments queued for deletion"},
        428: {"model": BulkDeleteDeploymentsErrorResponse},
        500: {"model": ErrorResponse},
    },
)
async def bulk_delete_deployments(
    request: Request,
    data: BulkDeleteDeploymentsRequest,
):
    try:
        exceptions = []
        for d_id in data.ids:
            try:
                from isardvdi_common.helpers.helpers import Helpers

                Helpers.owns_deployment_id(
                    payload=request.token_payload,
                    deployment_id=d_id,
                    check_co_owner=False,
                )
                await asyncio.to_thread(DeploymentService.check_desktops_started, d_id)
            except Error:
                raise
            except Exception as e:
                exceptions.append(str(e))

        if exceptions:
            return JSONResponse(
                content=BulkDeleteDeploymentsErrorResponse(
                    exceptions=exceptions
                ).model_dump(mode="json"),
                status_code=428,
            )

        await asyncio.to_thread(
            DeploymentService.bulk_delete_deployments,
            data.ids,
            request.token_payload["user_id"],
            data.permanent,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to bulk delete deployments",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/start",
    tags=[tag],
    status_code=204,
    response_class=Response,
    summary="Start all desktops in a deployment",
    description="Start all stopped desktops in a deployment.",
    responses={
        204: {"description": "Desktops started successfully"},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
        Depends(refuse_during_shared_storage_stall),
    ],
)
async def start_all_desktops_in_deployment(
    request: Request,
    deployment_id: str,
):
    try:
        await asyncio.to_thread(
            DeploymentService.start_all_desktops,
            deployment_id,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to start desktops for deployment {deployment_id}",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/domain/{domain_id}/toggle-visibility",
    tags=[tag],
    summary="Toggle individual domain visibility",
    description="Toggles the visibility of a specific domain within a deployment.",
    response_model=SimpleResponse,
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def toggle_domain_visibility(
    deployment_id: str,
    domain_id: str,
    request: Request,
):
    try:
        await asyncio.to_thread(DeploymentService.toggle_domain_visibility, domain_id)
        return JSONResponse(
            content=SimpleResponse(id=domain_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to toggle domain visibility",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/desktop/{desktop_id}/toggle-deployment-visibility",
    tags=[tag],
    summary="Toggle deployment domain visibility (by desktop id)",
    description=(
        "Toggles the ``tag_visible`` flag of a deployment desktop, "
        "identified by the desktop id alone. ``@is_not_user`` — "
        "doesn't require the deployment id in the path. Use the "
        "sibling route with the deployment id when the caller has "
        "it at hand."
    ),
    response_model=SimpleResponse,
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_domain_id("desktop_id"))],
)
async def toggle_desktop_deployment_visibility(
    desktop_id: str,
    request: Request,
):
    try:
        await asyncio.to_thread(DeploymentService.toggle_domain_visibility, desktop_id)
        return JSONResponse(
            content=SimpleResponse(id=desktop_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to toggle deployment domain visibility",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/hardware",
    tags=[tag],
    response_model=DeploymentHardwareResponse,
    summary="Get deployment hardware details",
    description="Returns the hardware configuration details of a deployment.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_hardware(
    deployment_id: str,
    request: Request,
):
    try:
        result = await asyncio.to_thread(
            DeploymentService.get_deployment_hardware, deployment_id
        )
        return JSONResponse(
            content=DeploymentHardwareResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment hardware",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/info",
    tags=[tag],
    response_model=FullDeploymentInfoResponse,
    summary="Get deployment info with quota limits",
    description="Returns deployment info with hardware limited by user quota.",
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
    deprecated=True,
)
async def get_deployment_info_apiv3(
    deployment_id: str,
    request: Request,
):
    try:
        result = await asyncio.to_thread(
            DeploymentService.get_deployment_info_apiv3,
            deployment_id,
            request.token_payload,
        )
        return JSONResponse(
            content=FullDeploymentInfoResponse(**result).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment info",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/co-owners",
    tags=[tag],
    summary="Get deployment co-owners",
    description="Returns the list of co-owners of a deployment.",
    response_model=CoOwnersResponse,
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_co_owners(
    deployment_id: str,
    request: Request,
):
    try:
        return JSONResponse(
            content=CoOwnersResponse(
                **await asyncio.to_thread(
                    DeploymentService.get_co_owners, deployment_id
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment co-owners",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/co-owners",
    tags=[tag],
    summary="Update deployment co-owners",
    description="Updates the list of co-owners of a deployment.",
    response_model=SimpleResponse,
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id(check_co_owner=False))],
)
async def update_deployment_co_owners(
    deployment_id: str,
    request: Request,
    data: CoOwnersRequest,
):
    try:
        await asyncio.to_thread(
            DeploymentService.update_co_owners, deployment_id, data.co_owners
        )
        return JSONResponse(
            content=SimpleResponse(id=deployment_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to update deployment co-owners",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/get-allowed",
    tags=[tag],
    response_model=AllowedResponse,
    summary="Get allowed users and groups for a deployment",
    description="Returns the users and groups that currently have access to the specified deployment.",
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_allowed(request: Request, deployment_id: str):
    try:
        return JSONResponse(
            content=AllowedResponse(
                **await asyncio.to_thread(
                    DeploymentService.get_deployment_allowed,
                    deployment_id,
                    request.token_payload["category_id"],
                )
            ).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            "Failed to retrieve deployment alloweds",
            traceback.format_exc(),
        )


@advanced_router.put(
    "/item/deployment/{deployment_id}/edit-users",
    tags=[tag],
    summary="Edit deployment allowed users",
    description="Updates the allowed users and groups for a deployment. "
    "Removes desktops for users no longer allowed and recreates for new users.",
    status_code=204,
    response_class=Response,
    responses={
        404: {"model": ErrorResponse},
        428: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[
        Depends(owns_deployment_id()),
    ],
)
async def edit_deployment_users(
    request: Request,
    deployment_id: str,
    data: DeploymentEditUsersRequest,
):
    try:
        await asyncio.to_thread(
            DeploymentService.edit_deployment_users,
            request.token_payload,
            deployment_id,
            data.allowed,
        )
        return Response(status_code=204)
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to edit deployment users",
            traceback.format_exc(),
        )


@manager_router.put(
    "/item/deployment/{deployment_id}/change-owner/{user_id}",
    tags=[tag],
    summary="Change deployment owner",
    description="Changes the owner of a deployment to a different user.",
    response_model=SimpleResponse,
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id(check_co_owner=False))],
)
async def change_deployment_owner(
    deployment_id: str,
    user_id: str,
    request: Request,
):
    try:
        await asyncio.to_thread(
            DeploymentService.change_owner,
            request.token_payload,
            deployment_id,
            user_id,
        )
        return JSONResponse(
            content=SimpleResponse(id=deployment_id).model_dump(mode="json"),
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to change deployment owner",
            traceback.format_exc(),
        )


@advanced_router.get(
    "/item/deployment/{deployment_id}/permissions",
    tags=[tag],
    response_model=list[DeploymentPermissions],
    summary="Get deployment permissions",
    description=(
        "Returns the permissions list configured for the deployment owner. "
        "The shape mirrors the ``user_permissions`` field accepted by "
        "``PUT /item/deployment/{deployment_id}/edit`` so the old-frontend "
        "edit form can round-trip the value without reshaping."
    ),
    responses={
        404: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
    dependencies=[Depends(owns_deployment_id())],
)
async def get_deployment_permissions(
    deployment_id: str,
    request: Request,
):
    try:
        result = await asyncio.to_thread(
            DeploymentService.get_permissions, deployment_id
        )
        return JSONResponse(
            content=[DeploymentPermissions(p).value for p in (result or [])],
            status_code=200,
        )
    except Error:
        raise
    except Exception as e:
        raise await Error.create(
            request,
            "internal_server",
            f"Failed to retrieve deployment permissions",
            traceback.format_exc(),
        )
