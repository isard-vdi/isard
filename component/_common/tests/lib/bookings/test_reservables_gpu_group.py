# SPDX-License-Identifier: AGPL-3.0-or-later

from contextlib import nullcontext

import pytest

from ._fake_rdb import FakeDB, install

HYP = "hyp"
PAIR_ID = "NVIDIA-H200NVL-passthrough~nvl2"
QUAD_ID = "NVIDIA-H200NVL-passthrough~nvl4"


def _dev(bus):
    return f"{HYP}-pci_0000_{bus}_00_0"


def _cid(bus):
    return "auto-" + _dev(bus)


def _card(bus, group, **extra):
    return {
        "id": _cid(bus),
        "brand": "NVIDIA",
        "model": "H200NVL",
        "physical_device": _dev(bus),
        "nvlink_group": [_dev(b) for b in group],
        "profiles_enabled": [],
        **extra,
    }


def _catalog(units=1):
    return {
        "id": "NVIDIA-H200NVL",
        "brand": "NVIDIA",
        "model": "H200NVL",
        "profiles": [
            {
                "id": "NVIDIA-H200NVL-passthrough",
                "profile": "passthrough",
                "memory": 143771,
                "units": units,
            },
            {"id": "NVIDIA-H200NVL-1g.18gb", "profile": "1g.18gb", "memory": 18},
        ],
    }


PAIRS = [("03", "04"), ("63", "64"), ("85", "86"), ("e6", "e7")]


def _pair_cards():
    return {_cid(b): _card(b, p) for p in PAIRS for b in p}


@pytest.fixture
def gpus(monkeypatch):
    from isardvdi_common.lib.bookings import reservables as mod

    def _make(cards=None, catalog_units=1, reservables=None):
        db = FakeDB(
            gpus=cards if cards is not None else _pair_cards(),
            gpu_profiles={"NVIDIA-H200NVL": _catalog(catalog_units)},
            reservables_vgpus=reservables or {},
        )
        install(monkeypatch, mod, mod.ResourceItemsGpus, db)
        monkeypatch.setattr(mod, "resource_lock", lambda *k, **kw: nullcontext())
        monkeypatch.setattr(
            mod.ApiAdmin, "clear_admin_table_list_cache", lambda *a, **k: None
        )
        db.Cls = mod.ResourceItemsGpus
        return db

    return _make


def _enabled(db, bus):
    return db.rows("gpus")[_cid(bus)]["profiles_enabled"]


def _status(exc):
    return getattr(exc.value, "status_code", None)


def test_enabling_a_pair_enables_both_cards(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("04"), PAIR_ID, True, group_size=2)
    assert _enabled(db, "03") == [PAIR_ID]
    assert _enabled(db, "04") == [PAIR_ID]
    assert _enabled(db, "63") == []
    row = db.rows("reservables_vgpus")[PAIR_ID]
    assert (row["group_size"], row["group_kind"], row["units"]) == (2, "nvlink", 1)
    assert row["total_units"] == 1
    assert "×2 NVLink" in row["name"]


def test_total_units_count_complete_pairs(gpus):
    db = gpus()
    for bus in ("03", "63", "85", "e6"):
        db.Cls.enable_subitem(_cid(bus), PAIR_ID, True, group_size=2)
    assert db.rows("reservables_vgpus")[PAIR_ID]["total_units"] == 4


def test_half_a_pair_counts_zero(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    db.rows("gpus")[_cid("04")]["physical_device"] = None
    db.Cls.recompute_total_units(PAIR_ID)
    assert db.rows("reservables_vgpus")[PAIR_ID]["total_units"] == 0


def test_enabling_another_pair_without_group_size_keeps_the_group(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    db.Cls.enable_subitem(_cid("64"), PAIR_ID, True)
    assert _enabled(db, "63") == [PAIR_ID]
    assert db.rows("reservables_vgpus")[PAIR_ID]["total_units"] == 2


def test_disabling_from_the_follower_removes_it_from_both(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    db.Cls.enable_subitem(_cid("63"), PAIR_ID, True, group_size=2)
    db.Cls.enable_subitem(_cid("04"), PAIR_ID, False)
    assert _enabled(db, "03") == [] and _enabled(db, "04") == []
    assert db.rows("reservables_vgpus")[PAIR_ID]["total_units"] == 1
    db.Cls.enable_subitem(_cid("63"), PAIR_ID, False)
    assert PAIR_ID not in db.rows("reservables_vgpus")


def test_the_card_variant_of_a_paired_card_is_untouched(gpus):
    db = gpus()
    own = "NVIDIA-H200NVL-passthrough~hypn1be6"
    db.rows("gpus")[_cid("e6")]["profiles_enabled"] = [own]
    db.Cls.enable_subitem(_cid("e6"), PAIR_ID, True, group_size=2)
    assert _enabled(db, "e6") == [own, PAIR_ID]
    db.Cls.enable_subitem(_cid("e6"), PAIR_ID, False)
    assert _enabled(db, "e6") == [own]


@pytest.mark.parametrize(
    "subitem,size,setup,fragment",
    [
        ("NVIDIA-H200NVL-passthrough", 2, None, "variant"),
        (PAIR_ID, 3, None, "fewer than the group size"),
        ("NVIDIA-H200NVL-1g.18gb~nvl2", 2, None, "one unit"),
        (PAIR_ID, 2, "no_group", "no NVLink bridge group"),
        (PAIR_ID, 2, "missing_peer", "no gpus row"),
        (PAIR_ID, 2, "switch", "NVSwitch"),
    ],
)
def test_group_enable_is_refused(gpus, subitem, size, setup, fragment):
    cards = _pair_cards()
    if setup == "no_group":
        cards[_cid("03")]["nvlink_group"] = []
    elif setup == "missing_peer":
        del cards[_cid("04")]
    elif setup == "switch":
        cards[_cid("04")]["nvlink_switch"] = True
    db = gpus(cards)
    with pytest.raises(Exception) as exc:
        db.Cls.enable_subitem(_cid("03"), subitem, True, group_size=size)
    assert _status(exc) == 400
    assert fragment in str(exc.value.args)
    assert all(not c["profiles_enabled"] for c in db.rows("gpus").values())


def test_a_profile_worth_more_than_one_unit_is_refused(gpus):
    db = gpus(catalog_units=2)
    with pytest.raises(Exception) as exc:
        db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    assert _status(exc) == 400


def test_a_different_group_size_than_the_stored_one_is_refused(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    with pytest.raises(Exception) as exc:
        db.Cls.enable_subitem(_cid("63"), PAIR_ID, True, group_size=4)
    assert _status(exc) == 400


def test_a_per_card_reservable_cannot_become_a_group(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), "NVIDIA-H200NVL-passthrough~lab", True)
    with pytest.raises(Exception) as exc:
        db.Cls.enable_subitem(
            _cid("63"), "NVIDIA-H200NVL-passthrough~lab", True, group_size=2
        )
    assert _status(exc) == 400


QUAD = ("a0", "a1", "a2", "a3")


def _quad_cards():
    return {_cid(b): _card(b, QUAD) for b in QUAD}


def test_a_four_way_group_of_four(gpus):
    db = gpus(_quad_cards())
    db.Cls.enable_subitem(_cid("a2"), QUAD_ID, True, group_size=4)
    assert all(_enabled(db, b) == [QUAD_ID] for b in QUAD)
    assert db.rows("reservables_vgpus")[QUAD_ID]["total_units"] == 1


def test_pairs_on_a_four_way_group(gpus):
    db = gpus(_quad_cards())
    db.Cls.enable_subitem(_cid("a0"), PAIR_ID, True, group_size=2)
    assert all(_enabled(db, b) == [PAIR_ID] for b in QUAD)
    assert db.rows("reservables_vgpus")[PAIR_ID]["total_units"] == 2


def test_list_subitems_enabled_labels_the_group(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    entries = db.Cls.list_subitems_enabled(_cid("04"))
    assert [(e["id"], e.get("group_size")) for e in entries] == [(PAIR_ID, 2)]


def test_the_last_pair_is_the_last_of_a_group_reservable(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    db.Cls.enable_subitem(_cid("63"), PAIR_ID, True, group_size=2)
    assert db.Cls.check_last_subitem(PAIR_ID) is False
    db.Cls.enable_subitem(_cid("64"), PAIR_ID, False)
    assert db.Cls.check_last_subitem(PAIR_ID) is True


def test_delegating_the_whole_pair_keeps_it(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    plan = db.Cls.delegation_plan(_cid("04"), "catX", whole_group=True)
    assert plan["cards"] == [_cid("03"), _cid("04")]
    assert plan["splits"] is False and plan["group_reservables"] == []


def test_delegating_one_card_of_a_pair_splits_it_and_drops_the_pair(gpus):
    db = gpus()
    db.Cls.enable_subitem(_cid("03"), PAIR_ID, True, group_size=2)
    own = "NVIDIA-H200NVL-passthrough~hypn0b03"
    db.rows("gpus")[_cid("03")]["profiles_enabled"].append(own)
    db.rows("reservables_vgpus")[own] = {"id": own, "units": 1}
    plan = db.Cls.delegation_plan(_cid("03"), "catX")
    assert plan["cards"] == [_cid("03")]
    assert plan["peers"] == [_cid("04")]
    assert plan["splits"] is True
    assert plan["group_reservables"] == [PAIR_ID]


def test_a_card_delegated_elsewhere_must_be_cleared_first(gpus):
    db = gpus()
    db.rows("gpus")[_cid("04")]["category"] = "catY"
    with pytest.raises(Exception) as exc:
        db.Cls.delegation_plan(_cid("03"), "catX", whole_group=True)
    assert _status(exc) == 428


def test_a_split_group_cannot_be_paired_again(gpus):
    db = gpus()
    db.rows("gpus")[_cid("03")]["category"] = "catX"
    with pytest.raises(Exception) as exc:
        db.Cls.enable_subitem(_cid("04"), PAIR_ID, True, group_size=2)
    assert _status(exc) == 400
    assert "delegate them all to the same category" in str(exc.value.args)
    db.rows("gpus")[_cid("04")]["category"] = "catX"
    db.Cls.enable_subitem(_cid("04"), PAIR_ID, True, group_size=2)
    assert _enabled(db, "03") == [PAIR_ID]
