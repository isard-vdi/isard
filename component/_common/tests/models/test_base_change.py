# SPDX-License-Identifier: AGPL-3.0-or-later

"""A base change is prepared with the descendants in use and swapped only once every one is parked."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.models import storage as storage_module
from isardvdi_common.models.storage import Storage

BASE = "/isard/templates/g/base.qcow2"
COPY = "/isard/templates/g/.base.qcow2.pending"


def _code(excinfo):
    err = excinfo.value
    return getattr(err, "description_code", None) or (
        err.error.get("description_code")
        if isinstance(getattr(err, "error", None), dict)
        else None
    )


class _Db:
    """Statuses of storage and domain rows, written only through conditional updates."""

    def __init__(self, disks, domains):
        self.storage = {sid: status for sid, (status, _) in disks.items()}
        self.paths = {sid: path for sid, (_, path) in disks.items()}
        self.domains = {did: dict(d) for did, d in domains.items()}

    def storage_if(self, doc_id, data, *, field, values=None, **_):
        if self.storage.get(doc_id) not in values:
            return False
        self.storage[doc_id] = data["status"]
        return True

    def domain_if(self, doc_id, data, *, field, values=None, **_):
        if self.domains[doc_id]["status"] not in values:
            return False
        self.domains[doc_id]["status"] = data["status"]
        return True

    def row(self, sid):
        return SimpleNamespace(
            id=sid,
            path=self.paths[sid],
            status=self.storage[sid],
            domains=[
                SimpleNamespace(id=did, **d)
                for did, d in self.domains.items()
                if d["disk"] == sid
            ],
        )


def _base(marks=None, status="ready"):
    storage = Storage.__new__(Storage)
    for key, value in {
        "id": "base",
        "status": status,
        "type": "qcow2",
        "pending_actions": marks if marks is not None else {},
    }.items():
        object.__setattr__(storage, key, value)
    return storage


MARK = {
    "swap_base": {
        "since": 1,
        "found_by": "prepare_base_change",
        "detail": {
            "change": "dig_holes",
            "copy_path": COPY,
            "original": {"inode": 1},
            "copy": {"inode": 2},
        },
    }
}


@contextmanager
def _env(db, header=(), header_ok=True, expired=False, parked=None):
    scan = {"dependents": list(header), "unreadable": [], "ok": header_ok}
    by_path = {path: sid for sid, path in db.paths.items()}
    with (
        patch.object(Storage, "path", new=BASE),
        patch.object(Storage, "directory_path", new="/isard/templates/g", create=True),
        patch.object(Storage, "domains", new=[]),
        patch.object(
            Storage,
            "dependents",
            lambda self, include_deleted=False: [db.row(s) for s in db.storage],
        ),
        patch(
            "isardvdi_common.lib.storage.storage.StorageProcessed.scan_on_disk_dependents",
            return_value=scan,
            create=True,
        ),
        patch.object(
            Storage,
            "get_by_path",
            side_effect=lambda p: db.row(by_path[p]) if p in by_path else None,
        ),
        patch.object(Storage, "update_document_if", side_effect=db.storage_if),
        patch.object(
            storage_module.domain.Domain, "update_document_if", side_effect=db.domain_if
        ),
        patch.object(Storage, "set_maintenance") as park_base,
        patch.object(Storage, "create_task", return_value="t-swap") as create,
        patch.object(Storage, "flag_pending") as flag,
        patch.object(Storage, "discard_base_change") as discard,
        patch.object(storage_module, "base_change_expired", return_value=expired),
        patch(
            "isardvdi_common.models.storage.StoragePool.get_best_for_action",
            return_value=SimpleNamespace(id="pool"),
        ),
    ):
        yield SimpleNamespace(
            create=create, flag=flag, discard=discard, park_base=park_base
        )


def _chain(d1="Stopped", d2="Stopped", d2_disk_status="ready"):
    return _Db(
        {
            "t1": ("ready", "/isard/templates/g/t1.qcow2"),
            "d1": ("ready", "/isard/groups/g/d1.qcow2"),
            "d2": (d2_disk_status, "/isard/groups/g/d2.qcow2"),
        },
        {
            "dom-t1": {"disk": "t1", "status": "Stopped"},
            "dom-d1": {"disk": "d1", "status": d1},
            "dom-d2": {"disk": "d2", "status": d2},
        },
    )


def test_the_swap_parks_every_descendant_and_names_them_to_the_worker():
    db = _chain()
    with _env(db, header=["/isard/groups/g/d1.qcow2"]) as env:
        out = _base(MARK).apply_base_change("admin")

    assert out == {"task_id": "t-swap"}
    env.park_base.assert_called_once_with("swap_base")
    assert set(db.storage.values()) == {"maintenance"}
    assert {d["status"] for d in db.domains.values()} == {"Maintenance"}
    kwargs = env.create.call_args.kwargs
    assert kwargs["task"] == "swap_base"
    assert set(kwargs["index_owners"]) == {"base", "t1", "d1", "d2"}
    job = kwargs["job_kwargs"]["kwargs"]
    assert job["copy_path"] == COPY
    assert job["parked_paths"] == sorted(db.paths.values())
    release = kwargs["dependents"][0]["job_kwargs"]["kwargs"]
    assert {i["id"] for i in release["parked_storages"]} == {"t1", "d1", "d2"}
    assert release["previous_status"] == "ready"


@pytest.mark.parametrize(
    "status",
    [
        "Started",
        "Starting",
        "StartingPaused",
        "Paused",
        "Suspended",
        "Unknown",
        "Crashed",
        "Shutting-down",
        "Maintenance",
    ],
)
def test_a_descendant_that_is_not_stopped_leaves_everything_as_it_was(status):
    db = _chain(d2=status)
    before = (dict(db.storage), {k: dict(v) for k, v in db.domains.items()})
    with _env(db) as env:
        with pytest.raises(Error) as excinfo:
            _base(MARK).apply_base_change("admin")

    assert _code(excinfo) == "storage_descendants_not_stopped"
    assert (db.storage, db.domains) == before
    env.create.assert_not_called()


def test_a_failed_domain_a_hypervisor_holds_is_not_parked():
    db = _chain()
    db.domains["dom-d1"].update(status="Failed", hyp_started="hyp1")
    with _env(db) as env:
        with pytest.raises(Error):
            _base(MARK).apply_base_change("admin")
    assert db.storage["d1"] == "ready"
    env.create.assert_not_called()


def test_a_failed_domain_nobody_holds_is_parked_and_released_as_failed():
    db = _chain()
    db.domains["dom-d1"].update(status="Failed", hyp_started=False)
    with _env(db) as env:
        _base(MARK).apply_base_change("admin")
    release = env.create.call_args.kwargs["dependents"][0]["job_kwargs"]["kwargs"]
    assert {"id": "dom-d1", "status": "Failed"} in release["parked_domains"]


def test_a_descendant_disk_busy_with_something_else_refuses():
    db = _chain(d2_disk_status="maintenance")
    with _env(db) as env:
        with pytest.raises(Error):
            _base(MARK).apply_base_change("admin")
    assert db.storage["t1"] == "ready" and db.storage["d1"] == "ready"
    env.create.assert_not_called()


def test_a_header_child_without_a_row_refuses_and_is_flagged():
    db = _chain()
    with _env(db, header=["/isard/groups/g/ghost.qcow2"]) as env:
        with pytest.raises(Error) as excinfo:
            _base(MARK).apply_base_change("admin")
    assert _code(excinfo) == "storage_unknown_dependents"
    assert env.flag.call_args.args[:2] == ("base", "review_dependents")
    assert set(db.storage.values()) == {"ready"}


def test_unreadable_headers_refuse():
    db = _chain()
    with _env(db, header_ok=False) as env:
        with pytest.raises(Error) as excinfo:
            _base(MARK).apply_base_change("admin")
    assert _code(excinfo) == "storage_unknown_dependents"
    env.create.assert_not_called()


def test_descendants_that_keep_changing_refuse():
    db = _chain()
    rounds = iter(range(100))

    def moving(self, include_deleted=False):
        n = next(rounds)
        return [
            SimpleNamespace(id=f"x{n}", path=f"/p/x{n}", status="ready", domains=[])
        ]

    with _env(db) as env, patch.object(Storage, "dependents", moving):
        with pytest.raises(Error) as excinfo:
            _base(MARK).apply_base_change("admin")
    assert _code(excinfo) == "storage_descendants_changing"
    env.create.assert_not_called()


def test_nothing_to_swap_without_a_prepared_copy():
    with _env(_chain()):
        with pytest.raises(Error) as excinfo:
            _base({}).apply_base_change("admin")
    assert _code(excinfo) == "storage_no_base_change"


def test_an_expired_copy_is_discarded_instead_of_swapped():
    db = _chain()
    with _env(db, expired=True) as env:
        with pytest.raises(Error) as excinfo:
            _base(MARK).apply_base_change("admin")
    assert _code(excinfo) == "storage_base_change_expired"
    env.discard.assert_called_once()
    env.create.assert_not_called()


def test_force_stops_the_running_descendants_and_parks_nothing():
    db = _chain(d1="Started")
    started = SimpleNamespace(id="dom-d1", status="Started")
    with (
        _env(db) as env,
        patch.object(Storage, "domains_dependents", return_value=[started]),
    ):
        out = _base(MARK).apply_base_change("admin", force=True)
    assert out == {"stopping": ["dom-d1"]}
    assert started.status == "Stopping"
    assert env.flag.call_args.args[3]["force_requested_at"]
    env.park_base.assert_not_called()
    env.create.assert_not_called()


def test_a_dig_of_a_base_never_writes_it():
    with (
        patch.object(Storage, "_is_base_with_descendants", return_value=True),
        patch.object(Storage, "prepare_base_change", return_value="t-prep") as prep,
        patch.object(Storage, "set_maintenance") as park,
        patch.object(Storage, "create_task") as create,
    ):
        assert _base().dig_holes("admin") == "t-prep"
    assert prep.call_args.args == ("admin", "dig_holes")
    park.assert_not_called()
    create.assert_not_called()


@contextmanager
def _prepare_env(is_base=True):
    with (
        patch.object(Storage, "path", new=BASE),
        patch.object(Storage, "directory_path", new="/isard/templates/g", create=True),
        patch.object(Storage, "guard"),
        patch.object(Storage, "_is_base_with_descendants", return_value=is_base),
        patch.object(storage_module, "storage_min_free_bytes", return_value=0),
        patch.object(Storage, "set_maintenance") as park,
        patch.object(Storage, "create_task", return_value="t-prep") as create,
        patch(
            "isardvdi_common.models.storage.StoragePool.get_best_for_action",
            return_value=SimpleNamespace(id="pool"),
        ),
    ):
        yield SimpleNamespace(create=create, park=park)


def test_prepare_reads_the_base_and_parks_nothing():
    with _prepare_env() as env:
        assert _base().prepare_base_change("admin", "dig_holes") == "t-prep"
    env.park.assert_not_called()
    kwargs = env.create.call_args.kwargs
    assert kwargs["task"] == "prepare_base_change"
    assert kwargs["job_kwargs"]["kwargs"]["change"] == "dig_holes"
    assert kwargs["dependents"][0]["task"] == "base_change_prepared"


def test_a_second_prepare_waits_for_the_first_change():
    with _prepare_env() as env:
        with pytest.raises(Error) as excinfo:
            _base(MARK).prepare_base_change("admin", "dig_holes")
    assert _code(excinfo) == "storage_base_change_pending"
    env.create.assert_not_called()


def test_a_disk_nothing_reads_is_not_changed_on_a_copy():
    with _prepare_env(is_base=False) as env:
        with pytest.raises(Error) as excinfo:
            _base().prepare_base_change("admin", "dig_holes")
    assert _code(excinfo) == "storage_not_a_base"
    env.create.assert_not_called()


def test_a_damaged_base_is_not_dug():
    with _prepare_env() as env:
        with pytest.raises(Error):
            _base(status="damaged").prepare_base_change("admin", "dig_holes")
    env.create.assert_not_called()


def test_discard_deletes_only_the_copy():
    with (
        patch.object(Storage, "directory_path", new="/isard/templates/g", create=True),
        patch.object(Storage, "create_task", return_value="t-del") as create,
        patch(
            "isardvdi_common.models.storage.StoragePool.get_best_for_action",
            return_value=SimpleNamespace(id="pool"),
        ),
    ):
        assert _base(MARK).discard_base_change("admin") == "t-del"
    kwargs = create.call_args.kwargs
    assert kwargs["blocking"] is True
    assert kwargs["task"] == "discard_base_copy"
    assert kwargs["job_kwargs"]["kwargs"] == {"storage_path": BASE, "older_than": None}
    assert kwargs["dependents"][0]["job_kwargs"]["kwargs"]["action"] == "swap_base"


def test_a_cleanup_after_a_failed_prepare_leaves_a_newer_change_alone():
    with (
        patch.object(Storage, "path", new=BASE),
        patch.object(Storage, "directory_path", new="/isard/templates/g", create=True),
        patch.object(Storage, "create_task", return_value="t-del") as create,
        patch(
            "isardvdi_common.models.storage.StoragePool.get_best_for_action",
            return_value=SimpleNamespace(id="pool"),
        ),
    ):
        _base({}).discard_base_change("admin", blocking=False, older_than=123)
    kwargs = create.call_args.kwargs
    assert kwargs["blocking"] is False
    assert kwargs["job_kwargs"]["kwargs"]["older_than"] == 123
    assert kwargs["dependents"] == []


def test_the_copy_expires_after_the_configured_days():
    mark = {"since": 1_000_000}
    with patch(
        "isardvdi_common.models.config.Config.get_storage_sweep_config",
        return_value={"pending_change_max_days": 2},
    ):
        assert not storage_module.base_change_expired(mark, now=1_000_000 + 86400)
        assert storage_module.base_change_expired(mark, now=1_000_000 + 3 * 86400)


@pytest.mark.parametrize("what", ["leaks", "all"])
def test_a_damaged_base_is_repaired_on_a_copy(what):
    with (
        patch.object(Storage, "_is_base_with_descendants", return_value=True),
        patch.object(Storage, "prepare_base_change", return_value="t-prep") as prep,
        patch.object(Storage, "set_maintenance") as park,
        patch.object(Storage, "create_task") as create,
    ):
        assert _base(status="damaged").repair("admin", what) == "t-prep"
    assert prep.call_args.args == ("admin", f"repair_{what}")
    park.assert_not_called()
    create.assert_not_called()


def _pending(status="ready", since=1, forced_at=None):
    detail = {"copy_path": COPY}
    if forced_at is not None:
        detail["force_requested_at"] = forced_at
    row = _base(
        {"swap_base": {"since": since, "found_by": "prepare", "detail": detail}},
        status=status,
    )
    return row


@contextmanager
def _settle_env(rows, stopped=True, expired=()):
    with (
        patch.object(Storage, "pending_ids", return_value=list(rows)),
        patch.object(Storage, "build", side_effect=lambda sid: rows.get(sid)),
        patch.object(
            storage_module,
            "base_change_expired",
            side_effect=lambda mark, now=None: mark["since"] in expired,
        ),
        patch.object(Storage, "descendants_all_stopped", return_value=stopped),
        patch.object(Storage, "discard_base_change") as discard,
        patch.object(Storage, "apply_base_change") as apply,
        patch.object(Storage, "flag_pending") as flag,
    ):
        yield SimpleNamespace(discard=discard, apply=apply, flag=flag)


def test_settle_discards_an_expired_copy_and_one_whose_base_is_gone():
    rows = {"old": _pending(since=1), "binned": _pending(status="recycled", since=2)}
    with _settle_env(rows, expired=(1,)) as env:
        out = Storage.settle_base_changes("admin")
    assert out["discarded"] == 2
    assert env.discard.call_count == 2
    env.apply.assert_not_called()


def test_settle_leaves_a_swap_in_flight_alone():
    with _settle_env({"busy": _pending(status="maintenance")}) as env:
        out = Storage.settle_base_changes("admin", swap=True)
    assert out == dict.fromkeys(("discarded", "swapped", "waiting", "failed"), 0)
    env.discard.assert_not_called()
    env.apply.assert_not_called()


@pytest.mark.parametrize(
    "swap, forced_at, stopped, swapped",
    [
        (True, None, True, True),
        (True, None, False, False),
        (False, None, True, False),
        (False, 1000, True, True),
        (False, 1000, False, False),
    ],
)
def test_settle_swaps_only_when_asked_or_forced_and_the_chain_is_stopped(
    swap, forced_at, stopped, swapped
):
    with _settle_env({"b": _pending(forced_at=forced_at)}, stopped=stopped) as env:
        out = Storage.settle_base_changes("admin", swap=swap, now=1100)
    assert out["swapped"] == int(swapped)
    assert env.apply.called is swapped


def test_a_forced_swap_stops_waiting_after_a_while():
    with _settle_env({"b": _pending(forced_at=1000)}, stopped=False) as env:
        out = Storage.settle_base_changes("admin", now=1000 + 901)
    assert out["waiting"] == 1
    assert "force_requested_at" not in env.flag.call_args.args[3]


def test_one_base_that_fails_does_not_stop_the_others():
    rows = {"a": _pending(), "b": _pending()}
    with _settle_env(rows) as env:
        env.apply.side_effect = [RuntimeError("boom"), {"task_id": "t"}]
        out = Storage.settle_base_changes("admin", swap=True)
    assert out["failed"] == 1 and out["swapped"] == 1
