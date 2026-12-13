#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Guards that stand in front of the destructive recycle-bin paths.

``delete_storage`` permanently deletes (or move-deletes) the disks of an entry;
``owns_recycle_bin_id`` is the authz gate every recycle-bin API call passes
through. A missing guard here is data loss or a cross-tenant leak, so each of
these tests must go red when its guard is inverted.

The status guard has a second face, covered at the bottom of this file: it
refuses an entry the cascade already marked, so per-entry work the cascade
skipped is not merely late for every caller that reaches this method directly.
Personal-unit removal is that work. (The API path re-queues through
``RecycleBinDeleteQueue``, which resets the status to ``queued`` first and so
slips past the guard — see the test at the bottom for what was measured.)
"""

from unittest.mock import MagicMock

import pytest


def _bare_entry(**attrs):
    from isardvdi_common.helpers.recycle_bin import RecycleBin

    rb = RecycleBin.__new__(RecycleBin)
    for k, v in attrs.items():
        setattr(rb, k, v)
    return rb


class TestDeleteStorageRefusesTerminalStatus:
    """``delete_storage`` must refuse an entry already ``restored`` or
    ``deleted``: re-running the permanent delete on a restored entry would
    delete disks the user got back, and on a deleted one it would re-queue
    deletes for disks that are already gone."""

    @pytest.mark.parametrize("status", ["restored", "deleted"])
    def test_refuses_to_delete_a_terminal_entry(self, status):
        from isardvdi_common.helpers.recycle_bin import Error

        rb = _bare_entry(status=status, storages=[{"id": "s1"}])
        with pytest.raises(Error) as exc:
            rb.delete_storage("agent-user")
        # 428 precondition_required, and it never reached the delete machinery.
        assert exc.value.status_code == 428
        assert exc.value.error["error"] == "precondition_required"
        assert status in exc.value.error["description"]

    def test_a_recycled_entry_is_NOT_stopped_here(self, monkeypatch):
        """The guard must let a genuinely recycled entry through — otherwise
        nothing could ever be deleted. It proceeds past the guard and fails
        later (no DB), which is a DIFFERENT error than the 428 above."""
        from isardvdi_common.helpers.recycle_bin import Error

        rb = _bare_entry(status="recycled", users=[], storages=[])
        rb._update_agent = MagicMock()
        # storages == [] -> takes the "no storages" branch, which calls
        # Helpers.update_status; stub it so we prove the guard did NOT fire.
        import isardvdi_common.helpers.recycle_bin as mod

        called = {}
        monkeypatch.setattr(
            mod.Helpers,
            "update_status",
            staticmethod(lambda rid, oid, st: called.setdefault("status", st)),
        )
        rb.id = "rb-1"
        rb.owner_id = "o1"
        rb.categories = rb.groups = rb.users = []
        rb.delete_storage("agent-user")
        assert called["status"] == "deleted"  # reached the body, guard passed


class TestOwnsRecycleBinIdAuthz:
    """``Helpers.owns_recycle_bin_id`` — the ownership gate. Admin passes,
    the owner passes, a manager of the same category passes, everyone else is
    forbidden. Inverting any branch is a cross-tenant read/delete."""

    @pytest.fixture
    def caches(self, monkeypatch):
        import isardvdi_common.helpers.recycle_bin as mod

        store = {}
        monkeypatch.setattr(
            mod.Caches,
            "get_document",
            staticmethod(lambda table, doc_id, fields: store.get(tuple(fields))),
        )
        return mod, store

    def test_admin_passes_without_a_lookup(self, caches):
        mod, store = caches
        # No document seeded: an admin must NOT need one.
        assert mod.Helpers.owns_recycle_bin_id({"role_id": "admin"}, "rb-1") == "rb-1"

    def test_owner_passes(self, caches):
        mod, store = caches
        store[("owner_id",)] = "u1"
        payload = {"role_id": "user", "user_id": "u1"}
        assert mod.Helpers.owns_recycle_bin_id(payload, "rb-1") == "rb-1"

    def test_manager_of_the_same_category_passes(self, caches):
        mod, store = caches
        store[("owner_id",)] = "someone-else"
        store[("owner_category_id",)] = "cat-1"
        payload = {"role_id": "manager", "user_id": "mgr", "category_id": "cat-1"}
        assert mod.Helpers.owns_recycle_bin_id(payload, "rb-1") == "rb-1"

    def test_a_stranger_is_forbidden(self, caches):
        mod, store = caches
        store[("owner_id",)] = "someone-else"
        payload = {"role_id": "user", "user_id": "intruder"}
        with pytest.raises(mod.Error) as exc:
            mod.Helpers.owns_recycle_bin_id(payload, "rb-1")
        assert exc.value.status_code == 403

    def test_manager_of_a_different_category_is_forbidden(self, caches):
        mod, store = caches
        store[("owner_id",)] = "someone-else"
        store[("owner_category_id",)] = "cat-OTHER"
        payload = {"role_id": "manager", "user_id": "mgr", "category_id": "cat-mine"}
        with pytest.raises(mod.Error) as exc:
            mod.Helpers.owns_recycle_bin_id(payload, "rb-1")
        assert exc.value.status_code == 403

    def test_missing_entry_is_not_found(self, caches):
        mod, store = caches  # store empty -> get_document returns None
        payload = {"role_id": "user", "user_id": "u1"}
        with pytest.raises(mod.Error) as exc:
            mod.Helpers.owns_recycle_bin_id(payload, "rb-gone")
        assert exc.value.status_code == 404


def _chain(result):
    """A rethink query chain (``.get_all(...).filter(...).pluck(...)[...]``)
    that yields ``result`` however it is walked."""
    m = MagicMock(name="query")
    for step in ("get_all", "filter", "pluck", "distinct", "merge"):
        getattr(m, step).return_value = m
    m.__getitem__.return_value = m
    m.run.return_value = result
    return m


@pytest.fixture
def cascade(monkeypatch):
    """The real ``delete_storage`` driven over a real cascade.

    ``dependent_storages`` is deliberately NOT replaced. The ``recycle_bin``
    table answers with a dependent entry instead, so the code that finds the
    dependants, merges them into the delete list and de-duplicates it all runs
    for real. A fixture that hands the cascade an empty list cannot see what
    the cascade does to the entries it adopts.

    The test steers two things: ``tables["recycle_bin"]`` (who the cascade
    adopts) and ``lane["ok"]`` (whether the delete lanes have a consumer).
    """
    import isardvdi_common.helpers.recycle_bin as mod
    from isardvdi_common.lib import governor_counters, queue_coverage

    Real = mod.RecycleBin  # keep the real class; the factory below shadows the name
    events = []

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    lane = {"ok": True}

    def fake_decision(conn, queue, now=None):
        if lane["ok"]:
            return "ok", {"reason": None, "has_consumer": True, "pool": "pool-1"}
        return "reject", {
            "reason": "no_consumer",
            "has_consumer": False,
            "pool": "pool-1",
        }

    monkeypatch.setattr(queue_coverage, "lane_shed_decision", fake_decision)
    monkeypatch.setattr(
        governor_counters,
        "record_shed",
        lambda conn, reason, pool=None, tier=None, now=None: None,
    )

    # --- rethink layer, answering per table: the recycle_bin reads are the
    #     cascade's own dependant lookup, the storage read is the per-entry
    #     status probe. One live disk -> the branch that queues the deletes.
    tables = {
        "recycle_bin": [{"id": "rb-dep", "storages": [{"id": "s-dep"}]}],
        "storage": ["ready"],
    }
    monkeypatch.setattr(mod.RecycleBin, "_rdb_context", lambda self: _Ctx())
    monkeypatch.setattr(
        type(mod.RecycleBin),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
        raising=False,
    )
    monkeypatch.setattr(mod.r, "table", lambda name: _chain(tables[name]))
    monkeypatch.setattr(mod.r, "args", lambda x: x)

    # --- two entries that each own a user, so a removal driven from ``self``
    #     and one driven from the cascade's list are told apart.
    rb = Real.__new__(Real)
    rb.status = "recycled"
    rb.id = "rb-self"
    rb.owner_id = "owner-1"
    rb.storages = [{"id": "s-self"}]
    rb.templates = [{"id": "t1"}]  # what the dependants hang from
    rb.users = [{"id": "u-self", "category": "cat-1"}]
    rb.groups = rb.categories = []
    rb.agent_type = rb.agent_id = rb.agent_name = None
    rb.agent_category_id = rb.agent_category_name = rb.agent_role = None
    rb._update_agent = lambda user_id: None
    rb._add_task = lambda payload: events.append(("task", "rb-self"))

    dep = Real.__new__(Real)
    dep.status = "recycled"
    dep.id = "rb-dep"
    dep.owner_id = "owner-2"
    dep.storages = [{"id": "s-dep"}]
    dep.templates = []
    dep.users = [{"id": "u-dep", "category": "cat-1"}]
    dep.groups = dep.categories = []
    dep._add_task = lambda payload: events.append(("task", "rb-dep"))

    loaded = {"rb-self": rb, "rb-dep": dep}
    monkeypatch.setattr(mod, "RecycleBin", lambda _id: loaded[_id])

    storages = {}
    for sid in ("s-self", "s-dep"):
        storage = MagicMock(name="storage-" + sid)
        storage.id = sid
        storage.status = "ready"
        storage.path = f"/pool/{sid}.qcow2"
        storage.directory_path = "/pool"
        storage.category = "cat-1"
        storages[sid] = storage

    class FakeStorage:
        exists = staticmethod(lambda sid: True)
        # Default: the base has no children in the storage graph. The
        # dependents-guard tests below override this per test. Having it here
        # (returning []) keeps every existing cascade test green once
        # ``delete_storage`` starts consulting the storage graph.
        get_children = staticmethod(lambda ids, include_deleted=False: [])

        def __new__(cls, sid):
            return storages[sid]

    monkeypatch.setattr(mod, "Storage", FakeStorage)

    pool = MagicMock(name="pool")
    pool.id = "pool-1"
    monkeypatch.setattr(
        mod.StoragePool, "get_best_for_action", staticmethod(lambda *a, **k: pool)
    )
    monkeypatch.setattr(
        mod.StoragePool,
        "mountpoint_for_path",
        classmethod(lambda cls, *a, **k: None),
        raising=False,
    )
    monkeypatch.setattr(
        mod.queue_tiers, "retier_queue", lambda base, task, cat=None: f"q:{task}"
    )
    monkeypatch.setattr(
        mod.Helpers, "get_delete_action", staticmethod(lambda: "delete")
    )

    def fake_task(*a, **k):
        task = MagicMock(name="task")
        task.id = "task-" + str(k.get("storage_id"))
        task.status = "queued"
        task.enqueue = lambda **_: None
        return task

    fake_task._redis = MagicMock(name="redis")
    monkeypatch.setattr(mod, "Task", fake_task)

    monkeypatch.setattr(
        mod.Helpers,
        "update_status",
        staticmethod(lambda rb_id, owner_id, status: events.append((status, rb_id))),
    )
    monkeypatch.setattr(mod.Helpers, "add_log", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(
        mod.NotificationsDataProcessed,
        "delete_users_notifications_data",
        staticmethod(lambda users_ids: None),
    )
    monkeypatch.setattr(mod.time, "sleep", lambda *_: None)

    # --- the destructive call under test. ``remove_user`` is an OCS DELETE:
    #     the cloud account AND everything in it, with no undo.
    monkeypatch.setattr(
        mod.UserStorage,
        "isard_user_storage_remove_users",
        staticmethod(
            lambda users: events.append(("remove_users", [u["id"] for u in users]))
        ),
    )
    monkeypatch.setattr(
        mod.UserStorage,
        "isard_user_storage_remove_groups",
        staticmethod(lambda groups: events.append(("remove_groups", groups))),
    )
    monkeypatch.setattr(
        mod.UserStorage,
        "isard_user_storage_remove_categories",
        staticmethod(
            lambda categories, groups: events.append(("remove_categories", categories))
        ),
    )

    return mod, events, rb, tables, lane


def _removed_users(events):
    return [payload for name, payload in events if name == "remove_users"]


class TestCascadeCarriesTheUserStorageRemoval:
    """The cascade permanently deletes the entries it adopts, so it owes them
    everything a permanent delete owes an entry — including taking the owner's
    personal unit down.

    It is the only chance those entries get: the cascade leaves them
    ``deleting`` and then ``deleted``, and ``delete_storage`` refuses a
    ``deleted`` entry (the guard at the top of this file), so a removal the
    cascade skipped is not late, it is lost. What survives is a disabled
    Nextcloud account holding the user's files for good, after an operator
    asked for a permanent delete.
    """

    def test_the_adopted_dependant_loses_its_personal_unit_too(self, cascade):
        mod, events, rb, tables, lane = cascade

        rb.delete_storage("agent-user")

        # Both entries were deleted, so both owners lose their personal unit.
        assert _removed_users(events) == [["u-self"], ["u-dep"]]

    def test_the_entry_that_owns_no_dependant_is_not_forgotten(self, cascade):
        """The fix moves the removal off ``self`` and onto the delete list; the
        plain single-entry delete has to keep working."""
        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []  # the cascade finds nobody, for real

        rb.delete_storage("agent-user")

        assert _removed_users(events) == [["u-self"]]

    def test_no_account_goes_before_every_disk_is_committed(self, cascade):
        """Order, not just presence: the cascade marks and queues every entry
        it adopted, and only then destroys the accounts.

        A removal fired as each entry is visited would take the first owner's
        account and then, if a later entry raised, leave the caller with a
        half-done delete it is invited to retry — except that account is
        already gone.
        """
        mod, events, rb, tables, lane = cascade

        rb.delete_storage("agent-user")

        assert events == [
            ("deleting", "rb-self"),
            ("task", "rb-self"),
            ("deleting", "rb-dep"),
            ("task", "rb-dep"),
            ("remove_users", ["u-self"]),
            ("remove_users", ["u-dep"]),
        ]

    def test_a_deferred_entry_keeps_its_personal_unit(self, cascade):
        """No consumer on the lane: nothing was enqueued and both entries went
        back to ``recycled``, the state a normal delete re-drives. Destroying
        the cloud accounts anyway would delete the user's files for an
        operation that was declined — and the retry would find nothing left to
        take down."""
        mod, events, rb, tables, lane = cascade
        lane["ok"] = False

        rb.delete_storage("agent-user")

        assert [name for name, _ in events] == ["recycled", "recycled"]

    def test_the_dependant_the_cascade_marked_is_refused_a_second_run(self, cascade):
        """The other face of the guard, for the callers it actually reaches.

        The cascade leaves the entry ``deleted``, so a direct
        ``delete_storage`` on that same entry is refused with a 428 and must
        not run the body a second time — no second account taken down.

        Measured on a live stack 2026-09-08: this holds for the direct callers
        (``desktop_events``, ``deployments``, ``Helpers``), NOT for the API
        path. ``RecycleBinDeleteQueue.enqueue`` writes ``queued`` over the
        status before the worker calls this method, so an entry re-driven
        through ``DELETE /item/recycle-bin/{id}`` walks straight past this
        guard and repeats the removal. That is true of ``main`` too — the fix
        neither causes it nor cures it — but it means the guard is not the
        one-shot the cascade's removal is sometimes argued from.

        ``dep.status`` is set by hand here because ``update_status`` is the
        stub that records ``events``; the real cascade writes it to the row.
        """
        mod, events, rb, tables, lane = cascade

        rb.delete_storage("agent-user")
        assert _removed_users(events) == [["u-self"], ["u-dep"]]

        dep = mod.RecycleBin("rb-dep")
        dep.status = "deleted"
        settled = list(events)

        with pytest.raises(mod.Error) as exc:
            dep.delete_storage("agent-user")

        assert exc.value.status_code == 428
        # Not one further event: no status write, no task, no second removal.
        assert events == settled

    def test_a_dependant_reached_by_both_indexes_is_removed_once(self, cascade):
        """``dependent_storages`` concatenates two index lookups (``parents``
        and ``duplicate_parent_template``), so an entry that hangs off the
        template both ways arrives twice. The de-duplication upstream is what
        keeps this loop from destroying the same account twice — assert the
        count, not just the presence."""
        mod, events, rb, tables, lane = cascade

        rb.delete_storage("agent-user")

        # The fixture's table answers both lookups, so the raw list held
        # rb-dep twice; exactly one removal must come out of it.
        assert _removed_users(events).count(["u-dep"]) == 1

    def test_the_entry_with_no_storages_still_loses_its_personal_unit(self, cascade):
        """The empty path: no disks to delete, so the cascade never runs and
        the entry goes straight to ``deleted``. It is still a permanent delete,
        so it still owes the owner's personal unit."""
        mod, events, rb, tables, lane = cascade
        rb.storages = []

        rb.delete_storage("agent-user")

        assert events == [("deleted", "rb-self"), ("remove_users", ["u-self"])]

    def test_an_entry_that_owns_nobody_removes_nothing(self, cascade):
        """No users, groups or categories on either entry: the loop has to fall
        through all three branches and call nothing. A removal driven off an
        empty list would be an OCS call with no subject."""
        mod, events, rb, tables, lane = cascade
        rb.users = []
        mod.RecycleBin("rb-dep").users = []

        rb.delete_storage("agent-user")

        assert [name for name, _ in events] == [
            "deleting",
            "task",
            "deleting",
            "task",
        ]

    def test_a_cascade_that_fails_partway_destroys_no_account(
        self, cascade, monkeypatch
    ):
        """Second step after the first already failed. The removal sits after
        the ``try``, and the ``except`` re-raises, so a cascade that dies on its
        second entry must leave both accounts standing: the caller is invited
        to retry, and a retry cannot undo a destroyed cloud account."""
        mod, events, rb, tables, lane = cascade
        real_update = mod.Helpers.update_status

        def explode(rb_id, owner_id, status):
            if rb_id == "rb-dep":
                raise RuntimeError("rethink went away mid-cascade")
            return real_update(rb_id, owner_id, status)

        monkeypatch.setattr(mod.Helpers, "update_status", staticmethod(explode))

        with pytest.raises(mod.Error) as exc:
            rb.delete_storage("agent-user")

        assert exc.value.status_code == 500
        assert _removed_users(events) == []


class _Child:
    """A storage-graph child row, as ``Storage.get_children`` returns it."""

    def __init__(self, cid, status="ready", path=None):
        self.id = cid
        self.status = status
        self.path = path or f"/pool/{cid}.qcow2"


def _queued(events):
    return [e for e in events if e[0] == "task"]


class TestDeleteStorageRefusesLiveStorageGraphDependents:
    """The recycle-bin purge decides what to drag along over the DOMAIN graph
    (``dependent_storages``) and then unlinks STORAGE files.
    A disk can have a child in the STORAGE graph with no domain of its own (the
    disks page posts a parent and no domain), invisible to the domain walk. The
    purge then unlinks the file that child reads through.

    These drive the REAL ``delete_storage`` over the real cascade — not the
    isolated ``uncovered_storage_children`` helper, which nothing in production
    called. Red on ``main``: ``main`` queues the delete regardless of the
    storage-graph child, so the base's qcow2 is unlinked under a live child.
    """

    def test_a_live_uncovered_child_defers_the_entry_instead_of_purging(
        self, cascade, monkeypatch
    ):
        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []  # single entry, no domain-graph dependents
        # ``s-self`` (the base being purged) still has a live child that is NOT
        # itself in this deletion — exactly the derived desktop/disk that keeps
        # reading through the base.
        monkeypatch.setattr(
            mod.Storage,
            "get_children",
            staticmethod(
                lambda ids, include_deleted=False: (
                    [_Child("c-live", "ready")] if "s-self" in ids else []
                )
            ),
        )

        rb.delete_storage("agent-user")

        # No delete task was ever enqueued: the base file is never targeted.
        assert _queued(events) == []
        assert ("deleting", "rb-self") not in events
        assert ("deleted", "rb-self") not in events
        # It is left recycled (pending), the state a normal delete re-drives,
        # with a visible reason — never silently dropped.
        assert ("recycled", "rb-self") in events

    def test_a_child_that_is_part_of_the_deletion_does_not_block(
        self, cascade, monkeypatch
    ):
        """The legitimate cascade: the child is itself being deleted (covered),
        so the purge must proceed — otherwise nothing with derivatives could
        ever be emptied."""
        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []
        # The only child of the base is ``s-self``'s own deletion set member.
        monkeypatch.setattr(
            mod.Storage,
            "get_children",
            staticmethod(
                lambda ids, include_deleted=False: (
                    [_Child("s-self", "ready")] if "s-self" in ids else []
                )
            ),
        )

        rb.delete_storage("agent-user")

        assert _queued(events) == [("task", "rb-self")]
        assert ("deleting", "rb-self") in events

    def test_a_deleted_or_recycled_child_does_not_block(self, cascade, monkeypatch):
        """A child already going away (``deleted``/``recycled``) is not a live
        dependant; it must not deadlock the purge."""
        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []
        monkeypatch.setattr(
            mod.Storage,
            "get_children",
            staticmethod(
                lambda ids, include_deleted=False: (
                    [
                        _Child("gone", "deleted"),
                        _Child("also-going", "recycled"),
                    ]
                    if "s-self" in ids
                    else []
                )
            ),
        )

        rb.delete_storage("agent-user")

        assert _queued(events) == [("task", "rb-self")]


class TestABlockedEntryKeepsItsAncestors:
    """``rb-self`` holds the parent disk ``s-self``; ``rb-dep``, in the same
    purge, holds its child ``s-dep``. Once ``rb-dep`` is refused, ``s-dep``
    stays, so purging ``s-self`` would cut the chain under it."""

    @staticmethod
    def _graph(mod, graph):
        mod.Storage.get_children = staticmethod(
            lambda ids, include_deleted=False: [
                child for sid in ids for child in graph.get(sid, [])
            ]
        )

    @pytest.mark.parametrize("child_status", ["recycled", "ready"])
    def test_the_parent_of_a_refused_entry_is_refused_too(self, cascade, child_status):
        mod, events, rb, tables, lane = cascade
        self._graph(
            mod,
            {
                "s-self": [_Child("s-dep", child_status)],
                "s-dep": [_Child("x-live", "ready")],
            },
        )

        rb.delete_storage("agent-user")

        assert _queued(events) == []
        assert ("recycled", "rb-dep") in events
        assert ("recycled", "rb-self") in events
        assert not [e for e in events if e[0] in ("deleting", "deleted")]

    def test_an_independent_entry_still_purges(self, cascade, monkeypatch):
        mod, events, rb, tables, lane = cascade
        self._graph(mod, {"s-dep": [_Child("x-live", "ready")]})
        kwargs = []
        real_task = mod.Task

        def capture(*a, **k):
            kwargs.append(k["job_kwargs"]["kwargs"])
            return real_task(*a, **k)

        capture._redis = real_task._redis
        monkeypatch.setattr(mod, "Task", capture)
        stored = []
        monkeypatch.setattr(
            mod.purge_context,
            "store",
            lambda redis, covered, live: stored.append((covered, live)) or "ref-1",
        )

        rb.delete_storage("agent-user")

        assert _queued(events) == [("task", "rb-self")]
        assert ("deleting", "rb-self") in events
        assert ("recycled", "rb-dep") in events
        # The kept disk is not handed to the worker as going away.
        assert [covered for covered, _ in stored] == [["/pool/s-self.qcow2"]]
        assert [k["purge_ref"] for k in kwargs] == ["ref-1"]

    def test_a_parent_whose_child_is_purged_with_it_still_purges(self, cascade):
        mod, events, rb, tables, lane = cascade
        self._graph(mod, {"s-self": [_Child("s-dep", "recycled")]})

        rb.delete_storage("agent-user")

        assert sorted(_queued(events)) == [("task", "rb-dep"), ("task", "rb-self")]
        assert ("deleting", "rb-self") in events
        assert ("deleting", "rb-dep") in events


class TestPurgeJobsStayTiny:
    """A delete job carries a ref, not the pass's lists."""

    def test_the_job_kwargs_hold_a_ref_not_the_lists(self, cascade, monkeypatch):
        import pickle

        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []
        kwargs = []
        real_task = mod.Task

        def capture(*a, **k):
            kwargs.append(k["job_kwargs"]["kwargs"])
            return real_task(*a, **k)

        capture._redis = real_task._redis
        monkeypatch.setattr(mod, "Task", capture)
        stored = []
        monkeypatch.setattr(
            mod.purge_context,
            "store",
            lambda redis, covered, live: stored.append((covered, live)) or "ref-1",
        )
        monkeypatch.setattr(
            mod.r,
            "table",
            lambda name: _chain(
                [{"id": f"live-{i}", "status": "ready"} for i in range(25000)]
                if name == "storage"
                else []
            ),
        )

        rb.delete_storage("agent-user")

        assert kwargs and all(k["purge_ref"] == "ref-1" for k in kwargs)
        assert all("live_uuids" not in k and "covered_paths" not in k for k in kwargs)
        assert all(len(pickle.dumps(k)) < 16 * 1024 for k in kwargs)
        assert len(stored[0][1]) >= 25000


def _record_stores(mod, monkeypatch):
    stored = []
    monkeypatch.setattr(
        mod.purge_context,
        "store",
        lambda redis, covered, live: stored.append((covered, live)) or "ref-1",
    )
    return stored


class TestOnlyAPassThatEnqueuesStoresItsLists:
    """Blocked, deferred and already-deleted entries leave no stored copy behind."""

    def test_a_blocked_pass_stores_nothing(self, cascade, monkeypatch):
        mod, events, rb, tables, lane = cascade
        tables["recycle_bin"] = []
        monkeypatch.setattr(
            mod.Storage,
            "get_children",
            staticmethod(
                lambda ids, include_deleted=False: (
                    [_Child("c-live", "ready")] if "s-self" in ids else []
                )
            ),
        )
        stored = _record_stores(mod, monkeypatch)

        rb.delete_storage("agent-user")

        assert ("recycled", "rb-self") in events
        assert stored == []

    def test_a_deferred_pass_stores_nothing(self, cascade, monkeypatch):
        mod, events, rb, tables, lane = cascade
        lane["ok"] = False
        stored = _record_stores(mod, monkeypatch)

        rb.delete_storage("agent-user")

        assert [name for name, _ in events] == ["recycled", "recycled"]
        assert stored == []

    def test_a_pass_whose_disks_are_all_deleted_stores_nothing(
        self, cascade, monkeypatch
    ):
        mod, events, rb, tables, lane = cascade
        tables["storage"] = ["deleted"]
        stored = _record_stores(mod, monkeypatch)

        rb.delete_storage("agent-user")

        assert ("deleted", "rb-self") in events
        assert stored == []

    def test_a_pass_that_enqueues_stores_its_lists_once(self, cascade, monkeypatch):
        mod, events, rb, tables, lane = cascade
        kwargs = []
        real_task = mod.Task

        def capture(*a, **k):
            kwargs.append(k["job_kwargs"]["kwargs"])
            return real_task(*a, **k)

        capture._redis = real_task._redis
        monkeypatch.setattr(mod, "Task", capture)
        stored = _record_stores(mod, monkeypatch)

        rb.delete_storage("agent-user")

        assert sorted(_queued(events)) == [("task", "rb-dep"), ("task", "rb-self")]
        assert len(stored) == 1
        assert [k["purge_ref"] for k in kwargs] == ["ref-1", "ref-1"]
