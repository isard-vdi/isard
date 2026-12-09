# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deleting a media finds and detaches it from every domain and deployment, as an iso or as a floppy."""

import contextlib
import os
import uuid

import pytest
from isardvdi_common.connections.rethink_shared_connection import (
    RethinkSharedConnection,
)
from isardvdi_common.lib.domains.domains import DomainsProcessed
from isardvdi_common.lib.media import media as media_module
from isardvdi_common.lib.media.media import MediaProcessed
from rethinkdb import r

RETHINKDB_ADDRESS = os.environ.get("ISARD_TEST_RETHINKDB", "")

pytestmark = pytest.mark.skipif(
    not RETHINKDB_ADDRESS, reason="ISARD_TEST_RETHINKDB is unset"
)

MEDIA = "media-1"


def _domain(id, kind, isos, floppies, status="Stopped"):
    return {
        "id": id,
        "kind": kind,
        "name": id,
        "status": status,
        "user": "user-1",
        "create_dict": {
            "hardware": {
                "isos": [{"id": m} for m in isos],
                "floppies": [{"id": m} for m in floppies],
            }
        },
    }


def _deployment(id, isos, floppies):
    return {
        "id": id,
        "user": "user-1",
        "create_dict": [
            {
                "hardware": {
                    "isos": [{"id": m} for m in isos],
                    "floppies": [{"id": m} for m in floppies],
                }
            }
        ],
    }


@pytest.fixture(scope="module")
def database():
    host, _, port = RETHINKDB_ADDRESS.partition(":")
    name = f"media_{uuid.uuid4().hex[:10]}"
    conn = r.connect(host=host, port=int(port or 28015), db=name)
    r.db_create(name).run(conn)
    for table in ("domains", "deployments", "users", "groups", "categories"):
        r.table_create(table).run(conn)
    # The indexes as the database upgrade defines them.
    r.table("domains").index_create(
        "media_ids",
        lambda domain: domain["create_dict"]["hardware"]["isos"].concat_map(
            lambda data: [data["id"]]
        ),
        multi=True,
    ).run(conn)
    r.table("deployments").index_create(
        "isos",
        lambda domain: domain["create_dict"].concat_map(
            lambda data: data["hardware"]["isos"].concat_map(lambda iso: [iso["id"]])
        ),
        multi=True,
    ).run(conn)
    r.table("domains").index_wait().run(conn)
    r.table("deployments").index_wait().run(conn)
    r.table("categories").insert({"id": "cat-1", "name": "Category"}).run(conn)
    r.table("groups").insert({"id": "grp-1", "name": "Group"}).run(conn)
    r.table("users").insert(
        {
            "id": "user-1",
            "name": "User One",
            "username": "user1",
            "role": "user",
            "group": "grp-1",
            "category": "cat-1",
        }
    ).run(conn)
    yield conn
    r.db_drop(name).run(conn)
    conn.close()


@pytest.fixture
def conn(database, monkeypatch):
    r.table("domains").delete().run(database)
    r.table("deployments").delete().run(database)
    r.table("domains").insert(
        [
            _domain("desktop-iso", "desktop", [MEDIA, "iso-keep"], []),
            _domain("desktop-floppy", "desktop", ["iso-keep"], [MEDIA, "fd-keep"]),
            _domain("template-floppy", "template", [], [MEDIA]),
            _domain("desktop-unrelated", "desktop", ["iso-keep"], ["fd-keep"]),
        ]
    ).run(database)
    r.table("deployments").insert(
        [
            _deployment("deployment-iso", [MEDIA], []),
            _deployment("deployment-floppy", ["iso-keep"], [MEDIA, "fd-keep"]),
        ]
    ).run(database)
    monkeypatch.setattr(RethinkSharedConnection, "_rdb_context", contextlib.nullcontext)
    monkeypatch.setattr(RethinkSharedConnection, "_rdb_connection", database)
    return database


def _hardware(conn, table, id):
    create_dict = r.table(table).get(id)["create_dict"].run(conn)
    hardware = (
        create_dict[0]["hardware"]
        if table == "deployments"
        else create_dict["hardware"]
    )
    return {
        "isos": [m["id"] for m in hardware["isos"]],
        "floppies": [m["id"] for m in hardware["floppies"]],
    }


def test_the_desktop_list_includes_domains_carrying_the_media_as_a_floppy(conn):
    desktops = MediaProcessed.get_desktops_with_media(MEDIA)

    assert sorted(d["id"] for d in desktops) == [
        "desktop-floppy",
        "desktop-iso",
        "template-floppy",
    ]


@pytest.mark.parametrize(
    "table, id, expected",
    [
        pytest.param(
            "domains",
            "desktop-iso",
            {"isos": ["iso-keep"], "floppies": []},
            id="domain-iso",
        ),
        pytest.param(
            "domains",
            "desktop-floppy",
            {"isos": ["iso-keep"], "floppies": ["fd-keep"]},
            id="domain-floppy",
        ),
        pytest.param(
            "domains",
            "template-floppy",
            {"isos": [], "floppies": []},
            id="template-floppy",
        ),
        pytest.param(
            "domains",
            "desktop-unrelated",
            {"isos": ["iso-keep"], "floppies": ["fd-keep"]},
            id="domain-unrelated",
        ),
        pytest.param(
            "deployments",
            "deployment-iso",
            {"isos": [], "floppies": []},
            id="deployment-iso",
        ),
        pytest.param(
            "deployments",
            "deployment-floppy",
            {"isos": ["iso-keep"], "floppies": ["fd-keep"]},
            id="deployment-floppy",
        ),
    ],
)
def test_unassigning_the_media_detaches_it_as_an_iso_and_as_a_floppy(
    conn, table, id, expected
):
    DomainsProcessed.unassign_resource_from_desktops_and_deployments(
        "media", {"id": MEDIA}
    )

    assert _hardware(conn, table, id) == expected


class SpyDesktopEvents:
    stopped = []
    updated = []

    @classmethod
    def desktop_stop(cls, desktop_id, force=False, wait_seconds=0):
        cls.stopped.append(desktop_id)

    @classmethod
    def desktop_updating(cls, desktop_id):
        cls.updated.append(desktop_id)


def test_removing_the_media_updates_every_domain_that_carried_it(conn, monkeypatch):
    monkeypatch.setattr(SpyDesktopEvents, "stopped", [])
    monkeypatch.setattr(SpyDesktopEvents, "updated", [])
    monkeypatch.setattr(media_module, "DesktopEvents", SpyDesktopEvents)

    MediaProcessed.remove_from_desktops(MEDIA)

    assert sorted(SpyDesktopEvents.updated) == [
        "desktop-floppy",
        "desktop-iso",
        "template-floppy",
    ]
