#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Guards on ``DesktopsProcessed.check_current_plan`` — the booking gate.

A bookable desktop can only start if it currently sits inside an active
plan. When it does not, the reject differs by whether the desktop belongs
to a deployment:

* no active plan + deployment desktop -> reject (L1832) needs_deployment_booking;
* no active plan + standalone desktop -> reject (L1838) current_plan_doesnt_match;
* an active plan (starts at/before now) -> returned unchanged.

``check_current_plan`` runs unmocked; only the bookings lookup and the
document lookup are stubbed, so the accept/reject decision is real code.
"""

from datetime import datetime, timezone

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.domains.desktops import desktops as mod

DP = mod.DesktopsProcessed


@pytest.fixture
def env(monkeypatch):
    """Stub the plan lookup and the domain document; tests set both."""
    state = {"plan": [], "desktop": {"tag": False}}
    monkeypatch.setattr(
        mod.BookingsProcessed,
        "get_item_bookings",
        staticmethod(lambda *a, **k: state["plan"]),
    )
    monkeypatch.setattr(
        mod.Caches, "get_document", classmethod(lambda cls, t, d: state["desktop"])
    )
    state["booking"] = None
    monkeypatch.setattr(
        DP, "_booking_running_now", classmethod(lambda cls, d: state["booking"])
    )
    return state


class TestCheckCurrentPlanGuards:
    def test_no_plan_deployment_desktop_rejected(self, env):
        env["plan"] = []
        env["desktop"] = {"tag": "dep-1"}
        with pytest.raises(Error) as exc:
            DP.check_current_plan({"user_id": "u-1"}, "d-1")
        assert exc.value.error["description_code"] == "needs_deployment_booking"

    def test_no_plan_standalone_desktop_rejected(self, env):
        env["plan"] = []
        env["desktop"] = {"tag": False}
        with pytest.raises(Error) as exc:
            DP.check_current_plan({"user_id": "u-1"}, "d-1")
        assert exc.value.error["description_code"] == "current_plan_doesnt_match"

    def test_active_plan_is_returned(self, env):
        # A plan already started (start <= now) -> the desktop may run.
        env["plan"] = [
            {"start": "2000-01-01T00:00+0000", "end": "2999-01-01T00:00+0000"}
        ]
        assert DP.check_current_plan({"user_id": "u-1"}, "d-1") == env["plan"]

    def test_a_booking_running_now_lets_the_desktop_start_without_availability(
        self, env
    ):
        # Its own booking took the plan's only unit, so availability is empty.
        from datetime import datetime, timezone

        env["plan"] = []
        env["booking"] = {
            "start": datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc),
            "end": datetime(2026, 11, 17, 9, 29, tzinfo=timezone.utc),
        }
        current = DP.check_current_plan({"user_id": "u-1"}, "d-1")
        assert current[0]["start"] == "2026-11-17T09:00+0000"
        assert current[0]["end"] == "2026-11-17T09:29+0000"


class TestBookingCovers:
    NOW = datetime(2026, 11, 17, 9, 10, tzinfo=timezone.utc)
    PLAN = {
        "id": "p-1",
        "start": datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc),
        "end": datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc),
    }

    def _booking(self, vgpus=("A40-24Q",), plan_ids=("p-1",)):
        return {
            "reservables": {"vgpus": list(vgpus)},
            "plans": [{"plan_id": p} for p in plan_ids],
        }

    def _desktop(self, vgpus=("A40-24Q",)):
        return {"create_dict": {"reservables": {"vgpus": list(vgpus)}}}

    def test_a_booking_for_the_current_profile_inside_its_plan_covers(self):
        plans = {"p-1": self.PLAN}
        assert DP._booking_covers(self._booking(), self._desktop(), plans, self.NOW)

    def test_a_booking_for_another_profile_does_not_cover(self):
        plans = {"p-1": self.PLAN}
        desktop = self._desktop(vgpus=("A40-48Q",))
        assert not DP._booking_covers(self._booking(), desktop, plans, self.NOW)

    def test_a_booking_whose_plan_is_gone_does_not_cover(self):
        assert not DP._booking_covers(self._booking(), self._desktop(), {}, self.NOW)

    def test_a_booking_whose_plan_does_not_span_now_does_not_cover(self):
        plan = dict(self.PLAN, end=self.NOW.replace(minute=5))
        plans = {"p-1": plan}
        assert not DP._booking_covers(self._booking(), self._desktop(), plans, self.NOW)

    def test_a_booking_without_plans_does_not_cover(self):
        booking = self._booking(plan_ids=())
        plans = {"p-1": self.PLAN}
        assert not DP._booking_covers(booking, self._desktop(), plans, self.NOW)
