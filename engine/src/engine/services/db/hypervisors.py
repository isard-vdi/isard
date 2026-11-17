import threading
import time
from datetime import datetime

import pytz
from isardvdi_common.lib.gpu_nvlink import reservable_total_units
from isardvdi_common.lib.gpu_pool_policy import (
    PLACEMENT_DEFAULT,
    apply_pending,
    order_free_cards,
    profile_suffix_from_id,
)
from isardvdi_common.schemas.hypervisor import HypervisorStatus
from rethinkdb import r
from rethinkdb.errors import ReqlNonExistenceError

from engine.services.db import (
    MAX_LEN_PREV_STATUS_HYP,
    cleanup_hypervisor_gpus,
    close_rethink_connection,
    new_rethink_connection,
    rethink_conn,
)
from engine.services.db.domains import get_vgpus_mdevs
from engine.services.lib.mem_stats import get_hyper_free_ram_kb
from engine.services.log import log, logs

# ─── Ephemeral hypervisor thread status (engine-process RAM) ────────────────
#
# thread_status used to be a RethinkDB column on the hypervisors table but was
# only ever read by this engine process and always reset to Stopped on boot by
# update_all_hyps_status(), so its DB persistence was architecturally
# meaningless. It is now engine-process RAM only — on restart the dict starts
# empty, which correctly represents "no worker / disk_operations threads are
# running in this process yet". The lock guards the small number of writer
# threads (orchestrator main loop, hyp worker threads, disk operations
# threads).

_thread_status_ram = {}
_thread_status_lock = threading.Lock()

_DEFAULT_THREAD_STATUS = {"worker": "Stopped", "disk_operations": "Stopped"}


def get_hyp_thread_status(hyp_id):
    """Return a snapshot (copy) of the hypervisor's thread status from engine RAM.

    If the hypervisor has never had a thread launched in this engine process,
    returns the default Stopped/Stopped dict so callers can always treat the
    result as a populated dict.
    """
    with _thread_status_lock:
        return dict(_thread_status_ram.get(hyp_id, _DEFAULT_THREAD_STATUS))


def remove_hyp_thread_status(hyp_id):
    """Drop a hypervisor's thread status from engine RAM.

    Called when the hypervisor row is deleted from the database so stale
    entries don't pile up across the lifetime of the engine process.
    """
    with _thread_status_lock:
        _thread_status_ram.pop(hyp_id, None)


def get_cluster_guest_mtu():
    """Tenant-overlay guest MTU ceiling published by the API per hypervisor.

    The cluster is homogeneous (same INFRASTRUCTURE_MTU / GENEVE_ONLY_INFRA
    across nodes), so any Online hypervisor's ``vpn.guest_mtu`` is the
    cluster value. Returns the int ceiling, or ``None`` when no Online
    hypervisor publishes it (older/mixed-version cluster, fresh install,
    or DB error) — callers must then emit unchanged XML (no regression).
    """
    with rethink_conn() as r_conn:
        try:
            out = list(
                r.table("hypervisors")
                .filter({"status": "Online"})
                .filter(lambda h: h["vpn"]["guest_mtu"].default(False).ne(False))
                .pluck({"vpn": "guest_mtu"})
                .limit(1)
                .run(r_conn)
            )
        except Exception:
            return None
    try:
        return int(out[0]["vpn"]["guest_mtu"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _set_hyp_thread_type_status(hyp_id, thread_type, status):
    """Atomically set a single thread_type ('worker' or 'disk_operations') for a hyp."""
    with _thread_status_lock:
        entry = _thread_status_ram.setdefault(hyp_id, dict(_DEFAULT_THREAD_STATUS))
        entry[thread_type] = status


def get_hypervisor(hyp_id):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        try:
            out = rtable.get(hyp_id).run(r_conn)
        except:
            return None

    return out


def update_hyp_thread_status(thread_type, hyp_id, status):
    """Update the engine-process RAM copy of a hypervisor's thread status.

    thread_status is NOT persisted to the database — see the module-level
    comment on _thread_status_ram. This function still performs the DB-side
    effects that depend on the new state (auto-transition the hypervisor to
    Offline when a thread dies, delete the row when all threads are Stopped
    and the hypervisor is in Deleting state). Those side effects read
    'status' and 'capabilities' from the DB (which ARE persisted) and the
    up-to-date thread_status from RAM.
    """
    if thread_type not in ("worker", "disk_operations"):
        return False
    if status not in ("Started", "Stopped", "Starting", "Stopping", "Deleting"):
        return False

    _set_hyp_thread_type_status(hyp_id, thread_type, status)
    ts = get_hyp_thread_status(hyp_id)

    if status != "Started":
        try:
            with rethink_conn() as conn:
                d = (
                    r.table("hypervisors")
                    .get(hyp_id)
                    .pluck("status", "capabilities")
                    .run(conn)
                )
        except Exception:
            # hypervisor not found. It is weird that it happens.
            return False
        if not d:
            return False
        status_hyp = d.get("status")
        if status_hyp == "Online":
            update_hyp_status(
                hyp_id,
                "Offline",
                f"thread {thread_type} is not Started. Status of thread: {status}",
            )
        elif status_hyp == "Deleting":
            caps = d.get("capabilities", {}) or {}

            ko_disk_operations = False
            if caps.get("disk_operations", False) is True:
                if ts.get("disk_operations", "") == "Stopped":
                    ko_disk_operations = True
            elif caps.get("disk_operations", True) is False:
                ko_disk_operations = True

            ko_worker = False
            if caps.get("hypervisor", False) is True:
                if ts.get("worker", "") == "Stopped":
                    ko_worker = True
            elif caps.get("hypervisor", True) is False:
                ko_worker = True

            if ko_worker and ko_disk_operations:
                cleanup_hypervisor_gpus(hyp_id)
                remove_hyp_thread_status(hyp_id)
                with rethink_conn() as conn:
                    return r.table("hypervisors").get(hyp_id).delete().run(conn)

    elif status == "Started":
        try:
            with rethink_conn() as conn:
                d = r.table("hypervisors").get(hyp_id).pluck("capabilities").run(conn)
        except Exception:
            return True
        if not d:
            return True
        caps = d.get("capabilities", {}) or {}

        ok_disk_operations = False
        if caps.get("disk_operations", False) is True:
            if ts.get("disk_operations", "") == "Started":
                ok_disk_operations = True
        elif caps.get("disk_operations", True) is False:
            ok_disk_operations = True

        ok_worker = False
        if caps.get("hypervisor", False) is True:
            if ts.get("worker", "") == "Started":
                ok_worker = True
        elif caps.get("hypervisor", True) is False:
            ok_worker = True

        if ok_worker and ok_disk_operations:
            logs.workers.info(
                f"All threads for hyp are started in hypervisor: {hyp_id}"
            )
    return True


def update_hyp_status(id, status, detail="", uri=""):
    # INFO TO DEVELOPER: TODO debería pillar el estado anterior del hypervisor y ponerlo en un campo,
    # o mejor aún, guardar un histórico con los tiempos de cambios en un diccionario que
    # en python puede ser internamente una cola de X elementos (número de elementos de configuración)
    # como una especie de log de cuando cambio de estado

    # INFO TO DEVELOPER: pasarlo a una función en functions
    # Legacy states no longer emitted: 'TryConnection', 'ReadyToStart',
    # 'StartingThreads', 'Blocked', 'DestroyingDomains', 'StoppingThreads'.
    defined_status = [s.value for s in HypervisorStatus]
    if status == "Error":
        pass
    if status in defined_status:
        if len(uri) > 0:
            dict_update = {"status": status, "uri": uri}
        else:
            dict_update = {"status": status}
        with rethink_conn() as conn:
            d = (
                r.table("hypervisors")
                .get(id)
                .pluck("status", "status_time", "prev_status", "detail", "capabilities")
                .run(conn)
            )

        if status == "Online":
            dict_update["cap_status"] = {
                "hypervisor": d.get("capabilities", {}).get("hypervisor", False),
                "disk_operations": d.get("capabilities", {}).get(
                    "disk_operations", False
                ),
            }
        else:
            dict_update["cap_status"] = {
                "hypervisor": False,
                "disk_operations": False,
            }
        if "status" in d.keys():
            if "prev_status" not in d.keys():
                dict_update["prev_status"] = []

            else:
                if type(d["prev_status"]) is list:
                    dict_update["prev_status"] = d["prev_status"]
                else:
                    dict_update["prev_status"] = []

            d_old_status = {}
            d_old_status["status"] = d["status"]
            if "detail" in d.keys():
                d_old_status["detail"] = d["detail"]
            else:
                d_old_status["detail"] = ""
            if "status_time" in d.keys():
                d_old_status["status_time"] = d["status_time"]

            dict_update["prev_status"].insert(0, d_old_status)
            dict_update["prev_status"] = dict_update["prev_status"][
                :MAX_LEN_PREV_STATUS_HYP
            ]

        now = int(time.time())
        dict_update["status_time"] = now

        # if len(detail) == 0:
        #     rtable.filter({'id':id}).\
        #           update(dict_update).\
        #           run(r_conn)
        #     # rtable.filter({'id':id}).\
        #     #       replace(r.row.without('detail')).\
        #     #       run(r_conn)
        #     close_rethink_connection(r_conn)
        #
        # else:
        dict_update["detail"] = str(detail)
        with rethink_conn() as conn:
            r.table("hypervisors").get(id).update(dict_update).run(conn)

    else:
        log.error("hypervisor status {} is not defined".format(status))
        return False


def update_hyp_degraded_status(hyp_id, is_degraded, reason=None, source=None):
    """Update hypervisor degraded state.

    When degraded:
        - Set cap_status = {hypervisor: False, disk_operations: False}
        - Keep status = "Online" (still connected, just slow)
        - Set degraded = {is_degraded: True, reason: "...", since: timestamp}

    When recovered:
        - Restore cap_status from capabilities
        - Clear degraded field

    Args:
        hyp_id: Hypervisor ID
        is_degraded: True to mark as degraded, False to recover
        reason: Reason for degradation (e.g., "slow_response", "timeout")
        source: Who alone may tell the degradation is over (e.g.
            DEGRADED_BY_HOST_ERRORS), or None when any check that passes may
    """
    with rethink_conn() as conn:
        if is_degraded:
            # Mark as degraded - exclude from balancer
            update_data = {
                "cap_status": {
                    "hypervisor": False,
                    "disk_operations": False,
                },
                "degraded": {
                    "is_degraded": True,
                    "reason": reason or "unknown",
                    "since": int(time.time()),
                    "source": source,
                },
            }
            logs.workers.warning(f"[{hyp_id}] Hypervisor marked as DEGRADED: {reason}")
            # a new reason for the same degradation keeps when it started
            fresh = update_data
            update_data = lambda row: r.expr(fresh).merge(
                r.branch(
                    row["degraded"]["is_degraded"].default(False).eq(True)
                    & row["degraded"]["since"].default(None).ne(None),
                    {"degraded": {"since": row["degraded"]["since"]}},
                    {},
                )
            )
        else:
            # Recover - restore cap_status from capabilities
            hyp = r.table("hypervisors").get(hyp_id).pluck("capabilities").run(conn)
            capabilities = hyp.get("capabilities", {})

            update_data = {
                "cap_status": {
                    "hypervisor": capabilities.get("hypervisor", False),
                    "disk_operations": capabilities.get("disk_operations", False),
                },
                "degraded": {
                    "is_degraded": False,
                    "reason": None,
                    "since": None,
                    "source": None,
                },
            }
            logs.workers.info(f"[{hyp_id}] Hypervisor recovered from degraded state")

        r.table("hypervisors").get(hyp_id).update(update_data).run(conn)


def get_degraded_hyp_ids():
    """Return the set of hypervisor IDs currently marked as degraded in DB."""
    with rethink_conn() as conn:
        return set(
            r.table("hypervisors")
            .filter({"degraded": {"is_degraded": True}})
            .get_field("id")
            .run(conn)
        )


# libvirt keeps answering a host whose filesystem fails: only its worker can clear it
DEGRADED_BY_HOST_ERRORS = "host_errors"


def any_check_may_clear(degraded):
    """Whether a passing check may clear this ``degraded`` field."""
    degraded = degraded or {}
    return (
        degraded.get("is_degraded") is True
        and degraded.get("source") != DEGRADED_BY_HOST_ERRORS
    )


def get_degraded_hyp_ids_any_check_may_clear():
    """Degraded hypervisor IDs whose degradation a passing check may clear.

    Leaves out the ones degraded for host errors (DEGRADED_BY_HOST_ERRORS).
    """
    with rethink_conn() as conn:
        rows = list(
            r.table("hypervisors")
            .filter({"degraded": {"is_degraded": True}})
            .pluck("id", "degraded")
            .run(conn)
        )
    return {row["id"] for row in rows if any_check_may_clear(row.get("degraded"))}


def get_hyps_health(hyp_ids):
    if not hyp_ids:
        return {}
    with rethink_conn() as conn:
        rows = list(
            r.table("hypervisors").get_all(*hyp_ids).pluck("id", "health").run(conn)
        )
    return {row["id"]: row.get("health") for row in rows}


def update_hyp_libvirt_warning(hyp_id, slow_count=None, avg_ms=None, clear=False):
    """Update hypervisor libvirt_warning field for webapp display.

    This shows the warning state (slow but still usable) in the webapp.

    Args:
        hyp_id: Hypervisor ID
        slow_count: Number of slow responses in detection window
        avg_ms: Average response time in milliseconds
        clear: If True, clear the warning field
    """
    with rethink_conn() as conn:
        if clear:
            update_data = {
                "libvirt_warning": None,
            }
        else:
            update_data = {
                "libvirt_warning": {
                    "slow_count": slow_count or 0,
                    "avg_ms": avg_ms or 0,
                    "last_slow": int(time.time()),
                },
            }
        r.table("hypervisors").get(hyp_id).update(update_data).run(conn)


def get_id_hyp_from_uri(uri):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        l = list(rtable.filter({"uri": uri}).pluck("id").run(r_conn))
    if len(l) > 0:
        return l[0]["id"]
    else:
        log.error(
            "function: {} uri {} not defined in hypervisors table".format(
                str(__name__), uri
            )
        )


def get_hyp_hostnames_online():
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        l = list(
            rtable.filter({"enabled": True, "status": "Online"})
            .pluck("id", "hostname")
            .run(r_conn)
        )
    log.debug(l)
    if len(l) > 0:
        hyps_hostnames = {d["id"]: d["hostname"] for d in l}

        return hyps_hostnames
    else:
        return dict()


def update_uri_hyp(hyp_id, uri):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        out = rtable.get(hyp_id).update({"uri": uri}).run(r_conn)
    return out


def get_hyp_machine_types(hyp_id):
    """What the chosen hypervisor's emulator accepts as a machine type.

    Written by apiv4 when the hypervisor enables itself and reports what its
    libvirt says. Read here rather than threaded through the
    balancer's ``extra_info`` because it is needed on every start, GPU or not.

    Returns the accepted machine list, or ``[]`` when the row carries none --
    an older hypervisor image that never reported, or one whose probe failed.
    An empty list means "we do not know" and callers must leave the domain
    alone; it never means the hypervisor supports nothing.
    """
    r_conn = new_rethink_connection()
    try:
        out = r.table("hypervisors").get(hyp_id).pluck("machine_types").run(r_conn)
    except ReqlNonExistenceError:
        return []
    except Exception:
        return []
    finally:
        close_rethink_connection(r_conn)
    return ((out or {}).get("machine_types") or {}).get("machines") or []


def get_hyp_pci_numa_nodes(hyp_id):
    """Host NUMA node of each PCI device of the hypervisor, keyed by its BDF."""
    r_conn = new_rethink_connection()
    try:
        out = r.table("hypervisors").get(hyp_id).pluck("pci_devices").run(r_conn)
    except Exception:
        return {}
    finally:
        close_rethink_connection(r_conn)
    return {
        bdf.lower(): dev["numa_node"]
        for bdf, dev in ((out or {}).get("pci_devices") or {}).items()
        if isinstance(dev, dict) and dev.get("numa_node") is not None
    }


def get_hyp_info(hyp_id):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        try:
            out = rtable.get(hyp_id).pluck("info", "min_free_mem_gb").run(r_conn)
        except ReqlNonExistenceError:
            return False

    min_free_mem_gb = out.get("min_free_mem_gb", 0)
    if min_free_mem_gb is None or min_free_mem_gb is False:
        min_free_mem_gb = 0
    if "info" in out.keys():
        if type(out["info"]) is dict and len(out["info"]) > 0:
            out["info"]["min_free_mem_gb"] = min_free_mem_gb
            return out["info"]

    return out.get("info", False)


def get_hyp_status(hyp_id):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        try:
            out = rtable.get(hyp_id).pluck("status").run(r_conn)
        except ReqlNonExistenceError:
            return False

    return out["status"]


def get_hyp_system_info():
    with rethink_conn() as r_conn:
        try:
            hypers = list(
                r.table("hypervisors")
                .pluck(
                    "id",
                    "status",
                    "capabilities",
                    "only_forced",
                    "stats",
                    "min_free_mem_gb",
                    "gpu_only",
                )
                .run(r_conn)
            )
        except:
            return []

    return hypers


def get_hyp_hostname_from_id(id):
    """Get hypervisor connection info by ID.

    Returns:
        Tuple of (hostname, port, user, nvidia_enabled, init_vgpu_profiles)
    """
    try:
        with rethink_conn() as conn:
            l = (
                r.table("hypervisors")
                .get(id)
                .pluck(
                    "hostname",
                    "port",
                    "user",
                    "nvidia_enabled",
                    "init_vgpu_profiles",
                )
                .run(conn)
            )
    except ReqlNonExistenceError:
        return False, False, False, False, False
    if len(l) > 0:
        if l.__contains__("user") and l.__contains__("port"):
            return (
                l["hostname"],
                l["port"],
                l["user"],
                l.get("nvidia_enabled", False),
                l.get("init_vgpu_profiles", False),
            )

        else:
            log.error(
                "hypervisor {} does not contain user or port in database".format(id)
            )
            return False, False, False, False, False
    else:
        return False, False, False, False, False


def get_hypers_ids_with_status(status):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")
        l = list(rtable.filter({"status": status}).pluck("id").run(r_conn))
    if len(l) > 0:
        hypers = [d["id"] for d in l]
    else:
        hypers = []

    return hypers


def get_hypers_enabled_with_capabilities_status():
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")

        hypers = list(
            rtable.filter({"enabled": True})
            .pluck("capabilities", "status", "id")
            .run(r_conn)
        )

    # thread_status lives in engine-process RAM, not the DB — merge it in here
    # so callers that expect d_hyp["thread_status"] keep working unchanged.
    for h in hypers:
        h["thread_status"] = get_hyp_thread_status(h["id"])
    return hypers


def get_hyp_hostname_user_port_from_id(id):
    with rethink_conn() as r_conn:
        # default({}) returns the documented False for a missing row; real errors still raise
        l = (
            r.table("hypervisors")
            .get(id)
            .pluck("hostname", "user", "port")
            .default({})
            .run(r_conn)
        )

    if len(l) > 0:
        if l.__contains__("user") and l.__contains__("port"):
            return l
        else:
            log.error(
                "hypervisor {} does not contain user or port in database".format(id)
            )
            return False
    else:
        return False


def update_all_hyps_status(reset_status="Offline"):
    """Reset the DB-persisted hypervisor state on engine boot and clear RAM.

    thread_status is engine-process RAM only (see module-level comment); on
    boot the in-memory dict is wiped, which correctly represents "no worker /
    disk_operations threads running in this process yet". The DB update only
    touches fields that ARE persisted.
    """
    with rethink_conn() as r_conn:
        results = (
            r.table("hypervisors")
            .update(
                {
                    "status": reset_status,
                    "degraded": {"is_degraded": False, "reason": None, "since": None},
                    "libvirt_warning": None,
                }
            )
            .run(r_conn)
        )
    with _thread_status_lock:
        _thread_status_ram.clear()
    return results


def get_pool_hypers_conf(id_pool="default"):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors_pools")

        result = rtable.get(id_pool).run(r_conn)

    return result


def get_hypers_online(
    id_pool="default",
    forced_hyp=None,
    favourite_hyp=None,
    storage_pool_id=None,
):
    with rethink_conn() as r_conn:
        hypers_online = list(
            r.table("hypervisors")
            .filter({"status": "Online", "capabilities": {"hypervisor": True}})
            .filter(r.row["hypervisors_pools"].contains(id_pool))
            .pluck(
                "id",
                "only_forced",
                "gpu_only",
                "storage_pools",
                "enabled_storage_pools",
                "virt_pools",
                "enabled_virt_pools",
                "info",
                "stats",
                "mountpoints",
                "min_free_mem_gb",
                "min_free_gpu_mem_gb",
                "hugepages_info",
                "pci_devices",  # sysfs-keyed map used to look up gpu_numa_node
                "numa_topology",  # libvirt-validated cells (set by enable_hyper)
                "libvirt_warning",  # Include warning state for balancer
                "degraded",  # Include degraded state for webapp display
                "cap_status",  # Include cap_status for balancer operation
                "gpu_warnings",  # GPU configuration issues for admin display
            )
            .run(r_conn)
        )

    # exclude gpu_only as this function is for non gpu desktops
    hypers_online = [h for h in hypers_online if not h.get("gpu_only")]

    hypers_online = [
        hyp
        for hyp in hypers_online
        if storage_pool_id
        in hyp.get(
            "enabled_virt_pools",
            hyp.get("virt_pools", hyp.get("storage_pools", []))
            and storage_pool_id
            in hyp.get("enabled_storage_pools", hyp.get("storage_pools", [])),
        )
    ]

    return filter_available_hypers(
        hypers_online,
        forced_hyp=forced_hyp,
        favourite_hyp=favourite_hyp,
        exclude_gpu=True,
        exclude_outofmem=True,
    )


def filter_degraded_hypers(hypers_online):
    """Drop degraded hypervisors; with none left there is nowhere to start."""
    healthy = [
        h for h in hypers_online if not (h.get("degraded") or {}).get("is_degraded")
    ]
    if len(healthy) != len(hypers_online):
        logs.workers.warning(
            "Degraded hypervisors excluded from placement: %s"
            % sorted(h["id"] for h in hypers_online if h not in healthy)
        )
    return healthy


def filter_available_hypers(
    hypers_online,
    forced_hyp=None,
    favourite_hyp=None,
    exclude_gpu=False,
    exclude_outofmem=True,
):
    hypers_online = filter_degraded_hypers(hypers_online)

    # exclude hypers with low memory (HYPER_FREE_MEM)
    if exclude_outofmem:
        hypers_online = filter_outofmem_hypers(hypers_online)

    # exclude hypers with gpu
    # NOTE: we are not excluding gpu when we are looking for disk operations,
    #       we are only excluding gpu when we are looking for hypervisors
    if exclude_gpu:
        # Hypers with mem ram reserved for gpu guests should be dynamic
        hypers_online = [
            h
            for h in hypers_online
            if int(h.get("min_free_gpu_mem_gb", 0)) == 0
            and not h.get("gpu_only", False)
        ] + [h for h in hypers_online if int(h.get("min_free_gpu_mem_gb", 0)) != 0]

    # check if forced_hyp is online - return it regardless of warning state
    if forced_hyp:
        forced_hyp_found = [h for h in hypers_online if h["id"] in forced_hyp]
        if len(forced_hyp_found):
            return forced_hyp_found
        return []

    # exclude hypers with min_free_gpu_mem_gb > 0 if there is more than one online
    hypers_online = filter_outofGPUmem_hypers(hypers_online)

    # exclude now hypers only_forced
    hypers_online = [h for h in hypers_online if not h.get("only_forced")]

    if favourite_hyp:
        favourite_hyp_found = [h for h in hypers_online if h["id"] in favourite_hyp]
        if len(favourite_hyp_found):
            return favourite_hyp_found

    # Prefer hypervisors without libvirt_warning (healthy over warned)
    # Fall back to warned hypervisors if no healthy ones available
    hypers_online = filter_warned_hypers(hypers_online)

    return hypers_online


def filter_warned_hypers(hypers_online):
    """Filter hypervisors to prefer healthy ones over warned ones.

    Hypervisors with libvirt_warning are still usable but are experiencing
    slow responses. We prefer healthy hypervisors but use warned ones if
    no alternatives are available.

    Args:
        hypers_online: List of hypervisor dicts

    Returns:
        List of hypervisors, preferring healthy ones
    """
    if not hypers_online:
        return []

    # Separate healthy and warned hypervisors
    healthy = [h for h in hypers_online if not h.get("libvirt_warning")]
    warned = [h for h in hypers_online if h.get("libvirt_warning")]

    # If healthy hypervisors available, use only those
    if healthy:
        if warned:
            logs.workers.debug(
                f"Preferring {len(healthy)} healthy hypervisors over "
                f"{len(warned)} warned hypervisors"
            )
        return healthy

    # No healthy hypervisors, fall back to warned
    if warned:
        logs.workers.warning(
            f"No healthy hypervisors available, using {len(warned)} warned hypervisors"
        )
        return warned

    return hypers_online


def filter_outofGPUmem_hypers(hypers_online):
    # At least one hyper will be kept for everything if there is only one
    # Here we've got also the only forceds
    if len(hypers_online) == 1:
        hyper = hypers_online[0]
        if int(hyper.get("min_free_gpu_mem_gb", 0)) != 0 and hyper.get(
            "gpu_only", False
        ):
            with rethink_conn() as r_conn:
                rtable = r.table("hypervisors")
                rtable.get(hyper["id"]).update({"gpu_only": False}).run(r_conn)
        return hypers_online

    # Now we are sure that there are at least two hypers
    hypers_with_ram = []
    for hyper in hypers_online:
        # Not reserved memory for gpu guests
        if int(hyper.get("min_free_gpu_mem_gb", 0)) == 0:
            hypers_with_ram.append(hyper)
            continue
        if (
            get_hyper_free_ram_kb(hyper)
            > int(hyper.get("min_free_gpu_mem_gb", 0)) * 1048576
            + int(hyper.get("min_free_mem_gb", 0)) * 1048576
        ):
            # Hypervisor has enough memory for gpu guests and normal guests. only_gpu = False
            hypers_with_ram.append(hyper)
            if hyper.get("gpu_only", False):
                with rethink_conn() as r_conn:
                    rtable = r.table("hypervisors")
                    rtable.get(hyper["id"]).update({"gpu_only": False}).run(r_conn)
        else:
            # Hypervisor has not enough memory for gpu guests. only_gpu = True
            if not hyper.get("gpu_only", False):
                with rethink_conn() as r_conn:
                    rtable = r.table("hypervisors")
                    rtable.get(hyper["id"]).update({"gpu_only": True}).run(r_conn)
    return hypers_with_ram


def filter_outofmem_hypers(hypers_online):
    # HYPER_FREEMEM reserves grantable memory ("Maximum memory for starting
    # guests = Hypervisor memory - HYPER_FREEMEM", isardvdi.cfg.example), so it
    # gates on the hugepages-aware free, as the webapp and rata already do.
    hypers_with_ram = []
    for hyper in hypers_online:
        if (
            get_hyper_free_ram_kb(hyper)
            >= int(hyper.get("min_free_mem_gb", 0)) * 1048576
        ):
            hypers_with_ram.append(hyper)
        else:
            logs.workers.error(
                "Hyper %s removed from start desktops pool because low free ram. %s"
                % (
                    hyper["id"],
                    hyper,
                )
            )
    if not len(hypers_with_ram):
        logs.workers.error(
            "No hypers left with ram available to start desktops from %s active."
            % len(hypers_online)
        )
        return []
    logs.workers.debug("--------------------------------------")
    logs.workers.debug(
        "hypers_with_ram: %s"
        % {h["id"]: get_hyper_free_ram_kb(h) for h in hypers_with_ram}
    )
    logs.workers.debug("--------------------------------------")
    return hypers_with_ram


def _expand_cpu_ranges(cpulist):
    """Expand a Linux cpulist string ("0-47,96-143") into a set of CPU ids.

    Tolerant of empties / spaces / malformed parts (skipped). Used to map a
    desktop's pinned cpuset onto a host NUMA node whose cpulist may be
    non-contiguous (e.g. SMT siblings live in a second range).
    """
    out = set()
    if not cpulist:
        return out
    for part in str(cpulist).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            try:
                out.update(range(int(lo), int(hi) + 1))
            except ValueError:
                continue
        else:
            try:
                out.add(int(part))
            except ValueError:
                continue
    return out


def _resolve_numa_node_for_cpuset(numa_nodes, cpuset):
    """Return the NUMA node id (int) whose cpulist best covers ``cpuset``.

    ``numa_nodes`` is ``numa_topology["nodes"]`` ({node_id: {"cpulist": ...}}).
    Picks the node with the largest overlap with the desktop's pinned cpuset.
    Returns None when nothing is resolvable (no cpuset, no topology, no overlap)
    so the caller falls back to its default placement.
    """
    want = _expand_cpu_ranges(cpuset)
    if not want or not numa_nodes:
        return None
    best, best_overlap = None, 0
    for nid, nd in numa_nodes.items():
        overlap = len(want & _expand_cpu_ranges((nd or {}).get("cpulist")))
        if overlap > best_overlap:
            best_overlap, best = overlap, nid
    if best is None:
        return None
    try:
        return int(best)
    except (TypeError, ValueError):
        return None


def _eligible_cards_for_profile(reservable_id):
    """Card ids (``gpus.physical_device``) enabled for the EXACT reservable id.

    Returns a set, or ``None`` if the segregation query fails (fail open). Same
    rule as the primary-profile filter in :func:`get_hypers_gpu_online`; used to
    scope a co-placement profile's free cards.
    """
    _rc = new_rethink_connection()
    try:
        return {
            g["physical_device"]
            for g in r.table("gpus")
            .filter(lambda g: g["profiles_enabled"].default([]).contains(reservable_id))
            .pluck("physical_device")
            .run(_rc)
            if g.get("physical_device")
        }
    except Exception:
        return None
    finally:
        close_rethink_connection(_rc)


def _free_numa_nodes_for_profile(h, reservable_id, eligible_cards):
    """NUMA nodes of this host's FREE cards for one reservable id.

    Mirrors the free-card scan in :func:`get_hypers_gpu_online` but returns only
    the set of real (``>= 0``) NUMA nodes that currently have a free mdev for the
    profile. Used to seed a multi-profile desktop onto a node ALL requested
    profiles can share. Unknown (``-1``/None) nodes are dropped — they impose no
    constraint, so the intersection still falls back to "any free card".
    """
    try:
        gpu_model = reservable_id.split("-", 2)[1]
        gpu_profile = profile_suffix_from_id(reservable_id)
    except Exception:
        return set()
    pdev = h.get("pci_devices", {}) or {}
    nodes = set()
    for pci_k, model in (h.get("info", {}) or {}).get("nvidia", {}).items():
        if model != gpu_model:
            continue
        gpu_id_k = h["id"] + "-" + pci_k
        if eligible_cards is not None and gpu_id_k not in eligible_cards:
            continue
        gpu_profile_active, mdevs, changing_to_profile = get_vgpus_mdevs(
            gpu_id_k, gpu_profile
        )
        if changing_to_profile or gpu_profile_active != gpu_profile:
            continue
        for _uuid, d in mdevs.get(gpu_profile, {}).items():
            if (
                d.get("domain_reserved", False) is False
                and d.get("domain_started", False) is False
                and d.get("created", False) is True
            ):
                pci_sysfs_k = pci_k[4:].replace("_", ":", 2)
                pci_sysfs_k = (
                    pci_sysfs_k[: len(pci_sysfs_k) - 2] + "." + pci_sysfs_k[-1]
                )
                nn = pdev.get(pci_sysfs_k, {}).get("numa_node")
                try:
                    nn = int(nn)
                except (TypeError, ValueError):
                    nn = None
                if nn is not None and nn >= 0:
                    nodes.add(nn)
                break
    return nodes


def update_vgpu_rr_last(gpu_id, reservable_id):
    """Stamp the card a round_robin start of reservable_id was committed to."""
    with rethink_conn() as r_conn:
        r.table("vgpus").get(gpu_id).update(
            {"rr_last": {reservable_id: time.time()}}
        ).run(r_conn)


def _vgpus_rr_last(reservable_id):
    """{gpu_id: last round_robin commit time} of the cards stamped for reservable_id."""
    try:
        with rethink_conn() as r_conn:
            return {
                v["id"]: v["rr_last"][reservable_id]
                for v in r.table("vgpus")
                .has_fields({"rr_last": {reservable_id: True}})
                .pluck("id", {"rr_last": [reservable_id]})
                .run(r_conn)
            }
    except Exception as e:
        logs.workers.warning(f"round_robin state of {reservable_id} not read: {e}")
        return {}


def _host_rr_cursor(hyper, rr_last):
    """The card of this host that the last round_robin start was committed to."""
    host_cards = {
        hyper["id"] + "-" + pci for pci in (hyper.get("info") or {}).get("nvidia", {})
    }
    stamps = {g: t for g, t in rr_last.items() if g in host_cards}
    return max(stamps, key=stamps.get) if stamps else None


def _planned_cards_now(reservable_id):
    """Card sets planned now for ``reservable_id`` and cards planned for others."""
    now = datetime.now(pytz.utc)
    with rethink_conn() as r_conn:
        plans = list(
            r.table("resource_planner")
            .filter((r.row["start"] <= now) & (r.row["end"] >= now))
            .pluck("item_id", "item_ids", "subitem_id")
            .run(r_conn)
        )
        card_ids = {c for p in plans for c in (p.get("item_ids") or [p["item_id"]])}
        devices = {
            g["id"]: g.get("physical_device")
            for g in r.table("gpus")
            .get_all(r.args(sorted(card_ids)))
            .pluck("id", "physical_device")
            .run(r_conn)
        }
    here, elsewhere = [], set()
    for plan in plans:
        cards = {devices.get(c) for c in (plan.get("item_ids") or [plan["item_id"]])}
        cards.discard(None)
        if plan["subitem_id"] == reservable_id:
            here.append(cards)
        else:
            elsewhere |= cards
    return here, elsewhere


def _group_card_selection(h, fc):
    pci, gpu_id, mdev_uuid, mig, _nn, framework, vf_bdf, _free = fc
    pci_sysfs = pci[4:].replace("_", ":", 2)
    pci_sysfs = pci_sysfs[: len(pci_sysfs) - 2] + "." + pci_sysfs[-1]
    companion = []
    try:
        with rethink_conn() as r_conn:
            companion = (
                r.table("vgpus")
                .get(gpu_id)
                .pluck({"info": "companion_pci_bdfs"})
                .run(r_conn)
                .get("info", {})
                .get("companion_pci_bdfs")
                or []
            )
    except Exception:
        companion = []
    return {
        "uuid": mdev_uuid,
        "gpu_id": gpu_id,
        "pci_bus_id": pci,
        "gpu_numa_node": (h.get("pci_devices") or {})
        .get(pci_sysfs, {})
        .get("numa_node"),
        "mig": mig,
        "framework": framework,
        "vf_bdf": vf_bdf,
        "companion_pci_bdfs": companion,
    }


def get_hypers_gpu_online(
    id_pool="default",
    forced_hyp=None,
    favourite_hyp=None,
    gpu_brand_model_profile=None,
    forced_gpus_hypervisors=None,
    exclude_outofmem=True,
    storage_pool_id=None,
    prefer_cpuset=None,
    prefer_numa_node=None,
    coplacement_profiles=None,
):
    with rethink_conn() as r_conn:
        hypers_online = list(
            r.table("hypervisors")
            .filter({"status": "Online"})
            .filter(r.row["hypervisors_pools"].contains(id_pool))
            .pluck(
                "id",
                "only_forced",
                "gpu_only",
                "storage_pools",
                "enabled_storage_pools",
                "virt_pools",
                "enabled_virt_pools",
                "info",
                "stats",
                "mountpoints",
                "min_free_mem_gb",
                "min_free_gpu_mem_gb",
                "hugepages_info",
                "pci_devices",
                "numa_topology",
                "degraded",
            )
            .run(r_conn)
        )

    hypers_online = [
        hyp
        for hyp in hypers_online
        if storage_pool_id
        in hyp.get(
            "enabled_virt_pools",
            hyp.get("virt_pools", hyp.get("storage_pools", []))
            and storage_pool_id
            in hyp.get("enabled_storage_pools", hyp.get("storage_pools", [])),
        )
    ]

    hypers_online = filter_degraded_hypers(hypers_online)

    # exclude hypers with low memory (HYPER_FREE_MEM)
    if exclude_outofmem:
        hypers_online = filter_outofmem_hypers(hypers_online)

    # Check profile format: "NVIDIA-A10-2Q" or "NVIDIA-RTXPro6000BlackwellDC-1-12Q",
    # optionally with a "~<variant>" qualifier (e.g. "NVIDIA-L40S-8Q~lab").
    # Use split with maxsplit=2 to handle profiles with dashes (e.g., "1-12Q");
    # gpu_profile must be the BARE canonical suffix (mdev-pool / info.types key),
    # so any "~<variant>" qualifier is stripped via profile_suffix_from_id.
    try:
        parts = gpu_brand_model_profile.split("-", 2)
        if len(parts) != 3:
            raise ValueError("Expected 3 parts")
        gpu_brand, gpu_model, _ = parts
        gpu_profile = profile_suffix_from_id(gpu_brand_model_profile)
    except:
        logs.workers.error(
            f"Error parsing gpu_profile: {gpu_brand_model_profile}. Not in format BRAND-MODEL-PROFILE"
        )
        return []

    # Variant segregation: a card is a candidate ONLY if it is enabled for the
    # EXACT reservable id requested (gpus.profiles_enabled), so a "~<variant>"
    # desktop is placed only on cards of that variant -- never on a card sharing
    # the bare suffix but belonging to a different variant (or the unqualified
    # pool). gpus.physical_device equals the vgpus card id rebuilt as gpu_id_k
    # below. (Symmetric: an unqualified profile only matches unqualified cards.)
    groups_by_card = {}
    _rc = new_rethink_connection()
    try:
        eligible_rows = [
            g
            for g in r.table("gpus")
            .filter(
                lambda g: g["profiles_enabled"]
                .default([])
                .contains(gpu_brand_model_profile)
            )
            .pluck("physical_device", "nvlink_group")
            .run(_rc)
            if g.get("physical_device")
        ]
        eligible_cards = {g["physical_device"] for g in eligible_rows}
        groups_by_card = {
            g["physical_device"]: tuple(sorted(g.get("nvlink_group") or []))
            for g in eligible_rows
        }
    except Exception:
        eligible_cards = None  # query failed -> don't over-restrict (fail open)
    finally:
        close_rethink_connection(_rc)

    # Placement mode read once (default pack); selection read-only, balancer commits later.
    from engine.models import _gpu_card_pending

    placement_mode = PLACEMENT_DEFAULT
    group_size = None
    _rc = new_rethink_connection()
    try:
        _res = (
            r.table("reservables_vgpus")
            .get(gpu_brand_model_profile)
            .default({})
            .pluck("placement", "group_size")
            .run(_rc)
        )
        placement_mode = (_res or {}).get("placement") or PLACEMENT_DEFAULT
        group_size = (_res or {}).get("group_size")
    except Exception as e:
        logs.workers.error(
            f"Refusing to place {gpu_brand_model_profile}: its group size could not be read: {e}"
        )
        return []
    finally:
        close_rethink_connection(_rc)
    planned_here, planned_elsewhere = _planned_cards_now(gpu_brand_model_profile)
    rr_last = (
        _vgpus_rr_last(gpu_brand_model_profile)
        if placement_mode == "round_robin"
        else {}
    )
    pending_counts = _gpu_card_pending.counts() if placement_mode == "spread" else {}

    hypers_online_with_gpu = [
        h
        for h in hypers_online
        if len(
            [i for i in h.get("info", {}).get("nvidia", {}).values() if i == gpu_model]
        )
        > 0
    ]

    if forced_hyp:
        forced_hyp_found = [h for h in hypers_online_with_gpu if h["id"] in forced_hyp]
        if len(forced_hyp_found) > 0:
            hypers_online_with_gpu = forced_hyp_found
        else:
            return []

    if favourite_hyp:
        favourite_hyp_found = [
            h for h in hypers_online_with_gpu if h["id"] in favourite_hyp
        ]
        if len(favourite_hyp_found) > 0:
            hypers_online_with_gpu = favourite_hyp_found

    if forced_gpus_hypervisors:
        hypers_online_with_gpu = [
            h for h in hypers_online_with_gpu if h["id"] in forced_gpus_hypervisors
        ]
        if not len(hypers_online_with_gpu):
            return []

    # Multi-profile co-location: when a desktop requests several DIFFERENT vGPU
    # profiles (coplacement_profiles) we want them on ONE socket. Precompute the
    # eligible cards of each OTHER requested profile so, per host, we can pick a
    # NUMA node where every profile has a free card. Skipped for single-profile
    # requests (no extra DB work) and when the caller pinned a node explicitly.
    co_others = []
    co_eligible = {}
    if coplacement_profiles and prefer_numa_node is None:
        distinct = []
        for p in coplacement_profiles:
            if p and p not in distinct:
                distinct.append(p)
        if len(distinct) > 1:
            co_others = [p for p in distinct if p != gpu_brand_model_profile]
            for p in co_others:
                co_eligible[p] = _eligible_cards_for_profile(p)

    hypervisors_with_available_profile = []
    # now find hypervisors with free uuids:
    for h in hypers_online_with_gpu:
        hyper_with_free_uuid = False
        selected_mig = False
        numa_nodes = (h.get("numa_topology", {}) or {}).get("nodes", {}) or {}
        host_multinode = len(numa_nodes) > 1
        # Preferred NUMA node on this host: an explicit node hint wins (used to
        # group the 2nd..Nth card of a multi-GPU desktop on the 1st card's
        # node), else derive it from the desktop's pinned cpuset against this
        # host's topology. Only meaningful on multi-node hosts.
        target_node = None
        if host_multinode:
            if prefer_numa_node is not None:
                try:
                    target_node = int(prefer_numa_node)
                except (TypeError, ValueError):
                    target_node = None
            elif prefer_cpuset:
                target_node = _resolve_numa_node_for_cpuset(numa_nodes, prefer_cpuset)
        pdev = h.get("pci_devices", {}) or {}
        # Collect every free card of the model on this host (with its NUMA node)
        # so the preference can pick among them; with no preference this reduces
        # to the historical "first free card".
        free_cards = []  # (pci, gpu_id, mdev_uuid, mig, numa_node, framework, vf_bdf)
        for pci_k, model in h["info"]["nvidia"].items():
            if model != gpu_model:
                continue
            gpu_id_k = h["id"] + "-" + pci_k
            # Variant segregation: skip cards not enabled for the EXACT reservable
            # id (eligible_cards). None = the enablement query failed, so fall open
            # to the historical model-only match rather than refuse every start.
            if eligible_cards is not None and gpu_id_k not in eligible_cards:
                continue
            if gpu_id_k in planned_elsewhere:
                continue
            gpu_profile_active, mdevs, changing_to_profile = get_vgpus_mdevs(
                gpu_id_k, gpu_profile
            )
            # A profile change in progress: the card is being torn down and
            # re-carved, so it offers NO bookable capacity until the new profile
            # is up. Skip it so no desktop (user/autostart/scheduler/booking/
            # forced) is placed on a card mid-change -- a start there would
            # re-grab it and wedge the teardown.
            if changing_to_profile:
                continue
            # get_vgpus_mdevs plucks {"mdevs": [gpu_profile]}, so a card whose
            # pool lacks that key (mid-transition, stale active field, pool not
            # yet rebuilt) yields an EMPTY mdevs dict - treat it as "no free
            # uuid on this card" instead of KeyError-ing the whole start action.
            # A multi-vGPU desktop probes every requested profile against every
            # card of the model, which makes this window easy to hit.
            if gpu_profile_active != gpu_profile:
                continue
            card_free_count = 0
            card_first_free = None
            for mdev_uuid_k, d in mdevs.get(gpu_profile, {}).items():
                if (
                    d.get("domain_reserved", False) is False
                    and d.get("domain_started", False) is False
                    and d.get("created", False) is True
                ):
                    card_free_count += 1
                    if card_first_free is None:
                        pci_sysfs_k = pci_k[4:].replace("_", ":", 2)
                        pci_sysfs_k = (
                            pci_sysfs_k[: len(pci_sysfs_k) - 2] + "." + pci_sysfs_k[-1]
                        )
                        nn = pdev.get(pci_sysfs_k, {}).get("numa_node")
                        card_first_free = (
                            pci_k,
                            gpu_id_k,
                            mdev_uuid_k,
                            bool(d.get("mig", False)),
                            nn,
                            # vendor-specific VFIO framework: the entry is keyed
                            # by VF BDF and the start path emits a vfio-pci VF
                            # hostdev (not an mdev). None on legacy mdev cards.
                            d.get("framework"),
                            d.get("vf_bdf"),
                        )
            if card_first_free is not None:
                # 8th element = number of free mdevs on this card (for spread).
                free_cards.append(card_first_free + (card_free_count,))
        if free_cards:
            # Multi-profile co-location: with no explicit node preference, seed
            # target_node to a socket that EVERY requested profile has a free card
            # on (this host), so the first card lands where the rest can join it.
            # Empty intersection -> leave target_node None (any free card), so a
            # start is never refused for NUMA reasons.
            if host_multinode and target_node is None and co_others:
                common = {
                    int(fc[4])
                    for fc in free_cards
                    if fc[4] is not None and int(fc[4]) >= 0
                }
                for p in co_others:
                    if not common:
                        break
                    common &= _free_numa_nodes_for_profile(h, p, co_eligible.get(p))
                if common:
                    target_node = sorted(common)[0]
            # NUMA preference: -1/None matches any node, and no match falls back to all cards.
            if target_node is not None:
                candidates = [
                    fc
                    for fc in free_cards
                    if fc[4] is None or int(fc[4]) < 0 or int(fc[4]) == target_node
                ]
                if not candidates:
                    candidates = free_cards
            else:
                candidates = free_cards
            _entries = [
                {"gpu_id": fc[1], "free": fc[7], "_fc": fc} for fc in candidates
            ]
            if pending_counts:
                _entries = apply_pending(_entries, pending_counts)
            _picked, _ = order_free_cards(
                _entries, placement_mode, _host_rr_cursor(h, rr_last)
            )
            chosen = _picked["_fc"] if _picked else candidates[0]
            group_fcs = None
            if group_size:
                from engine.models._gpu_group_placement import choose_group

                by_id = {fc[1]: fc for fc in free_cards}
                ordered = [fc[1] for fc in candidates] + [
                    fc[1] for fc in free_cards if fc not in candidates
                ]
                group = choose_group(
                    ordered,
                    groups_by_card,
                    group_size,
                    preferred=planned_here,
                    forbidden=planned_elsewhere,
                    mode=placement_mode,
                    cursor=_host_rr_cursor(h, rr_last),
                )
                if group:
                    group_fcs = [by_id[c] for c in group]
                    chosen = group_fcs[0]
                else:
                    chosen = None
            # MIG-backed mdevs need display='off' in the guest XML; carry the
            # per-mdev flag to the XML builder.
            if chosen is not None:
                (
                    pci,
                    gpu_id,
                    mdev_uuid,
                    selected_mig,
                    _chosen_nn,
                    selected_framework,
                    selected_vf_bdf,
                    _free_count,
                ) = chosen
                hyper_with_free_uuid = True
        if hyper_with_free_uuid:
            logs.workers.info(
                f"hypervisor with available profile gpu: {h['id']}, uuid_selected: {mdev_uuid}, "
                + f"gpu_profile: {gpu_brand_model_profile}, gpu_id: {gpu_id}"
            )
            # Look up the GPU's NUMA node from pci_devices for NUMA-local
            # CPU+memory pinning in ui_actions. pci is in libvirt format
            # (``pci_0000_41_00_0``) — convert to sysfs format ``0000:41:00.0``
            # to match the pci_devices keys populated by hypervisor discovery.
            pci_sysfs = pci[4:].replace("_", ":", 2)  # "0000:41:00_0"
            pci_sysfs = (
                pci_sysfs[: len(pci_sysfs) - 2] + "." + pci_sysfs[-1]
            )  # "0000:41:00.0"
            gpu_numa_node = (
                (h.get("pci_devices") or {}).get(pci_sysfs, {}).get("numa_node")
            )
            # Companion PCI BDFs (e.g. HD-audio .1 on display-mode NVIDIA
            # boards) live in vgpus.info — pulled here so the domain XML
            # rewrite at start time can emit both functions as a
            # multifunction pair without an extra round-trip.
            companion_pci_bdfs = []
            try:
                r_conn = new_rethink_connection()
                try:
                    vgpu_info = (
                        r.table("vgpus")
                        .get(gpu_id)
                        .pluck({"info": "companion_pci_bdfs"})
                        .run(r_conn)
                    )
                    companion_pci_bdfs = (
                        vgpu_info.get("info", {}).get("companion_pci_bdfs") or []
                    )
                finally:
                    close_rethink_connection(r_conn)
            except Exception as e:
                logs.workers.debug(
                    f"Could not fetch companion_pci_bdfs for {gpu_id}: {e}"
                )
            hypervisors_with_available_profile.append(
                {
                    **h,
                    **{
                        "gpu_selected": {
                            "uuid_selected": mdev_uuid,
                            "next_hyp": h["id"],
                            "next_available_uid": mdev_uuid,
                            "next_gpu_id": gpu_id,
                            "gpu_profile": gpu_brand_model_profile,
                            "placement": placement_mode,
                            "pci_bus_id": pci,
                            "gpu_numa_node": gpu_numa_node,
                            "mig": selected_mig,
                            "framework": selected_framework,
                            "vf_bdf": selected_vf_bdf,
                            "companion_pci_bdfs": companion_pci_bdfs,
                            "hugepages_info": h.get("hugepages_info", {}),
                            "hugepages_free_kb": h.get("stats", {})
                            .get("mem_stats", {})
                            .get("hugepages_free_kb", 0),
                            "numa_hugepages_free_kb": h.get("stats", {})
                            .get("mem_stats", {})
                            .get("numa_hugepages_free_kb", {}),
                            "numa_topology": h.get("numa_topology", {}),
                        }
                    },
                }
            )
            if group_fcs:
                hypervisors_with_available_profile[-1]["gpu_selected"][
                    "group_cards"
                ] = [_group_card_selection(h, fc) for fc in group_fcs]

    if not len(hypervisors_with_available_profile):
        # Expected at-capacity condition (all matching cards' mdevs reserved or
        # started), not an engine error -- warn, don't pollute error dashboards.
        logs.workers.warning(
            "No free GPU capacity for gpu_profile %s: all matching cards' mdevs "
            "are in use (reserved/started)." % gpu_profile
        )
        return []

    if forced_hyp:
        # return hypervisors_with_available_profile if it's id is in forced_hyp list
        return [h for h in hypervisors_with_available_profile if h["id"] in forced_hyp]

    if forced_gpus_hypervisors:
        # If force_gpus is set, we return the hypervisors with the
        # profiles requested. If no hypervisor is found, we return an empty
        # list.

        return [
            h["id"]
            for h in hypers_online_with_gpu
            if h["id"] in hypervisors_with_available_profile
        ]

    # exclude now hypers only_forced
    hypervisors_with_available_profile = [
        h for h in hypervisors_with_available_profile if not h.get("only_forced")
    ]

    if favourite_hyp:
        favourite_hyp_found = [
            h for h in hypervisors_with_available_profile if h["id"] in favourite_hyp
        ]
        if len(favourite_hyp_found):
            return favourite_hyp_found

    return hypervisors_with_available_profile


def get_hypers_in_pool(
    id_pool="default",
    only_online=True,
    exclude_hyp_only_forced=False,
    exclude_hyp_gpu_only=False,
):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")

        l_forced = []
        l_gpu_only = []
        d_filter = {}
        if only_online:
            d_filter["status"] = "Online"

        if exclude_hyp_only_forced is True:
            d_filter_only_forced = d_filter.copy()
            d_filter_only_forced["only_forced"] = True
            l_forced = list(
                rtable.filter(r.row["hypervisors_pools"].contains(id_pool))
                .filter(d_filter_only_forced)
                .pluck("id")
                .run(r_conn)
            )

        if exclude_hyp_gpu_only is True:
            d_filter_gpu_only = d_filter.copy()
            d_filter_gpu_only["gpu_only"] = True
            l_gpu_only = list(
                rtable.filter(r.row["hypervisors_pools"].contains(id_pool))
                .filter(d_filter_gpu_only)
                .pluck("id")
                .run(r_conn)
            )

        l = list(
            rtable.filter(r.row["hypervisors_pools"].contains(id_pool))
            .filter(d_filter)
            .pluck("id")
            .run(r_conn)
        )

    hyps_gpu_only = [a["id"] for a in l_gpu_only]
    hyps_only_forced = [a["id"] for a in l_forced]
    hyps_all = [a["id"] for a in l]
    hyps_to_start = [
        a["id"] for a in l if a["id"] not in (hyps_only_forced + hyps_gpu_only)
    ]

    return hyps_to_start, hyps_only_forced, hyps_all


def update_db_hyp_info(id, hyp_info):
    with rethink_conn() as r_conn:
        rtable = r.table("hypervisors")

        rtable.filter({"id": id}).update({"info": hyp_info}).run(r_conn)


def get_gpu_card_models(hyper_id):
    """Return the canonical card-bound model for each auto-discovered GPU.

    Reads ``gpus.model`` for every auto card belonging to ``hyper_id``
    (rows with ``id`` matching ``auto-{hyper_id}-pci_*``).  The model is
    bound on the card by the apiv4 hypervisor-registration flow at first
    sight and treated as immutable, so any caller that needs the canonical
    model name for a given PCI slot should consult this rather than the
    freshly-discovered ``nvidia_gpus`` payload.

    A card of any ``id`` bound to the slot by ``physical_device`` wins.

    Returns a dict keyed by libvirt-style PCI name (``pci_0000_41_00_0``)
    mapping to the card's stored model string.  Cards without a model are
    skipped.
    """
    prefix = f"auto-{hyper_id}-"
    bound_prefix = f"{hyper_id}-"
    r_conn = new_rethink_connection()
    try:
        rows = list(
            r.table("gpus")
            .filter(lambda gpu: gpu["id"].match(f"^{prefix}"))
            .pluck("id", "model")
            .run(r_conn)
        )
        bound_rows = list(
            r.table("gpus")
            .filter(lambda gpu: gpu["physical_device"].default(None).ne(None))
            .pluck("physical_device", "model")
            .run(r_conn)
        )
    finally:
        close_rethink_connection(r_conn)

    result = {}
    for row in rows:
        model = row.get("model")
        if not model:
            continue
        pci_name = row["id"][len(prefix) :]
        result[pci_name] = model
    for row in bound_rows:
        model = row.get("model")
        physical_device = row.get("physical_device") or ""
        pci_name = physical_device[len(bound_prefix) :]
        if (
            not model
            or not physical_device.startswith(bound_prefix)
            or not pci_name.startswith("pci_")
        ):
            continue
        result[pci_name] = model
    return result


def get_vgpu_model_profile_change(vgpu_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        try:
            d = (
                rtable.get(vgpu_id)
                .pluck(
                    "model", "vgpu_profile", "changing_to_profile", "last_apply_error"
                )
                .run(r_conn)
            )
        except ReqlNonExistenceError:
            return False
    return d


def get_vgpu_info(vgpu_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        out = False
        try:
            out = rtable.get(vgpu_id).pluck("hyp_id", "info").run(r_conn)
        except ReqlNonExistenceError:
            return False
    return out


def get_domains_started_in_vgpu(vgpu_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")

        profile = (
            rtable.get(vgpu_id).pluck("vgpu_profile").run(r_conn).get("vgpu_profile")
        )
        if not profile:
            return []
        mdevs = (
            rtable.get(vgpu_id)
            .pluck({"mdevs": [profile]})
            .run(r_conn)["mdevs"]
            .get(profile, {})
        )
        l_domains = [
            i["domain_started"]
            for i in mdevs.values()
            if type(i.get("domain_started", False)) is str
            and len(i["domain_started"]) > 0
        ]

    return l_domains


def update_vgpu_uuids(vgpu_id, d_uuids):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")

        rtable.filter({"id": vgpu_id}).update({"mdevs": d_uuids}).run(r_conn)


def replace_vgpu_profile_mdevs(vgpu_id, profile, mdevs_for_profile):
    """Replace the mdev map for a single profile wholesale.

    RethinkDB's default update deep-merges, so callers rebuilding a
    profile's UUID pool (e.g. a profile switch that right-sizes to
    driver max_instance) cannot shrink the map with a plain update.
    ``r.literal`` replaces the target sub-dict verbatim without
    touching sibling profiles.
    """
    with rethink_conn() as r_conn:
        r.table("vgpus").get(vgpu_id).update(
            {"mdevs": {profile: r.literal(mdevs_for_profile)}}
        ).run(r_conn)


def ingest_applied_state(vgpu_id, patch):
    """Apply a ``vgpu_state.build_applied_state_patch`` patch to a vgpus row,
    wrapping ``mdevs`` in ``r.literal`` so the hypervisor-reported pool REPLACES
    wholesale (RethinkDB's default update deep-merges, which would double a
    racing engine-seeded pool). Mirrors the API's gpu_applied ingest so a
    runtime apply the engine drives over SSH and the registration apply write
    byte-identical rows.
    """
    with rethink_conn() as r_conn:
        if "mdevs" in patch:
            patch = {**patch, "mdevs": r.literal(patch["mdevs"])}
        r.table("vgpus").get(vgpu_id).update(patch).run(r_conn)


def get_vgpu_full(vgpu_id):
    with rethink_conn() as r_conn:
        try:
            out = r.table("vgpus").get(vgpu_id).run(r_conn)
        except ReqlNonExistenceError:
            out = None
    return out


def get_domains_vgpu_uuids():
    """Set of mdev UUIDs referenced by ANY domain's ``vgpu_info``.

    A domain (running, reserved, or merely Stopped with a stale binding)
    points at its mdev only through ``domains.vgpu_info.uuid`` — the pool
    entry's own ``domain_started``/``domain_reserved`` flags can lag. Used
    as a belt-and-suspenders cross-check so pool self-heal never trims a
    UUID a domain still claims.
    """
    r_conn = new_rethink_connection()
    try:
        rows = r.table("domains").has_fields("vgpu_info").pluck("vgpu_info").run(r_conn)
        # vgpu_info is a list of per-mdev bindings (legacy installs: a single
        # dict). Collect every referenced uuid so pool self-heal never trims a
        # uuid any domain still claims.
        out = set()
        for d in rows:
            vi = d.get("vgpu_info")
            if isinstance(vi, list):
                out.update(e.get("uuid") for e in vi if e.get("uuid"))
            elif isinstance(vi, dict) and vi.get("uuid"):
                out.add(vi["uuid"])
    finally:
        close_rethink_connection(r_conn)
    return out


def add_vgpu_uuids(
    vgpu_id,
    additions,
    sub_paths=None,
    replace_mdevs=False,
    mdevs_last_synced_at=None,
):
    """Update a vgpu row's mdev pool.

    additions: {profile_name: {uuid: entry_dict}}. In top-up mode (default)
        these are only NEW UUIDs that get deep-merged into mdevs. In
        authoritative-rebuild mode (replace_mdevs=True) these fully replace
        mdevs — any profile/UUID not in ``additions`` is discarded.
    sub_paths: optional sub_paths list to write into info.sub_paths. Always
        replaces the existing list when provided.
    replace_mdevs: when True, replace ``mdevs`` wholesale via ``r.literal``.
        Used after the hypervisor boot wipes its sysfs mdevs so the DB pool
        becomes the single source of truth for the fresh VFs.
    mdevs_last_synced_at: when set, write this timestamp on the row so the
        next reconcile can tell whether a later hypervisor reset has happened
        since.

    Top-up mode preserves active ``domain_started`` / ``domain_reserved``
    bindings by relying on RethinkDB's deep-merge update. Replace mode does
    NOT preserve them — caller is responsible for transitioning orphaned
    domains to ``Stopped`` before (or right after) this call.
    """
    if not additions and sub_paths is None and mdevs_last_synced_at is None:
        return
    with rethink_conn() as r_conn:
        patch = {}
        if replace_mdevs:
            patch["mdevs"] = r.literal(additions or {})
        elif additions:
            patch["mdevs"] = additions
        if sub_paths is not None:
            patch["info"] = {"sub_paths": list(sub_paths)}
        if mdevs_last_synced_at is not None:
            patch["mdevs_last_synced_at"] = mdevs_last_synced_at
        r.table("vgpus").get(vgpu_id).update(patch).run(r_conn)


def update_vgpu_uuid_started_in_domain(hyp_id, pci_id, profile, mdev_uuid, domain_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        vgpu_id = "-".join([hyp_id, pci_id])
        rtable.filter({"id": vgpu_id}).update(
            {"mdevs": {profile: {mdev_uuid: {"domain_started": domain_id}}}}
        ).run(r_conn)


def update_vgpu_uuid_reserved_in_domain(hyp_id, pci_id, profile, mdev_uuid, domain_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        vgpu_id = "-".join([hyp_id, pci_id])
        rtable.filter({"id": vgpu_id}).update(
            {"mdevs": {profile: {mdev_uuid: {"domain_reserved": domain_id}}}}
        ).run(r_conn)


def reset_vgpu_created_started(hyp_id, pci_id, d_mdevs_running):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        vgpu_id = "-".join([hyp_id, pci_id])
        out = rtable.get(vgpu_id).run(r_conn)
        for profile, d in out["mdevs"].items():
            for uuid64, d_uid in d.items():
                d_uid["created"] = True if uuid64 in d_mdevs_running.keys() else False
                d_uid["domain_started"] = False
                d_uid["domain_reserved"] = False
        rtable.filter({"id": vgpu_id}).update({"mdevs": out["mdevs"]}).run(r_conn)


def update_vgpu_profile(vgpu_id, vgpu_profile):
    """Set the currently-active runtime vgpu_profile.

    Engine writes this after a successful driver transition; reconcile must
    never write this directly without going through change_vgpu_profile.
    """
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")

        rtable.filter({"id": vgpu_id}).update({"vgpu_profile": vgpu_profile}).run(
            r_conn
        )


def _mirror_operator_intent_to_catalog(vgpu_id, fields):
    """Persist operator GPU intent durably in the gpus CATALOG row.

    The live ``vgpus`` row is deleted+recreated on every hypervisor (re)start,
    so operator intent stored only there is lost across a reboot -- the card
    comes back un-intented and ``compute_gpu_targets`` no longer applies the
    operator's passthrough (the cards had to be re-forced by hand). The ``gpus``
    catalog row (keyed by ``physical_device == vgpu_id``) is persistent, so we
    mirror the intent there; ``compute_gpu_targets`` re-seeds from it at
    registration when the fresh vgpus row carries no intent. Best-effort: a
    catalog write failure must not break the operator force.
    """
    r_conn = new_rethink_connection()
    try:
        r.table("gpus").filter({"physical_device": vgpu_id}).update(fields).run(r_conn)
    except Exception as e:
        logs.main.warning(
            f"could not mirror operator intent {fields} to gpus catalog "
            f"for {vgpu_id}: {e}"
        )
    finally:
        close_rethink_connection(r_conn)


def update_requested_profile(vgpu_id, requested_profile):
    """Set operator-requested profile for this vgpu.

    Only writers: the set_gpu_profile API endpoint and the one-time backfill.
    Reconcile/discovery code paths must NEVER call this — that conflation is
    the bug we are fixing.
    """
    with rethink_conn() as r_conn:
        r.table("vgpus").filter({"id": vgpu_id}).update(
            {"requested_profile": requested_profile}
        ).run(r_conn)
    # Durable mirror so the intent survives a hypervisor restart (see helper).
    _mirror_operator_intent_to_catalog(
        vgpu_id, {"operator_requested_profile": requested_profile}
    )


def update_operator_passthrough(vgpu_id, flag):
    """Mark whether the operator explicitly chose passthrough for this vgpu.

    Used by the engine startup re-apply loop to know whether vfio-pci
    binding should survive across container/host restarts. A True value
    here is the *durable* form of "operator chose passthrough" and is the
    only signal that triggers the re-apply — never the transient
    ``vgpu_profile == "passthrough"`` (which could have been written by
    the legacy buggy reconcile path).
    """
    with rethink_conn() as r_conn:
        r.table("vgpus").filter({"id": vgpu_id}).update(
            {"operator_passthrough": bool(flag)}
        ).run(r_conn)
    # Durable mirror so the intent survives a hypervisor restart (see helper).
    _mirror_operator_intent_to_catalog(vgpu_id, {"operator_passthrough": bool(flag)})


def update_db_hyp_nvidia_info(hyp_id, d_info_nvidia):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        # Per-card map vgpu_id -> applied_by_hypervisor, returned so the caller can
        # skip its own UUID/profile seeding for cards the hypervisor already applied.
        applied_flags = {}
        for pci_bus, d_vgpu in d_info_nvidia.items():
            vgpu_id = "-".join([hyp_id, pci_bus])
            # Read existing operator-intent fields BEFORE delete so they survive
            # the re-insert. The delete+insert pattern wipes the row entirely;
            # without this preservation step, every fresh discovery erases the
            # operator's profile choice — which is one of the defects this
            # redesign fixes.
            preserved = {
                "requested_profile": None,
                "operator_passthrough": False,
                "force_selected_profile": False,
                # Hypervisor-applied state. The hypervisor applies the profile itself
                # at registration and the API records the applied profile + mdev pool
                # here. The engine relies on what the hypervisor set at boot, so this
                # delete+insert must NOT wipe it — otherwise the next reconcile
                # re-derives passthrough and re-applies over SSH, defeating the
                # hypervisor-owns-GPU handoff.
                "vgpu_profile": None,
                "mdevs": {},
                "mdevs_reset_at": None,
                "mdevs_last_synced_at": None,
                "applied_by_hypervisor": False,
            }
            try:
                existing = rtable.get(vgpu_id).run(r_conn)
            except ReqlNonExistenceError:
                existing = None
            if existing:
                preserved["requested_profile"] = existing.get("requested_profile")
                preserved["operator_passthrough"] = bool(
                    existing.get("operator_passthrough", False)
                )
                preserved["force_selected_profile"] = bool(
                    existing.get("force_selected_profile", False)
                )
                preserved["vgpu_profile"] = existing.get("vgpu_profile")
                preserved["mdevs"] = existing.get("mdevs") or {}
                preserved["mdevs_reset_at"] = existing.get("mdevs_reset_at")
                preserved["mdevs_last_synced_at"] = existing.get("mdevs_last_synced_at")
                preserved["applied_by_hypervisor"] = bool(
                    existing.get("applied_by_hypervisor", False)
                )
            try:
                rtable.get(vgpu_id).delete().run(r_conn)
            except ReqlNonExistenceError:
                pass
            d = {}
            d["id"] = vgpu_id
            d["hyp_id"] = hyp_id
            d["force_selected_profile"] = preserved["force_selected_profile"]
            d["changing_to_profile"] = False
            d["requested_profile"] = preserved["requested_profile"]
            d["operator_passthrough"] = preserved["operator_passthrough"]
            d["nvidia_uids"] = {}
            d["info"] = d_vgpu
            d["model"] = d_vgpu["model"]
            d["brand"] = "NVIDIA"
            # Carry the hypervisor-applied state across the re-insert (see preserve
            # comment above). Only emit keys we actually have, so a never-applied
            # card stays clean for the engine's own seeding below.
            d["applied_by_hypervisor"] = preserved["applied_by_hypervisor"]
            if preserved["applied_by_hypervisor"]:
                d["vgpu_profile"] = preserved["vgpu_profile"]
                d["mdevs"] = preserved["mdevs"]
                if preserved["mdevs_reset_at"] is not None:
                    d["mdevs_reset_at"] = preserved["mdevs_reset_at"]
                if preserved["mdevs_last_synced_at"] is not None:
                    d["mdevs_last_synced_at"] = preserved["mdevs_last_synced_at"]
            rtable.insert(d).run(r_conn)
            applied_flags[vgpu_id] = preserved["applied_by_hypervisor"]

            # Check if a GPU card already has this physical_device assigned
            already_assigned = list(
                r.table("gpus")
                .filter({"physical_device": vgpu_id})
                .pluck("id", "model")
                .run(r_conn)
            )
            if len(already_assigned) > 0:
                # Card already bound to this device — leave it alone.  The
                # card's model is immutable once set by the apiv4 hypervisor
                # registration flow at first sight; never overwrite from
                # engine-side fresh discovery, otherwise gpu_profiles and
                # reservables_vgpus drift away from existing desktops on
                # driver updates or normalization-rule changes.
                pass
            else:
                # No card has this device yet — find an unassigned one
                gpus = list(
                    r.table("gpus")
                    .filter(
                        {
                            "brand": d["brand"],
                            "model": d["model"],
                            "physical_device": None,
                        }
                    )
                    .pluck("id", "profiles_enabled")
                    .run(r_conn)
                )
                if len(gpus) == 0:
                    logs.workers.error(
                        "A new GPU has been added to Isard, but there are no GPUs defined to accomodate it! Manual PCI assignation required for "
                        + vgpu_id
                    )
                else:
                    r.table("gpus").get(gpus[0]["id"]).update(
                        {"physical_device": vgpu_id}
                    ).run(r_conn)
                    # Capacity restore: the card was detached (physical_device None)
                    # and is now re-bound, so recompute total_units for its enabled
                    # profiles -- symmetric to cleanup_hypervisor_gpus' detach drop,
                    # else a detach+reattach permanently zeroes vGPU capacity. Count
                    # only cards that still have a physical_device.
                    for reservable_id in gpus[0].get("profiles_enabled") or []:
                        surv = (
                            r.table("reservables_vgpus").get(reservable_id).run(r_conn)
                        )
                        if not surv:
                            continue
                        cards = list(
                            r.table("gpus")
                            .filter(
                                lambda g: g["profiles_enabled"].contains(reservable_id)
                                & g["physical_device"].default(None).ne(None)
                            )
                            .pluck("id", "physical_device", "nvlink_group")
                            .run(r_conn)
                        )
                        r.table("reservables_vgpus").get(reservable_id).update(
                            {"total_units": reservable_total_units(surv, cards)}
                        ).run(r_conn)

    return applied_flags


def update_vgpu_created(vgpu_id, profile, uuid64, created=True):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")
        result = (
            rtable.get(vgpu_id)
            .update({"mdevs": {profile: {uuid64: {"created": created}}}})
            .run(r_conn)
        )
    return result


def get_vgpu(vgpu_id):
    with rethink_conn() as r_conn:
        rtable = r.table("vgpus")

        try:
            out = rtable.get(vgpu_id).run(r_conn)
        except ReqlNonExistenceError:
            return False
    return out


def get_vgpu_actual_profile(vgpu_id):
    from isardvdi_common.models.planning import group_plans_led_elsewhere

    start = datetime.now(pytz.utc).strftime("%Y-%m-%dT%H:%M%z")

    with rethink_conn() as r_conn:

        try:
            gpu = list(
                r.table("gpus").filter({"physical_device": vgpu_id}).run(r_conn)
            )[0]
        except:
            logs.workers.error(
                "The gpu " + vgpu_id + " has no entry in gpus table right now!"
            )
            return None

        try:
            data = list(
                r.table("resource_planner")
                .get_all(gpu["id"], index="item_id")
                .union(group_plans_led_elsewhere(gpu["id"]))
                .filter(
                    r.row["start"]
                    <= datetime.strptime(start, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
                )
                .filter(
                    r.row["end"]
                    >= datetime.strptime(start, "%Y-%m-%dT%H:%M%z").astimezone(pytz.UTC)
                )
                .run(r_conn)
            )[0]
            logs.workers.info("==================================")
            logs.workers.info(
                "GPU "
                + vgpu_id
                + " has a planning for profile "
                + data["subitem_id"]
                + " now!",
            )
            logs.workers.info("==================================")
        except:
            data = []
            logs.workers.info("==================================")
            logs.workers.error(
                "FAIL AT GETTING GPU PLAN: GPU "
                + vgpu_id
                + " has no running plan for any profile now!",
            )
            logs.workers.info("==================================")
    if len(data):
        # Canonicalize the planned subitem_id to its bare profile suffix the same
        # way the API's get_vgpu_scheduled_profile_now does, so the runtime
        # reconcile and the hypervisor-startup path agree: a dash-form MIG id
        # ("NVIDIA-<model>-1-2Q") yields "1_2Q" (not a mis-split "2Q"), and any
        # "~<variant>" qualifier is dropped, instead of a naive split("-")[-1].
        return profile_suffix_from_id(data["subitem_id"])
    return None
