# SPDX-License-Identifier: AGPL-3.0-or-later

"""Admin vGPU placement route: admin-only, validated, and a 404 for an unknown reservable."""

import pytest
from tests.routes.helpers import MockJWT

_VGPUS = [
    {"id": "NVIDIA-A40-8Q", "name": "A40-8Q", "model": "A40", "placement": "pack"},
]


class TestReservablePlacement:
    pytestmark = pytest.mark.clear_cache

    PUT_URL = "/admin/reservables/vgpu/NVIDIA-A40-8Q/placement"

    def test_admin_sets_placement(self, test_client):
        response = test_client(
            url=self.PUT_URL,
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"placement": "spread"},
            db_tables_data={"reservables_vgpus": _VGPUS},
        )
        assert response.status_code == 204

    def test_unknown_reservable_is_404_not_204(self, test_client):
        response = test_client(
            url="/admin/reservables/vgpu/does-not-exist/placement",
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"placement": "spread"},
            db_tables_data={"reservables_vgpus": _VGPUS},
        )
        assert response.status_code == 404

    def test_rejects_an_invalid_placement(self, test_client):
        response = test_client(
            url=self.PUT_URL,
            method="PUT",
            jwt=MockJWT(role_id="admin"),
            body={"placement": "bogus"},
            db_tables_data={"reservables_vgpus": _VGPUS},
        )
        # apiv4 maps all request-body validation errors to 400 (global handler).
        assert response.status_code == 400

    def test_manager_cannot_set(self, test_client):
        response = test_client(
            url=self.PUT_URL,
            method="PUT",
            jwt=MockJWT(role_id="manager", category_id="default"),
            body={"placement": "spread"},
            db_tables_data={"reservables_vgpus": _VGPUS},
        )
        assert response.status_code == 403
