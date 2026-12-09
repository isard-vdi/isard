#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reading an id that is not in the table must answer not_found, not 500."""

import pytest
from isardvdi_common.helpers.error_factory import Error
from rethinkdb.errors import ReqlNonExistenceError


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Chain:
    """ReQL stub indifferent to the query shape; ``run`` pops the next queued row."""

    def __init__(self, rows=()):
        self._rows = list(rows)

    def __getattr__(self, name):
        return lambda *a, **k: self

    def __getitem__(self, key):
        return self

    def run(self, *a, **k):
        return self._rows.pop(0) if self._rows else None


def _stub_rethink(monkeypatch, mod, holder, rows=()):
    """Point ``mod.r`` at a chain and give ``holder`` a usable context."""
    chain = _Chain(rows)
    monkeypatch.setattr(mod.r, "table", lambda *a, **k: chain, raising=False)
    monkeypatch.setattr(mod.r, "db", lambda *a, **k: chain, raising=False)
    monkeypatch.setattr(holder, "_rdb_context", classmethod(lambda cls: _Ctx()))
    return chain


def _assert_not_found(exc_info):
    assert exc_info.value.error["error"] == "not_found"
    assert exc_info.value.error["description_code"] == "not_found"


class TestGetDocumentRequired:
    """The shared accessor the cache-backed readers go through."""

    def _caches(self, monkeypatch, data):
        from isardvdi_common.helpers import caches as mod

        monkeypatch.setattr(
            mod.Caches, "get_cached", classmethod(lambda cls, table, item_id: data)
        )
        return mod

    def test_missing_document_raises_when_required(self, monkeypatch):
        mod = self._caches(monkeypatch, None)
        with pytest.raises(Error) as exc:
            mod.Caches.get_document("users", "missing", required=True)
        _assert_not_found(exc)

    def test_missing_document_still_returns_none_by_default(self, monkeypatch):
        # The 160-odd existing call sites read None as "absent" and must
        # keep doing so -- required is opt-in, never the default.
        mod = self._caches(monkeypatch, None)
        assert mod.Caches.get_document("users", "missing") is None

    def test_present_document_unaffected_by_required(self, monkeypatch):
        mod = self._caches(monkeypatch, {"id": "u1", "category": "c1"})
        assert mod.Caches.get_document("users", "u1", required=True)["id"] == "u1"

    def test_present_document_single_key_unaffected(self, monkeypatch):
        mod = self._caches(monkeypatch, {"id": "u1", "category": "c1"})
        assert mod.Caches.get_document("users", "u1", ["category"], required=True) == (
            "c1"
        )


class TestUsersAccessors:
    def _users(self, monkeypatch, rows=()):
        from isardvdi_common.lib.users.users import user as mod

        _stub_rethink(monkeypatch, mod, mod.UsersProcessed, rows)
        return mod

    def _no_document(self, monkeypatch):
        from isardvdi_common.helpers import caches as caches_mod

        monkeypatch.setattr(
            caches_mod.Caches, "get_cached", classmethod(lambda cls, t, i: None)
        )

    def test_check_password_expiration(self, monkeypatch):
        mod = self._users(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.UsersProcessed.check_password_expiration("missing")
        _assert_not_found(exc)

    def test_check_verified_email(self, monkeypatch):
        mod = self._users(monkeypatch)
        # smtp off short-circuits to True before any read, so the guard is
        # only reachable -- and only worth pinning -- with smtp enabled.
        monkeypatch.setattr(
            mod, "Configuration", lambda: type("C", (), {"smtp": {"enabled": True}})()
        )
        with pytest.raises(Error) as exc:
            mod.UsersProcessed.check_verified_email("missing")
        _assert_not_found(exc)

    def test_check_acknowledged_disclaimer(self, monkeypatch):
        mod = self._users(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.UsersProcessed.check_acknowledged_disclaimer("missing")
        _assert_not_found(exc)

    def test_is_blocked_migration(self, monkeypatch):
        mod = self._users(monkeypatch)
        self._no_document(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.UsersProcessed.is_blocked_migration("missing")
        _assert_not_found(exc)

    def test_present_user_is_not_rejected(self, monkeypatch):
        # A row that is there must reach the policy lookup, not the guard.
        mod = self._users(
            monkeypatch,
            rows=[{"provider": "saml", "category": "c", "role": "r"}],
        )
        monkeypatch.setattr(
            mod, "Configuration", lambda: type("C", (), {"smtp": {"enabled": True}})()
        )
        monkeypatch.setenv("AUTHENTICATION_AUTHENTICATION_SAML_SAVE_EMAIL", "true")
        assert mod.UsersProcessed.check_verified_email("u1") is True


class TestUserPolicies:
    def test_missing_user(self, monkeypatch):
        from isardvdi_common.helpers import caches as caches_mod
        from isardvdi_common.lib.users.users import user_policies as mod

        monkeypatch.setattr(
            caches_mod.Caches, "get_cached", classmethod(lambda cls, t, i: None)
        )
        with pytest.raises(Error) as exc:
            mod.UserPolicies.get_user_policy("password", user_id="missing")
        _assert_not_found(exc)


class TestQuotas:
    def test_applied_quota_missing_user(self, monkeypatch):
        from isardvdi_common.helpers import caches as caches_mod
        from isardvdi_common.helpers import quotas as mod

        monkeypatch.setattr(
            caches_mod.Caches, "get_cached", classmethod(lambda cls, t, i: None)
        )
        with pytest.raises(Error) as exc:
            mod.Quotas.get_applied_quota("missing")
        _assert_not_found(exc)

    def test_hardware_allowed_missing_domain(self, monkeypatch):
        from isardvdi_common.helpers import quotas as mod

        _stub_rethink(monkeypatch, mod, mod.Quotas)
        # The not_found was already written here, but sat *after* the read
        # that raised, so it could never run.
        with pytest.raises(Error) as exc:
            mod.Quotas.user_hardware_allowed(
                {"role_id": "admin", "user_id": "u1"}, domain_id="missing"
            )
        _assert_not_found(exc)


class TestDeployments:
    def test_missing_deployment_info(self, monkeypatch):
        from isardvdi_common.lib.deployments import deployments as mod

        monkeypatch.setattr(mod.Deployment, "exists", staticmethod(lambda _id: False))
        with pytest.raises(Error) as exc:
            mod.DeploymentsProcessed.get_deployment_info("missing")
        _assert_not_found(exc)


class TestDesktops:
    def test_missing_desktop(self, monkeypatch):
        from isardvdi_common.lib.domains.desktops import desktops as mod

        _stub_rethink(monkeypatch, mod, mod.DesktopsProcessed)
        with pytest.raises(Error) as exc:
            mod.DesktopsProcessed.get_desktop("missing")
        _assert_not_found(exc)

    def test_present_desktop_returned(self, monkeypatch):
        from isardvdi_common.lib.domains.desktops import desktops as mod

        _stub_rethink(monkeypatch, mod, mod.DesktopsProcessed, rows=[{"id": "d1"}])
        assert mod.DesktopsProcessed.get_desktop("d1") == {"id": "d1"}


class TestDomains:
    def test_missing_domain_hardware(self, monkeypatch):
        from isardvdi_common.lib.domains import domains as mod

        _stub_rethink(monkeypatch, mod, mod.DomainsProcessed)
        with pytest.raises(Error) as exc:
            mod.DomainsProcessed.get_domain_details_hardware("missing")
        _assert_not_found(exc)


class TestMedia:
    def test_missing_domain(self, monkeypatch):
        from isardvdi_common.lib.media import media as mod

        _stub_rethink(monkeypatch, mod, mod.MediaProcessed)
        with pytest.raises(Error) as exc:
            mod.MediaProcessed.list_domain_attached_media("missing")
        _assert_not_found(exc)

    def test_present_domain_without_media(self, monkeypatch):
        from isardvdi_common.lib.media import media as mod

        _stub_rethink(
            monkeypatch,
            mod,
            mod.MediaProcessed,
            rows=[{"create_dict": {"hardware": {}}}],
        )
        assert mod.MediaProcessed.list_domain_attached_media("d1") == []


class TestBookings:
    def test_missing_booking(self, monkeypatch):
        from isardvdi_common.lib.bookings import bookings as mod

        _stub_rethink(monkeypatch, mod, mod.BookingsProcessed)
        with pytest.raises(Error) as exc:
            mod.BookingsProcessed.get_booking_plans("missing")
        _assert_not_found(exc)

    def test_booking_without_plans_is_not_missing(self, monkeypatch):
        # A booking that carries no plans is an empty list, not a 404 --
        # which is why the row is plucked rather than read through the field.
        from isardvdi_common.lib.bookings import bookings as mod

        _stub_rethink(monkeypatch, mod, mod.BookingsProcessed, rows=[{}, []])
        assert mod.BookingsProcessed.get_booking_plans("b1") == []


class TestNotifications:
    def test_missing_notification(self, monkeypatch):
        from isardvdi_common.lib.notifications import notifications as mod

        _stub_rethink(monkeypatch, mod, mod.NotificationsProcessed)
        with pytest.raises(Error) as exc:
            mod.NotificationsProcessed.get_notification("missing")
        _assert_not_found(exc)

    def test_present_notification_returned(self, monkeypatch):
        from isardvdi_common.lib.notifications import notifications as mod

        _stub_rethink(monkeypatch, mod, mod.NotificationsProcessed, rows=[{"id": "n1"}])
        assert mod.NotificationsProcessed.get_notification("n1") == {"id": "n1"}


class TestMaintenance:
    def _maintenance(self, monkeypatch, rows=()):
        from isardvdi_common.helpers import maintenance as mod

        chain = _Chain(rows)
        monkeypatch.setattr(mod.r, "table", lambda *a, **k: chain, raising=False)

        class _Rethink:
            def _rdb_context(self):
                return _Ctx()

            _rdb_connection = None

        monkeypatch.setattr(mod.Maintenance, "_rethink", _Rethink(), raising=False)
        return mod

    def test_missing_category(self, monkeypatch):
        mod = self._maintenance(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.Maintenance.category_enabled("missing-category-not-found")
        _assert_not_found(exc)

    def test_present_category_reports_its_flag(self, monkeypatch):
        mod = self._maintenance(monkeypatch, rows=[{"maintenance": True}])
        assert mod.Maintenance.category_enabled("present-category-under-work") is True


class _MissingRowChain:
    """ReQL stub: pluck on a missing row raises unless ``default()`` was asked for."""

    def __init__(self, row=None):
        self._row = row
        self._plucked = False
        self._default = None
        self._has_default = False

    def __getattr__(self, name):
        return lambda *a, **k: self

    def __getitem__(self, key):
        return self

    def get(self, *a, **k):
        return self

    def pluck(self, *a, **k):
        self._plucked = True
        return self

    def default(self, value=None):
        self._has_default = True
        self._default = value
        return self

    def run(self, *a, **k):
        if self._row is None and self._plucked:
            if self._has_default:
                return self._default
            raise ReqlNonExistenceError(
                "Cannot perform pluck on a non-object non-sequence `null`"
            )
        return self._row


class TestIsardVpnData:
    """Missing users/remotevpn peers answer not_found; present ones still read."""

    def _vpn(self, monkeypatch, row=None):
        from isardvdi_common.helpers import isard_vpn as mod

        chain = _MissingRowChain(row)
        monkeypatch.setattr(mod.r, "table", lambda *a, **k: chain, raising=False)
        monkeypatch.setattr(
            mod.IsardVpn, "_rdb_context", classmethod(lambda cls: _Ctx())
        )
        return mod

    @pytest.mark.parametrize("kind", ["users", "remotevpn"])
    def test_missing_peer_answers_not_found(self, monkeypatch, kind):
        mod = self._vpn(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.IsardVpn.vpn_data(kind, "config", "linux", "missing-peer-id")
        assert exc.value.error["error"] == "not_found"
        assert exc.value.error["description_code"] == "vpn_data_not_found"

    @pytest.mark.parametrize("kind", ["users", "remotevpn"])
    def test_present_peer_without_vpn_subtree_is_still_not_found(
        self, monkeypatch, kind
    ):
        mod = self._vpn(monkeypatch, row={"id": "peer", "vpn": {}})
        with pytest.raises(Error) as exc:
            mod.IsardVpn.vpn_data(kind, "config", "linux", "peer")
        assert exc.value.error["description_code"] == "vpn_not_configured"

    def test_unknown_kind_is_a_bad_request_not_a_read(self, monkeypatch):
        mod = self._vpn(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.IsardVpn.vpn_data("not-a-vpn-kind", "config", "linux", "peer")
        assert exc.value.error["description_code"] == "vpn_kind_not_found"


class TestSchedulerExtendDesktopTimeout:
    """A missing desktop is a not_found; a stopped one keeps its precondition."""

    def _scheduler(self, monkeypatch, row=None):
        from isardvdi_common.helpers import scheduler as mod

        chain = _MissingRowChain(row)
        monkeypatch.setattr(mod.r, "table", lambda *a, **k: chain, raising=False)
        monkeypatch.setattr(
            mod.Scheduler, "_rdb_context", classmethod(lambda cls: _Ctx())
        )
        return mod

    def test_missing_desktop_is_not_found(self, monkeypatch):
        mod = self._scheduler(monkeypatch)
        with pytest.raises(Error) as exc:
            mod.Scheduler.extend_desktop_timeout({}, "missing")
        _assert_not_found(exc)

    def test_stopped_desktop_keeps_its_precondition(self, monkeypatch):
        mod = self._scheduler(monkeypatch, row={"status": "Stopped"})
        with pytest.raises(Error) as exc:
            mod.Scheduler.extend_desktop_timeout({}, "d1")
        assert exc.value.error["description_code"] == "desktop_not_started"
