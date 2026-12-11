# Copyright 2017 the Isard-vdi project authors:
#      Josep Maria Viñolas Auquer
# License: AGPLv3

"""Pin the start_domain failure paths' clearance of stale vgpu_info.

Without this clearance, GPU desktops that hit a worker-side start failure (e.g.
libvirt "mediated device <UUID> not found" after a hypervisor reboot) end up
Failed with vgpu_info still pointing to the orphan mdev UUID; the balancer's
reactive requeue then loops Failed -> Starting -> Failed forever, never going
through start_domain_from_id, so the cleanup never runs. Mirrors origin/main
``26885eff7``.
"""

from unittest.mock import MagicMock, patch

from engine.services.threads.hyp_worker_thread import HypWorkerThread


def _build_worker():
    """Return a minimal HypWorkerThread proxy for invoking individual handler
    methods. We bypass __init__ on purpose — the production constructor
    spins libvirt connections, queues, threads. The handlers we exercise
    only read self.hyp_id / self.stop / a couple of helpers; we set them
    directly."""
    w = HypWorkerThread.__new__(HypWorkerThread)
    w.hyp_id = "hyp-test"
    w.stop = False
    w._cleanup_queued_actions = MagicMock()
    return w


def _action():
    return {
        "id_domain": "_admin_dsk-1",
        "type": "start_domain",
        "nvidia_uid": False,
    }


@patch("engine.services.threads.hyp_worker_thread.update_vgpu_info_if_stopped")
@patch("engine.services.threads.hyp_worker_thread.log_action")
@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
def test_libvirt_error_clears_vgpu_info_on_generic_failure(
    mock_update_status, mock_log_action, mock_update_vgpu
):
    """The else branch of _handle_libvirt_error_in_start_domain (real failure,
    not the "already exists" or LibvirtTimeoutError fast-paths) must clear
    stale vgpu_info so the next retry can reallocate."""
    w = _build_worker()
    err = RuntimeError("mediated device 1234-5678 not found")
    action = _action()
    w._handle_libvirt_error_in_start_domain(err, action, 0.0, [])

    mock_update_vgpu.assert_called_once_with(action["id_domain"])


@patch("engine.services.threads.hyp_worker_thread.update_vgpu_info_if_stopped")
@patch("engine.services.threads.hyp_worker_thread.log_action")
@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
def test_libvirt_error_skips_vgpu_clear_on_already_exists_path(
    mock_update_status, mock_log_action, mock_update_vgpu
):
    """The "already exists with uuid" branch flips status to Started, NOT
    Failed. The vgpu_info clearance is only relevant on the Failed branch —
    this path must not touch it."""
    w = _build_worker()
    err = RuntimeError("Domain already exists with uuid 1111")
    w._handle_libvirt_error_in_start_domain(err, _action(), 0.0, [])

    mock_update_vgpu.assert_not_called()


@patch("engine.services.threads.hyp_worker_thread.update_vgpu_info_if_stopped")
@patch("engine.services.threads.hyp_worker_thread.log_action")
@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
@patch("engine.services.threads.hyp_worker_thread.update_vgpu_uuid_domain_action")
def test_generic_error_clears_vgpu_info(
    mock_update_uuid, mock_update_status, mock_log_action, mock_update_vgpu
):
    """_handle_generic_error_in_start_domain catches non-libvirt exceptions
    raised mid-start (e.g. paramiko, network glue). It must also clear stale
    vgpu_info so a non-GPU desktop's no-op + a GPU desktop's real reset both
    converge on a clean retry."""
    w = _build_worker()
    err = RuntimeError("ssh exception")
    action = _action()
    w._handle_generic_error_in_start_domain(err, action, 0.0, [])

    mock_update_vgpu.assert_called_once_with(action["id_domain"])


@patch("engine.services.threads.hyp_worker_thread.update_table_field")
def test_a_start_is_released_from_the_balancer_once_its_stats_are_written(
    mock_update_field,
):
    """The balancer charges a start until the stats it reads include it."""
    w = _build_worker()
    w.h = MagicMock()
    w.h.stats = {"mem_stats": {}}
    w.libvirt_stats = MagicMock()
    w.get_positioned_items = MagicMock(return_value=[])
    with patch("engine.models.balancers.release_pending_start") as release:
        w._update_stats_if_needed(_action(), 0.0, [], 0.0)
    mock_update_field.assert_called_once()
    release.assert_called_once_with("hyp-test", "_admin_dsk-1")


@patch(
    "engine.services.threads.hyp_worker_thread.update_table_field",
    side_effect=RuntimeError("db down"),
)
def test_a_start_whose_stats_were_not_written_stays_charged(mock_update_field):
    w = _build_worker()
    w.h = MagicMock()
    w.h.stats = {"mem_stats": {}}
    w.h.connected = True
    w._try_reconnect = MagicMock()
    w.libvirt_stats = MagicMock()
    w.get_positioned_items = MagicMock(return_value=[])
    with patch("engine.models.balancers.release_pending_start") as release:
        w._update_stats_if_needed(_action(), 0.0, [], 0.0)
    release.assert_not_called()


def _start_worker(vfio_ok):
    w = _build_worker()
    w._refuse_start_while_held = MagicMock(return_value=False)
    w._is_old_ovs_hypervisor = MagicMock(return_value=False)
    w._ensure_vfio_device = MagicMock(side_effect=lambda bdf: vfio_ok[bdf])
    w._execute_libvirt_with_timeout = MagicMock(side_effect=RuntimeError("stop"))
    w._handle_libvirt_error_in_start_domain = MagicMock()
    w._pick_createxml_timeout = MagicMock(return_value=30)
    w.h = MagicMock()
    return w


def _two_card_action():
    return {
        **_action(),
        "xml": "<domain/>",
        "profile": "passthrough",
        "pci_bus_id": "pci_0000_e6_00_0",
        "pci_bus_ids": ["pci_0000_e6_00_0", "pci_0000_e7_00_0"],
    }


@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
def test_start_checks_the_vfio_node_of_every_passed_through_card(mock_status):
    w = _start_worker({"pci_0000_e6_00_0": True, "pci_0000_e7_00_0": True})
    w._handle_start_domain(_two_card_action(), 0.0, [])
    assert [c.args[0] for c in w._ensure_vfio_device.call_args_list] == [
        "pci_0000_e6_00_0",
        "pci_0000_e7_00_0",
    ]
    w._execute_libvirt_with_timeout.assert_called_once()


@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
def test_start_fails_when_the_second_card_is_not_bound_to_vfio(mock_status):
    w = _start_worker({"pci_0000_e6_00_0": True, "pci_0000_e7_00_0": False})
    w._handle_start_domain(_two_card_action(), 0.0, [])
    mock_status.assert_called_once()
    assert mock_status.call_args.args[0] == "Failed"
    assert mock_status.call_args.kwargs["detail"] == "GPU not bound to vfio-pci driver"
    w._execute_libvirt_with_timeout.assert_not_called()


@patch("engine.services.threads.hyp_worker_thread.update_domain_status")
def test_start_without_the_card_list_still_checks_the_single_card(mock_status):
    w = _start_worker({"pci_0000_e6_00_0": True})
    action = _two_card_action()
    del action["pci_bus_ids"]
    w._handle_start_domain(action, 0.0, [])
    w._ensure_vfio_device.assert_called_once_with("pci_0000_e6_00_0")
