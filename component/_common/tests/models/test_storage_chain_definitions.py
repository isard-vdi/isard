# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pin the *shape* of chain definitions on ``Storage`` so the DB-side
backing-chain mirror (``storage.parent`` / domain disks[*].parent) keeps
matching the on-disk reality main establishes.

Background — these tests guard against three classes of regression
observed during the apiv4-integration port:

1. The ``find`` chain accidentally referenced an unimplemented
   ``storage_domains_force_update`` handler instead of main's
   ``storage_update_parent`` — silently no-oping the post-find
   reconciliation step.
2. ``enqueue_template_creation_chain_from_desktop`` replaced engine's
   SSH path but dropped the equivalent of its post-SSH
   ``Storage(id).find()`` reconciliation, so neither the new template
   nor the rebased desktop storage rows ever had their ``parent``
   field refreshed.
3. ``rsync`` / ``mv`` accumulated extra ``storage_domains_force_update``
   dependents that don't exist on main and rely on a handler that was
   never implemented.

The tests build a bare ``Storage`` via ``__new__`` (no DB hit), patch
``Storage.create_task`` at the *class* level to capture the chain dict
the method would have built, and walk that dict to assert exactly which
task names appear and which don't. They do NOT execute the chain —
chain execution is covered by the change-handler consumer tests.
"""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from isardvdi_common.models.storage import Storage
from rq.job import JobStatus


@pytest.fixture(autouse=True)
def _repair_storage_new_slot():
    """Undo the process-wide damage ``patch(... "Storage.__new__")`` leaves behind.

    Assigning ``__new__`` on a class switches its C-level ``tp_new`` to
    ``slot_tp_new``. Deleting the attribute again does NOT switch it back:
    CPython's ``update_one_slot`` special-cases ``__new__`` and re-uses the
    type's *current* ``tp_new``. So after ``mock.patch`` restores, we are left
    with ``tp_new == slot_tp_new`` dispatching to the inherited
    ``object.__new__``, and every later ``Storage(some_id)`` in the same
    interpreter dies with::

        TypeError: object.__new__() takes exactly one argument (the type to instantiate)

    That made the whole ``_common`` suite order-dependent: any module collected
    after this one could no longer construct a ``Storage``. Reinstall an
    explicit pass-through ``__new__`` (semantically identical to the default)
    so construction keeps working.
    """
    yield
    if "__new__" not in Storage.__dict__:
        Storage.__new__ = staticmethod(lambda cls, *args, **kwargs: object.__new__(cls))


@pytest.fixture(autouse=True)
def _guards_admit(monkeypatch):
    """The chain shape is under test here; the guards have their own tests."""
    from isardvdi_common.models import storage as mod

    monkeypatch.setattr(Storage, "guard", lambda self, *a, **k: None)
    monkeypatch.setattr(mod.queue_coverage, "check_shed", lambda *a, **k: None)
    monkeypatch.setattr(Storage, "category", None)


def _bare_storage(
    *,
    id: str = "src-storage-1",
    directory_path: str = "/isard/groups",
    type: str = "qcow2",
    user_id: str = "u1",
    parent: str | None = None,
) -> Storage:
    """Construct a Storage without hitting Redis or RethinkDB.

    ``RethinkCustomBase.__setattr__`` writes through to RethinkDB on
    every assignment, so use ``object.__setattr__`` to populate just the
    attrs the chain methods read (id / directory_path / type / user_id /
    parent). ``path``, ``pool`` and ``status`` are properties; tests
    patch them on the class as needed.
    """
    s = Storage.__new__(Storage)
    object.__setattr__(s, "id", id)
    object.__setattr__(s, "directory_path", directory_path)
    object.__setattr__(s, "type", type)
    object.__setattr__(s, "user_id", user_id)
    object.__setattr__(s, "parent", parent)
    object.__setattr__(s, "status", "ready")
    object.__setattr__(s, "pending_actions", {})
    # Chain methods end with ``return self.task``. With ``create_task``
    # mocked out, ``self.task`` is never set; __getattr__ would fall
    # through to RethinkDB. Pre-seed it.
    object.__setattr__(s, "task", None)
    return s


def _collect_task_names(dep_list):
    """Yield every ``task`` string reachable from a ``dependents`` list."""
    for dep in dep_list or []:
        if "task" in dep:
            yield dep["task"]
        for nested in _collect_task_names(dep.get("dependents")):
            yield nested


def _walk_with_parents(dep_list, parent_task=None):
    """Yield ``(parent_task, dep_dict)`` for every dep in the tree."""
    for dep in dep_list or []:
        yield (parent_task, dep)
        for nested in _walk_with_parents(dep.get("dependents"), dep.get("task")):
            yield nested


# ---------------------------------------------------------------------------
# find: mirrors main's `find -> storage_update_pool -> storage_update_parent`
# ---------------------------------------------------------------------------


def test_find_chain_ends_with_storage_update_parent():
    """Regression: the post-port ``find`` chain wired the unimplemented
    ``storage_domains_force_update`` handler. Main's chain ends with
    ``storage_update_parent`` so the discovered storage's parent field
    is reconciled from the on-disk backing-filename."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.find(user_id="u1")
    dependents = mock_create.call_args.kwargs["dependents"]
    names = list(_collect_task_names(dependents))
    assert "storage_update_pool" in names
    assert "storage_update_parent" in names
    assert "storage_domains_force_update" not in names
    parents = {dep["task"]: parent for parent, dep in _walk_with_parents(dependents)}
    assert parents["storage_update_parent"] == "storage_update_pool"


def test_find_rides_the_tier_it_is_given():
    """A bulk find rides the governed bulk lane, not the foreground default one."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.find(user_id="u1", priority="bulk")
    assert mock_create.call_args.kwargs["queue"] == "storage.poolA.bulk"


def _pool_update_kwargs(dependents):
    return [
        dep["job_kwargs"]["kwargs"]
        for _parent, dep in _walk_with_parents(dependents)
        if dep.get("task") == "storage_update_pool"
    ]


def test_the_chains_that_park_the_row_finalize_as_its_owner():
    s = _bare_storage(id="s1")
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
        patch.object(Storage, "set_maintenance"),
        patch.object(Storage, "_refusal", return_value=None),
        patch.object(Storage, "_refuse_if_path_backs_disks"),
        patch.object(
            Storage,
            "path",
            new_callable=PropertyMock,
            return_value="/isard/groups/s1.qcow2",
        ),
        patch.object(Storage, "_rdb_context"),
        patch("rethinkdb.r"),
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.delete_path(user_id="u1", path="/isard/templates/s1.qcow2")
        s.set_path(user_id="u1", new_path="/isard/templates/s1.qcow2")
    assert mock_create.call_count == 2
    for call in mock_create.call_args_list:
        kwargs = _pool_update_kwargs(call.kwargs["dependents"])
        assert [k.get("owner") for k in kwargs] == [True]


def test_set_path_finds_the_file_at_the_new_path():
    s = _bare_storage(id="s1")
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
        patch.object(Storage, "set_maintenance"),
        patch.object(Storage, "_refusal", return_value=None),
        patch.object(Storage, "_refuse_if_path_backs_disks"),
        patch.object(
            Storage,
            "path",
            new_callable=PropertyMock,
            return_value="/isard/groups/s1.qcow2",
        ),
        patch.object(Storage, "_rdb_context"),
        patch("rethinkdb.r"),
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.set_path(user_id="u1", new_path="/isard/templates/s1.qcow2")
    dependents = mock_create.call_args.kwargs["dependents"]
    paths = [
        dep["job_kwargs"]["kwargs"]["storage_path"]
        for _parent, dep in _walk_with_parents(dependents)
        if dep.get("task") == "find"
    ]
    assert paths == ["/isard/templates/s1.qcow2"]


def test_a_find_reads_the_row_as_an_observer():
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.find(user_id="u1")
    kwargs = _pool_update_kwargs(mock_create.call_args.kwargs["dependents"])
    assert kwargs and all("owner" not in k for k in kwargs)


# ---------------------------------------------------------------------------
# disconnect_chain: pin existing behaviour (already correct, matches main)
# ---------------------------------------------------------------------------


def test_disconnect_chain_still_runs_storage_update_parent():
    """Disconnect rewrites the on-disk file to have no backing chain;
    the trailing ``storage_update_parent`` is what flips
    ``storage.parent`` to None."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "set_maintenance"),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.disconnect_chain(user_id="u1")
    dependents = mock_create.call_args.kwargs["dependents"]
    names = list(_collect_task_names(dependents))
    assert "qemu_img_info_backing_chain" in names
    assert "storage_update" in names
    assert "storage_update_parent" in names
    parents = {dep["task"]: parent for parent, dep in _walk_with_parents(dependents)}
    assert parents["storage_update_parent"] == "storage_update"
    update_parent = next(
        dep
        for _, dep in _walk_with_parents(dependents)
        if dep["task"] == "storage_update_parent"
    )
    assert update_parent["job_kwargs"]["kwargs"]["disconnected"] is True


# ---------------------------------------------------------------------------
# sparsify: the trailing clear_pending_action removes the sparsify mark
# ---------------------------------------------------------------------------


def test_sparsify_chain_clears_the_pending_action_after_the_refresh():
    """Sparsify hangs a ``clear_pending_action`` off its post-sparsify
    ``storage_update`` so the ``sparsify`` mark clears only once the operation
    succeeded and the re-measure landed — never at enqueue time, never on
    failure (the finalize step gates on the chain's success)."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "set_maintenance"),
        patch.object(Storage, "domains", new=[]),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.sparsify(user_id="u1")
    assert mock_create.call_args.kwargs["task"] == "sparsify"
    dependents = mock_create.call_args.kwargs["dependents"]
    names = list(_collect_task_names(dependents))
    assert "qemu_img_info_backing_chain" in names
    assert "storage_update" in names
    assert "clear_pending_action" in names
    parents = {dep["task"]: parent for parent, dep in _walk_with_parents(dependents)}
    assert parents["clear_pending_action"] == "storage_update"
    clear = next(
        dep
        for _, dep in _walk_with_parents(dependents)
        if dep["task"] == "clear_pending_action"
    )
    assert clear["job_kwargs"]["kwargs"] == {"storage_id": s.id, "action": "sparsify"}


def test_a_failed_sparsify_releases_the_disk_and_its_domains():
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "set_maintenance"),
        patch.object(Storage, "domains", new=[MagicMock(id="d1")]),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.sparsify(user_id="u1")
    dependents = mock_create.call_args.kwargs["dependents"]
    release = next(d for d in dependents if d["task"] == "update_status")
    assert release["queue"] == "core"
    statuses = release["job_kwargs"]["kwargs"]["statuses"]
    for outcome in ("failed", "canceled"):
        assert statuses[outcome]["ready"] == {"storage": [s.id]}
        assert statuses[outcome]["Stopped"] == {"domain": ["d1"]}
    assert "finished" not in statuses


# dig_holes: parked through set_maintenance, released whatever the outcome


def _dig(domains, refused=None, **kwargs):
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task", return_value="t1") as mock_create,
        patch.object(Storage, "set_maintenance", side_effect=refused) as mock_park,
        patch.object(Storage, "domains", new=domains),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        try:
            result = s.dig_holes(user_id="u1", priority="low", **kwargs)
        except Exception as exc:
            result = exc
    return s, result, mock_create, mock_park


def _desktop(status="Stopped"):
    return MagicMock(id="d1", kind="desktop", status=status)


def test_dig_holes_parks_a_desktop_disk_and_releases_it_on_failure():
    s, task_id, create, park = _dig([_desktop()])
    assert task_id == "t1"
    park.assert_called_once_with("dig_holes")
    kwargs = create.call_args.kwargs
    assert kwargs["task"] == "dig_holes"
    assert kwargs["queue"] == "storage.poolA.low"
    assert kwargs["job_kwargs"]["kwargs"] == {"storage_path": s.path, "verify": False}
    parents = {
        dep["task"]: parent for parent, dep in _walk_with_parents(kwargs["dependents"])
    }
    assert parents["storage_update"] == "qemu_img_info_backing_chain"
    release = next(d for d in kwargs["dependents"] if d["task"] == "update_status")
    statuses = release["job_kwargs"]["kwargs"]["statuses"]
    for outcome in ("failed", "canceled"):
        assert statuses[outcome]["ready"] == {"storage": [s.id]}
        assert statuses[outcome]["Stopped"] == {"domain": ["d1"]}
    verdict = kwargs["dependents"][-1]
    assert verdict["task"] == "dig_holes_result" and verdict["queue"] == "core"
    assert verdict["job_kwargs"]["kwargs"] == {"storage_id": s.id, "since": None}


def test_dig_holes_hands_the_mark_age_to_its_verdict():
    s = _bare_storage()
    object.__setattr__(s, "pending_actions", {"dig_holes": {"since": 1700000000}})
    with (
        patch.object(Storage, "create_task", return_value="t1") as create,
        patch.object(Storage, "set_maintenance"),
        patch.object(Storage, "domains", new=[_desktop()]),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.dig_holes(user_id="u1", priority="low")
    verdict = create.call_args.kwargs["dependents"][-1]
    assert verdict["job_kwargs"]["kwargs"]["since"] == 1700000000


def test_dig_holes_hands_verify_to_the_worker():
    s, _, create, _ = _dig([_desktop()], verify=True)
    assert create.call_args.kwargs["job_kwargs"]["kwargs"] == {
        "storage_path": s.path,
        "verify": True,
    }


def test_a_dig_of_a_base_its_descendants_read_only_prepares_a_copy():
    template = MagicMock(id="t1", kind="template", status="Stopped")
    with (
        patch.object(
            Storage,
            "get_children",
            classmethod(lambda cls, ids, include_deleted=False: ["c1"]),
        ),
        patch.object(Storage, "perms", ["r"], create=True),
        patch.object(Storage, "prepare_base_change", return_value="p1") as prepare,
    ):
        s, result, create, park = _dig([template], verify=False)
    assert result == "p1"
    assert prepare.call_args.args == ("u1", "dig_holes")
    park.assert_not_called()
    create.assert_not_called()


def test_a_template_disk_nothing_reads_is_dug_in_place():
    template = MagicMock(id="t1", kind="template", status="Stopped")
    with (
        patch.object(
            Storage,
            "get_children",
            classmethod(lambda cls, ids, include_deleted=False: []),
        ),
        patch.object(Storage, "perms", ["r"], create=True),
        patch.object(Storage, "_blocks_on_header_dependents", return_value=False),
    ):
        s, _, create, _ = _dig([template], verify=False)
    assert create.call_args.kwargs["task"] == "dig_holes"


def test_a_dig_the_registry_refuses_queues_nothing():
    from isardvdi_common.helpers.error_factory import Error

    refused = Error(
        "precondition_required", "children", description_code="storage_has_children"
    )
    _, result, create, park = _dig([_desktop()], refused=refused)
    assert result is refused
    park.assert_called_once_with("dig_holes")
    create.assert_not_called()


def test_dig_holes_clears_its_mark_after_the_measure():
    s, _, create, _ = _dig([_desktop()])
    dependents = create.call_args.kwargs["dependents"]
    parents = {dep["task"]: parent for parent, dep in _walk_with_parents(dependents)}
    assert parents["clear_pending_action"] == "storage_update"
    clear = next(
        dep
        for _, dep in _walk_with_parents(dependents)
        if dep["task"] == "clear_pending_action"
    )
    assert clear["job_kwargs"]["kwargs"] == {"storage_id": s.id, "action": "dig_holes"}


# ---------------------------------------------------------------------------
# rsync / mv: storage_domains_force_update must not be present
# ---------------------------------------------------------------------------


def test_rsync_chain_does_not_reference_storage_domains_force_update():
    """The unimplemented handler was accumulated during port; main's
    rsync chain stops at ``update_status``."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "set_maintenance"),
        patch.object(
            Storage,
            "pool",
            new_callable=PropertyMock,
            return_value=MagicMock(id="poolA"),
        ),
        patch.object(
            Storage,
            "status",
            new_callable=PropertyMock,
            return_value="ready",
            create=True,
        ),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
        patch(
            "isardvdi_common.models.storage.get_queue_from_storage_pools",
            return_value="poolA",
        ),
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.rsync(user_id="u1", destination_path="/isard/templates/x.qcow2")
    dependents = mock_create.call_args.kwargs["dependents"]
    names = list(_collect_task_names(dependents))
    assert "storage_domains_force_update" not in names


def test_mv_chain_does_not_reference_storage_domains_force_update():
    """Same regression class as rsync."""
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "set_maintenance"),
        patch.object(
            Storage,
            "pool",
            new_callable=PropertyMock,
            return_value=MagicMock(id="poolA"),
        ),
        patch.object(
            Storage,
            "status",
            new_callable=PropertyMock,
            return_value="ready",
            create=True,
        ),
        patch.object(
            Storage, "domains", new_callable=PropertyMock, return_value=[], create=True
        ),
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
        patch(
            "isardvdi_common.models.storage.get_queue_from_storage_pools",
            return_value="poolA",
        ),
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.mv(user_id="u1", destination_path="/isard/templates")
    dependents = mock_create.call_args.kwargs["dependents"]
    names = list(_collect_task_names(dependents))
    assert "storage_domains_force_update" not in names


# ---------------------------------------------------------------------------
# enqueue_template_creation_chain_from_desktop: BOTH storage_update steps
# must have a storage_update_parent dependent that names the right storage
# ---------------------------------------------------------------------------


class _ParkedRow:
    """Stand-in for the NEW template storage row the chain parks.

    A plain object rather than a ``MagicMock`` on purpose: a MagicMock
    auto-creates any attribute on first read, so a field the chain never
    writes would look written and the assertions would pass vacuously.
    """

    def __init__(self, storage_id):
        self.id = storage_id
        self.pool = MagicMock(id="dst-pool")
        self.path = f"/isard/templates/{storage_id}.qcow2"
        self.type = "qcow2"
        self.set_maintenance = MagicMock()


def _run_template_chain(s, template_storage_id):
    """Run the template chain on ``s`` with the heavy bits mocked out and
    return the captured ``create_task`` mock plus the parked template row."""
    tpl_storage_obj = _ParkedRow(template_storage_id)

    # The chain calls ``Storage(template_storage_id)`` once. Route that
    # construction to our mock without affecting the bare ``s`` already
    # constructed by the test.
    real_new = Storage.__new__

    def fake_new(cls, *args, **kwargs):
        if args and args[0] == template_storage_id:
            return tpl_storage_obj
        return real_new(cls)

    with (
        patch.object(Storage, "create_task") as mock_create,
        # These tests are about the SHAPE of the definition and run with no fleet;
        # admission is pinned in its own suite.
        patch.object(Storage, "_preflight_lane"),
        patch.object(Storage, "exists", return_value=True),
        patch.object(Storage, "get", return_value={"status": "ready"}),
        patch.object(
            Storage,
            "pool",
            new_callable=PropertyMock,
            return_value=MagicMock(id="src-pool"),
        ),
        patch("isardvdi_common.models.storage.Storage.__new__", side_effect=fake_new),
    ):
        s.enqueue_template_creation_chain_from_desktop(
            desktop_id="desktop-1",
            template_id="template-1",
            template_storage_id=template_storage_id,
        )
    return mock_create, tpl_storage_obj


def _template_chain_dependents(s, template_storage_id):
    """The captured ``dependents`` dict of the template chain."""
    mock_create, _ = _run_template_chain(s, template_storage_id)
    return mock_create.call_args.kwargs["dependents"]


# ---------------------------------------------------------------------------
# enqueue_template_creation_chain_from_desktop: a parked row is also an owner
# of the chain's tasks
# ---------------------------------------------------------------------------


def test_template_chain_lists_its_tasks_under_the_parked_row_too():
    """The chain's only task is created on the DESKTOP's row, but the disk it
    is producing is the TEMPLATE's. Listed only under the desktop, the template
    row's own task history would be empty for the whole copy — the one moment
    a user has something to watch."""
    s = _bare_storage(id="src-desktop-storage")
    mock_create, _ = _run_template_chain(s, "new-template-storage-99")
    assert mock_create.call_args.kwargs["index_owners"] == [
        s.id,
        "new-template-storage-99",
    ]


def test_the_row_this_chain_parks_is_the_row_it_lists_under():
    """Naming the parked row as an owner of the chain's tasks IS the park: it
    is what makes the index answer "what is this row busy with" for a row whose
    chain another row started, which is what the 428 gate and the self-heal
    both ask. There is no second marker to drift from."""
    s = _bare_storage(id="src-desktop-storage")
    mock_create, parked = _run_template_chain(s, "new-template-storage-99")
    owners = mock_create.call_args.kwargs["index_owners"]
    assert set(owners) - {s.id} == {parked.id}
    assert not hasattr(parked, "parked_by"), "the marker is retired"


def test_the_desktop_row_keeps_its_own_tasks_listed():
    """The origin does not lose its history to the row it parks."""
    s = _bare_storage(id="src-desktop-storage")
    mock_create, _ = _run_template_chain(s, "new-template-storage-99")
    assert mock_create.call_args.kwargs["index_owners"][0] == s.id


# ---------------------------------------------------------------------------
# check_backing_chain: a check can also set the parent from what it read
# ---------------------------------------------------------------------------


def test_a_check_can_set_the_parent_from_the_backing_it_read():
    """A row adopted from a backing path has neither a size nor a parent. The
    check that measures it sets the parent only after its reading landed, and
    still reads as an observer."""
    s = _bare_storage(id="base")
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.check_backing_chain(user_id="u1", update_parent=True)
    kwargs = mock_create.call_args.kwargs
    assert kwargs["task"] == "qemu_img_info_backing_chain"
    assert kwargs["dependents"] == [
        {
            "queue": "core",
            "task": "storage_update",
            "job_kwargs": {"kwargs": {"observer": True}},
            "dependents": [
                {
                    "queue": "core",
                    "task": "storage_update_parent",
                    "job_kwargs": {"kwargs": {"storage_id": "base"}},
                }
            ],
        }
    ]


def test_a_plain_check_leaves_the_parent_alone():
    s = _bare_storage()
    with (
        patch.object(Storage, "create_task") as mock_create,
        patch("isardvdi_common.models.storage.StoragePool") as mock_pool,
    ):
        mock_pool.get_best_for_action.return_value = MagicMock(id="poolA")
        s.check_backing_chain(user_id="u1")
    names = list(_collect_task_names(mock_create.call_args.kwargs["dependents"]))
    assert names == ["storage_update"]


# --- a copy the worker refuses hands the desktop back instead of failing it ---


def _find(dep_list, task_name):
    for dep in dep_list or []:
        if dep.get("task") == task_name:
            return dep
        found = _find(dep.get("dependents"), task_name)
        if found:
            return found
    return None


def test_the_root_move_carries_the_move_failed_step():
    """It hangs off the root: the only member whose failure leaves the file untouched."""
    s = _bare_storage(id="src-desktop-storage")
    mock_create, _ = _run_template_chain(s, "new-template-storage-99")
    assert mock_create.call_args.kwargs["task"] == "move"
    direct = mock_create.call_args.kwargs["dependents"]
    step = next(d for d in direct if d["task"] == "template_move_failed")
    assert step["queue"] == "core"
    assert step["job_kwargs"]["kwargs"] == {
        "desktop_id": "desktop-1",
        "template_id": "template-1",
        "template_storage_id": "new-template-storage-99",
        "desktop_restore": {},
    }
    # and the copy itself still follows the move
    assert any(d["task"] == "create" for d in direct)


def test_the_move_failed_step_carries_what_the_caller_parked():
    s = _bare_storage(id="src-desktop-storage")
    tpl = _ParkedRow("new-template-storage-99")
    real_new = Storage.__new__

    def fake_new(cls, *args, **kwargs):
        if args and args[0] == tpl.id:
            return tpl
        return real_new(cls)

    with (
        patch.object(Storage, "create_task") as mock_create,
        patch.object(Storage, "_preflight_lane"),
        patch.object(Storage, "exists", return_value=True),
        patch.object(Storage, "get", return_value={"status": "ready"}),
        patch.object(
            Storage,
            "pool",
            new_callable=PropertyMock,
            return_value=MagicMock(id="src-pool"),
        ),
        patch("isardvdi_common.models.storage.Storage.__new__", side_effect=fake_new),
    ):
        s.enqueue_template_creation_chain_from_desktop(
            desktop_id="desktop-1",
            template_id="template-1",
            template_storage_id=tpl.id,
            desktop_restore={"parents": ["base-1"]},
        )
    step = _find(mock_create.call_args.kwargs["dependents"], "template_move_failed")
    assert step["job_kwargs"]["kwargs"]["desktop_restore"] == {"parents": ["base-1"]}


def test_the_terminal_step_only_fails_a_desktop_still_parked():
    """Once the desktop was handed back, the terminal mapping must not fail it."""
    s = _bare_storage(id="src-desktop-storage")
    terminal = _find(
        _template_chain_dependents(s, "new-template-storage-99"), "update_status"
    )
    kwargs = terminal["job_kwargs"]["kwargs"]
    assert kwargs["only_while"] == {
        "domain": "desktop-1",
        "statuses": ["CreatingTemplate"],
    }
    # the mapping itself is unchanged for every other failure
    assert "desktop-1" in kwargs["statuses"][JobStatus.FAILED]["Failed"]["domain"]
