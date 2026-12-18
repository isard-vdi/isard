# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from tests.routes.helpers import MockJWT


def test_get_user_ready_storages(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.get_user_ready_storages",
        staticmethod(lambda user_id: []),
    )
    response = test_client(url="/items/storage/ready", jwt=jwt)
    assert response.status_code == 200
    assert response.json() == []


def test_get_user_ready_storages_with_data(monkeypatch, test_client):
    jwt = MockJWT()
    stub = [
        {
            "id": "stor-1",
            "category": "cat-1",
            "user_id": "user-1",
            "user_name": "User 1",
            "domains": [{"id": "desktop-1", "name": "Desktop 1", "status": "Stopped"}],
        }
    ]
    monkeypatch.setattr(
        "api.services.storage.StorageService.get_user_ready_storages",
        staticmethod(lambda user_id: stub),
    )
    response = test_client(url="/items/storage/ready", jwt=jwt)
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == "stor-1"
    assert body[0]["domains"][0]["id"] == "desktop-1"


def test_get_storage_detail(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.get_storage_detail",
        staticmethod(
            lambda payload, storage_id: {
                "id": storage_id,
                "type": "qcow2",
                "status": "ready",
            }
        ),
    )
    response = test_client(url="/item/storage/test-stor-1", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["id"] == "test-stor-1"


def test_get_storage_parents(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.get_parents",
        staticmethod(
            lambda payload, storage_id: [{"id": "parent-1", "status": "ready"}]
        ),
    )
    response = test_client(url="/item/storage/test-stor-1/parents", jwt=jwt)
    assert response.status_code == 200
    assert len(response.json()) == 1


# ─── Admin storage operations (T1 shim replacements) ────────────────────
# Coverage for the T1/storage (~21) and T1/storages (4) shims ported to
# native v4 routes. Admin endpoints accept ``MockJWT()`` (default admin
# role) and are service-monkeypatched.


def test_set_storage_maintenance(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_set_maintenance(payload, storage_id, action):
        captured["storage_id"] = storage_id
        captured["action"] = action
        return storage_id

    monkeypatch.setattr(
        "api.services.storage.StorageService.set_maintenance",
        staticmethod(fake_set_maintenance),
    )

    response = test_client(
        url="/item/storage/stor-1/status/maintenance",
        method="PUT",
        body={"action": "enable"},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "stor-1"}
    assert captured == {"storage_id": "stor-1", "action": "enable"}


def test_set_storage_ready(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.set_ready",
        staticmethod(lambda payload, storage_id: storage_id),
    )

    response = test_client(
        url="/item/storage/stor-1/status/ready",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "stor-1"}


def test_get_storage_has_derivatives(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.has_derivatives",
        staticmethod(lambda payload, storage_id: 3),
    )

    response = test_client(url="/item/storage/stor-1/has-derivatives", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == {"derivatives": 3}


def test_abort_storage_operations(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_abort(payload, storage_id):
        captured["storage_id"] = storage_id
        return "task-abort-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.abort_operations",
        staticmethod(fake_abort),
    )

    response = test_client(
        url="/item/storage/stor-1/abort-operations",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-abort-1"}
    assert captured == {"storage_id": "stor-1"}


def test_sparsify_storage(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_sparsify(payload, storage_id, priority):
        captured["storage_id"] = storage_id
        captured["priority"] = priority
        return "task-sparsify-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.sparsify",
        staticmethod(fake_sparsify),
    )

    response = test_client(
        url="/item/storage/stor-1/sparsify/priority/low",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-sparsify-1"}
    assert captured == {"storage_id": "stor-1", "priority": "low"}


def test_batch_check_backing_chain_answers_each_id(monkeypatch, test_client):
    jwt = MockJWT()
    refused = {"storage_id": "m", "description_code": "storage_not_ready"}
    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_check_backing_chain",
        staticmethod(
            lambda payload, ids: {
                "queued": 1,
                "results": [{"storage_id": ids[0], "task_id": "t1"}, refused],
            }
        ),
    )
    response = test_client(
        url="/items/storage/status", method="PUT", body={"ids": ["s1", "m"]}, jwt=jwt
    )
    assert response.status_code == 200
    body = response.json()
    assert body["queued"] == 1
    assert body["results"][1]["description_code"] == "storage_not_ready"


def test_dig_holes_storage(monkeypatch, test_client):
    captured = {}

    def fake(payload, storage_id, priority, verify=False):
        captured.update(storage_id=storage_id, priority=priority, verify=verify)
        return "task-dig-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.dig_holes", staticmethod(fake)
    )
    response = test_client(
        url="/item/storage/stor-1/dig-holes/priority/low", method="PUT", jwt=MockJWT()
    )
    assert response.status_code == 200
    assert response.json() == {"task_id": "task-dig-1"}
    assert captured == {"storage_id": "stor-1", "priority": "low", "verify": False}
    test_client(
        url="/item/storage/stor-1/dig-holes/priority/low?verify=true",
        method="PUT",
        jwt=MockJWT(),
    )
    assert captured["verify"] is True


def test_batch_dig_holes_answers_each_id(monkeypatch, test_client):
    results = [
        {"storage_id": "a", "task_id": "t-a"},
        {
            "storage_id": "b",
            "description_code": "storage_has_children",
            "message": "Storage b has children storages that depend on it as backing file",
        },
    ]
    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_dig_holes",
        staticmethod(
            lambda payload, ids, verify=False: {"queued": 1, "results": results}
        ),
    )
    response = test_client(
        url="/items/storage/dig-holes",
        method="PUT",
        jwt=MockJWT(),
        body={"ids": ["a", "b"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["queued"] == 1
    assert body["results"][0] == {
        "storage_id": "a",
        "task_id": "t-a",
        "description_code": None,
        "message": None,
    }
    assert body["results"][1]["description_code"] == "storage_has_children"


def test_batch_dig_holes_forwards_verify(monkeypatch, test_client):
    seen = {}
    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_dig_holes",
        staticmethod(
            lambda payload, ids, verify=False: seen.update(verify=verify)
            or {"queued": 0, "results": []}
        ),
    )
    test_client(
        url="/items/storage/dig-holes",
        method="PUT",
        jwt=MockJWT(),
        body={"ids": ["a"], "verify": True},
    )
    assert seen["verify"] is True
    test_client(
        url="/items/storage/dig-holes",
        method="PUT",
        jwt=MockJWT(),
        body={"ids": ["a"]},
    )
    assert seen["verify"] is False  # defaults off when the body omits it


@pytest.mark.parametrize("count", [0, 51])
def test_batch_dig_holes_takes_one_to_fifty_ids(monkeypatch, test_client, count):
    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_dig_holes",
        staticmethod(lambda payload, ids: pytest.fail("reached the service")),
    )
    response = test_client(
        url="/items/storage/dig-holes",
        method="PUT",
        jwt=MockJWT(),
        body={"ids": [f"s{i}" for i in range(count)]},
    )
    # apiv4 answers a body that fails validation with 400
    assert response.status_code == 400


def test_there_is_no_dig_holes_by_status(test_client):
    response = test_client(
        url="/items/storage/dig-holes/ready", method="PUT", jwt=MockJWT()
    )
    assert response.status_code in (404, 405)


def test_repair_storage(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_repair(payload, storage_id, what):
        captured["storage_id"] = storage_id
        captured["what"] = what
        return "task-repair-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.repair",
        staticmethod(fake_repair),
    )

    response = test_client(
        url="/item/storage/stor-1/repair/leaks",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-repair-1"}
    assert captured == {"storage_id": "stor-1", "what": "leaks"}


def test_repair_storage_all(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}
    monkeypatch.setattr(
        "api.services.storage.StorageService.repair",
        staticmethod(
            lambda payload, storage_id, what: captured.update(what=what) or "t"
        ),
    )
    response = test_client(url="/item/storage/stor-1/repair/all", method="PUT", jwt=jwt)
    assert response.status_code == 200
    assert captured == {"what": "all"}


def test_batch_repair_pending_leaks(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    refused = {
        "storage_id": "p",
        "description_code": "storage_has_children",
        "message": "has children",
    }

    def fake_batch(payload, limit):
        captured["limit"] = limit
        return {
            "queued": 7,
            "results": [{"storage_id": "s1", "task_id": "t1"}, refused],
        }

    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_repair_leaks",
        staticmethod(fake_batch),
    )

    response = test_client(
        url="/items/storage/repair/leaks",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["queued"] == 7
    # the red-line refusal is carried through to the caller, not dropped
    assert body["results"][1]["description_code"] == "storage_has_children"
    assert captured == {"limit": None}


def test_batch_repair_pending_leaks_honours_limit(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}
    monkeypatch.setattr(
        "api.services.storage.StorageService.batch_repair_leaks",
        staticmethod(
            lambda payload, limit: captured.update(limit=limit)
            or {"queued": 3, "results": []}
        ),
    )
    response = test_client(
        url="/items/storage/repair/leaks?limit=5", method="PUT", jwt=jwt
    )
    assert response.status_code == 200
    assert response.json() == {"queued": 3, "results": []}
    assert captured == {"limit": 5}


def test_stop_storage_desktops(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.storage.StorageService.stop_desktops",
        staticmethod(lambda payload, storage_id: calls.append(storage_id) or {}),
    )

    response = test_client(
        url="/item/storage/stor-1/stop",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == ["stor-1"]


def test_delete_storage(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_delete(payload, storage_id):
        captured["storage_id"] = storage_id
        return "task-delete-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.delete_storage",
        staticmethod(fake_delete),
    )

    response = test_client(
        url="/item/storage/stor-1",
        method="DELETE",
        jwt=jwt,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["message_code"] == "item.queued"
    assert captured == {"storage_id": "stor-1"}


def test_delete_storage_no_consumer_returns_429(monkeypatch, test_client):
    """A produce onto a pool with no live storage worker is refused with a
    typed 429 (any tier — delete floors to the governed ``reclaim`` lane).
    The route must surface it as HTTP 429 carrying
    ``storage_no_consumer_retry_later`` and the affected category, so the
    frontend can show a category-scoped "storage pool unavailable" notice
    instead of the delete hanging. Pins the route↔frontend body contract.
    """
    from isardvdi_common.helpers.error_factory import Error

    jwt = MockJWT()

    def fake_delete(payload, storage_id):
        raise Error(
            "too_many_requests",
            "Storage lane poolA/reclaim is temporarily unable to accept work; "
            "please retry shortly",
            description_code="storage_no_consumer_retry_later",
            params={"pool": "poolA", "category": "cat-1", "tier": "reclaim"},
        )

    monkeypatch.setattr(
        "api.services.storage.StorageService.delete_storage",
        staticmethod(fake_delete),
    )

    response = test_client(url="/item/storage/stor-1", method="DELETE", jwt=jwt)

    assert response.status_code == 429
    body = response.json()
    assert body["description_code"] == "storage_no_consumer_retry_later"
    assert body["params"]["category"] == "cat-1"
    assert body["params"]["pool"] == "poolA"


# ─── Admin storage listing (T1/admin/storage* shim replacements) ───────


def test_admin_storage_list(monkeypatch, test_client):
    """GET /admin/storage — replaces v3 /admin/storage shim."""
    jwt = MockJWT()
    stub = [{"id": "stor-1", "status": "ready"}]
    monkeypatch.setattr(
        "api.services.admin.storage.AdminStorageService.get_storages",
        staticmethod(lambda payload, **kwargs: stub),
    )

    response = test_client(url="/admin/items/storage", jwt=jwt)

    assert response.status_code == 200
    # ``response_model=list[AdminStorageItem]`` adds the declared
    # optional fields with None defaults (type/user_id/category); assert
    # per-key on the stubbed values rather than equality.
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == "stor-1"
    assert body[0]["status"] == "ready"


def test_admin_storage_list_filtered(monkeypatch, test_client):
    """POST /admin/storage with category filter — replaces v3
    /admin/storage/{status} POST shim."""
    jwt = MockJWT()
    captured = {}

    def fake_get(payload, categories=None, status=None):
        captured["categories"] = categories
        captured["status"] = status
        return []

    monkeypatch.setattr(
        "api.services.admin.storage.AdminStorageService.get_storages",
        staticmethod(fake_get),
    )

    response = test_client(
        url="/admin/items/storage",
        method="POST",
        body={"categories": ["cat-1"]},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert captured == {"categories": ["cat-1"], "status": None}


def test_admin_storage_by_status(monkeypatch, test_client):
    """GET /admin/storage/by-status/{status} — covers the status filter
    path used by the webapp admin table."""
    jwt = MockJWT()
    captured = {}

    def fake_get(payload, status=None, **kwargs):
        captured["status"] = status
        return []

    monkeypatch.setattr(
        "api.services.admin.storage.AdminStorageService.get_storages",
        staticmethod(fake_get),
    )

    response = test_client(url="/admin/items/storage/by-status/orphan", jwt=jwt)

    assert response.status_code == 200
    assert captured == {"status": "orphan"}


def test_get_storage_ready_wires_real_service(monkeypatch, test_client):
    """GET /items/storage/get-ready — previously a mock on
    open_router returning hard-coded fake data. Now delegates to
    ``StorageService.get_user_ready_storages(user_id)`` which
    mirrors v3 ``api_v3_storage`` + ``get_user_ready_disks`` +
    ``parse_disks``."""
    jwt = MockJWT()
    captured = {}

    def fake_get(user_id):
        captured["user_id"] = user_id
        return [
            {
                "category": "default",
                "domains": [{"id": "d1", "name": "Desktop One", "status": "Stopped"}],
                "id": "storage-1",
                "user_id": user_id,
                "user_name": "admin",
                "actual_size": 1024,
                "virtual_size": 2048,
                "last": 1700000000,
            }
        ]

    monkeypatch.setattr(
        "api.services.storage.StorageService.get_user_ready_storages",
        staticmethod(fake_get),
    )

    response = test_client(url="/items/storage/get-ready", jwt=jwt)
    assert response.status_code == 200
    body = response.json()
    assert captured == {"user_id": jwt.payload["user_id"]}
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == "storage-1"


def test_get_storage_ready_tolerates_partial_rows(monkeypatch, test_client):
    """Pins Bug 34 — ``StorageProcessed.parse_disks`` only emits
    ``actual_size`` / ``virtual_size`` when the source row has
    ``qemu-img-info``, and only emits ``last`` when ``status_logs``
    is non-empty. Production data legitimately contains rows in those
    states (a disk queued for creation, a disk whose qemu-img info
    hasn't been refreshed). Declaring those fields required on
    ``StorageItem`` 500'd the whole list endpoint as soon as one
    such row appeared.

    The fix widens the response model to ``int | None = None`` for
    those three fields. This test pins the contract by feeding a
    partial row through the route and asserting it round-trips.
    """
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.storage.StorageService.get_user_ready_storages",
        staticmethod(
            lambda user_id: [
                # Fully populated row (the happy path).
                {
                    "category": "default",
                    "domains": [],
                    "id": "storage-full",
                    "user_id": user_id,
                    "user_name": "admin",
                    "actual_size": 1024,
                    "virtual_size": 2048,
                    "last": 1700000000,
                },
                # Partial row — no qemu-img-info / status_logs source.
                {
                    "category": "default",
                    "domains": [],
                    "id": "storage-partial",
                    "user_id": user_id,
                    "user_name": "admin",
                },
            ]
        ),
    )

    response = test_client(url="/items/storage/get-ready", jwt=jwt)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 2
    assert items[0]["actual_size"] == 1024
    assert items[1]["actual_size"] is None
    assert items[1]["virtual_size"] is None
    assert items[1]["last"] is None


def test_increase_storage_size_advanced_router(monkeypatch, test_client):
    """PUT /item/storage/{id}/priority/{p}/increase/{inc} — previously
    a mock on open_router that did nothing. Now wires to
    ``StorageService.increase_size`` which enforces quota, priority
    normalisation and retry validation like v3
    ``storage_increase_size``."""
    jwt = MockJWT(role_id="advanced")
    captured = {}

    def fake_increase(payload, storage_id, increment, priority, retry=0):
        captured["storage_id"] = storage_id
        captured["increment"] = increment
        captured["priority"] = priority
        return "task-inc-1"

    monkeypatch.setattr(
        "api.services.storage.StorageService.increase_size",
        staticmethod(fake_increase),
    )

    response = test_client(
        url="/item/storage/storage-1/priority/low/increase/5",
        method="PUT",
        jwt=jwt,
    )
    assert response.status_code == 200
    assert response.json() == {"task_id": "task-inc-1"}
    assert captured == {
        "storage_id": "storage-1",
        "increment": 5,
        "priority": "low",
    }


@pytest.mark.parametrize(
    "url, method",
    [
        ("/items/storage/status/ready", "batch_check_backing_chain_by_status"),
        ("/items/storage/sparsify/ready", "batch_sparsify_by_status"),
        ("/admin/items/storage/check/ready", "batch_check_integrity_by_status"),
        ("/admin/items/storage/zero-scan/ready", "batch_zero_scan_by_status"),
        ("/items/storage/find/ready", "batch_find_by_status"),
    ],
)
def test_a_batch_by_status_answers_202_with_the_count(
    monkeypatch, test_client, url, method
):
    captured = {}
    monkeypatch.setattr(
        f"api.services.storage.StorageService.{method}",
        staticmethod(
            lambda payload, status: captured.update(status=status)
            or {"status": status, "accepted": 2}
        ),
    )
    response = test_client(url=url, method="PUT", jwt=MockJWT())
    assert response.status_code == 202
    assert response.json() == {"status": "ready", "accepted": 2}
    assert captured == {"status": "ready"}


def test_apply_base_change_answers_the_swap_or_the_stops(monkeypatch, test_client):
    calls = []

    def fake(payload, storage_id, force=False):
        calls.append((storage_id, force))
        return {"stopping": ["d1"]} if force else {"task_id": "t-swap"}

    monkeypatch.setattr(
        "api.services.storage.StorageService.apply_base_change", staticmethod(fake)
    )
    url = "/item/storage/b1/base-change/apply"
    response = test_client(url=url, method="PUT", jwt=MockJWT())
    assert response.status_code == 200
    assert response.json() == {"task_id": "t-swap", "stopping": None}
    response = test_client(url=f"{url}?force=true", method="PUT", jwt=MockJWT())
    assert response.json() == {"task_id": None, "stopping": ["d1"]}
    assert calls == [("b1", False), ("b1", True)]


def test_discard_base_change(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.storage.StorageService.discard_base_change",
        staticmethod(lambda payload, storage_id: f"t-del-{storage_id}"),
    )
    response = test_client(
        url="/item/storage/b1/base-change", method="DELETE", jwt=MockJWT()
    )
    assert response.status_code == 200
    assert response.json()["task_id"] == "t-del-b1"
