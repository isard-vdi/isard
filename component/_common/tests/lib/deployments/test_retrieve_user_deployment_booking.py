# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def deployment(monkeypatch):
    monkeypatch.setattr(DP, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(DP), "_rdb_connection", property(lambda self: MagicMock(name="conn"))
    )
    tbl = MagicMock(name="r.table")
    tbl.get.return_value.pluck.return_value.run.return_value = {
        "id": "dep-1",
        "name": "GPU deployment",
        "tag_visible": True,
        "user": "owner-1",
    }
    monkeypatch.setattr(mod.r, "table", lambda name: tbl)
    monkeypatch.setattr(
        mod.Caches,
        "get_document",
        classmethod(
            lambda cls, table, item_id, keys=None, **kw: {
                "id": item_id,
                "name": item_id,
            }
        ),
    )


@pytest.mark.parametrize("needs_booking", [True, False])
def test_user_deployment_carries_the_deployment_booking(
    deployment, monkeypatch, needs_booking
):
    booking = {
        "needs_booking": needs_booking,
        "next_booking_start": None,
        "next_booking_end": None,
        "booking_id": False,
    }
    monkeypatch.setattr(DP, "_parse_booking", classmethod(lambda cls, _id: booking))

    info = DP.retrieve_user_deployment("dep-1", "user-1")

    assert {k: info[k] for k in booking} == booking
    assert info["user"]["id"] == "user-1"
    assert info["owner"]["id"] == "owner-1"
