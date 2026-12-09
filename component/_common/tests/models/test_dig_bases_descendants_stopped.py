# SPDX-License-Identifier: AGPL-3.0-or-later

"""A base's descendants count as stopped only when every one of their domains can be parked."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from isardvdi_common.models.storage import Storage


class TestDescendantsAllStopped:
    def _dom(self, status, hyp_started=False):
        return SimpleNamespace(status=status, hyp_started=hyp_started)

    @contextmanager
    def _env(self, db_domains, header_dependents, header_rows, ok=True, unreadable=()):
        scan = {
            "dependents": list(header_dependents),
            "unreadable": list(unreadable),
            "ok": ok,
            "reason": None,
        }
        with (
            patch.object(Storage, "path", new="/isard/templates/g/base-1.qcow2"),
            patch.object(
                Storage, "directory_path", new="/isard/templates/g", create=True
            ),
            patch.object(Storage, "domains_dependents", return_value=db_domains),
            patch(
                "isardvdi_common.lib.storage.storage.StorageProcessed.scan_on_disk_dependents",
                return_value=scan,
                create=True,
            ),
            patch.object(
                Storage,
                "get_by_path",
                side_effect=lambda p: SimpleNamespace(domains=header_rows.get(p)),
            ),
        ):
            yield

    def test_true_when_db_and_header_descendants_are_stopped(self):
        with self._env(
            db_domains=[self._dom("Stopped")],
            header_dependents=["/isard/templates/g/child.qcow2"],
            header_rows={"/isard/templates/g/child.qcow2": [self._dom("Stopped")]},
        ):
            assert Storage.__new__(Storage).descendants_all_stopped() is True

    def test_false_when_a_db_descendant_runs(self):
        with self._env(
            db_domains=[self._dom("Started")], header_dependents=[], header_rows={}
        ):
            assert Storage.__new__(Storage).descendants_all_stopped() is False

    def test_false_when_a_header_descendant_runs(self):
        with self._env(
            db_domains=[],
            header_dependents=["/isard/templates/g/child.qcow2"],
            header_rows={"/isard/templates/g/child.qcow2": [self._dom("Started")]},
        ):
            assert Storage.__new__(Storage).descendants_all_stopped() is False

    @pytest.mark.parametrize(
        "kw", [{"ok": False}, {"unreadable": ["/isard/templates/g/x.qcow2"]}]
    )
    def test_fails_closed_when_the_header_scan_is_untrustworthy(self, kw):
        with self._env(db_domains=[], header_dependents=[], header_rows={}, **kw):
            assert Storage.__new__(Storage).descendants_all_stopped() is False


@pytest.mark.parametrize(
    "status",
    ["StartingPaused", "Unknown", "Suspended", "Crashed", "Maintenance", None],
)
def test_a_doubtful_status_never_counts_as_stopped(status):
    env = TestDescendantsAllStopped()
    with env._env(db_domains=[env._dom(status)], header_dependents=[], header_rows={}):
        assert Storage.__new__(Storage).descendants_all_stopped() is False


def test_a_failed_domain_a_hypervisor_still_holds_is_not_stopped():
    env = TestDescendantsAllStopped()
    with env._env(
        db_domains=[env._dom("Failed", hyp_started="isard-hypervisor")],
        header_dependents=[],
        header_rows={},
    ):
        assert Storage.__new__(Storage).descendants_all_stopped() is False
