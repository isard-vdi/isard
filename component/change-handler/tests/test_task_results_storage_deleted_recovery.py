# SPDX-License-Identifier: AGPL-3.0-or-later

"""A desktop failed by a deleted disk recovers when that same disk is ready again."""

import pytest
from isardvdi_change_handler.task_results import storage

DISK = "3f1c9a2e-7c4e-4b8e-a1d0-5c7e2f9b4a01"
OTHER_DISK = "a7d24e90-7c4e-4c3f-8b12-0e6f1d3c9b77"
DESKTOP = "c2e8b5f4-7c4e-4d7a-9e30-7a1b6c4d2f58"
UNRELATED_FAILURE = "Engine failed to build XML for start"


class FakeDomainRow:
    """A domain row read from ``store``; assigning to it writes the store."""

    def __init__(self, store, doc_id, snapshot=None):
        object.__setattr__(self, "_store", store)
        object.__setattr__(self, "_snapshot", snapshot)
        object.__setattr__(self, "id", doc_id)

    def __getattr__(self, name):
        source = self._snapshot if self._snapshot is not None else self._store[self.id]
        return source.get(name)

    def __setattr__(self, name, value):
        self._store[self.id][name] = value


def make_domain_model(store):
    class FakeDomain:
        def __new__(cls, doc_id=None):
            return FakeDomainRow(store, doc_id)

        @staticmethod
        def exists(doc_id):
            return doc_id in store

        @staticmethod
        def update_document(doc_id, update_data, *, validate=True):
            store[doc_id].update(update_data)
            return {"replaced": 1}

        @staticmethod
        def update_document_if(
            doc_id, update_data, *, field, values=None, excluding=None, validate=True
        ):
            held = store[doc_id].get(field)
            if (values is not None and held not in values) or (
                excluding is not None and held in excluding
            ):
                return False
            store[doc_id].update(update_data)
            return True

    return FakeDomain


class FakeDisk:
    def __init__(self, disk_id, domains):
        self.id = disk_id
        self.domains = domains
        self.children = []
        self.pending_actions = {}
        self.path = f"/isard/groups/pool-b/{disk_id}.qcow2"

    def dependents(self, include_deleted=False):
        return []

    def domains_dependents(self, include_deleted=False):
        return []


def make_storage_model(disk, status_after):
    """A Storage model over one disk whose ``write_reading`` answers ``status_after``."""

    class FakeStorage:
        def __new__(cls, _storage_id=None):
            return disk

        @staticmethod
        def exists(_storage_id):
            return True

        @staticmethod
        def write_reading(_reading, observer=False, read_at=None):
            return status_after

        @staticmethod
        def update_document_if(*_args, **_kwargs):
            return True

        @staticmethod
        def flag_pending(*_args, **_kwargs):
            return None

        @staticmethod
        def clear_pending(*_args, **_kwargs):
            return None

    return FakeStorage


@pytest.fixture
def domains(monkeypatch):
    store = {}
    monkeypatch.setattr(storage, "Domain", make_domain_model(store))
    return store


def apply_reading(monkeypatch, domains, disk_id, status, observer=True):
    """Apply a reading of ``disk_id`` that the row ends up in ``status`` with."""
    disk = FakeDisk(disk_id, [FakeDomainRow(domains, DESKTOP)])
    monkeypatch.setattr(storage, "Storage", make_storage_model(disk, status))
    storage._apply_storage_update({"id": disk_id, "status": status}, observer=observer)


def failed_by_deletion_of(monkeypatch, domains, disk_id):
    """The desktop as a reading that is no observer's leaves it on ``deleted``."""
    domains[DESKTOP] = {"status": "Stopped", "detail": ""}
    apply_reading(monkeypatch, domains, disk_id, "deleted", observer=False)
    return dict(domains[DESKTOP])


class TestTheReasonIsRecordedWhenTheDiskIsDeleted:
    def test_a_desktop_failed_by_a_deleted_disk_is_failed(self, monkeypatch, domains):
        failed = failed_by_deletion_of(monkeypatch, domains, DISK)

        assert failed["status"] == "Failed"

    def test_its_detail_names_the_code_storage_deleted(self, monkeypatch, domains):
        failed = failed_by_deletion_of(monkeypatch, domains, DISK)

        assert "storage_deleted" in str(failed["detail"])

    def test_its_detail_names_the_deleted_disk(self, monkeypatch, domains):
        failed = failed_by_deletion_of(monkeypatch, domains, DISK)

        assert DISK in str(failed["detail"])


class TestTheDiskComingBackRecoversTheDesktopItFailed:
    def test_the_desktop_goes_to_starting_paused_when_its_disk_is_ready(
        self, monkeypatch, domains
    ):
        failed_by_deletion_of(monkeypatch, domains, DISK)

        apply_reading(monkeypatch, domains, DISK, "ready")

        assert domains[DESKTOP]["status"] == "StartingPaused"

    def test_the_recovery_is_not_written_over_a_desktop_that_moved_on(
        self, monkeypatch, domains
    ):
        """The row the walk read says ``Failed``; the engine has taken it since."""
        failed = failed_by_deletion_of(monkeypatch, domains, DISK)
        domains[DESKTOP]["status"] = "Starting"
        stale = FakeDomainRow(domains, DESKTOP, snapshot=failed)
        disk = FakeDisk(DISK, [stale])
        monkeypatch.setattr(storage, "Storage", make_storage_model(disk, "ready"))

        storage._apply_storage_update({"id": DISK, "status": "ready"}, observer=True)

        assert domains[DESKTOP]["status"] == "Starting"


class TestAFailureForAnyOtherReasonIsLeftAlone:
    def test_a_desktop_failed_by_another_disk_stays_failed(self, monkeypatch, domains):
        failed = failed_by_deletion_of(monkeypatch, domains, OTHER_DISK)

        apply_reading(monkeypatch, domains, DISK, "ready")

        assert domains[DESKTOP] == failed

    def test_a_desktop_failed_by_the_engine_stays_failed(self, monkeypatch, domains):
        domains[DESKTOP] = {"status": "Failed", "detail": UNRELATED_FAILURE}

        apply_reading(monkeypatch, domains, DISK, "ready")

        assert domains[DESKTOP] == {"status": "Failed", "detail": UNRELATED_FAILURE}

    def test_a_desktop_failed_with_no_detail_stays_failed(self, monkeypatch, domains):
        domains[DESKTOP] = {"status": "Failed", "detail": None}

        apply_reading(monkeypatch, domains, DISK, "ready")

        assert domains[DESKTOP] == {"status": "Failed", "detail": None}
