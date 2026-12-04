#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""B8: a deployment booking must reserve one unit per desktop.

``Bookings._get_reservables`` counted the deployment's users with
``get_selected_users(payload, allowed, "")`` -- no deployment id and an empty
desktop name -- which drops every user that already has a desktop. The
deployment has just created one for each, so the count was 0, the booking was
stored with ``units: 0`` and the planner set aside a single unit regardless of
the class size. These run the real ``get_selected_users`` over a stubbed db so
the count difference is the code's, not a mock's.
"""

import contextlib
from unittest.mock import MagicMock

import pytest


class _Chain:
    """Swallows the whole ReQL chain and returns the rows it was built with."""

    def __init__(self, rows):
        self._rows = rows

    def get(self, *a, **k):
        return self

    def get_all(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def pluck(self, *a, **k):
        return self

    def run(self, _conn):
        return self._rows


DEPLOYMENT = {
    "name": "class deployment",
    "user": "owner",
    "allowed": {"users": ["u1", "u2"], "groups": False},
    # one desktop recipe, pinned to a vGPU; the deployment expands it per user.
    "create_dict": [{"reservables": {"vgpus": ["NVIDIA-T4-2Q"]}}],
}
USERS = [
    {"id": "u1", "username": "a", "category": "c", "group": "g"},
    {"id": "u2", "username": "b", "category": "c", "group": "g"},
]
# Both users already own their deployment desktop -- the B8 trap.
EXISTING_DESKTOPS = [
    {"id": "d1", "user": "u1", "username": "a"},
    {"id": "d2", "user": "u2", "username": "b"},
]


@pytest.fixture
def stub(monkeypatch):
    from isardvdi_common.helpers import bookings as bmod
    from isardvdi_common.lib.deployments import deployment_users as dumod

    def table_router(name):
        if name == "deployments":
            return _Chain(DEPLOYMENT)
        if name == "users":
            return _Chain(USERS)
        if name == "domains":
            return _Chain(EXISTING_DESKTOPS)
        return _Chain([])

    # ``r`` is the shared rethinkdb singleton imported into both modules.
    monkeypatch.setattr(bmod.r, "table", table_router)
    monkeypatch.setattr(bmod.r, "args", lambda x: x)
    for cls in (bmod.Bookings, dumod.DeploymentUsers):
        monkeypatch.setattr(
            cls, "_rdb_context", classmethod(lambda cls: contextlib.nullcontext())
        )
        monkeypatch.setattr(
            type(cls), "_rdb_connection", property(lambda self: MagicMock(name="conn"))
        )
    monkeypatch.setattr(
        bmod.Helpers,
        "gen_payload_from_user",
        classmethod(
            lambda cls, user_id: {
                "role_id": "admin",
                "user_id": user_id,
                "category_id": "c",
            }
        ),
    )
    return bmod


def test_deployment_reserves_one_unit_per_desktop(stub):
    reservables, units, name = stub.Bookings._get_reservables("deployment", "dep1")
    assert reservables == {"vgpus": ["NVIDIA-T4-2Q"]}
    assert units == 2  # one per desktop (two users), not 0
    assert name == "class deployment"
