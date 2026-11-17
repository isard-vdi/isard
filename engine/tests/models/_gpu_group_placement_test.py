"""The pure NVLink group pick a group reservable starts on."""

import pytest

from engine.models._gpu_group_placement import choose_group

PAIRS = {
    "c03": ("c03", "c04"),
    "c04": ("c03", "c04"),
    "c63": ("c63", "c64"),
    "c64": ("c63", "c64"),
    "c85": ("c85", "c86"),
    "c86": ("c85", "c86"),
}


def test_a_whole_free_pair_is_chosen():
    assert choose_group(["c03", "c04", "c63"], PAIRS, 2) == ["c03", "c04"]


def test_never_mixes_cards_of_two_groups():
    assert choose_group(["c03", "c63", "c85"], PAIRS, 2) is None
    assert choose_group(["c04", "c63", "c64"], PAIRS, 2) == ["c63", "c64"]


def test_the_pair_planned_for_this_reservable_wins():
    free = ["c03", "c04", "c63", "c64"]
    assert choose_group(free, PAIRS, 2, preferred=[{"c63", "c64"}]) == ["c63", "c64"]


def test_a_pair_planned_for_another_reservable_is_never_taken():
    free = ["c03", "c04", "c63", "c64"]
    assert choose_group(free, PAIRS, 2, forbidden={"c03", "c04"}) == ["c63", "c64"]
    assert choose_group(["c03", "c04"], PAIRS, 2, forbidden={"c04"}) is None


def test_nothing_free_gives_nothing():
    assert choose_group([], PAIRS, 2) is None
    assert choose_group(["c03"], PAIRS, 2) is None
    assert choose_group(["c99", "c98"], PAIRS, 2) is None


QUAD = {c: ("a0", "a1", "a2", "a3") for c in ("a0", "a1", "a2", "a3")}


def test_four_of_a_four_way_group():
    assert choose_group(["a0", "a1", "a2", "a3"], QUAD, 4) == ["a0", "a1", "a2", "a3"]
    assert choose_group(["a0", "a1", "a3"], QUAD, 4) is None


def test_two_of_four_follow_the_explicit_plan():
    free = ["a0", "a1", "a2", "a3"]
    assert choose_group(free, QUAD, 2, preferred=[{"a1", "a3"}]) == ["a1", "a3"]
    assert choose_group(free, QUAD, 2) == ["a0", "a1"]


@pytest.mark.parametrize(
    "mode,cursor,expected",
    [
        ("pack", None, ["c03", "c04"]),
        ("round_robin", "c03", ["c63", "c64"]),
        ("round_robin", "c63", ["c03", "c04"]),
    ],
)
def test_the_placement_mode_orders_the_groups(mode, cursor, expected):
    assert (
        choose_group(["c03", "c04", "c63", "c64"], PAIRS, 2, mode=mode, cursor=cursor)
        == expected
    )
