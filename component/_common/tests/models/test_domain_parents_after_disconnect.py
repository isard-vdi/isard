# SPDX-License-Identifier: AGPL-3.0-or-later

"""Which ancestors a domain loses once a disk in its lineage has been flattened."""

from isardvdi_common.models.domain import stale_ancestors


def _domain(domain_id, parents, *disks):
    return {
        "id": domain_id,
        "parents": parents,
        "create_dict": {"hardware": {"disks": [{"storage_id": d} for d in disks]}},
    }


T0 = _domain("t0", [], "s-t0")


def test_a_flattened_desktop_loses_the_template_it_came_from():
    desktop = _domain("d", ["t0"], "s-d")
    assert stale_ancestors([desktop], {"t0"}, [T0], {"s-d": None}) == [("d", ["t0"])]


def test_descendants_lose_the_old_ancestor_and_keep_the_flattened_template():
    template = _domain("t1", ["t0"], "s-t1")
    desktop = _domain("d", ["t0", "t1"], "s-d")
    assert stale_ancestors(
        [desktop, template],
        {"t0"},
        [T0],
        {"s-d": "s-t1", "s-t1": None},
    ) == [("d", ["t0"]), ("t1", ["t0"])]


def test_a_second_disk_still_on_the_template_keeps_it():
    two_disks = _domain("t0", [], "s-a", "s-b")
    desktop = _domain("d", ["t0"], "s-d-a", "s-d-b")
    assert (
        stale_ancestors(
            [desktop],
            {"t0"},
            [two_disks],
            {"s-d-a": None, "s-d-b": "s-b", "s-a": None, "s-b": None},
        )
        == []
    )


def test_domains_sharing_the_flattened_disk_all_lose_the_ancestor():
    template = _domain("t1", ["t0"], "s-t1")
    duplicate = _domain("t1-copy", ["t0"], "s-t1")
    assert stale_ancestors([template, duplicate], {"t0"}, [T0], {"s-t1": None}) == [
        ("t1", ["t0"]),
        ("t1-copy", ["t0"]),
    ]


def test_a_duplicate_ancestor_on_a_disk_still_in_the_chain_is_kept():
    grandparent = _domain("t0", [], "s-t0")
    duplicate = _domain("t0-copy", [], "s-t0")
    desktop = _domain("d", ["t0-copy"], "s-d")
    assert (
        stale_ancestors(
            [desktop],
            {"t0-copy"},
            [grandparent, duplicate],
            {"s-d": "s-t0", "s-t0": None},
        )
        == []
    )


def test_only_the_flattened_disks_ancestors_are_candidates():
    desktop = _domain("d", ["other", "t0"], "s-d")
    assert stale_ancestors([desktop], {"t0"}, [T0], {"s-d": None}) == [("d", ["t0"])]


def test_an_ancestor_without_a_row_is_dropped():
    desktop = _domain("d", ["gone"], "s-d")
    assert stale_ancestors([desktop], {"gone"}, [], {"s-d": None}) == [("d", ["gone"])]


def test_a_chain_with_a_missing_row_keeps_every_ancestor():
    desktop = _domain("d", ["t0"], "s-d")
    assert stale_ancestors([desktop], {"t0"}, [T0], {"s-d": "s-missing"}) == []


def test_a_disk_without_a_storage_id_keeps_every_ancestor():
    desktop = _domain("d", ["t0"], "s-d", None)
    assert stale_ancestors([desktop], {"t0"}, [T0], {"s-d": None}) == []


def test_a_domain_without_disks_keeps_every_ancestor():
    assert stale_ancestors([_domain("d", ["t0"])], {"t0"}, [T0], {}) == []


def test_a_cycle_in_the_parent_pointers_terminates():
    desktop = _domain("d", ["t0"], "s-d")
    assert stale_ancestors([desktop], {"t0"}, [T0], {"s-d": "s-x", "s-x": "s-d"}) == [
        ("d", ["t0"])
    ]


def test_legacy_parents_shapes_are_ignored():
    for parents in (None, "t0", [None]):
        domain = _domain("d", parents, "s-d")
        assert stale_ancestors([domain], {"t0"}, [T0], {"s-d": None}) == []
