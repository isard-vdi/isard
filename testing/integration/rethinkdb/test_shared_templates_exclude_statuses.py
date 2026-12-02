# SPDX-License-Identifier: AGPL-3.0-or-later

"""A template still being created stays out of the shared listing; one without status does not."""

import contextlib
import os
import uuid

import pytest
from isardvdi_common.helpers.alloweds import Alloweds
from rethinkdb import r

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")

pytestmark = pytest.mark.skipif(
    not RETHINKDB_ADDRESS, reason="ISARD_TEST_RETHINKDB is unset"
)

CALLER = "user-caller"
OWNER = "user-owner"


@pytest.fixture
def domains(monkeypatch):
    host, _, port = RETHINKDB_ADDRESS.partition(":")
    name = f"alloweds_{uuid.uuid4().hex[:10]}"
    admin = r.connect(host=host, port=int(port or 28015))
    r.db_create(name).run(admin)
    conn = r.connect(host=host, port=int(port or 28015), db=name)
    for table in ("domains", "users", "categories", "groups"):
        r.table_create(table).run(conn)
    r.table("domains").index_create(
        "template_enabled", lambda d: [d["kind"], d["enabled"]]
    ).run(conn)
    r.table("domains").index_wait().run(conn)
    r.table("users").insert(
        {"id": OWNER, "name": "Owner", "photo": None, "category": "cat-a"}
    ).run(conn)
    monkeypatch.setattr(
        Alloweds, "_rdb_context", classmethod(lambda cls: contextlib.nullcontext())
    )
    Alloweds._rdb_connection = conn
    yield r.table("domains"), conn
    Alloweds._rdb_connection = None
    r.db_drop(name).run(admin)
    conn.close()
    admin.close()


def _shared_template(item_id, status):
    doc = {
        "id": item_id,
        "name": item_id,
        "kind": "template",
        "enabled": True,
        "user": OWNER,
        "category": "cat-a",
        "group": "grp-a",
        "allowed": {"roles": [], "categories": False, "groups": False, "users": False},
    }
    if status is not None:
        doc["status"] = status
    return doc


def _shared_with_caller(**kwargs):
    payload = {
        "user_id": CALLER,
        "role_id": "advanced",
        "category_id": "cat-a",
        "group_id": "grp-a",
    }
    # Same arguments as TemplateService.get_user_shared_templates.
    return Alloweds.get_items_allowed(
        payload,
        table="domains",
        query_pluck=["id", "name", "user", "allowed", "status"],
        index_key="template_enabled",
        index_value=["template", True],
        order="name",
        only_in_allowed=True,
        exclude_owner_user_id=CALLER,
        **kwargs,
    )


def test_a_template_being_created_is_not_shared(domains):
    table, conn = domains
    table.insert(
        [
            _shared_template("t-creating", "CreatingTemplate"),
            _shared_template("t-stopped", "Stopped"),
            _shared_template("t-legacy", None),
        ]
    ).run(conn)
    got = _shared_with_caller(exclude_statuses=["CreatingTemplate"])
    assert sorted(i["id"] for i in got) == ["t-legacy", "t-stopped"]


def test_without_exclude_statuses_every_shared_template_is_listed(domains):
    table, conn = domains
    table.insert(
        [
            _shared_template("t-creating", "CreatingTemplate"),
            _shared_template("t-stopped", "Stopped"),
        ]
    ).run(conn)
    got = _shared_with_caller()
    assert sorted(i["id"] for i in got) == ["t-creating", "t-stopped"]


def test_exclude_statuses_composes_with_require_enabled(domains):
    table, conn = domains
    disabled = {**_shared_template("t-disabled", "Stopped"), "enabled": False}
    table.insert(
        [
            _shared_template("t-creating", "CreatingTemplate"),
            _shared_template("t-stopped", "Stopped"),
            disabled,
        ]
    ).run(conn)
    payload = {
        "user_id": CALLER,
        "role_id": "advanced",
        "category_id": "cat-a",
        "group_id": "grp-a",
    }
    got = Alloweds.get_items_allowed(
        payload,
        table="domains",
        query_merge=False,
        only_in_allowed=True,
        exclude_owner_user_id=CALLER,
        require_enabled=True,
        exclude_statuses=["CreatingTemplate"],
    )
    assert [i["id"] for i in got] == ["t-stopped"]
