# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from isardvdi_common.lib.gpu_nvlink import (
    card_group_ids,
    complete_groups,
    delegation_splits_group,
    group_is_split,
    nvlink_groups_from_peers,
    nvlink_peer_cards,
    pci_bdf_to_vgpu_id,
    resolve_nvlink_group,
)


def test_pci_bdf_to_vgpu_id_normalizes_the_domain():
    assert pci_bdf_to_vgpu_id("hyp", "00000000:E6:00.0") == "hyp-pci_0000_e6_00_0"
    assert pci_bdf_to_vgpu_id("hyp", "0000:03:00.0") == "hyp-pci_0000_03_00_0"


def test_groups_from_pairs_seen_from_both_sides():
    groups = nvlink_groups_from_peers({"a": ["b"], "b": ["a"], "c": ["d"], "d": ["c"]})
    assert groups == {
        "a": ["a", "b"],
        "b": ["a", "b"],
        "c": ["c", "d"],
        "d": ["c", "d"],
    }


def test_a_link_seen_from_one_side_is_enough():
    assert nvlink_groups_from_peers({"a": ["b"]}) == {"a": ["a", "b"], "b": ["a", "b"]}


def test_four_way_bridge_is_one_group():
    cards = ["a", "b", "c", "d"]
    groups = nvlink_groups_from_peers({c: [o for o in cards if o != c] for c in cards})
    assert set(map(tuple, groups.values())) == {("a", "b", "c", "d")}


def test_cards_without_peers_are_left_out():
    assert nvlink_groups_from_peers({"a": [], "b": ["b"]}) == {}


def test_partial_reading_only_adds():
    # e7 is in a guest: e6 reports nothing and e7 is not seen.
    assert resolve_nvlink_group(["e6", "e7"], [], seen_cards={"e6"}) == ["e6", "e7"]


def test_complete_reading_replaces_a_moved_bridge():
    assert resolve_nvlink_group(["e6", "e7"], ["03", "e6"], {"e6", "e7", "03"}) == [
        "03",
        "e6",
    ]


def test_complete_reading_without_peers_clears_the_group():
    assert resolve_nvlink_group(["e6", "e7"], [], {"e6", "e7"}) == []


def test_first_reading_is_stored():
    assert resolve_nvlink_group(None, ["03", "04"], {"03", "04"}) == ["03", "04"]


def _card(cid, group):
    return {"id": "auto-" + cid, "physical_device": cid, "nvlink_group": group}


PAIRS = [
    _card("03", ["03", "04"]),
    _card("04", ["03", "04"]),
    _card("63", ["63", "64"]),
    _card("64", ["63", "64"]),
]


def test_card_group_ids_of_a_bridged_and_an_unbridged_card():
    assert card_group_ids(PAIRS[1], PAIRS) == ["auto-03", "auto-04"]
    lonely = _card("85", [])
    assert card_group_ids(lonely, PAIRS + [lonely]) == ["auto-85"]


@pytest.mark.parametrize(
    "cards,size,expected",
    [
        (PAIRS[:2], 2, [["auto-03", "auto-04"]]),
        (PAIRS[:1], 2, []),
        (PAIRS[:1] + PAIRS[2:3], 2, []),
        (PAIRS, 2, [["auto-03", "auto-04"], ["auto-63", "auto-64"]]),
        ([_card("85", [])], 2, []),
    ],
)
def test_complete_groups_of_pairs(cards, size, expected):
    assert complete_groups(cards, size) == expected


QUAD = [_card(c, ["a", "b", "c", "d"]) for c in "abcd"]


def test_a_four_way_group_gives_one_group_of_four():
    assert complete_groups(QUAD, 4) == [["auto-a", "auto-b", "auto-c", "auto-d"]]


def test_a_four_way_group_gives_two_pairs():
    assert complete_groups(QUAD, 2) == [["auto-a", "auto-b"], ["auto-c", "auto-d"]]


def test_three_of_four_give_one_pair_and_no_quad():
    assert complete_groups(QUAD[:3], 2) == [["auto-a", "auto-b"]]
    assert complete_groups(QUAD[:3], 4) == []


def test_nvlink_peer_cards_names_the_other_cards_of_the_group():
    cards = [{**c, "name": "GPU " + c["physical_device"]} for c in PAIRS]
    assert nvlink_peer_cards(cards[0], cards) == [{"id": "auto-04", "name": "GPU 04"}]
    assert nvlink_peer_cards({"id": "x", "physical_device": "x"}, cards) == []


def _deleg(cid, cat):
    return {"id": cid, "category": cat}


def test_delegating_one_card_of_a_shared_pair_splits_it():
    members = [_deleg("a", None), _deleg("b", None)]
    assert delegation_splits_group(members, ["a"], "X") is True
    assert delegation_splits_group(members, ["a", "b"], "X") is False


def test_clearing_one_card_of_a_delegated_pair_splits_it():
    members = [_deleg("a", "X"), _deleg("b", "X")]
    assert delegation_splits_group(members, ["a"], None) is True
    assert delegation_splits_group(members, ["a", "b"], None) is False


def test_an_already_split_group_is_not_split_again():
    members = [_deleg("a", "X"), _deleg("b", None)]
    assert delegation_splits_group(members, ["b"], "Y") is False
    assert group_is_split(members) is True
    assert group_is_split([_deleg("a", "X"), _deleg("b", "X")]) is False
