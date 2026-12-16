# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from tests.routes.helpers import MockJWT


def _recycle_bin_entry(**overrides):
    """Build a full ``RecycleBinEntry`` row.

    ``RecycleBinEntry`` declares every per-row scalar (agent/owner ids and
    names, counts, sizes, status…) as required, so an admin-entries stub
    cannot ship a sparse dict — the schema would 500 on validation.
    """
    row = {
        "accessed": 1700000000.0,
        "agent_category_id": "cat-agent",
        "agent_category_name": "Agent Category",
        "agent_group_id": "grp-agent",
        "agent_group_name": "Agent Group",
        "agent_id": "user-agent",
        "agent_name": "Agent User",
        "agent_role": "admin",
        "agent_type": "user",
        "categories": 0,
        "deployments": 0,
        "desktops": 2,
        "groups": 0,
        "id": "rb-1",
        "item_name": "Recycled item",
        "item_type": "desktop",
        "last": None,
        "owner_category_id": "cat-owner",
        "owner_category_name": "Owner Category",
        "owner_group_id": "grp-owner",
        "owner_group_name": "Owner Group",
        "owner_id": "user-owner",
        "owner_name": "Owner User",
        "owner_role": "user",
        "size": 0,
        "status": "recycled",
        "storages": 1,
        "targets": [],
        "templates": 0,
        "users": 0,
    }
    row.update(overrides)
    return row


def test_get_recycle_bin_default_delete_config(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_default_delete_config",
        staticmethod(lambda: True),
    )
    response = test_client(url="/item/recycle-bin/get-default-delete-config", jwt=jwt)
    assert response.status_code == 200
    assert response.json() is True


def test_get_recycle_bin_count(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_user_count",
        staticmethod(lambda user_id: 5),
    )
    response = test_client(url="/item/recycle-bin/count", jwt=jwt)
    assert response.status_code == 200
    assert response.json() == 5


def test_get_recycle_bin_entries(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_user_recycle_bin_entries",
        staticmethod(lambda user_id: []),
    )
    response = test_client(url="/items/recycle-bin", jwt=jwt)
    assert response.status_code == 200
    assert response.json()["entries"] == []


def test_get_recycle_bin_entries_bulk_lists_desktop_names(monkeypatch, test_client):
    """A bulk entry has no ``item_name``; the list carries the names of its
    desktops so the UI can tell one bulk entry from another."""
    jwt = MockJWT()
    bulk = _recycle_bin_entry(
        id="rb-bulk",
        item_type="bulk",
        item_name=None,
        desktop_names=["ubuntu-01", "win11-lab"],
    )
    regular = _recycle_bin_entry(id="rb-desktop")
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_user_recycle_bin_entries",
        staticmethod(lambda user_id: [bulk, regular]),
    )

    response = test_client(url="/items/recycle-bin", jwt=jwt)

    assert response.status_code == 200
    by_id = {entry["id"]: entry for entry in response.json()["entries"]}
    assert by_id["rb-bulk"]["desktop_names"] == ["ubuntu-01", "win11-lab"]
    assert by_id["rb-desktop"]["desktop_names"] == []


def test_empty_recycle_bin(monkeypatch, test_client):
    jwt = MockJWT()

    async def mock_empty(user_id):
        return None

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.empty_user_recycle_bin",
        staticmethod(mock_empty),
    )
    response = test_client(url="/item/recycle-bin/empty", method="DELETE", jwt=jwt)
    assert response.status_code == 202


def test_get_recycle_bin_cutoff_time(monkeypatch, test_client):
    """Vue 2 reads ``recycle_bin_cuttoff_time`` (double-t typo from
    the apiv3 contract) and renders ``NaN`` when the key is missing.
    The endpoint must keep emitting both spellings so Vue 2 (typo)
    and Vue 3 (corrected) both work.
    """
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_user_cutoff_time",
        staticmethod(lambda category_id: 30),
    )
    response = test_client(url="/item/recycle-bin/get-user-cutoff-time", jwt=jwt)
    assert response.status_code == 200
    body = response.json()
    assert body["recycle_bin_cutoff_time"] == 30
    assert body["recycle_bin_cuttoff_time"] == 30


# ─── Admin recycle bin entry listing (manager_router) ────────────────────
# Replaces the three v3 shims /recycle_bin/item_count[/status/{status}]
# and /recycle_bin/status. The new /items/recycle-bin/admin-entries route
# exposes RecycleBinService.get_item_count with an optional ?status query
# param and enforces manager-category scoping.


def test_get_admin_recycle_bin_entries_manager_scoped(monkeypatch, test_client):
    # Manager JWT triggers the has_token maintenance check, which queries
    # r.table("categories").get(category_id). Seed a matching row so the
    # mock DB returns the caller's category and not None.
    jwt = MockJWT(role_id="manager", category_id="cat-manager")
    stub = [_recycle_bin_entry(id="rb-1", status="recycled")]
    captured = {}

    def fake_get_item_count(category_id=None, status=None):
        captured["category_id"] = category_id
        captured["status"] = status
        return stub

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_item_count",
        staticmethod(fake_get_item_count),
    )

    response = test_client(
        url="/items/recycle-bin/admin-entries",
        jwt=jwt,
        db_tables_data={
            "categories": [
                {"id": "cat-manager", "maintenance": False},
            ],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == "rb-1"
    assert body[0]["status"] == "recycled"
    # Manager role → scoped to the manager's own category, no status filter
    assert captured == {"category_id": "cat-manager", "status": None}


def test_get_admin_recycle_bin_entries_admin_sees_all(monkeypatch, test_client):
    jwt = MockJWT()  # default role_id="admin"
    captured = {}

    def fake_get_item_count(category_id=None, status=None):
        captured["category_id"] = category_id
        captured["status"] = status
        return []

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_item_count",
        staticmethod(fake_get_item_count),
    )

    response = test_client(url="/items/recycle-bin/admin-entries", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == []
    # Admin role → category_id is None (global view)
    assert captured == {"category_id": None, "status": None}


# ─── Config + rules + bulk ops (T1/recycle_bin shim replacements) ──────


def test_get_recycle_bin_bulk_entry_without_item_name(monkeypatch, test_client):
    """A bulk entry (admin "Global actions > Delete") is stored without
    ``item_name``; the detail route must return it instead of failing
    response validation with a 500."""
    jwt = MockJWT()
    details = {
        "accessed": 1700000000.0,
        "agent_id": "user-agent",
        "agent_name": "Agent User",
        "agent_type": "user",
        "categories": [],
        "deployments": [],
        "desktops": [{"id": "desktop-1"}],
        "groups": [],
        "id": "rb-1",
        "item_name": None,
        "item_type": "bulk",
        "logs": [],
        "owner_category_id": "cat-owner",
        "owner_category_name": "Owner Category",
        "owner_group_id": "grp-owner",
        "owner_group_name": "Owner Group",
        "owner_id": "user-owner",
        "owner_name": "Owner User",
        "owner_role": "admin",
        "size": 0,
        "status": "recycled",
        "storages": [],
        "targets": [],
        "tasks": [],
        "templates": [],
        "users": [],
    }
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_recycle_bin_entry_details",
        staticmethod(lambda recycle_bin_id, all_data=False: details),
    )

    response = test_client(url="/item/recycle-bin/rb-1", jwt=jwt)

    assert response.status_code == 200
    body = response.json()
    assert body["item_type"] == "bulk"
    assert body["item_name"] is None


def test_restore_recycle_bin(monkeypatch, test_client):
    """The restore route is bound with ``owns_recycle_bin_id`` which
    short-circuits for admin role — the default ``MockJWT()`` already
    passes it so no dependency override is needed."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.restore_recycle_bin_entry",
        staticmethod(lambda recycle_bin_id: calls.append(recycle_bin_id)),
    )

    response = test_client(
        url="/item/recycle-bin/rb-1/restore",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"id": "rb-1"}
    assert calls == ["rb-1"]


def test_bulk_restore_recycle_bin(monkeypatch, test_client):
    """``RecycleBinBulkResponse`` now carries ``recycle_bin_ids``
    matching what the service scheduled. Pre-fix the schema declared
    ``success`` / ``failed`` and the route's
    ``RecycleBinBulkResponse(recycle_bin_ids=ids)`` had its kwarg
    silently dropped, so the wire response was always
    ``{success: [], failed: []}``. Pin the real round-trip so the
    OAS-generated vue3 client can correlate per-item outcomes."""
    jwt = MockJWT()
    captured = {}

    async def fake_bulk_restore(recycle_bin_ids, user_id):
        captured["ids"] = recycle_bin_ids
        captured["user_id"] = user_id
        return recycle_bin_ids

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.bulk_restore",
        staticmethod(fake_bulk_restore),
    )

    response = test_client(
        url="/items/recycle-bin/restore",
        method="PUT",
        body={"recycle_bin_ids": ["rb-1", "rb-2"]},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"recycle_bin_ids": ["rb-1", "rb-2"]}
    assert captured == {
        "ids": ["rb-1", "rb-2"],
        "user_id": jwt.payload["user_id"],
    }


def test_bulk_restore_recycle_bin_forbidden_for_non_owner(monkeypatch, test_client):
    """Pre-fix: any authenticated user could PUT a list of arbitrary
    rb_ids and have them restored — apiv3 enforced
    ``ownsRecycleBinId`` per id (``main:api/src/api/views/RecycleBinView.py:111-112``);
    apiv4 dropped the loop. Pin that the route now raises 403 on the
    first non-owned id BEFORE spawning the background task."""
    from api.services.error import Error

    jwt = MockJWT(role_id="user", user_id="local-default-bob-bob")
    captured = {"called": False}

    async def fake_bulk_restore(recycle_bin_ids, user_id):
        captured["called"] = True
        return recycle_bin_ids

    def fake_owns(payload, rb_id):
        # Caller is "bob" but the rb is owned by another user → forbidden.
        raise Error(
            "forbidden",
            f"Not enough access rights for this user_id {payload['user_id']}",
        )

    monkeypatch.setattr(
        "api.routes.recycle_bin.RecycleBinHelpers.owns_recycle_bin_id",
        staticmethod(fake_owns),
    )
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.bulk_restore",
        staticmethod(fake_bulk_restore),
    )

    response = test_client(
        url="/items/recycle-bin/restore",
        method="PUT",
        body={"recycle_bin_ids": ["rb-owned-by-alice"]},
        jwt=jwt,
    )

    assert response.status_code == 403
    # The service MUST NOT run when the ownership check fails.
    assert captured["called"] is False


def test_bulk_delete_recycle_bin_forbidden_for_non_owner(monkeypatch, test_client):
    """Same per-id ownership contract as bulk_restore."""
    from api.services.error import Error

    jwt = MockJWT(role_id="user", user_id="local-default-bob-bob")
    captured = {"called": False}

    async def fake_bulk_delete(recycle_bin_ids, user_id):
        captured["called"] = True
        return recycle_bin_ids

    def fake_owns(payload, rb_id):
        raise Error("forbidden", "nope")

    monkeypatch.setattr(
        "api.routes.recycle_bin.RecycleBinHelpers.owns_recycle_bin_id",
        staticmethod(fake_owns),
    )
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.bulk_delete",
        staticmethod(fake_bulk_delete),
    )

    response = test_client(
        url="/items/recycle-bin/delete",
        method="PUT",
        body={"recycle_bin_ids": ["rb-owned-by-alice"]},
        jwt=jwt,
    )

    assert response.status_code == 403
    assert captured["called"] is False


def test_bulk_delete_recycle_bin(monkeypatch, test_client):
    """Same ``recycle_bin_ids`` round-trip contract as bulk_restore."""
    jwt = MockJWT()

    async def fake_bulk_delete(recycle_bin_ids, user_id):
        return recycle_bin_ids

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.bulk_delete",
        staticmethod(fake_bulk_delete),
    )

    response = test_client(
        url="/items/recycle-bin/delete",
        method="PUT",
        body={"recycle_bin_ids": ["rb-1"]},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert response.json() == {"recycle_bin_ids": ["rb-1"]}


def test_set_old_entries_max_time(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_old_entries_max_time",
        staticmethod(lambda max_time: calls.append(max_time) or {}),
    )

    response = test_client(
        url="/item/recycle-bin/old-entries/max-time/2592000",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [2592000]


def test_set_old_entries_max_time_refuses_a_value_the_read_cannot_return(
    monkeypatch, test_client
):
    """The write must not accept what ``GET old-entries/config`` cannot answer.

    The route used to declare ``max_time`` as a string and the helper stored it
    verbatim, while the read model types it as an integer. Anything non-numeric
    therefore persisted and every later read raised, leaving the configuration
    unreadable until someone wrote a valid value over it. Rejecting at the edge
    keeps the two sides of the same field in agreement.
    """
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_old_entries_max_time",
        staticmethod(lambda max_time: calls.append(max_time) or {}),
    )

    response = test_client(
        url="/item/recycle-bin/old-entries/max-time/{max_time}",
        method="PUT",
        jwt=jwt,
    )

    # 400, not 422: the app maps a request-validation failure to its own
    # error contract (see the ``RequestValidationError`` handler).
    assert response.status_code == 400
    assert calls == []


@pytest.mark.parametrize("max_time", ["-1", "-5"])
def test_set_old_entries_max_time_refuses_a_negative_window(
    monkeypatch, test_client, max_time
):
    """A retention window cannot be negative: that cutoff is in the future."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_old_entries_max_time",
        staticmethod(lambda max_time: calls.append(max_time) or {}),
    )

    response = test_client(
        url=f"/item/recycle-bin/old-entries/max-time/{max_time}",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 400
    assert calls == []


@pytest.mark.parametrize("max_time,expected", [("0", 0), ("1", 1)])
def test_set_old_entries_max_time_accepts_a_window_the_admin_page_offers(
    monkeypatch, test_client, max_time, expected
):
    """0 is the admin page's "Immediately" and 1 its shortest real window."""
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_old_entries_max_time",
        staticmethod(lambda max_time: calls.append(max_time) or {}),
    )

    response = test_client(
        url=f"/item/recycle-bin/old-entries/max-time/{max_time}",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [expected]


def test_set_old_entries_action(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_old_entries_action",
        staticmethod(lambda action: calls.append(action) or {}),
    )

    response = test_client(
        url="/item/recycle-bin/old-entries/action/delete",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == ["delete"]


def test_get_old_entries_config(monkeypatch, test_client):
    jwt = MockJWT()
    stub = {"max_time": 604800, "action": "delete"}
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_old_entries_config",
        staticmethod(lambda: stub),
    )

    response = test_client(url="/item/recycle-bin/old-entries/config", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == stub


def test_get_delete_action(monkeypatch, test_client):
    jwt = MockJWT()
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_delete_action",
        staticmethod(lambda: "recycle"),
    )

    response = test_client(url="/item/recycle-bin/config/delete-action", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == "recycle"


def test_set_delete_action(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_delete_action",
        staticmethod(lambda action: calls.append(action)),
    )

    response = test_client(
        url="/item/recycle-bin/config/delete-action/move",
        method="PUT",
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == ["move"]


def test_set_default_delete(monkeypatch, test_client):
    jwt = MockJWT()
    calls = []
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_default_delete",
        staticmethod(lambda rb_default: calls.append(rb_default)),
    )

    response = test_client(
        url="/item/recycle-bin/config/default-delete",
        method="PUT",
        body={"rb_default": True},
        jwt=jwt,
    )

    assert response.status_code == 204
    assert calls == [True]


def test_get_all_unused_item_timeout_rules(monkeypatch, test_client):
    jwt = MockJWT()
    stub = [
        {
            "id": "rule-1",
            "name": "Old desktops",
            "description": "",
            "op": "send_unused_desktops_to_recycle_bin",
            "cutoff_time": 720,
            "priority": 10,
            "allowed": {
                "categories": False,
                "groups": False,
                "roles": False,
                "users": False,
            },
        }
    ]
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_all_unused_item_timeout_rules",
        staticmethod(lambda: stub),
    )

    response = test_client(url="/items/recycle-bin/unused-item-timeout-rules", jwt=jwt)

    assert response.status_code == 200
    assert response.json() == {"rules": stub}


def test_create_unused_item_timeout_rule_accepts_webapp_payload(
    monkeypatch, test_client
):
    """Apiv4 schema and the webapp admin form must agree on the field
    set. Pre-fix the schema required ``timeout`` / ``enabled`` and
    silently dropped ``op`` / ``cutoff_time`` / ``priority``, so every
    submit from ``recycle_bin_config.js`` 422-ed.

    Apiv3 reference: ``main:api/src/api/schemas/unused_item_timeout.yml``
    requires ``name`` / ``op`` / ``cutoff_time`` / ``priority``;
    ``cutoff_time`` is nullable. Pin the exact webapp payload shape so
    the contract can't drift again."""
    jwt = MockJWT()
    captured = {}

    def fake_create(data):
        captured.update(data)
        return "rule-new"

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.create_unused_item_timeout_rule",
        staticmethod(fake_create),
    )

    response = test_client(
        url="/items/recycle-bin/unused-item-timeout-rules",
        method="POST",
        body={
            "name": "Old desktops",
            "description": "Older than 1 month",
            "op": "send_unused_desktops_to_recycle_bin",
            "cutoff_time": 1,
            "priority": 10,
        },
        jwt=jwt,
    )

    assert response.status_code == 201
    assert response.json() == {"id": "rule-new"}
    assert captured["name"] == "Old desktops"
    assert captured["op"] == "send_unused_desktops_to_recycle_bin"
    assert captured["cutoff_time"] == 1
    assert captured["priority"] == 10


def test_create_unused_item_timeout_rule_accepts_null_cutoff(monkeypatch, test_client):
    """``cutoff_time`` is nullable in apiv3 (``nullable: true``) and the
    webapp sends ``null`` to mean "no automatic cutoff"."""
    jwt = MockJWT()
    captured = {}

    def fake_create(data):
        captured.update(data)
        return "rule-null"

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.create_unused_item_timeout_rule",
        staticmethod(fake_create),
    )

    response = test_client(
        url="/items/recycle-bin/unused-item-timeout-rules",
        method="POST",
        body={
            "name": "Never expire",
            "description": "",
            "op": "send_unused_desktops_to_recycle_bin",
            "cutoff_time": None,
            "priority": 0,
        },
        jwt=jwt,
    )

    assert response.status_code == 201
    assert captured["cutoff_time"] is None


def test_create_unused_item_timeout_rule_defaults_allowed_to_nobody(
    monkeypatch, test_client
):
    """The webapp form sends no ``allowed``: the rule must be stored with
    all four keys False, so it matches nobody until it is configured."""
    jwt = MockJWT()
    captured = {}

    def fake_create(data):
        captured.update(data)
        return "rule-new"

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.create_unused_item_timeout_rule",
        staticmethod(fake_create),
    )

    response = test_client(
        url="/items/recycle-bin/unused-item-timeout-rules",
        method="POST",
        body={
            "name": "Old desktops",
            "description": "",
            "op": "send_unused_desktops_to_recycle_bin",
            "cutoff_time": 1,
            "priority": 10,
        },
        jwt=jwt,
    )

    assert response.status_code == 201
    assert captured["allowed"] == {
        "users": False,
        "groups": False,
        "categories": False,
        "roles": False,
    }


def test_update_unused_item_timeout_rule_persists_priority(monkeypatch, test_client):
    """Webapp PUT sends the same payload shape as POST. Pin that
    ``priority`` and ``cutoff_time`` reach the helper."""
    jwt = MockJWT()
    captured = {}

    def fake_update(rule_id, data):
        captured["rule_id"] = rule_id
        captured.update(data)

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.update_unused_item_timeout_rule",
        staticmethod(fake_update),
    )

    response = test_client(
        url="/item/recycle-bin/unused-item-timeout-rule/rule-1",
        method="PUT",
        body={
            "name": "Old desktops v2",
            "description": "Updated",
            "op": "send_unused_desktops_to_recycle_bin",
            "cutoff_time": 12,
            "priority": 20,
        },
        jwt=jwt,
    )

    assert response.status_code == 204
    assert captured["rule_id"] == "rule-1"
    assert captured["priority"] == 20
    assert captured["cutoff_time"] == 12


def test_get_system_cutoff_time(monkeypatch, test_client):
    jwt = MockJWT()  # admin → route passes category_id=None
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_system_cutoff_time",
        staticmethod(lambda category_id=None: 60),
    )

    response = test_client(url="/item/recycle-bin/system/cutoff-time", jwt=jwt)

    assert response.status_code == 200
    assert response.json()["recycle_bin_cuttoff_time"] == 60


def test_get_system_cutoff_time_manager(monkeypatch, test_client):
    """Managers get the {category, system} breakdown the webapp reads to cap
    the dropdown; the response schema must not narrow it to a bare int."""
    jwt = MockJWT(role_id="manager", category_id="cat-1")
    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_system_cutoff_time",
        staticmethod(lambda category_id=None: {"category": 24, "system": 48}),
    )

    response = test_client(
        url="/item/recycle-bin/system/cutoff-time",
        jwt=jwt,
        db_tables_data={"categories": [{"id": "cat-1", "maintenance": False}]},
    )

    assert response.status_code == 200
    assert response.json()["recycle_bin_cuttoff_time"] == {
        "category": 24,
        "system": 48,
    }


def test_set_system_cutoff_time(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_set(cutoff_time, category_id=None):
        captured["cutoff_time"] = cutoff_time
        captured["category_id"] = category_id

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.set_system_cutoff_time",
        staticmethod(fake_set),
    )

    response = test_client(
        url="/item/recycle-bin/system/cutoff-time",
        method="PUT",
        body={"recycle_bin_cuttoff_time": 90},
        jwt=jwt,
    )

    assert response.status_code == 200
    assert captured == {"cutoff_time": 90, "category_id": None}


def test_get_admin_recycle_bin_entries_filtered_by_status(monkeypatch, test_client):
    jwt = MockJWT()
    captured = {}

    def fake_get_item_count(category_id=None, status=None):
        captured["category_id"] = category_id
        captured["status"] = status
        return []

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.get_item_count",
        staticmethod(fake_get_item_count),
    )

    response = test_client(
        url="/items/recycle-bin/admin-entries?status=deleted", jwt=jwt
    )

    assert response.status_code == 200
    assert captured == {"category_id": None, "status": "deleted"}


def test_recycle_bin_add_unused_items_invokes_service(monkeypatch, test_client):
    """Pre-fix the route called the non-existent
    ``RecycleBinService.delete_item`` and swallowed the
    ``AttributeError`` via ``except Exception: pass``. The endpoint
    returned 200 every night and the bin stayed empty.

    Pin that the route now invokes ``RecycleBinService.recycle_unused_items``
    via ``asyncio.to_thread`` and surfaces failures as 500 (no silent
    swallow). Mirror of apiv3
    ``main:api/src/api/views/RecycleBinView.py:599-672``.
    """
    jwt = MockJWT(role_id="admin")
    calls = {"count": 0}

    def fake_recycle_unused_items():
        calls["count"] += 1

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.recycle_unused_items",
        staticmethod(fake_recycle_unused_items),
    )

    response = test_client(
        url="/items/recycle-bin/unused-items", method="POST", jwt=jwt
    )

    assert response.status_code == 204
    assert calls == {"count": 1}


def test_recycle_bin_add_unused_items_surfaces_errors(monkeypatch, test_client):
    """The pre-fix route had ``except Exception: pass`` inside the
    per-desktop loop. Pin that errors propagating out of the service
    layer now surface as 500 — the scheduler MUST see them so admins
    notice when the cron is broken."""
    jwt = MockJWT(role_id="admin")

    def fake_recycle_unused_items():
        raise RuntimeError("rdb unreachable")

    monkeypatch.setattr(
        "api.services.recycle_bin.RecycleBinService.recycle_unused_items",
        staticmethod(fake_recycle_unused_items),
    )

    response = test_client(
        url="/items/recycle-bin/unused-items", method="POST", jwt=jwt
    )

    assert response.status_code == 500
