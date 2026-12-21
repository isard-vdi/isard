# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import MagicMock

import pytest

HYP = "isard-hypervisor"


def _gpu(bdf, peers=None, seen=True, switch=False):
    g = {"pci_bus_id": f"00000000:{bdf.upper()}:00.0"}
    if seen:
        g["gpu_uuid"] = "GPU-" + bdf
    if peers:
        g["nvlink_peers"] = [f"0000:{p}:00.0" for p in peers]
    if switch:
        g["nvlink_switch"] = True
    return g


def _dev(bdf):
    return f"{HYP}-pci_0000_{bdf}_00_0"


@pytest.fixture
def sync(monkeypatch):
    from isardvdi_common.lib.hypervisors import hypervisors as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    Cls = mod.HypervisorsProcessed
    monkeypatch.setattr(Cls, "_rdb_context", classmethod(lambda cls: _Ctx()))
    monkeypatch.setattr(
        type(Cls), "_rdb_connection", property(lambda self: MagicMock()), raising=False
    )
    table = MagicMock(name="gpus")
    monkeypatch.setattr(mod.r, "table", MagicMock(return_value=table))
    writes = {}

    def _get(row_id):
        m = MagicMock()
        m.update.side_effect = lambda upd: writes.setdefault(row_id, upd) and m
        return m

    table.get.side_effect = _get

    def _run(rows, payload):
        table.filter.return_value.pluck.return_value.run.return_value = rows
        Cls.sync_nvlink_groups(HYP, payload)
        return writes

    return _run


def _row(bdf, group=None, switch=None):
    row = {"id": "auto-" + _dev(bdf), "physical_device": _dev(bdf)}
    if group is not None:
        row["nvlink_group"] = [_dev(b) for b in group]
    if switch is not None:
        row["nvlink_switch"] = switch
    return row


def test_first_registration_stores_both_pairs(sync):
    writes = sync(
        [_row("03"), _row("04"), _row("e6"), _row("e7")],
        [
            _gpu("03", ["04"]),
            _gpu("04", ["03"]),
            _gpu("e6", ["e7"]),
            _gpu("e7", ["e6"]),
        ],
    )
    assert writes["auto-" + _dev("04")] == {"nvlink_group": [_dev("03"), _dev("04")]}
    assert writes["auto-" + _dev("e6")] == {"nvlink_group": [_dev("e6"), _dev("e7")]}


def test_unchanged_group_is_not_rewritten(sync):
    writes = sync(
        [_row("03", ["03", "04"]), _row("04", ["03", "04"])],
        [_gpu("03", ["04"]), _gpu("04", ["03"])],
    )
    assert writes == {}


def test_a_pair_inside_a_guest_keeps_its_group(sync):
    writes = sync(
        [_row("e6", ["e6", "e7"]), _row("e7", ["e6", "e7"])],
        [_gpu("e6", seen=False), _gpu("e7", seen=False)],
    )
    assert writes == {}


def test_a_moved_bridge_replaces_the_group(sync):
    writes = sync(
        [_row("03", ["03", "04"]), _row("04", ["03", "04"]), _row("e6")],
        [_gpu("03", ["e6"]), _gpu("04"), _gpu("e6", ["03"])],
    )
    assert writes["auto-" + _dev("03")] == {"nvlink_group": [_dev("03"), _dev("e6")]}
    assert writes["auto-" + _dev("04")] == {"nvlink_group": []}


def test_switch_attached_card_is_flagged_and_cleared(sync):
    writes = sync([_row("c4")], [_gpu("c4", switch=True)])
    assert writes["auto-" + _dev("c4")] == {"nvlink_switch": True}


def test_switch_flag_is_cleared_only_when_the_card_is_seen(sync):
    writes = sync(
        [_row("c4", switch=True), _row("c5", switch=True)],
        [_gpu("c4"), _gpu("c5", seen=False)],
    )
    assert writes == {"auto-" + _dev("c4"): {"nvlink_switch": False}}


def test_empty_payload_reads_nothing(sync):
    assert sync([], []) == {}
