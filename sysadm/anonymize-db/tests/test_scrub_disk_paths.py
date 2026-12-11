# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import re

from anonymize_db.scrub import Scrubber, get_scrubbers

LOGIN = "marta.garcia.lopez"
SHORT_LOGIN = "jdoe"
DELETED_LOGIN = "pere.deleted.user"
USER_ID = "5f0c1e2a-1111-4111-8111-aaaaaaaaaaaa"
SHORT_ID = "7a7a7a7a-1111-4111-8111-aaaaaaaaaaaa"
DISK_ID = "5f0c1e2a-2222-4222-8222-bbbbbbbbbbbb"
CAT = "escola-nord"
GRP = "escola-nord-docents"
POOL_ID = "11111111-0000-4000-8000-000000000001"
LEGACY_DIR = f"/isard/groups/{CAT}/{GRP}/local/{LOGIN}"
LEGACY_ID = f"{LEGACY_DIR}/windows.qcow2"
BASE = f"/isard/templates/{CAT}/{GRP}/local/{LOGIN}/{LOGIN}-ubuntu.qcow2"
DELETED_DIR = f"/isard/groups/{CAT}/{GRP}/ldap/{DELETED_LOGIN}"
SHORT_DIR = f"/isard/groups/{CAT}/{GRP}/local/{SHORT_LOGIN}"
POOL_DIR = f"/isard/storage_pools/nvme/{CAT}/desktops"

NEEDLES = (LOGIN, SHORT_LOGIN, DELETED_LOGIN)


def _tables() -> dict[str, list[dict]]:
    return {
        "categories": [{"id": CAT, "name": "Escola Nord"}],
        "groups": [{"id": GRP, "name": "Docents", "parent_category": CAT}],
        "users": [
            {"id": USER_ID, "uid": LOGIN, "username": LOGIN, "provider": "local"},
            {"id": SHORT_ID, "uid": SHORT_LOGIN, "username": SHORT_LOGIN},
        ],
        "storage_pool": [
            {
                "id": POOL_ID,
                "name": "nvme",
                "mountpoint": "/isard/storage_pools/nvme",
                "paths": {"desktop": [{"path": "desktops", "weight": 100}]},
            }
        ],
        "storage": [
            {
                "id": DISK_ID,
                "type": "qcow2",
                "directory_path": LEGACY_DIR,
                "user_id": USER_ID,
                "parent": BASE,
                "qemu-img-info": {
                    "filename": f"{LEGACY_DIR}/{DISK_ID}.qcow2",
                    "backing-filename": BASE,
                    "full-backing-filename": f"{LEGACY_DIR}/../../../../../../{BASE}",
                    "backing-filename-format": "qcow2",
                },
            },
            {"id": LEGACY_ID, "type": "qcow2", "directory_path": LEGACY_DIR},
            {"id": "d" + DISK_ID[1:], "type": "qcow2", "directory_path": DELETED_DIR},
            {"id": "e" + DISK_ID[1:], "type": "qcow2", "directory_path": SHORT_DIR},
            {"id": "f" + DISK_ID[1:], "type": "qcow2", "directory_path": POOL_DIR},
        ],
        "domains": [
            {
                "id": "aaaaaaaa-3333-4333-8333-cccccccccccc",
                "user": USER_ID,
                "create_dict": {
                    "hardware": {
                        "disks": [
                            {"storage_id": LEGACY_ID, "file": LEGACY_ID},
                            {"file": f"{CAT}/{GRP}/local/{LOGIN}/windows.qcow2"},
                        ]
                    }
                },
                "xml": f"<domain><disk><source file='{LEGACY_ID}'/></disk></domain>",
            }
        ],
        "recycle_bin": [
            {
                "id": "rb1",
                "storages": [
                    {
                        "id": LEGACY_ID,
                        "qemu-img-info": {
                            "backing-filename": f'json:{{"file":{{"filename":"{BASE}"}}}}'
                        },
                    }
                ],
            }
        ],
        "logs_desktops": [{"id": "l1", "error": f"cannot open {LEGACY_ID}: busy"}],
    }


def _run(tables: dict[str, list[dict]]) -> dict[str, list[dict]]:
    s = Scrubber(seed=0)
    scrubbers = get_scrubbers(s)
    for name in sorted(tables):
        rows = s.defensive_sweep(name, tables[name])
        fn = scrubbers.get(name)
        tables[name] = fn(rows) if fn is not None else rows
    for rows in tables.values():
        s.cross_table_rewrite(rows)
    return tables


def test_no_login_survives_in_any_disk_path():
    blob = json.dumps(_run(_tables()))
    for needle in NEEDLES:
        assert needle not in blob, f"login leaked: {needle!r}"


def test_login_component_takes_the_users_new_name():
    out = _run(_tables())
    users = {u["id"]: u["username"] for u in out["users"]}
    st = out["storage"]
    assert st[0]["directory_path"] == (
        f"/isard/groups/{CAT}/{GRP}/local/{users[USER_ID]}"
    )
    assert st[3]["directory_path"].endswith(f"/local/{users[SHORT_ID]}")
    assert re.fullmatch(
        rf"/isard/groups/{CAT}/{GRP}/ldap/x-[0-9a-f]{{12}}", st[2]["directory_path"]
    )


def test_uuid_file_names_and_structure_are_kept():
    st = _run(_tables())["storage"][0]
    assert st["id"] == DISK_ID
    assert st["qemu-img-info"]["filename"] == f"{st['directory_path']}/{DISK_ID}.qcow2"
    assert st["qemu-img-info"]["backing-filename-format"] == "qcow2"


def test_same_path_gets_one_replacement_everywhere():
    out = _run(_tables())
    new_id = out["storage"][1]["id"]
    new_base = out["storage"][0]["qemu-img-info"]["backing-filename"]
    assert new_id != LEGACY_ID and new_id.endswith(".qcow2")
    assert new_id.startswith(out["storage"][1]["directory_path"] + "/")
    disk = out["domains"][0]["create_dict"]["hardware"]["disks"][0]
    assert disk["storage_id"] == disk["file"] == new_id
    relative = out["domains"][0]["create_dict"]["hardware"]["disks"][1]["file"]
    assert new_id.endswith("/" + relative)
    assert f"<source file='{new_id}'/>" in out["domains"][0]["xml"]
    assert out["recycle_bin"][0]["storages"][0]["id"] == new_id
    assert (
        new_base
        in out["recycle_bin"][0]["storages"][0]["qemu-img-info"]["backing-filename"]
    )
    assert out["storage"][0]["parent"] == new_base
    assert out["logs_desktops"][0]["error"] == f"cannot open {new_id}: busy"


def test_pool_paths_stay_coherent_with_the_pool_row():
    out = _run(_tables())
    mountpoint = out["storage_pool"][0]["mountpoint"]
    assert out["storage"][4]["directory_path"] == f"{mountpoint}/{CAT}/desktops"
