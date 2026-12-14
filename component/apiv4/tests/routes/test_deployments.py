# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from api.dependencies.alloweds import (
    deployment_user_sees_only_visible,
    is_allowed_deployment_id_and_user_id,
    owns_deployment_id,
)
from tests.routes.helpers import MockJWT


def test_get_user_deployments(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_owned_deployments",
        staticmethod(lambda payload: []),
    )
    response = test_client(url="/items/deployments", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["deployments"] == []


def test_get_deployment(monkeypatch, test_client):
    from api import app

    jwt = MockJWT()

    deployment_data = {
        "info": {
            "id": "dep-1",
            "name": "Test Deployment",
            "description": "A test deployment",
            "tag_visible": True,
            "started_desktops": 0,
            "visible_desktops": 0,
            "total_users": 1,
            "total_desktops": 1,
            "desktops_each_user": 1,
        },
        "users": [],
    }

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_deployment",
        staticmethod(lambda deployment_id, user_id=None: deployment_data),
    )

    async def mock_owns_deployment_id(deployment_id: str = "dep-1"):
        return deployment_id

    app.dependency_overrides[owns_deployment_id] = mock_owns_deployment_id

    try:
        response = test_client(url="/item/deployment/dep-1", jwt=jwt)
        assert response.status_code == 200
        data = response.json()
        assert data["info"]["id"] == "dep-1"
        assert data["info"]["name"] == "Test Deployment"
        assert data["users"] == []
    finally:
        app.dependency_overrides.pop(owns_deployment_id, None)


def test_get_shared_deployments(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_shared_deployments",
        staticmethod(lambda payload: []),
    )
    response = test_client(url="/items/deployments/get-shared", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["deployments"] == []


# ─── Deployment action endpoints (T1 shim replacements) ─────────────────
# Cover the PUT/GET handlers behind /item/deployment/{id}/... that the
# v3 /deployment/* shims used to route. These routes use
# ``Depends(owns_deployment_id())`` (factory-called), so the inner
# checker closure is baked into the router at import time and can't be
# overridden via ``app.dependency_overrides`` — instead we monkeypatch
# the underlying ``Helpers.owns_deployment_id`` at the common-lib path.


def _bypass_owns_deployment_id(monkeypatch):
    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Helpers.owns_deployment_id",
        staticmethod(lambda payload, deployment_id, check_co_owner=True: deployment_id),
    )


def test_stop_all_desktops_in_deployment(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.stop_all_desktops",
        staticmethod(lambda deployment_id, force: calls.append((deployment_id, force))),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/stop",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [("dep-1", False)]


def test_stop_all_desktops_in_deployment_force(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.stop_all_desktops",
        staticmethod(lambda deployment_id, force: calls.append((deployment_id, force))),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/stop",
        method="PUT",
        jwt=jwt,
        body={"force": True},
    )

    assert response.status_code == 204
    assert calls == [("dep-1", True)]


def _stop_user_desktops(monkeypatch, test_client, body=None):
    from api import app

    calls = []
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.stop_user_desktops",
        staticmethod(
            lambda deployment_id, user_id, force: calls.append(
                (deployment_id, user_id, force)
            )
        ),
    )

    async def mock_is_allowed(deployment_id: str = "dep-1"):
        return deployment_id

    app.dependency_overrides[is_allowed_deployment_id_and_user_id] = mock_is_allowed
    try:
        response = test_client(
            url="/item/deployment/dep-1/user/user-1/stop",
            method="PUT",
            jwt=MockJWT(),
            body=body,
        )
    finally:
        app.dependency_overrides.pop(is_allowed_deployment_id_and_user_id, None)

    return response, calls


def test_stop_user_desktops_in_deployment(monkeypatch, test_client):
    response, calls = _stop_user_desktops(monkeypatch, test_client)

    assert response.status_code == 204
    assert calls == [("dep-1", "user-1", False)]


def test_stop_user_desktops_in_deployment_force(monkeypatch, test_client):
    response, calls = _stop_user_desktops(
        monkeypatch, test_client, body={"force": True}
    )

    assert response.status_code == 204
    assert calls == [("dep-1", "user-1", True)]


def test_toggle_deployment_visibility(monkeypatch, test_client):
    # The route now accepts an optional body {stop_started_domains: bool}
    # and forwards it to the service. Default when no body is sent is True
    # (matches the apiv3 contract Vue 2 has always relied on).
    jwt = MockJWT(role_id="advanced")
    calls = []
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.toggle_visibility",
        staticmethod(
            lambda deployment_id, stop_started_domains: calls.append(
                (deployment_id, stop_started_domains)
            )
        ),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/toggle-visibility",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "dep-1"}
    assert calls == [("dep-1", True)]


def test_toggle_deployment_visibility_with_body(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.toggle_visibility",
        staticmethod(
            lambda deployment_id, stop_started_domains: calls.append(
                (deployment_id, stop_started_domains)
            )
        ),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/toggle-visibility",
        method="PUT",
        jwt=jwt,
        body={"stop_started_domains": False},
    )

    assert response.status_code == 200
    assert calls == [("dep-1", False)]


def test_get_deployment_co_owners(monkeypatch, test_client):
    # The service now returns the full {owner, co_owners} dict so vue 2
    # (which displays the primary owner) and vue 3 (co-owners list) both
    # render from a single fetch.
    jwt = MockJWT(role_id="advanced")
    co_owners = [
        {"id": "user-1", "name": "User One", "uid": "u1", "photo": None},
        {
            "id": "user-2",
            "name": "User Two",
            "uid": "u2",
            "photo": "https://example.com/p.png",
        },
    ]
    owner = {"id": "user-0", "name": "Owner Zero", "uid": "u0", "photo": None}
    stub = {"owner": owner, "co_owners": co_owners}
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_co_owners",
        staticmethod(lambda deployment_id: stub),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(url="/item/deployment/dep-1/co-owners", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == {"owner": owner, "co_owners": co_owners}


def test_update_deployment_co_owners(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    captured = {}

    def fake_update(deployment_id, co_owners):
        captured["deployment_id"] = deployment_id
        captured["co_owners"] = co_owners

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.update_co_owners",
        staticmethod(fake_update),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/co-owners",
        method="PUT",
        body={"co_owners": ["user-a", "user-b"]},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "dep-1"}
    assert captured == {
        "deployment_id": "dep-1",
        "co_owners": ["user-a", "user-b"],
    }


def test_get_deployment_permissions(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    # Service returns list[DeploymentPermissions] enum string values.
    # Old-frontend stores this verbatim and re-sends as
    # ``user_permissions: <list>`` on the edit-form PUT — the GET and
    # PUT contracts must agree on shape.
    stub = ["recreate"]
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_permissions",
        staticmethod(lambda deployment_id: stub),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(url="/item/deployment/dep-1/permissions", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == stub


def test_get_deployment_permissions_empty_list(monkeypatch, test_client):
    """A legacy deployment row missing ``user_permissions`` must surface
    as ``[]`` — old-frontend's edit form re-sends the response verbatim
    and the PUT body schema rejects ``{}`` with a 422."""
    jwt = MockJWT(role_id="advanced")
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_permissions",
        staticmethod(lambda deployment_id: []),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(url="/item/deployment/dep-1/permissions", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == []


def test_get_user_deployments_with_data(monkeypatch, test_client):
    jwt = MockJWT()

    deployment = {
        "id": "dep-1",
        "name": "Test Deployment",
        "description": "A test deployment",
        "image": {"type": "stock", "id": "img-1"},
        "desktop_names": ["desktop-1"],
        "template_names": ["template-1"],
        "started_desktops": 1,
        "tag_visible": True,
        "total_desktops": 1,
        "visible_desktops": 1,
        "total_users": 1,
        "co_owner": False,
        "needs_booking": False,
        "next_booking_start": None,
        "next_booking_end": None,
        "booking_id": None,
    }

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_owned_deployments",
        staticmethod(lambda payload: [deployment]),
    )
    response = test_client(url="/items/deployments", jwt=jwt)
    assert response.status_code == 200
    assert len(response.json()["deployments"]) == 1


# ─── §99 audit fix: DELETE deployment must allow co-owners ──────────


def test_recreate_deployment_offloads_to_thread(monkeypatch, test_client):
    """``PUT /item/deployment/{id}/recreate`` wraps the sync
    ``DeploymentService.recreate_desktops`` in ``asyncio.to_thread`` to
    keep the event loop free during a multi-desktop recreate (commit
    695852b09 "offload sync rethinkdb i/o off the asyncio event loop").

    Pin both that the service is called with the right args AND the
    response shape — the wrapping must not change the wire contract.
    """
    jwt = MockJWT(role_id="advanced")
    captured = {}

    def fake_recreate(payload, deployment_id):
        captured["role_id"] = payload["role_id"]
        captured["deployment_id"] = deployment_id

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.recreate_desktops",
        staticmethod(fake_recreate),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/recreate",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "dep-1"}
    assert captured == {"role_id": "advanced", "deployment_id": "dep-1"}


def test_recreate_deployment_typed_error_propagates(monkeypatch, test_client):
    """Service ``Error`` (e.g. not_found) must surface with the right
    status — the asyncio.to_thread wrapping must NOT swallow Error
    exceptions raised inside the thread."""
    from api.services.error import Error

    jwt = MockJWT(role_id="advanced")

    def fail(payload, deployment_id):
        raise Error("not_found", "Deployment not found")

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.recreate_desktops",
        staticmethod(fail),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/ghost/recreate",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 404


def test_recreate_deployment_unexpected_exception_returns_500(monkeypatch, test_client):
    """Bare ``RuntimeError`` from inside the to_thread wrapper still
    falls into the route's ``except Exception`` branch → 500."""
    jwt = MockJWT(role_id="advanced")

    def boom(payload, deployment_id):
        raise RuntimeError("DB unreachable")

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.recreate_desktops",
        staticmethod(boom),
    )
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/recreate",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 500


def test_delete_deployment_rejects_co_owners(monkeypatch, test_client):
    """Only the owner may delete a deployment, so the route must pass
    ``check_co_owner=False`` to ``Helpers.owns_deployment_id``.
    """
    from api import app
    from api.dependencies.domains import deployment_has_no_started_desktops

    jwt = MockJWT(role_id="advanced")
    captured = {}

    def fake_owns(payload, deployment_id, check_co_owner=True):
        captured["check_co_owner"] = check_co_owner
        return deployment_id

    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Helpers.owns_deployment_id",
        staticmethod(fake_owns),
    )
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.delete_deployment",
        staticmethod(lambda deployment_id, user_id, permanent=False: None),
    )

    async def mock_no_started_desktops(deployment_id: str = "dep-1"):
        return None

    app.dependency_overrides[deployment_has_no_started_desktops] = (
        mock_no_started_desktops
    )
    try:
        response = test_client(
            url="/item/deployment/dep-1",
            method="DELETE",
            jwt=jwt,
        )
    finally:
        app.dependency_overrides.pop(deployment_has_no_started_desktops, None)

    assert response.status_code == 200
    assert captured["check_co_owner"] is False


def test_get_deployment_videowall_serialises_aliases(monkeypatch, test_client):
    """The videowall body must carry the aliased keys the schema declares.

    The route returns a JSONResponse, which bypasses FastAPI's response_model
    serialisation, so the keys on the wire are whatever ``model_dump`` emits.
    Without ``by_alias`` that is the field names, while the spec — and every
    generated client built from it — documents the aliases, and the client
    raises KeyError on a response the route considers valid.
    """
    from api import app

    jwt = MockJWT()
    videowall = {
        "allowed": {},
        "id": "dep-1",
        "name": "Test Deployment",
        "tag": "tag-1",
        "tag_visible": True,
        "user": "user-1",
        "total_desktops": 3,
        "visibleDesktops": 2,
        "startedDesktops": 1,
        "creatingDesktops": 0,
        "visible": True,
        "desktop_name": "desk",
        "template": "tmpl-1",
        "needs_booking": False,
        "next_booking_start": None,
        "next_booking_end": None,
        "booking_id": None,
        "desktops": [],
        "total_users": 1,
        "desktops_each_user": 1,
    }
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_deployment_videowall",
        staticmethod(lambda deployment_id: videowall),
    )

    async def mock_owns_deployment_id(deployment_id: str = "dep-1"):
        return deployment_id

    app.dependency_overrides[owns_deployment_id] = mock_owns_deployment_id
    try:
        response = test_client(url="/item/deployment/dep-1/videowall", jwt=jwt)
        assert response.status_code == 200
        data = response.json()
        assert "visibleDesktops" in data, (
            "videowall body must use the schema's aliases; got "
            f"{sorted(k for k in data if 'esktops' in k)}"
        )
        assert data["visibleDesktops"] == 2
        assert data["startedDesktops"] == 1
        assert data["creatingDesktops"] == 0
    finally:
        app.dependency_overrides.pop(owns_deployment_id, None)


def test_user_deployment_desktop_viewers_declared_as_strings():
    from api.schemas.deployments import UserDeploymentDesktop

    desktop = UserDeploymentDesktop(
        id="dsk-1",
        image={"url": "u", "type": "stock"},
        name="desktop",
        status="Stopped",
        viewers=["browser_vnc", "file-spice"],
    )
    assert desktop.model_dump(mode="json")["viewers"] == ["browser-vnc", "file-spice"]

    items = UserDeploymentDesktop.model_json_schema(mode="serialization")["properties"][
        "viewers"
    ]["items"]
    # A $ref here makes the generated clients call DomainViewerEnum() on a
    # value the serializer just hyphenated, and they raise on it.
    assert items == {"type": "string"}


# ─── Scoped visibility SET (the matrix endpoint) ────────────────────────


def _mock_set_visibility(monkeypatch, calls, **overrides):
    result = {
        "id": "dep-1",
        "tag_visible": False,
        "visible_desktops": 0,
        "existing_desktops": 6,
        "updated": 6,
        "stopped": [],
    }
    result.update(overrides)

    def _set_visibility(*args):
        calls.append(args)
        return result

    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.set_visibility",
        staticmethod(_set_visibility),
    )


def test_set_deployment_visibility_whole_deployment(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    _mock_set_visibility(monkeypatch, calls)
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={"visible": False},
    )

    assert response.status_code == 200
    # Every selector omitted means "all", and stop_started_domains
    # defaults to False so a matrix edit never stops a desktop implicitly.
    assert calls == [("dep-1", False, None, None, None, False)]
    assert response.json()["visible_desktops"] == 0


def test_set_deployment_visibility_desktop_column(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    _mock_set_visibility(monkeypatch, calls, tag_visible=True, visible_desktops=3)
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={"visible": True, "tag_desktop_ids": ["desk-a"]},
    )

    assert response.status_code == 200
    assert calls == [("dep-1", True, None, ["desk-a"], None, False)]
    assert response.json()["tag_visible"] is True


def test_set_deployment_visibility_single_cell(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    _mock_set_visibility(monkeypatch, calls, updated=1)
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={
            "visible": False,
            "users": ["user-1"],
            "tag_desktop_ids": ["desk-a"],
        },
    )

    assert response.status_code == 200
    assert calls == [("dep-1", False, ["user-1"], ["desk-a"], None, False)]
    assert response.json()["updated"] == 1


def test_set_deployment_visibility_desktop_ids_undo(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    _mock_set_visibility(monkeypatch, calls, tag_visible=True, visible_desktops=2)
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={"visible": True, "desktop_ids": ["desk-1", "desk-2"]},
    )

    assert response.status_code == 200
    assert calls == [("dep-1", True, None, None, ["desk-1", "desk-2"], False)]


def test_set_deployment_visibility_stop_started_passthrough(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    calls = []
    _mock_set_visibility(monkeypatch, calls, stopped=["desk-1"])
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={"visible": False, "stop_started_domains": True},
    )

    assert response.status_code == 200
    assert calls == [("dep-1", False, None, None, None, True)]
    assert response.json()["stopped"] == ["desk-1"]


def test_set_deployment_visibility_requires_visible(monkeypatch, test_client):
    jwt = MockJWT(role_id="advanced")
    _bypass_owns_deployment_id(monkeypatch)

    response = test_client(
        url="/item/deployment/dep-1/visibility",
        method="PUT",
        jwt=jwt,
        body={"users": ["user-1"]},
    )

    # The app maps request-validation errors to 400, not FastAPI's 422.
    assert response.status_code == 400


@pytest.mark.parametrize(
    "user_id, role_id, owner_category, can_book",
    [
        ("member", "user", "default", False),
        ("other", "advanced", "default", False),
        ("other", "manager", "elsewhere", False),
        ("owner", "advanced", "default", True),
        ("co-owner", "advanced", "default", True),
        ("other", "manager", "default", True),
        ("other", "admin", "elsewhere", True),
    ],
)
def test_get_deployment_user_desktops_tells_who_can_book(
    monkeypatch, test_client, user_id, role_id, owner_category, can_book
):
    from api import app

    documents = {
        "deployments": {"id": "dep-1", "user": "owner", "co_owners": ["co-owner"]},
        "users": {"id": "owner", "category": owner_category},
    }
    monkeypatch.setattr(
        "isardvdi_common.helpers.helpers.Caches.get_document",
        lambda table, *_a, **_k: documents[table],
    )
    user = {"id": "member", "name": "Member", "photo": "", "username": "member"}
    monkeypatch.setattr(
        "api.services.deployments.DeploymentService.get_deployment_user_desktops",
        staticmethod(
            lambda deployment_id, user_id, only_visible=False: {
                "info": {
                    "id": "dep-1",
                    "name": "GPU deployment",
                    "tag_visible": True,
                    "user": user,
                    "owner": user,
                    "needs_booking": True,
                    "next_booking_start": None,
                    "next_booking_end": None,
                    "booking_id": False,
                },
                "desktops": [],
            }
        ),
    )
    monkeypatch.setitem(
        app.dependency_overrides, deployment_user_sees_only_visible, lambda: True
    )

    response = test_client(
        url="/item/deployment/dep-1/desktops/user/member",
        jwt=MockJWT(user_id=user_id, role_id=role_id),
    )

    assert response.status_code == 200
    info = response.json()["info"]
    assert info["needs_booking"] is True
    assert info["can_book"] is can_book
