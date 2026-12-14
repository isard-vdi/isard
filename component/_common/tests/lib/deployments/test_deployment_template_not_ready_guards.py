#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Synchronous "template not ready" guards on the deployment paths.

Before this fix a deployment created (or edited/recreated) with a template in
``CreatingTemplate`` (or any other unusable status) returned a success code and
then silently produced zero desktops: the per-desktop ``new_from_template``
raised ``template_not_ready`` inside the background ``new_from_templateTh`` loop,
which swallowed it. These guards move the check *before* anything is created or
mutated, so the caller gets a synchronous 428.

Each method runs unmocked; rethink and the per-template collaborators are
stubbed. The assertions pin the SPECIFIC ``template_not_ready`` code (not merely
"some Error"): the create loop sits next to a ``not_found`` guard, so a test that
only checked "raises" could not tell the two apart (mutation-method blind spot).
"""
from unittest.mock import MagicMock

import pytest
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.lib.deployments import deployment_users as umod
from isardvdi_common.lib.deployments import deployments as mod

DP = mod.DeploymentsProcessed
DU = umod.DeploymentUsers


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Dispatched(Exception):
    """Raised by the stubbed dispatch to prove the create path reached it."""


@pytest.fixture
def rdb(monkeypatch):
    """Stub the shared rethink connection on both DeploymentsProcessed and
    DeploymentUsers; return the single mocked ``r.table`` both modules see."""
    for m, cls in ((mod, DP), (umod, DU)):
        monkeypatch.setattr(cls, "_rdb_context", classmethod(lambda cls: _Ctx()))
        monkeypatch.setattr(
            type(cls), "_rdb_connection", property(lambda self: MagicMock(name="conn"))
        )
    tbl = MagicMock(name="r.table")
    monkeypatch.setattr(mod.r, "table", lambda name: tbl)
    monkeypatch.setattr(mod.r, "args", lambda x: ("ARGS", x))
    monkeypatch.setattr(umod.r, "table", lambda name: tbl)
    monkeypatch.setattr(umod.r, "args", lambda x: ("ARGS", x))
    return tbl


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #
@pytest.fixture
def create_env(monkeypatch, rdb):
    state = {"status": "Stopped"}

    def get_document(cls, table, item_id, keys=None, invalidate=False):
        if table == "domains":
            return {
                "id": "t-1",
                "status": state["status"],
                "description": "d",
                "image": {"id": "i"},
            }
        return {"id": item_id}

    monkeypatch.setattr(mod.Caches, "get_document", classmethod(get_document))
    monkeypatch.setattr(
        mod.DeploymentUsers,
        "get_selected_users",
        classmethod(lambda cls, *a, **k: [{"id": "u-1"}]),
    )
    monkeypatch.setattr(
        mod.Quotas, "deployment_create", classmethod(lambda cls, *a, **k: None)
    )
    monkeypatch.setattr(
        mod.Helpers, "check_duplicate", classmethod(lambda cls, *a, **k: None)
    )
    monkeypatch.setattr(
        mod.TemplatesProcessed,
        "check_template_status",
        classmethod(lambda cls, *a, **k: None),
    )
    monkeypatch.setattr(
        mod.Alloweds, "is_allowed", classmethod(lambda cls, *a, **k: True)
    )
    monkeypatch.setattr(
        mod.DesktopViewers,
        "check_new_desktop_viewers",
        staticmethod(lambda *a, **k: None),
    )
    monkeypatch.setattr(
        mod.DesktopsProcessed,
        "strip_nested_virtualization",
        staticmethod(lambda *a, **k: None),
    )
    monkeypatch.setattr(
        mod.DesktopsProcessed,
        "merge_new_data_with_template",
        classmethod(
            lambda cls, tid, nd: ({"hardware": {"memory": 2}, "reservables": None}, {})
        ),
    )
    monkeypatch.setattr(
        mod.Helpers, "_parse_media_info", classmethod(lambda cls, cd: cd)
    )
    monkeypatch.setattr(
        mod.Quotas,
        "limit_user_hardware_allowed",
        classmethod(lambda cls, payload, cd: {"limited_hardware": []}),
    )
    monkeypatch.setattr(mod.Helpers, "memory_gib_to_kib", staticmethod(lambda m: 2048))
    monkeypatch.setattr(
        mod, "DeploymentModel", lambda **k: MagicMock(model_dump=lambda **kk: {})
    )
    monkeypatch.setattr(
        mod.DeploymentsProcessed,
        "create_deployment_desktops",
        classmethod(lambda cls, *a, **k: (_ for _ in ()).throw(_Dispatched())),
    )
    return state


def _create():
    return DP.create(
        payload={"user_id": "u-1", "role_id": "admin"},
        name="Deployment name",
        description="d",
        selected={
            "users": ["u-1"],
            "groups": False,
            "categories": False,
            "roles": False,
        },
        desktops=[{"template_id": "t-1", "name": "Desktop name"}],
    )


def test_create_with_not_ready_template_raises_before_dispatch(create_env):
    create_env["status"] = "CreatingTemplate"
    with pytest.raises(Error) as exc:
        _create()
    assert exc.value.error["error"] == "precondition_required"
    assert exc.value.error["description_code"] == "template_not_ready"


def test_create_with_ready_template_reaches_dispatch(create_env):
    # Control: a Stopped template passes the guard and reaches the background
    # dispatch (proven by the sentinel) exactly as before.
    create_env["status"] = "Stopped"
    with pytest.raises(_Dispatched):
        _create()


# --------------------------------------------------------------------------- #
# recreate (_prepare_recreate)
# --------------------------------------------------------------------------- #
def _dep_row():
    return {
        "id": "dep-1",
        "name": "dep",
        "tag_visible": False,
        "allowed": {},
        "create_dict": [
            {
                "name": "recipe",
                "template": "t-1",
                "tag_desktop_id": "td-1",
                "hardware": {"memory": 2048, "interfaces": [{"id": "default"}]},
            }
        ],
    }


@pytest.fixture
def recreate_env(monkeypatch, rdb):
    state = {"status": "Stopped"}
    dep = _dep_row()

    def get_document(cls, table, item_id, keys=None, invalidate=False):
        if table == "deployments":
            return dep
        if table == "domains":
            return {"id": "t-1", "status": state["status"]}
        return {"id": item_id}

    monkeypatch.setattr(mod.Caches, "get_document", classmethod(get_document))
    rdb.get.return_value.run.return_value = dep
    monkeypatch.setattr(
        mod.DeploymentsProcessed,
        "_parse_booking",
        classmethod(lambda cls, did: {"next_booking_end": None}),
    )
    monkeypatch.setattr(
        mod.DeploymentUsers,
        "get_selected_users",
        classmethod(lambda cls, *a, **k: [{"id": "u-1"}]),
    )
    return state


def test_prepare_recreate_with_not_ready_template_raises(recreate_env):
    recreate_env["status"] = "CreatingTemplate"
    with pytest.raises(Error) as exc:
        DP._prepare_recreate({"user_id": "u-1"}, "dep-1")
    assert exc.value.error["description_code"] == "template_not_ready"


def test_prepare_recreate_with_ready_template_builds_plan(recreate_env):
    # Control: ready template -> returns (deployment, plan) with one recipe.
    recreate_env["status"] = "Stopped"
    deployment, plan = DP._prepare_recreate({"user_id": "u-1"}, "dep-1")
    assert len(plan) == 1


# --------------------------------------------------------------------------- #
# edit_deployment_users
# --------------------------------------------------------------------------- #
@pytest.fixture
def edit_env(monkeypatch, rdb):
    state = {"status": "Stopped", "booking_checked": False, "created": None}
    dep = _dep_row()

    def get_document(cls, table, item_id, keys=None, invalidate=False):
        if table == "deployments":
            return dep
        if table == "domains":
            return {"id": "t-1", "status": state["status"]}
        return {"id": item_id}

    monkeypatch.setattr(umod.Caches, "get_document", classmethod(get_document))
    rdb.get.return_value.run.return_value = dep
    rdb.get.return_value.update.return_value.run.return_value = None
    rdb.get_all.return_value.pluck.return_value.__getitem__.return_value.run.return_value = (
        []
    )

    def _booking(cls, did):
        state["booking_checked"] = True

    monkeypatch.setattr(
        umod.DeploymentUsers, "check_no_scheduled_booking", classmethod(_booking)
    )
    monkeypatch.setattr(
        umod.DeploymentUsers,
        "get_selected_users",
        classmethod(
            lambda cls, payload, selected, *a, **k: [
                {"id": user_id} for user_id in selected.get("users") or []
            ]
        ),
    )
    monkeypatch.setattr(
        umod.Caches, "invalidate_cache", classmethod(lambda cls, *a, **k: None)
    )

    def _create_added(cls, payload, did, *, user_ids=(), tag_desktop_ids=()):
        state["created"] = user_ids

    monkeypatch.setattr(
        mod.DeploymentsProcessed, "create_added_desktops", classmethod(_create_added)
    )
    return state


def _allowed():
    return {
        "users": ["u-1", "u-2"],
        "groups": False,
        "categories": False,
        "roles": False,
    }


def test_edit_users_not_ready_template_raises_before_mutation(edit_env):
    edit_env["status"] = "CreatingTemplate"
    with pytest.raises(Error) as exc:
        DU.edit_deployment_users({"user_id": "u-1"}, "dep-1", _allowed())
    assert exc.value.error["description_code"] == "template_not_ready"
    # Fired before any side effect: no booking check, no allowed write, no desktops.
    assert edit_env["booking_checked"] is False
    assert edit_env["created"] is None


def test_edit_users_ready_template_proceeds(edit_env):
    # Control: ready template -> runs through to the added users' desktops.
    edit_env["status"] = "Stopped"
    added = DU.edit_deployment_users({"user_id": "u-1"}, "dep-1", _allowed())
    assert added == ["u-1", "u-2"]
    assert edit_env["created"] == ["u-1", "u-2"]


# --------------------------------------------------------------------------- #
# validate_deployment_edit (PUT /item/deployment/{id})
#
# ``update_deployment`` edits, adds and deletes desktops before the users and
# the final ``create_added_desktops``, which plans the desktops from every
# remaining recipe. A not-ready recipe template must therefore be rejected
# here, before the first write, not later in ``edit_deployment_users``.
# --------------------------------------------------------------------------- #
GPUS = ["NVIDIA-A16-2Q", "NVIDIA-A10-2Q"]


def _two_recipe_dep():
    return {
        "id": "dep-1",
        "allowed": {"users": ["u-1"], "groups": False},
        "create_dict": [
            {
                "name": "ok",
                "template": "t-ok",
                "tag_desktop_id": "td-ok",
                "reservables": {"vgpus": GPUS},
            },
            {
                "name": "bad",
                "template": "t-bad",
                "tag_desktop_id": "td-bad",
                "reservables": {"vgpus": None},
            },
        ],
    }


@pytest.fixture
def validate_env(monkeypatch):
    state = {"bad_status": "Stopped", "booking_checked": False}
    dep = _two_recipe_dep()

    def get_document(cls, table, item_id, keys=None, invalidate=False):
        if table == "deployments":
            return dep
        if table == "domains":
            status = state["bad_status"] if item_id == "t-bad" else "Stopped"
            return {"id": item_id, "status": status}
        return {"id": item_id}

    monkeypatch.setattr(mod.Caches, "get_document", classmethod(get_document))

    def _booking(cls, did):
        state["booking_checked"] = True

    monkeypatch.setattr(
        mod.DeploymentUsers, "check_no_scheduled_booking", classmethod(_booking)
    )

    def _merge(cls, payload, did, edits):
        recipes = {recipe["tag_desktop_id"]: recipe for recipe in dep["create_dict"]}
        for edit in edits:
            recipes[edit["tag_desktop_id"]] = {
                **recipes[edit["tag_desktop_id"]],
                **edit,
            }
        return dep["create_dict"], recipes

    monkeypatch.setattr(DP, "_merge_edited_deployment_desktops", classmethod(_merge))
    monkeypatch.setattr(
        DP,
        "_parse_new_deployment_desktops",
        classmethod(lambda cls, payload, desktops: desktops),
    )
    monkeypatch.setattr(
        DP, "_check_deployment_quota", classmethod(lambda cls, *a, **k: None)
    )
    return state


def _new_users():
    return {"users": ["u-1", "u-2"], "groups": False}


def test_validate_edit_new_users_not_ready_template_raises(validate_env):
    validate_env["bad_status"] = "CreatingTemplate"
    with pytest.raises(Error) as exc:
        DP.validate_deployment_edit(
            {"user_id": "u-1"},
            "dep-1",
            {"allowed": _new_users(), "desktops_to_delete": ["td-ok"]},
        )
    assert exc.value.error["description_code"] == "template_not_ready"
    assert validate_env["booking_checked"] is False


def test_validate_edit_new_desktop_with_not_ready_recipe_raises(validate_env):
    # The new desktop's template is ready, but creating its desktops also
    # plans the existing "bad" recipe.
    validate_env["bad_status"] = "Downloading"
    with pytest.raises(Error) as exc:
        DP.validate_deployment_edit(
            {"user_id": "u-1"},
            "dep-1",
            {"desktops_to_create": [{"template_id": "t-ok", "name": "new"}]},
        )
    assert exc.value.error["description_code"] == "template_not_ready"


def test_validate_edit_skips_the_recipe_being_deleted(validate_env):
    # Deleting the not-ready recipe is how the user gets out of it.
    validate_env["bad_status"] = "CreatingTemplate"
    DP.validate_deployment_edit(
        {"user_id": "u-1"},
        "dep-1",
        {"allowed": _new_users(), "desktops_to_delete": ["td-bad"]},
    )
    assert validate_env["booking_checked"] is True


def test_validate_edit_without_new_desktops_ignores_template_status(validate_env):
    # A name change creates no desktop, so it must not be blocked.
    validate_env["bad_status"] = "CreatingTemplate"
    DP.validate_deployment_edit({"user_id": "u-1"}, "dep-1", {"name": "Lab"})


def test_validate_edit_new_users_ready_templates_proceeds(validate_env):
    # Control: every template ready -> the rest of the checks run.
    DP.validate_deployment_edit({"user_id": "u-1"}, "dep-1", {"allowed": _new_users()})
    assert validate_env["booking_checked"] is True


# --------------------------------------------------------------------------- #
# A booking reserves the vGPUs of every allowed user's desktops. Only an edit
# that changes the users or those vGPUs has to wait for it to end; the Vue 3
# form sends every desktop type back, so the vGPUs are compared, not the keys.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "edit",
    [
        {
            "desktops_to_edit": [
                {"tag_desktop_id": "td-ok", "reservables": {"vgpus": ["NVIDIA-A16-4Q"]}}
            ]
        },
        {
            "desktops_to_edit": [
                {"tag_desktop_id": "td-bad", "reservables": {"vgpus": GPUS}}
            ]
        },
        {
            "desktops_to_create": [
                {"template_id": "t-ok", "name": "new", "reservables": {"vgpus": GPUS}}
            ]
        },
        {"desktops_to_delete": ["td-ok"]},
    ],
    ids=[
        "changed-vgpus",
        "vgpus-added-to-a-desktop-type",
        "new-desktop-type-with-vgpus",
        "deleted-desktop-type-with-vgpus",
    ],
)
def test_validate_edit_of_the_booked_vgpus_checks_the_booking(validate_env, edit):
    DP.validate_deployment_edit({"user_id": "u-1"}, "dep-1", edit)
    assert validate_env["booking_checked"] is True


@pytest.mark.parametrize(
    "edit",
    [
        {
            "name": "Lab",
            "description": "Updated",
            "visible": True,
            "desktops_to_edit": [
                {
                    "tag_desktop_id": "td-ok",
                    "name": "ok2",
                    "reservables": {"vgpus": GPUS[::-1]},
                },
                {"tag_desktop_id": "td-bad", "reservables": {"vgpus": None}},
            ],
        },
        {"desktops_to_create": [{"template_id": "t-ok", "name": "new"}]},
        {"desktops_to_delete": ["td-bad"]},
    ],
    ids=[
        "same-vgpus-in-another-order",
        "new-desktop-type-without-vgpus",
        "deleted-desktop-type-without-vgpus",
    ],
)
def test_validate_edit_keeping_the_booked_vgpus_skips_the_booking(validate_env, edit):
    DP.validate_deployment_edit({"user_id": "u-1"}, "dep-1", edit)
    assert validate_env["booking_checked"] is False
