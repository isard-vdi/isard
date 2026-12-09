# SPDX-License-Identifier: AGPL-3.0-or-later

"""A prepared copy becomes the base's pending change; a swap releases every row it parked."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from isardvdi_change_handler.task_results import registry, storage
from isardvdi_common.lib.storage.actions import BASE_CHANGE_STALE
from isardvdi_common.lib.storage.zeros import DIG_HOLES_UNSUPPORTED


def _task(name, status="finished", result=None, exc=None):
    return SimpleNamespace(
        user_id="admin",
        depending_status=status,
        dependencies=[SimpleNamespace(task=name, result=result, exc_info=exc, id="j1")],
    )


PREPARED = {
    "change": "dig_holes",
    "copy_path": "/isard/templates/.b.qcow2.pending",
    "original": {"inode": 1},
    "copy": {"inode": 2},
    "method": "sparse",
    "allocated": 10,
    "copy_allocated": 4,
    "check": "no errors",
    "compare": "Images are identical.",
}


def test_a_verified_copy_is_recorded_as_the_pending_change():
    with patch.object(storage, "Storage") as S:
        S.exists.return_value = True
        storage.handle_base_change_prepared(
            _task("prepare_base_change", result=PREPARED), "b", "dig_holes"
        )
    args = S.flag_pending.call_args
    assert args.args[:3] == ("b", "swap_base", "prepare_base_change")
    assert args.args[3] == PREPARED
    assert args.kwargs["since"]


def test_a_filesystem_that_cannot_punch_stops_the_dig_mark():
    with patch.object(storage, "Storage") as S:
        S.exists.return_value = True
        storage.handle_base_change_prepared(
            _task("prepare_base_change", "failed", exc=f"x {DIG_HOLES_UNSUPPORTED}"),
            "b",
            "dig_holes",
        )
    S.clear_pending.assert_called_once_with("b", "dig_holes")
    assert S.write_zeros.call_args.kwargs == {"result": "unsupported"}
    S.flag_pending.assert_not_called()
    S.return_value.discard_base_change.assert_not_called()


def test_a_failed_prepare_marks_nothing_and_cleans_its_copy_up():
    with patch.object(storage, "Storage") as S:
        S.exists.return_value = True
        storage.handle_base_change_prepared(
            _task("prepare_base_change", "failed", exc="AbandonedJobError"),
            "b",
            "repair_all",
        )
    S.flag_pending.assert_not_called()
    S.write_status.assert_not_called()
    discard = S.return_value.discard_base_change
    assert discard.call_args.args == ("admin",)
    assert discard.call_args.kwargs["blocking"] is False
    assert discard.call_args.kwargs["older_than"]


def _swapped(task, change="dig_holes", previous="ready"):
    template = SimpleNamespace(
        id="tpl", status="Maintenance", current_action="swap_base"
    )
    base = SimpleNamespace(domains=[template], status_logs=[])
    with patch.object(storage, "Storage") as S:
        S.exists.return_value = True
        S.return_value = base
        storage.handle_base_change_swapped(
            task,
            storage_id="b",
            change=change,
            previous_status=previous,
            base_domains=["tpl"],
            parked_storages=[{"id": "d1", "status": "ready"}],
            parked_domains=[{"id": "dom1", "status": "Failed"}],
            parked_at=0,
        )
    return S, base, template


def test_a_swap_releases_the_chain_and_settles_the_base():
    S, base, template = _swapped(
        _task("swap_base", result={"after": 4, "reclaimed": 6, "unopenable": []})
    )
    S._unpark_descendants.assert_called_once_with(
        [{"id": "d1", "status": "ready"}], [{"id": "dom1", "status": "Failed"}]
    )
    assert template.status == "Stopped"
    S.update_document_if.assert_called_once_with(
        "b", {"status": "ready"}, field="status", values=("maintenance",)
    )
    cleared = {c.args[1] for c in S.clear_pending.call_args_list}
    assert cleared == {"swap_base", "dig_holes"}
    S.apply_dig_result.assert_called_once_with("b", 4)
    assert "parked" in base.status_logs[-1]["note"]


def test_a_swapped_repair_clears_the_damage():
    S, _, _ = _swapped(
        _task("swap_base", result={"after": 4, "unopenable": []}),
        change="repair_all",
        previous="damaged",
    )
    update = S.update_document_if.call_args.args[1]
    assert update == {"status": "ready", "damage_reason": None}
    S.apply_dig_result.assert_not_called()


@pytest.mark.parametrize("status", ["failed", "canceled", "stopped"])
def test_a_swap_that_did_not_finish_keeps_the_change_pending(status):
    S, base, _ = _swapped(_task("swap_base", status, exc="swap_base refused: open"))
    S._unpark_descendants.assert_called_once()
    S.update_document_if.assert_called_once_with(
        "b", {"status": "ready"}, field="status", values=("maintenance",)
    )
    S.clear_pending.assert_not_called()
    assert not base.status_logs


def test_a_stale_copy_is_discarded():
    discard = []
    S, base, _ = None, None, None
    with patch.object(storage, "Storage") as S:
        S.exists.return_value = True
        S.return_value = SimpleNamespace(
            domains=[],
            discard_base_change=lambda user, blocking=True: discard.append(
                (user, blocking)
            ),
        )
        storage.handle_base_change_swapped(
            _task("swap_base", "failed", exc=f"swap_base: {BASE_CHANGE_STALE}"),
            "b",
            "dig_holes",
            "ready",
            [],
            [],
            [],
            0,
        )
    assert discard == [("admin", False)]


def test_a_chain_that_no_longer_opens_is_flagged():
    S, _, _ = _swapped(_task("swap_base", result={"after": 4, "unopenable": ["/c"]}))
    assert S.flag_pending.call_args.args[:2] == ("b", "review_damage")


def test_the_handlers_are_registered():
    assert registry.HANDLERS["base_change_prepared"] == (
        storage.handle_base_change_prepared,
        registry.SYNC,
    )
    assert registry.HANDLERS["base_change_swapped"] == (
        storage.handle_base_change_swapped,
        registry.SYNC,
    )
