# SPDX-License-Identifier: AGPL-3.0-or-later

"""The start gate sees a booking made right after a refused start."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from api.services.desktops import DesktopService
from isardvdi_common.helpers import caches as caches_module
from isardvdi_common.helpers.error_base import ErrorBase
from isardvdi_common.helpers.quotas import Quotas

SERVICE = "api.services.desktops"
DESKTOPS_LIB = "isardvdi_common.lib.domains.desktops.desktops"


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Query:
    def __init__(self, rows, item_id=None):
        self.rows = rows
        self.item_id = item_id

    def get(self, item_id):
        return _Query(self.rows, item_id)

    def without(self, *a):
        return self

    def run(self, _conn):
        row = self.rows.get(self.item_id)
        return dict(row) if row is not None else None


@pytest.fixture
def world(monkeypatch):
    desktop_id = str(uuid.uuid4())
    rows = {
        desktop_id: {
            "id": desktop_id,
            "tag": False,
            "booking_id": False,
            "create_dict": {
                "hardware": {"memory": 1048576, "vcpus": 1},
                "reservables": {"vgpus": ["NVIDIA-A40-3Q"]},
            },
        },
        "g1": {"id": "g1", "name": "g1"},
        "c1": {"id": "c1", "name": "c1"},
    }
    bookings = []
    started = []

    class _R:
        def table(self, _name):
            return _Query(rows)

    Caches = caches_module.Caches
    monkeypatch.setattr(caches_module, "r", _R())
    monkeypatch.setattr(Caches, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        Caches,
        "get_cached_user_with_names",
        classmethod(
            lambda cls, user_id: {
                "id": user_id,
                "name": user_id,
                "role": "user",
                "group": "g1",
                "category": "c1",
            }
        ),
    )
    monkeypatch.setattr(Quotas, "Get", classmethod(lambda cls, **kw: {"quota": False}))
    monkeypatch.setattr(f"{SERVICE}.RethinkDomain.exists", lambda i: True)
    monkeypatch.setattr(
        f"{SERVICE}.CommonDesktops.clean_missing_reservables", lambda i: None
    )
    monkeypatch.setattr(
        f"{SERVICE}.Helpers.gen_payload_from_user",
        lambda user_id: {"user_id": user_id, "role_id": "user"},
    )
    monkeypatch.setattr(
        f"{SERVICE}.Helpers.owns_deployment_desktop_id", lambda **k: False
    )
    monkeypatch.setattr(
        f"{DESKTOPS_LIB}.BookingsProcessed.get_cached_desktop_bookings",
        lambda item_id: list(bookings),
    )
    monkeypatch.setattr(
        f"{SERVICE}.CommonDesktops.check_current_plan", lambda **k: [{}]
    )
    monkeypatch.setattr(
        f"{SERVICE}.DesktopEvents.desktop_start",
        lambda desktop_id: started.append(desktop_id),
    )
    monkeypatch.setattr(
        f"{SERVICE}.BastionService.ensure_bastion_config_on_start", lambda i: None
    )
    monkeypatch.setattr(
        f"{SERVICE}.Logging.logs_domain_start_api", lambda *a, **k: None
    )
    monkeypatch.setattr(
        f"{SERVICE}.SchedulerHelper.add_desktop_timeouts", lambda *a: None
    )

    def book_now():
        now = datetime.now(timezone.utc)
        bookings.append({"id": "b1", "start": now, "end": now + timedelta(hours=1)})
        rows[desktop_id]["booking_id"] = "b1"
        Caches.invalidate_cache("domains", desktop_id)

    return desktop_id, book_now, started


def test_a_desktop_booked_for_now_starts_right_after_a_refused_start(world):
    desktop_id, book_now, started = world

    with pytest.raises(ErrorBase) as refused:
        DesktopService.start_desktop(desktop_id, "u1")
    assert refused.value.error["description_code"] == "desktop_not_booked"

    book_now()
    DesktopService.start_desktop(desktop_id, "u1")

    assert started == [desktop_id]
