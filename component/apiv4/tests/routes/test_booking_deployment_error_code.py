# SPDX-License-Identifier: AGPL-3.0-or-later

"""Error code of the foreign-deployment priority guard."""

import pytest
from tests.routes.test_bookings import _foreign_items_db, _stranger_jwt


def _service_must_not_run(*args, **kwargs):
    raise AssertionError("the ownership guard let the request through")


@pytest.mark.clear_cache
def test_foreign_deployment_priority_error_code_has_no_id(monkeypatch, test_client):
    monkeypatch.setattr(
        "api.services.bookings.BookingsService.get_user_priority",
        staticmethod(_service_must_not_run),
    )
    response = test_client(
        url="/items/bookings/get-priority-deployment/deployment-foreign",
        jwt=_stranger_jwt(),
        db_tables_data=_foreign_items_db(),
    )
    assert response.status_code == 403
    assert response.json()["description_code"] == "not_enough_rights_deployment"
