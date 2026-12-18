# SPDX-License-Identifier: AGPL-3.0-or-later

"""Live contract of the admin vGPU placement route, read back from the Bookables feed."""

from __future__ import annotations

from typing import Iterator

import pytest

from .helpers.client import IsardClient

pytestmark = pytest.mark.real

BOOKABLES = "/api/v4/items/bookables/gpus"
PUT = "/api/v4/admin/reservables/vgpu/{}/placement"
MODES = {"pack", "spread", "round_robin"}
# seeded by reservables_vgpus.json
SEEDED = "NVIDIA-A10-2Q"
PASSWORD = "IsardTest1!"


def _body(resp) -> str:
    return resp.text[:300]


def _placements(client: IsardClient) -> dict:
    resp = client.raw("GET", BOOKABLES)
    assert resp.status_code == 200, f"GET {BOOKABLES}: {resp.status_code} {_body(resp)}"
    return {row["id"]: row for row in resp.json()}


def _login(username: str) -> IsardClient:
    client = IsardClient()
    client.login(username, PASSWORD, category_id="default")
    return client


@pytest.fixture
def restore_seeded(admin_client: IsardClient) -> Iterator[None]:
    before = _placements(admin_client)[SEEDED].get("placement") or "pack"
    yield
    admin_client.raw("PUT", PUT.format(SEEDED), json={"placement": before})


def test_every_bookable_carries_a_mode(admin_client: IsardClient):
    """On main: the Bookables feed has no placement field."""
    rows = _placements(admin_client)
    assert SEEDED in rows, f"seeded {SEEDED} missing from {sorted(rows)}"
    for rid, row in rows.items():
        assert (
            row.get("placement") in MODES
        ), f"{rid}: placement {row.get('placement')!r}"


def test_put_round_trips(admin_client: IsardClient, restore_seeded):
    """On main: the PUT route is a 404 and nothing is stored."""
    current = _placements(admin_client)[SEEDED]["placement"]
    target = "round_robin" if current == "spread" else "spread"
    resp = admin_client.raw("PUT", PUT.format(SEEDED), json={"placement": target})
    assert (
        resp.status_code == 204
    ), f"PUT {SEEDED} {target}: expected 204, got {resp.status_code} {_body(resp)}"
    stored = _placements(admin_client)[SEEDED]["placement"]
    assert (
        stored == target
    ), f"expected {SEEDED} placement {target!r}, read back {stored!r}"


def test_unknown_reservable_is_404_and_creates_nothing(
    admin_client: IsardClient, test_namespace: str
):
    """On main: a plain route-not-found 404 with no reservable_not_found code."""
    missing = f"{test_namespace}no-such-vgpu"
    resp = admin_client.raw("PUT", PUT.format(missing), json={"placement": "spread"})
    assert (
        resp.status_code == 404
    ), f"PUT unknown id: expected 404, got {resp.status_code} {_body(resp)}"
    assert resp.json().get("description_code") == "reservable_not_found", _body(resp)
    assert missing not in _placements(admin_client), f"{missing} was created"


def test_an_invalid_mode_is_a_400(admin_client: IsardClient, restore_seeded):
    """On main: the route is a 404, not a validation error."""
    before = _placements(admin_client)[SEEDED]["placement"]
    resp = admin_client.raw("PUT", PUT.format(SEEDED), json={"placement": "bogus"})
    assert (
        resp.status_code == 400
    ), f"PUT bogus mode: expected 400, got {resp.status_code} {_body(resp)}"
    assert resp.json().get("error") == "validation_error", _body(resp)
    after = _placements(admin_client)[SEEDED]["placement"]
    assert after == before, f"placement changed from {before!r} to {after!r}"


@pytest.mark.parametrize("username", ["manager_e2e_14", "user_e2e_15"])
def test_only_an_admin_sets_a_mode(
    admin_client: IsardClient, restore_seeded, username: str
):
    """On main: the route is a 404 for everyone, not 403."""
    before = _placements(admin_client)[SEEDED]["placement"]
    target = "round_robin" if before == "spread" else "spread"
    client = _login(username)

    resp = client.raw("PUT", PUT.format(SEEDED), json={"placement": target})
    assert (
        resp.status_code == 403
    ), f"{username} PUT: expected 403, got {resp.status_code} {_body(resp)}"
    after = _placements(admin_client)[SEEDED]["placement"]
    assert after == before, f"{username} changed placement {before!r} -> {after!r}"
