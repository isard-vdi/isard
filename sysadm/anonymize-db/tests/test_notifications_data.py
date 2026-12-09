"""notifications_data.vars must not ship snapshotted user identity.

The real writers store display names under `desktop_owner` / `deployment_owner`
(component/apiv4/src/api/services/recycle_bin.py), keys no token in the old
`name|email|url|description|title` list matched. The cross-table pass is no net
either: IdRemap skips values shorter than MIN_REMAP_LEN, so a short display name
("Anna Puig") reached the developer verbatim.
"""

from __future__ import annotations

import json

from anonymize_db.scrub import Scrubber, get_scrubbers

REAL_OWNER = "Anna Puig"
USER_ID = "aaaaaaaa-1111-2222-3333-444444444444"


def _fixture() -> dict[str, list[dict]]:
    return {
        "notifications_data": [
            {
                "id": "nd1",
                "user_id": USER_ID,
                "notification_id": "n1",
                "item_id": "bbbbbbbb-5555-6666-7777-888888888888",
                "item_type": "desktop",
                "status": "pending",
                "vars": {
                    "desktop_owner": REAL_OWNER,
                    "deployment_owner": REAL_OWNER,
                    "desktop_name": "My Finance Desktop",
                    "accessed": 1753000000,
                },
            }
        ]
    }


def _run(tables: dict[str, list[dict]]) -> dict[str, list[dict]]:
    s = Scrubber(seed=0)
    scrubbers = get_scrubbers(s)
    for name, rows in tables.items():
        s.defensive_sweep(name, rows)
        fn = scrubbers.get(name)
        if fn is not None:
            fn(rows)
    for rows in tables.values():
        s.cross_table_rewrite(rows)
    return tables


def test_notifications_data_vars_owner_names_blanked():
    out = _run(_fixture())
    assert REAL_OWNER not in json.dumps(out)
    v = out["notifications_data"][0]["vars"]
    assert v["desktop_owner"] == ""
    assert v["deployment_owner"] == ""
    assert v["desktop_name"] == ""


def test_notifications_data_row_structure_survives():
    out = _run(_fixture())
    row = out["notifications_data"][0]
    assert row["id"] == "nd1"
    assert row["user_id"] == USER_ID
    assert row["notification_id"] == "n1"
    assert row["item_id"] == "bbbbbbbb-5555-6666-7777-888888888888"
    assert row["item_type"] == "desktop"
    assert row["status"] == "pending"
    # the placeholder keys stay so template formatting still resolves in dev
    assert set(row["vars"]) == {
        "desktop_owner",
        "deployment_owner",
        "desktop_name",
        "accessed",
    }
    assert row["vars"]["accessed"] == 1753000000
