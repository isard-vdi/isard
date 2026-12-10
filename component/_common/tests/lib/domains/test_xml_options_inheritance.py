# SPDX-License-Identifier: AGPL-3.0-or-later

"""Per-domain xml_options are copied to every desktop and template derived from a domain."""

import copy
from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.domains.desktops import desktops as desktops_mod
from isardvdi_common.lib.domains.templates import templates as templates_mod

DP = desktops_mod.DesktopsProcessed
TP = templates_mod.TemplatesProcessed

OPTIONS = {"disk_discard": "ignore", "cpu_mode": "host-model"}
OTHER_OPTIONS = {"disk_cache": "none", "cpu_migratable": "on"}


_ALLOWED = {
    "quota": False,
    "interfaces": [{"id": "default"}],
    "videos": [{"id": "default"}],
    "graphics": [{"id": "default"}],
    "boot_order": [{"id": "disk"}],
}


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _hardware(xml_options=None):
    hardware = {
        "boot_order": ["disk"],
        "disk_bus": "default",
        "disks": [{"extension": "qcow2", "storage_id": "st-tmpl"}],
        "floppies": [],
        "graphics": ["default"],
        "interfaces": [{"id": "default", "mac": "52:54:00:aa:bb:cc"}],
        "isos": [],
        "memory": 4 * 1048576,
        "qos_disk_id": False,
        "vcpus": 4,
        "videos": ["default"],
        "virtualization_nested": True,
    }
    if xml_options is not None:
        hardware["xml_options"] = dict(xml_options)
    return hardware


def _template(xml_options=OPTIONS, template_id="tmpl-1"):
    return {
        "id": template_id,
        "kind": "template",
        "name": "Template",
        "status": "Stopped",
        "description": "template",
        "icon": "linux",
        "image": {"type": "stock", "id": "img-1", "url": "/img.jpg"},
        "os": "linux",
        "hypervisors_pools": ["default"],
        "forced_hyp": False,
        "favourite_hyp": False,
        "parents": [],
        "guest_properties": {
            "credentials": {"username": "", "password": ""},
            "fullscreen": False,
            "viewers": {"browser_vnc": {"options": None}},
        },
        "create_dict": {
            "hardware": _hardware(xml_options),
            "origin": "media-1",
            "personal_vlans": False,
            "reservables": {"vgpus": None},
        },
    }


@pytest.fixture
def db(monkeypatch):
    """Stub rethink, the caches and the MAC generator for both modules."""
    docs = {"domains": {}, "users": {}}
    users = {
        "u-1": {"id": "u-1", "username": "user", "category": "c1", "group": "g1"},
    }
    docs["users"] = users

    def get_document(cls, table, item_id, keys=None, invalidate=False):
        doc = docs[table].get(item_id)
        return copy.deepcopy(doc) if doc is not None else None

    monkeypatch.setattr(desktops_mod.Caches, "get_document", classmethod(get_document))
    macs = iter(range(1, 10000))
    monkeypatch.setattr(
        desktops_mod.Helpers,
        "gen_new_mac",
        classmethod(lambda cls: "52:54:00:00:00:%02x" % (next(macs) % 256)),
    )
    monkeypatch.setattr(
        desktops_mod.Helpers,
        "gen_payload_from_user",
        classmethod(lambda cls, user_id, invalidate_cache=False: {"user_id": user_id}),
    )
    monkeypatch.setattr(
        desktops_mod.Quotas,
        "user_hardware_allowed",
        classmethod(lambda cls, payload, kind=None, domain_id=None: _ALLOWED),
    )
    tables = {}

    def table(name):
        return tables.setdefault(name, MagicMock(name=f"table-{name}"))

    for cls, mod in ((DP, desktops_mod), (TP, templates_mod)):
        monkeypatch.setattr(cls, "_rdb_context", classmethod(lambda c: _Ctx()))
        monkeypatch.setattr(
            type(cls), "_rdb_connection", property(lambda self: MagicMock())
        )
        monkeypatch.setattr(mod.r, "table", MagicMock(side_effect=table))
    return {"docs": docs, "table": table, "mp": monkeypatch}


@pytest.fixture
def quota(monkeypatch):
    """A user quota of 1 vCPU and 1 GiB, with the template's other hardware allowed."""
    allowed = {**_ALLOWED, "quota": {"vcpus": 1, "memory": 1}}
    monkeypatch.setattr(
        desktops_mod.Quotas,
        "user_hardware_allowed",
        classmethod(lambda cls, payload, kind=None, domain_id=None: allowed),
    )


def _inserted(db):
    (doc,), _ = db["table"]("domains").insert.call_args
    return doc


def _new_desktop(db, template_id="tmpl-1", new_data=None, **kwargs):
    DP.new_from_template(
        "inheritance-test",
        "desc",
        template_id,
        "u-1",
        new_data=new_data,
        allocate_storage=False,
        **kwargs,
    )
    return _inserted(db)


def _arm_new_template(db, desktop):
    mp = db["mp"]
    db["table"]("users").get.return_value.pluck.return_value.run.return_value = {
        "id": "u-1",
        "category": "c1",
        "group": "g1",
        "username": "user",
    }
    db["table"]("domains").get.return_value.run.return_value = desktop
    domain = MagicMock(name="Domain")
    domain.return_value.storage_ready = True
    domain.exists.return_value = False
    mp.setattr(templates_mod, "Domain", domain)
    storage = MagicMock(name="Storage")
    storage.exists.return_value = True
    storage.return_value.status = "ready"
    storage.return_value.parent = "st-parent"
    storage.new_dict.return_value.id = "st-new-tmpl"
    storage.new_dict.return_value.path = "/isard/templates/new.qcow2"
    mp.setattr(templates_mod, "Storage", storage)
    cards = MagicMock(name="Cards")
    cards.get_domain_stock_card.return_value = {"type": "stock", "id": "c", "url": "/c"}
    mp.setattr(templates_mod, "Cards", cards)
    import isardvdi_common.lib.task_index as task_index

    mp.setattr(task_index, "current_task_id", lambda *a, **k: None)


def _desktop_row(inserted, desktop_id="desk-1"):
    row = copy.deepcopy(inserted)
    row.update({"id": desktop_id, "status": "Stopped", "server": False})
    row["create_dict"]["hardware"]["disks"] = [
        {"extension": "qcow2", "storage_id": "st-desk", "file": "/isard/d.qcow2"}
    ]
    return row


def _xml_options(doc):
    return doc["create_dict"]["hardware"].get("xml_options")


class TestDesktopFromTemplate:
    def test_without_hardware_changes(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template()
        assert _xml_options(_new_desktop(db)) == OPTIONS

    def test_with_hardware_changes_from_the_user(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template()
        new_data = {
            "hardware": {"memory": 2, "vcpus": 2, "interfaces": ["default"]},
            "guest_properties": {},
            "reservables": {},
        }
        doc = _new_desktop(db, new_data=new_data)
        assert doc["create_dict"]["hardware"]["vcpus"] == 2
        assert _xml_options(doc) == OPTIONS

    def test_the_quota_limit_keeps_them(self, db, quota):
        db["docs"]["domains"]["tmpl-1"] = _template()
        doc = _new_desktop(db, new_data={"hardware": {"vcpus": 3, "memory": 3}})
        assert doc["create_dict"]["hardware"]["vcpus"] == 1
        assert _xml_options(doc) == OPTIONS

    def test_a_template_without_options_gives_a_desktop_without_them(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template(xml_options=None)
        assert _xml_options(_new_desktop(db)) is None

    def test_a_deployment_entry_from_before_the_options_keeps_the_template_ones(
        self, db
    ):
        db["docs"]["domains"]["tmpl-1"] = _template()
        stored = _hardware()
        stored["memory"] = 4
        stored["interfaces"] = ["default"]
        doc = _new_desktop(
            db,
            new_data={"hardware": stored},
            deployment_tag_dict={
                "tag": "dep-1",
                "tag_name": "dep",
                "tag_visible": True,
            },
        )
        assert _xml_options(doc) == OPTIONS

    def test_a_deployment_entry_carries_the_template_options(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template()
        create_dict, _ = DP.merge_new_data_with_template(
            "tmpl-1", {"hardware": {"vcpus": 2}}
        )
        assert create_dict["hardware"]["xml_options"] == OPTIONS
        doc = _new_desktop(
            db,
            new_data={"hardware": create_dict["hardware"]},
            deployment_tag_dict={
                "tag": "dep-1",
                "tag_name": "dep",
                "tag_visible": True,
            },
        )
        assert _xml_options(doc) == OPTIONS


class TestBulkCreate:
    def test_every_desktop_carries_the_template_options(self, db, monkeypatch):
        db["docs"]["domains"]["tmpl-1"] = _template()
        db["docs"]["users"]["u-2"] = {
            "id": "u-2",
            "username": "other",
            "category": "c1",
            "group": "g1",
        }
        monkeypatch.setattr(
            desktops_mod.Quotas,
            "limit_user_hardware_allowed",
            classmethod(lambda cls, payload, cd: cd),
        )
        monkeypatch.setattr(
            desktops_mod.Quotas, "desktop_create", classmethod(lambda cls, uid: None)
        )
        monkeypatch.setattr(desktops_mod, "Cards", MagicMock(name="Cards"))
        storage = MagicMock(name="Storage")
        storage.exists.return_value = True
        storage.return_value.status = "ready"
        storage.new_dict.return_value.id = "st-new"
        storage.new_dict.return_value.path = "/isard/groups/new.qcow2"
        monkeypatch.setattr(desktops_mod, "Storage", storage)
        monkeypatch.setattr(
            desktops_mod.Helpers,
            "check_user_duplicated_domain_name",
            classmethod(lambda cls, name, uid: None),
        )
        DP.bulk_create_desktops(
            {"role_id": "admin", "user_id": "admin"},
            {
                "allowed": {
                    "roles": False,
                    "categories": False,
                    "groups": False,
                    "users": ["u-1", "u-2"],
                },
                "template_id": "tmpl-1",
                "name": "inheritance-test",
                "description": "",
            },
        )
        inserts = db["table"]("domains").insert.call_args_list
        assert len(inserts) == 2
        assert all(_xml_options(call.args[0]) == OPTIONS for call in inserts)


class TestTemplateFromDesktop:
    def test_the_template_carries_the_desktop_options(self, db):
        desktop = _desktop_row({"create_dict": _template()["create_dict"]})
        desktop.update(
            {
                "xml": "",
                "icon": "",
                "os": "linux",
                "parents": [],
                "guest_properties": _template()["guest_properties"],
            }
        )
        _arm_new_template(db, desktop)
        TP.new_template("u-1", "tpl-2", "Derived template", "desk-1")
        assert _xml_options(_inserted(db)) == OPTIONS


class TestDuplicateTemplate:
    def test_the_copy_carries_the_options(self, db, monkeypatch):
        source = _template()
        source.pop("id")
        db["table"](
            "domains"
        ).get.return_value.without.return_value.run.return_value = source
        monkeypatch.setattr(
            templates_mod.Helpers,
            "get_user_data",
            classmethod(
                lambda cls, user_id: {
                    "user": "u-1",
                    "username": "user",
                    "category": "c1",
                    "group": "g1",
                }
            ),
        )
        monkeypatch.setattr(TP, "_check_duplicable", classmethod(lambda *a: None))
        TP.duplicate_template({"user_id": "u-1"}, "tmpl-1", "Copy")
        assert _xml_options(_inserted(db)) == OPTIONS


class TestTwoLevels:
    def test_template_desktop_template_desktop(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template()
        first = _new_desktop(db)
        desktop = _desktop_row(first)
        _arm_new_template(db, desktop)
        TP.new_template("u-1", "tmpl-2", "Derived template", "desk-1")
        derived = copy.deepcopy(_inserted(db))
        derived.update({"status": "Stopped", "image": _template()["image"]})
        db["docs"]["domains"]["tmpl-2"] = derived
        second = _new_desktop(db, template_id="tmpl-2")
        assert _xml_options(second) == OPTIONS
        assert second["parents"] == ["tmpl-1", "tmpl-2"]

    def test_options_set_on_the_middle_desktop_reach_the_end(self, db):
        db["docs"]["domains"]["tmpl-1"] = _template(xml_options=None)
        desktop = _desktop_row(_new_desktop(db))
        desktop["create_dict"]["hardware"]["xml_options"] = dict(OTHER_OPTIONS)
        _arm_new_template(db, desktop)
        TP.new_template("u-1", "tmpl-2", "Derived template", "desk-1")
        derived = copy.deepcopy(_inserted(db))
        derived.update({"status": "Stopped", "image": _template()["image"]})
        db["docs"]["domains"]["tmpl-2"] = derived
        assert _xml_options(_new_desktop(db, template_id="tmpl-2")) == OTHER_OPTIONS


class TestEditAsUser:
    def test_a_hardware_edit_does_not_touch_the_options(self, db, monkeypatch):
        db["docs"]["domains"]["desk-1"] = _desktop_row(
            {"create_dict": _template()["create_dict"], "guest_properties": {}}
        )
        DP.update_desktop(
            "desk-1",
            {"hardware": {"memory": 2, "vcpus": 2, "interfaces": ["default"]}},
            admin_or_manager=False,
        )
        update = db["table"]("domains").get.return_value.update
        (payload,), _ = update.call_args
        hardware = payload["create_dict"]["hardware"]
        assert hardware["vcpus"] == 2
        assert "xml_options" not in hardware
