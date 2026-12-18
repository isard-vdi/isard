# Copyright 2017 the Isard-vdi project authors:
#      Alberto Larraz Dalmases
#      Josep Maria Viñolas Auquer
# License: AGPLv3

"""
a module to control hypervisor functions and state. Overrides libvirt events and

"""
import shlex
import socket
import threading
import time
import traceback
import uuid
from copy import deepcopy
from io import StringIO

import libvirt
import xmltodict
from isardvdi_common.lib.gpu_cmds import (
    build_companion_bind_cmds,
    build_companion_release_cmds,
    build_mig_transition_cmds,
    build_vfio_bind_cmds,
    build_vfio_group_mknod_cmds,
    build_vfio_unbind_cmds,
)
from libpci import LibPCI
from lxml import etree

from engine.config import *
from engine.models._gpu_pool import _profile_pool_size
from engine.models.memory_placement import gpu_hugepages_warnings, nvidia_gpu_numa_nodes
from engine.services.db import (
    get_hyp_info,
    get_id_hyp_from_uri,
    get_vgpu,
    get_vgpu_actual_profile,
    replace_vgpu_profile_mdevs,
    reset_vgpu_created_started,
    update_actual_stats_domain,
    update_actual_stats_hyp,
    update_db_hyp_info,
    update_db_hyp_nvidia_info,
    update_table_field,
    update_vgpu_created,
    update_vgpu_profile,
    update_vgpu_uuid_reserved_in_domain,
    update_vgpu_uuid_started_in_domain,
    update_vgpu_uuids,
)
from engine.services.db.domains import (
    domain_get_vgpu_info,
    get_all_mdev_uuids_from_profile,
    get_domain_status,
    get_domains_started_in_hyp,
    get_domains_with_status_in_list,
    update_domain_status,
)
from engine.services.db.hypervisors import (
    get_gpu_card_models,
    get_hypervisor,
    get_vgpu_full,
    ingest_applied_state,
    update_operator_passthrough,
    update_requested_profile,
)
from engine.services.lib.broom_reconcile import vcpu_seconds
from engine.services.lib.functions import (
    SSHTimeoutError,
    calcule_cpu_hyp_stats,
    exec_remote_cmd,
    execute_commands,
    get_tid,
    hostname_to_uri,
    test_hypervisor_conn,
)
from engine.services.lib.libvirt_dicts import virDomainState
from engine.services.lib.status import get_hypervisor_video_status
from engine.services.log import *

# Lock file the hypervisor's local registration apply holds (setup.py
# SETUP_GPU_LOCK, fcntl.flock = BSD flock(2)). The engine's SSH-issued GPU
# command batches take the SAME lock via flock(1) so a same-PF unbind/sriov
# write cannot race the hypervisor-local apply on an ungraceful restart.
GPU_HOST_LOCK = "/run/isard-hyp-setup.lock"


def _flock_batch(cmds):
    """Wrap a list of host commands so the WHOLE batch runs in ONE SSH session
    under GPU_HOST_LOCK (execute_commands runs list items in separate sessions,
    which would not hold a lock across them). Commands are joined unchanged --
    their own '|| true' / '2>/dev/null' keep the run-all-ignore-failure
    semantics -- so the sequence is byte-identical, just serialised. flock(1)
    creates the lock file if absent and blocks until free (bounded by the SSH
    command timeout)."""
    batch = "; ".join(cmds)
    return [f"flock {GPU_HOST_LOCK} bash -c {shlex.quote(batch)}"]


TIMEOUT_QUEUE = 20
TIMEOUT_CONN_HYPERVISOR = (
    4  # int(CONFIG_DICT['HYPERVISORS']['timeout_conn_hypervisor'])
)


# > 1 is connected
HYP_STATUS_CONNECTED = 10

# 1 is ready
HYP_STATUS_READY = 1

# < 0 not connected and error
HYP_STATUS_ERROR_WHEN_CONNECT = -5
HYP_STATUS_ERROR_WHEN_CONNECT_TIMELIMIT = -6
HYP_STATUS_ERROR_NOT_RESOLVES_HOSTNAME = -7
HYP_STATUS_ERROR_WHEN_CLOSE_CONNEXION = -1
HYP_STATUS_NOT_ALIVE = -10

MAX_GET_KVM_RETRIES = 3


GPU_VFIO_APPLY_RETRIES = 3
GPU_VFIO_APPLY_RETRY_WAIT = 5


class HypStats(object):
    def __init__(self):
        self.hyper_stats_history = {}
        self.hyper_stats_current = {}
        self.hyper_libvirt_last_stats = {}

    def get_stats(self, hyp_id, minutes=0):
        if minutes == 0:
            if hyp_id not in self.hyper_stats_current.keys():
                return {
                    "memory": {
                        "available": 0,
                        "buffers": 0,
                        "cached": 0,
                        "free": 0,
                        "total": 0,
                    },
                    "cpu": {
                        "idle": 100.0,
                        "iowait": 0.0,
                        "kernel": 0.0,
                        "user": 0.0,
                    },
                }
            else:
                return self.hyper_stats_current[hyp_id]
        # Get dicts in self.stats_previous["history"] which keys are less than 1 minutes
        minutes_keys = [
            self.hyper_stats_history[hyp_id][k]
            for k in self.hyper_stats_history[hyp_id].keys()
            if time.time() - k < minutes * 60
        ]
        if not minutes_keys:
            # No samples in this time window yet — return current instant stats
            return self.get_stats(hyp_id, minutes=0)
        # Get dict of means of all values in cpu_1min_keys dicts
        cpu_minutes_mean = {
            kk: round(
                sum([vv["cpu"][kk] for vv in minutes_keys]) / len(minutes_keys), 3
            )
            for kk in minutes_keys[0]["cpu"].keys()
        }
        memory_minutes_mean = {}
        for kk in minutes_keys[0]["memory"].keys():
            sample = minutes_keys[0]["memory"][kk]
            if isinstance(sample, (int, float)):
                # guests_kb is missing from samples where libvirt did not answer
                values = [
                    vv["memory"][kk]
                    for vv in minutes_keys
                    if isinstance(vv["memory"].get(kk), (int, float))
                ]
                memory_minutes_mean[kk] = round(sum(values) / len(values), 0)
            else:
                # Non-numeric fields (e.g. numa_hugepages_free_kb dict): use latest value
                memory_minutes_mean[kk] = minutes_keys[-1]["memory"].get(kk, sample)
        self.remove_old_stats(hyp_id=hyp_id)
        return {"memory": memory_minutes_mean, "cpu": cpu_minutes_mean}

    def remove_old_stats(self, hyp_id=None, minutes=20):
        if hyp_id is None:
            for hyper in self.hyper_stats_history.keys():
                for key in list(self.hyper_stats_history[hyper].keys()):
                    if time.time() - key >= minutes * 60:
                        del self.hyper_stats_history[hyper][key]
        else:
            for key in list(self.hyper_stats_history[hyp_id].keys()):
                if time.time() - key >= minutes * 60:
                    del self.hyper_stats_history[hyp_id][key]

    def set_stats(
        self,
        hyp_id,
        memory,
        cpu,
        hugepages_total_kb=0,
        hugepages_free_kb=0,
        numa_hugepages_free_kb=None,
        guests_kb=None,
    ):
        memory["available"] = memory["free"] + memory["cached"]
        memory["hugepages_total_kb"] = hugepages_total_kb
        memory["hugepages_free_kb"] = hugepages_free_kb
        memory["hugepages_used_kb"] = hugepages_total_kb - hugepages_free_kb
        # Per-NUMA free hugepages (``{"0": kb, "1": kb, ...}``) — empty when
        # the sysfs read fails or the host has a single NUMA cell. The
        # consumer (``ui_actions``) uses this to pick the node with most
        # free hugepages for non-GPU desktops; falls back to hash-distribute
        # when empty.
        memory["numa_hugepages_free_kb"] = numa_hugepages_free_kb or {}
        memory["used"] = memory["total"] - memory["available"] - hugepages_free_kb
        if guests_kb is not None:
            memory["guests_kb"] = guests_kb
        current_libvirt_stats = {"memory": memory, "cpu": cpu}
        if hyp_id not in self.hyper_libvirt_last_stats.keys():
            cpu_current, _, _ = calcule_cpu_hyp_stats(
                self.get_stats(hyp_id=hyp_id)["cpu"], current_libvirt_stats["cpu"]
            )
            self.hyper_stats_current[hyp_id] = {"memory": memory, "cpu": cpu_current}
            self.hyper_stats_history[hyp_id] = {
                time.time(): self.hyper_stats_current[hyp_id]
            }
        else:
            cpu_current, _, _ = calcule_cpu_hyp_stats(
                self.hyper_libvirt_last_stats[hyp_id]["cpu"],
                current_libvirt_stats["cpu"],
            )
            self.hyper_stats_current[hyp_id] = {"memory": memory, "cpu": cpu_current}
            self.hyper_stats_history[hyp_id][time.time()] = self.hyper_stats_current[
                hyp_id
            ]
        self.hyper_libvirt_last_stats[hyp_id] = current_libvirt_stats


hyp_stats = HypStats()


class hyp(object):
    """
    operates with hypervisor
    """

    def __init__(
        self,
        hyp_id,
        address,
        user="root",
        port=22,
        nvidia_enabled=False,
        capture_events=False,
    ):
        # dictionary of domains
        # self.id = 0
        self.hypervisor = get_hypervisor(hyp_id)
        self.spice_host = (
            self.hypervisor["viewer"]["proxy_hyper_host"] if self.hypervisor else None
        )
        self.spice_proxy_host = (
            self.hypervisor["viewer"]["proxy_video"] if self.hypervisor else None
        )
        self.spice_proxy_port = (
            self.hypervisor["viewer"]["spice_ext_port"] if self.hypervisor else None
        )
        self.static_host = (
            self.hypervisor["viewer"]["static"] if self.hypervisor else None
        )
        self.html5_host = (
            self.hypervisor["viewer"]["proxy_video"] if self.hypervisor else None
        )
        self.html5_port = (
            self.hypervisor["viewer"]["html5_ext_port"] if self.hypervisor else None
        )
        self.domains = {}
        self.domains_states = {}
        port = int(port)
        if (type(port) == int) and port > 1 and port < pow(2, 16):
            self.port = port
        else:
            self.port = 22
        # log.info('El port es: '+str(self.port))
        self.user = user
        self.hostname = address
        self.connected = False
        self.fail_connected_reason = ""
        self.eventLoopThread = None
        self.info = {}
        self.stats = {}
        self.nvidia_enabled = nvidia_enabled
        self.info_nvidia = {}
        self.mdevs = {}
        self.info_stats = {}
        self.capture_events = capture_events
        self.id_hyp_rethink = hyp_id
        self.has_nvidia = False
        self.gpus = {}

        self.create_stats_vars()

        # isard_preferred_keys = tuple(paramiko.ecdsakey.ECDSAKey.supported_key_format_identifiers()) + (
        #    'ssh-rsa',
        #    'ssh-dss',
        # )
        #
        # paramiko.Transport._preferred_keys = isard_preferred_keys

        if self.connect_to_hyp():
            if self.capture_events:
                self.launch_events()

    def connect_to_hyp(self):
        try:
            self.ip = socket.gethostbyname(self.hostname)

            try:
                self.uri = hostname_to_uri(
                    self.hostname, user=self.user, port=self.port
                )
                if self.id_hyp_rethink is None:
                    try:
                        self.id_hyp_rethink = get_id_hyp_from_uri(self.uri)
                    except Exception as e:
                        logs.exception_id.debug("0027")
                        log.error(
                            "error when hypervisor have not rethink id. {}".format(e)
                        )
                self.conn = test_hypervisor_conn(self.uri)

                if self.conn != False:
                    self.connected = True
                    # Enable keepalive: connection closed after interval*(count+1) seconds
                    # of no response (5*4=20 seconds with these settings)
                    self.conn.setKeepAlive(5, 3)
                    log.debug("connected to hypervisor: %s" % self.hostname)
                    self.set_status(HYP_STATUS_CONNECTED)
                    self.fail_connected_reason = ""
                    return True
                else:
                    log.error(
                        "libvirt can't connect to hypervisor {}".format(self.hostname)
                    )
                    log.info(
                        """connection to hypervisor fail, try policykit or permissions,
                          or try in the hypervisor if libvirtd service is started
                          (in Fedora/Centos: systemctl status libvirtd )
                          or if the port 22 is open"""
                    )
                    self.set_status(HYP_STATUS_ERROR_WHEN_CONNECT)
                    self.fail_connected_reason = "Hypervisor policykit or permissions or libvirtd has not started"

                    return False

            except Exception as e:
                logs.exception_id.debug("0028")
                log.error(
                    "connection to hypervisor {} fail with unexpected error: {}".format(
                        self.hostname, e
                    )
                )
                log.error("libvirt uri: {}".format(self.uri))
                self.set_status(HYP_STATUS_ERROR_WHEN_CONNECT)
                self.fail_connected_reason = (
                    "connection to hypervisor {} fail with unexpected error".format(
                        self.hostname
                    )
                )
                return False

        except socket.error as e:
            log.error(e)
            log.error("not resolves ip from hostname: {}".format(self.hostname))
            self.fail_connected_reason = "not resolves ip from hostname: {}".format(
                self.hostname
            )
            return False

        except Exception as e:
            logs.exception_id.debug("0029")
            log.error(e)

    def launch_events(self):
        self.launch_event_handlers()
        self.conn.registerCloseCallback(self.myConnectionCloseCallback, None)

    def set_status(self, status_code):
        if status_code > 1:
            self.connected = True
        else:
            self.connected = False

            # set_hyp_status(self.hostname,status_code)

    def _get_nvidia_pci_ids(self):
        """Quick scan to get list of NVIDIA PCI device IDs with model info.

        This is a fast operation that only lists device names and models,
        not full capabilities. Used to detect hardware changes in the legacy
        fallback path (when nvidia_gpus is not available from hypervisor).

        Returns:
            dict: Mapping of PCI bus ID to GPU model (e.g., {"pci_0000_41_00_0": "NVIDIA A40"})
                  Returns empty dict on error.
        """
        try:
            libvirt_mdev_names = self.conn.listDevices("mdev_types")
            if not libvirt_mdev_names:
                return {}

            # Convert to PCI IDs (same logic as get_nvidia_capabilities)
            pci_names = list(set([a[:-3] + "0_0" for a in libvirt_mdev_names]))
            pci_devices = [
                a for a in self.conn.listAllDevices() if a.name() in pci_names
            ]

            # Filter to only NVIDIA driver devices and extract model
            nvidia_pci_info = {}
            for dev in pci_devices:
                xml_dict = xmltodict.parse(dev.XMLDesc())
                if xml_dict["device"].get("driver", {}).get("name") == "nvidia":
                    name = dev.name()
                    product_name = xml_dict["device"]["capability"]["product"].get(
                        "#text", "UNKNOWN"
                    )
                    nvidia_pci_info[name] = product_name

            return nvidia_pci_info
        except Exception as e:
            logs.workers.warning(
                f"[{self.id_hyp_rethink}] Could not get NVIDIA PCI IDs: {e}"
            )
            return {}

    def get_info_from_hypervisor(self, nvidia_enabled=False, init_vgpu_profiles=False):
        """Get hypervisor info, using hypervisor-discovered GPU data when available.

        GPU detection uses nvidia_gpus data from the hypervisor record
        (discovered via nvidia-smi at hypervisor startup).
        Falls back to SSH-based libvirt scanning if nvidia_gpus is not present.
        """
        logs.workers.info(f"[{self.id_hyp_rethink}] Getting hypervisor info...")

        # Step 1: Load cached info from database
        info = self.info = get_hyp_info(self.id_hyp_rethink)
        has_cached_info = info is not False and isinstance(info, dict) and len(info) > 0

        if has_cached_info:
            logs.workers.info(f"[{self.id_hyp_rethink}] Found cached hypervisor info")
        else:
            logs.workers.info(
                f"[{self.id_hyp_rethink}] No cached info, will scan hypervisor"
            )

        # Step 2: Check for GPU inventory from hypervisor (nvidia-smi based)
        hyper_record = get_hypervisor(self.id_hyp_rethink)
        nvidia_gpus = hyper_record.get("nvidia_gpus", []) if hyper_record else []
        use_db_gpu_detection = len(nvidia_gpus) > 0

        # Determine if rescan is needed
        needs_rescan = not has_cached_info

        if has_cached_info and nvidia_enabled and not use_db_gpu_detection:
            # Legacy path: check for GPU hardware changes via libvirt
            logs.workers.info(
                f"[{self.id_hyp_rethink}] No nvidia_gpus in DB, checking via libvirt..."
            )
            cached_gpu_info = info.get("nvidia", {})
            current_gpu_info = self._get_nvidia_pci_ids()

            if cached_gpu_info != current_gpu_info:
                logs.workers.info(
                    f"[{self.id_hyp_rethink}] GPU hardware changed (libvirt detection)"
                )
                needs_rescan = True
            else:
                logs.workers.info(
                    f"[{self.id_hyp_rethink}] GPU hardware unchanged "
                    f"({len(current_gpu_info)} cards), using cached info"
                )

        # Step 3: Rescan if needed, otherwise use cache
        if needs_rescan:
            logs.workers.info(
                f"[{self.id_hyp_rethink}] Scanning hypervisor capabilities..."
            )
            self.info = {}
            # KVM module type is reported by the hypervisor container at
            # registration (admin_hypervisor_create) — see
            # docker/hypervisor/src/isardvdi_hypervisor/setup.py:_detect_kvm_module. Hypervisors
            # registered before this field existed surface as None here, which
            # fails the kvm_module gate in hyp_worker_thread and forces the
            # operator to restart the hypervisor container so it re-registers.
            kvm_module = hyper_record.get("kvm_module") if hyper_record else None
            if kvm_module is None:
                log.error(
                    f"hypervisor {self.id_hyp_rethink} did not self-report "
                    "kvm_module at registration; restart the hypervisor "
                    "container so it re-registers with the new field"
                )
                self.info["kvm_module"] = False
            else:
                self.info["kvm_module"] = kvm_module
                if kvm_module == "bios_disabled":
                    log.error(
                        "Hardware acceleration is supported, but disabled "
                        "in BIOS settings on hypervisor "
                        f"{self.id_hyp_rethink}"
                    )
                elif kvm_module == "false":
                    log.error(
                        "No kvm module loaded on hypervisor "
                        f"{self.id_hyp_rethink}; check qemu-kvm install "
                        "and CPU virtualization support"
                    )

            if use_db_gpu_detection:
                # New path: use hypervisor-discovered GPU data
                self.get_hyp_info(nvidia_enabled=False)  # Skip libvirt GPU scan
                self.get_nvidia_capabilities_from_db(nvidia_gpus)
                logs.workers.info(
                    f"[{self.id_hyp_rethink}] Using nvidia-smi GPU data from hypervisor: "
                    f"{len(self.info_nvidia)} GPU cards with vGPU profiles"
                )
            else:
                # Legacy path: SSH-based libvirt scanning
                self.get_hyp_info(nvidia_enabled)

            logs.workers.info(
                f"[{self.id_hyp_rethink}] Hypervisor scan complete: "
                f"{self.info.get('cpu_model', 'unknown')} CPU, "
                f"{len(self.info.get('nvidia', {}))} GPU cards"
            )
            update_db_hyp_info(self.id_hyp_rethink, self.info)

            # Generate UUIDs for GPUs if found
            if len(self.info_nvidia) > 0:
                logs.workers.info(
                    f"[{self.id_hyp_rethink}] Generating mdev UUIDs for "
                    f"{len(self.info_nvidia)} GPU cards..."
                )
                # The hypervisor applies each card itself at registration and the
                # API records the resulting profile + mdev pool; the engine keeps
                # that state verbatim (no UUID regeneration or vgpu_profile reset),
                # never fighting the hypervisor that owns the card.
                update_db_hyp_nvidia_info(self.id_hyp_rethink, self.info_nvidia)
        else:
            logs.workers.info(f"[{self.id_hyp_rethink}] Using cached hypervisor info")

        # Always set nvidia_enabled based on actual GPU state for new-style detection
        if use_db_gpu_detection and has_cached_info and not needs_rescan:
            # Even when using cache, update nvidia info from DB if available
            self.get_nvidia_capabilities_from_db(nvidia_gpus)
            logs.workers.info(
                f"[{self.id_hyp_rethink}] Updated nvidia info from DB: "
                f"{len(self.info_nvidia)} GPU cards"
            )

        # The hypervisor owns its mdev pool: it applies each card and reports the
        # pool (ingested into the DB), and re-applies its own passthrough vfio-pci
        # binding on (re)registration. The engine does NOT reconcile or re-bind
        # over SSH here -- that re-establishes SR-IOV VFs and fights the
        # hypervisor's apply (the fight that left cards flapping
        # nvidia<->pci-pf-stub).

    def load_info_from_db(self):
        self.info = get_hyp_info(self.id_hyp_rethink)

        if self.info is False:
            return False

        if len(self.info.get("nvidia", {})) > 0:
            for pci_bus in self.info["nvidia"].keys():
                vgpu_id = "-".join([self.id_hyp_rethink, pci_bus])
                d_vgpu = get_vgpu(vgpu_id)
                if d_vgpu:
                    # Guard each field: a vgpus row left incomplete -- e.g. an
                    # interrupted/failed carve that dropped mdevs / vgpu_profile --
                    # must NOT raise KeyError here. It used to abort the whole
                    # hypervisor init and flip the host to "Error: Failed to get
                    # hypervisor info: 'mdevs'", taking the entire hypervisor
                    # offline over one malformed GPU row. Treat a missing field as
                    # empty / no-profile so the host still registers (the carve is
                    # recovered separately by the hypervisor apply).
                    self.info_nvidia[pci_bus] = d_vgpu.get("info") or {}
                    self.mdevs[pci_bus] = d_vgpu.get("mdevs") or {}
                    self.info_nvidia[pci_bus]["vgpu_profile"] = d_vgpu.get(
                        "vgpu_profile"
                    )

        return True

    def _execute_mig_transition(
        self, gpu_id, pci_id, pci_info, old_profile, new_profile
    ):
        """Handle MIG mode transitions: vGPU/PT↔MIG and MIG↔MIG.

        Uses nvidia-smi commands to enable/disable MIG mode and create/destroy
        GPU instances and compute instances.
        """
        pci_bdf = pci_info["path"].split("/")[-1]
        old_types = pci_info.get("types", {})
        old_is_mig = (
            old_types.get(old_profile, {}).get("mig", False) if old_profile else False
        )
        new_is_mig = old_types.get(new_profile, {}).get("mig", False)

        if new_is_mig:
            new_mig_profile_id = old_types[new_profile].get("mig_profile_id")
            # One +gfx GPU-instance per bookable slice (same source the CLI path
            # uses in _apply_via_cli); without it the inline carve under-creates
            # a single GI for a multi-slice MIG-vGPU profile.
            new_mig_count = (
                old_types[new_profile].get("mig_count")
                or old_types[new_profile].get("max")
                or 1
            )
        else:
            new_mig_profile_id = None
            new_mig_count = 1

        if old_is_mig and new_is_mig:
            logs.main.info(
                f"MIG→MIG transition on {pci_bdf}: {old_profile} → {new_profile}"
            )
        elif not old_is_mig and new_is_mig:
            logs.main.info(
                f"vGPU/PT→MIG transition on {pci_bdf}: {old_profile} → {new_profile}"
            )
        elif old_is_mig and not new_is_mig:
            logs.main.info(
                f"MIG→vGPU/PT transition on {pci_bdf}: {old_profile} → {new_profile}"
            )

        # Command strings live in the shared builder so the hypervisor can run
        # the identical sequence locally at registration (see gpu_cmds).
        cmds = build_mig_transition_cmds(
            pci_bdf,
            old_is_mig,
            new_is_mig,
            old_profile,
            new_profile,
            new_mig_profile_id,
            new_mig_count,
        )
        if cmds is None:
            # Should not happen — caller should not route here
            logs.main.error(
                f"_execute_mig_transition called with no MIG profile: "
                f"old={old_profile} new={new_profile}"
            )
            return False

        array_out_err = execute_commands(
            self.hostname, _flock_batch(cmds), port=self.port, timeout=120
        )
        for i, result in enumerate(array_out_err):
            if result.get("err", "").strip():
                logs.main.warning(
                    f"MIG transition cmd {i} stderr: {result['err'].strip()}"
                )

        return True

    def _apply_via_cli(
        self,
        gpu_id,
        pci_info,
        new_profile,
        mig_profile_id=None,
        mig_count=None,
        deliberate=True,
    ):
        """Invoke the hypervisor's local gpu_apply over SSH for ONE card and
        return the parsed report dict, or None on any invocation/parse failure
        (caller falls back to the engine inline apply). The hypervisor owns the
        mechanism; the engine only orchestrates (quiesce + DB).

        ``mig_profile_id`` (the durable GPU-instance profile id) is passed for a
        MIG target so the CLI can seed it into the read-only descriptor on a
        MIG-disabled card, where ``nvidia-smi mig -lgip`` lists nothing. For a
        MIG-backed vGPU profile we also pass ``--mig-count`` (the per-card slice
        count = info.types max), so the CLI seeds a vgpu_profiles entry and the
        apply carves N graphics GPU-instances + mdevs -- not a single one (the
        read-only descriptor's vgpu_profiles is empty when the VFs aren't live,
        so the count cannot be re-derived on the hypervisor)."""
        from datetime import datetime, timezone

        from isardvdi_common.lib.vgpu_state import parse_apply_report

        pci_bdf = pci_info["path"].split("/")[-1]
        # Fresh reset timestamp = the no-fight key: ingested as
        # mdevs_last_synced_at so the next reconcile confirms (does not rebuild).
        reset_at = datetime.now(timezone.utc).isoformat()
        target_type = (pci_info.get("types") or {}).get(new_profile) or {}
        # An explicit mig_count (derived by the caller from the sibling +gfx GI
        # for a MIG-backed vGPU target that is not itself in info.types) wins;
        # else fall back to the target type's own count when it IS enumerated.
        mig_count = mig_count or target_type.get("mig_count") or target_type.get("max")
        # --deliberate: this is an operator/scheduler-initiated runtime change,
        # so the hypervisor force-stops any qemu still holding the card before
        # teardown (defense-in-depth; the engine already quiesced inline) instead
        # of skipping a busy card -- and aborts rather than unbinding an in-use
        # vfio device (which would wedge the PF in D-state).
        # Absolute venv path: this runs over SSH, whose non-login shell does not
        # inherit the image's PATH, so the console script must be addressed
        # directly rather than by name.
        cmd = (
            "/.venv/bin/isardvdi-hypervisor-gpu-apply "
            f"--pci-bdf {shlex.quote(pci_bdf)} "
            f"--target-profile {shlex.quote(new_profile)} "
            f"--mdevs-reset-at {shlex.quote(reset_at)}"
        )
        if deliberate:
            cmd += " --deliberate"
        if mig_profile_id is not None:
            cmd += f" --mig-profile-id {shlex.quote(str(mig_profile_id))}"
            if mig_count:
                cmd += f" --mig-count {shlex.quote(str(int(mig_count)))}"
        try:
            result = execute_commands(self.hostname, [cmd], port=self.port, timeout=240)
        except Exception as e:
            logs.main.warning(f"gpu_apply_cli invocation failed for {gpu_id}: {e}")
            return None
        out = ""
        if result and isinstance(result, list) and isinstance(result[0], dict):
            out = (result[0].get("out") or "").strip()
        return parse_apply_report(out)

    def _ingest_cli_report(self, gpu_id, pci_id, new_profile, report):
        """Persist a gpu_apply_cli report. 'applied' -> full ingest of the newly
        carved pool. 'noop' -> the card is already at target; re-pin
        mdevs_last_synced_at (mirror the API Fix A) so the reconcile confirms and
        re-assert created=True per-uuid on the live profile's pool (the pre-CLI
        teardown may have cleared it -- notably the passthrough pseudo-slot),
        WITHOUT touching sibling profiles or the rest of the pool. Anything else
        -> failure, no DB touch. Returns True on success, False on a reported
        error / unexpected result."""
        from isardvdi_common.lib.vgpu_state import (
            build_applied_state_patch,
            reconcile_pool_to_live,
        )

        result = report.get("result")
        if result == "noop":
            existing = get_vgpu_full(gpu_id) or {}
            reset_at = report.get("mdevs_reset_at")
            live = report.get("mdevs")
            # The noop report now carries the LIVE pool for a real vGPU/MIG card:
            # re-pin the DB to host reality (r.literal replace via
            # ingest_applied_state) so a UUID drift can't leave the engine handing
            # QEMU a phantom UUID. domain_started/reserved is adopted ONLY for a
            # UUID a desktop is ACTUALLY running on now (running_mdev_uuids, the
            # hypervisor's live virsh view) -- never on a stale DB flag. Shared
            # reconcile -> identical to the API ingest. This also supersedes the
            # lazy-seeded placeholder pool (L1), so an engine-vs-host disagreement
            # can't promote phantom UUIDs. Require a NON-EMPTY live inner pool so a
            # forged/partial report can't r.literal-wipe a valid pool.
            if isinstance(live, dict) and any(
                isinstance(v, dict) and v for v in live.values()
            ):
                reconciled = reconcile_pool_to_live(
                    existing.get("mdevs") or {},
                    live,
                    set(report.get("running_mdev_uuids") or []),
                )
                patch = {"changing_to_profile": False, "mdevs": reconciled}
                if reset_at is not None:
                    patch["mdevs_last_synced_at"] = reset_at
                ingest_applied_state(gpu_id, patch)
                applied = report.get("applied_profile")
                if pci_id in self.info_nvidia and applied:
                    self.info_nvidia[pci_id]["vgpu_profile"] = applied
                self.mdevs[pci_id] = reconciled
                return True
            # No live pool (passthrough pseudo-slot, or an empty card):
            # change_vgpu_profile's pre-CLI teardown may have set created=False on
            # the existing pool (notably the passthrough pseudo-slot, torn down even
            # on old==new with NO host removal). Re-pin mdevs_last_synced_at, then
            # restore created=True per-uuid via update_vgpu_created (a targeted
            # deep-merge) WITHOUT collapsing sibling pools. Key on the card's REAL
            # current profile (applied_profile on a noop), falling back to the
            # forced target / stored profile; log when the pool is empty so a
            # mis-resolution leaves a diagnostic instead of a silently-unbookable
            # card (M2) -- and so we never blindly promote the lazy-seed (L1).
            live_profile = (
                report.get("applied_profile")
                or new_profile
                or existing.get("vgpu_profile")
            )
            patch = {"changing_to_profile": False}
            if reset_at is not None:
                patch["mdevs_last_synced_at"] = reset_at
            ingest_applied_state(gpu_id, patch)
            pool = (existing.get("mdevs") or {}).get(live_profile) or {}
            if not pool:
                logs.main.warning(
                    f"gpu_apply_cli noop for {gpu_id}: no pool to re-assert for "
                    f"profile {live_profile!r} (mdevs keys="
                    f"{list((existing.get('mdevs') or {}).keys())}) -- card may show "
                    f"un-created; skipping created restore"
                )
            for uid in pool:
                update_vgpu_created(gpu_id, live_profile, uid, created=True)
            return True
        if result != "applied":
            logs.main.error(
                f"gpu_apply_cli result {result!r} for {gpu_id} -> {new_profile}: "
                f"{report.get('error')}"
            )
            return False
        applied_profile = report.get("applied_profile") or new_profile
        existing = get_vgpu_full(gpu_id) or {}
        patch = build_applied_state_patch(
            existing,
            applied_profile,
            report.get("mdevs"),
            report.get("mdevs_reset_at"),
        )
        ingest_applied_state(gpu_id, patch)
        if pci_id in self.info_nvidia:
            self.info_nvidia[pci_id]["vgpu_profile"] = applied_profile
        self.mdevs[pci_id] = report.get("mdevs") or {}
        logs.main.info(
            f"Ingested hypervisor-applied profile '{applied_profile}' for "
            f"{gpu_id} (runtime, via gpu_apply_cli)"
        )
        return True

    def change_vgpu_profile(self, gpu_id, new_profile):
        if not new_profile:
            return
        update_table_field("vgpus", gpu_id, "changing_to_profile", new_profile)
        pci_id = gpu_id.split("-")[-1]

        # Display-mode NVIDIA boards expose an HD-audio companion and no
        # SR-IOV VFs — only passthrough is feasible. Refuse vGPU/MIG
        # targets up front so the operator sees a clear error instead of
        # an opaque sysfs/mdev failure later. To unlock vGPU/MIG profiles,
        # flip the card to compute mode with NVIDIA's displaymodeselector
        # and reboot.
        pci_info_pre = self.info_nvidia.get(pci_id, {})
        if (
            new_profile != "passthrough"
            and pci_info_pre.get("companion_pci_bdfs")
            and pci_info_pre.get("sriov_totalvfs", 0) == 0
        ):
            logs.main.error(
                f"Cannot change {gpu_id} to profile {new_profile!r}: card "
                f"has an HD-audio companion and no SR-IOV VFs — only "
                f"'passthrough' is supported. Use displaymodeselector to "
                f"flip the card to compute mode if vGPU/MIG is required."
            )
            update_table_field("vgpus", gpu_id, "changing_to_profile", False)
            return False

        # Check if mdevs data exists for this PCI device and the new profile
        pci_mdevs = self.mdevs.get(pci_id, {})
        if not pci_mdevs.get(new_profile):
            if new_profile == "passthrough":
                # Lazily create passthrough mdevs entry if it doesn't exist yet
                pt_uuid = str(uuid.uuid4())
                pci_mdevs[new_profile] = {
                    pt_uuid: {
                        "type_id": "passthrough",
                        "pci_mdev_id": pci_id,
                        "created": False,
                        "domain_started": False,
                        "domain_reserved": False,
                    }
                }
                self.mdevs[pci_id] = pci_mdevs
                update_vgpu_uuids(gpu_id, pci_mdevs)
                logs.main.info(
                    f"Created lazy passthrough mdevs entry for {gpu_id} with uuid {pt_uuid}"
                )
            else:
                # Lazy-init pool for any profile defined in info.types — covers
                # MIG profiles (where create_uuids only seeds them on a fresh
                # discovery branch and a cached load skips it) and any vGPU
                # profile that was missed because discovery saw only the
                # subset offered by the then-bound driver. Without this, every
                # PT→MIG switch fails with "mdevs data not found" until the
                # operator forces a rediscovery.
                pci_info = self.info_nvidia.get(pci_id, {})
                d_type = (pci_info.get("types") or {}).get(new_profile)
                if d_type:
                    seed_info = {
                        "types": {new_profile: d_type},
                        "path": pci_info.get(
                            "path", f"/sys/bus/pci/devices/{pci_id.replace('_', ':')}"
                        ),
                        "sub_paths": pci_info.get("sub_paths", False),
                    }
                    seeded = self.create_uuids(seed_info)
                    new_pool = seeded.get(new_profile, {})
                    if new_pool:
                        pci_mdevs[new_profile] = new_pool
                        self.mdevs[pci_id] = pci_mdevs
                        update_vgpu_uuids(gpu_id, pci_mdevs)
                        logs.main.info(
                            f"Lazy-seeded mdevs pool for {gpu_id} profile "
                            f"{new_profile!r} ({len(new_pool)} uuids, "
                            f"mig={d_type.get('mig', False)})"
                        )
                    else:
                        logs.main.error(
                            f"Cannot change to profile {new_profile} for {gpu_id}: "
                            f"create_uuids returned no pool for type {d_type!r}"
                        )
                        update_table_field(
                            "vgpus", gpu_id, "changing_to_profile", False
                        )
                        return False
                else:
                    # A MIG-backed vGPU profile ("<slices>_<mem>Q", e.g. "1_24Q")
                    # is NOT in info.types while the card is in vGPU mode (its
                    # type only appears once MIG is enabled), and its mdev pool
                    # cannot be seeded before the GIs exist. So don't bail here:
                    # recognise it via the sibling "<slices>g.<mem>gb+gfx" GI
                    # (enumerated in every mode) and fall through to the CLI path,
                    # which enables MIG, carves the GIs and seeds the pool from the
                    # apply report.
                    _h, _u, _t = (new_profile or "").partition("_")
                    _gi = (pci_info.get("types") or {}).get(
                        f"{_h}g.{_t[:-1]}gb+gfx"
                    ) or {}
                    _mig_backed = (
                        bool(_u)
                        and _h.isdigit()
                        and _t[-1:] in ("A", "B", "C", "Q")
                        and _t[:-1].isdigit()
                        and _gi.get("mig")
                        and _gi.get("mig_profile_id") is not None
                    )
                    if not _mig_backed:
                        logs.main.error(
                            f"Cannot change to profile {new_profile} for {gpu_id}: "
                            f"profile not in info.types. GPU may need "
                            f"re-initialization or rediscovery."
                        )
                        update_table_field(
                            "vgpus",
                            gpu_id,
                            "last_apply_error",
                            f"profile {new_profile!r} is not among the card's "
                            "discovered types; it may need rediscovery",
                        )
                        update_table_field(
                            "vgpus", gpu_id, "changing_to_profile", False
                        )
                        return False
                    logs.main.info(
                        f"{new_profile} is a MIG-backed vGPU profile not yet in "
                        f"info.types; deferring pool seed to the MIG carve."
                    )

        pci_info = self.info_nvidia.get(pci_id, {})
        if not pci_info.get("path"):
            logs.main.error(
                f"Cannot change profile for {gpu_id}: no path info available. "
                f"GPU may need re-initialization."
            )
            update_table_field("vgpus", gpu_id, "changing_to_profile", False)
            return False

        old_profile = pci_info.get("vgpu_profile", None)
        if old_profile == new_profile and new_profile != "passthrough":
            # For MIG profiles, verify MIG is actually enabled before skipping.
            # On first boot the stored profile may be MIG but MIG mode was never
            # activated (discovery reports MIG capabilities even when disabled).
            new_is_mig = (
                pci_info.get("types", {}).get(new_profile, {}).get("mig", False)
            )
            if new_is_mig:
                pci_bdf = pci_info["path"].split("/")[-1]
                mig_check = execute_commands(
                    self.hostname,
                    [
                        f"nvidia-smi -i {pci_bdf} --query-gpu=mig.mode.current --format=csv,noheader"
                    ],
                    port=self.port,
                    timeout=10,
                )
                mig_current = mig_check[0].get("out", "").strip() if mig_check else ""
                if "Enabled" not in mig_current:
                    logs.main.info(
                        f"MIG profile {new_profile} selected but MIG is "
                        f"{mig_current!r} on {pci_bdf}, enabling MIG mode"
                    )
                    # Fall through to MIG transition below
                else:
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    return
            else:
                update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                return
        if old_profile == new_profile == "passthrough":
            report = self._apply_via_cli(
                gpu_id, pci_info, new_profile, deliberate=False
            )
            result = (report or {}).get("result")
            if result in ("applied", "noop"):
                self._ingest_cli_report(gpu_id, pci_id, new_profile, report)
                update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                update_table_field("vgpus", gpu_id, "last_apply_error", None)
                return None
            if result == "skipped_busy":
                reason = "card in use; passthrough was not re-applied"
                logs.main.error(f"Cannot re-apply passthrough on {gpu_id}: {reason}")
                update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                update_table_field("vgpus", gpu_id, "last_apply_error", reason)
                return False
        # For passthrough, always re-run driver binding even when old == new,
        # because driver state (vfio-pci) may not survive host/container restarts.
        if old_profile != new_profile or new_profile == "passthrough":
            remove_uuids = (
                get_all_mdev_uuids_from_profile(gpu_id, old_profile)
                if old_profile
                else []
            )
            # GET RUNNING MDEVS AND DOMAINS FROM HYPERVISOR
            d_mdevs_running = self.get_mdevs_with_domains()

            # Defensive quiesce: destroy any domain whose mdev belongs to
            # this PCI card, across *all* profiles. remove_uuids covers the
            # old profile; this loop catches orphan mdevs from prior
            # profiles or from a stale self.mdevs map. Keeps the card
            # empty before the driver swap and before the post-switch
            # pool rebuild. Skipped when old==new (passthrough re-run,
            # nothing to tear down).
            if old_profile != new_profile:
                card_uuids = set()
                for prof_map in pci_mdevs.values():
                    card_uuids.update(prof_map.keys())
                extra_domains = set()
                for running_uuid, info in d_mdevs_running.items():
                    if running_uuid in card_uuids and running_uuid not in remove_uuids:
                        vm_name = info.get("vm_name")
                        if isinstance(vm_name, str) and vm_name:
                            extra_domains.add(vm_name)
                if extra_domains:
                    pci_bdf_log = pci_info["path"].split("/")[-1]
                    logs.main.info(
                        f"Stopping {len(extra_domains)} desktop(s) on "
                        f"{pci_bdf_log} before switching "
                        f"{old_profile} -> {new_profile}: "
                        f"{sorted(extra_domains)}"
                    )
                    for domain_id in extra_domains:
                        try:
                            self.conn.lookupByName(domain_id).destroy()
                        except libvirt.libvirtError as e:
                            if "Domain not found" in str(e):
                                logs.main.info(f"domain {domain_id} already stopped.")
                            else:
                                logs.main.error(
                                    f"domain {domain_id} on {pci_bdf_log} "
                                    f"can not be destroyed before profile "
                                    f"switch: {e}"
                                )
                                update_table_field(
                                    "vgpus", gpu_id, "changing_to_profile", False
                                )
                                return False
                        except Exception as e:
                            logs.main.error(
                                f"domain {domain_id} on {pci_bdf_log} "
                                f"can not be destroyed before profile "
                                f"switch: {e}"
                            )
                            update_table_field(
                                "vgpus", gpu_id, "changing_to_profile", False
                            )
                            return False

            # Destroy any PCI passthrough domains using this GPU before driver swap
            if old_profile == "passthrough":
                pci_bdf = pci_info["path"].split("/")[-1]
                # Parse BDF (e.g. 0000:21:00.0) into hex components for XML matching
                bdf_parts = pci_bdf.replace(".", ":").split(":")
                target_domain = "0x" + bdf_parts[0]
                target_bus = "0x" + bdf_parts[1]
                target_slot = "0x" + bdf_parts[2]
                target_function = (
                    "0x" + bdf_parts[3].lstrip("0")
                    if bdf_parts[3].lstrip("0")
                    else "0x0"
                )
                try:
                    active_domains = self.conn.listAllDomains(
                        libvirt.VIR_CONNECT_LIST_DOMAINS_ACTIVE
                    )
                except libvirt.libvirtError as e:
                    logs.main.error(
                        f"Failed to list active domains for passthrough cleanup: {e}"
                    )
                    active_domains = []
                for dom in active_domains:
                    try:
                        xml_dict = xmltodict.parse(dom.XMLDesc())
                        hostdevs = (
                            xml_dict.get("domain", {})
                            .get("devices", {})
                            .get("hostdev", [])
                        )
                        if isinstance(hostdevs, dict):
                            hostdevs = [hostdevs]
                        for hd in hostdevs:
                            if hd.get("@type") != "pci":
                                continue
                            addr = hd.get("source", {}).get("address", {})
                            if (
                                addr.get("@domain") == target_domain
                                and addr.get("@bus") == target_bus
                                and addr.get("@slot") == target_slot
                                and addr.get("@function") == target_function
                            ):
                                domain_id = dom.name()
                                logs.main.info(
                                    f"Destroying passthrough domain {domain_id} "
                                    f"using GPU {pci_bdf} before profile switch"
                                )
                                dom.destroy()
                                break
                    except libvirt.libvirtError as e:
                        if "Domain not found" in str(e):
                            logs.main.info(
                                f"Passthrough domain {dom.name()} already stopped."
                            )
                        else:
                            logs.main.error(
                                f"Failed to destroy passthrough domain {dom.name()}: {e}"
                            )
                            update_table_field(
                                "vgpus", gpu_id, "changing_to_profile", False
                            )
                            return False
                    except Exception as e:
                        logs.main.error(
                            f"Error checking domain {dom.name()} for passthrough GPU: {e}"
                        )

            for mdev_uuid in remove_uuids:
                if mdev_uuid in d_mdevs_running.keys():
                    if type(d_mdevs_running[mdev_uuid].get("vm_name", False)) is str:
                        domain_id = d_mdevs_running[mdev_uuid].get("vm_name")
                        if len(domain_id) > 0:
                            try:
                                domain_handler = self.conn.lookupByName(domain_id)
                                domain_handler.destroy()
                            except libvirt.libvirtError as e:
                                if "Domain not found" in str(e):
                                    logs.main.info(
                                        f"domain {domain_id} not found, likely already stopped."
                                    )
                                else:
                                    logs.main.error(
                                        f"domain {domain_id} running can not be destroyed with exception: {e}"
                                    )
                                    update_table_field(
                                        "vgpus", gpu_id, "changing_to_profile", False
                                    )
                                    return False
                            except Exception as e:
                                logs.main.error(
                                    f"domain {domain_id} running can not be destroyed to change gpu profile with exception: {e}"
                                )
                                update_table_field(
                                    "vgpus", gpu_id, "changing_to_profile", False
                                )
                                return False

            # REMOVE OLD UUIDS
            cmds_remove_uuids = [
                f"echo 1 > /sys/bus/mdev/devices/{uuid_remove}/remove"
                for uuid_remove in remove_uuids
                if uuid_remove in d_mdevs_running.keys()
            ]
            uuids_that_not_are_running = [
                uuid_remove
                for uuid_remove in remove_uuids
                if uuid_remove not in d_mdevs_running.keys()
            ]

            old_profile_mdevs = pci_mdevs.get(old_profile, {})

            if len(cmds_remove_uuids) > 0:
                array_out_err = execute_commands(
                    self.hostname, cmds_remove_uuids, port=self.port
                )
                for i, uuid_remove in enumerate(remove_uuids):
                    if len(array_out_err[i]["err"]) == 0:
                        logs.main.info(
                            f"removed uid {uuid_remove} for gpu_id: {gpu_id} ok"
                        )
                        update_vgpu_created(
                            gpu_id, old_profile, uuid_remove, created=False
                        )
                        if uuid_remove in old_profile_mdevs:
                            old_profile_mdevs[uuid_remove]["created"] = False

            for uuid_not_running in uuids_that_not_are_running:
                logs.main.info(
                    f"removed uid {uuid_not_running} for gpu_id: {gpu_id} ok"
                )
                update_vgpu_created(
                    gpu_id, old_profile, uuid_not_running, created=False
                )
                if uuid_not_running in old_profile_mdevs:
                    old_profile_mdevs[uuid_not_running]["created"] = False

            # Hypervisor-owned mechanism: the host applies the profile itself
            # (the SAME gpu_apply code used at registration), invoked over SSH,
            # instead of the engine building the host-command sequences below.
            # Domains were already quiesced and the old mdevs removed above, so
            # the CLI applies the new profile on a clean card and reports the
            # resulting pool, which we ingest. Any invocation/parse failure (None)
            # falls through to the inline path; a reported apply error finalizes
            # as a failure (the reconcile retries next cycle).
            # Check if either profile is MIG — route to MIG transition handler
            old_is_mig = (
                pci_info.get("types", {}).get(old_profile, {}).get("mig", False)
                if old_profile
                else False
            )
            types = pci_info.get("types", {})
            new_is_mig = types.get(new_profile, {}).get("mig", False)

            # Runtime changes go through the hypervisor CLI -- including MIG. A
            # MIG-disabled card lists nothing in `nvidia-smi mig -lgip`, so the
            # CLI's read-only descriptor carries no mig_profiles; we plumb the
            # durable GPU-instance id from info.types so the CLI can seed it. A
            # MIG->non-MIG teardown needs no id (apply_target tears MIG down off
            # the live mig.mode readback), so only the target side needs one.
            # When the target is MIG but the id can't be resolved, fall back to
            # the proven inline MIG path instead of routing a half-known change.
            mig_profile_id = (
                types.get(new_profile, {}).get("mig_profile_id") if new_is_mig else None
            )
            mig_count = types.get(new_profile, {}).get("mig_count") or types.get(
                new_profile, {}
            ).get("max")

            # A MIG-backed vGPU profile ("<slices>_<mem>Q", e.g. "1_24Q") is only
            # enumerable in info.types while the card is ALREADY in MIG mode; in
            # vGPU/passthrough mode the type is absent, so the lookups above miss
            # it and the carve would wrongly take the plain vGPU path (then fail to
            # resolve the type). Derive the MIG metadata from the sibling graphics
            # GPU-instance profile ("<slices>g.<mem>gb+gfx"), which IS enumerated
            # in every mode, so the carve routes to the MIG-backed vGPU sequence
            # (build_mig_vgpu_carve_cmds) with the correct +gfx GI id and slice
            # count -- the sequence validated by hand on RTX PRO 6000 Blackwell.
            if not new_is_mig and new_profile and "_" in new_profile:
                _head, _, _tail = new_profile.partition("_")
                if (
                    _head.isdigit()
                    and _tail[-1:] in ("A", "B", "C", "Q")
                    and _tail[:-1].isdigit()
                ):
                    _gi = types.get(f"{_head}g.{_tail[:-1]}gb+gfx") or {}
                    if _gi.get("mig") and _gi.get("mig_profile_id") is not None:
                        new_is_mig = True
                        mig_profile_id = _gi["mig_profile_id"]
                        mig_count = _gi.get("mig_count") or _gi.get("max") or mig_count
            mig_cli_ok = (not new_is_mig) or (mig_profile_id is not None)
            if mig_cli_ok:
                report = self._apply_via_cli(
                    gpu_id, pci_info, new_profile, mig_profile_id, mig_count
                )
                # The first apply triggers the vfio-pci -> nvidia rebind and can
                # return before it settles; the framework exposes nothing to wait on.
                _retries = 0
                while (
                    pci_info.get("framework") == "vfio_variant"
                    and _retries < GPU_VFIO_APPLY_RETRIES
                    and (
                        report is None
                        or report.get("result")
                        not in ("applied", "noop", "teardown_blocked")
                    )
                ):
                    _retries += 1
                    time.sleep(GPU_VFIO_APPLY_RETRY_WAIT)
                    logs.main.warning(
                        f"gpu_apply_cli retry {_retries}/{GPU_VFIO_APPLY_RETRIES} "
                        f"for vfio card {gpu_id} -> {new_profile}: the driver "
                        "rebind may still be settling"
                    )
                    report = self._apply_via_cli(
                        gpu_id, pci_info, new_profile, mig_profile_id, mig_count
                    )
                if report is not None and report.get("result") in ("applied", "noop"):
                    self._ingest_cli_report(gpu_id, pci_id, new_profile, report)
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    update_table_field("vgpus", gpu_id, "last_apply_error", None)
                    return None
                if report is not None and report.get("result") == "teardown_blocked":
                    # A live qemu still holds the card and could not be cleared.
                    # NEVER fall back to a forced inline teardown -- unbinding an
                    # in-use vfio device wedges the PF in uninterruptible D-state.
                    # Abort cleanly: the card keeps its current profile and the
                    # operator sees why (retry once the holder releases).
                    reason = report.get("error") or "card in use"
                    logs.main.error(
                        f"gpu_apply_cli teardown_blocked for {gpu_id} -> "
                        f"{new_profile}: {reason}; aborting profile change"
                    )
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    update_table_field("vgpus", gpu_id, "last_apply_error", reason)
                    return False
                # None (invocation/parse failure) or a non-clean result
                # (error/skipped_busy/skipped_advisory) -> fall back to the proven
                # inline apply, which re-attempts from the live state, instead of
                # failing the force outright.
                logs.main.warning(
                    f"gpu_apply_cli did not cleanly apply {gpu_id} "
                    f"(result={report.get('result') if report else None}); "
                    "falling back to the engine inline apply"
                )

            # vfio_variant cards have NO mdev sysfs layer: the inline apply below
            # (mdev_supported_types/.../create) cannot work on them. The local
            # gpu_apply CLI is the ONLY correct vfio apply mechanism, so if it did
            # not cleanly apply, fail cleanly here instead of attempting a
            # meaningless (and confusingly-failing) mdev create on a vfio card.
            if pci_info.get("framework") == "vfio_variant":
                reason = (
                    "vfio_variant card: gpu_apply_cli did not cleanly apply and "
                    "there is no inline mdev fallback for the vendor VFIO framework"
                )
                logs.main.error(
                    f"gpu_apply_cli fallback unavailable for vfio card {gpu_id} "
                    f"-> {new_profile}: {reason}"
                )
                update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                update_table_field("vgpus", gpu_id, "last_apply_error", reason)
                return False

            if old_is_mig or new_is_mig:
                result = self._execute_mig_transition(
                    gpu_id, pci_id, pci_info, old_profile, new_profile
                )
                if not result:
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    return False
                # MIG → passthrough still needs the nvidia → vfio-pci rebind
                # below; only finalize-and-return for the other MIG paths
                # where the card stays on the nvidia driver.
                if not (old_is_mig and new_profile == "passthrough"):
                    new_profile_mdevs = pci_mdevs.get(new_profile, {})
                    for uuid_create in new_profile_mdevs:
                        update_vgpu_created(
                            gpu_id, new_profile, uuid_create, created=True
                        )
                        new_profile_mdevs[uuid_create]["created"] = True
                    self.info_nvidia[pci_id]["vgpu_profile"] = new_profile
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    update_table_field("vgpus", gpu_id, "vgpu_profile", new_profile)
                    return

            # DRIVER BINDING: swap between nvidia and vfio-pci for passthrough
            pci_bdf = pci_info["path"].split("/")[-1]
            sriov_totalvfs = pci_info.get("sriov_totalvfs", 0)
            sriov_numvfs = pci_info.get("sriov_numvfs", 0)

            if new_profile == "passthrough":
                logs.main.info(
                    f"Switching GPU {pci_bdf} to vfio-pci for passthrough "
                    f"(sriov_totalvfs={sriov_totalvfs}, "
                    f"sriov_numvfs={sriov_numvfs})"
                )
                # Command strings live in the shared builder so the hypervisor
                # can run the identical sequence locally at registration.
                cmds_driver = build_vfio_bind_cmds(
                    pci_bdf, sriov_totalvfs, sriov_numvfs
                )
                execute_commands(
                    self.hostname, _flock_batch(cmds_driver), port=self.port, timeout=60
                )

                # Verify vfio-pci actually bound
                verify_cmd = [f"readlink /sys/bus/pci/devices/{pci_bdf}/driver"]
                result = execute_commands(self.hostname, verify_cmd, port=self.port)
                driver_path = result[0].get("out", "").strip()
                if "vfio-pci" not in driver_path:
                    logs.main.error(
                        f"Failed to bind vfio-pci to {pci_bdf}: "
                        f"driver is {driver_path}"
                    )
                    update_table_field("vgpus", gpu_id, "changing_to_profile", False)
                    return False

                # Ensure /dev/vfio/<group> exists inside the container.
                # The bind mount /dev/vfio:/dev/vfio may not see new device
                # nodes created by the kernel on the host's devtmpfs after
                # container start, so we create them manually with mknod.
                cmds_vfio = build_vfio_group_mknod_cmds(pci_bdf)
                execute_commands(self.hostname, cmds_vfio, port=self.port)

                # Bind any HD-audio companion in the same IOMMU group to
                # vfio-pci too. Display-mode NVIDIA boards expose .1 audio
                # that VFIO requires bound (or unbound from a host driver)
                # before it will open the group; today's leak is the audio
                # function staying on snd_hda_intel. Generic unbind covers
                # snd_hda_intel, driverless, or already-vfio-pci.
                for cbdf in pci_info.get("companion_pci_bdfs", []):
                    cmds_companion = build_companion_bind_cmds(cbdf)
                    execute_commands(
                        self.hostname, cmds_companion, port=self.port, timeout=30
                    )
                    verify_companion = execute_commands(
                        self.hostname,
                        [f"readlink /sys/bus/pci/devices/{cbdf}/driver"],
                        port=self.port,
                    )
                    companion_driver = verify_companion[0].get("out", "").strip()
                    if "vfio-pci" not in companion_driver:
                        logs.main.warning(
                            f"Companion {cbdf} did not bind to vfio-pci "
                            f"(driver now: {companion_driver!r}); guest may "
                            f"start without its audio function or VFIO may "
                            f"refuse the IOMMU group."
                        )
                    else:
                        logs.main.info(
                            f"Companion {cbdf} bound to vfio-pci alongside {pci_bdf}"
                        )
            elif old_profile == "passthrough":
                logs.main.info(
                    f"Switching GPU {pci_bdf} from vfio-pci back to nvidia "
                    f"(sriov_totalvfs={sriov_totalvfs})"
                )
                cmds_driver = build_vfio_unbind_cmds(pci_bdf, sriov_totalvfs)
                execute_commands(
                    self.hostname, _flock_batch(cmds_driver), port=self.port, timeout=60
                )

                # Release HD-audio companions from vfio-pci so the host audio
                # driver (snd_hda_intel or whatever modaliases to the device)
                # can re-bind. Mirrors the new_profile=="passthrough" branch.
                for cbdf in pci_info.get("companion_pci_bdfs", []):
                    cmds_companion = build_companion_release_cmds(cbdf)
                    execute_commands(
                        self.hostname, cmds_companion, port=self.port, timeout=30
                    )
                    logs.main.info(
                        f"Companion {cbdf} released from vfio-pci for {pci_bdf}"
                    )

            # Right-size the target profile's mdev map to what the driver
            # can actually host. Must run *before* we read the pool and
            # build create commands below, so the sysfs writes match the
            # DB truth. Safe here because the card is quiesced: all
            # guests on the old profile (plus any stragglers on other
            # profiles of this PF) were just destroyed above.
            if old_profile != new_profile:
                self._rightsize_profile_pool(gpu_id, pci_id, new_profile)

            # CREATE NEW UUIDS
            create_uuids = get_all_mdev_uuids_from_profile(gpu_id, new_profile)

            base_path = pci_info["path"]
            sub_paths = pci_info.get("sub_paths", False)
            cmds = []
            uuids_create = []
            new_profile_mdevs = pci_mdevs[new_profile]
            for uuid_create, d_uuid in new_profile_mdevs.items():
                type_id = d_uuid.get("type_id")
                if not type_id:
                    log.warning(
                        f"mdev {uuid_create} in {gpu_id}/{new_profile} missing type_id, "
                        f"defaulting to 'passthrough'"
                    )
                    type_id = "passthrough"
                    new_profile_mdevs[uuid_create]["type_id"] = type_id
                if type_id == "passthrough":
                    # PCI passthrough: no mdev to create
                    update_vgpu_created(gpu_id, new_profile, uuid_create, created=True)
                    new_profile_mdevs[uuid_create]["created"] = True
                    continue
                if uuid_create not in d_mdevs_running.keys():
                    uuids_create.append(uuid_create)
                    if sub_paths is False:
                        path = base_path
                    else:
                        path = [
                            i for i in sub_paths if i.find(d_uuid["pci_mdev_id"]) > 0
                        ][0]
                    path = shlex.quote(path)
                    full_path = shlex.quote(
                        f"{path}/mdev_supported_types/{type_id}/create"
                    )
                    cmds.append(f"echo {uuid_create} > {full_path}")
                else:
                    update_vgpu_created(gpu_id, new_profile, uuid_create, created=True)
                    new_profile_mdevs[uuid_create]["created"] = True

            if len(cmds) > 0:
                array_out_err = execute_commands(self.hostname, cmds, port=self.port)
                for i, uuid_create in enumerate(uuids_create):
                    if len(array_out_err[i]["err"]) == 0:
                        logs.main.info(
                            f"added uid {uuid_create} for gpu_id {gpu_id} with profile {new_profile}"
                        )
                        update_vgpu_created(
                            gpu_id, new_profile, uuid_create, created=True
                        )
                        new_profile_mdevs[uuid_create]["created"] = True

            self.info_nvidia[pci_id]["vgpu_profile"] = new_profile
            update_table_field("vgpus", gpu_id, "changing_to_profile", False)
            update_table_field("vgpus", gpu_id, "vgpu_profile", new_profile)

    def init_nvidia(self):
        """Surface GPU discovery warnings/notes for this hypervisor.

        The hypervisor owns its GPU profiles and mdev pool (applied locally and
        reported to the API, ingested into the DB), so the engine does no mdev
        reconcile/create at startup. This only collects the discovery
        warnings/notes for admin visibility.
        """
        logs.workers.info(f"[{self.id_hyp_rethink}] Starting NVIDIA initialization...")
        start_time = time.time()

        # Collect GPU warnings/notes from discovery data for admin visibility.
        self._gpu_warnings = []
        self._gpu_notes = []
        try:
            if self.hypervisor:
                nvidia_gpus = self.hypervisor.get("nvidia_gpus", [])
                if isinstance(nvidia_gpus, str):
                    import json

                    nvidia_gpus = json.loads(nvidia_gpus)
                for gpu in nvidia_gpus:
                    for w in gpu.get("warnings", []):
                        self._gpu_warnings.append(
                            f"GPU {gpu.get('pci_bus_id', '?')}: {w}"
                        )
                    for n in gpu.get("notes", []):
                        self._gpu_notes.append(f"GPU {gpu.get('pci_bus_id', '?')}: {n}")
                self._gpu_warnings.extend(
                    gpu_hugepages_warnings(
                        nvidia_gpu_numa_nodes(self.hypervisor.get("pci_devices")),
                        self.hypervisor.get("hugepages_info"),
                    )
                )
        except Exception:
            pass

        # The hypervisor (driven by the API's compute_gpu_targets at
        # registration) owns each card's profile AND its mdev pool, and reports
        # both -- ingested into the DB and loaded into the in-memory pool by
        # load_info_from_db BEFORE this runs. The engine does NOTHING about GPUs
        # at startup: its only GPU jobs are runtime force-profile changes and
        # scheduled-planning transitions (both over SSH via change_vgpu_profile).
        logs.workers.info(
            f"[{self.id_hyp_rethink}] engine skips NVIDIA mdev reconcile/create "
            f"at startup; the hypervisor+API own the GPU profile and pool."
        )

        # Write accumulated GPU notes (non-fault, informational) to DB.
        try:
            update_table_field(
                "hypervisors",
                self.id_hyp_rethink,
                "gpu_notes",
                getattr(self, "_gpu_notes", []),
                merge_dict=False,
            )
        except Exception:
            pass

        # Write accumulated GPU warnings to DB for admin visibility
        try:
            warnings = getattr(self, "_gpu_warnings", [])
            update_table_field(
                "hypervisors",
                self.id_hyp_rethink,
                "gpu_warnings",
                warnings,
                merge_dict=False,
            )
            if warnings:
                logs.workers.warning(
                    f"[{self.id_hyp_rethink}] GPU warnings stored: {len(warnings)}"
                )
        except Exception:
            pass

        logs.workers.info(
            f"[{self.id_hyp_rethink}] NVIDIA initialization completed in {time.time() - start_time:.2f}s"
        )

    def get_storage_used(self):
        for i in range(MAX_GET_KVM_RETRIES):
            try:
                mountpoints = []
                d = exec_remote_cmd(
                    'df -h | awk \'{if ($1 != "Filesystem") print $6 " " $5}\'',
                    self.hostname,
                    username=self.user,
                    port=self.port,
                )
                mroot = d["out"].decode("utf-8")
                for mount in mroot.split("\n"):
                    line = mount.split(" ")
                    if line[0] == "/" or line[0].startswith("/isard"):
                        mountpoints.append(
                            {
                                "mount": line[0],
                                "usage": int(line[1].split("%")[0]),
                            }
                        )
                return mountpoints
            except Exception as e:
                # logs.exception_id.debug("0036")
                log.error(
                    "Exception while executing remote command in hypervisor to check disk usage: {}".format(
                        e
                    )
                )
                log.error(
                    f"Ssh launch command attempt fail: {i+1}/{MAX_GET_KVM_RETRIES}. Retry in one second."
                )
            time.sleep(1)

        log.error(
            f"remote ssh command in hypervisor {self.hostname} fail with {MAX_GET_KVM_RETRIES} retries"
        )
        return False

    def get_hyp_info(self, nvidia_enabled=False):
        libvirt_version = str(self.conn.getLibVersion())
        self.info["libvirt_version"] = "{}.{}.{}".format(
            int(libvirt_version[-9:-6]),
            int(libvirt_version[-6:-3]),
            int(libvirt_version[-3:]),
        )

        try:
            qemu_version = str(self.conn.getVersion())
            self.info["qemu_version"] = "{}.{}.{}".format(
                int(qemu_version[-9:-6]),
                int(qemu_version[-6:-3]),
                int(qemu_version[-3:]),
            )
        except libvirt.libvirtError as e:
            logs.workers.error(
                f"Exception when get qemu_version in hyp {self.id_hyp_rethink}: {e}"
            )
            self.info["qemu_version"] = "0.0.0"

        inf = self.conn.getInfo()
        self.info["arch"] = inf[0]
        self.info["memory_in_MB"] = inf[1]
        self.info["cpu_threads"] = inf[2]
        self.info["cpu_mhz"] = inf[3]
        self.info["numa_nodes"] = inf[4]
        self.info["cpu_cores"] = inf[6]
        self.info["threads_x_core"] = inf[7]
        xml = self.conn.getSysinfo()
        parser = etree.XMLParser(remove_blank_text=True)
        tree = etree.parse(StringIO(xml), parser)

        try:
            # One <processor> block per populated physical socket. libvirt's
            # getInfo() reports sockets-per-NUMA-node (often 1) which
            # undercounts multi-socket hosts, so use the SMBIOS count as the
            # authoritative physical socket number.
            processors = tree.xpath("/sysinfo/processor")
            if processors:
                self.info["cpu_sockets"] = len(processors)

            if tree.xpath('/sysinfo/processor/entry[@name="socket_destination"]'):
                self.info["cpu_model"] = tree.xpath(
                    '/sysinfo/processor/entry[@name="socket_destination"]'
                )[0].text

            if tree.xpath('/sysinfo/system/entry[@name="manufacturer"]'):
                self.info["motherboard_manufacturer"] = tree.xpath(
                    '/sysinfo/system/entry[@name="manufacturer"]'
                )[0].text

            if tree.xpath('/sysinfo/system/entry[@name="product"]'):
                self.info["motherboard_model"] = tree.xpath(
                    '/sysinfo/system/entry[@name="product"]'
                )[0].text

            if tree.xpath("/sysinfo/memory_device"):
                self.info["memory_banks"] = len(tree.xpath("/sysinfo/memory_device"))
                self.info["memory_type"] = tree.xpath(
                    '/sysinfo/memory_device/entry[@name="type"]'
                )[0].text
                try:
                    self.info["memory_speed"] = tree.xpath(
                        '/sysinfo/memory_device/entry[@name="speed"]'
                    )[0].text
                except:
                    self.info["memory_speed"] = "0"

        except Exception as e:
            logs.exception_id.debug("0031")
            log.error(
                "Exception when extract information with libvirt from hypervisor {}: {}".format(
                    self.hostname, e
                )
            )
            log.error("Traceback: {}".format(traceback.format_exc()))

        xml = self.conn.getCapabilities()
        parser = etree.XMLParser(remove_blank_text=True)
        tree = etree.parse(StringIO(xml), parser)

        if tree.xpath("/capabilities/host/cpu/model"):
            self.info["cpu_model_type"] = tree.xpath("/capabilities/host/cpu/model")[
                0
            ].text

        if tree.xpath(
            '/capabilities/guest/arch/domain[@type="kvm"]/machine[@canonical]'
        ):
            self.info["kvm_type_machine_canonical"] = tree.xpath(
                '/capabilities/guest/arch/domain[@type="kvm"]/machine[@canonical]'
            )[0].get("canonical")

        # intel virtualization => cpu feature vmx
        #   amd virtualization => cpu feature svm
        # libvirt only emits host <feature> elements that DEVIATE from the
        # named <model> baseline. On AMD hosts svm is part of the EPYC/Opteron
        # model baselines, so no explicit <feature name="svm"/> is present and
        # the feature check alone leaves AMD hypervisors blank in the admin
        # "Virt" column. Fall back to the always-present host CPU <vendor>
        # (Intel => vmx, AMD => svm) when neither explicit feature is found.
        if tree.xpath('/capabilities/host/cpu/feature[@name="vmx"]'):
            self.info["virtualization_capabilities"] = "vmx"
        elif tree.xpath('/capabilities/host/cpu/feature[@name="svm"]'):
            self.info["virtualization_capabilities"] = "svm"
        else:
            cpu_vendor = tree.xpath("/capabilities/host/cpu/vendor/text()")
            cpu_vendor = cpu_vendor[0] if cpu_vendor else ""
            if cpu_vendor == "Intel":
                self.info["virtualization_capabilities"] = "vmx"
            elif cpu_vendor == "AMD":
                self.info["virtualization_capabilities"] = "svm"
            else:
                self.info["virtualization_capabilities"] = False

        # read cpu model names
        self.info["cpu_models"] = self.conn.getCPUModelNames("x86_64")

        # read_gpu
        if nvidia_enabled:
            self.get_nvidia_capabilities()

        # Nested virtualization is reported by the hypervisor container at
        # registration (admin_hypervisor_create) — see
        # docker/hypervisor/src/isardvdi_hypervisor/setup.py:_detect_nested_virtualization.
        # Re-fetch the row here so a hypervisor that toggled the kvm_*.nested
        # module parameter and re-registered shows up correctly without
        # restarting the engine worker.
        hyper_record = get_hypervisor(self.id_hyp_rethink)
        self.info["nested"] = bool(
            hyper_record.get("nested") if hyper_record else False
        )

    def get_hyp_video_status(self):
        return get_hypervisor_video_status(
            self.html5_host,
            self.html5_port,
            self.static_host,
            self.spice_host,
            self.spice_proxy_host,
            self.spice_proxy_port,
        )

    @staticmethod
    def _parse_free_pages(free_pages, page_sizes, num_cells):
        """Parse getFreePages result regardless of libvirt-python format.

        Handles:
          - flat list [count, ...] (len = num_reported_cells * len(page_sizes))
          - list of dicts [{page_size_kb: count}, ...]
          - dict of dicts {cell_idx: {page_size_kb: count}, ...}
        """
        total_free_kb = 0
        if isinstance(free_pages, dict):
            for _cell_idx, sizes in free_pages.items():
                for page_size_kb, free_count in sizes.items():
                    total_free_kb += free_count * page_size_kb
            reported_cells = len(free_pages)
        elif isinstance(free_pages, list):
            if len(free_pages) > 0 and isinstance(free_pages[0], dict):
                for cell_dict in free_pages:
                    for page_size_kb, free_count in cell_dict.items():
                        total_free_kb += free_count * page_size_kb
                reported_cells = len(free_pages)
            else:
                idx = 0
                for _cell in range(num_cells):
                    for page_size_kb in page_sizes:
                        if idx < len(free_pages):
                            total_free_kb += free_pages[idx] * page_size_kb
                            idx += 1
                reported_cells = len(free_pages) // len(page_sizes) if page_sizes else 0
        else:
            return 0

        if 0 < reported_cells < num_cells:
            total_free_kb = total_free_kb * num_cells // reported_cells

        return total_free_kb

    def _get_hugepages_free_from_sysfs(self, hugepages_total_1g, hugepages_total_2m):
        """Read hugepages free counts from sysfs via SSH.

        Uses per-size sysfs files instead of /proc/meminfo because the latter
        only reports the default hugepage size and silently ignores others.

        Reads per-NUMA free counts when ``numa_topology`` is available in the
        hypervisor record, deriving the global total from the per-node sum.
        Falls back to global-only reads when per-NUMA data is unavailable.

        Returns:
            tuple: ``(total_free_kb, numa_free_kb, total_live_kb)`` where
                ``numa_free_kb`` is a dict ``{"0": kb, "1": kb, ...}`` or ``{}``
                if per-NUMA data is unavailable, and ``total_live_kb`` is the
                live ``nr_hugepages`` total (KB) read in the same pass. Returns
                ``(None, {}, None)`` on any failure so the caller can fall back
                to libvirt ``getFreePages``.
        """
        numa_topo = self.hypervisor.get("numa_topology", {}) if self.hypervisor else {}
        node_ids = sorted((numa_topo.get("nodes") or {}).keys())

        sizes_kb = []
        if hugepages_total_1g > 0:
            sizes_kb.append(1048576)
        if hugepages_total_2m > 0:
            sizes_kb.append(2048)
        if not sizes_kb:
            return None, {}, None

        # Try per-NUMA reads first (one SSH command for all nodes and sizes).
        # Read free_hugepages AND nr_hugepages per node/size so the caller gets
        # a live total (nr) alongside free, all in a single round-trip.
        if len(node_ids) > 1:
            cmd_parts = []
            for node_id in node_ids:
                for size_kb in sizes_kb:
                    base = (
                        f"/sys/devices/system/node/node{node_id}"
                        f"/hugepages/hugepages-{size_kb}kB"
                    )
                    cmd_parts.append(f"cat {base}/free_hugepages")
                    cmd_parts.append(f"cat {base}/nr_hugepages")
            cmd = " && echo '---' && ".join(cmd_parts)
            try:
                result = exec_remote_cmd(
                    cmd,
                    self.hostname,
                    username=self.user,
                    port=self.port,
                    timeout=5,
                )
                if not result["err"]:
                    out = result["out"].decode("utf-8", errors="replace").strip()
                    parts = [p.strip() for p in out.split("---")]
                    expected = len(node_ids) * len(sizes_kb) * 2
                    if len(parts) == expected:
                        numa_free_kb = {}
                        total_free_kb = 0
                        total_live_kb = 0
                        idx = 0
                        for node_id in node_ids:
                            node_free = 0
                            for size_kb in sizes_kb:
                                node_free += int(parts[idx]) * size_kb
                                total_live_kb += int(parts[idx + 1]) * size_kb
                                idx += 2
                            numa_free_kb[node_id] = node_free
                            total_free_kb += node_free
                        return total_free_kb, numa_free_kb, total_live_kb
            except (SSHTimeoutError, Exception) as e:
                log.debug(f"[{self.id_hyp_rethink}] per-NUMA sysfs read failed: {e}")

        # Fallback: global-only reads (single NUMA cell or per-NUMA failed)
        cmd_parts = []
        for size_kb in sizes_kb:
            base = f"/sys/kernel/mm/hugepages/hugepages-{size_kb}kB"
            cmd_parts.append(f"cat {base}/free_hugepages")
            cmd_parts.append(f"cat {base}/nr_hugepages")
        cmd = " && echo '---' && ".join(cmd_parts)
        try:
            result = exec_remote_cmd(
                cmd,
                self.hostname,
                username=self.user,
                port=self.port,
                timeout=5,
            )
            if result["err"]:
                return None, {}, None

            out = result["out"].decode("utf-8", errors="replace").strip()
            parts = [p.strip() for p in out.split("---")]
            if len(parts) != len(sizes_kb) * 2:
                return None, {}, None

            total_free_kb = 0
            total_live_kb = 0
            for i, size_kb in enumerate(sizes_kb):
                total_free_kb += int(parts[2 * i]) * size_kb
                total_live_kb += int(parts[2 * i + 1]) * size_kb
            return total_free_kb, {}, total_live_kb
        except (SSHTimeoutError, Exception) as e:
            log.debug(f"[{self.id_hyp_rethink}] sysfs hugepages read failed: {e}")
            return None, {}, None

    def _get_hugepages_stats(self):
        """Return ``(total_kb, free_kb, numa_free_kb)``.

        ``numa_free_kb`` is ``{"0": kb, "1": kb, ...}`` when per-NUMA data
        is available, ``{}`` otherwise.
        """
        hugepages_info = (
            self.hypervisor.get("hugepages_info", {}) if self.hypervisor else {}
        )
        hugepages_total_1g = hugepages_info.get("1G", {}).get("total", 0)
        hugepages_total_2m = hugepages_info.get("2M", {}).get("total", 0)
        hugepages_total_kb = hugepages_total_1g * 1048576 + hugepages_total_2m * 2048
        if hugepages_total_kb == 0:
            return 0, 0, {}

        # Primary: read from kernel sysfs via SSH (authoritative, handles all
        # page sizes, supports per-NUMA accounting).
        hugepages_free_kb, numa_free_kb, live_total_kb = (
            self._get_hugepages_free_from_sysfs(hugepages_total_1g, hugepages_total_2m)
        )
        if hugepages_free_kb is not None:
            # Prefer the live total (nr_hugepages from sysfs) over the stored
            # registration value: a pool drained at runtime must report 0
            # total, not the stale figure captured at hypervisor registration.
            total_kb = (
                live_total_kb if live_total_kb is not None else hugepages_total_kb
            )
            return (
                total_kb,
                min(hugepages_free_kb, total_kb),
                numa_free_kb,
            )

        # Fallback: libvirt getFreePages with dict-collision detection.
        # libvirt sometimes reports duplicate cell IDs on the host capability
        # XML, which makes ``getFreePages`` return fewer dict keys than there
        # are NUMA nodes; retry with a single-cell query in that case.
        hugepages_free_kb = 0
        try:
            page_sizes = []
            if hugepages_total_1g > 0:
                page_sizes.append(1048576)
            if hugepages_total_2m > 0:
                page_sizes.append(2048)
            num_cells = self.conn.getInfo()[4]
            free_pages = self.conn.getFreePages(page_sizes, 0, num_cells)

            if isinstance(free_pages, dict) and len(free_pages) < num_cells:
                log.warning(
                    f"[{self.id_hyp_rethink}] getFreePages returned "
                    f"{len(free_pages)} cells but expected {num_cells} "
                    f"(libvirt duplicate cell ID bug), using single-cell query"
                )
                free_pages = self.conn.getFreePages(page_sizes, 0, 1)
                num_cells = 1

            hugepages_free_kb = self._parse_free_pages(
                free_pages, page_sizes, num_cells
            )
        except Exception as e:
            log.warning(
                f"[{self.id_hyp_rethink}] getFreePages failed, assuming all hugepages free: {e}"
            )
            hugepages_free_kb = hugepages_total_kb

        return hugepages_total_kb, min(hugepages_free_kb, hugepages_total_kb), {}

    def _get_guests_memory_kb(self):
        """Configured memory (KiB) of every running guest, or None."""
        try:
            # maxMemory() reads the definition; balloon stats would wait on each qemu monitor
            return sum(
                int(dom.maxMemory() or 0)
                for dom in self.conn.listAllDomains(
                    libvirt.VIR_CONNECT_LIST_DOMAINS_ACTIVE
                )
            )
        except Exception as e:
            log.warning(
                f"hyp {self.id_hyp_rethink}: guests memory not read from libvirt: {e}"
            )
            return None

    def get_system_stats(self):
        try:
            start = time.time()
            memory = self.conn.getMemoryStats(-1)
            cpu = self.conn.getCPUStats(-1)
            hugepages_total_kb, hugepages_free_kb, numa_hp_free = (
                self._get_hugepages_stats()
            )
            hyp_stats.set_stats(
                self.id_hyp_rethink,
                memory,
                cpu,
                hugepages_total_kb,
                hugepages_free_kb,
                numa_hp_free,
                guests_kb=self._get_guests_memory_kb(),
            )
            self.stats = {
                "mem_stats": hyp_stats.get_stats(self.id_hyp_rethink)["memory"],
                "mem_stats_1min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=1)[
                    "memory"
                ],
                "mem_stats_5min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=5)[
                    "memory"
                ],
                "mem_stats_15min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=15)[
                    "memory"
                ],
                "cpu_current": hyp_stats.get_stats(self.id_hyp_rethink)["cpu"],
                "cpu_1min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=1)["cpu"],
                "cpu_5min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=5)["cpu"],
                "cpu_15min": hyp_stats.get_stats(self.id_hyp_rethink, minutes=15)[
                    "cpu"
                ],
                "time": round(time.time() - start, 3),
            }

        except Exception as e:
            log.error(
                "hyp {} with id fail in get stats from libvirt".format(
                    self.id_hyp_rethink
                )
            )
            # Signal connection failure for socket-related errors so worker can reconnect
            if "client socket is closed" in str(e):
                self.connected = False
                raise

    def get_nvidia_available_instances_of_type(self, vgpu_id):
        self.get_nvidia_capabilities(only_get_availables=True)
        d_available = {}
        for pci_id, info_nvidia in self.info["nvidia"].items():
            d_available[pci_id] = info_nvidia["types"][vgpu_id]["available"]
        return d_available

    def get_nvidia_capabilities_from_db(self, nvidia_gpus):
        """Build d_info_nvidia from hypervisor-discovered nvidia_gpus data.

        This reads the GPU inventory that the hypervisor discovered via nvidia-smi
        and sysfs, stored in the hypervisors table, and builds the same
        d_info_nvidia dict format that the rest of the engine expects.

        Args:
            nvidia_gpus: list of GPU dicts from hypervisor discovery
        """
        # Card-bound model per PCI slot.  Once apiv4 binds a model to a
        # gpus[card_id] row it is immutable, so use it as the canonical
        # name for self.info["nvidia"][pci] — that's what the balancer
        # compares against the desktop's reservable model string.  Without
        # this override, fresh-discovery model strings can momentarily
        # disagree with the catalog (e.g. across driver upgrades or code
        # normalization changes) and break GPU desktop start.
        sticky_models = get_gpu_card_models(self.id_hyp_rethink)

        d_info_nvidia = {}
        for gpu in nvidia_gpus:
            pci_bus_id = gpu["pci_bus_id"]
            # Convert nvidia-smi PCI format to libvirt PCI name format
            # e.g., "00000000:41:00.0" -> "pci_0000_41_00_0"
            normalized = pci_bus_id.lower()
            # Handle both "00000000:41:00.0" and "0000:41:00.0" formats
            if len(normalized.split(":")[0]) > 4:
                normalized = "0000:" + normalized.split(":", 1)[1]
            pci_name = "pci_" + normalized.replace(":", "_").replace(".", "_")

            info_nvidia = {}

            # Discovery-failed sentinel: hypervisor exhausted its retries on
            # an SR-IOV PF and could not enumerate vGPU profiles. Two cases:
            #   - card WITH prior DB types -> retain them (don't rebuild); a
            #     transient failure must not clobber a configured card.
            #   - card with NO prior state (brand-new) -> track it as
            #     passthrough-only instead of skipping it into limbo, so it is
            #     visible and the reconcile default keeps it usable. A card with
            #     an active planning still resolves via scheduled_profile.
            if gpu.get("vgpu_profiles") is None and "errors" in gpu:
                existing = get_vgpu(f"{self.id_hyp_rethink}-{pci_name}")
                if existing and existing.get("info", {}).get("types"):
                    # Card WITH prior state: retain it, don't rebuild. A
                    # transient discovery failure must not clobber a configured
                    # card (reconcile resolves it via skip_retry).
                    d_info_nvidia[pci_name] = existing["info"]
                    logs.workers.warning(
                        f"[{self.id_hyp_rethink}] GPU {pci_name} discovery "
                        f"FAILED (errors={gpu.get('errors')}); retaining "
                        f"previous DB types instead of rebuilding."
                    )
                    continue
                # Brand-new / no-prior-state card whose discovery failed: do NOT
                # skip it into limbo (no vgpus row -> get_gpu_profile errors,
                # invisible card). Fall through to the passthrough-only builder
                # below so the card is TRACKED and reconcile's default
                # (passthrough) keeps it usable without vGPU types. A card with
                # an active planning still resolves via scheduled_profile ->
                # skip_retry, so this never forces a configured card to
                # passthrough. The empty vGPU type layer almost always means the
                # host vGPU manager (nvidia-vgpud) isn't publishing types —
                # restart it on the host; the hypervisor container cannot.
                logs.workers.warning(
                    f"[{self.id_hyp_rethink}] GPU {pci_name} discovery FAILED "
                    f"(errors={gpu.get('errors')}) with no prior DB state; "
                    f"tracking it as passthrough-only until the host vGPU "
                    f"manager (nvidia-vgpud) publishes vGPU types."
                )

            if gpu.get("vgpu_profiles"):
                # Build types dict from vgpu_profiles (vGPU driver present)
                d_types = {}
                for profile in gpu["vgpu_profiles"]:
                    profile_name = profile["name"]  # e.g., "A40-4Q"
                    profile_suffix = profile_name.split("-", 1)[1]  # e.g., "4Q"

                    d_types[profile_suffix] = {
                        "id": profile["type_id"],
                        "available": profile["available_instances"],
                        "memory": profile.get("framebuffer_mb", 0),
                        "max": profile.get("max_instances", 0),
                    }
                    # A MIG-backed vGPU profile (DC-N-<mem>Q, suffix like "1_24Q")
                    # is realized via N graphics MIG GPU-instances; discovery
                    # annotated it with the +gfx GI id and per-card count (already
                    # reflected in max_instances above). Carry the mig flag + GI
                    # id so the runtime routing treats it as MIG and the apply CLI
                    # has the id; the per-card count (max) is the bookable units.
                    if profile.get("mig"):
                        d_types[profile_suffix]["mig"] = True
                        d_types[profile_suffix]["mig_profile_id"] = profile.get(
                            "mig_profile_id"
                        )

                if not d_types:
                    continue

                # PCI passthrough via SR-IOV management: disable SR-IOV
                # before binding vfio-pci, re-enable when switching back.
                d_types["passthrough"] = {
                    "id": "passthrough",
                    "available": 1,
                    "memory": gpu["memory_total_mb"],
                    "max": 1,
                }

                # Find the profile with the most instances
                vgpu_keys = [k for k in d_types if k != "passthrough"]
                type_max_gpus = (
                    max(vgpu_keys, key=lambda k: d_types[k]["max"])
                    if vgpu_keys
                    else "passthrough"
                )

                # Extract model from profile name (fallback)
                _fallback_model = gpu["vgpu_profiles"][0]["name"].split("-")[0]
            else:
                # No vGPU driver: PCI passthrough only via VFIO
                d_types = {
                    "passthrough": {
                        "id": "passthrough",
                        "available": 1,
                        "memory": gpu["memory_total_mb"],
                        "max": 1,
                    }
                }
                type_max_gpus = "passthrough"
                _fallback_model = (
                    gpu["name"].replace("NVIDIA ", "").replace(" ", "").replace("-", "")
                )

            # Prefer the card-bound model (DB sticky); fall back to the
            # fresh discovery value, then to the profile-name fallback.
            # This keeps info["nvidia"][pci] in lock-step with the
            # gpu_profiles / reservables_vgpus catalog through driver
            # upgrades and normalization-rule changes.
            model_gpu = (
                sticky_models.get(pci_name)
                or gpu.get("_resolved_model")
                or gpu.get("model")
                or _fallback_model
            )

            # Add MIG profiles into d_types (available on MIG-capable GPUs)
            for mig_prof in gpu.get("mig_profiles", []):
                suffix = mig_prof["name"]  # e.g. "1g.24gb", "2g.48gb_me"
                d_types[suffix] = {
                    "id": suffix,
                    "mig": True,
                    "mig_profile_id": mig_prof["profile_id"],
                    "available": mig_prof["max_instances"],
                    "memory": int(mig_prof["memory_gib"] * 1024),
                    "max": mig_prof["max_instances"],
                }
                # Update type_max_gpus if this MIG profile has more instances
                if d_types[suffix]["max"] > d_types[type_max_gpus]["max"]:
                    type_max_gpus = suffix

            info_nvidia["mig_mode"] = gpu.get("mig_mode", "[N/A]")
            # Per-card vGPU sysfs framework ("legacy_mdev" | "vfio_variant") from
            # discovery. The functional dispatch uses the per-pool-entry framework
            # and the live build_card_descriptor probe; this persists the card-level
            # value into vgpus.info for observability (so a DB inspection shows which
            # cards use the kernel>=6.8 vendor VFIO path). Absent => legacy mdev.
            info_nvidia["framework"] = gpu.get("framework", "legacy_mdev")
            info_nvidia["types"] = d_types
            info_nvidia["type_max_gpus"] = type_max_gpus
            info_nvidia["device_name"] = gpu["name"]
            info_nvidia["pci_id"] = pci_name
            info_nvidia["model"] = model_gpu

            # Construct path from PCI bus ID
            sysfs_pci_id = normalized
            info_nvidia["path"] = f"/sys/bus/pci/devices/{sysfs_pci_id}"

            # Handle sub_paths and path_parent for multi-subdevice cards (e.g., A40)
            if gpu.get("sub_paths"):
                info_nvidia["sub_paths"] = set(gpu["sub_paths"])
            if gpu.get("path_parent"):
                info_nvidia["path_parent"] = gpu["path_parent"]

            # SR-IOV total VFs (needed for passthrough on vGPU cards)
            info_nvidia["sriov_totalvfs"] = gpu.get("sriov_totalvfs", 0)
            # Current VF count from discovery. Lets the driver-binding
            # paths gate the SR-IOV teardown dance on VFs *actually*
            # existing rather than mere SR-IOV capability — a card that
            # never created VFs (e.g. SR-IOV-incapable Blackwell serving
            # passthrough/MIG) has nothing to tear down, so the dance is
            # skipped and stops churning failed sysfs writes every cycle.
            info_nvidia["sriov_numvfs"] = gpu.get("sriov_numvfs", 0)

            # HD-audio companion functions in the same IOMMU group. Populated
            # by hypervisor discovery (gpu_discovery._find_audio_companions);
            # display-mode NVIDIA boards have a .1 audio companion that must
            # be moved as a unit with .0 — passed through to the guest and
            # bound to vfio-pci on profile flips to passthrough. Compute-mode
            # boards have an empty list and behave like today.
            info_nvidia["companion_pci_bdfs"] = gpu.get("companion_pci_bdfs") or []

            # Bootstrap mdev-reset timestamp stamped by the hypervisor on each
            # (re)start. Reconcile uses it to tell whether it needs to do an
            # authoritative rebuild of vgpus.mdevs (the hypervisor wiped its
            # mdev state, so the old DB pool no longer has anything bound).
            if gpu.get("mdevs_reset_at"):
                info_nvidia["mdevs_reset_at"] = gpu["mdevs_reset_at"]

            # max_gpus is the max of the most-split profile
            info_nvidia["max_gpus"] = d_types[type_max_gpus]["max"]
            info_nvidia["max_count"] = 0  # Not available from nvidia-smi

            d_info_nvidia[pci_name] = info_nvidia

        self.info["nvidia"] = {k: v["model"] for k, v in d_info_nvidia.items()}
        self.info_nvidia = d_info_nvidia
        if d_info_nvidia:
            self.has_nvidia = True

    def get_nvidia_capabilities(self, only_get_availables=False):
        d_info_nvidia = {}
        libvirt_mdev_names = self.conn.listDevices("mdev_types")
        # libvirt_mdev_names = self.conn.listDevices("pci")
        # libvirt_mdev_names = ['pci_0000_41_00_0','pci_0000_61_00_0']
        # with A40 libvirt detect only subdevices, but not primary device that end with 0
        pci_names = list(set([a[:-3] + "0_0" for a in libvirt_mdev_names]))
        pci_devices = [a for a in self.conn.listAllDevices() if a.name() in pci_names]
        if len(pci_devices) > 0:
            l_dict_mdev = [xmltodict.parse(a.XMLDesc()) for a in pci_devices]
            l_nvidia_devices = [
                a
                for a in l_dict_mdev
                if a["device"].get("driver", {}).get("name", {}) == "nvidia"
            ]
            if len(l_nvidia_devices) > 0:
                self.has_nvidia = True
                for d in l_nvidia_devices:
                    info_nvidia = {}
                    try:
                        try:
                            capability = d["device"]["capability"]["capability"]
                            if type(capability) is list:
                                # T4 and others
                                max_count = capability[0]["@maxCount"]
                            else:
                                # A40 ant others
                                max_count = capability["@maxCount"]
                        except:
                            max_count = 0
                        name = d["device"]["name"]
                        path = d["device"]["path"]
                        parent = d["device"]["parent"]
                        vendor_pci_id = int(
                            d["device"]["capability"]["vendor"]["@id"], base=0
                        )
                        device_pci_id = int(
                            d["device"]["capability"]["product"]["@id"], base=0
                        )
                        if only_get_availables is False:
                            product_text = d["device"]["capability"]["product"].get(
                                "#text", ""
                            )
                            if product_text:
                                device_name = product_text
                            else:
                                pci = LibPCI()
                                device_name = pci.lookup_device_name(
                                    vendor_pci_id, device_pci_id
                                )
                        else:
                            device_name = "UNKNOWN NVIDIA"
                    except:
                        max_count = 0
                        device_name = "NO DEV NVIDIA"
                        continue

                    try:
                        sub_paths = False
                        path_parent = False
                        # Try sysfs-based ampere detection first (works for all modern cards)
                        (
                            l_types,
                            sub_paths,
                            path_parent,
                        ) = self.get_types_from_ampere(d)
                        if l_types is False:
                            # Fallback to libvirt capability XML for older cards
                            if (
                                type(d["device"]["capability"]["capability"]) is list
                            ):  ## T4
                                types = d["device"]["capability"]["capability"][1][
                                    "type"
                                ]
                            else:
                                types = d["device"]["capability"]["capability"]["type"]
                            l_types = [
                                dict(a) for a in types if "-" in a.get("name", "")
                            ]
                            for a in l_types:
                                a["name"] = a["name"].replace("GRID ", "")
                        l_types.sort(
                            key=lambda r: int(r.get("availableInstances", 0)),
                            reverse=True,
                        )
                        type_max_gpus = l_types[0]["name"].split("-", 1)[1]
                        model_gpu = l_types[0]["name"].split("-")[0]

                        d_types = {
                            a["name"].split("-", 1)[1]: {
                                "id": a["@id"],
                                "available": int(a.get("availableInstances", 0)),
                                "memory": 0,
                                "max": int(a.get("availableInstances", 0)),
                            }
                            for a in l_types
                        }
                        info_nvidia["types"] = d_types
                        info_nvidia["type_max_gpus"] = type_max_gpus
                        info_nvidia["device_name"] = device_name
                        info_nvidia["pci_id"] = name
                        info_nvidia["path"] = path
                        info_nvidia["parent"] = parent
                        info_nvidia["max_count"] = max_count
                        info_nvidia["max_gpus"] = d_types[type_max_gpus]["max"]
                        info_nvidia["model"] = model_gpu
                        # This libvirt-capability-XML fallback serves older cards
                        # (T4 etc.) that predate the vendor VFIO framework.
                        info_nvidia["framework"] = "legacy_mdev"
                        if sub_paths is not False:
                            info_nvidia["sub_paths"] = sub_paths
                        if path_parent is not False:
                            info_nvidia["path_parent"] = path_parent
                        d_info_nvidia[name] = info_nvidia
                    except Exception as e:
                        logs.exception_id.debug("0074")
                        log.error(f"error extracting info from nvidia: {e}")
                        d_types = {}

        self.info["nvidia"] = {k: v["model"] for k, v in d_info_nvidia.items()}
        self.info_nvidia = d_info_nvidia

        video_dict = {
            "allowed": {
                "categories": False,
                "groups": False,
                "roles": False,
                "users": False,
            },
            "description": "{description}",
            "heads": 1,
            "id": "{video_id}",
            "nvidia": True,
            "model": "{model}",
            "profile": "{profile}",
            "name": "{name}",
            "ram": 1024,
            "vram": 1024,
        }

        for d in d_info_nvidia.values():
            model = d["model"]
            for profile, d_info_model in d["types"].items():
                new_video_dict = deepcopy(video_dict)
                video_id = f"nvidia-{model}-{profile}"
                ram = d_info_model["memory"]
                max = d_info_model["max"]
                ram_gb = int(ram / 1024)
                new_video_dict["id"] = video_id
                new_video_dict["name"] = f"Nvidia vGPU {model} {ram_gb}GB"
                new_video_dict["description"] = (
                    f"Nvidia vGPU {model} with profile {profile} with {ram_gb}GB vRAM with maximum {max} vGPUs per device"
                )
                new_video_dict["model"] = model
                new_video_dict["profile"] = profile
                new_video_dict["ram"] = ram
                new_video_dict["vram"] = ram

    def get_types_from_ampere(self, d):
        parent = d["device"]["parent"]
        dev_parent = self.conn.nodeDeviceLookupByName(parent)
        d_dev_parent = xmltodict.parse(dev_parent.XMLDesc())
        path_parent = d_dev_parent["device"]["path"]
        cmd = f"find \"{path_parent}\" -name nvidia-* | grep mdev_supported_types | xargs -I % sh -c 'echo %; cat %/available_instances; cat %/name;'"
        cmds1 = [{"title": f"extract mdev supported types", "cmd": cmd}]
        array_out_err = execute_commands(
            self.hostname, cmds1, port=self.port, dict_mode=True
        )
        if len(array_out_err[0]["err"]) == 0:
            l_types = []
            d_available_instances = {}
            out = array_out_err[0]["out"]
            paths = set()
            types = {}
            for i, line in enumerate(out.splitlines()):
                if i % 3 == 0:
                    path = line
                elif i % 3 == 1:
                    available_instances = int(line)
                else:
                    name = line.replace("NVIDIA ", "")
                    if name[-1] in ["C", "Q"]:
                        paths.add(path.split("/mdev_supported_types/")[0])
                        id_mdev = path.split("/mdev_supported_types/")[1].split("/")[0]
                        types[name] = id_mdev
                        if name not in d_available_instances.keys():
                            d_available_instances[name] = 0
                        d_available_instances[name] += available_instances
                        # print(f"path: {path} -- {line}")
            for name, id_mdev in types.items():
                l_types.append(
                    {
                        "@id": id_mdev,
                        "name": name,
                        "availableInstances": d_available_instances[name],
                    }
                )
            return l_types, paths, path_parent
        else:
            return False, False, False

    def get_mdevs_with_domains(self):
        """Get list of running mdevs and their associated domains.

        Returns:
            dict: Mapping of mdev UUID to its info (type_id, pci_id, vm_name)
        """
        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Getting mdevs with domains from hypervisor..."
        )
        cmd = """ls /sys/bus/mdev/devices/ | xargs -I % bash -c 'echo -n "% / "; cat /sys/bus/mdev/devices/%/nvidia/vm_name 2>/dev/null || true; echo' """
        cmd_mdevctl = "mdevctl list"

        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Executing mdev discovery commands..."
        )
        array_out_err = execute_commands(
            self.hostname, [cmd, cmd_mdevctl], port=self.port, timeout=30
        )
        uuids_and_vms = [
            a for a in array_out_err[0]["out"].splitlines() if len(a.strip()) > 0
        ]
        mdev_ctl_list = [
            a for a in array_out_err[1]["out"].splitlines() if len(a.strip()) > 0
        ]

        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Found {len(uuids_and_vms)} mdev entries, "
            f"{len(mdev_ctl_list)} mdevctl entries"
        )

        if len(uuids_and_vms) > 0:
            d_mdevs_domains = {
                b[0].strip(): {"vm_name": b[1].strip() if len(b) > 1 else ""}
                for b in [a.split("/") for a in uuids_and_vms]
            }
            d_mdevs = {
                b[0].strip(): {"type_id": b[2], "pci_id": b[1]}
                for b in [a.split() for a in mdev_ctl_list]
            }
            [d.update(d_mdevs_domains.get(k, {})) for k, d in d_mdevs.items()]

            # Only query libvirt if some mdevs have empty vm_name
            # (skips entirely on old drivers where sysfs provides vm_name)
            empty_vm_mdevs = [
                uid for uid, info in d_mdevs.items() if not info.get("vm_name")
            ]
            if empty_vm_mdevs:
                logs.workers.debug(
                    f"[{self.id_hyp_rethink}] {len(empty_vm_mdevs)}/{len(d_mdevs)} "
                    f"mdevs missing sysfs vm_name, falling back to libvirt"
                )
                libvirt_map = self._get_libvirt_mdev_to_domain_map()
                for uid in empty_vm_mdevs:
                    if uid in libvirt_map:
                        d_mdevs[uid]["vm_name"] = libvirt_map[uid]
                        logs.workers.debug(
                            f"[{self.id_hyp_rethink}] Enriched mdev {uid} "
                            f"with domain '{libvirt_map[uid]}' from libvirt"
                        )

            logs.workers.debug(
                f"[{self.id_hyp_rethink}] Parsed {len(d_mdevs)} running mdevs"
            )
            return d_mdevs
        else:
            logs.workers.debug(f"[{self.id_hyp_rethink}] No running mdevs found")
            return {}

    def _validate_vm_name(self, vm_name):
        """Validate that a vm_name is a real domain and not a parsing artifact.

        Args:
            vm_name: The VM name to validate

        Returns:
            True if vm_name is valid (exists in libvirt), False otherwise
        """
        # Check if empty
        if not vm_name or not vm_name.strip():
            return False

        # Verify domain actually exists in libvirt
        try:
            self.conn.lookupByName(vm_name)
            return True
        except Exception:
            logs.workers.debug(
                f"[{self.id_hyp_rethink}] vm_name '{vm_name}' not found in libvirt"
            )
            return False

    def _get_libvirt_mdev_to_domain_map(self):
        """Query libvirt for mdev UUIDs attached to GPU domains on this hypervisor.

        Fallback for NVIDIA drivers that don't populate sysfs nvidia/vm_name.
        Only checks Started domains with GPU reservables on this hypervisor.
        Handles both real mdev hostdevs and GPU_FAKE metadata.
        """
        mdev_to_domain = {}

        # Get only Started domains on THIS hypervisor
        hyp_domains = get_domains_started_in_hyp(self.id_hyp_rethink, only_started=True)
        if not hyp_domains:
            return mdev_to_domain

        # Filter to only domains that have GPU reservables
        gpu_domain_ids = []
        for domain_id in hyp_domains.keys():
            # domain_get_vgpu_info returns a LIST of per-mdev binding dicts (a
            # desktop may hold several vGPUs), not a scalar dict -- include the
            # domain if ANY of its bindings is live. Calling .get() on the list
            # raised "'list' object has no attribute 'get'" and aborted the
            # whole profile change before quiesce (fail-closed, but the change
            # never completed).
            vgpu_info = domain_get_vgpu_info(domain_id)
            if any(
                isinstance(b, dict)
                and (b.get("started") is True or b.get("reserved") is True)
                for b in (vgpu_info or [])
            ):
                gpu_domain_ids.append(domain_id)

        if not gpu_domain_ids:
            return mdev_to_domain

        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Checking libvirt XML for "
            f"{len(gpu_domain_ids)} GPU domains"
        )

        for domain_id in gpu_domain_ids:
            try:
                dom = self.conn.lookupByName(domain_id)
                xml_str = dom.XMLDesc()
                root = etree.fromstring(xml_str.encode())

                # Real mdev hostdevs
                for addr in root.xpath(".//hostdev[@type='mdev']/source/address"):
                    mdev_uuid = addr.get("uuid")
                    if mdev_uuid:
                        mdev_to_domain[mdev_uuid] = domain_id

                # GPU_FAKE mdevs in metadata
                ns = {"gpufake": "http://gpufake.com"}
                for mdev_elem in root.xpath(".//gpufake:mdev", namespaces=ns):
                    mdev_uuid = mdev_elem.get("uuid")
                    if mdev_uuid:
                        mdev_to_domain[mdev_uuid] = domain_id
            except Exception as e:
                logs.workers.debug(
                    f"[{self.id_hyp_rethink}] Error getting mdev from "
                    f"libvirt for {domain_id}: {e}"
                )
                continue

        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Libvirt mdev map: "
            f"{len(mdev_to_domain)} mdevs in "
            f"{len(gpu_domain_ids)} GPU domains"
        )
        return mdev_to_domain

    def remove_domains_and_gpus_with_invalids_uuids(self):
        """Remove domains and mdevs with invalid or stale UUIDs.

        Cleans up mdevs that don't match the configured state,
        and destroys any domains using invalid mdevs.
        """
        logs.workers.info(f"[{self.id_hyp_rethink}] Checking for invalid mdev UUIDs...")

        # get running mdevs
        d_mdevs_running = self.get_mdevs_with_domains()
        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Found {len(d_mdevs_running)} running mdevs to validate"
        )

        # get all uuids
        all_uuids = {}
        for pci_id, d_pci in self.mdevs.items():
            reset_vgpu_created_started(self.id_hyp_rethink, pci_id, d_mdevs_running)
            for profile, d in d_pci.items():
                for uuid64, i in d.items():
                    if "type_id" not in i.keys():
                        logs.main.error(f"uuid without type_id: {uuid64}")
                    all_uuids[uuid64] = {
                        "profile": profile,
                        "pci_id": pci_id,
                        "type_id": i["type_id"],
                        "pci_mdev_id": i["pci_mdev_id"],
                    }

        logs.workers.debug(
            f"[{self.id_hyp_rethink}] Total configured UUIDs: {len(all_uuids)}"
        )

        destroy_domains = []
        remove_uuids = []

        for uuid_running, d in d_mdevs_running.items():
            # if uuids not exists in database
            if uuid_running not in all_uuids.keys():
                # SAFETY CHECK: Never remove mdevs that have running VMs attached
                # This prevents destroying production workloads when database is out of sync
                vm_name = d.get("vm_name", "")
                if vm_name and len(vm_name) > 0:
                    logs.workers.warning(
                        f"[{self.id_hyp_rethink}] Skipping removal of mdev {uuid_running} - "
                        f"has running VM '{vm_name}' attached. Database may be out of sync."
                    )
                    continue
                remove_uuids.append(uuid_running)
            else:
                pci_mdev_id_running = d["pci_id"]
                type_id_running = d["type_id"]
                if (
                    type_id_running == all_uuids[uuid_running]["type_id"]
                    and pci_mdev_id_running == all_uuids[uuid_running]["pci_mdev_id"]
                ):
                    if len(d.get("vm_name", [])) > 0:
                        if get_domain_status(d["vm_name"]) is None:
                            destroy_domains.append(d["vm_name"])
                        else:
                            domains = self.get_domains()
                            if d["vm_name"] in domains.keys():
                                update_domain_status(
                                    domains[d["vm_name"]]["status"],
                                    d["vm_name"],
                                    hyp_id=self.id_hyp_rethink,
                                )
                                update_vgpu_uuid_started_in_domain(
                                    hyp_id=self.id_hyp_rethink,
                                    pci_id=all_uuids[uuid_running]["pci_id"],
                                    profile=all_uuids[uuid_running]["profile"],
                                    mdev_uuid=uuid_running,
                                    domain_id=d["vm_name"],
                                )
                else:
                    # Type or PCI mismatch - but check if VM is running first
                    vm_name = d.get("vm_name", "")
                    if vm_name and len(vm_name) > 0:
                        logs.workers.warning(
                            f"[{self.id_hyp_rethink}] Skipping removal of mdev {uuid_running} - "
                            f"type/PCI mismatch but has running VM '{vm_name}'. "
                            f"Running: type={type_id_running}, pci={pci_mdev_id_running}. "
                            f"Expected: type={all_uuids[uuid_running]['type_id']}, pci={all_uuids[uuid_running]['pci_mdev_id']}"
                        )
                        continue
                    remove_uuids.append(uuid_running)

        if destroy_domains:
            logs.workers.info(
                f"[{self.id_hyp_rethink}] Destroying {len(destroy_domains)} domains with invalid mdevs: {destroy_domains}"
            )
        if remove_uuids:
            logs.workers.info(
                f"[{self.id_hyp_rethink}] Removing {len(remove_uuids)} invalid mdev UUIDs"
            )

        for domain_id in destroy_domains:
            domains_to_destroy = {d.name(): d for d in self.conn.listAllDomains()}
            if domain_id in domains_to_destroy.keys():
                try:
                    logs.workers.info(
                        f"[{self.id_hyp_rethink}] Destroying domain {domain_id} (invalid GPU)"
                    )
                    domains_to_destroy[domain_id].destroy()
                except Exception as e:
                    logs.main.error(
                        f"[{self.id_hyp_rethink}] Failed to destroy domain {domain_id}: {e}"
                    )

        cmds_remove_uuids = [
            f"echo 1 > /sys/bus/mdev/devices/{uuid_remove}/remove"
            for uuid_remove in remove_uuids
        ]
        if len(cmds_remove_uuids) > 0:
            logs.workers.info(
                f"[{self.id_hyp_rethink}] Executing {len(cmds_remove_uuids)} mdev removal commands..."
            )
            array_out_err = execute_commands(
                self.hostname, cmds_remove_uuids, port=self.port, timeout=30
            )
            errors = [out for out in array_out_err if out.get("err")]
            if errors:
                logs.workers.warning(
                    f"[{self.id_hyp_rethink}] Some mdev removal commands had errors: "
                    f"{len(errors)}/{len(cmds_remove_uuids)}"
                )
            else:
                logs.workers.info(
                    f"[{self.id_hyp_rethink}] Successfully removed {len(cmds_remove_uuids)} invalid mdevs"
                )
        else:
            logs.workers.debug(f"[{self.id_hyp_rethink}] No invalid mdevs to remove")

    def create_uuids(self, d_info_gpu):
        d_uuids = {}
        sub_paths = d_info_gpu.get("sub_paths", False)
        for name, d_type in d_info_gpu["types"].items():
            d = {}
            # The driver max_instance is the realisable hard cap; some
            # cards (A40) report it as None. _profile_pool_size handles
            # the fallback to available without mutating d_type, and
            # never lets `available` over-grow the pool past `max`.
            total_available = _profile_pool_size(d_type)

            if d_type.get("mig"):
                # MIG profiles: placeholder UUIDs, no mdev path needed
                for i in range(total_available):
                    uuid64 = str(uuid.uuid4())
                    d[uuid64] = {
                        "pci_mdev_id": d_info_gpu["path"].split("/")[-1],
                        "type_id": d_type["id"],
                        "mig": True,
                        "mig_profile_id": d_type.get("mig_profile_id"),
                        "created": False,
                        "domain_started": False,
                        "domain_reserved": False,
                    }
            else:
                l_pci_mdev_id = []
                for i in range(total_available):
                    if sub_paths is False:
                        path = d_info_gpu["path"]
                    else:
                        if i >= len(sub_paths):
                            logs.workers.error(
                                f"GPU profile {name} ({d_type['id']}): mdev pool "
                                f"capped at {len(sub_paths)} (profile max "
                                f"{total_available}). Likely sriov_numvfs is below "
                                f"sriov_totalvfs so not every VF exposes "
                                f"mdev_supported_types. Bump sriov_numvfs and "
                                f"re-run discovery to recover the missing slots."
                            )
                            break
                        path = sorted(sub_paths)[i]
                    uuid64 = str(uuid.uuid4())
                    d[uuid64] = {
                        "pci_mdev_id": (
                            l_pci_mdev_id[i]
                            if len(l_pci_mdev_id) > 0
                            else path.split("/")[-1]
                        ),
                        "type_id": d_type["id"],
                        "created": False,
                        "domain_started": False,
                        "domain_reserved": False,
                    }
            d_uuids[name] = d
        return d_uuids

    def _rightsize_profile_pool(self, gpu_id, pci_id, profile):
        """Rebuild ``self.mdevs[pci_id][profile]`` to match hardware capacity.

        The DB pool for a (PF, profile) pair is seeded by ``create_uuids``
        using ``max(max_instance, available)``, which over-shoots on
        SR-IOV cards where ``available`` reflects VF count rather than
        the driver's per-profile ``max_instance``. Once over-sized, the
        map is never trimmed — ``update_vgpu_uuids`` deep-merges. This
        helper is called on a profile switch (after all desktops on the
        card have been destroyed, so no live binding can exist on the
        target profile) to right-size the map to
        ``min(max_instance, len(sub_paths))`` using fresh UUIDs with
        the same schema ``create_uuids`` emits. Skipped for passthrough
        (single-UUID by construction) and MIG (separate provisioning).
        """
        if profile == "passthrough":
            return
        pci_info = self.info_nvidia.get(pci_id, {})
        d_type = pci_info.get("types", {}).get(profile, {})
        if d_type.get("mig"):
            return
        physical_cap = d_type.get("max") or 0
        sub_paths = pci_info.get("sub_paths", False)
        sub_paths_cap = len(sub_paths) if sub_paths else None
        caps = [c for c in (physical_cap, sub_paths_cap) if c]
        if not caps:
            return
        target_size = min(caps)

        current = self.mdevs[pci_id].get(profile, {})
        if len(current) == target_size:
            return

        type_id = d_type.get("id")
        if not type_id:
            logs.main.warning(
                f"rightsize skipped for {gpu_id}/{profile}: "
                f"missing type_id in pci_info"
            )
            return

        new_map = {}
        for i in range(target_size):
            if sub_paths:
                path = sorted(sub_paths)[i]
                pci_mdev_id = path.split("/")[-1]
            else:
                pci_mdev_id = pci_info["path"].split("/")[-1]
            new_map[str(uuid.uuid4())] = {
                "pci_mdev_id": pci_mdev_id,
                "type_id": type_id,
                "created": False,
                "domain_started": False,
                "domain_reserved": False,
            }

        logs.main.info(
            f"rightsized {profile} pool for {gpu_id}: "
            f"{len(current)} -> {target_size}"
        )
        self.mdevs[pci_id][profile] = new_map
        replace_vgpu_profile_mdevs(gpu_id, profile, new_map)

    def delete_vgpus_devices(
        self, gpu_id, d_uids, info_nvidia, selected_gpu_type, hyp_id
    ):
        cmds_create_delete = []
        d_id_mdev_type = {v["id"]: k for k, v in info_nvidia["types"].items()}

        if info_nvidia.get("sub_paths") or info_nvidia.get("path_parent"):
            path_parent = info_nvidia["path_parent"]
            uids_in_hyp_now = {}
            id_mdev_selected = info_nvidia["types"][selected_gpu_type]["id"]
            uids_in_hyp_now[id_mdev_selected] = {}

            cmd = (
                f'find "{path_parent}" -name nvidia-* | grep mdev_supported_types | '
                + f"xargs -I % sh -c 'echo %; ls %/devices;'"
            )
            cmds1 = [{"title": f"find mdev devices", "cmd": cmd}]
            array_out_err = execute_commands(
                self.hostname, cmds1, port=self.port, dict_mode=True
            )
            out = array_out_err[0]["out"]
            lines_out = out.splitlines()
            for i in range(len(lines_out)):
                if lines_out[i].find(path_parent) < 0:
                    path = lines_out[i - 1]
                    uid = lines_out[i]
                    sub_path_dev = path.split("/mdev_supported_types/")[0]
                    id_mdev = path.split("/mdev_supported_types/")[1].split("/")[0]
                    if id_mdev == id_mdev_selected:
                        uids_in_hyp_now[id_mdev_selected][sub_path_dev] = uid
                    else:
                        name = d_id_mdev_type[id_mdev]
                        cmd = f'echo 1 > "{sub_path_dev}/{uid}/remove"'
                        cmds_create_delete.append(
                            {
                                "title": f"remove uuid to {name}: {uid}",
                                "cmd": cmd,
                            }
                        )

    def update_started_uids(self):
        pass

    def define_and_start_paused_xml(self, xml_text):
        # todo alberto: faltan todas las excepciones, y mensajes de log,
        # aquí hay curro y es importante, porque hay que mirar si los discos no están
        # si es un error de conexión con el hypervisor...
        # está el tema de los timeouts...
        # TODO INFO TO DEVELOPER: igual se podría verificar si arrancando el dominio sin definirlo
        # con la opción XML_INACTIVE sería suficiente
        # o quizás lo mejor sería arrancar con createXML(libvirt.VIR_DOMAIN_START_PAUSED)
        xml_stopped = ""
        xml_started = ""
        try:
            d = self.conn.defineXML(xml_text)
            d.undefine()
            try:
                d = self.conn.createXML(xml_text, flags=libvirt.VIR_DOMAIN_START_PAUSED)
                xml_started = d.XMLDesc()
                xml_stopped = d.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE)
                d.destroy()
            except Exception as e:
                logs.exception_id.debug("0032")
                log.error("error starting paused vm: {}".format(e))

        except Exception as e:
            logs.exception_id.debug("0033")
            log.error("error defining vm: {}".format(e))

        return xml_stopped, xml_started

    def get_domains(self):
        """
        return dictionary with domain objects of libvirt
        keys of dictionary are names
        domains can be started or paused
        """
        self.domains = {}
        self.domains_states = {}
        if self.connected:
            try:
                self.list_domain_states()
            except:
                log.error(
                    "error when try to list domain in hypervisor {}".format(
                        self.hostname
                    )
                )
                self.domains = {}
                self.domains_states = {}

        return self.domains_states

    def list_domain_states(self):
        """Like ``get_domains``, but raises when libvirt cannot list, instead of answering ``{}``."""
        self.domains = {}
        self.domains_states = {}
        for d in self.conn.listAllDomains(libvirt.VIR_CONNECT_LIST_DOMAINS_ACTIVE):
            try:
                domain_name = d.name()
                l_libvirt_state = d.state()
                state_id = l_libvirt_state[0]
                reason_id = -1 if len(l_libvirt_state) < 2 else l_libvirt_state[1]
                state = {
                    "status": virDomainState[state_id]["status"],
                    "detail": virDomainState[state_id]
                    .get("reason", {})
                    .get(reason_id, {})
                    .get("detail", ""),
                }
                if state["status"] == "Paused":
                    state["vcpu_time"] = vcpu_seconds(d)
            except:
                log.info("unkown domain fail when trying to get his name, power off??")
                continue
            self.domains_states[domain_name] = state
            self.domains[domain_name] = d
        return self.domains_states

    def update_domain_coherence_in_db(self, d_domains_with_states=None):
        if d_domains_with_states is None:
            d_domains_with_states = self.list_domain_states()
        set_domains_running_in_hyps = set()
        if self.id_hyp_rethink is None:
            try:
                self.id_hyp_rethink = get_id_hyp_from_uri(self.uri)
                if self.id_hyp_rethink is None:
                    log.error("error when hypervisor have not rethink id. {}".format(e))
                    raise TypeError
            except Exception as e:
                logs.exception_id.debug("0034")
                log.error("error when hypervisor have not rethink id. {}".format(e))
                raise e
        for domain_id, d in d_domains_with_states.items():
            update_domain_status(
                d["status"], domain_id, hyp_id=self.id_hyp_rethink, detail=d["detail"]
            )
            set_domains_running_in_hyps.add(domain_id)
        domains_with_hyp_started_in_db = get_domains_started_in_hyp(self.id_hyp_rethink)
        set_domains_with_hyp_started_in_db = set(
            list(domains_with_hyp_started_in_db.keys())
        )
        domains_to_be_stopped = set_domains_with_hyp_started_in_db.difference(
            set_domains_running_in_hyps
        )
        for domain_id in domains_to_be_stopped:
            update_domain_status(
                "Stopped",
                domain_id,
                detail=f"domain not running in hyp {self.id_hyp_rethink}",
                expected_status=domains_with_hyp_started_in_db[domain_id],
            )

    #
    # def hyp_worker_thread(self,queue_worker):
    #     log.debug('Hyp {} worker thread started ...'.format(self.hostname))
    #     #h = hyp('vdesktop1')
    #     while(1):
    #         try:
    #             d=queue_worker.get(timeout=TIMEOUT_QUEUE)
    #             log.debug('received ACTION:{}; '.format(d['action']))
    #             if d['action'] == 'start_domain':
    #                 xml = d['xml']
    #                 h.conn.createXML(xml)
    #                 log.debug('domain started {} ??'.format(d['name']))
    #             if d['action'] == 'hyp_info':
    #                 h.conn.get_hyp_info()
    #
    #             log.debug('hypervisor motherboard: {}'.format(h.info['motherboard_manufacturer']))
    #             #time.sleep(0.1)
    #         except Queue.Empty:
    #             try:
    #                 if h.conn.isAlive():
    #                     log.debug('hypervisor {} is alive'.format(host))
    #                 else:
    #                     log.debug('trying to reconnect hypervisor {}'.format(host))
    #                     h.connect_to_hyp()
    #                     if h.conn.isAlive():
    #                         log.debug('hypervisor {} is alive'.format(host))
    #
    #             except libvirtError:
    #                 log.debug('trying to reconnect hypervisor {}'.format(host))
    #                 h.connect_to_hyp()
    #                 if h.conn.isAlive():
    #                     log.debug('hypervisor {} is alive'.format(host))

    def disconnect(self):
        try:
            self.conn.close()
            self.set_status(HYP_STATUS_READY)
        except:
            log.error("error closing connexion for hypervisor {}".format(self.hostname))
            self.set_status(HYP_STATUS_ERROR_WHEN_CLOSE_CONNEXION)

    def get_stats_from_libvirt(self, exclude_domains_not_isard=True):
        raw_stats = {}
        if self.connected:
            # get CPU Stats
            try:
                raw_stats["cpu"] = self.conn.getCPUStats(
                    libvirt.VIR_NODE_CPU_STATS_ALL_CPUS
                )
            except libvirt.libvirtError as e:
                log.error(
                    f"getCPUStats fail in hypervisor {self.hostname}: "
                    f"code={e.get_error_code()}, msg={e.get_error_message()}"
                )
                return False
            except Exception as e:
                log.error(f"getCPUStats fail in hypervisor {self.hostname}: {e}")
                return False

            # get Memory Stats
            try:
                raw_stats["memory"] = self.conn.getMemoryStats(-1, 0)
            except libvirt.libvirtError as e:
                log.error(
                    f"getMemoryStats fail in hypervisor {self.hostname}: "
                    f"code={e.get_error_code()}, msg={e.get_error_message()}"
                )
                return False
            except Exception as e:
                log.error(f"getMemoryStats fail in hypervisor {self.hostname}: {e}")
                return False

            # get All Domain Stats
            try:
                # l_stats = self.conn.getAllDomainStats(flags=libvirt.VIR_CONNECT_GET_ALL_DOMAINS_STATS_ACTIVE)
                raw_stats["domains"] = {
                    l[0].name(): {"stats": l[1], "state": l[0].state(), "d": l[0]}
                    for l in self.conn.getAllDomainStats(
                        flags=libvirt.VIR_CONNECT_LIST_DOMAINS_ACTIVE
                    )
                }

                raw_stats["time_utc"] = int(time.time())

            except libvirt.libvirtError as e:
                log.error(
                    f"getAllDomainStats fail in hypervisor {self.hostname}: "
                    f"code={e.get_error_code()}, msg={e.get_error_message()}"
                )
                return False
            except Exception as e:
                log.error(f"getAllDomainStats fail in hypervisor {self.hostname}: {e}")
                return False

            return raw_stats

        else:
            log.error(
                "can not get stats from libvirt if hypervisor {} is not connected".format(
                    self.hostname
                )
            )
            return False

    def process_hypervisor_stats(self, raw_stats):
        return True
        # ~ if len(self.info) == 0:
        # ~ self.get_hyp_info()

        # ~ now_raw_stats_hyp = {}
        # ~ now_raw_stats_hyp['cpu_stats'] = raw_stats['cpu']
        # ~ now_raw_stats_hyp['mem_stats'] = raw_stats['memory']
        # ~ now_raw_stats_hyp['time_utc'] = raw_stats['time_utc']
        # ~ now_raw_stats_hyp['datetime'] = timestamp = datetime.utcfromtimestamp(raw_stats['time_utc'])

        # ~ self.stats_raw_hyp.append(now_raw_stats_hyp)

        # ~ sum_vcpus, sum_memory, sum_domains, sum_memory_max, sum_disk_wr, \
        # ~ sum_disk_rd, sum_disk_wr_reqs, sum_disk_rd_reqs, sum_net_tx, sum_net_rx, \
        # ~ mean_vcpu_load, mean_vcpu_iowait= self.process_domains_stats(raw_stats)

        # ~ if len(self.stats_raw_hyp) > 1:
        # ~ hyp_stats = {}

        # ~ if self.stats_hyp['started'] == False:
        # ~ self.stats_hyp['started'] = timestamp

        # ~ hyp_stats['num_domains'] = sum_domains

        # ~ cpu_percents = calcule_cpu_hyp_stats(self.stats_raw_hyp[-2]['cpu_stats'],self.stats_raw_hyp[-1]['cpu_stats'])[0]

        # ~ hyp_stats['cpu_load'] = round(cpu_percents['used'],2)
        # ~ hyp_stats['cpu_iowait'] = round(cpu_percents['iowait'],2)
        # ~ hyp_stats['vcpus'] = sum_vcpus
        # ~ hyp_stats['vcpu_cpu_rate'] = round((sum_vcpus / self.info['cpu_threads']) * 100, 2)

        # ~ hyp_stats['mem_load_rate']    = round(((raw_stats['memory']['total'] -
        # ~ raw_stats['memory']['free'] -
        # ~ raw_stats['memory']['cached']) / raw_stats['memory']['total'] ) * 100, 2)
        # ~ hyp_stats['mem_cached_rate']  = round(raw_stats['memory']['cached'] / raw_stats['memory']['total'] * 100, 2)
        # ~ hyp_stats['mem_free_gb'] = round((raw_stats['memory']['cached'] + raw_stats['memory']['free']) / 1024 / 1024 , 2)

        # ~ hyp_stats['mem_domains_gb'] = round(sum_memory, 3)
        # ~ hyp_stats['mem_domains_max_gb'] = round(sum_memory_max, 3)
        # ~ if sum_memory_max > 0:
        # ~ hyp_stats['mem_balloon_rate'] = round(sum_memory / sum_memory_max * 100, 2)
        # ~ else:
        # ~ hyp_stats['mem_balloon_rate'] = 0

        # ~ hyp_stats['disk_wr'] = sum_disk_wr
        # ~ hyp_stats['disk_rd'] = sum_disk_rd
        # ~ hyp_stats['disk_wr_reqs'] = sum_disk_wr_reqs
        # ~ hyp_stats['disk_rd_reqs'] = sum_disk_rd_reqs
        # ~ hyp_stats['net_tx'] = sum_net_tx
        # ~ hyp_stats['net_rx'] = sum_net_rx
        # ~ hyp_stats['vcpus_load'] = mean_vcpu_load
        # ~ hyp_stats['vcpus_iowait'] = mean_vcpu_iowait
        # ~ hyp_stats['timestamp_utc'] = now_raw_stats_hyp['time_utc']

        # ~ self.stats_hyp_now = hyp_stats.copy()

        # ~ fields = ['num_domains', 'vcpus', 'vcpu_cpu_rate', 'cpu_load', 'cpu_iowait',
        # ~ 'mem_load_rate', 'mem_free_gb', 'mem_cached_rate',
        # ~ 'mem_balloon_rate', 'mem_domains_gb', 'mem_domains_max_gb',
        # ~ 'disk_wr', 'disk_rd', 'disk_wr_reqs', 'disk_rd_reqs',
        # ~ 'net_tx', 'net_rx', 'vcpus_load', 'vcpus_iowait']

        # ~ # (id_hyp,hyp_stats,timestamp)

        # ~ #time_delta = timestamp - self.stats_hyp['started']
        # ~ self.stats_hyp['near_df'] = self.stats_hyp['near_df'].append(pd.DataFrame(hyp_stats,
        # ~ columns=fields,
        # ~ index=[timestamp]))

    def process_domains_stats(self, raw_stats):
        return True
        # ~ if len(self.info) == 0:
        # ~ self.get_hyp_info()
        # ~ d_all_domain_stats = raw_stats['domains']

        # ~ previous_domains = set(self.stats_domains.keys())
        # ~ current_domains  = set(d_all_domain_stats.keys())
        # ~ add_domains      = current_domains.difference(previous_domains)
        # ~ remove_domains   = previous_domains.difference(current_domains)

        # ~ for d in remove_domains:
        # ~ del self.stats_domains[d]
        # ~ del self.stats_raw_domains[d]
        # ~ del self.stats_domains_now[d]
        # ~ # TODO: buen momento para asegurarse que la máquina se quedó en Stopped,
        # ~ # podríamos ahorrarnos esa  comprobación en el thread broom ??

        # ~ #TODO: también es el momento de guardar en histórico las estadísticas de ese dominio,
        # ~ # esto nos permite hacer análisis posterior

        # ~ for d in add_domains:
        # ~ self.stats_domains[d] = {
        # ~ 'started'              : datetime.utcfromtimestamp(raw_stats['time_utc']),
        # ~ 'near_df'              : pd.DataFrame(),
        # ~ 'medium_df'            : pd.DataFrame(),
        # ~ 'long_df'              : pd.DataFrame(),
        # ~ 'boot_df'              : pd.DataFrame(),
        # ~ 'last_timestamp_near'  : False,
        # ~ 'last_timestamp_medium': False,
        # ~ 'last_timestamp_long'  : False,
        # ~ 'means_near'           : False,
        # ~ 'means_medium'         : False,
        # ~ 'means_long'           : False,
        # ~ 'means_all'            : False,
        # ~ 'means_boot'           : False
        # ~ }
        # ~ self.stats_raw_domains[d] = deque(maxlen=self.stats_queue_lenght_domains_raw_stats)
        # ~ self.stats_domains_now[d] = dict()

        # ~ sum_vcpus = 0
        # ~ sum_memory = 0
        # ~ sum_domains = 0
        # ~ sum_memory_max = 0
        # ~ sum_disk_wr = 0
        # ~ sum_disk_rd = 0
        # ~ sum_net_tx = 0
        # ~ sum_net_rx = 0
        # ~ sum_disk_wr_reqs = 0
        # ~ sum_disk_rd_reqs = 0
        # ~ mean_vcpu_load = 0
        # ~ mean_vcpu_iowait = 0

        # ~ for d, raw in d_all_domain_stats.items():

        # ~ raw['stats']['now_utc_time'] = raw_stats['time_utc']
        # ~ raw['stats']['now_datetime'] = datetime.utcfromtimestamp(raw_stats['time_utc'])

        # ~ self.stats_raw_domains[d].append(raw['stats'])

        # ~ if len(self.stats_raw_domains[d]) > 1:

        # ~ sum_domains += 1

        # ~ d_stats = {}

        # ~ current = self.stats_raw_domains[d][-1]
        # ~ previous = self.stats_raw_domains[d][-2]

        # ~ delta = current['now_utc_time'] - previous['now_utc_time']
        # ~ if delta == 0:
        # ~ log.error('same value in now_utc_time, must call get_stats_from_libvirt')
        # ~ break

        # ~ timestamp = datetime.utcfromtimestamp(current['now_utc_time'])
        # ~ d_stats['time_utc'] = current['now_utc_time']

        # ~ sum_vcpus += current['vcpu.current']

        # ~ #d_stats['cpu_load'] = round(((current['cpu.time'] - previous['cpu.time']) / 1000000000 / self.info['cpu_threads'])*100,3)
        # ~ if current.get('cpu.time') and previous.get('cpu.time'):
        # ~ d_stats['cpu_load'] = round((current['cpu.time'] - previous['cpu.time']) / 1000000000 / self.info['cpu_threads'],3)

        # ~ d_balloon={k:v/1024 for k,v in current.items() if k[:5] == 'ballo' }

        # ~ # balloon is running and monitorized if balloon.unused key is disposable
        # ~ if 'balloon.unused' in d_balloon.keys():
        # ~ mem_used    = round((d_balloon['balloon.current']-d_balloon['balloon.unused'])/1024.0, 3)
        # ~ mem_balloon = round(d_balloon['balloon.current'] / 1024.0, 3)
        # ~ mem_max = round(d_balloon['balloon.maximum'] / 1024.0, 3)

        # ~ elif 'balloon.maximum' in d_balloon.keys():
        # ~ mem_used =    round(d_balloon['balloon.maximum'] / 1024.0 ,3)
        # ~ mem_balloon = round(d_balloon['balloon.maximum'] / 1024.0, 3)
        # ~ mem_max = round(d_balloon['balloon.maximum'] / 1024.0, 3)

        # ~ else:
        # ~ mem_used = 0
        # ~ mem_balloon = 0
        # ~ mem_max = 0

        # ~ d_stats['mem_load']    = round(mem_used / (self.info['memory_in_MB']/1024), 2)
        # ~ d_stats['mem_used']    = mem_used
        # ~ d_stats['mem_balloon'] = mem_balloon
        # ~ d_stats['mem_max']     = mem_max

        # ~ sum_memory += mem_used
        # ~ sum_memory_max += mem_max

        # ~ vcpu_total_time = 0
        # ~ vcpu_total_wait = 0

        # ~ for n in range(current['vcpu.current']):
        # ~ try:
        # ~ vcpu_total_time += current['vcpu.' +str(n)+ '.time'] - previous['vcpu.' +str(n)+ '.time']
        # ~ vcpu_total_wait += current['vcpu.' +str(n)+ '.wait'] - previous['vcpu.' +str(n)+ '.wait']
        # ~ except KeyError:
        # ~ vcpu_total_time = 0
        # ~ vcpu_total_wait = 0

        # ~ d_stats['vcpu_load'] = round((vcpu_total_time / (delta * 1e9) / current['vcpu.current'])*100,2)
        # ~ d_stats['vcpu_iowait'] = round((vcpu_total_wait / (delta * 1e9) / current['vcpu.current'])*100,2)

        # ~ total_block_wr = 0
        # ~ total_block_wr_reqs = 0
        # ~ total_block_rd = 0
        # ~ total_block_rd_reqs = 0

        # ~ if 'block.count' in current.keys():
        # ~ for n in range(current['block.count']):
        # ~ try:
        # ~ total_block_wr += current['block.'+str(n)+'.wr.bytes'] - previous['block.'+str(n)+'.wr.bytes']
        # ~ total_block_rd += current['block.'+str(n)+'.rd.bytes'] - previous['block.'+str(n)+'.rd.bytes']
        # ~ total_block_wr_reqs += current['block.'+str(n)+'.wr.reqs'] - previous['block.'+str(n)+'.wr.reqs']
        # ~ total_block_rd_reqs += current['block.'+str(n)+'.rd.reqs'] - previous['block.'+str(n)+'.rd.reqs']
        # ~ except KeyError:
        # ~ total_block_wr = 0
        # ~ total_block_wr_reqs = 0
        # ~ total_block_rd = 0
        # ~ total_block_rd_reqs = 0

        # ~ #KB/s
        # ~ d_stats['disk_wr'] = round(total_block_wr / delta / 1024,3)
        # ~ d_stats['disk_rd'] = round(total_block_rd / delta / 1024,3)
        # ~ d_stats['disk_wr_reqs'] = round(total_block_wr_reqs / delta,3)
        # ~ d_stats['disk_rd_reqs'] = round(total_block_rd_reqs / delta,3)
        # ~ sum_disk_wr      += d_stats['disk_wr']
        # ~ sum_disk_rd      += d_stats['disk_rd']
        # ~ sum_disk_wr_reqs += d_stats['disk_wr_reqs']
        # ~ sum_disk_rd_reqs += d_stats['disk_rd_reqs']

        # ~ total_net_tx = 0
        # ~ total_net_rx = 0

        # ~ if 'net.count' in current.keys():
        # ~ for n in range(current['net.count']):
        # ~ try:
        # ~ total_net_tx += current['net.' +str(n)+ '.tx.bytes'] - previous['net.' +str(n)+ '.tx.bytes']
        # ~ total_net_rx += current['net.' +str(n)+ '.rx.bytes'] - previous['net.' +str(n)+ '.rx.bytes']
        # ~ except KeyError:
        # ~ total_net_tx = 0
        # ~ total_net_rx = 0

        # ~ d_stats['net_tx'] = round(total_net_tx / delta / 1000, 3)
        # ~ d_stats['net_rx'] = round(total_net_rx / delta / 1000, 3)
        # ~ sum_net_tx += d_stats['net_tx']
        # ~ sum_net_rx += d_stats['net_rx']

        # ~ self.stats_domains_now[d] = d_stats.copy()
        # ~ self.update_domain_means_and_data_frames(d, d_stats, timestamp)

        # ~ if len(self.stats_domains_now) > 0:
        # ~ try:
        # ~ mean_vcpu_load = sum([j['vcpu_load'] for j in self.stats_domains_now.values()]) / len(self.stats_domains_now)
        # ~ mean_vcpu_iowait   = sum([j['vcpu_iowait'] for j in self.stats_domains_now.values()]) / len(self.stats_domains_now)
        # ~ except KeyError:
        # ~ mean_vcpu_iowait = 0.0
        # ~ mean_vcpu_load = 0.0

        # ~ return sum_vcpus, sum_memory, sum_domains, sum_memory_max, sum_disk_wr, sum_disk_rd, \
        # ~ sum_disk_wr_reqs, sum_disk_rd_reqs, sum_net_tx, sum_net_rx, mean_vcpu_load, mean_vcpu_iowait

    def update_domain_means_and_data_frames(self, d, d_stats, timestamp):
        return True
        # ~ started = self.stats_domains[d]['started']
        # ~ time_delta_now = timestamp - started

        # ~ fields = "vcpu_load / vcpu_iowait / mem_load / mem_used / mem_balloon / mem_max / " + \
        # ~ "disk_wr / disk_rd / disk_wr_reqs / disk_rd_reqs / net_tx / net_rx"
        # ~ fields = [s.strip() for s in fields.split('/')]

        # ~ self.stats_domains[d]['near_df'] = self.stats_domains[d]['near_df'].append(pd.DataFrame(d_stats,
        # ~ columns=fields,
        # ~ index=[time_delta_now]))
        # ~ if self.stats_domains[d]['means_boot'] is False:
        # ~ if time_delta_now.seconds > self.stats_booting_time:
        # ~ self.stats_domains[d]['boot_df'] = self.stats_domains[d]['near_df'].copy()
        # ~ self.stats_domains[d]['means_boot'] = self.stats_domains[d]['boot_df'].mean().to_dict()

        # ~ # delete samples from near > stats_near_size_window
        # ~ last_time_delta = self.stats_domains[d]['near_df'].tail(1).index[0]
        # ~ index_near_to_delete = self.stats_domains[d]['near_df'][:last_time_delta - pd.offsets.Second(self.stats_near_size_window)].index
        # ~ self.stats_domains[d]['near_df'].drop(index=index_near_to_delete, inplace=True)
        # ~ self.stats_domains[d]['means_near'] = d_stats.copy()
        # ~ self.stats_domains[d]['means_medium'] = self.stats_domains[d]['near_df'].mean().to_dict()

        # ~ # insert new values in medium_df
        # ~ if len(self.stats_domains[d]['medium_df']) == 0:
        # ~ self.stats_domains[d]['means_long'] = self.stats_domains[d]['means_medium'].copy()
        # ~ self.stats_domains[d]['means_total'] = self.stats_domains[d]['means_medium'].copy()
        # ~ if int(time_delta_now.seconds / self.stats_medium_sample_period) >= 1:
        # ~ self.stats_domains[d]['medium_df'] = self.stats_domains[d]['medium_df'].append(
        # ~ pd.DataFrame(self.stats_domains[d]['means_medium'],
        # ~ columns=fields,
        # ~ index=[
        # ~ time_delta_now]))
        # ~ else:
        # ~ last_time_delta_medium = self.stats_domains[d]['medium_df'].tail(1).index[0]

        # ~ if int(time_delta_now.seconds / self.stats_medium_sample_period) > int(
        # ~ last_time_delta_medium.seconds / self.stats_medium_sample_period):

        # ~ self.stats_domains[d]['medium_df'] = self.stats_domains[d]['medium_df'].append(
        # ~ pd.DataFrame(self.stats_domains[d]['means_medium'],
        # ~ columns=fields,
        # ~ index=[
        # ~ time_delta_now]))

        # ~ index_medium_to_delete = self.stats_domains[d]['medium_df'][:last_time_delta_medium - pd.offsets.Second(self.stats_medium_size_window)].index
        # ~ self.stats_domains[d]['medium_df'].drop(index=index_medium_to_delete, inplace=True)

        # ~ self.stats_domains[d]['means_long'] = self.stats_domains[d]['medium_df'].mean().to_dict()

        # ~ if len(self.stats_domains[d]['long_df']) == 0:
        # ~ self.stats_domains[d]['means_total'] = self.stats_domains[d]['means_long'].copy()

        # ~ if int(time_delta_now.seconds / self.stats_long_sample_period) >= 1:
        # ~ self.stats_domains[d]['long_df'] = self.stats_domains[d]['long_df'].append(
        # ~ pd.DataFrame(self.stats_domains[d]['means_long'],
        # ~ columns=fields,
        # ~ index=[
        # ~ time_delta_now]))
        # ~ else:
        # ~ last_time_delta_long = self.stats_domains[d]['long_df'].tail(1).index[0]

        # ~ if int(time_delta_now.seconds / self.stats_long_sample_period) > int(
        # ~ last_time_delta_long.seconds / self.stats_long_sample_period):
        # ~ self.stats_domains[d]['long_df'] = self.stats_domains[d]['long_df'].append(
        # ~ pd.DataFrame(self.stats_domains[d]['means_long'],
        # ~ columns=fields,
        # ~ index=[
        # ~ time_delta_now]))

        # ~ index_long_to_delete = self.stats_domains[d][
        # ~ 'long_df'][: last_time_delta_long - pd.offsets.Second(
        # ~ self.stats_long_size_window)].index
        # ~ self.stats_domains[d]['long_df'].drop(index=index_long_to_delete, inplace=True)

        # ~ self.stats_domains[d]['means_total'] = self.stats_domains[d]['long_df'].mean().to_dict()

    def create_stats_vars(self, testing=True):
        return True
        # ~ self.stats_queue_lenght_hyp_raw_stats = 3
        # ~ self.stats_queue_lenght_domains_raw_stats = 3

        # ~ self.stats_polling_interval = 5

        # ~ self.stats_booting_time = 120
        # ~ self.stats_near_size_window = 300
        # ~ self.stats_medium_size_window = 2 * 3600
        # ~ self.stats_long_size_window = 24 * 3600

        # ~ self.stats_near_sample_period = self.stats_polling_interval
        # ~ self.stats_medium_sample_period = 60
        # ~ self.stats_long_sample_period = 1800

        # ~ if testing is True:
        # ~ self.stats_polling_interval = 1

        # ~ self.stats_booting_time = 20
        # ~ self.stats_near_size_window = 30
        # ~ self.stats_medium_size_window = 120
        # ~ self.stats_long_size_window = 240

        # ~ self.stats_near_sample_period = self.stats_polling_interval
        # ~ self.stats_medium_sample_period = 10
        # ~ self.stats_long_sample_period = 60

        # ~ self.stats_hyp_now = dict()
        # ~ self.stats_domains_now = dict()
        # ~ self.stats_raw_hyp = deque(maxlen=self.stats_queue_lenght_hyp_raw_stats)
        # ~ self.stats_raw_domains = dict()

        # ~ #Pandas dataframe
        # ~ self.stats_hyp = {
        # ~ 'started'     : False,
        # ~ 'near_df'     : pd.DataFrame(),
        # ~ 'medium_df'   : pd.DataFrame(),
        # ~ 'long_df'     : pd.DataFrame(),
        # ~ 'means_near'  : False,
        # ~ 'means_medium': False,
        # ~ 'means_long'  : False,
        # ~ }

        # ~ #Dictionary of pandas dataframes
        # ~ self.stats_domains = dict()

        # ~ #Thread to polling stats
        # ~ self.polling_thread = False

    def launch_thread_status_polling(self, polling_interval=0):
        self.polling_thread = self.PollingStats(self, polling_interval)
        self.polling_thread.daemon = True
        self.polling_thread.start()

    class PollingStats(threading.Thread):
        def __init__(self, hyp_obj, polling_interval=0, stop=False):
            threading.Thread.__init__(self)
            self.name = "PollingStats_{}".format(hyp_obj.hostname)
            self.hyp_obj = hyp_obj
            if polling_interval == 0:
                self.polling_interval = self.stats_polling_interval
            else:
                self.polling_interval = polling_interval
            self.stop = stop
            self.tid = False

        def run(self):
            self.tid = get_tid()
            log.info("starting thread: {} (TID {})".format(self.name, self.tid))
            while self.stop is not True:
                self.hyp_obj.get_load()
                interval = 0.0
                while interval < self.polling_interval:
                    time.sleep(0.1)
                    interval += 0.1
                    if self.stop is True:
                        break

    def get_load(self):
        if len(self.info) == 0:
            self.get_hyp_info()

        raw_stats = self.get_stats_from_libvirt()

        if raw_stats is False:
            return False

        domains_with_stats = list(raw_stats["domains"].keys())
        # broom action: domains that are started or stopped in stats that have errors in database
        self.update_domains_started_and_stopped(domains_with_stats)

        self.process_hypervisor_stats(raw_stats)

        if len(self.stats_hyp_now) > 0:
            self.send_stats()

        return True

    def update_domains_started_and_stopped(self, domains_with_stats):
        if self.id_hyp_rethink is None:
            try:
                self.id_hyp_rethink = get_id_hyp_from_uri(
                    hostname_to_uri(self.hostname, user=self.user, port=self.port)
                )
            except Exception as e:
                logs.exception_id.debug("0035")
                log.error("error when hypervisor have not rethink id. {}".format(e))
                return False
        l_all_domains = get_domains_with_status_in_list(
            list_status=["Started", "Shutting-down", "Stopped", "Failed"]
        )
        for d in l_all_domains:
            if d["id"] in domains_with_stats:
                if d["status"] == "Started" or d["status"] == "Shutting-down":
                    # if status started check if has the same hypervisor
                    if d["hyp_started"] != self.id_hyp_rethink:
                        log.error(
                            f"Domain {d['id']} started in hypervisor ({self.id_hyp_rethink}) but database says that is started in {d['hyp_started']} !! "
                        )
                        update_domain_status(
                            status=d["status"],
                            id_domain="_admin_downloaded_tetros",
                            detail=f"Started in other hypervisor!! {self.id_hyp_rethink}. Updated by status thread",
                            hyp_id=self.id_hyp_rethink,
                        )
                else:
                    # if status is Stopped or Failed update, the domain is started
                    log.info(
                        "Domain is started in {self.id_hyp_rethink} but in database was Stopped or Failed, updated by status thread"
                    )
                    update_domain_status(
                        status="Started",
                        id_domain="_admin_downloaded_tetros",
                        detail=f"Domain is started in {self.id_hyp_rethink} but in database was Stopped or Failed, updated by status thread",
                        hyp_id=self.id_hyp_rethink,
                    )

            elif d["hyp_started"] == self.id_hyp_rethink:
                # Domain is started in this hypervisor in database, but is stopped
                if d["status"] == "Started":
                    update_domain_status(
                        status="Stopped",
                        id_domain="_admin_downloaded_tetros",
                        detail=f"Domain is stopped in {self.id_hyp_rethink} but in database was Started, updated by status thread",
                    )

    def send_stats(self):
        # hypervisors
        send_stats_to_rethink = True
        if self.id_hyp_rethink is None:
            # self.id_hyp_rethink = get_id_hyp_from_uri('qemu+ssh://root@isard-hypervisor:22/system')
            self.id_hyp_rethink = get_id_hyp_from_uri(
                hostname_to_uri(self.hostname, user=self.user, port=self.port)
            )
        if send_stats_to_rethink:
            update_actual_stats_hyp(self.id_hyp_rethink, self.stats_hyp_now)

            for id_domain, s in self.stats_domains_now.items():
                means = {
                    "near": self.stats_domains[id_domain].get("means_near", False),
                    "medium": self.stats_domains[id_domain].get("means_medium", False),
                    "long": self.stats_domains[id_domain].get("means_long", False),
                    "total": self.stats_domains[id_domain].get("means_total", False),
                    "boot": self.stats_domains[id_domain].get("means_boot", False),
                }
                update_actual_stats_domain(id_domain, s, means)
            # for (h in )
