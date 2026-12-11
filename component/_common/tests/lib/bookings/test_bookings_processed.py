# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for ``BookingsProcessed`` — pins the Bug 33 remediation.

Bug 33 (load-testing rev 8): ``GET /api/v4/items/bookings/gpu`` returned
500 "Failed to retrieve GPU bookings forecast." regardless of the
booking table state. The load-testing report misdiagnosed it as a
response-model mismatch in the ``.group/.ungroup`` ReQL pipeline.
The actual root cause was simpler: ``bookings_max_units`` was
decorated with ``@classmethod`` but its body had a single positional
parameter ``bookings`` — no ``cls``. Every call from
``get_booking_profile_count_within_one_hour`` (three sites) tried to
pass two positional args to a one-arg signature and crashed with
``TypeError: bookings_max_units() takes 1 positional argument but 2
were given``. The route's ``except Exception`` swallowed the
TypeError into a generic 500.

The fix changes the decorator to ``@staticmethod`` since the function
operates only on its argument.
"""

import inspect
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.bookings.bookings import BookingsProcessed


class TestBookingsMaxUnits:
    def test_can_be_called_off_class(self):
        """The smoking gun — calling the method off the class with one
        positional arg must NOT raise TypeError. Before the fix,
        ``BookingsProcessed.bookings_max_units([])`` raised because
        the @classmethod decorator passed ``BookingsProcessed`` as the
        implicit first arg AND the test passed a list, totalling two
        args to a one-arg signature.
        """
        # If the decorator is @classmethod, this would crash. With
        # @staticmethod it's a plain call.
        result = BookingsProcessed.bookings_max_units([])
        assert result == 0

    def test_returns_zero_for_empty_input(self):
        assert BookingsProcessed.bookings_max_units([]) == 0

    def test_decorator_is_staticmethod_not_classmethod(self):
        """Pin the fix at the introspection level: the wrapper attached
        to the class must be a ``staticmethod``, not a ``classmethod``.

        Catches a future revert that "tidies up" by re-adding
        ``@classmethod``, which would silently re-introduce Bug 33.
        """
        # ``inspect.getattr_static`` returns the descriptor (not the
        # bound method), so we can check its underlying type directly.
        descriptor = inspect.getattr_static(BookingsProcessed, "bookings_max_units")
        assert isinstance(descriptor, staticmethod), (
            f"bookings_max_units must be @staticmethod; got "
            f"{type(descriptor).__name__}. See Bug 33."
        )

    def test_returns_max_units_for_single_booking(self):
        """A single booking returns its own units count (the function
        joins overlapping intervals via the ``portion`` library and
        returns the max units across all atomic interval slices)."""
        bookings = [{"id": "b1", "start": 0, "end": 100, "units": 3}]
        assert BookingsProcessed.bookings_max_units(bookings) == 3

    def test_sums_units_across_overlapping_bookings(self):
        """Two bookings overlapping in [50, 100] sum to 5 units in the
        overlap and 2 / 3 outside. The function returns the max (5).
        Pins the contract the route depends on for forecasting GPU
        capacity 30/60 minutes ahead.
        """
        bookings = [
            {"id": "b1", "start": 0, "end": 100, "units": 2},
            {"id": "b2", "start": 50, "end": 200, "units": 3},
        ]
        assert BookingsProcessed.bookings_max_units(bookings) == 5


# Helpers shared by booking-update tests
def _make_booking(start_h=11, end_h=12):
    return {
        "id": "b1",
        "item_id": "d1",
        "item_type": "desktop",
        "reservables": {"vgpus": ["NVIDIA-A40-1Q"]},
        "units": 1,
        "start": datetime(2026, 5, 1, start_h, 0, tzinfo=timezone.utc),
        "end": datetime(2026, 5, 1, end_h, 0, tzinfo=timezone.utc),
    }


def _iso(delta_min):
    """A wire-format datetime string `delta_min` minutes from now (UTC)."""
    from datetime import timedelta

    return (datetime.now(timezone.utc) + timedelta(minutes=delta_min)).strftime(
        "%Y-%m-%dT%H:%M%z"
    )


class TestExistingBookingUpdateFits:
    """Pin Bug 1 remediation — ``existing_booking_update_fits`` was
    stubbed to ``return False`` during the apiv3 → apiv4 port. Every
    call to ``PUT /item/booking/event/{id}/edit`` raised
    409 ``booking_does_not_fit_date`` regardless of input. The fix
    restores the real interval-fit check using
    ``ReservablesPlannerCompute`` class methods.
    """

    def test_not_a_constant_return_false(self):
        """Source-level guard against future re-stubbing. The function
        body must mention ``booking_provisioning`` — i.e. it must
        actually run the planner check.
        """
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )

        src = inspect.getsource(ReservablesPlannerProccess.existing_booking_update_fits)
        assert "booking_provisioning" in src, (
            "existing_booking_update_fits must call booking_provisioning; "
            "Bug 1 stub regression"
        )
        # First non-decorator, non-docstring statement must not be a literal
        # ``return False``. (Catches the original stub shape.)
        body_lines = [
            ln.strip()
            for ln in src.splitlines()
            if ln.strip()
            and not ln.strip().startswith("#")
            and not ln.strip().startswith('"')
            and not ln.strip().startswith("def ")
            and not ln.strip().startswith("@")
        ]
        assert body_lines and body_lines[0] != "return False", (
            "first statement must not be unconditional ``return False`` — "
            "that was the Bug 1 stub"
        )

    def test_signature_accepts_new_dates(self):
        """The fix extends the API to take ``new_start`` / ``new_end``
        so booking updates can validate the new window, not just the
        booking's stored dates. Pins the kwargs in the signature.
        """
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )

        sig = inspect.signature(ReservablesPlannerProccess.existing_booking_update_fits)
        assert "new_start" in sig.parameters
        assert "new_end" in sig.parameters

    def test_returns_true_when_one_plan_contains_window(self, monkeypatch):
        """Happy path — one plan covers the booking interval, function
        returns True. Mocks ``ReservablesPlannerCompute`` class methods
        so we don't hit RethinkDB.
        """
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )
        from isardvdi_common.lib.bookings.reservables_planner_compute import (
            ReservablesPlannerCompute,
        )

        plan_start = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
        plan_end = datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc)
        booking = _make_booking(start_h=11, end_h=12)

        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "payload_priority",
            classmethod(
                lambda cls, payload, reservables: {
                    "priority": {"NVIDIA-A40-1Q": 50},
                    "forbid_time": 0,
                    "max_time": 720,
                    "max_items": 10,
                }
            ),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "booking_provisioning",
            classmethod(
                lambda cls, *a, **kw: [
                    {
                        "id": "p1",
                        "start": plan_start,
                        "end": plan_end,
                        "units": 5,
                        "event_type": "available",
                    }
                ]
            ),
        )

        assert (
            ReservablesPlannerProccess.existing_booking_update_fits(
                payload={"user_id": "u1"}, booking=booking
            )
            is True
        )

    def test_returns_false_when_no_plan_covers_window(self, monkeypatch):
        """Collision path — no available plan contains the booking's
        window, function returns False.
        """
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )
        from isardvdi_common.lib.bookings.reservables_planner_compute import (
            ReservablesPlannerCompute,
        )

        booking = _make_booking(start_h=11, end_h=12)

        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "payload_priority",
            classmethod(lambda cls, payload, reservables: {"priority": {}}),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "booking_provisioning",
            classmethod(lambda cls, *a, **kw: []),
        )

        assert (
            ReservablesPlannerProccess.existing_booking_update_fits(
                payload={"user_id": "u1"}, booking=booking
            )
            is False
        )

    def test_uses_new_dates_when_provided(self, monkeypatch):
        """When ``new_start`` / ``new_end`` are passed, the validation
        runs against THOSE dates, not the booking's stored ones. This
        is the apiv3 semantic gap the apiv4 port closes — main never
        validated the new window during update.
        """
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )
        from isardvdi_common.lib.bookings.reservables_planner_compute import (
            ReservablesPlannerCompute,
        )

        booking = _make_booking(start_h=11, end_h=12)
        # Move the booking to 9:00-10:00, which is OUTSIDE the available plan
        new_start = datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc)
        new_end = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)

        captured_dates = {}

        def fake_provisioning(cls, *args, **kwargs):
            # Positional: payload, item_type, item_id, reservables, units, priority, fromDate, toDate
            captured_dates["fromDate"] = args[6]
            captured_dates["toDate"] = args[7]
            return [
                {
                    "id": "p1",
                    "start": datetime(2026, 5, 1, 11, 0, tzinfo=timezone.utc),
                    "end": datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc),
                    "units": 5,
                    "event_type": "available",
                }
            ]

        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "payload_priority",
            classmethod(lambda cls, payload, reservables: {"priority": {}}),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "booking_provisioning",
            classmethod(fake_provisioning),
        )

        result = ReservablesPlannerProccess.existing_booking_update_fits(
            payload={"user_id": "u1"},
            booking=booking,
            new_start=new_start,
            new_end=new_end,
        )
        # The new window 9-10 doesn't fit inside the 11-14 plan
        assert result is False
        # And the dates passed to booking_provisioning were the new ones
        assert captured_dates["fromDate"] == new_start
        assert captured_dates["toDate"] == new_end

    @pytest.mark.parametrize(
        ("start_h", "end_h", "fits"),
        [
            (11, 12.5, True),
            (11.5, 13, True),
            (12, 13, True),
            (12.5, 13.5, False),
            (13, 14, False),
            (13.5, 15, False),
        ],
    )
    def test_spans_adjacent_available_and_overridable_windows(
        self, monkeypatch, start_h, end_h, fits
    ):
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )
        from isardvdi_common.lib.bookings.reservables_planner_compute import (
            ReservablesPlannerCompute,
        )

        def at(hours):
            return datetime(
                2026, 5, 1, int(hours), int(hours % 1 * 60), tzinfo=timezone.utc
            )

        portions = [
            (8, 12, "available"),
            (12, 13, "overridable"),
            (13, 14, "unavailable"),
        ]
        portions.append((14, 20, "available"))
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "payload_priority",
            classmethod(lambda cls, payload, reservables: {"priority": {}}),
        )
        monkeypatch.setattr(
            ReservablesPlannerCompute,
            "booking_provisioning",
            classmethod(
                lambda cls, *a, **kw: [
                    {"start": at(s), "end": at(e), "units": 1, "event_type": kind}
                    for s, e, kind in portions
                ]
            ),
        )

        result = ReservablesPlannerProccess.existing_booking_update_fits(
            payload={"user_id": "u1"},
            booking=_make_booking(start_h=9, end_h=10),
            new_start=at(start_h),
            new_end=at(end_h),
        )
        assert result is fits


class TestBookingsUpdate:
    """End-to-end test of ``BookingsProcessed.update`` flow — pins both
    Bug 1 (the underlying fits check) and the not-found path.
    """

    @pytest.fixture
    def update_stub(self, monkeypatch):
        from isardvdi_common.lib.bookings import bookings as mod

        class _Ctx:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            mod.BookingsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
        )
        monkeypatch.setattr(
            type(mod.BookingsProcessed),
            "_rdb_connection",
            property(lambda self: MagicMock(name="conn")),
        )
        mock_table = MagicMock(name="r.table")
        monkeypatch.setattr(mod.r, "table", mock_table)
        return {"mod": mod, "mock_table": mock_table}

    def test_raises_when_booking_not_found(self, update_stub):
        from isardvdi_common.helpers.error_base import ErrorBase

        update_stub["mock_table"].return_value.get.return_value.run.return_value = None
        with pytest.raises(ErrorBase):
            update_stub["mod"].BookingsProcessed.update(
                booking_id="missing",
                payload={"user_id": "u1"},
                title="x",
                start="2026-05-01T10:00+0000",
                end="2026-05-01T11:00+0000",
            )

    def test_raises_conflict_when_fits_returns_false(self, update_stub, monkeypatch):
        import contextlib

        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )

        mod = update_stub["mod"]
        update_stub["mock_table"].return_value.get.return_value.run.return_value = (
            _make_booking()
        )
        # Window validation and the capacity lock run before the fit check; give
        # them valid inputs and a no-op so the test still reaches fit -> conflict.
        monkeypatch.setattr(
            mod, "resource_lock", lambda *a, **k: contextlib.nullcontext()
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_user_priority",
            classmethod(
                lambda cls, p, it, iid: {
                    "priority": {"NVIDIA-A40-1Q": 50},
                    "forbid_time": 15,
                    "max_time": 120,
                    "max_items": 10,
                }
            ),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "_assert_no_item_overlap",
            classmethod(lambda cls, *a, **kw: None),
        )
        monkeypatch.setattr(
            ReservablesPlannerProccess,
            "existing_booking_update_fits",
            classmethod(lambda cls, *a, **kw: False),
        )
        with pytest.raises(ErrorBase) as exc:
            mod.BookingsProcessed.update(
                booking_id="b1",
                payload={"user_id": "u1"},
                title="renamed",
                start=_iso(60),
                end=_iso(90),
            )
        assert exc.value.error["description_code"] == "booking_does_not_fit_date"

    def test_move_rebuilds_plans_and_reschedules_jobs(self, update_stub, monkeypatch):
        """Bug B3: moving a booking must rebuild the stored ``plans`` for the new
        window and re-register the boundary jobs at the new times, as add()
        does. Uses a future window so the shared window validation passes.
        """
        import contextlib
        from datetime import datetime

        import pytz
        from isardvdi_common.lib.bookings.reservables_planner import (
            ReservablesPlannerProccess,
        )

        mod = update_stub["mod"]
        monkeypatch.setattr(
            mod, "resource_lock", lambda *a, **k: contextlib.nullcontext()
        )
        update_stub["mock_table"].return_value.get.return_value.run.return_value = (
            _make_booking(start_h=11, end_h=12)
        )
        monkeypatch.setattr(
            ReservablesPlannerProccess,
            "existing_booking_update_fits",
            classmethod(lambda cls, *a, **kw: True),
        )
        skipped = []

        def _new_plans(cls, payload, booking, skip_booking_id=None):
            skipped.append(skip_booking_id)
            return {
                "NVIDIA-A40-1Q": [
                    {
                        "id": "plan-new",
                        "item_id": "card-1",
                        "subitem_id": "NVIDIA-A40-1Q",
                        "units_booked": 1,
                    }
                ]
            }

        monkeypatch.setattr(
            ReservablesPlannerProccess, "new_booking_plans", classmethod(_new_plans)
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_user_priority",
            classmethod(
                lambda cls, payload, item_type, item_id: {
                    "priority": {"NVIDIA-A40-1Q": 50},
                    "forbid_time": 15,
                    "max_time": 120,
                    "max_items": 10,
                }
            ),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "_assert_no_item_overlap",
            classmethod(lambda cls, *a, **kw: None),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "_invalidate_bookings_caches",
            classmethod(lambda cls: None),
        )
        remove_jobs = MagicMock(name="remove_scheduler_startswith_id")
        schedule = MagicMock(name="bookings_schedule")
        monkeypatch.setattr(
            mod.SchedulerHelper, "remove_scheduler_startswith_id", remove_jobs
        )
        monkeypatch.setattr(mod.SchedulerHelper, "bookings_schedule", schedule)

        start_s, end_s = _iso(60), _iso(90)
        mod.BookingsProcessed.update(
            booking_id="b1",
            payload={"user_id": "u1"},
            title="moved",
            start=start_s,
            end=end_s,
        )

        new_start = datetime.strptime(start_s, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
        new_end = datetime.strptime(end_s, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)

        # (B3a) the stored plans are rebuilt for the new window.
        update_call = update_stub["mock_table"].return_value.get.return_value.update
        assert update_call.called
        written = update_call.call_args.args[0]
        assert written["plans"] == [
            {
                "plan_id": "plan-new",
                "item_id": "card-1",
                "subitem_id": "NVIDIA-A40-1Q",
                "priority": 50,
                "units_booked": 1,
            }
        ]
        assert written["start"] == new_start and written["end"] == new_end

        # The rebuild does not count the booking being moved against itself.
        assert skipped == ["b1"]

        # (B3b) the boundary jobs are dropped and re-added at the new window.
        remove_jobs.assert_called_once_with("b1")
        schedule.assert_called_once_with("b1", "desktop", "d1", new_start, new_end)

    @pytest.fixture
    def _priority_stub(self, update_stub, monkeypatch):
        """Booking fetched + a priority rule, so update() reaches validation."""
        mod = update_stub["mod"]
        update_stub["mock_table"].return_value.get.return_value.run.return_value = (
            _make_booking()
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_user_priority",
            classmethod(
                lambda cls, p, it, iid: {
                    "priority": {"NVIDIA-A40-1Q": 50},
                    "forbid_time": 15,
                    "max_time": 120,
                    "max_items": 10,
                }
            ),
        )
        return mod

    # The impossible edits from probe-bookings-api.py step 8b: on main they all
    # 500 (the B2 crash); the server must instead reject them as bad requests.
    def test_update_rejects_reversed_window(self, _priority_stub):
        from isardvdi_common.helpers.error_base import ErrorBase

        with pytest.raises(ErrorBase) as exc:
            _priority_stub.BookingsProcessed.update(
                booking_id="b1",
                payload={"user_id": "u1"},
                title="x",
                start=_iso(120),
                end=_iso(90),
            )
        assert exc.value.error["description_code"] == "booking_end_before_start"

    def test_update_rejects_past_window(self, _priority_stub):
        from isardvdi_common.helpers.error_base import ErrorBase

        with pytest.raises(ErrorBase) as exc:
            _priority_stub.BookingsProcessed.update(
                booking_id="b1",
                payload={"user_id": "u1"},
                title="x",
                start=_iso(-180),
                end=_iso(-150),
            )
        assert exc.value.error["description_code"] == "booking_in_the_past"

    def test_update_rejects_over_max_time(self, _priority_stub):
        from isardvdi_common.helpers.error_base import ErrorBase

        with pytest.raises(ErrorBase) as exc:
            _priority_stub.BookingsProcessed.update(
                booking_id="b1",
                payload={"user_id": "u1"},
                title="x",
                start=_iso(60),
                end=_iso(60 + 150),  # 150 min > max_time 120
            )
        assert exc.value.error["description_code"] == "booking_exceeds_max_time"


class TestBookingWindowValidation:
    """B4/B5/B6: the server-side window validation shared by add() and update().

    Before the fix the server accepted reversed, wholly-past, over-length,
    too-soon and self-overlapping bookings (probe-bookings-api.py blocks 1-6);
    only the browser checked. These pin the single validation path.
    """

    PRIORITIES = {
        "priority": {"NVIDIA-A40-1Q": 50},
        "forbid_time": 15,
        "max_time": 120,
        "max_items": 10,
    }

    def _dt(self, mins):
        from datetime import datetime, timedelta, timezone

        return datetime.now(timezone.utc) + timedelta(minutes=mins)

    def test_rejects_end_before_start(self):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        with pytest.raises(ErrorBase) as exc:
            BookingsProcessed._validate_booking_times(
                self._dt(120), self._dt(90), self.PRIORITIES, False
            )
        assert exc.value.error["description_code"] == "booking_end_before_start"

    def test_rejects_wholly_past_window(self):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        with pytest.raises(ErrorBase) as exc:
            BookingsProcessed._validate_booking_times(
                self._dt(-180), self._dt(-150), self.PRIORITIES, False
            )
        assert exc.value.error["description_code"] == "booking_in_the_past"

    def test_rejects_over_max_time(self):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        with pytest.raises(ErrorBase) as exc:
            BookingsProcessed._validate_booking_times(
                self._dt(60), self._dt(60 + 150), self.PRIORITIES, False
            )
        assert exc.value.error["description_code"] == "booking_exceeds_max_time"

    def test_rejects_window_shorter_than_the_minimum(self):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        # A 1-minute window (probe step 5) is below the 5-min client minimum.
        with pytest.raises(ErrorBase) as exc:
            BookingsProcessed._validate_booking_times(
                self._dt(60), self._dt(61), self.PRIORITIES, False
            )
        assert exc.value.error["description_code"] == "booking_too_short"

    def test_a_window_of_exactly_the_minimum_passes(self):
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        BookingsProcessed._validate_booking_times(
            self._dt(60),
            self._dt(60 + BookingsProcessed.MIN_BOOKING_MINUTES),
            self.PRIORITIES,
            False,
        )

    def test_rejects_start_within_forbid_time(self):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        with pytest.raises(ErrorBase) as exc:
            BookingsProcessed._validate_booking_times(
                self._dt(5), self._dt(35), self.PRIORITIES, False
            )
        assert exc.value.error["description_code"] == "booking_within_forbid_time"

    def test_now_booking_is_exempt_from_forbid_time(self):
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        # now=True starts at once (inside forbid_time) and must be allowed.
        BookingsProcessed._validate_booking_times(
            self._dt(0), self._dt(30), self.PRIORITIES, True
        )

    def test_valid_future_window_passes(self):
        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        BookingsProcessed._validate_booking_times(
            self._dt(60), self._dt(90), self.PRIORITIES, False
        )

    def test_overlap_raises_when_an_item_booking_overlaps(self, monkeypatch):
        from isardvdi_common.helpers.error_base import ErrorBase
        from isardvdi_common.lib.bookings import bookings as mod

        _install_overlap_count(monkeypatch, mod, count=2)
        with pytest.raises(ErrorBase) as exc:
            mod.BookingsProcessed._assert_no_item_overlap(
                "d1", self._dt(60), self._dt(120)
            )
        assert exc.value.error["description_code"] == "booking_overlaps"

    def test_overlap_passes_when_nothing_overlaps(self, monkeypatch):
        from isardvdi_common.lib.bookings import bookings as mod

        _install_overlap_count(monkeypatch, mod, count=0)
        mod.BookingsProcessed._assert_no_item_overlap(
            "d1", self._dt(60), self._dt(120), skip_booking_id="b1"
        )

    def test_add_and_update_wire_the_window_validation(self):
        import inspect

        from isardvdi_common.lib.bookings.bookings import BookingsProcessed

        for fn in (BookingsProcessed.add, BookingsProcessed.update):
            src = inspect.getsource(fn)
            assert "_validate_booking_times" in src
            assert "_assert_no_item_overlap" in src


def _install_overlap_count(monkeypatch, mod, count):
    """Stub the bookings table so the overlap query's count() returns `count`."""

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Chain:
        def get_all(self, *a, **k):
            return self

        def filter(self, *a, **k):
            return self

        def count(self):
            return self

        def run(self, conn):
            return count

    monkeypatch.setattr(
        mod.BookingsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.BookingsProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )
    monkeypatch.setattr(mod.r, "table", lambda name: _Chain())


class TestAddNowDeployment:
    """B7: a now:true deployment booking must be refused BEFORE any insert, so
    a rejected request leaves no orphan row (on main the row was inserted and
    only then did the 400 fire).
    """

    @pytest.fixture
    def add_stub(self, monkeypatch):
        import contextlib

        from isardvdi_common.lib.bookings import bookings as mod

        class _Ctx:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            mod.BookingsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
        )
        monkeypatch.setattr(
            type(mod.BookingsProcessed),
            "_rdb_connection",
            property(lambda self: MagicMock(name="conn")),
        )
        mock_table = MagicMock(name="r.table")
        monkeypatch.setattr(mod.r, "table", mock_table)
        monkeypatch.setattr(
            mod, "resource_lock", lambda *a, **k: contextlib.nullcontext()
        )
        monkeypatch.setattr(
            mod.Helpers,
            "owns_deployment_id",
            classmethod(lambda cls, payload, deployment_id: True),
        )
        monkeypatch.setattr(
            mod.BookingsHelper,
            "_get_reservables",
            staticmethod(
                lambda item_type, item_id: ({"vgpus": ["NVIDIA-A16-2Q"]}, 2, "a dep")
            ),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_user_priority",
            classmethod(
                lambda cls, *a: {
                    "priority": {"NVIDIA-A16-2Q": 1},
                    "forbid_time": 0,
                    "max_time": 600,
                    "max_items": 99,
                }
            ),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_total_user_bookings_count",
            classmethod(lambda cls, user_id: 0),
        )
        monkeypatch.setattr(
            mod.BookingsProcessed,
            "get_start_now_max_minutes",
            classmethod(lambda cls, *a: 600),
        )
        monkeypatch.setattr(
            mod.ReservablesPlannerProccess,
            "new_booking_plans",
            classmethod(
                lambda cls, payload, booking: {
                    "vgpus": [
                        {
                            "id": "p1",
                            "item_id": "card1",
                            "subitem_id": "NVIDIA-A16-2Q",
                            "units_booked": 2,
                        }
                    ]
                }
            ),
        )
        monkeypatch.setattr(
            mod.SchedulerHelper, "bookings_schedule", lambda *a, **kw: None
        )
        return {"mod": mod, "insert": mock_table.return_value.insert}

    def test_now_true_deployment_raises_without_inserting(self, add_stub):
        from datetime import datetime, timedelta

        import pytz
        from isardvdi_common.helpers.error_base import ErrorBase

        now = datetime.now(pytz.UTC)
        with pytest.raises(ErrorBase) as exc:
            add_stub["mod"].BookingsProcessed.add(
                {"user_id": "u1", "role_id": "user"},
                now.strftime("%Y-%m-%dT%H:%M%z"),
                (now + timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M%z"),
                "deployment",
                "dep1",
                now=True,
            )
        assert exc.value.error["description_code"] == "booking_now_deployment"
        assert add_stub["insert"].call_count == 0


class TestGetUserBookingsOwner:
    """B9: a deployment's owner who has no desktop in it must still see the
    booking they created (it carries their user_id).
    """

    def _dt(self, mins):
        from datetime import datetime, timedelta

        import pytz

        return datetime.now(pytz.UTC) + timedelta(minutes=mins)

    @pytest.mark.parametrize(
        "owned,co_owned,member_of",
        [
            ([], [], []),
            (["dep1"], ["dep2"], []),
            ([], ["dep2"], []),
            ([], [], ["dep3"]),  # a member: only a desktop tagged with the deployment
            (["dep1"], [], ["dep1", "dep3"]),
        ],
    )
    def test_owner_without_a_desktop_sees_their_deployment_booking(
        self, monkeypatch, owned, co_owned, member_of
    ):
        from isardvdi_common.lib.bookings import bookings as mod

        owner_booking = {
            "id": "bk-dep",
            "item_type": "deployment",
            "item_id": "dep1",
            "user_id": "owner",
            "units": 2,
            "start": self._dt(60),
            "end": self._dt(120),
            "plans": [],
        }
        rows_map = {
            ("bookings", "item_type_user", "desktop"): [],
            ("bookings", "item_type-id", "deployment"): [],
            ("bookings", "item_type_user", "deployment"): [owner_booking],
            ("deployments", "user", "owner"): owned,
            ("deployments", "co_owners", "owner"): co_owned,
            ("domains", "kind_user", "desktop"): member_of,
        }
        deployment_keys = []

        class _Ctx:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Chain:
            def __init__(self, table):
                self.table, self.index, self.key0 = table, None, None

            def get_all(self, *keys, index=None):
                self.index = index
                first = keys[0] if keys else None
                self.key0 = first[0] if isinstance(first, list) else first
                if (self.table, index) == ("bookings", "item_type-id"):
                    deployment_keys.extend(keys)
                return self

            def filter(self, *a, **kw):
                return self

            def __getitem__(self, k):
                return self

            def run(self, _conn):
                return list(rows_map.get((self.table, self.index, self.key0), []))

        monkeypatch.setattr(
            mod.BookingsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
        )
        monkeypatch.setattr(
            type(mod.BookingsProcessed),
            "_rdb_connection",
            property(lambda self: MagicMock(name="conn")),
        )

        class _RowExpr:
            # r.row["x"] <= dt builds a ReQL term eagerly in Python; a bare
            # MagicMock cannot be compared, so swallow the operators.
            def __getitem__(self, k):
                return self

            def __le__(self, other):
                return self

            def __ge__(self, other):
                return self

        monkeypatch.setattr(mod.r, "table", lambda name: _Chain(name))
        monkeypatch.setattr(mod.r, "args", lambda x: x)
        monkeypatch.setattr(mod.r, "not_", lambda x: x)
        monkeypatch.setattr(mod.r, "row", _RowExpr())

        result = mod.BookingsProcessed.get_user_bookings(
            _iso_g3(-60), _iso_g3(600), "owner"
        )
        ids = [b["id"] for b in result]
        assert "bk-dep" in ids
        assert ids.count("bk-dep") == 1  # no duplicate
        assert sorted(deployment_keys) == sorted(
            ["deployment", dep] for dep in set(owned + co_owned + member_of)
        )


def _iso_g3(mins):
    from datetime import datetime, timedelta

    import pytz

    return (datetime.now(pytz.UTC) + timedelta(minutes=mins)).strftime(
        "%Y-%m-%dT%H:%M%z"
    )
