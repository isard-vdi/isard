# Copyright 2017 the Isard-vdi project authors:
#      Alberto Larraz Dalmases
#      Josep Maria Viñolas Auquer
# License: AGPLv3

import base64
import queue
import random
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pprint import pformat

import httpx
from isardvdi_apiv4_client_auth import build_client
from libvirt import (
    VIR_DOMAIN_SHUTDOWN_ACPI_POWER_BTN,
    VIR_DOMAIN_START_PAUSED,
    VIR_DOMAIN_XML_SECURE,
    VIR_ERR_NO_DOMAIN,
    libvirtError,
)
from requests.exceptions import ReadTimeout as requests_ReadTimeout

from engine.models.domain_xml import DomainXML, remove_memory_backing
from engine.models.hyp import hyp
from engine.services.db import (
    get_domain_status,
    get_hyp_hostname_from_id,
    get_hyp_status,
    get_hyp_viewer_info,
    get_table_field,
    mark_domain_vgpus_started,
    update_db_hyp_info,
    update_domain_status,
    update_domain_viewer_started_values,
    update_domains_started_in_hyp_to_unknown,
    update_hyp_status,
    update_table_field,
    update_vgpu_info_if_stopped,
    update_vgpu_uuid_domain_action,
)
from engine.services.db.hypervisors import (
    DEGRADED_BY_HOST_ERRORS,
    get_hypervisor,
    update_hyp_degraded_status,
    update_hyp_libvirt_warning,
    update_hyp_thread_status,
)
from engine.services.lib import domain_guard, live_xml_cache
from engine.services.lib.functions import (
    SSHTimeoutError,
    execute_commands,
    get_tid,
    is_libvirt_connection_error,
    update_status_db_from_running_domains,
)
from engine.services.lib.libvirt_timeout import (
    DEGRADED_REASON_MAX_CHARS,
    HOST_ERROR_THRESHOLD,
    HOST_ERROR_WINDOW_SECONDS,
    LIBVIRT_CREATEXML_TIMEOUT_GPU_SLOW,
    LIBVIRT_OPERATION_TIMEOUT,
    LIBVIRT_OPERATION_WARNING,
    LibvirtOperationStats,
    LibvirtTimeoutError,
    execute_with_timeout,
    is_host_error,
    register_hypervisor_executor,
    unregister_hypervisor_executor,
)
from engine.services.lib.qmp import Notifier, PersonalUnit
from engine.services.log import logs
from engine.services.threads.threads import (
    RETRIES_HYP_IS_ALIVE,
    TIMEOUT_BETWEEN_RETRIES_HYP_IS_ALIVE,
    TIMEOUT_QUEUES,
)

ITEMS_STATUS_MAP = {
    "start_paused_domain": "Checking",
    "start_domain": "Starting",
    "shutdown_domain": "Shutting down",
    "stop_domain": "Stopping",
    "reset_domain": "Starting",
    "create_disk": "Creating disk",
    "add_media_hot": "Adding media",
}

notify_thread_pool = ThreadPoolExecutor(max_workers=1)

# the last value repeats until the hypervisor answers
STOP_RETRY_BACKOFF_S = (10, 20, 40, 80, 160, 300)

RECONCILE_ON_CONNECT_RETRY_S = (5, 15, 30)


def notify_desktop_in_thread(domain, message):
    try:
        Notifier.notify_desktop(domain, message)
    except Exception as error:
        logs.workers.debug(
            f'Error notifying desktop {domain.name()} with "{base64.b64decode(message).decode()}": {error}'
        )
        raise error


NOTIFY_PERSONAL_UNIT = False

if NOTIFY_PERSONAL_UNIT:
    personal_unit_thread_pool = ThreadPoolExecutor(max_workers=1)

    def personal_unit_in_thread(domain):
        try:
            PersonalUnit.connect_personal_unit(domain)
        except Exception as error:
            logs.workers.debug(
                f"Error connecting personal unit for desktop {domain.name()}: {error}"
            )
            raise error


def log_action(
    hyp_id, id_domain, action, intervals, total_time, final_status, log_level="info"
):
    log_data = {
        "hyp_id": hyp_id,
        "desktop_id": id_domain,
        "action": action,
        "total_time": total_time,
        "final_status": final_status,
        "intervals": intervals,
    }
    if log_level == "info":
        logs.workers.info(f"{log_data}")
    elif log_level == "warning":
        logs.workers.warning(f"{log_data}")
    else:
        logs.workers.error(f"{log_data}")


class HypWorkerThread(threading.Thread):
    def __init__(self, name, hyp_id, queue_actions, q_event_register, queue_master):
        threading.Thread.__init__(self)
        self.name = name
        self.hyp_id = hyp_id
        self.stop = False
        self.queue_actions = queue_actions
        self.queue_master = queue_master
        self.q_event_register = q_event_register
        self.h = False
        self.error = False
        self.viewer = get_hyp_viewer_info(hyp_id)
        self.last_api_call_time = time.time()
        self.hostname = None
        self.current_action = {}

        # Degraded state tracking for slow/overloaded hypervisor detection
        self.degraded = False
        self.degraded_since = None
        self.libvirt_stats = LibvirtOperationStats(hyp_id=hyp_id)

        self._stop_retries = {}
        self._stop_timers = {}
        self._inflight_calls = {}

    def run(self):
        """Main thread execution method"""
        try:
            self._initialize()
            if self.stop:
                return

            self._main_loop()
        except Exception as e:
            logs.workers.error(f"Unhandled exception in worker thread: {e}")
            logs.workers.error(traceback.format_exc())
        finally:
            self._cleanup()

    def _initialize(self):
        """Initialize the worker thread and hypervisor connection"""
        self.tid = get_tid()
        logs.workers.info(f"Starting thread: {self.name} (TID {self.tid})")

        # Register per-hypervisor timeout executor
        register_hypervisor_executor(self.hyp_id)

        # Get hypervisor connection parameters
        host_info = get_hyp_hostname_from_id(self.hyp_id)
        if not host_info or host_info[0] is False:
            self._set_error("Hostname not in database")
            return

        host, port, user, nvidia_enabled, init_vgpu_profiles = host_info
        port = int(port)
        self.hostname = host

        # Connect to hypervisor (libvirt qemu+ssh handshake also validates SSH)
        if not self._establish_connection(host, port, user, nvidia_enabled):
            return

        # Post-connect setup: reconcile domain state, mark the worker thread
        # Started, and start receiving libvirt events.
        self._reconcile_domains_on_connect()
        update_hyp_thread_status("worker", self.hyp_id, "Started")
        self.q_event_register.put(
            {
                "type": "add_hyp_to_receive_events",
                "hyp_id": self.hyp_id,
                "worker": self,
            }
        )

        # Get hypervisor info
        if not self._initialize_hypervisor_info(nvidia_enabled, init_vgpu_profiles):
            return

        # All initialization successful - set hypervisor online first
        update_table_field("hypervisors", self.hyp_id, "stats", self.h.stats, soft=True)
        update_hyp_status(self.hyp_id, "Online")

        # Clear any stale degraded/warning state from a previous session
        try:
            update_hyp_degraded_status(self.hyp_id, is_degraded=False)
            update_hyp_libvirt_warning(self.hyp_id, clear=True)
        except Exception as e:
            logs.workers.warning(
                f"[{self.hyp_id}] Failed to clear stale degraded state: {e}"
            )

        # Certificate expiration check disabled - was causing startup delays
        # try:
        #     update_table_field(
        #         "hypervisors",
        #         self.hyp_id,
        #         "viewer_status",
        #         self.h.get_hyp_video_status(),
        #         soft=True,
        #     )
        # except Exception as e:
        #     logs.workers.warning(
        #         f"Failed to update viewer status for {self.hyp_id}: {e}"
        #     )

    def _establish_connection(self, host, port, user, nvidia_enabled):
        """Establish connection to the hypervisor"""
        try:
            self.h = hyp(
                self.hyp_id,
                host,
                user=user,
                port=port,
                nvidia_enabled=nvidia_enabled,
            )

            if not self.h.conn:
                self._set_error("Cannot connect to libvirt")
                return False

            if self.h.conn.isAlive() != 1:
                self._set_error("Libvirt connection is not alive")
                return False

            return True
        except Exception as e:
            logs.exception_id.debug("0059")
            self._set_error(f"Exception during hypervisor connection: {e}")
            return False

    def _initialize_hypervisor_info(self, nvidia_enabled, init_vgpu_profiles):
        """Initialize hypervisor information."""
        logs.workers.info(
            f"[{self.hyp_id}] Starting hypervisor info initialization "
            f"(nvidia_enabled={nvidia_enabled})"
        )
        try:
            # Step 1: Get info from hypervisor
            logs.workers.info(
                f"[{self.hyp_id}] Step 1/4: Getting info from hypervisor..."
            )
            step_start = time.time()
            self.h.get_info_from_hypervisor(
                nvidia_enabled=nvidia_enabled,
                init_vgpu_profiles=init_vgpu_profiles,
            )
            logs.workers.info(
                f"[{self.hyp_id}] Step 1/4: get_info_from_hypervisor completed in {time.time() - step_start:.2f}s"
            )

            # Step 2: Get system stats
            logs.workers.info(f"[{self.hyp_id}] Step 2/4: Getting system stats...")
            step_start = time.time()
            self.h.get_system_stats()
            logs.workers.info(
                f"[{self.hyp_id}] Step 2/4: get_system_stats completed in {time.time() - step_start:.2f}s"
            )

            # Step 3: Load info from database
            logs.workers.info(
                f"[{self.hyp_id}] Step 3/4: Loading info from database..."
            )
            step_start = time.time()
            self.h.load_info_from_db()
            logs.workers.info(
                f"[{self.hyp_id}] Step 3/4: load_info_from_db completed in {time.time() - step_start:.2f}s"
            )

            # Step 4: Initialize NVIDIA if enabled
            if nvidia_enabled:
                logs.workers.info(
                    f"[{self.hyp_id}] Step 4/4: Initializing NVIDIA GPU support..."
                )
                step_start = time.time()
                self.h.init_nvidia()
                logs.workers.info(
                    f"[{self.hyp_id}] Step 4/4: init_nvidia completed in {time.time() - step_start:.2f}s"
                )
            else:
                logs.workers.info(
                    f"[{self.hyp_id}] Step 4/4: Skipping NVIDIA init (not enabled)"
                )

            # Check virtualization support
            if self.h.info["kvm_module"] not in ["intel", "amd"]:
                logs.workers.error(
                    f"Hypervisor {self.hyp_id} has no virtualization support"
                )
                update_hyp_status(
                    self.hyp_id,
                    "Error",
                    detail="KVM requires virtualization support (VT-x for Intel or AMD-V for AMD). "
                    "Check CPU capabilities and enable virtualization in BIOS.",
                )
                self.stop = True
                return False

            logs.workers.info(
                f"[{self.hyp_id}] Hypervisor info initialization completed successfully"
            )
            return True

        except SSHTimeoutError as e:
            logs.workers.error(
                f"[{self.hyp_id}] SSH timeout during hypervisor initialization: {e}"
            )
            self._set_error(f"SSH timeout during initialization: {e}")
            return False
        except Exception as e:
            logs.exception_id.debug("0059")
            logs.workers.error(
                f"[{self.hyp_id}] Failed to get hypervisor info: {e}\n{traceback.format_exc()}"
            )
            self._set_error(f"Failed to get hypervisor info: {e}")
            return False

    def _set_error(self, error_msg):
        """Set error state and update hypervisor status"""
        self.error = error_msg
        update_hyp_status(self.hyp_id, "Error", detail=error_msg)
        self.stop = True

    def _main_loop(self):
        """Main processing loop for actions"""
        last_stats_update = time.time()

        while not self.stop:
            action = {}
            intervals = []
            action_time = time.time()

            try:
                # Process actions from queue
                action = self.queue_actions.get(timeout=TIMEOUT_QUEUES)
                self.current_action = action
                action_time = time.time()

                # Process the action
                self._process_action(action, action_time, intervals)

            except queue.Empty:
                # No actions in queue, check connection
                self._check_connection(action_time, intervals)
            except Exception as e:
                logs.workers.error(
                    f"Error processing action {action.get('type', 'unknown')}: {e}"
                )
                logs.workers.error(traceback.format_exc())
                self._handle_action_error(action, e, action_time, intervals)

            # Reset current action
            self.current_action = {}

            # Update stats if necessary
            self._update_stats_if_needed(
                action, action_time, intervals, last_stats_update
            )
            last_stats_update = (
                time.time()
                if time.time() - last_stats_update > 10
                else last_stats_update
            )

    def _process_action(self, action, action_time, intervals):
        """Process an action based on its type"""
        action_type = action.get("type", "unknown")
        action_handlers = {
            "start_paused_domain": self._handle_start_paused_domain,
            "start_domain": self._handle_start_domain,
            "shutdown_domain": self._handle_shutdown_domain,
            "stop_domain": self._handle_stop_domain,
            "reset_domain": self._handle_reset_domain,
            "add_media_hot": lambda a, t, i: None,  # Placeholder as in original
            "update_status_db_from_running_domains": self._handle_update_status,
            "hyp_info": self._handle_hyp_info,
            "notify": self._handle_notify,
            "personal_unit": self._handle_personal_unit,
            "reconcile_late_create": self._handle_reconcile_late_create,
            "stop_thread": lambda a, t, i: setattr(self, "stop", True),
        }

        handler = action_handlers.get(action_type)
        if handler:
            handler(action, action_time, intervals)
        else:
            logs.workers.error(f"Unsupported action type: {action_type}")

        # Update desktop queue if appropriate
        if action_type in ITEMS_STATUS_MAP:
            self._update_queue_for_action(action, action_time, intervals)

    def _update_queue_for_action(self, action, action_time, intervals):
        """Update the desktop queue after processing an action"""
        try:
            t = time.time()
            self.update_desktops_queue()
            intervals.append({"update_desktops_queue": round(time.time() - t, 3)})
            log_action(
                self.hyp_id,
                action.get("id_domain"),
                action["type"],
                intervals,
                time.time() - action_time,
                ITEMS_STATUS_MAP[action["type"]],
            )
        except Exception as e:
            logs.workers.error(f"Error sending desktops queue to API: {e}")

    def _handle_action_error(self, action, exception, action_time, intervals):
        """Handle errors that occur during action processing"""
        if action.get("id_domain"):
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Error: {exception}",
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action.get("type", "unknown"),
                intervals,
                time.time() - action_time,
                "Failed",
            )

    def _update_stats_if_needed(
        self, action, action_time, intervals, last_stats_update
    ):
        """Update hypervisor stats if needed.

        Tracks slow responses to detect overloaded hypervisors.
        """
        current_time = time.time()
        if action.get("type") == "start_paused_domain":
            self._release_pending_start(action)
        if (
            action.get("type") in ["start_domain", "stop_domain"]
            or current_time - last_stats_update > 10
        ):
            try:
                t = time.time()
                self.h.get_system_stats()
                duration = time.time() - t
                duration_ms = duration * 1000
                intervals.append({"get_system_stats": round(duration, 3)})

                # Record slow responses for degradation tracking
                # (get_system_stats calls libvirt internally)
                if duration > LIBVIRT_OPERATION_WARNING:
                    logs.workers.warning(
                        f"[{self.hyp_id}] get_system_stats slow: {duration_ms:.0f}ms"
                    )
                    self.libvirt_stats.record_response(duration_ms, is_timeout=False)
                    self._update_warning_state(duration_ms)

                stats = self.h.stats
                if action.get("type") in ["start_domain", "stop_domain"]:
                    stats["last_action"] = {
                        "timestamp": current_time,
                        "action": action.get("type"),
                        "action_time": current_time - action_time,
                        "intervals": intervals,
                    }
                    stats["positioned_items"] = self.get_positioned_items()

                update_table_field(
                    "hypervisors", self.hyp_id, "stats", stats, soft=True
                )
                logs.workers.debug(f"Hypervisor {self.hyp_id} stats updated")
                if action.get("type") == "start_domain":
                    self._release_pending_start(action)
            except Exception as e:
                logs.workers.error(f"Failed to update hypervisor stats: {e}")
                # Handle connection loss - trigger reconnection
                if is_libvirt_connection_error(e) or not self.h.connected:
                    logs.workers.warning(
                        f"Connection lost to hypervisor {self.hyp_id}, attempting reconnect"
                    )
                    self._try_reconnect()

    def _release_pending_start(self, action):
        try:
            from engine.models.balancers import release_pending_start

            release_pending_start(self.hyp_id, action.get("id_domain"))
        except Exception as e:
            logs.workers.warning(f"[{self.hyp_id}] pending start not released: {e}")

    def _check_connection(self, action_time, intervals):
        """Check if connection is alive with timeout tracking"""
        try:
            t = time.time()
            self._execute_libvirt_with_timeout(
                self.h.conn.isAlive,
                operation_name="conn.isAlive",
                intervals=intervals,
            )

            elapsed = time.time() - t
            if elapsed > 1:
                log_action(
                    self.hyp_id,
                    None,
                    "libvirt_isAlive",
                    intervals,
                    time.time() - action_time,
                    "Finished, but took too long",
                    "warning",
                )
        except LibvirtTimeoutError as e:
            logs.workers.warning(
                f"[{self.hyp_id}] isAlive check timed out, hypervisor may be overloaded"
            )
            # Don't reconnect on timeout - hypervisor is just slow
            # The degradation logic will handle excluding it from balancer
        except Exception:
            logs.workers.info(
                f"Connection test failed for hypervisor {self.hostname}, attempting to reconnect"
            )
            self._try_reconnect()

    def _try_reconnect(self):
        """Try to reconnect to the hypervisor using exponential backoff with jitter"""
        host = self.hostname

        # If connection is marked as closed, skip stale socket checks and reconnect directly
        if not self.h.connected:
            logs.workers.info(
                f"Connection marked as closed, creating fresh connection to {host}"
            )
            self._handle_failed_reconnection()
            return

        alive = False
        # Exponential backoff parameters
        base_delay = TIMEOUT_BETWEEN_RETRIES_HYP_IS_ALIVE
        max_delay = 30.0  # Maximum delay between retries

        # Try multiple reconnection attempts with existing connection
        for i in range(RETRIES_HYP_IS_ALIVE):
            # Calculate delay with exponential backoff and jitter
            # Formula: min(base * 2^attempt, max) * (0.5 + random())
            exponential_delay = min(base_delay * (2**i), max_delay)
            jitter = 0.5 + random.random()  # Random factor between 0.5 and 1.5
            delay = exponential_delay * jitter

            logs.workers.info(
                f"Retry hypervisor connection {i+1}/{RETRIES_HYP_IS_ALIVE} "
                f"(waiting {delay:.1f}s)"
            )
            try:
                time.sleep(delay)
                self.h.conn.getLibVersion()
                alive = True
                logs.workers.info(f"Hypervisor {host} is alive")
                break
            except Exception as e:
                logs.exception_id.debug("0066")
                logs.workers.info(f"Hypervisor {host} is NOT alive. Exception: {e}")

        if not alive:
            self._handle_failed_reconnection()

    def _handle_failed_reconnection(self):
        """Handle case where reconnection fails — retry with backoff before giving up"""
        base_delay = TIMEOUT_BETWEEN_RETRIES_HYP_IS_ALIVE
        max_delay = 30.0

        for i in range(RETRIES_HYP_IS_ALIVE):
            exponential_delay = min(base_delay * (2**i), max_delay)
            jitter = 0.5 + random.random()
            delay = exponential_delay * jitter

            logs.workers.info(
                f"Full reconnection attempt {i+1}/{RETRIES_HYP_IS_ALIVE} "
                f"for {self.hostname} (waiting {delay:.1f}s)"
            )
            time.sleep(delay)

            try:
                try:
                    if self.h.conn:
                        self.h.conn.close()
                except Exception:
                    pass

                self.h.connect_to_hyp()
                self.h.conn.getLibVersion()
                if not self._reconcile_domains_on_connect(retries=()):
                    raise RuntimeError("could not list the domains")
                update_hyp_status(self.hyp_id, "Online")
                # the events subscription is a separate connection: re-subscribe in case no close callback fired
                self.q_event_register.put(
                    {
                        "type": "add_hyp_to_receive_events",
                        "hyp_id": self.hyp_id,
                        "worker": self,
                    }
                )
                logs.workers.info(
                    f"Successfully reconnected to hypervisor {self.hostname}; "
                    f"events re-subscription queued for {self.hyp_id}"
                )
                return
            except Exception:
                logs.workers.warning(
                    f"Reconnection attempt {i+1}/{RETRIES_HYP_IS_ALIVE} "
                    f"failed for {self.hostname}"
                )

        logs.workers.error(
            f"Failed to reconnect to hypervisor {self.hostname} "
            f"after {RETRIES_HYP_IS_ALIVE} attempts"
        )
        reason = getattr(self.h, "fail_connected_reason", "Connection failed")
        update_hyp_status(self.hyp_id, "Error", reason)
        update_domains_started_in_hyp_to_unknown(self.hyp_id)
        logs.workers.error(
            f"Worker thread for hypervisor {self.hyp_id} exiting due to error"
        )
        self.error = True
        self.stop = True

    # =========================================================================
    # Degraded State Management for Slow/Overloaded Hypervisors
    # =========================================================================

    def _execute_libvirt_with_timeout(
        self,
        func,
        args=(),
        kwargs=None,
        operation_name="unknown",
        intervals=None,
        timeout=None,
    ):
        """Execute a libvirt operation with timeout tracking.

        Wraps libvirt calls to detect slow/overloaded hypervisors.
        Records response times and updates degraded state as needed.

        Args:
            func: The libvirt function to call
            args: Positional arguments for func
            kwargs: Keyword arguments for func
            operation_name: Name for logging/errors
            intervals: List to append timing info (optional)
            timeout: Per-call override (seconds). Defaults to
                LIBVIRT_OPERATION_TIMEOUT. Callers bump this for operations
                known to be slow on the hot path — e.g. createXML of a GPU
                domain that falls back to 4K-page VFIO mapping.

        Returns:
            The result of the libvirt call

        Raises:
            LibvirtTimeoutError: If the operation times out
            Other exceptions: Passed through from libvirt
        """
        if kwargs is None:
            kwargs = {}
        effective_timeout = (
            timeout if timeout is not None else LIBVIRT_OPERATION_TIMEOUT
        )

        start_time = time.time()
        try:
            result = execute_with_timeout(
                func,
                args=args,
                kwargs=kwargs,
                timeout=effective_timeout,
                operation_name=operation_name,
                hyp_id=self.hyp_id,
            )

            # Record successful response
            duration_ms = (time.time() - start_time) * 1000
            self.libvirt_stats.record_response(duration_ms, is_timeout=False)

            # Update warning state in database if response was slow
            if duration_ms > LIBVIRT_OPERATION_WARNING * 1000:
                self._update_warning_state(duration_ms)
            else:
                # Clear warning if we're getting normal responses
                self._check_clear_warning()

            # Check for recovery if we're degraded
            if self.degraded:
                self._check_recovery()

            if intervals is not None:
                intervals.append({operation_name: round(duration_ms / 1000, 3)})

            return result

        except LibvirtTimeoutError as e:
            # Record timeout
            duration_ms = (time.time() - start_time) * 1000
            self.libvirt_stats.record_response(duration_ms, is_timeout=True)

            if intervals is not None:
                intervals.append({operation_name: "TIMEOUT"})

            # Check if we should degrade
            if not self.degraded and self.libvirt_stats.should_degrade():
                self._mark_degraded(f"timeout during {operation_name}")

            raise

        except libvirtError as e:
            self._note_host_error(e, operation_name)
            raise

    def _note_host_error(self, error, operation_name):
        """Count a host error and degrade the hypervisor on too many."""
        if not is_host_error(error):
            return
        count = self.libvirt_stats.record_host_error()
        message = str(error)
        logs.workers.warning(
            f"[{self.hyp_id}] Host error during {operation_name} "
            f"(count: {count}/{HOST_ERROR_THRESHOLD} in {HOST_ERROR_WINDOW_SECONDS}s): "
            f"{message}"
        )
        if not self.libvirt_stats.should_degrade():
            return
        reason = f"host error during {operation_name}: {message}"[
            :DEGRADED_REASON_MAX_CHARS
        ]
        if self.degraded:
            # someone may have cleared the row meanwhile; since is kept
            try:
                update_hyp_degraded_status(
                    self.hyp_id,
                    is_degraded=True,
                    reason=reason,
                    source=DEGRADED_BY_HOST_ERRORS,
                )
            except Exception as e:
                logs.workers.error(
                    f"[{self.hyp_id}] Failed to update degraded status: {e}"
                )
            return
        self._mark_degraded(reason, source=DEGRADED_BY_HOST_ERRORS)

    def _update_warning_state(self, duration_ms):
        """Update the libvirt_warning field in database for webapp display.

        Args:
            duration_ms: The slow response time in milliseconds
        """
        try:
            update_hyp_libvirt_warning(
                self.hyp_id,
                slow_count=self.libvirt_stats.slow_response_count,
                avg_ms=int(self.libvirt_stats.get_average_ms()),
            )

            # Check if we should degrade due to slow responses
            if not self.degraded and self.libvirt_stats.should_degrade():
                self._mark_degraded("slow_response")

        except Exception as e:
            logs.workers.error(f"[{self.hyp_id}] Failed to update libvirt_warning: {e}")

    def _check_clear_warning(self):
        """Clear libvirt_warning if we have enough normal responses."""
        if self.libvirt_stats.normal_response_count >= 3:
            try:
                update_hyp_libvirt_warning(self.hyp_id, clear=True)
            except Exception as e:
                logs.workers.debug(
                    f"[{self.hyp_id}] Failed to clear libvirt_warning: {e}"
                )

    def _mark_degraded(self, reason, source=None):
        """Mark hypervisor as degraded due to slow responses or timeouts.

        Sets cap_status to false to exclude from balancer, notifies
        orchestrator to migrate queued actions.

        Args:
            reason: Human-readable reason for degradation
            source: Who alone may clear it (see update_hyp_degraded_status)
        """
        if self.degraded:
            return  # Already degraded

        logs.workers.warning(
            f"[{self.hyp_id}] Marking hypervisor as DEGRADED: {reason}"
        )

        self.degraded = True
        self.degraded_since = time.time()

        try:
            # Update database to exclude from balancer and show in webapp
            update_hyp_degraded_status(
                self.hyp_id, is_degraded=True, reason=reason, source=source
            )

            # Notify orchestrator to migrate queued actions
            self.queue_master.put(
                {
                    "type": "hyp_degraded",
                    "hyp_id": self.hyp_id,
                    "reason": reason,
                }
            )

        except Exception as e:
            logs.workers.error(f"[{self.hyp_id}] Failed to update degraded status: {e}")

    def _check_recovery(self):
        """Check if hypervisor should recover from degraded state.

        Called after each successful libvirt operation. Requires
        minimum time in degraded state and enough consecutive
        normal responses.
        """
        if not self.degraded:
            return

        if not self.libvirt_stats.should_recover(self.degraded_since):
            return

        logs.workers.info(f"[{self.hyp_id}] Hypervisor recovering from degraded state")

        self.degraded = False
        self.degraded_since = None
        self.libvirt_stats.reset()

        try:
            # Restore cap_status and clear degraded field
            update_hyp_degraded_status(self.hyp_id, is_degraded=False)

            # Clear any warning state too
            update_hyp_libvirt_warning(self.hyp_id, clear=True)

            logs.workers.info(
                f"[{self.hyp_id}] Hypervisor recovered from degraded state"
            )

        except Exception as e:
            logs.workers.error(f"[{self.hyp_id}] Failed to clear degraded status: {e}")

    def _cleanup(self):
        """Clean up resources before thread termination"""
        try:
            update_hyp_thread_status("worker", self.hyp_id, "Stopping")

            # Unregister per-hypervisor timeout executor
            unregister_hypervisor_executor(self.hyp_id)

            # Disconnect from hypervisor
            if self.h:
                try:
                    self.h.disconnect()
                except Exception as e:
                    logs.exception_id.debug("0066")
                    logs.workers.error(
                        f"Unable to disconnect from hypervisor {self.hyp_id}: {e}"
                    )

            # Remove from event registry
            self.q_event_register.put(
                {"type": "del_hyp_to_receive_events", "hyp_id": self.hyp_id}
            )

            # Notify master thread
            self.queue_master.put(
                {"type": "thread_hyp_worker_dead", "hyp_id": self.hyp_id}
            )

        except Exception as e:
            logs.exception_id.debug("0067")
            logs.workers.error(f"Error in cleanup for hypervisor {self.hyp_id}: {e}")

    def _lookup_domain(self, action, intervals, action_name="lookup"):
        """Common method to look up a domain by name with timeout tracking"""
        try:
            domain = self._execute_libvirt_with_timeout(
                self.h.conn.lookupByName,
                args=(action["id_domain"],),
                operation_name=f"conn.lookupByName for {action_name}",
                intervals=intervals,
            )
            return domain, None
        except LibvirtTimeoutError as e:
            return None, e
        except libvirtError as e:
            return None, e
        except Exception as e:
            return None, e

    def _handle_libvirt_error(self, action, e, action_time, intervals, operation):
        """Handle common libvirt errors including timeouts"""
        error_msg = str(e)
        if isinstance(e, libvirtError):
            error_msg = e.get_error_message()

        # Handle timeout - hypervisor is overloaded, not disconnected
        if isinstance(e, LibvirtTimeoutError):
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Timeout during {operation}: hypervisor overloaded",
            )
            logs.workers.warning(
                f"Timeout in {operation} for domain {action['id_domain']}: {e}"
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )
            return True

        if is_libvirt_connection_error(e):
            # Connection lost - mark hypervisor as failed
            update_hyp_status(self.hyp_id, "Error", detail=error_msg)
            self.stop = True
            update_domains_started_in_hyp_to_unknown(self.hyp_id)
            return

        if (
            isinstance(e, libvirtError)
            and e.get_error_code() == VIR_ERR_NO_DOMAIN
            and operation == "stop"
        ):
            # Domain already undefined - this is OK for stop operations
            return False

        # Normal error handling
        update_domain_status(
            "Failed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=f"Error during {operation}: {error_msg}",
        )
        logs.workers.error(
            f"LibvirtError in {operation} for domain {action['id_domain']}: {error_msg}"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Failed",
        )
        return True

    def _pick_createxml_timeout(self, action):
        """Return the libvirt createXML timeout (seconds) for this action.

        GPU starts that have to fall back to 4K-page RAM (hugepages
        insufficient) may need several minutes for VFIO mapping; the
        engine flags those at XML-build time via ``expects_slow_createxml``.
        Normal starts keep the short default so a genuinely-stuck
        hypervisor still gets flagged fast.
        """
        if action.get("expects_slow_createxml"):
            logs.workers.info(
                f"Using extended createXML timeout {LIBVIRT_CREATEXML_TIMEOUT_GPU_SLOW}s "
                f"for {action.get('id_domain')} on {self.hyp_id} (GPU start with "
                f"4K-page fallback — slower VFIO mapping expected)"
            )
            return LIBVIRT_CREATEXML_TIMEOUT_GPU_SLOW
        return LIBVIRT_OPERATION_TIMEOUT

    def _reconcile_domains_on_connect(self, retries=RECONCILE_ON_CONNECT_RETRY_S):
        """List the domains under the libvirt timeout; rows it cannot settle wait for the broom."""
        for attempt, delay in enumerate((*retries, None), start=1):
            try:
                states = self._execute_libvirt_with_timeout(
                    self.h.list_domain_states,
                    operation_name="libvirt listAllDomains (reconcile on connect)",
                )
                self.h.update_domain_coherence_in_db(states)
                return True
            except Exception as e:
                if delay is None or self.stop:
                    logs.workers.error(
                        f"[{self.hyp_id}] could not reconcile its domains after "
                        f"{attempt} attempt(s): {e}; the broom settles them"
                    )
                    return False
                logs.workers.warning(
                    f"[{self.hyp_id}] reconcile of its domains failed ({e}); "
                    f"attempt {attempt + 1} in {delay}s"
                )
                time.sleep(delay)
        return False

    def _refuse_start_while_held(self, action, action_time, intervals):
        held = domain_guard.holder(action["id_domain"])
        if held is None:
            return False
        update_domain_status(
            "Failed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=(
                f"Not started: its {held['operation']} on {held['hyp_id']} has not "
                "answered yet, starting it again could run it twice"
            ),
        )
        logs.workers.warning(
            f"[{self.hyp_id}] refused to start {action['id_domain']}: held by "
            f"{held['hyp_id']} ({held['operation']})"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Failed",
        )
        return True

    def _track_late_create(self, action, error):
        """Leave the status as is and reconcile the createXML when it answers."""
        future = getattr(error, "future", None)
        domain_id = action["id_domain"]
        if future is None:
            return False
        try:
            status_at_timeout = get_domain_status(domain_id)
        except Exception:
            status_at_timeout = None
        domain_guard.hold(domain_id, self.hyp_id, "createXML")
        self._inflight_calls[domain_id] = ("create", future)
        late = {
            "type": "reconcile_late_create",
            "id_domain": domain_id,
            "action": action,
            "status_at_timeout": status_at_timeout,
            "future": future,
        }
        future.add_done_callback(lambda _f: self._requeue(late))
        logs.workers.warning(
            f"[{self.hyp_id}] createXML of {domain_id} has not answered after "
            f"{error.timeout}s; it stays {status_at_timeout} until libvirt does"
        )
        return True

    def _handle_reconcile_late_create(self, late, action_time, intervals):
        domain_id = late["id_domain"]
        action = late["action"]
        future = late["future"]
        entry = self._inflight_calls.get(domain_id)
        if entry is not None and entry[1] is future:
            self._inflight_calls.pop(domain_id, None)
        domain_guard.release(domain_id, self.hyp_id)
        try:
            current = get_domain_status(domain_id)
        except Exception:
            current = None
        error = future.exception()
        if error is not None:
            logs.workers.warning(
                f"[{self.hyp_id}] late createXML of {domain_id} failed: {error}"
            )
            if current != late["status_at_timeout"]:
                return
            if action["type"] == "start_domain":
                self._handle_libvirt_error_in_start_domain(
                    error, action, action_time, intervals
                )
            elif isinstance(error, libvirtError):
                self._handle_libvirt_error_in_start_paused(
                    error, action, action_time, intervals
                )
            else:
                self._handle_generic_error_in_start_paused(
                    error, action, action_time, intervals
                )
            return
        dom = future.result()
        adopt = action["type"] == "start_domain" and (
            current == late["status_at_timeout"] or current == "Started"
        )
        if adopt:
            logs.workers.warning(
                f"[{self.hyp_id}] late createXML of {domain_id} answered; adopting it"
            )
            try:
                xml_started = self._execute_libvirt_with_timeout(
                    dom.XMLDesc,
                    args=(VIR_DOMAIN_XML_SECURE,),
                    operation_name="libvirt XMLDesc",
                    intervals=intervals,
                )
                live_xml_cache.set(domain_id, xml_started)
                self._process_domain_startup(
                    xml_started, action, action_time, intervals
                )
                return
            except Exception as e:
                logs.workers.error(
                    f"[{self.hyp_id}] could not adopt late {domain_id}: {e}"
                )
        logs.workers.warning(
            f"[{self.hyp_id}] late createXML of {domain_id} answered while it is "
            f"{current}; destroying the domain it left"
        )
        try:
            self._execute_libvirt_with_timeout(
                dom.destroy,
                operation_name="libvirt domain.destroy() of a late create",
                intervals=intervals,
            )
        except Exception as e:
            logs.workers.error(
                f"[{self.hyp_id}] could not destroy late {domain_id}: {e}"
            )
            return
        if (
            action["type"] == "start_paused_domain"
            and current == late["status_at_timeout"]
        ):
            update_domain_status(
                "Stopped",
                domain_id,
                hyp_id="",
                detail="Domain created and test OK: Started, paused and now stopped",
                expected_status=current,
            )
        elif action["type"] == "start_domain" and current == late["status_at_timeout"]:
            update_domain_status(
                "Failed",
                domain_id,
                hyp_id=self.hyp_id,
                detail="Started late and could not be adopted",
                expected_status=current,
            )

    def _requeue(self, action):
        if not self.stop:
            self.queue_actions.put(action)

    def _schedule_stop_retry(self, action, error=None):
        domain_id = action["id_domain"]
        attempt = action.get("stop_attempt", 0) + 1
        delay = STOP_RETRY_BACKOFF_S[min(attempt, len(STOP_RETRY_BACKOFF_S)) - 1]
        token = action.get("stop_token") or f"{domain_id}:{time.time()}"
        self._stop_retries[domain_id] = token
        retry = dict(action, stop_attempt=attempt, stop_token=token)
        future = getattr(error, "future", None)
        if future is not None:
            self._inflight_calls[domain_id] = (
                "destroy" if "destroy" in error.operation else "lookup",
                future,
            )
            future.add_done_callback(lambda _f: self._requeue(retry))
        domain_guard.hold(domain_id, self.hyp_id, "destroy")
        if not action.get("not_change_status", False):
            update_domain_status(
                "Stopping",
                domain_id,
                hyp_id=self.hyp_id,
                detail=(
                    f"Destroy has not answered on {self.hyp_id}; "
                    f"attempt {attempt + 1} in {delay}s"
                ),
                expected_status="Stopping",
            )
        logs.workers.warning(
            f"[{self.hyp_id}] destroy of {domain_id} has not answered; "
            f"attempt {attempt + 1} in {delay}s"
        )
        self._cancel_stop_timer(domain_id)
        timer = threading.Timer(delay, self._requeue, args=(retry,))
        timer.daemon = True
        self._stop_timers[domain_id] = timer
        timer.start()

    def _cancel_stop_timer(self, domain_id):
        timer = self._stop_timers.pop(domain_id, None)
        if timer is not None:
            timer.cancel()

    def _stop_resolved(self, domain_id):
        self._cancel_stop_timer(domain_id)
        self._stop_retries.pop(domain_id, None)
        self._inflight_calls.pop(domain_id, None)
        domain_guard.release(domain_id, self.hyp_id)

    # Action handlers
    def _handle_start_paused_domain(self, action, action_time, intervals):
        """Handle start_paused_domain action"""
        if self._refuse_start_while_held(action, action_time, intervals):
            return
        logs.workers.debug(f"XML to start paused domain: {action['xml'][30:100]}")

        createxml_timeout = self._pick_createxml_timeout(action)

        try:
            # Create domain in paused state with timeout tracking
            try:
                self._execute_libvirt_with_timeout(
                    self.h.conn.createXML,
                    args=(action["xml"],),
                    kwargs={"flags": VIR_DOMAIN_START_PAUSED},
                    operation_name="libvirt createXML paused",
                    intervals=intervals,
                    timeout=createxml_timeout,
                )
            except LibvirtTimeoutError as e:
                if self._track_late_create(action, e):
                    return
                raise

            # Check for paused domains
            FLAG_LIST_DOMAINS_PAUSED = 32
            list_all_domains = self._execute_libvirt_with_timeout(
                self.h.conn.listAllDomains,
                args=(FLAG_LIST_DOMAINS_PAUSED,),
                operation_name="libvirt listAllDomains(paused)",
                intervals=intervals,
            )

            list_names_domains = [d.name() for d in list_all_domains]
            dict_domains = dict(zip(list_names_domains, list_all_domains))

            if action["id_domain"] in list_names_domains:
                domain = dict_domains[action["id_domain"]]
                self._handle_paused_domain_test(domain, action, action_time, intervals)
            else:
                self._handle_domain_not_found_in_pause(action, action_time, intervals)

        except LibvirtTimeoutError as e:
            self._handle_libvirt_error_in_start_paused(
                e, action, action_time, intervals
            )
        except libvirtError as e:
            self._handle_libvirt_error_in_start_paused(
                e, action, action_time, intervals
            )
        except Exception as e:
            self._handle_generic_error_in_start_paused(
                e, action, action_time, intervals
            )

    def _handle_paused_domain_test(self, domain, action, action_time, intervals):
        """Handle testing of paused domain"""
        domain_active = True
        try:
            # Test domain is active then destroy it with timeout tracking
            self._execute_libvirt_with_timeout(
                domain.isActive,
                operation_name="libvirt domain.isActive()",
                intervals=intervals,
            )

            self._execute_libvirt_with_timeout(
                domain.destroy,
                operation_name="libvirt domain.destroy()",
                intervals=intervals,
            )

            try:
                self._execute_libvirt_with_timeout(
                    domain.isActive,
                    operation_name="libvirt domain.isActive()",
                    intervals=intervals,
                )
            except Exception:
                logs.exception_id.debug("0060")
                logs.workers.debug(
                    f"Verified domain {action['id_domain']} is destroyed"
                )

            domain_active = False
        except (LibvirtTimeoutError, libvirtError) as e:
            error_msg = (
                str(e)
                if isinstance(e, LibvirtTimeoutError)
                else pformat(e.get_error_message())
            )
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Domain failed when trying to destroy from paused state",
            )
            logs.workers.error(
                f"Exception in libvirt starting paused XML for domain {action['id_domain']} "
                f"in hypervisor {self.hyp_id}. Exception: {error_msg}"
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )
            return

        # Handle test result
        if not domain_active:
            # Success case
            update_domain_status(
                "Stopped",
                action["id_domain"],
                hyp_id="",
                detail=f"Domain created and test OK: Started, paused and now stopped",
            )
            logs.workers.debug(
                f"Domain {action['id_domain']} creating operation finished. Ready to use."
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Stopped",
            )
        else:
            # Failed to destroy properly
            update_domain_status(
                "Crashed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail="Domain is created, started in pause mode but not destroyed",
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Crashed",
            )

    def _handle_domain_not_found_in_pause(self, action, action_time, intervals):
        """Handle case where domain isn't found in paused domains list"""
        update_domain_status(
            "Crashed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=f"XML for domain cannot start in pause mode, unknown cause",
        )
        logs.workers.error(
            f"XML for domain {action['id_domain']} cannot start in pause mode in "
            f"hypervisor {self.hyp_id}, unknown cause"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Crashed",
        )

    def _handle_libvirt_error_in_start_paused(self, e, action, action_time, intervals):
        """Handle libvirt errors in start_paused_domain including timeouts"""
        # Handle timeout separately
        if isinstance(e, LibvirtTimeoutError):
            error_msg = str(e)
            detail = "Timeout starting domain in pause mode: hypervisor overloaded"
        else:
            error_msg = pformat(e.get_error_message())
            detail = "Domain failed to start in pause mode"

        update_domain_status(
            "Failed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=detail,
        )
        logs.workers.error(
            f"Exception in libvirt starting paused XML for domain {action['id_domain']} "
            f"in hypervisor {self.hyp_id}. Exception: {error_msg}"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Failed",
        )

    def _handle_generic_error_in_start_paused(self, e, action, action_time, intervals):
        """Handle generic errors in start_paused_domain"""
        logs.exception_id.debug("0061")
        update_domain_status(
            "Crashed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=f"Domain failed to start in pause mode: {e}",
        )
        logs.workers.error(
            f"Exception starting paused XML for domain {action['id_domain']}: {e}"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Crashed",
        )

    def _is_old_ovs_hypervisor(self):
        """Check if this hypervisor uses old-style libvirt-managed OVS"""
        return get_table_field("hypervisors", self.hyp_id, "old_ovs") is True

    def _convert_xml_to_old_ovs(self, xml_str):
        """Convert new ethernet interfaces to old libvirt-managed OVS style

        Transforms:
          <interface type='ethernet'>
            <mac address='XX:XX:XX:XX:XX:XX'/>
            <model type='virtio'/>
            <driver name='vhost'/>
          </interface>

        To:
          <interface type='bridge'>
            <source bridge='ovsbr0'/>
            <mac address='XX:XX:XX:XX:XX:XX'/>
            <virtualport type='openvswitch'/>
            <vlan><tag id='VLAN_ID'/></vlan>
            <model type='virtio'/>
          </interface>

        Uses mac2network metadata to get VLAN IDs, then removes the metadata.
        """
        from io import StringIO

        from lxml import etree

        parser = etree.XMLParser(remove_blank_text=True)
        tree = etree.parse(StringIO(xml_str), parser)
        root = tree.getroot()

        # Extract mac2network mappings from metadata
        isard_ns = "http://isardvdi.com"
        mac2vlan = {}
        mac2bridge = {}
        mac2network = root.find(f".//{{{isard_ns}}}mac2network")
        if mac2network is not None:
            for mapping in mac2network.findall(f"{{{isard_ns}}}mapping"):
                mac = mapping.get("mac", "").lower()
                vlan_id = mapping.get("vlan_id")
                bridge = mapping.get("bridge", "ovsbr0")
                if mac and vlan_id:
                    mac2vlan[mac] = vlan_id
                    mac2bridge[mac] = bridge
            # Remove mac2network metadata (old hypervisors don't need it)
            mac2network.getparent().remove(mac2network)

        # Convert ethernet interfaces to bridge+ovs
        for iface in root.findall(".//interface[@type='ethernet']"):
            mac_elem = iface.find("mac")
            if mac_elem is None:
                continue
            mac = mac_elem.get("address", "").lower()
            vlan_id = mac2vlan.get(mac)

            if vlan_id:
                # Change type to bridge
                iface.set("type", "bridge")

                # Add source bridge
                source = etree.SubElement(iface, "source")
                source.set("bridge", mac2bridge.get(mac, "ovsbr0"))

                # Add virtualport
                vport = etree.SubElement(iface, "virtualport")
                vport.set("type", "openvswitch")

                # Add VLAN tag
                vlan = etree.SubElement(iface, "vlan")
                tag = etree.SubElement(vlan, "tag")
                tag.set("id", str(vlan_id))

                # Remove driver element (not used in bridge type)
                driver = iface.find("driver")
                if driver is not None:
                    iface.remove(driver)
            else:
                logs.workers.warning(
                    f"No VLAN mapping found for MAC {mac} on old_ovs hypervisor {self.hyp_id}"
                )

        return etree.tostring(root, encoding="unicode", pretty_print=True)

    def _probe_vfio_device(self, bdf):
        """Return (driver, node_ready, raw_output); driver is None when the output is unreadable."""
        cmd = (
            f"d=/sys/bus/pci/devices/{bdf}; "
            '[ -e "$d" ] || { echo DRIVER=missing; exit 0; }; '
            'if [ -L "$d/driver" ]; then drv=$(basename "$(readlink "$d/driver")"); '
            "else drv=none; fi; "
            'echo "DRIVER=$drv"; '
            '[ "$drv" = vfio-pci ] || exit 0; '
            'g=$(basename "$(readlink "$d/iommu_group")"); '
            'if [ ! -e "/dev/vfio/$g" ]; then '
            'dev=$(cat "/sys/class/vfio/$g/dev") && '
            'mknod "/dev/vfio/$g" c "${dev%%:*}" "${dev##*:}" && '
            'chmod 0666 "/dev/vfio/$g" || { echo NODE=failed; exit 0; }; fi; '
            "echo NODE=ready"
        )
        result = execute_commands(self.hostname, [cmd], port=self.h.port)
        out = (result[0].get("out") or "").strip()
        err = (result[0].get("err") or "").strip()
        fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        return (
            fields.get("DRIVER"),
            fields.get("NODE") == "ready",
            f"{out} {err}".strip(),
        )

    def _rebind_passthrough_card(self, pci_bus_id, bdf, driver):
        """Bind an idle passthrough card back to vfio-pci; return None or why it was not done."""
        pci_info = (getattr(self.h, "info_nvidia", None) or {}).get(pci_bus_id) or {}
        profile = pci_info.get("vgpu_profile")
        if profile != "passthrough":
            return (
                f"GPU {bdf} is bound to {driver}, not vfio-pci, and its profile is "
                f"{profile!r}, so it is not rebound"
            )
        if not pci_info.get("path"):
            return f"GPU {bdf} is bound to {driver}, not vfio-pci, and has no path info"
        # Never deliberate: the hypervisor leaves a card with any live consumer untouched.
        report = self.h._apply_via_cli(
            f"{self.hyp_id}-{pci_bus_id}", pci_info, "passthrough", deliberate=False
        )
        result = (report or {}).get("result")
        if result not in ("applied", "noop"):
            reason = (report or {}).get("error") or result or "no report"
            return (
                f"GPU {bdf} is bound to {driver}, not vfio-pci, and could not be "
                f"rebound: {reason}"
            )
        logs.workers.warning(
            f"GPU {bdf} on {self.hyp_id} was bound to {driver}; rebound to vfio-pci "
            "before starting"
        )
        return None

    def _ensure_vfio_device(self, pci_bus_id):
        """Return None when the card is ready for passthrough, else the failure detail."""
        parts = pci_bus_id.replace("pci_", "").split("_")
        bdf = f"{parts[0]}:{parts[1]}:{parts[2]}.{parts[3]}"
        try:
            driver, node_ready, out = self._probe_vfio_device(bdf)
            if driver not in (None, "missing", "vfio-pci"):
                error = self._rebind_passthrough_card(pci_bus_id, bdf, driver)
                if error:
                    logs.workers.error(error)
                    return error
                driver, node_ready, out = self._probe_vfio_device(bdf)
        except Exception as e:
            error = f"Could not check GPU {bdf} driver on {self.hyp_id}: {e}"
            logs.workers.error(error)
            return error
        if driver is None:
            error = f"Could not check GPU {bdf} driver on {self.hyp_id}: {out!r}"
        elif driver == "missing":
            error = f"GPU {bdf} is not present on {self.hyp_id}"
        elif driver != "vfio-pci":
            error = f"GPU {bdf} is bound to {driver}, not vfio-pci"
        elif not node_ready:
            error = (
                f"GPU {bdf} is bound to vfio-pci but /dev/vfio could not be prepared"
            )
        else:
            return None
        logs.workers.error(error)
        return error

    def _handle_start_domain(self, action, action_time, intervals):
        """Handle start_domain action"""
        if self._refuse_start_while_held(action, action_time, intervals):
            return
        xml = action["xml"]

        # Convert to old-style OVS XML for legacy hypervisors
        if self._is_old_ovs_hypervisor():
            xml = self._convert_xml_to_old_ovs(xml)
            logs.workers.debug(
                f"Converted XML to old-style OVS for hypervisor {self.hyp_id}"
            )

        logs.workers.debug(f"XML to start domain: {xml[30:100]}")

        # For PCI passthrough desktops, ensure /dev/vfio/<group> exists
        # inside the hypervisor container before libvirt tries to use it
        pci_bus_ids = action.get("pci_bus_ids")
        if pci_bus_ids is None:
            pci_bus_ids = (
                [action["pci_bus_id"]]
                if action.get("profile") == "passthrough" and action.get("pci_bus_id")
                else []
            )
        for pci_bus_id in pci_bus_ids:
            error = self._ensure_vfio_device(pci_bus_id)
            if error:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
                update_domain_status(
                    "Failed",
                    action["id_domain"],
                    hyp_id=self.hyp_id,
                    detail=f"{error} ({stamp})",
                )
                return

        createxml_timeout = self._pick_createxml_timeout(action)

        try:
            # Create the domain with timeout tracking
            try:
                dom = self._execute_libvirt_with_timeout(
                    self.h.conn.createXML,
                    args=(xml,),
                    operation_name="libvirt createXML",
                    intervals=intervals,
                    timeout=createxml_timeout,
                )
            except LibvirtTimeoutError as e:
                if self._track_late_create(action, e):
                    return
                raise

            # Get XML description with timeout tracking. VIR_DOMAIN_XML_SECURE
            # includes the spice/vnc password; it does not affect graphics-port
            # extraction below and lets us cache the real running XML (secrets
            # included) in engine RAM for admin viewing. Never persisted to DB.
            xml_started = self._execute_libvirt_with_timeout(
                dom.XMLDesc,
                args=(VIR_DOMAIN_XML_SECURE,),
                operation_name="libvirt XMLDesc",
                intervals=intervals,
            )
            live_xml_cache.set(action["id_domain"], xml_started)

            # Process domain startup
            self._process_domain_startup(xml_started, action, action_time, intervals)

        except LibvirtTimeoutError as e:
            self._handle_libvirt_error_in_start_domain(
                e, action, action_time, intervals
            )
        except libvirtError as e:
            # Hugepage-backed guest RAM couldn't be mapped: the 1 GiB hugepage
            # pool was momentarily exhausted (concurrent GPU starts can
            # over-commit it faster than the balancer's free-hugepage view
            # refreshes). A GPU desktop MUST be able to start on normal RAM
            # rather than hard-fail, so RETRY ONCE with 4K pages (slower VFIO
            # mapping) -- the same degradation the engine's native low-hugepage
            # path chooses up front.
            if (
                "unable to map backing store for guest RAM" in str(e)
                and "<memoryBacking>" in xml
            ):
                logs.workers.warning(
                    f"[{self.hyp_id}] start {action['id_domain']}: hugepage "
                    f"backing-store OOM -> retrying with 4K pages"
                )
                try:
                    dom = self._execute_libvirt_with_timeout(
                        self.h.conn.createXML,
                        args=(remove_memory_backing(xml),),
                        operation_name="libvirt createXML (4K fallback)",
                        intervals=intervals,
                        timeout=createxml_timeout,
                    )
                    xml_started = self._execute_libvirt_with_timeout(
                        dom.XMLDesc,
                        operation_name="libvirt XMLDesc",
                        intervals=intervals,
                    )
                    self._process_domain_startup(
                        xml_started, action, action_time, intervals
                    )
                    return
                except Exception as e2:
                    self._handle_libvirt_error_in_start_domain(
                        e2, action, action_time, intervals
                    )
                    return
            self._handle_libvirt_error_in_start_domain(
                e, action, action_time, intervals
            )
        except Exception as e:
            self._handle_generic_error_in_start_domain(
                e, action, action_time, intervals
            )

    def _process_domain_startup(self, xml_started, action, action_time, intervals):
        """Process successful domain startup"""
        try:
            # Parse XML and get graphics ports
            xt = time.time()
            vm = DomainXML(xml_started, id_domain=action["id_domain"])
            intervals.append({"DomainXML": round(time.time() - xt, 3)})

            vt = time.time()
            spice, spice_tls, vnc, vnc_websocket = vm.get_graphics_port()
            intervals.append({"get_graphics_port": round(time.time() - vt, 3)})

            # Get viewer password from action payload (passed from API layer)
            viewer_passwd = action.get("viewer_passwd", "")

            # Update domain viewer values (single atomic update with password + ports)
            dom_id = action["id_domain"]
            update_domain_viewer_started_values(
                dom_id,
                hyp_id=self.hyp_id,
                hyp_viewer=self.viewer.get("viewer", {}),
                hyp_tls=self.viewer.get("tls", {}),
                spice=spice,
                spice_tls=spice_tls,
                vnc=vnc,
                vnc_websocket=vnc_websocket,
                viewer_passwd=viewer_passwd,
                status="Started",
                detail="Domain started by worker",
            )

            # Update vGPU info if applicable. A desktop may hold several vGPUs;
            # mark ALL of its reserved bindings started, not just the primary.
            if action.get("nvidia_uid", False) is not False:
                mark_domain_vgpus_started(action["id_domain"])

            # Log success
            logs.status.info(
                f"DOMAIN STARTED INFO WORKER - {dom_id} in {self.hyp_id} "
                f"(spice: {spice} / spicetls:{spice_tls} / vnc: {vnc} / "
                f"vnc_websocket: {vnc_websocket})"
            )
            logs.workers.info(
                f"STARTED domain {action['id_domain']} in hypervisor {self.hostname}"
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Started",
            )

        except Exception as e:
            logs.exception_id.debug("0062")
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Exception when starting domain: {e}",
            )
            logs.workers.error(f"Exception in start_domain action: {e}")

            # Release EVERY vGPU the domain reserved (multi-GPU desktops have
            # more than one), not just the primary.
            if action.get("nvidia_uid", False) is not False:
                update_vgpu_info_if_stopped(action["id_domain"])
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )

    def _handle_libvirt_error_in_start_domain(self, e, action, action_time, intervals):
        """Handle libvirt errors in start_domain including timeouts"""
        error_str = str(e)

        # Handle timeout - hypervisor is overloaded
        if isinstance(e, LibvirtTimeoutError):
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Timeout starting domain: hypervisor overloaded",
            )
            logs.workers.warning(f"Timeout in start_domain action: {e}")
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )
            return

        if "already exists with uuid" in error_str:
            logs.workers.error(
                f"Domain {action['id_domain']} already active! Fixed to Started in database"
            )
            update_domain_status(
                id_domain=action["id_domain"],
                status="Started",
                hyp_id=self.hyp_id,
                detail="Domain already active",
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Started",
            )
        else:
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=f"Hypervisor cannot create domain: {error_str}",
            )
            logs.workers.error(f"Exception in start_domain action: {e}")
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )

            # Clear stale vgpu_info so next retry can reallocate a fresh mdev.
            # "mediated device '<uuid>' not found" means the DB pool advertised an
            # mdev the host has lost; freeing the reservation here lets the next
            # start reallocate, and the hypervisor (which owns the mdev pool)
            # re-reports reality on its next discovery/registration.
            update_vgpu_info_if_stopped(action["id_domain"])

            # Handle lost connection
            if "internal error: client socket is closed" in error_str:
                update_hyp_status(self.hyp_id, "Error", detail=error_str)
                self.stop = True
                self._cleanup_queued_actions()
                update_domains_started_in_hyp_to_unknown(self.hyp_id)

    def _handle_generic_error_in_start_domain(self, e, action, action_time, intervals):
        """Handle generic errors in start_domain"""
        logs.exception_id.debug("0062")
        update_domain_status(
            "Failed",
            action["id_domain"],
            hyp_id=self.hyp_id,
            detail=f"Exception when starting domain: {e}",
        )
        logs.workers.error(f"Exception in start_domain action: {e}")

        if action.get("nvidia_uid", False) is not False:
            update_vgpu_uuid_domain_action(
                action["vgpu_id"],
                action["nvidia_uid"],
                "domain_stopped",
                domain_id=action["id_domain"],
                profile=action["profile"],
            )
        # Clear stale vgpu_info so next retry can reallocate a fresh mdev
        update_vgpu_info_if_stopped(action["id_domain"])
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Failed",
        )

    def _handle_shutdown_domain(self, action, action_time, intervals):
        """Handle shutdown_domain action"""
        logs.workers.debug(f"Action shutdown domain: {action['id_domain']}")
        live_xml_cache.pop(action["id_domain"])

        domain, error = self._lookup_domain(action, intervals, "shutdown")
        if error:
            # Handle case where domain is already gone (stopped by another operation)
            if (
                isinstance(error, libvirtError)
                and error.get_error_code() == VIR_ERR_NO_DOMAIN
            ):
                logs.workers.info(
                    f"Domain {action['id_domain']} not found during shutdown - already stopped"
                )
                update_domain_status("Stopped", action["id_domain"], hyp_id="")
                update_vgpu_info_if_stopped(action["id_domain"])
                return

            self._handle_domain_action_error(
                action, error, action_time, intervals, "shutdown"
            )
            return

        try:
            # Send ACPI shutdown signal with timeout tracking
            self._execute_libvirt_with_timeout(
                domain.shutdownFlags,
                args=(VIR_DOMAIN_SHUTDOWN_ACPI_POWER_BTN,),
                operation_name="domain.shutdownFlags",
                intervals=intervals,
            )

            # Update status and log
            logs.workers.debug(f"SHUTTING-DOWN domain {action['id_domain']}")
            update_domain_status(
                "Shutting-down",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail="shutdown ACPI_POWER_BTN launched in libvirt domain",
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Shutting-down",
            )
        except LibvirtTimeoutError as e:
            self._handle_domain_action_error(
                action, e, action_time, intervals, "shutdown"
            )
        except libvirtError as e:
            # Handle case where domain disappeared between lookup and shutdown
            if e.get_error_code() == VIR_ERR_NO_DOMAIN:
                logs.workers.info(
                    f"Domain {action['id_domain']} disappeared during shutdown - already stopped"
                )
                update_domain_status("Stopped", action["id_domain"], hyp_id="")
                update_vgpu_info_if_stopped(action["id_domain"])
                return
            else:
                self._handle_domain_action_error(
                    action, e, action_time, intervals, "shutdown"
                )
        except Exception as e:
            self._handle_domain_action_error(
                action, e, action_time, intervals, "shutdown"
            )

    def _handle_stop_domain(self, action, action_time, intervals):
        """Handle stop_domain action"""
        domain_id = action["id_domain"]
        token = action.get("stop_token")
        if token is not None and self._stop_retries.get(domain_id) != token:
            logs.workers.debug(f"[{self.hyp_id}] stop of {domain_id} already settled")
            return
        pending = self._inflight_calls.get(domain_id)
        if pending is not None:
            kind, future = pending
            if not future.done():
                self._schedule_stop_retry(action)
                return
            self._inflight_calls.pop(domain_id, None)
            if kind == "destroy" and future.exception() is None:
                self._finalize_domain_stop(action, action_time, intervals)
                return
        logs.workers.debug(f"Action stop domain: {action['id_domain']}")
        live_xml_cache.pop(action["id_domain"])

        domain, error = self._lookup_domain(action, intervals, "stop")
        if error:

            ## Handle libvirtNotfound

            if (
                isinstance(error, libvirtError)
                and error.get_error_code() == VIR_ERR_NO_DOMAIN
            ):
                # Domain already undefined, which is OK
                self._finalize_domain_stop(action, action_time, intervals)
                return

            self._handle_domain_action_error(
                action, error, action_time, intervals, "stop"
            )
            return

        try:
            # Destroy the domain with timeout tracking
            self._execute_libvirt_with_timeout(
                domain.destroy,
                operation_name="domain.destroy",
                intervals=intervals,
            )

            # Finalize the stop operation
            self._finalize_domain_stop(action, action_time, intervals)

        except LibvirtTimeoutError as e:
            self._handle_domain_action_error(action, e, action_time, intervals, "stop")
        except libvirtError as e:
            # Check if domain not found during destroy - this is OK for stop operation
            if e.get_error_code() == VIR_ERR_NO_DOMAIN:
                logs.workers.info(
                    f"Domain {action['id_domain']} not found during destroy - already stopped"
                )
                self._finalize_domain_stop(action, action_time, intervals)
            else:
                self._handle_domain_action_error(
                    action, e, action_time, intervals, "stop"
                )
        except Exception as e:
            self._handle_domain_action_error(action, e, action_time, intervals, "stop")

    def _finalize_domain_stop(self, action, action_time, intervals):
        """Finalize domain stop operation"""
        logs.workers.info(f"DESTROY OK domain {action['id_domain']}")
        retried = "stop_token" in action
        self._stop_resolved(action["id_domain"])

        try:
            # Always clean up GPU allocation regardless of not_change_status
            update_vgpu_info_if_stopped(action["id_domain"])

            # Handle post-stop actions
            if action.get("not_change_status", False) is False:
                update_domain_status(
                    "Stopped",
                    action["id_domain"],
                    hyp_id="",
                    expected_status="Stopping" if retried else None,
                )
                log_action(
                    self.hyp_id,
                    action["id_domain"],
                    action["type"],
                    intervals,
                    time.time() - action_time,
                    "Stopped",
                )
        except Exception as e:
            logs.exception_id.debug("0065")
            if action.get("not_change_status", False) is False:
                update_domain_status(
                    "Failed",
                    action["id_domain"],
                    hyp_id=self.hyp_id,
                    detail=str(e),
                )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )

    def _handle_reset_domain(self, action, action_time, intervals):
        """Handle reset_domain action"""
        logs.workers.debug(f"Action reset domain: {action['id_domain']}")

        domain, error = self._lookup_domain(action, intervals, "reset")
        if error:
            self._handle_domain_action_error(
                action, error, action_time, intervals, "reset"
            )
            return

        try:
            # Reset the domain with timeout tracking
            self._execute_libvirt_with_timeout(
                domain.reset,
                operation_name="domain.reset",
                intervals=intervals,
            )

            # Update status and log
            update_domain_status(
                id_domain=action["id_domain"],
                status="Started",
                hyp_id=self.hyp_id,
                detail="Desktop resetted",
            )
            logs.workers.info(f"RESET OK domain {action['id_domain']}")
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Started",
            )
        except LibvirtTimeoutError as e:
            self._handle_domain_action_error(action, e, action_time, intervals, "reset")
        except Exception as e:
            self._handle_domain_action_error(action, e, action_time, intervals, "reset")

    def _handle_domain_action_error(
        self, action, error, action_time, intervals, operation
    ):
        """Handle errors in domain actions"""
        log_id = {"shutdown": "0063", "stop": "0065", "reset": "0068"}.get(
            operation, "0000"
        )
        logs.exception_id.debug(log_id)

        if isinstance(error, LibvirtTimeoutError):
            if operation == "stop":
                self._schedule_stop_retry(action, error)
            elif operation == "reset" and not action.get("not_change_status"):
                update_domain_status(
                    "Started",
                    action["id_domain"],
                    hyp_id=self.hyp_id,
                    detail=f"Reset has not answered on {self.hyp_id}",
                    expected_status="Resetting",
                )
            logs.workers.warning(
                f"[{self.hyp_id}] {operation} of {action['id_domain']} has not "
                f"answered: {error}"
            )
            log_action(
                self.hyp_id,
                action["id_domain"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Timeout",
            )
            return

        if action.get("not_change_status", False) is False:
            update_domain_status(
                "Failed",
                action["id_domain"],
                hyp_id=self.hyp_id,
                detail=str(error),
            )

        logs.workers.error(
            f"Exception in {operation} domain {action['id_domain']}: {error}"
        )
        log_action(
            self.hyp_id,
            action["id_domain"],
            action["type"],
            intervals,
            time.time() - action_time,
            "Failed",
        )

    def _handle_update_status(self, action, action_time, intervals):
        """Handle update_status_db_from_running_domains action"""
        t = time.time()
        try:
            update_status_db_from_running_domains(self.h)
            intervals.append({"update_status": round(time.time() - t, 3)})

            log_action(
                self.hyp_id,
                None,
                action["type"],
                intervals,
                time.time() - action_time,
                "Finished",
            )
        except Exception as e:
            logs.workers.error(f"Error updating status: {e}")
            log_action(
                self.hyp_id,
                None,
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )

    def _handle_hyp_info(self, action, action_time, intervals):
        """Handle hyp_info action"""
        try:
            t = time.time()
            # KVM module type is hypervisor-self-reported at registration; just
            # refresh from the DB row (no SSH).
            hyper_record = get_hypervisor(self.hyp_id)
            self.h.info["kvm_module"] = (
                hyper_record.get("kvm_module") if hyper_record else False
            )
            intervals.append({"get_kvm_mod": round(time.time() - t, 3)})

            t = time.time()
            self.h.get_hyp_info()
            intervals.append({"get_hyp_info": round(time.time() - t, 3)})

            logs.workers.debug(
                f"Hypervisor motherboard: {self.h.info.get('motherboard_manufacturer', 'unknown')}"
            )
            update_db_hyp_info(self.hyp_id, self.h.info)

            log_action(
                self.hyp_id,
                None,
                action["type"],
                intervals,
                time.time() - action_time,
                "Finished",
            )
        except Exception as e:
            logs.workers.error(f"Error getting hypervisor info: {e}")
            log_action(
                self.hyp_id,
                None,
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )

    def _handle_notify(self, action, action_time, intervals):
        """Handle notify action"""
        try:
            domain = self._execute_libvirt_with_timeout(
                self.h.conn.lookupByName,
                args=(action["desktop_id"],),
                operation_name="conn.lookupByName for notify",
                intervals=intervals,
            )

            notify_thread_pool.submit(
                notify_desktop_in_thread, domain, action["message"]
            )

            log_action(
                self.hyp_id,
                action["desktop_id"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Finished",
            )
        except libvirtError as error:
            logs.workers.error(
                f"Libvirt error getting desktop {action['desktop_id']} to notify: {error}"
            )
            log_action(
                self.hyp_id,
                action["desktop_id"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )
        except Exception as error:
            logs.workers.error(f"Error in notify action: {error}")

    def _handle_personal_unit(self, action, action_time, intervals):
        """Handle personal_unit action"""
        if not NOTIFY_PERSONAL_UNIT:
            return

        try:
            domain = self._execute_libvirt_with_timeout(
                self.h.conn.lookupByName,
                args=(action["desktop_id"],),
                operation_name="conn.lookupByName for personal_unit",
                intervals=intervals,
            )

            personal_unit_thread_pool.submit(personal_unit_in_thread, domain)

            log_action(
                self.hyp_id,
                action["desktop_id"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Finished",
            )
        except libvirtError as error:
            logs.workers.error(
                f"Libvirt error getting desktop {action['desktop_id']} for personal unit: {error}"
            )
            log_action(
                self.hyp_id,
                action["desktop_id"],
                action["type"],
                intervals,
                time.time() - action_time,
                "Failed",
            )
        except Exception as error:
            logs.workers.error(f"Error in personal_unit action: {error}")

    def _cleanup_queued_actions(self):
        """Clean up queued actions for this hypervisor when connection is lost"""
        for action in list(self.queue_actions.queue):
            try:
                if (
                    isinstance(action, tuple)
                    and len(action) >= 3
                    and isinstance(action[2], dict)
                ):
                    queue_item = action[2]
                    if queue_item.get("hyp_id") == self.hyp_id:
                        if queue_item.get("type") == "start_domain":
                            update_domain_status(
                                "Stopped",
                                queue_item["id_domain"],
                                hyp_id=self.hyp_id,
                                detail="Domain stopped due to hypervisor error",
                            )
                        else:
                            update_domain_status(
                                "Failed",
                                queue_item["id_domain"],
                                hyp_id=self.hyp_id,
                                detail="Domain failed due to hypervisor error",
                            )
                        self.queue_actions.queue.remove(action)
            except Exception as e:
                logs.workers.warning(f"Error cleaning up queue item: {e}")

    def get_positioned_items(self):
        """Get positioned items from the queue for display"""
        try:
            items = list(self.queue_actions.queue)

            # Filter items with required fields
            valid_items = [
                item
                for item in items
                if len(item) >= 3
                and isinstance(item[2], dict)
                and "id_domain" in item[2]
                and "type" in item[2]
            ]

            # Sort by priority and order
            sorted_items = sorted(valid_items, key=lambda item: (item[0], item[1]))

            # Create the result list
            positioned_items = [
                {
                    "priority": item[0],
                    "event": item[2]["type"],
                    "desktop_id": item[2]["id_domain"],
                    "position": idx + 1,
                }
                for idx, item in enumerate(sorted_items)
                if item[2]["type"] in ITEMS_STATUS_MAP
            ]

            return positioned_items
        except Exception as e:
            logs.workers.error(f"Error getting positioned items: {e}")
            return []

    def update_desktops_queue(self):
        """Update the desktops queue via the API"""
        current_time = time.time()
        # Only update every 10 seconds
        if current_time - self.last_api_call_time <= 10:
            return

        self.last_api_call_time = current_time
        positioned_items = self.get_positioned_items()

        # Only send if there are items
        if positioned_items:
            # ---------------------------------------------------------------
            # Deliberate escape hatch.
            #
            # This call uses get_httpx_client().request() directly (not the
            # generated admin_notify_desktop_queue method) because it is a
            # fire-and-forget send with timeout=0.0000000001: we post the
            # queue update and intentionally do not wait for a response. The
            # generated client raises on timeout and ignores the response
            # semantics we want.
            #
            # Do not migrate this to the typed client without first building
            # a fire-and-forget helper around the generated method.
            # ---------------------------------------------------------------
            try:
                with build_client("isard-engine") as client:
                    client.get_httpx_client().request(
                        "PUT",
                        f"/api/v4/admin/item/notify/desktops/queue/{self.hyp_id}",
                        json=positioned_items,
                        timeout=0.0000000001,  # Very small timeout as in original code
                    )
            except (httpx.TimeoutException, httpx.ReadTimeout):
                # Expected due to very small timeout
                pass
            except Exception as e:
                logs.workers.error(f"Error updating desktops queue: {e}")
