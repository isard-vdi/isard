"""A group reservable reserves and injects every card of its NVLink group, or none."""

from unittest.mock import MagicMock

import pytest
from tests.controllers.ui_actions_gpu_failure_release_test import DOMAIN_XML, ui


def _pair(attempt=0):
    cards = [
        {"uid": f"u3-{attempt}", "gpu_id": "g03", "pci_bus_id": "pci_0000_03_00_0"},
        {"uid": f"u4-{attempt}", "gpu_id": "g04", "pci_bus_id": "pci_0000_04_00_0"},
    ]
    return {
        "nvidia": True,
        "profile": "passthrough",
        "gpu_profile_id": "NVIDIA-H200NVL-passthrough~nvl2",
        **{k: cards[0][k] for k in ("uid", "gpu_id", "pci_bus_id")},
        "group_cards": cards,
    }


@pytest.fixture
def start(monkeypatch):
    def _run(selections, refuse=()):
        calls, injected, queued, statuses = [], [], [], []

        def _cas(gpu_id, uid, action, **k):
            calls.append((action, uid))
            return not (action == "domain_reserved" and uid in refuse)

        monkeypatch.setattr(ui, "release_pending_start", lambda h, d: None)
        monkeypatch.setattr(ui, "update_vgpu_uuid_domain_action", _cas)
        monkeypatch.setattr(
            ui, "update_domain_status", lambda *a, **k: statuses.append((a, k))
        )

        def _inject(xml, uid, **k):
            injected.append((uid, k["guest_index"], k["pci_bus_id"]))
            return xml

        monkeypatch.setattr(ui, "recreate_xml_if_gpu", _inject)
        balancer = MagicMock()
        balancer.get_next_hypervisor.side_effect = list(selections)

        class _Pool:
            pass

        _Pool.balancer = balancer
        workers = MagicMock()
        workers.__getitem__.return_value.put.side_effect = lambda *a: queued.append(a)

        class _Manager:
            pools = {"default": _Pool()}
            q = MagicMock(workers=workers)

        actions = ui.UiActions.__new__(ui.UiActions)
        actions._start_refusal = lambda id_domain: None
        actions.manager = _Manager()
        result = actions.start_domain_from_xml(
            DOMAIN_XML,
            "desktop",
            pool_id="default",
            storage_pool_id="pool",
            domain_memory_gb=8,
            reservables={"vgpus": ["NVIDIA-H200NVL-passthrough~nvl2"]},
        )
        return result, calls, injected, queued, statuses

    return _run


def test_both_cards_are_reserved_and_injected_at_consecutive_slots(start):
    result, calls, injected, queued, _ = start([("h1", _pair())])
    assert calls == [("domain_reserved", "u3-0"), ("domain_reserved", "u4-0")]
    assert injected == [
        ("u3-0", 0, "pci_0000_03_00_0"),
        ("u4-0", 1, "pci_0000_04_00_0"),
    ]
    action = queued[0][0]
    assert action["pci_bus_ids"] == ["pci_0000_03_00_0", "pci_0000_04_00_0"]


def test_a_second_card_lost_releases_the_first_and_retries(start):
    result, calls, injected, queued, _ = start(
        [("h1", _pair(0)), ("h1", _pair(1))], refuse={"u4-0"}
    )
    assert calls[:3] == [
        ("domain_reserved", "u3-0"),
        ("domain_reserved", "u4-0"),
        ("domain_stopped", "u3-0"),
    ]
    assert [i[0] for i in injected] == ["u3-1", "u4-1"]
    assert queued


def test_no_pair_left_fails_the_start_with_nothing_reserved(start):
    result, calls, injected, queued, statuses = start(
        [("h1", _pair(n)) for n in range(5)], refuse={f"u4-{n}" for n in range(5)}
    )
    assert result is False
    assert not queued and not injected
    reserved = [u for a, u in calls if a == "domain_reserved" and u.startswith("u3")]
    released = [u for a, u in calls if a == "domain_stopped"]
    assert sorted(reserved) == sorted(released)
    assert statuses[-1][0][0] == "Failed"
