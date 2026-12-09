# SPDX-License-Identifier: AGPL-3.0-or-later

"""dig-holes goes from the API through the storage worker and back to the row."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from isardvdi_apiv4_client.api.role_advanced import create_template
from isardvdi_apiv4_client.api.role_manager import admin_get_templates
from isardvdi_apiv4_client.api.role_user import create_desktop, get_desktop_details
from isardvdi_apiv4_client.models.allowed_base_input import AllowedBaseInput
from isardvdi_apiv4_client.models.create_desktop_request import CreateDesktopRequest
from isardvdi_apiv4_client.models.new_template_request import NewTemplateRequest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers.client import IsardClient
from .helpers.responses import created_id, expect
from .helpers.seed import SEEDED_TEMPLATE_ID, derivable
from .helpers.waits import poll_for

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

CREATE_TIMEOUT = int(os.environ.get("E2E_CREATE_TIMEOUT", "180"))
DIG_TIMEOUT = int(os.environ.get("E2E_DIG_HOLES_TIMEOUT", "180"))
TASK_DONE = {"finished", "failed", "canceled"}


def _connect():
    host = os.environ.get("RETHINKDB_HOST", "isard-db")
    port = int(os.environ.get("RETHINKDB_PORT", "28015"))
    try:
        return r.connect(
            **rethink_connect_kwargs(
                host=host, port=port, db=os.environ.get("RETHINKDB_DB", "isard")
            )
        )
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"RethinkDB not reachable at {host}:{port}: {exc}")


def _in_storage(*argv: str, timeout: int = 60) -> str | None:
    if shutil.which("docker") is None:
        return None
    try:
        out = subprocess.run(
            ["docker", "exec", "isard-storage", *argv],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout


def _sha256(path: str) -> str | None:
    out = _in_storage("sha256sum", path)
    return out.split()[0] if out else None


INFLATE_MIB = int(os.environ.get("E2E_DIG_HOLES_INFLATE_MIB", "256"))


def _inflate(path: str) -> None:
    # Same bytes, but the zero blocks of the first INFLATE_MIB become allocated.
    # dd reads each block before it writes it back at the same offset, so the
    # rewrite needs no copy beside the disk: an interrupted run leaves nothing
    # behind and never costs more than INFLATE_MIB, whatever the disk's size.
    _in_storage(
        "dd",
        f"if={path}",
        f"of={path}",
        "bs=1M",
        f"count={INFLATE_MIB}",
        "conv=notrunc",
        "status=none",
        timeout=DIG_TIMEOUT,
    )


@pytest.mark.real
@pytest.mark.slow
def test_dig_holes_keeps_the_content_and_hands_the_disk_back(
    admin_client: IsardClient, test_namespace: str
):
    templates = derivable(
        expect(admin_get_templates.sync_detailed(client=admin_client.apiv4()))
    )
    assert templates, "no derivable template seeded"
    desktop_id = created_id(
        create_desktop.sync_detailed(
            client=admin_client.apiv4(),
            body=CreateDesktopRequest(
                template_id=templates[0].id,
                name=f"{test_namespace}dig_holes",
                description="",
            ),
        )
    )
    admin_client.poll_desktop_status(
        desktop_id, want={"Stopped"}, max_wait=CREATE_TIMEOUT
    )
    details = expect(
        get_desktop_details.sync_detailed(
            desktop_id=desktop_id, client=admin_client.apiv4()
        )
    )
    storage_id = details.disks[0].id

    conn = _connect()
    try:
        row = r.table("storage").get(storage_id).run(conn)
        path = f"{row['directory_path']}/{storage_id}.{row.get('type', 'qcow2')}"
        _inflate(path)
        digest = _sha256(path)

        url = f"/api/v4/item/storage/{storage_id}/dig-holes/priority/default"
        # a fresh disk is still measured by the task its creation queued
        resp = poll_for(
            lambda: admin_client.raw("PUT", f"{url}?verify=true"),
            accept=lambda x: x.status_code != 428
            or x.json().get("description_code") != "storage_pending_task",
            timeout=DIG_TIMEOUT,
            interval=2.0,
            message=f"storage {storage_id} kept a pending task",
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
        task = poll_for(
            lambda: admin_client.get(f"/api/v4/task/{task_id}"),
            accept=lambda t: (t or {}).get("status") in TASK_DONE,
            timeout=DIG_TIMEOUT,
            interval=2.0,
            message=f"dig_holes task {task_id} did not end",
        )
        assert task["status"] == "finished", task
        result = task["result"]
        assert result["verified"] is True, result
        assert result["after"] <= result["before"], result
        assert result["reclaimed"] == result["before"] - result["after"], result

        row = poll_for(
            lambda: r.table("storage").get(storage_id).run(conn),
            accept=lambda s: s["status"] == "ready"
            and (s.get("qemu-img-info") or {}).get("actual-size") == result["after"],
            timeout=DIG_TIMEOUT,
            interval=2.0,
            message=f"storage {storage_id} did not come back measured",
        )
        assert "dig_holes" not in (row.get("pending_actions") or {})
        admin_client.poll_desktop_status(desktop_id, want={"Stopped"}, max_wait=60)

        if digest is not None:
            assert _sha256(path) == digest, "dig_holes changed what the disk reads"
    finally:
        conn.close()


@pytest.mark.real
def test_dig_holes_refuses_an_unknown_priority(admin_client: IsardClient):
    resp = admin_client.raw(
        "PUT", "/api/v4/item/storage/does-not-exist/dig-holes/priority/urgent"
    )
    assert resp.status_code == 400, resp.text


def _desktop(admin_client: IsardClient, template_id: str, name: str) -> str:
    desktop_id = created_id(
        create_desktop.sync_detailed(
            client=admin_client.apiv4(),
            body=CreateDesktopRequest(
                template_id=template_id, name=name, description=""
            ),
        )
    )
    admin_client.poll_desktop_status(
        desktop_id, want={"Stopped"}, max_wait=CREATE_TIMEOUT
    )
    return desktop_id


def _derived_template_disk(admin_client: IsardClient, conn, name: str) -> str:
    # a template of its own: under a shared one another test's desktop may be running
    source_id = _desktop(admin_client, SEEDED_TEMPLATE_ID, f"{name}_src")
    template_id = created_id(
        create_template.sync_detailed(
            client=admin_client.apiv4(),
            body=NewTemplateRequest(
                desktop_id=source_id,
                name=f"{name}_tmpl",
                description="",
                allowed=AllowedBaseInput(users=False, groups=False),
                enabled=True,
            ),
        )
    )
    admin_client.wait_for_template_created(
        source_desktop_id=source_id, template_id=template_id, max_wait=CREATE_TIMEOUT
    )
    _desktop(admin_client, template_id, name)
    domain = r.table("domains").get(template_id).run(conn)
    return domain["create_dict"]["hardware"]["disks"][0]["storage_id"]


def _put_once_free(admin_client: IsardClient, url: str, storage_id: str):
    return poll_for(
        lambda: admin_client.raw("PUT", url),
        accept=lambda x: x.status_code != 428
        or x.json().get("description_code") != "storage_pending_task",
        timeout=DIG_TIMEOUT,
        interval=2.0,
        message=f"storage {storage_id} kept a pending task",
    )


def _ended(admin_client: IsardClient, task_id: str, message: str) -> dict:
    return poll_for(
        lambda: admin_client.get(f"/api/v4/task/{task_id}"),
        accept=lambda t: (t or {}).get("status") in TASK_DONE,
        timeout=DIG_TIMEOUT,
        interval=2.0,
        message=message,
    )


@pytest.mark.real
@pytest.mark.slow
def test_dig_holes_digs_a_template_base_on_a_verified_copy(
    admin_client: IsardClient, test_namespace: str
):
    conn = _connect()
    try:
        storage_id = _derived_template_disk(
            admin_client, conn, f"{test_namespace}dig_base"
        )
        row = r.table("storage").get(storage_id).run(conn)
        path = f"{row['directory_path']}/{storage_id}.{row.get('type', 'qcow2')}"
        digest = _sha256(path)

        resp = _put_once_free(
            admin_client,
            f"/api/v4/item/storage/{storage_id}/dig-holes/priority/low",
            storage_id,
        )
        assert resp.status_code == 200, resp.text
        task = _ended(
            admin_client,
            resp.json()["task_id"],
            "the dig of the template base did not end",
        )
        assert task["status"] == "finished", task
        # a base its descendants read is dug on a copy, kept only once it verifies
        prepared = task["result"]
        assert prepared["change"] == "dig_holes", task
        assert prepared["compare"] == "Images are identical.", task
        assert "corruptions" not in prepared["check"], task
        assert prepared["copy_allocated"] <= prepared["allocated"], task
        row = poll_for(
            lambda: r.table("storage").get(storage_id).run(conn),
            accept=lambda s: "swap_base" in (s.get("pending_actions") or {}),
            timeout=DIG_TIMEOUT,
            interval=2.0,
            message=f"storage {storage_id} recorded no prepared copy",
        )
        assert row["status"] == "ready", row
        if digest is not None:
            assert _sha256(path) == digest, "preparing the copy wrote the base"

        resp = _put_once_free(
            admin_client,
            f"/api/v4/item/storage/{storage_id}/base-change/apply",
            storage_id,
        )
        assert resp.status_code == 200, resp.text
        task = _ended(
            admin_client, resp.json()["task_id"], "the swap of the base did not end"
        )
        assert task["status"] == "finished", task
        swapped = task["result"]
        assert swapped["reclaimed"] == swapped["before"] - swapped["after"], task
        assert not swapped["unopenable"], task
        row = poll_for(
            lambda: r.table("storage").get(storage_id).run(conn),
            accept=lambda s: s["status"] == "ready"
            and "swap_base" not in (s.get("pending_actions") or {})
            and (s.get("qemu-img-info") or {}).get("actual-size") == swapped["after"],
            timeout=DIG_TIMEOUT,
            interval=2.0,
            message=f"storage {storage_id} did not come back swapped and measured",
        )
        assert "dig_holes" not in (row.get("pending_actions") or {})
        if digest is not None:
            assert _sha256(path) == digest, "the swap changed what the base reads"
    finally:
        conn.close()


@pytest.mark.real
def test_a_batch_dig_answers_each_id(admin_client: IsardClient):
    body = admin_client.put(
        "/api/v4/items/storage/dig-holes",
        json_body={"ids": ["does-not-exist-1", "does-not-exist-2"]},
    )
    assert body["queued"] == 0, body
    assert [x["storage_id"] for x in body["results"]] == [
        "does-not-exist-1",
        "does-not-exist-2",
    ]
    assert all(x["description_code"] for x in body["results"]), body
    assert all(x["task_id"] is None for x in body["results"]), body
