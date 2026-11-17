"""A start with several passed-through cards hands every card's bus id to the worker."""

from tests.controllers.ui_actions_gpu_failure_release_test import start  # noqa: F401


def _passthrough(n, bus):
    return {
        "nvidia": True,
        "gpu_id": f"gpu{n}",
        "uid": f"uid{n}",
        "profile": "passthrough",
        "pci_bus_id": bus,
    }


def test_both_passthrough_cards_reach_the_worker(start):
    result, _, queued = start(
        [
            ("h1", _passthrough(1, "pci_0000_e6_00_0")),
            ("h1", _passthrough(2, "pci_0000_e7_00_0")),
        ]
    )
    action = queued[0][0]
    assert action["pci_bus_id"] == "pci_0000_e6_00_0"
    assert action["pci_bus_ids"] == ["pci_0000_e6_00_0", "pci_0000_e7_00_0"]


def test_a_vgpu_card_is_not_checked_for_vfio(start):
    vgpu = {"nvidia": True, "gpu_id": "gpu1", "uid": "uid1", "profile": "4Q"}
    result, _, queued = start(
        [("h1", vgpu), ("h1", _passthrough(2, "pci_0000_e7_00_0"))]
    )
    action = queued[0][0]
    assert action["pci_bus_ids"] == ["pci_0000_e7_00_0"]
