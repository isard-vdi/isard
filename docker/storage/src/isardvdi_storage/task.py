#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2023 Simó Albert i Beltran
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import errno
import functools
import glob
import json
import logging
import os
import re
import shlex
import signal
import tempfile
import threading
import traceback
from contextlib import contextmanager
from json import loads
from os import makedirs, remove, rename
from os import stat as os_stat
from os import walk
from os.path import basename, dirname, getmtime, isdir, isfile, join
from pathlib import Path
from re import search
from subprocess import (
    DEVNULL,
    PIPE,
    CalledProcessError,
    Popen,
    TimeoutExpired,
    check_output,
    run,
)
from time import sleep, time
from urllib.parse import urljoin, urlparse

from isardvdi_common.helpers import qcow2_geometry
from isardvdi_common.helpers.task_cancel import TaskCancelWatcher
from isardvdi_common.helpers.task_streams import (
    PROGRESS_STREAM,
    PROGRESS_STREAM_MAXLEN,
    maxlen_for_stream,
    stream_for_kind,
)
from isardvdi_common.helpers.task_timeouts import job_timeout_for
from isardvdi_common.helpers.url_validation import resolve_public_address
from isardvdi_common.lib.storage import qemu_locks, zeros
from isardvdi_common.lib.storage.actions import (
    BASE_CHANGE_STALE,
    BASE_CHANGE_UNVERIFIED,
)
from isardvdi_common.models.task import Task
from isardvdi_storage import disk_copy
from rq import get_current_job
from rq.job import JobStatus

log = logging.getLogger(__name__)

QEMU_IMG_TIMEOUT = 30  # seconds; read-only `qemu-img info` probes, guards an NFS hang

QEMU_IMG_WRITE_MARGIN = 30  # seconds a writing call expires before its RQ budget


# glibc and musl strerror() texts, which differ for EIO, ETIMEDOUT and EMFILE
_TRANSIENT_IO_MARKERS = (
    b"Input/output error",
    b"I/O error",
    b"Stale file handle",
    b"Resource temporarily unavailable",
    b"Connection timed out",
    b"Operation timed out",
    b"EIO",
    b"ESTALE",
    b"EAGAIN",
    b"Too many open files",
    b"No file descriptors available",
)

_FILE_NOT_FOUND = b"No such file or directory"

OPEN_ERROR_MAX_CHARS = 500


class BackingChainUnknown(Exception):
    """The chain could not be read, which says nothing about whether it is whole."""


class BackingInUseError(Exception):
    """Refused: another qcow2 on disk reads through the file."""


# change-handler matches this class name in the failed job's exc_info.
class PurgeContextGoneError(Exception):
    """Refused: the purge pass's stored lists are gone, so nothing can be checked."""


def _unreadable_chain(storage_id, storage_path, reason):
    """Raise for RQ to retry; a chain step out of retries returns a reading without status."""
    job = get_current_job()
    retries_left = getattr(job, "retries_left", None) or 0
    in_chain = bool((getattr(job, "meta", None) or {}).get("dependency_ids"))
    if retries_left:
        outcome = f"{retries_left} retries left"
    elif in_chain:
        outcome = "no retries left, chain continues with the storage status unchanged"
    else:
        outcome = "no retries left, storage status left unchanged"
    log.warning(
        "qemu_img_info_backing_chain: %s unreadable (%s); %s",
        storage_path,
        reason,
        outcome,
    )
    if retries_left or not in_chain:
        raise BackingChainUnknown(f"{storage_path}: {reason}")
    # the steps after it have to run: the file operation before it already happened
    return {"id": storage_id}


def _file_is_gone(path):
    """Only ENOENT from lstat proves it; any other lstat error does not."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _unopenable(storage_id, storage_path, stderr):
    """A reading without status for a file that is there but does not open."""
    error = stderr.decode(errors="replace").strip()[:OPEN_ERROR_MAX_CHARS]
    log.warning(
        "qemu_img_info_backing_chain: %s is present but could not be opened (%s); "
        "storage status left unchanged",
        storage_path,
        error,
    )
    return {"id": storage_id, "open_error": error}


def _qemu_img_write_timeout(action):
    """Subprocess ceiling for a ``qemu-img`` call that writes: the action's budget."""
    return max(QEMU_IMG_TIMEOUT, job_timeout_for(action) - QEMU_IMG_WRITE_MARGIN)


# Stream names + routing (RESULT_STREAM / PROGRESS_STREAM / stream_for_kind /
# maxlen_for_stream) live in isardvdi_common.helpers.task_streams — the single
# source of truth shared with the change-handler consumer.

# Admission backpressure is applied at ENQUEUE time in
# isardvdi_common.models.task (see Task._await_result_stream_admission), NOT here
# in the worker body: throttling inflow keeps this worker free to DRAIN the
# backlog instead of holding a slot asleep while the consumer catches up.


def _publish_task_event(connection, *, kind, task_id, task_name, queue, **extra):
    """Best-effort XADD to ``stream:task-results``.

    The change-handler stream consumer is the canonical executor of the
    chain-handler work that used to live on isard-core_worker, and this
    XADD is the only signal it has. Failures are logged but never
    propagated so a transient Redis blip can't fail the underlying RQ
    task body.
    """
    try:
        fields = {
            "kind": kind,
            "task_id": task_id,
            "task_name": task_name,
            "queue": queue,
        }
        for k, v in extra.items():
            if v is None:
                continue
            fields[k] = str(v)
        stream = stream_for_kind(kind)
        connection.xadd(
            stream,
            fields,
            maxlen=maxlen_for_stream(stream),
            approximate=True,
        )
    except Exception:
        log.exception("Failed to XADD task-result event for %s", task_id)


def _safe_unlink(path):
    """Best-effort removal of a (possibly partial) file. Never raises — used
    to clean a half-written destination on the failure/cancel path of a task
    that is itself already raising, so a cleanup error must not mask the
    original one.
    """
    try:
        if isfile(path):
            remove(path)
    except OSError:
        log.exception("could not remove file %s", path)


def _free_space(path):
    """Bytes available to a non-root user on the filesystem holding ``path``.
    Returns ``None`` if it can't be determined."""
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def _physical_free_space(path):
    """Physical free bytes behind ``path``, or ``None`` when statvfs is right.

    Answers only for a thin-provisioned destination, the one case where the
    filesystem figure is not the constraint: it reports the pool's logical size
    and was 5x to 17x optimistic in the field. Everywhere else ``None`` means
    "the caller's statvfs is already the truth".

    Two sources, freshest first: measured here when this node owns the backing
    store and holds the device-mapper ioctl, else the figure a node that does
    published into redis -- the only source a worker mounting the pool over the
    network can have. Redis, never a database: this container must not reach
    RethinkDB. Staleness needs no handling because the published key expires on
    its own; an absent key is simply no measurement.

    Never raises: a probe that fails must not take the copy with it. A thin
    destination that yields nothing says so and lets the caller fall back,
    because refusing every move onto a thin pool the moment this ships would be
    a regression nobody asked for -- but doing that silently would hide that
    the guard is not guarding.
    """
    try:
        from isardvdi_common.lib.storage.physical_usage import (
            pool_physical_usage,
            read_usage_for_path,
        )

        usage = pool_physical_usage(path)
        if not usage.get("thin"):
            return None
        if usage.get("physical_free_bytes") is not None:
            return usage["physical_free_bytes"]

        published = read_usage_for_path(_redis_connection(), path)
        if published and published.get("physical_free_bytes") is not None:
            return published["physical_free_bytes"]
        log.warning(
            "%s is %s on %s and nobody publishes its fill, so the free-space "
            "floor falls back to the LOGICAL figure and protects nothing: set "
            "STORAGE_POOL_VDO_STATS=true on the node whose mount is local",
            path,
            usage.get("backend"),
            usage.get("vpool"),
        )
    except Exception:
        log.exception("could not read the physical free space at %s", path)
    return None


def _redis_connection():
    """The worker's own redis connection, or the process's shared one outside a job."""
    job = get_current_job()
    if job is not None and getattr(job, "connection", None) is not None:
        return job.connection
    from isardvdi_common.connections.redis_client import shared_client
    from isardvdi_common.connections.redis_urls import rq_url

    return shared_client(rq_url())


GUARD_INDEX_TTL_S = 30
GUARD_INDEX_KEY = "storage:guard_backing_index"
GUARD_GENERATION_KEY = "storage:guard_backing_generation"


def _redis_or_none():
    try:
        return _redis_connection()
    except Exception:
        return None


def _changes_backing(func):
    """Drop the cached guard index once the task has run, whatever its outcome."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        finally:
            redis = _redis_or_none()
            try:
                if redis is not None:
                    redis.incr(GUARD_GENERATION_KEY)
            except Exception as e:
                log.warning("cannot drop the cached guard index: %s", e)

    return wrapper


# Headroom every whole-copy action leaves on the destination filesystem, unless
# the caller names its own. A floor that only applies when an operator has
# configured one protects nobody by default, and the damage is not proportional
# to the operation: a storage node with a full filesystem fails EVERY write on
# it, not just the copy that filled it, and leaves rows mid-flight for someone
# to reconcile. Pass ``min_free_bytes=0`` to switch it off deliberately.
# Fallback only: the floor is installation policy, resolved by the enqueuer and carried in the payload.
DEFAULT_MIN_FREE_BYTES = 1 << 30


# measure walks the whole L2 map and backing chain, so it must not share QEMU_IMG_TIMEOUT.
QEMU_MEASURE_TIMEOUT = int(os.environ.get("QCOW2_MEASURE_TIMEOUT") or 900)


def _qemu_measure_required(source_path, options, source_format=None):
    """Bytes a qcow2 destination written from ``source_path`` with ``-o
    options`` will physically need, per ``qemu-img measure``, or ``None`` if it
    cannot be read (logged with rc/stderr/timeout so a refused op is
    diagnosable).

    Only called where preallocation actually consumes space (``falloc``/
    ``full``, and ``metadata`` which counts its metadata tables); ``off`` uses
    the cheap ``os_stat`` proxy instead and never reaches here. ``source_format``
    pins ``-f`` (``disconnect`` knows its source is qcow2); left ``None`` the
    source format is probed, which ``convert`` needs for a vmdk source.
    """
    fmt = ["-f", source_format] if source_format else []
    try:
        completed = run(
            [
                "qemu-img",
                "measure",
                "-U",
                *fmt,
                "-O",
                "qcow2",
                "-o",
                options,
                "--output",
                "json",
                source_path,
            ],
            capture_output=True,
            timeout=QEMU_MEASURE_TIMEOUT,
        )
    except TimeoutExpired:
        log.error(
            "qemu-img measure timed out after %ss for %s (options %s)",
            QEMU_MEASURE_TIMEOUT,
            source_path,
            options,
        )
        return None
    except OSError as exc:
        log.error("qemu-img measure could not run for %s: %s", source_path, exc)
        return None
    if completed.returncode != 0:
        log.error(
            "qemu-img measure failed (rc=%s) for %s: %s",
            completed.returncode,
            source_path,
            completed.stderr.decode(errors="replace")[-STDERR_TAIL_BYTES:],
        )
        return None
    try:
        return int(loads(completed.stdout)["required"])
    except (ValueError, KeyError, TypeError) as exc:
        log.error(
            "qemu-img measure returned unparseable output for %s: %s",
            source_path,
            exc,
        )
        return None


def _require_free_space(
    target_dir,
    source_path,
    min_free_bytes,
    action,
    verb,
    measure_options=None,
    source_format=None,
    sparse_copy=False,
):
    """Refuse ``action`` unless ``target_dir`` keeps ``min_free_bytes`` free
    after landing a full copy of ``source_path``.

    Fails CLOSED on both unknowns. Neither probe failing is a neutral event:
    ``statvfs`` failing and a source that cannot be stat'd are symptoms of the
    filesystem this guard exists to protect already being unhappy, so that is
    the worst moment to wave a whole-disk copy through. The previous behaviour
    — proceed when free space was unknown, reserve zero when the size was —
    removed the guard exactly where it mattered.

    ``measure_options`` is the qcow2 ``-o`` option string a qcow2-writing caller
    passes ONLY when its destination preallocates (``preallocation`` other than
    ``off``): the space needed is then qemu's own ``required`` for that exact
    geometry. Left ``None`` -- for a sparse ``preallocation=off`` destination and
    for a raw copy (``move``) -- the cheap apparent size is used and the
    expensive measure is skipped entirely. ``source_format`` pins ``-f`` for the
    measure. Fails closed (logged) if the measure cannot be read.

    ``sparse_copy``: the copy keeps holes, so reserve the allocated blocks only.
    ``min_free_bytes=0`` disables the check; ``None`` means "use the default".

    :raises RuntimeError: when the floor would be breached, or when either
        figure cannot be read.
    """
    if min_free_bytes is None:
        min_free_bytes = DEFAULT_MIN_FREE_BYTES
    if not min_free_bytes:
        return

    # Physical first: on a thin destination the filesystem figure is the pool's
    # LOGICAL size and enforcing the floor against it protects nothing.
    free = _physical_free_space(target_dir)
    basis = "physical"
    if free is None:
        free = _free_space(target_dir)
        basis = "filesystem-level"
    if free is None:
        raise RuntimeError(
            f"{action}: refusing to {verb} {source_path}: cannot read the free "
            f"space at {target_dir} (statvfs failed), so the {min_free_bytes} "
            "byte floor cannot be honoured"
        )
    if measure_options is not None:
        needed = _qemu_measure_required(source_path, measure_options, source_format)
        if needed is None:
            raise RuntimeError(
                f"{action}: refusing to {verb} {source_path}: cannot measure the "
                "space the preallocated destination needs (qemu-img measure "
                "failed; see the log for rc/stderr/timeout)"
            )
    else:
        try:
            source_stat = os_stat(source_path)
            # apparent size: an upper bound for any copy of the file
            needed = source_stat.st_size
            blocks = getattr(source_stat, "st_blocks", None)
            if sparse_copy and blocks is not None:
                needed = min(needed, blocks * 512)
        except OSError as exc:
            raise RuntimeError(
                f"{action}: refusing to {verb} {source_path}: cannot size the "
                "source, so the space the copy needs is unknown"
            ) from exc
    if free - needed < min_free_bytes:
        raise RuntimeError(
            f"{action}: refusing to {verb} {source_path}: destination "
            f"{target_dir} would be left with {free - needed} bytes free, below "
            f"the {min_free_bytes} byte floor ({basis} figure)"
        )


STDERR_TAIL_BYTES = 64 * 1024  # what we keep of a failed child's stderr


def _read_tail(path, limit=STDERR_TAIL_BYTES):
    """Last ``limit`` bytes of ``path`` decoded as text, ``""`` if unreadable."""
    try:
        with open(path, "rb") as capture:
            capture.seek(0, os.SEEK_END)
            capture.seek(max(0, capture.tell() - limit))
            return capture.read().decode(errors="replace")
    except OSError:
        log.exception("could not read %s", path)
        return ""


def _run_cancellable(command):
    """Run ``command`` in its own process group, terminating it if the task is
    cancelled, and raising on failure.

    Like :func:`run_with_progress` but for long operations with no
    machine-parsable progress (a disk byte-copy, ``virt-sparsify``,
    ``virt-win-reg``): it polls the :class:`TaskCancelWatcher` on a timer
    instead of reading stdout. The tail of ``stderr`` is surfaced on failure.

    The child gets no pipe: ``stdout`` is discarded and ``stderr`` goes to a
    temporary file. A pipe would only be read after ``wait()`` returns, so a
    child writing past the ~64 KiB pipe buffer would block in ``write()`` and
    never exit, wedging this task forever. Draining the pipe with
    ``communicate()`` instead would trade that for an equally bad deal: no
    cancel could be honoured until the child finished.

    :raises subprocess.CalledProcessError: rc 130 when cancelled mid-run
        (so the job's result is ``job_status="failed"`` and the chain takes its
        cleanup branch), or the real non-zero rc on a genuine failure.
    """
    job = get_current_job()
    if job is None:
        # No RQ context (unit test / manual call): run synchronously. Raises
        # CalledProcessError on a non-zero rc, matching the wired path.
        run(command, check=True, stdout=DEVNULL, stderr=PIPE)
        return 0
    capture_fd, capture_path = tempfile.mkstemp(prefix="isard-storage-stderr-")
    aborted = False
    try:
        with os.fdopen(capture_fd, "wb") as capture:
            process = Popen(
                command, stdout=DEVNULL, stderr=capture, preexec_fn=os.setsid
            )
            with TaskCancelWatcher(job.id) as watcher:
                while process.poll() is None:
                    if watcher.wait(timeout=2):
                        aborted = True
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        break
            try:
                process.wait(timeout=10)
            except TimeoutExpired:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
        if aborted:
            raise CalledProcessError(returncode=130, cmd=command)
        if process.returncode != 0:
            raise CalledProcessError(
                returncode=process.returncode,
                cmd=command,
                output=_read_tail(capture_path),
            )
    finally:
        _safe_unlink(capture_path)
    return 0


def _same_file(file1, file2):
    """
    Check if two files are the same.
    Use filename, mtime and size to check if two files are the same.

    :param file1: Path to first file
    :type file1: str
    :param file2: Path to second file
    :type file2: str
    :return: True if files are the same, False otherwise
    :rtype: bool
    """

    if not isfile(file1) or not isfile(file2):
        return False

    if basename(file1) != basename(file2):
        return False

    try:
        stat1 = os_stat(file1)
        stat2 = os_stat(file2)
    except OSError:
        return False

    return stat1.st_mtime == stat2.st_mtime and stat1.st_size == stat2.st_size


def extract_progress_from_qemu_img_convert_output(process):
    """
    Extract progress from qemu-img convert standard output

    :param process: Process executed
    :type process: Popen object
    :return: Progress percentage as decimal
    :rtype: float
    """
    return (
        float(process.stdout.read1().decode().split("(", 1)[1].split("/", 1)[0]) / 100
    )


def extract_progress_from_rsync_output(process):
    """
    Extract progress from rsync standard output.

    :param process: Process executed
    :type process: Popen object
    :return: Progress percentage as decimal
    :rtype: float
    """
    output = process.stdout.read1().decode()

    # Split by lines to handle multi-line output
    lines = output.splitlines()

    # Find the line with the progress information
    progress = 0.0
    for line in lines:
        if "%" in line:  # Look for lines that contain a percentage
            try:
                # Split by space and look for the percentage part
                percentage_str = line.split()[
                    1
                ]  # This assumes the percentage is always the second item
                if percentage_str.endswith("%"):
                    percentage_str = percentage_str[:-1]  # Remove the '%'
                progress = float(percentage_str) / 100  # Convert to float and scale
                break  # Exit the loop once we find the percentage
            except (ValueError, IndexError) as e:
                print("Error parsing progress:", e)
                progress = 0.0  # Default value if parsing fails
        else:
            progress = 0.0  # Default if no progress line is found
    try:
        return progress
    except UnboundLocalError:
        raise ValueError("Source rsync file not found")


def run_with_progress(command, extract_progress, on_progress=None, initial_check=None):
    """
    Run command reporting progress to RQ job metadata.

    :param command: Array of command arguments to be executed
    :type command: List of str
    :param extract_progress: Function to extract progress from stdout of command executed
    :type extrct_progress: Callable function with progress as firt parameter
    :param on_progress: Optional callback invoked with the rounded progress
        fraction (0.0–1.0) on each tick AND once with ``1.0`` on success.
        Used by ``move()`` to state the rsync percentage for the domain row
        so the user-facing templates list can render a progress bar the same
        way media downloads do.
    :type on_progress: Callable[[float], None] | None
    :param initial_check: Optional one-shot callable invoked by
        :class:`TaskCancelWatcher` on entry to close the
        publish-before-subscribe race (see ``_job_canceled``). May be
        ``None`` when the cancel signal can only arrive *after* the
        subprocess is already running (the usual case for the
        ``abort-operations`` storage path).
    :type initial_check: Callable[[], bool] | None
    :return: Exit code of command executed
    :rtype: int
    :raises subprocess.CalledProcessError: returncode 130 if the run is
        cancelled mid-flight via :func:`request_task_cancel`. Raising (not
        returning the rc) is what makes RQ mark the job non-FINISHED so the
        chain's terminal ``update_status`` sees ``depending_status`` as
        canceled/failed and can flip the affected rows.
    """
    job = get_current_job()
    aborted = False
    # ``preexec_fn=os.setsid`` puts the child in its own process group so
    # SIGTERM via ``killpg`` reaches qemu-img/rsync (and any helpers they
    # fork) rather than just the immediate child.
    process = Popen(command, stdout=PIPE, preexec_fn=os.setsid)
    try:
        with TaskCancelWatcher(job.id, initial_check=initial_check) as watcher:
            while process.poll() is None:
                if watcher.cancelled:
                    aborted = True
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    break
                pct = round(extract_progress(process), 2)
                job.meta["progress"] = pct
                job.save_meta()
                # MR-2 of the core_worker retirement: the legacy per-tick
                # ``Queue("core").enqueue("task.feedback", …)`` is removed
                # — change-handler's stream consumer now emits the per-tick
                # SocketIO ``task`` event from this ``kind=progress`` XADD.
                _publish_task_event(
                    job.connection,
                    kind="progress",
                    task_id=job.id,
                    task_name=job.func_name.rsplit(".", 1)[-1],
                    queue=job.origin,
                    progress=pct,
                )
                if on_progress is not None:
                    try:
                        on_progress(pct)
                    except Exception:
                        log.exception("run_with_progress: on_progress callback failed")
                sleep(5)
                process.stdout.read1()
        try:
            process.wait(timeout=10)
        except TimeoutExpired:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
    finally:
        if process.stdout:
            process.stdout.close()

    if aborted:
        raise CalledProcessError(returncode=130, cmd=command)
    if process.returncode == 0:
        job.meta["progress"] = 1
        job.save_meta()
        if on_progress is not None:
            try:
                on_progress(1.0)
            except Exception:
                log.exception("run_with_progress: final on_progress callback failed")
    return process.returncode


@contextmanager
def task_heartbeat(task_name, interval_s=30, timeout_s=None, **extra):
    """Emit a periodic structured log entry while a long task runs and
    publish a matching ``kind=progress`` event to ``stream:task-results``.

    Wraps the call site of long-running synchronous tasks (``sparsify``,
    ``virt_win_reg``, ``find`` full-walk) that don't go through
    ``run_with_progress``. For those tasks the operator gets nothing
    between start and end of the operation — making them indistinguishable
    from a stuck worker. This helper spawns a daemon thread that:

      - emits one log line every ``interval_s`` seconds with ``task``,
        ``job_id``, and ``elapsed_s`` fields, so Loki / log grep can show a
        clear "still alive" signal; and
      - publishes a ``kind=progress`` event to ``stream:task-results`` so
        the change-handler stream consumer fans out a ``task`` SocketIO
        event the webapp already renders as a progress bar. The
        ``progress`` value is the elapsed-time / timeout ratio, capped at
        ``0.95`` so the bar never reads 100% before the wrapped function
        actually returns (RQ's post-perform code then marks the Job
        ``FINISHED`` and ``Task.progress`` naturally returns 1.0).

    Both signals are best-effort: failures inside the heartbeat thread
    are swallowed so the wrapped operation can't be poisoned by a
    transient Redis blip or a logging hiccup.

    ``timeout_s`` defaults to the RQ job's configured timeout when not
    supplied; pass it explicitly when a callsite knows a tighter bound
    (e.g. an operation with an external SLA shorter than the queue
    default).

    Usage::

        with task_heartbeat("sparsify", storage_path=path, timeout_s=job.timeout):
            subprocess.run([...])
    """
    job = get_current_job()
    job_id = job.id if job else None
    if timeout_s is None and job is not None:
        # Fall back to the RQ job's own timeout. ``rq.Queue.DEFAULT_TIMEOUT``
        # is 180s in upstream RQ but per-callsite overrides are common
        # (sparsify uses 12h). The publish loop just clamps to ≤ 0.95 so
        # an under-estimated timeout caps the bar instead of skewing it.
        timeout_s = job.timeout
    start_t = time()
    stop = threading.Event()

    def _beat():
        while not stop.wait(interval_s):
            try:
                elapsed = time() - start_t
                log.info(
                    "task heartbeat: %s alive (elapsed %.1fs)",
                    task_name,
                    elapsed,
                    extra={
                        "task": task_name,
                        "job_id": job_id,
                        "elapsed_s": round(elapsed, 1),
                        **extra,
                    },
                )
                # Surface the same "still alive" signal to the UI via the
                # ``stream:task-results`` Redis stream consumed by
                # change-handler. Cap ``progress`` at 0.95 so the
                # progress bar can't read 100% before the wrapped task
                # actually returns — real completion bumps it to 1.0
                # through the ``kind=result`` path. If ``run_with_progress``
                # ever wraps one of these callsites and writes a real
                # progress meta value, defer to it.
                #
                # The XADD is open-coded (rather than calling the shared
                # ``_publish_task_event`` helper) so this branch is self-contained — it lands
                # independently of the task-results-stream-consumer MR
                # chain. If both code paths converge later, the two XADD
                # shapes are identical (``stream:task-results``,
                # maxlen=10_000, approximate=True, the same field set).
                if job is not None and timeout_s:
                    real_progress = (job.meta or {}).get("progress", 0) or 0
                    pseudo_progress = min(0.95, elapsed / float(timeout_s))
                    if pseudo_progress > real_progress:
                        try:
                            fields = {
                                "kind": "progress",
                                "task_id": str(job_id or ""),
                                "task_name": str(task_name),
                                "queue": str(job.origin or ""),
                                "progress": str(pseudo_progress),
                            }
                            job.connection.xadd(
                                PROGRESS_STREAM,
                                fields,
                                maxlen=PROGRESS_STREAM_MAXLEN,
                                approximate=True,
                            )
                        except Exception:
                            # publish is best-effort: transient Redis
                            # errors, stream-not-yet-created on first
                            # boot, etc. — never let it surface to the
                            # worker. Heartbeat log line above still
                            # provides the operator signal.
                            pass
            except Exception:
                # heartbeat is best-effort; never let it leak from the worker
                pass

    thread = threading.Thread(target=_beat, daemon=True, name=f"heartbeat-{task_name}")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1.0)


@_changes_backing
def create(
    storage_path,
    storage_type,
    *,
    cluster_size,
    extended_l2,
    lazy_refcounts,
    preallocation,
    size=None,
    parent_path=None,
    parent_type=None,
):
    """
    Create disk.

    :param storage_path: Path of new disk
    :type storage_path: str
    :param storage_type: Format of new disk
    :type storage_type: str
    :param cluster_size: qcow2 cluster size, resolved by the enqueuer
    :type cluster_size: str
    :param extended_l2: qcow2 extended_l2 (``on``/``off``), resolved by the enqueuer
    :type extended_l2: str
    :param lazy_refcounts: qcow2 lazy_refcounts (``on``/``off``), resolved by the enqueuer
    :type lazy_refcounts: str
    :param preallocation: qcow2 preallocation, resolved by the enqueuer
    :type preallocation: str
    :param size: Size of new disk as qemu-img string format
    :type size: str
    :param parent_path: Path of backing file
    :type parent_path: str
    :param parent_type: Format of backing file
    :type parent_type: str
    :return: Exit code of qemu-img command
    :rtype: int
    """
    # Cancel intentionally not wired: typically a thin clone (seconds).
    # If a future caller needs cancel for fully-allocated creation,
    # refactor from ``run()`` to Popen + ``run_with_progress``.
    if not isdir(dirname(storage_path)):
        makedirs(dirname(storage_path), exist_ok=True)
    # Idempotency: if the destination disk already exists, treat the
    # task as already done and return success. ``qemu-img create``
    # would otherwise fail with ``File exists`` on the second run, and
    # engine-restart recovery / manual re-trigger flows rely on being
    # able to re-enqueue the create chain safely. The downstream
    # ``qemu_img_info_backing_chain`` step still validates the file is
    # a valid qcow2 with the expected backing chain; corrupted /
    # mismatched files surface there as a clean Failed.
    if isfile(storage_path):
        log.info(
            "task.create: %s already exists, skipping qemu-img create (idempotent)",
            storage_path,
        )
        return 0
    backing_file = []
    if parent_path and parent_type:
        backing_file = ["-b", parent_path, "-F", parent_type]
    if size:
        size = [size]
    else:
        size = []

    options = ""
    if storage_type == "qcow2":
        options = qcow2_geometry.create_options(
            {
                "cluster_size": cluster_size,
                "extended_l2": extended_l2,
                "lazy_refcounts": lazy_refcounts,
                "preallocation": preallocation,
            },
            has_backing_file=bool(parent_path),
        )

    command = ["qemu-img", "create", "-f", storage_type]
    if options:
        command += ["-o", options]
    command += [*backing_file, storage_path, *size]
    return run(
        command,
        check=True,
        timeout=_qemu_img_write_timeout("create"),
    ).returncode


def qemu_img_info(storage_id, storage_path, storage_type="qcow2"):
    """
    Get storage data with `qemu-img info` data updated.

    :param storage_id: Storage ID
    :type storage_id: str
    :param storage_path: Storage path
    :type storage_path: str
    :param storage_type: Format of the file on disk. Defaults to qcow2, which
        is what every disk IsardVDI creates itself is; ``convert`` is the one
        action that produces something else.
    :type storage_type: str
    :return: Storage data to update
    :rtype: dict
    """
    qemu_img_info_data = loads(
        check_output(
            [
                "qemu-img",
                "info",
                "-U",
                "-f",
                storage_type,
                "--output",
                "json",
                storage_path,
            ],
            timeout=QEMU_IMG_TIMEOUT,
        )
    )
    qemu_img_info_data.setdefault("backing-filename")
    qemu_img_info_data.setdefault("backing-filename-format")
    qemu_img_info_data.setdefault("full-backing-filename")
    return {"id": storage_id, "status": "ready", "qemu-img-info": qemu_img_info_data}


def reconcile_pool(
    path,
    threshold=None,
    max_files=None,
    time_budget=None,
    apply=False,
    metrics_file=None,
    _fetch_storages=None,
    _fetch_medias=None,
    _refresh=None,
    _report=None,
):
    """Reconcile one pool directory against the storage/media rows read via apiv4."""
    from time import monotonic as _monotonic

    from isardvdi_common.lib.storage import reconcile

    if _fetch_storages is None or _fetch_medias is None or (apply and _refresh is None):
        import sys as _sys

        if "/utils" not in _sys.path:
            _sys.path.insert(0, "/utils")
        from storage_lib import api as _api

        _fetch_storages = _fetch_storages or _api.fetch_storages
        _fetch_medias = _fetch_medias or _api.fetch_medias
        _refresh = _refresh or _api.refresh_storage_measurements
        _report = _report or _api.post_reconcile_report

    if threshold is None:
        threshold = reconcile.DEFAULT_DRIFT_BYTES
    pool_prefixes = (path.rstrip("/") + "/",)

    storages = _fetch_storages() or []
    medias = _fetch_medias() or []
    rows = reconcile.rows_from_api(storages, medias)

    deadline = (_monotonic() + time_budget) if time_budget else None
    scanned = reconcile.scan_pool([path], max_files=max_files, deadline=deadline)
    budget_hit = scanned.pop("_budget_hit", False)

    classified = reconcile.classify(rows, scanned, pool_prefixes, threshold)
    metrics = reconcile.drift_metrics(path, classified)
    if metrics_file:
        reconcile.write_metrics_textfile(metrics_file, metrics)

    corrected = []
    correctable = reconcile.correctable_ids(classified)
    if apply and correctable:
        for i in range(0, len(correctable), 50):
            batch = correctable[i : i + 50]
            _refresh(batch)
            corrected.extend(batch)

    report_error = None
    if _report:
        try:
            _report(path, metrics, classified.get("size_drift", []))
        except Exception as exc:
            report_error = str(exc)

    return {
        "pool": path,
        "budget_hit": budget_hit,
        "applied": bool(apply),
        "corrected": corrected,
        "metrics": metrics,
        "classified": classified,
        "report_error": report_error,
    }


def qemu_img_info_backing_chain(
    storage_id, storage_path, storage_type="qcow2", qcow2_geometry=None
):
    """
    Get storage data with `qemu-img info` data updated.

    ``-f`` is passed explicitly rather than letting qemu-img probe, so a
    hostile guest cannot make its own disk read as another format. That means
    the caller has to say which format it is: every disk IsardVDI creates is
    qcow2, hence the default, but ``convert`` exists precisely to write
    something else, and measuring a vmdk as qcow2 fails with
    ``Could not open '<the file itself>'``.

    :param storage_id: Storage ID
    :type storage_id: str
    :param storage_path: Storage path
    :type storage_path: str
    :param storage_type: Format of the file on disk
    :type storage_type: str
    :param qcow2_geometry: The installation geometry policy in effect when this
        file was written, recorded alongside the measurement. ``preallocation``
        is a create-time action ``qemu-img info`` does not report, so the policy
        value is the record kept; note the applied value can differ (a compressed
        convert, or a backing file with extended_l2 off, omits it from the argv).
        Recorded only when the measure succeeds, so a non-qcow2 disk -- which
        fails a qcow2 measure -- never carries a stamp. Optional: this task is
        also enqueued from paths that write nothing (chain checks, find/touch,
        engine re-measure), which pass ``None``.
    :type qcow2_geometry: dict | None
    :return: Storage data to update; ``deleted`` only for ENOENT with nothing
        at the path, ``{"id", "open_error"}`` when the file does not open
    :rtype: dict
    :raises BackingChainUnknown: Timeout, transient I/O error, or any error
        that is not a ``Could not open '<path>'`` proof, unless the job is a
        chain step with no retry left, which gets ``{"id": storage_id}``
    """

    try:
        completed_process = run(
            [
                "qemu-img",
                "info",
                "-U",
                "--backing-chain",
                "-f",
                storage_type,
                "--output",
                "json",
                storage_path,
            ],
            capture_output=True,
            timeout=QEMU_IMG_TIMEOUT,
        )
    except TimeoutExpired:
        return _unreadable_chain(storage_id, storage_path, "timeout")
    storage_data = {"id": storage_id}
    if completed_process.returncode == 0:
        storage_data["status"] = "ready"
        qemu_img_info_data = loads(completed_process.stdout)
        qemu_img_info_data[0].setdefault("backing-filename")
        qemu_img_info_data[0].setdefault("backing-filename-format")
        qemu_img_info_data[0].setdefault("full-backing-filename")
        backing = qemu_img_info_data[0]["full-backing-filename"]
        if backing:
            # resolved here because the change-handler has no filesystem: lets
            # adoption judge the real location, not a symlink or a ``..`` path
            qemu_img_info_data[0]["backing-realpath"] = os.path.realpath(backing)
        storage_data["qemu-img-info"] = qemu_img_info_data[0]
        # Only stamp on success: a failed measure must not record a geometry the disk may not have.
        if qcow2_geometry:
            storage_data["qcow2_geometry"] = qcow2_geometry
    else:
        stderr = completed_process.stderr or b""
        match = search(rb"^qemu-img: Could not open \'([^\']*)\': ", stderr)
        if match is None or any(m in stderr for m in _TRANSIENT_IO_MARKERS):
            return _unreadable_chain(
                storage_id, storage_path, stderr.decode(errors="replace")
            )
        else:
            path = match.group(1).decode()
            if path == storage_path:
                if _FILE_NOT_FOUND not in stderr or not _file_is_gone(storage_path):
                    return _unopenable(storage_id, storage_path, stderr)
                storage_data["status"] = "deleted"
            else:
                try:
                    backing = (
                        qemu_img_info(storage_id, storage_path, storage_type)
                        .get("qemu-img-info", {})
                        .get("backing-filename")
                    )
                    storage_data["status"] = (
                        "orphan" if path == backing else "broken_chain"
                    )
                except TimeoutExpired:
                    return _unreadable_chain(storage_id, storage_path, "timeout")
                except Exception:
                    storage_data["status"] = "broken_chain"

    return storage_data


_CURL_PROGRESS_KEYS = (
    "total_percent",
    "total",
    "received_percent",
    "received",
    "xferd_percent",
    "xferd",
    "speed_download_average",
    "speed_upload_average",
    "time_total",
    "time_spent",
    "time_left",
    "speed_current",
)

_DOWNLOAD_PROGRESS_FLUSH_SECONDS = 1.0

#: Job metadata key change-handler reads the row payload from.
ROW_PROGRESS_META_KEY = "row_progress"


def _curl_progress_dict(line):
    """Parse a single curl progress meter line into the legacy 12-key dict.

    Curl's default progress meter prints whitespace-separated columns
    matching ``_CURL_PROGRESS_KEYS``. This mirrors the parser the engine's
    ``DownloadThread`` used to ship — kept identical so the frontend
    renders the same fields without any change.
    """
    values = line.split()
    if len(values) != len(_CURL_PROGRESS_KEYS):
        return None
    progress = dict(zip(_CURL_PROGRESS_KEYS, values))
    try:
        progress["total_percent"] = int(float(progress["total_percent"]))
        progress["received_percent"] = int(float(progress["received_percent"]))
    except ValueError:
        progress["total_percent"] = 0
        progress["received_percent"] = 0
    return progress


def _state_progress(progress):
    """State the row progress instead of writing it.

    A storage worker cannot reach the database of the row it is working on, so
    it leaves the payload in the job metadata and change-handler persists it
    from the node that can. The job kwargs already name the row, so nothing
    else has to travel.
    """
    job = get_current_job()
    if job is None:
        return
    job.meta[ROW_PROGRESS_META_KEY] = progress
    job.save_meta()


#: Job metadata key that says a failed ``move`` never touched its source.
SOURCE_UNTOUCHED_META_KEY = "source_untouched"


#: Job metadata key that says a ``move`` finished its copy before removing the source.
COPY_COMPLETE_META_KEY = "copy_complete"


def _state_move_meta(key):
    job = get_current_job()
    if job is None:
        return
    job.meta[key] = True
    job.save_meta()


def _state_source_untouched():
    _state_move_meta(SOURCE_UNTOUCHED_META_KEY)


COPY_PROGRESS_SECONDS = 5


def copy_disk_file(
    origin_path,
    destination_path,
    bwlimit=0,
    on_progress=None,
    before_copy=None,
    report_progress=True,
):
    """:func:`disk_copy.copy_disk` with the job's progress and cancel; rc 130 on cancel."""
    job = get_current_job()
    last_tick = [time()]

    def _report(pct):
        job.meta["progress"] = pct
        job.save_meta()
        _publish_task_event(
            job.connection,
            kind="progress",
            task_id=job.id,
            task_name=job.func_name.rsplit(".", 1)[-1],
            queue=job.origin,
            progress=pct,
        )
        if on_progress is not None:
            try:
                on_progress(pct)
            except Exception:
                log.exception("copy_disk_file: on_progress callback failed")

    def _on_bytes(done, total):
        if not report_progress:
            return
        now = time()
        if now - last_tick[0] < COPY_PROGRESS_SECONDS:
            return
        last_tick[0] = now
        _report(round(min(done / max(total, 1), 0.99), 2))

    if job is None:
        result = disk_copy.copy_disk(
            origin_path, destination_path, bwlimit_kbs=bwlimit, before_copy=before_copy
        )
    else:
        with TaskCancelWatcher(job.id) as watcher:
            try:
                result = disk_copy.copy_disk(
                    origin_path,
                    destination_path,
                    bwlimit_kbs=bwlimit,
                    on_bytes=_on_bytes,
                    cancelled=lambda: watcher.cancelled,
                    before_copy=before_copy,
                )
            except disk_copy.CopyCancelled:
                raise CalledProcessError(
                    returncode=130, cmd=["copy", origin_path, destination_path]
                ) from None
        if report_progress:
            _report(1)
    if job is None and on_progress is not None:
        try:
            on_progress(1.0)
        except Exception:
            log.exception("copy_disk_file: on_progress callback failed")
    # WARNING: the only level this logger shows in the container log
    log.warning(
        "copy %s -> %s: %s, %s allocated for %s apparent (source held %s)%s",
        origin_path,
        destination_path,
        result["method"],
        _format_size(result["allocated"] // 1024),
        _format_size(result["size"] // 1024),
        _format_size(result["source_allocated"] // 1024),
        (
            ""
            if result["punch_supported"] is not False
            else "; the destination filesystem cannot punch holes"
        ),
    )
    return result


def _remove_copied_source(origin_path):
    """Flag the copy whole before the unlink, which may raise or hang on a share."""
    _state_move_meta(COPY_COMPLETE_META_KEY)
    try:
        remove(origin_path)
    except FileNotFoundError:
        # an NFS client replaying an unlink the server already did gets ENOENT
        log.warning("move: source %s was already gone after the copy", origin_path)
    return 0


def _job_canceled():
    """True when this job has been cancelled.

    Redis only, so it answers on a node that has no database — which is where
    a storage worker usually runs: the storage, hypervisor and
    hypervisor-standalone flavours each ship the storage part without the
    database one.

    It also closes the race the row lookup used to cover. ``Task.cancel`` sets
    the job status persistently, so a cancel published before the watcher
    subscribed is still visible here on entry; the row status was only ever a
    stand-in for that flag.

    Fails open: a redis hiccup must not abort a download that is running.
    """
    job = get_current_job()
    if job is None:
        return False
    try:
        return job.get_status(refresh=True) == JobStatus.CANCELED
    except Exception as exc:
        log.warning("cancel check failed, letting the download run: %s", exc)
        return False


def _curl_header_config(headers):
    """Render ``headers`` as a curl config for ``-K -``.

    Kept out of the argv on purpose: a registry download carries the
    registration code in an ``Authorization`` header, and in the argv that is
    readable through ``ps`` for the whole transfer and is rendered verbatim
    into every ``CalledProcessError`` raised below, which reaches the worker
    log and Loki.
    """
    config = ""
    for header in headers or []:
        escaped = str(header).replace("\\", "\\\\").replace('"', '\\"')
        config += f'header = "{escaped}"\n'
    return config


# change-handler matches this class name in the failed job's exc_info.
class DownloadInvalidFormatError(CalledProcessError):
    def __str__(self):
        return self.stderr


# change-handler copies the text after this class name into the row's detail.
class DownloadError(CalledProcessError):
    def __str__(self):
        return self.stderr


_CURL_EXIT_REASONS = {
    5: "could not resolve the proxy",
    6: "could not resolve the host",
    7: "could not connect to the server",
    18: "the transfer ended before the whole file arrived",
    22: "the server returned an HTTP error",
    23: "could not write the file to the storage pool",
    28: "the download timed out",
    35: "the TLS handshake failed",
    47: "too many redirects",
    52: "the server returned an empty reply",
    56: "the connection was lost while receiving data",
    60: "the server certificate could not be verified",
    92: "the server reset the HTTP/2 stream",
}


_CURL_ERROR_LINE = re.compile(r"curl: \(\d+\).*")


def _curl_error_line(text):
    """The last ``curl: (N) ...`` message in text, without the progress meter before it."""
    found = _CURL_ERROR_LINE.findall(text or "")
    return found[-1].strip() if found else ""


def _curl_failure_reason(returncode, curl_message):
    reason = _CURL_EXIT_REASONS.get(returncode, "the download failed")
    reason = f"{reason} (curl exit {returncode})"
    if curl_message:
        reason = f"{reason}: {curl_message}"
    return reason[:500]


_MEDIA_SIGNATURES = {
    "iso": (32769, (b"CD001", b"BEA01")),
    "floppy": (510, (b"\x55\xaa",)),
    "qcow2": (0, (b"QFI\xfb",)),
}


def _looks_like_html(path):
    try:
        with open(path, "rb") as downloaded:
            head = downloaded.read(512)
    except OSError:
        return False
    return head.lstrip().lower().startswith((b"<!doctype html", b"<html"))


def _has_media_signature(path, kind):
    if kind not in _MEDIA_SIGNATURES:
        return True
    offset, signatures = _MEDIA_SIGNATURES[kind]
    try:
        with open(path, "rb") as downloaded:
            downloaded.seek(offset)
            head = downloaded.read(max(len(s) for s in signatures))
    except OSError:
        return False
    return head.startswith(signatures)


def _reject_download(path, cmd, reason):
    log.error("download failed: %s", reason)
    try:
        os.unlink(path)
    except OSError:
        pass
    raise DownloadInvalidFormatError(returncode=1, cmd=cmd, stderr=reason)


def _give_back_downloaded_zeros(path):
    """Best effort: curl writes the holes a server sends as zeros."""
    try:
        before = os_stat(path).st_blocks * 512
        freed = disk_copy.punch_zeros_in_place(path)
    except OSError:
        log.exception("download: could not give back the zeros of %s", path)
        return None
    if freed:
        log.warning(
            "download: %s held %s of zeros, given back (%s allocated before)",
            path,
            _format_size(freed // 1024),
            _format_size(before // 1024),
        )
    return freed


_DOWNLOAD_MAX_REDIRECTS = 5
_REDIRECT_CODES = {"301", "302", "303", "307", "308"}
_PINNED_HOST = "pinned.invalid"


def _pinned_target(target):
    """curl arguments that fetch ``target`` from the address it was validated against."""
    try:
        _, port, addresses = resolve_public_address(target)
    except ValueError as exc:
        log.error("download refused: %s", exc)
        # the reason reaches the media owner: never the address a name resolves to
        raise DownloadError(
            returncode=1,
            cmd="download",
            stderr="the URL does not resolve to a public address",
        ) from exc
    pinned = ",".join(f"[{a}]" if ":" in a else a for a in addresses)
    # an empty source matches whatever host curl parses out of the URL
    return [
        "--connect-to",
        f"::{_PINNED_HOST}:{port}",
        "--resolve",
        f"{_PINNED_HOST}:{port}:{pinned}",
        target,
    ]


def _origin(url):
    try:
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        return (
            scheme,
            (parsed.hostname or "").lower(),
            parsed.port or (443 if scheme == "https" else 80),
        )
    except ValueError as exc:
        raise DownloadError(
            returncode=1, cmd="download", stderr=f"invalid URL {url}: {exc}"
        ) from exc


def _stop_curl(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _redirect_location(process):
    """Where a finished curl hop was redirected to, or ``None``."""
    written = process.stdout.read().decode("utf-8", errors="replace").split(" ", 1)
    if written[0] in _REDIRECT_CODES and len(written) == 2 and written[1].strip():
        return written[1].strip()
    return None


def _run_curl_download(
    *,
    url,
    dest_path,
    headers,
    insecure_ssl,
    google_drive_cookie,
    flush_progress,
    is_aborting,
):
    """Run the curl download with live progress reporting and pub/sub
    cancellation. ``flush_progress`` and ``is_aborting`` are callbacks
    so the same body can drive media-row updates *or* domain-row
    updates without duplicating the curl plumbing.

    Returns ``True`` on success, raises ``CalledProcessError`` on
    failure (RQ marks the chain FAILED so the dependent
    ``update_status`` can flip the row terminal).
    """
    if not isinstance(url, str) or not url.strip():
        log.error("download failed: no source URL (url=%r)", url)
        raise DownloadError(
            returncode=1, cmd="download", stderr="the download has no source URL"
        )
    job = get_current_job()
    makedirs(dirname(dest_path), exist_ok=True)

    curl_cmd = ["curl"]
    if insecure_ssl:
        curl_cmd.append("-k")
    # Abort a genuinely STALLED transfer fast (avg below speed-limit B/s for
    # speed-time s) so a dead upstream does not hold the worker for the whole
    # job_timeout; and cap total curl runtime just under the RQ job_timeout so
    # a slow-but-progressing download ends with a clean curl error instead of
    # an RQ JobTimeoutException mid-write.
    speed_limit = int(os.environ.get("URL_DOWNLOAD_MIN_SPEED_BPS") or 1024)
    speed_time = int(os.environ.get("URL_DOWNLOAD_MIN_SPEED_TIME") or 60)
    curl_cmd.extend(
        ["--speed-limit", str(speed_limit), "--speed-time", str(speed_time)]
    )
    # one deadline for the whole chain: curl's --max-time restarts on every hop
    deadline = None
    if job is not None and job.timeout:
        deadline = time() + max(1, int(job.timeout) - 30)
    curl_cmd.extend(
        [
            "--fail",
            "--proto",
            "=http,https",
            "--max-redirs",
            "0",
            "--write-out",
            "%{http_code} %{redirect_url}",
            "--connect-timeout",
            "30",
            "--no-netrc",
            "-o",
            dest_path,
        ]
    )
    if google_drive_cookie:
        curl_cmd.extend(["-b", google_drive_cookie])
    target = url
    for _hop in range(_DOWNLOAD_MAX_REDIRECTS + 1):
        # custom headers can carry credentials: only to the origin the user gave
        same_origin = _origin(target) == _origin(url)
        header_config = _curl_header_config(headers) if same_origin else ""
        hop_cmd = curl_cmd + (["-K", "-"] if header_config else [])
        if deadline is not None:
            remaining = int(deadline - time())
            if remaining < 1:
                try:
                    os.unlink(dest_path)
                except OSError:
                    pass
                raise DownloadError(
                    returncode=28,
                    cmd=curl_cmd,
                    stderr=_curl_failure_reason(28, ""),
                )
            hop_cmd += ["--max-time", str(remaining)]
        hop_cmd += _pinned_target(target)

        process = Popen(
            hop_cmd,
            stdin=PIPE if header_config else None,
            stdout=PIPE,
            stderr=PIPE,
            preexec_fn=os.setsid,
        )
        try:
            if header_config:
                process.stdin.write(header_config.encode())
                process.stdin.close()

            # Skip the two header lines curl prints before the progress meter.
            process.stderr.readline()
            process.stderr.readline()

            last_flush = 0.0
            last_progress = {}
            line = ""
            curl_message = ""
            aborted = False
            with TaskCancelWatcher(job.id, initial_check=is_aborting) as watcher:
                while process.poll() is None:
                    if watcher.cancelled:
                        aborted = True
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        break

                    c = process.stderr.read(1)
                    if not c:
                        sleep(0.1)
                        continue
                    ch = c.decode("utf-8", errors="replace")
                    if ch in ("\r", "\n"):
                        progress = _curl_progress_dict(line)
                        curl_message = _curl_error_line(line) or curl_message
                        line = ""
                        if progress:
                            last_progress = progress
                        now = time()
                        if (
                            progress
                            and (now - last_flush) >= _DOWNLOAD_PROGRESS_FLUSH_SECONDS
                        ):
                            last_flush = now
                            try:
                                flush_progress(progress)
                            except Exception:
                                log.exception("download: failed to persist progress")
                            if progress.get("received_percent") is not None:
                                pct = progress["received_percent"] / 100.0
                                job.meta["progress"] = pct
                                job.save_meta()
                                # change-handler sends the SocketIO task event from it
                                _publish_task_event(
                                    job.connection,
                                    kind="progress",
                                    task_id=job.id,
                                    task_name=job.func_name.rsplit(".", 1)[-1],
                                    queue=job.origin,
                                    progress=pct,
                                )
                        continue
                    line += ch

                if not aborted and watcher.cancelled:
                    aborted = True
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass

            process.wait(timeout=10)

            if aborted:
                try:
                    os.unlink(dest_path)
                except OSError:
                    pass
                raise DownloadError(
                    returncode=130, cmd=curl_cmd, stderr="the download was cancelled"
                )

            if is_aborting():
                try:
                    os.unlink(dest_path)
                except OSError:
                    pass
                raise DownloadError(
                    returncode=130, cmd=curl_cmd, stderr="the download was cancelled"
                )

            if process.returncode != 0:
                stderr = process.stderr.read().decode("utf-8", errors="replace").strip()
                curl_message = _curl_error_line(line + "\n" + stderr) or curl_message
                log.error(
                    "download failed (rc=%s): %s", process.returncode, curl_message
                )
                try:
                    os.unlink(dest_path)
                except OSError:
                    pass
                raise DownloadError(
                    returncode=process.returncode,
                    cmd=curl_cmd,
                    stderr=_curl_failure_reason(process.returncode, curl_message),
                )

            location = _redirect_location(process)
            if not location:
                break
            try:
                target = urljoin(target, location)
            except ValueError as exc:
                raise DownloadError(
                    returncode=1, cmd=curl_cmd, stderr=f"invalid redirect: {exc}"
                ) from exc
            try:
                os.unlink(dest_path)
            except OSError:
                pass
        finally:
            _stop_curl(process)
    else:
        raise DownloadError(
            returncode=47,
            cmd=curl_cmd,
            stderr="the download followed too many redirects",
        )

    if _looks_like_html(dest_path):
        _reject_download(
            dest_path, curl_cmd, "the URL returned an HTML page, not a file"
        )

    _give_back_downloaded_zeros(dest_path)

    # The loop only reads while curl is running and throttles its writes, so
    # the last line it printed is never persisted: a finished download was left
    # showing whatever fraction the previous tick caught (89-99% observed). The
    # job's own progress was set to 1.0 here while the ROW kept the stale value
    # for ever, so the bar never completed. Close it explicitly.
    final = dict(last_progress)
    final["received_percent"] = 100
    final["total_percent"] = 100
    if final.get("total"):
        final["received"] = final["total"]
    final["time_left"] = ""
    # curl's ``total`` is a rounded string ("3408k"); space accounting needs
    # bytes. Measure the file, not the header.
    try:
        final["total_bytes"] = os_stat(dest_path).st_size
    except OSError:
        log.exception("download: failed to stat %s for its size", dest_path)
    try:
        flush_progress(final)
    except Exception:
        log.exception("download: failed to persist the final progress")

    job.meta["progress"] = 1.0
    job.save_meta()
    return True


@_changes_backing
def download_url(
    media_id,
    url,
    dest_path,
    headers=None,
    insecure_ssl=False,
    google_drive_cookie=None,
    kind=None,
):
    """Download a URL to ``dest_path`` reporting progress on the media row.

    Replaces the engine's SSH-to-hypervisor curl path with an RQ task on
    isard-storage. The curl invocation matches what
    ``engine/services/threads/download_thread.py`` used to issue. Progress
    is stated in the job metadata and persisted onto the media row by
    change-handler, so the existing frontend keeps rendering the same fields
    (received / total_percent / speed_current / time_left). The single
    ``job.meta['progress']`` float is also kept up to date for the generic
    task panel.

    :param media_id: Media row id to update progress on
    :param url: Source URL (already validated by apiv4)
    :param dest_path: Absolute destination path under the media pool mount
    :param headers: List of ``"Header: value"`` strings to forward to curl
    :param insecure_ssl: When True, pass ``-k`` (mirrors
        ``URL_DOWNLOAD_INSECURE_SSL`` on the legacy engine path)
    :param google_drive_cookie: Path to a cookie jar file when ``url`` is a
        Google Drive sharing link (requires the upstream to issue a
        confirmation cookie). Optional; the regular curl branch handles
        ordinary URLs.
    :param kind: Media kind; the file must carry its signature or it is removed
    :raises CalledProcessError: when curl exits non-zero (RQ marks the
        job FAILED → dependent ``update_status`` task flips media to
        ``DownloadFailed``)
    """
    log.info("download_url: media=%s dest=%s", media_id, dest_path)
    _refuse_if_base("download_url", dest_path)

    def _flush(progress):
        _state_progress(progress)

    _run_curl_download(
        url=url,
        dest_path=dest_path,
        headers=headers,
        insecure_ssl=insecure_ssl,
        google_drive_cookie=google_drive_cookie,
        flush_progress=_flush,
        is_aborting=_job_canceled,
    )
    if not _has_media_signature(dest_path, kind):
        _reject_download(
            dest_path,
            "download_url",
            f"the downloaded file is not a valid {kind} image",
        )

    return {
        "id": media_id,
        "path_downloaded": dest_path,
    }


@_changes_backing
def download_url_for_domain(
    domain_id,
    storage_id,
    url,
    dest_path,
    headers=None,
    insecure_ssl=False,
    google_drive_cookie=None,
):
    """Download a URL into the storage path of a registry-download desktop.

    Replaces the engine's deleted SSH-curl path for ``domains`` rows
    (the ``DownloadThread.table == "domains"`` branch in the
    pre-merge ``download_thread.py``). The chain that wraps this task
    looks like::

        storage.{pool}.low: download_url_for_domain
          -> storage.{pool}.low: qemu_img_info_backing_chain
            -> core: storage_update          # flips storage to ``ready``
              -> core: update_status         # FAILED/CANCELED → Failed

    On the success path ``storage_update`` calls
    ``_promote_domains_to_stopped`` which transitions the domain row
    from ``DownloadStarting`` / ``Downloading`` → ``Stopped``, mirroring
    the legacy "Downloaded → Stopped" pair the engine used to emit.

    Cancellation rides the same ``task:cancel:<id>`` pub/sub primitive
    used by media downloads. apiv4 sets ``Domain.status =
    DownloadAborting`` to cover the publish-before-subscribe race
    (the watcher's ``initial_check``).

    :param domain_id: Domain row id whose ``status`` / ``progress`` to update
    :param storage_id: Pre-allocated Storage row id (the row already
        exists with ``status="non_existing"``; ``qemu_img_info_backing_chain``
        flips it to ``ready`` after the file is on disk)
    :param url: Source URL (validated by apiv4)
    :param dest_path: Absolute path to write the qcow2 to (matches
        ``Storage(storage_id).path``)
    :raises CalledProcessError: when curl exits non-zero (RQ marks
        the job FAILED → dependent ``update_status`` flips domain +
        storage to ``Failed``)
    """
    log.info(
        "download_url_for_domain: domain=%s storage=%s dest=%s",
        domain_id,
        storage_id,
        dest_path,
    )
    _refuse_if_base("download_url_for_domain", dest_path)

    def _flush(progress):
        _state_progress(progress)

    _run_curl_download(
        url=url,
        dest_path=dest_path,
        headers=headers,
        insecure_ssl=insecure_ssl,
        google_drive_cookie=google_drive_cookie,
        flush_progress=_flush,
        is_aborting=_job_canceled,
    )

    return {
        "id": domain_id,
        "storage_id": storage_id,
        "path_downloaded": dest_path,
    }


def check_media_existence(media_id, path):
    """
    Returns Media data with `Downloaded` status if file exists otherwise with `deleted` status.

    :param storage_path: Media path
    :type storage_id: str
    :return: Media data to update
    :rtype: dict
    """
    media = {"id": media_id}
    if path and isfile(path):
        media["status"] = "Downloaded"
        media["total_percent"] = 100
    else:
        media["status"] = "deleted"
    return media


def check_backing_filename():
    """
    Check backing filename

    :return: List of Storage data to update
    :rtype: list
    """
    result = []
    task = Task(get_current_job().id)
    if task.depending_status == "finished":
        for dependency in task.dependencies:
            if dependency.task == "qemu_img_info":
                backing_filename = dependency.result.get("qemu-img-info", {}).get(
                    "full-backing-filename"
                )
                if backing_filename and not isfile(backing_filename):
                    dependency.result["status"] = "orphan"
                result.append(dependency.result)
    return result


@_changes_backing
def move(
    origin_path,
    destination_path,
    method,
    bwlimit=0,
    remove_source_file=True,
    progress_domain_id=None,
    min_free_bytes=None,
    trust_existing_destination=True,
    desktop_disk=False,
):
    """
    Move disk.

    :param origin_path: Path of the original file
    :type origin_path: str
    :param destination_path: Path of the destination file
    :type destination_path: str
    :param method: ``"mv"``, ``"rsync"``, or ``"auto"``. ``"mv"`` and
        ``"auto"`` both mean "rename if the kernel allows it": the rename is
        attempted and, when it is refused with ``EXDEV``, the call degrades to
        the ``rsync`` branch — with its free-space floor and its progress.
        ``"rsync"`` copies unconditionally (cross-fs, with progress).
    :type method: str
    :param trust_existing_destination: When True (the default) a destination
        that matches the origin by name, size and mtime is taken as the copy
        already made and the call returns without copying — which is what makes
        a redelivered task idempotent. A caller that KNOWS the previous attempt
        failed passes False: the file left behind then proves nothing, and
        trusting it makes every retry a no-op that fails the same way.
    :type trust_existing_destination: bool
    :param progress_domain_id: Optional Domain row id to receive a
        ``progress = {"total_percent", "received_percent"}`` field for every
        rsync tick (and a final 100 on success). Mirrors the
        ``Media.progress`` pattern that drives the existing list-page
        progress bars in old-frontend (``Media.vue``) and Vue 3
        (``MediaView.vue``). For the ``mv`` branch the file move is
        instantaneous, so progress is written once at completion. Has no
        effect when ``None``.
    :type progress_domain_id: str | None
    :return: Exit code of rsync command or 0 if rsync is False
    :rtype: int
    """
    # Before any filesystem probing: an unknown method is a caller error, and
    # reporting it as "cannot read the free space" hides it.
    if method not in ("mv", "rsync", "auto"):
        raise ValueError(f"Invalid move method: {method}")

    if not isfile(origin_path):
        raise ValueError(f"Path {origin_path} not found")

    if remove_source_file:
        _refuse_if_base("move", origin_path, desktop_disk=desktop_disk)
    _refuse_if_base("move", destination_path, desktop_disk=desktop_disk)

    if (
        trust_existing_destination
        and isfile(destination_path)
        and _same_file(origin_path, destination_path)
    ):
        if remove_source_file:
            return _remove_copied_source(origin_path)
        return 0

    if not isdir(dirname(destination_path)):
        makedirs(dirname(destination_path), exist_ok=True)

    on_progress = None
    if progress_domain_id is not None:

        def _flush_domain_progress(pct):
            percent_int = int(round(pct * 100))
            _state_progress(
                {"total_percent": percent_int, "received_percent": percent_int}
            )

        on_progress = _flush_domain_progress

    # Ask the kernel, do not predict: two bind mounts of one device share st_dev
    # and rename across them still raises EXDEV. A rename also removes the source.
    if method in ("mv", "auto"):
        if not remove_source_file:
            method = "rsync"
        else:
            try:
                rename(origin_path, destination_path)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                # WARNING, not info: this logger reaches the container log only
                # from WARNING up, as rq configures its own logger, not the root.
                log.warning(
                    "move(%s): %s and %s are on different mounts (EXDEV); "
                    "copying the whole file instead",
                    method,
                    origin_path,
                    destination_path,
                )
                method = "rsync"
            else:
                if on_progress is not None:
                    try:
                        on_progress(1.0)
                    except Exception:
                        log.exception("move: on_progress callback failed")
                return 0

    # the copy never allocates more than the source holds; a clone skips the floor
    def _floor():
        try:
            _require_free_space(
                dirname(destination_path),
                origin_path,
                min_free_bytes,
                "move",
                "copy",
                sparse_copy=True,
            )
        except RuntimeError:
            _state_source_untouched()
            raise

    copy_disk_file(
        origin_path,
        destination_path,
        bwlimit=bwlimit,
        on_progress=on_progress,
        before_copy=_floor,
    )
    if not remove_source_file:
        return 0
    # the copy is verified and under its name before the source goes
    return _remove_copied_source(origin_path)


@_changes_backing
def move_delete(
    path,
    pool_root=None,
    covered_paths=None,
    live_uuids=None,
    purge_ref=None,
    desktop_disk=False,
):
    """
    Move the disk to a "deleted" subdirectory within the same directory path

    :param path: Path of the original file
    :type path: str
    :param pool_root: Mountpoint of the disk's storage pool, from the caller
    :type pool_root: str
    :param covered_paths: see :func:`delete`; a move-delete still strands a
        child's backing, so it carries the same guard.
    :type covered_paths: list or None
    :param live_uuids: see :func:`delete`.
    :param purge_ref: see :func:`delete`.
    :rtype: int
    """
    covered_paths, live_uuids = _purge_context(purge_ref, covered_paths, live_uuids)
    _refuse_if_base(
        "move_delete", path, covered_paths, live_uuids, desktop_disk=desktop_disk
    )
    if isfile(path):
        delete_path = join(dirname(path), "deleted")
        if not isdir(delete_path):
            makedirs(delete_path, exist_ok=True)

        rename(path, join(delete_path, basename(path)))
        return 0
    if _absent_on_a_live_volume(path, pool_root):
        log.info("move_delete: %s is already absent", path)
        return 0
    raise ValueError(f"Path {path} not found")


def _storage_qcow():
    """Lazy import of ``storage_lib.qcow`` (lives at ``/utils`` in the image,
    which is on PATH but not PYTHONPATH). Imported lazily so this task module
    stays importable in contexts where ``/utils`` is absent."""
    try:
        from storage_lib import qcow
    except ModuleNotFoundError:
        import sys

        if "/utils" not in sys.path:
            sys.path.insert(0, "/utils")
        from storage_lib import qcow
    return qcow


def _dependent_candidates():
    """Every qcow2 under the pools (a seam for the guard test)."""
    try:
        from storage_lib.scanning import scan_isard_dirs
    except ModuleNotFoundError:
        import sys

        if "/utils" not in sys.path:
            sys.path.insert(0, "/utils")
        from storage_lib.scanning import scan_isard_dirs
    # deleted/ and to_delete/ hold disks that are themselves deleted
    return [
        p
        for p in scan_isard_dirs()
        if p.endswith(".qcow2") and "/deleted/" not in p and "/to_delete/" not in p
    ]


def _qcow2_listing():
    """The pool's qcow2 paths from directory entries alone, with no stat per file."""
    try:
        from storage_lib.scanning import ISARD_DIRS
    except ModuleNotFoundError:
        import sys

        if "/utils" not in sys.path:
            sys.path.insert(0, "/utils")
        from storage_lib.scanning import ISARD_DIRS
    found = []
    for name in ISARD_DIRS:
        for root, _dirs, files in walk(join("/isard", name)):
            if "/deleted" in root or "/to_delete" in root:
                continue
            found.extend(join(root, f) for f in files if f.endswith(".qcow2"))
    return found


def _shared_backing_index(build_backing_index, candidates_fn=None):
    """Shared incremental backing index of the pool."""
    from isardvdi_common.lib.storage.backing_index import shared_backing_index

    try:
        redis = _redis_connection()
    except Exception:
        redis = None
    return shared_backing_index(
        candidates_fn or _dependent_candidates,
        build_backing_index,
        redis,
        log=log.info,
    )


def _reads_another_file(backing_path, target_path):
    """Whether ``backing_path`` is an existing file other than ``target_path``."""
    try:
        return not os.path.samefile(backing_path, target_path)
    except OSError:
        return False


def _guard_index():
    """The pool's backing index, reused for 30 s while no qcow2 appeared, went or was repointed."""
    from isardvdi_common.lib.storage.dependents import build_backing_index

    redis = _redis_or_none()
    generation = None
    if redis is not None:
        try:
            generation = redis.get(GUARD_GENERATION_KEY)
            generation = generation.decode() if generation else "0"
            raw = redis.get(GUARD_INDEX_KEY)
            if raw:
                cached = json.loads(raw)
                if cached.get("generation") == generation and set(
                    cached["index"]
                ) == set(_qcow2_listing()):
                    return cached["index"]
        except Exception:
            generation = None
    candidates = _dependent_candidates()
    index = _shared_backing_index(build_backing_index, lambda: candidates)
    if generation is not None:
        try:
            redis.set(
                GUARD_INDEX_KEY,
                json.dumps({"generation": generation, "index": index}),
                ex=GUARD_INDEX_TTL_S,
            )
        except Exception:
            pass
    return index


def warm_backing_index():
    """Read every header of the pool into the shared index so the next guard reads none."""
    started = time()
    index = _guard_index()
    seconds = round(time() - started, 1)
    log.warning("guard backing index warmed: %d files in %ss", len(index), seconds)
    return {"files": len(index), "seconds": seconds}


def _on_disk_dependents(path, covered_paths, live_uuids=None):
    """``(dependents, unreadable)`` of ``path``, only live ones when ``live_uuids`` is set."""
    from isardvdi_common.lib.storage.dependents import dependents_of

    index = _guard_index()
    return dependents_of(
        path,
        index,
        transitive=True,
        covered_paths=covered_paths,
        live_uuids=None if live_uuids is None else set(live_uuids),
        elsewhere=_reads_another_file,
    )


def _refuse_if_base(
    action, path, covered_paths=(), live_uuids=None, parked=(), desktop_disk=False
):
    """Refuse ``action`` on ``path`` while a qcow2 outside ``covered_paths`` and ``parked`` reads through it."""
    from isardvdi_common.lib.storage.dependents import uuid_from_path

    # a desktop's disk never has children: the enqueuer marks it and the nightly integrity pass audits it
    if desktop_disk or not path or not isfile(path):
        return
    dependents, unreadable = _on_disk_dependents(
        path, list(covered_paths or ()), live_uuids
    )
    parked = set(parked)
    dependents = [d for d in dependents if d not in parked]
    if live_uuids is None:
        blocking_unreadable = unreadable
    else:
        lu = set(live_uuids)
        blocking_unreadable = [p for p in unreadable if uuid_from_path(p) in lu]
    skipped = set(unreadable) - set(blocking_unreadable)
    if skipped:
        log.warning(
            "%s %s: %d unreadable candidate(s) are not live disks, not " "blocking: %s",
            action,
            path,
            len(skipped),
            sorted(skipped)[:3],
        )
    if dependents or blocking_unreadable:
        raise BackingInUseError(
            f"refusing to {action} {path}: it is the backing file of "
            f"{len(dependents)} disk(s), and {len(blocking_unreadable)} candidate(s) "
            f"could not be read (e.g. {(dependents + blocking_unreadable)[:3]})"
        )


def _purge_context(purge_ref, covered_paths, live_uuids):
    """``(covered_paths, live_uuids)`` of a purge job; a gone ref refuses the delete."""
    if purge_ref is None:
        return covered_paths, live_uuids
    from isardvdi_common.lib.storage import purge_context

    try:
        return purge_context.load(_redis_connection(), purge_ref)
    except purge_context.PurgeContextExpired as e:
        job = get_current_job()
        if job is not None:
            job.retries_left = 0  # a retry would read the same gone ref
        raise PurgeContextGoneError(
            f"refusing to delete: the purge pass lists are gone ({e})"
        ) from e


CHECK_WRITER_POLL_S = 2.0


@contextmanager
def _writer_watch(path, interval=None):
    """Yield a list that gets an entry once another process holds ``path`` open for writing."""
    seen = []
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        yield seen
        return
    stop = threading.Event()

    def look():
        try:
            if not seen and qemu_locks.writers(fd):
                seen.append(True)
        except OSError as e:
            log.warning("storage_check: cannot read the locks of %s: %s", path, e)
            stop.set()

    def poll():
        while not seen and not stop.wait(interval or CHECK_WRITER_POLL_S):
            look()

    watcher = threading.Thread(target=poll, daemon=True)
    try:
        look()
        watcher.start()
        yield seen
        look()
    finally:
        stop.set()
        if watcher.is_alive():
            watcher.join()
        os.close(fd)


def storage_check(storage_path):
    """Read-only ``qemu-img check -U`` report; no verdict when a writer had the image open meanwhile."""
    started_at = time()
    qcow = _storage_qcow()
    try:
        os_stat(storage_path)
    except FileNotFoundError:
        if not _absent_on_a_live_volume(storage_path):
            raise RuntimeError(f"storage_check: {storage_path} does not exist")
        return {
            "ok": False,
            "inconclusive": False,
            "missing": True,
            "path": storage_path,
            "summary": f"{storage_path} does not exist",
        }
    with _writer_watch(storage_path) as seen:
        report = None if seen else qcow.qemu_img_check_report(storage_path)
    if seen:
        return {
            "ok": False,
            "inconclusive": True,
            "in_use": True,
            "started_at": started_at,
            "summary": f"{storage_path} was open for writing during the check",
        }
    return {**report, "started_at": started_at}


@_changes_backing
def rebase(child_path, new_backing_path, verify=False):
    """Re-point a qcow2 child's backing file to its parent's NEW path.

    Net-new task for the admin storage-disk path->path migration saga: once a
    parent disk has been moved, each child must repoint its own backing pointer
    to the parent's new location. Wraps :func:`storage_lib.qcow.rebase_file`,
    which runs ``qemu-img rebase -u -b <new_backing_path> -F qcow2 <child>`` and
    refuses (returns failure) if the child is locked by a hypervisor.

    Runs on a ``storage.*`` queue, so its completion is published to
    ``stream:task-results`` and change-handler advances the chain (its ``core``
    dependents — ``storage_update`` / ``update_status``).

    ``-u`` (unsafe / metadata-only) is correct ONLY when the backing CONTENT is
    unchanged and only its path moved — exactly the migration case, where the
    parent's bytes were copied verbatim to ``new_backing_path``. ``-F qcow2``
    assumes a qcow2 parent. Idempotent: re-running against an already-repointed
    child re-writes the same pointer and succeeds (safe under resume /
    at-least-once redelivery).

    :param child_path: Path of the child qcow2 whose backing is repointed.
    :param new_backing_path: The parent's NEW absolute path (from the ledger).
    :param verify: When True, run ``qemu-img check -U`` on the child after the
        rebase and fail unless the whole chain is intact — the migration saga's
        "qemu_img_check on rebased before advancing" gate, run here because the
        disks are mounted on the storage worker, not in the orchestrator.
    :raises RuntimeError: if the rebase fails, the child is in use, or (when
        ``verify``) the rebased chain does not check out clean.
    :return: 0 on success.
    """
    qcow = _storage_qcow()
    success, error = qcow.rebase_file(child_path, new_backing_path)
    if not success:
        raise RuntimeError(
            f"rebase of {child_path} onto {new_backing_path} failed: {error}"
        )
    if verify and not qcow.qemu_img_check(child_path):
        raise RuntimeError(
            f"rebase of {child_path} onto {new_backing_path} left an unclean chain"
        )
    return 0


#: prefix of the verify gate's error when the SOURCE itself fails qemu-img check
DAMAGED_SOURCE_MARK = "migration: damaged source"


def migration_verify_destination(
    dst_path, expect_backing=None, expect_bytes=None, src_path=None
):
    """UNCONDITIONAL pre-release destination gate for the migration saga.

    A migrated disk's source must NEVER be ``move_delete``d until its destination
    is PROVABLY sound. This runs on the storage worker (where the disks live) and
    RAISES on any failure, so the reconciler classifies the job failed (exc_info)
    and terminalizes the tree with the source retained — no data loss.

    Why this is needed even though ``move`` reports success: ``run_with_progress``
    RETURNS rsync's non-zero exit code on a non-cancel failure (e.g. the
    destination pool fills mid-copy -> rc 11/23) instead of raising, so ``move``
    finishes ``exc_info=None`` and a ROOT disk (which skips rebase, so never gets
    the rebase task's qemu-img check) would otherwise sail through to release and
    delete a live source against an absent/partial destination. This gate closes
    that path for EVERY disk, root or not, regardless of ``config.verify`` (that
    knob may relax the post-rebase check but can never license deleting a source
    against an unverified destination).

    Checks, all mandatory:
      * the destination file EXISTS;
      * ``qemu-img check -U`` is clean (this also opens the whole backing chain,
        so a missing/broken backing link fails here too);
      * for a NON-root disk, the destination's backing was repointed to the
        parent's NEW path (``expect_backing``) — a child still pointing at the
        OLD parent would pass the check now but break the instant the old parent
        is released.

    :param dst_path: the migrated disk's destination path.
    :param expect_backing: the parent's NEW path for a non-root disk; ``None``
        for a root (its backing is outside the migrated tree and unchanged).
    :raises RuntimeError: on a missing/corrupt destination or wrong backing.
    :return: 0 when the destination is provably good.
    """
    qcow = _storage_qcow()
    if not isfile(dst_path):
        raise RuntimeError(f"migration: destination {dst_path} does not exist")
    if expect_bytes is not None:
        # An opaque read-only blob (an ISO) has no qcow2 header and no chain, so
        # the size IS the check: it catches the truncated copy this gate exists
        # for, and qemu-img would fail on a perfectly good file.
        actual = os.path.getsize(dst_path)
        if actual != int(expect_bytes):
            raise RuntimeError(
                f"migration: destination {dst_path} is {actual} bytes, "
                f"expected {expect_bytes}"
            )
        return {"leaks": 0, "summary": "size matches"}
    report = qcow.qemu_img_check_report(dst_path)
    if report["ok"] and report.get("leaks"):
        log.info("migration: %s passes with %s", dst_path, report["summary"])
    if not report["ok"]:
        # a copy that fails exactly like its source is faithful: the disk is
        # damaged, which is a state to record, not a copy to retry. A source
        # check that reached no verdict proves nothing about the source.
        if src_path:
            source = qcow.qemu_img_check_report(src_path)
            if not source["ok"] and not source.get("inconclusive"):
                raise RuntimeError(
                    f"{DAMAGED_SOURCE_MARK} {src_path}: {source['summary']}"
                )
        raise RuntimeError(
            f"migration: destination {dst_path} did not pass qemu-img check "
            f"({report['summary']})"
        )
    if expect_backing:
        backing = qcow.get_backing_file(dst_path)
        if backing != expect_backing and os.path.realpath(
            backing or ""
        ) != os.path.realpath(expect_backing):
            raise RuntimeError(
                f"migration: destination {dst_path} backs onto {backing!r}, "
                f"expected the new parent {expect_backing!r}"
            )
    # the report travels in the job result: leaked clusters are a mark to
    # leave on the disk, not a reason to fail the gate
    return {"leaks": int(report.get("leaks") or 0), "summary": report["summary"]}


def pool_free_space(path):
    """Read a pool's free/total space for the migration percentage floor.

    Runs on the storage worker because the migration runner (isard-scheduler) has
    no pool mounts. Reports the PHYSICAL figure where it is known (a thin pool,
    via the same source ``_require_free_space`` reads), otherwise statvfs. Never
    raises: an unreadable pool returns ``None`` figures and the caller fails open
    (the per-move worker floor stays the backstop).
    """
    from isardvdi_common.lib.storage.physical_usage import (
        pool_physical_usage,
        read_usage_for_path,
    )

    free = total = source = None
    try:
        usage = pool_physical_usage(path)
        free = usage.get("physical_free_bytes")
        total = usage.get("physical_total_bytes")
        source = usage.get("source")
        # thin pool without the local device-mapper ioctl: the fill is published
        # to redis by isard-storage-vdo-stats, the only figure a networked mount
        # can read (mirrors _physical_free_space's fallback).
        if usage.get("thin") and (free is None or total is None):
            published = read_usage_for_path(_redis_connection(), path)
            if published:
                free = published.get("physical_free_bytes", free)
                total = published.get("physical_total_bytes", total)
                source = published.get("source", source)
        if free is None:
            free = usage.get("filesystem_free_bytes")
            total = total or usage.get("filesystem_total_bytes")
            source = source or "statvfs"
    except Exception:
        log.exception("pool_free_space: could not read the free space at %s", path)
    return {"path": path, "free_bytes": free, "total_bytes": total, "source": source}


def scan_backing_index(pool_paths):
    """Read-only header scan of every qcow2 under ``pool_paths``.

    Walks each pool root for ``*.qcow2`` and returns ``build_backing_index`` of
    them (uuid/size/backing from the 72-byte header, never qemu-img). Opens no
    file for writing and changes nothing; the integrity orchestration reads the
    result back and classifies it.
    """
    from isardvdi_common.lib.storage.dependents import build_backing_index

    started = time()
    files = []
    temps = []
    for root in pool_paths:
        for dirpath, _dirnames, filenames in walk(root):
            for name in filenames:
                if name.endswith(".qcow2") and not name.startswith("."):
                    files.append(join(dirpath, name))
                elif ".qcow2" in name:
                    # a .qcow2 carrying trailing junk, or a dot-prefixed copy:
                    # rsync leaves ``.<name>.qcow2.XXXXXX`` while streaming
                    temps.append(join(dirpath, name))
    return {
        "index": build_backing_index(files),
        "temps": temps,
        "scanned": len(files),
        "elapsed_ms": round((time() - started) * 1000, 3),
    }


def _scan_roots():
    try:
        from storage_lib.scanning import ISARD_DIRS
    except ModuleNotFoundError:
        import sys

        if "/utils" not in sys.path:
            sys.path.insert(0, "/utils")
        from storage_lib.scanning import ISARD_DIRS
    return ["/isard"] + [join("/isard", name) for name in ISARD_DIRS]


def _out_of_sight(mountpoints):
    """The pool mountpoints whose files this worker does not scan."""
    roots = _scan_roots()
    seen = []
    for mountpoint in mountpoints or ():
        m = os.path.normpath(mountpoint)
        scanned = m == roots[0] or any(
            m == r or m.startswith(r + "/") for r in roots[1:]
        )
        # an empty directory that is not a mount is where a pool would be mounted, not the pool
        if scanned and isdir(m) and (os.path.ismount(m) or os.listdir(m)):
            seen.append(mountpoint)
    return [m for m in mountpoints or () if m not in seen]


def backing_dependents(path, transitive=False, mountpoints=()):
    """Read-only on-disk qcow2-header children of ``path``, plus unreadable
    candidates; ``transitive`` follows the chain to any depth, else direct only."""
    from isardvdi_common.lib.storage.dependents import (
        build_backing_index,
        dependents_of,
    )

    index = _shared_backing_index(build_backing_index)
    dependents, unreadable = dependents_of(
        path, index, transitive=transitive, elsewhere=_reads_another_file
    )
    return {
        "dependents": dependents,
        "unreadable": unreadable,
        "out_of_sight": _out_of_sight(mountpoints),
    }


def migration_verify_destination_absent(dst_path):
    """Refuse a migration copy onto a path that already holds a file.

    The pre-move mirror of :func:`migration_verify_destination`: ``move``'s rsync
    runs ``-a``, whose quick-check SKIPS a destination whose size and mtime match
    the source, so a complete orphan a prior cancel/failure left (or one this
    stack retained) would be adopted instead of copied. Runs on the storage
    worker (the only role that mounts the pools). Returns 0 when the destination
    is clear; raises when it is occupied.
    """
    if os.path.exists(dst_path):
        raise RuntimeError(f"destination_exists: {dst_path}")
    return 0


def qemu_img_check_repair(storage_path, what, desktop_disk=False):
    """Repair a qcow2 in place with ``qemu-img check -r <what>`` (``leaks``/``all``),
    returning ``{"what", "before", "after", "ok"}`` for the result registry.

    :param storage_path: absolute path of the qcow2 to repair.
    :param what: ``"leaks"`` or ``"all"``.
    :raises ValueError: for an unknown ``what``.
    :raises RuntimeError: the file is missing or open by a hypervisor.
    :raises subprocess.CalledProcessError: rc 130 when cancelled mid-run.
    :return: ``{"what", "before": {...}, "after": {...}, "ok": <after clean>}``.
    """
    if what not in ("leaks", "all"):
        raise ValueError(
            f"qemu_img_check_repair: what must be 'leaks' or 'all', got {what!r}"
        )
    qcow = _storage_qcow()
    if not isfile(storage_path):
        raise RuntimeError(f"repair: {storage_path} does not exist")
    _refuse_if_base("repair", storage_path, desktop_disk=desktop_disk)
    # never rewrite a disk a running QEMU holds open (is_file_in_use probes
    # without -U, as rebase does); the model gate makes this a belt to its braces
    in_use, lock_err = qcow.is_file_in_use(storage_path)
    if in_use:
        raise RuntimeError(
            f"repair refused: {storage_path} is in use by a hypervisor: {lock_err}"
        )
    before = qcow.qemu_img_check_report(storage_path)
    try:
        with task_heartbeat("qemu_img_check_repair", storage_path=storage_path):
            # never -U here: -r writes, and its exclusive lock is the in-use guard
            _run_cancellable(
                ["qemu-img", "check", "-r", what, "--output=json", storage_path]
            )
    except CalledProcessError as exc:
        # a cancel aborts (row restored to damaged); a non-zero from an imperfect
        # image is not a failure — the post-repair report below is the verdict
        if exc.returncode == 130:
            raise
        log.warning(
            "qemu-img check -r %s on %s exited %s; trusting the post-repair report",
            what,
            storage_path,
            exc.returncode,
        )
    after = qcow.qemu_img_check_report(storage_path)
    return {
        "what": what,
        "before": before,
        "after": after,
        "ok": bool(after["ok"]),
    }


@_changes_backing
def convert(
    source_disk_path,
    dest_disk_path,
    format,
    compression,
    *,
    cluster_size,
    extended_l2,
    lazy_refcounts,
    preallocation,
    min_free_bytes=None,
):
    """
    Convert disk.


    :param source_disk_path: Path of the original file
    :type source_disk_path: str
    :param dest_disk_path: Path of the destination file
    :type dest_disk_path: str
    :param format: Format of the destination file. Supported formats: qcow2, vmdk
    :type format: str
    :param compression: True to compress the destination file. Only supported for qcow and qcow2 formats.
    :type compression: bool
    :param cluster_size: qcow2 cluster size, resolved by the enqueuer
    :type cluster_size: str
    :param extended_l2: qcow2 extended_l2 (``on``/``off``), resolved by the enqueuer
    :type extended_l2: str
    :param lazy_refcounts: qcow2 lazy_refcounts (``on``/``off``), resolved by the enqueuer
    :type lazy_refcounts: str
    :param preallocation: qcow2 preallocation, resolved by the enqueuer
    :type preallocation: str
    :param min_free_bytes: Headroom to leave on the destination filesystem.
        ``None`` uses :data:`DEFAULT_MIN_FREE_BYTES`, ``0`` disables the check.
    :type min_free_bytes: int | None
    :return: Exit code of qemu-img command
    :rtype: int
    """
    format = format.lower()

    if format not in ["qcow2", "vmdk"]:
        raise ValueError(f"{format} is not a valid disk format.")
    _refuse_if_base("convert", dest_disk_path)

    if compression and format == "qcow2":
        compress = ["-c"]
    else:
        compress = []

    # Only a qcow2 destination takes ``-o``; a vmdk cannot honour qcow2 options. Built before the
    # free-space gate so the gate measures the destination for this exact geometry.
    geometry_opts = []
    measure_options = None
    if format == "qcow2":
        # qemu-img convert -c rejects preallocation != off, so omit the term when compressing.
        options = qcow2_geometry.create_options(
            {
                "cluster_size": cluster_size,
                "extended_l2": extended_l2,
                "lazy_refcounts": lazy_refcounts,
                "preallocation": preallocation,
            },
            has_backing_file=False,
            with_preallocation=not compression,
        )
        geometry_opts = ["-o", options]
        # Only measure when the destination preallocates; off stays sparse, so os_stat suffices.
        if preallocation != "off" and not compression:
            measure_options = options

    # A convert writes a whole second copy of the disk, so on a tight pool it
    # fills the destination filesystem. Checked BEFORE qemu-img starts: letting
    # it run into ENOSPC costs the whole copy and leaves a partial destination
    # for the failure branch to unlink.
    _require_free_space(
        dirname(dest_disk_path),
        source_disk_path,
        min_free_bytes,
        "convert",
        "convert",
        measure_options=measure_options,
    )

    try:
        rc = run_with_progress(
            [
                "qemu-img",
                "convert",
                "-p",
                *compress,
                "-O",
                format,
                *geometry_opts,
                source_disk_path,
                dest_disk_path,
            ],
            extract_progress_from_qemu_img_convert_output,
        )
    except BaseException:
        # Cancelled (run_with_progress raises rc 130) or crashed mid-run:
        # qemu-img leaves a partial destination file. Remove it so a
        # half-written disk can never be picked up as good, then re-raise so
        # the terminal update_status takes its cleanup branch.
        _safe_unlink(dest_disk_path)
        raise
    if rc != 0:
        # qemu-img convert failed (e.g. ENOSPC). run_with_progress returns the
        # non-zero rc instead of raising, so returning it here would publish
        # job_status="finished" and the
        # destination would be marked ready — a partial/corrupt disk read as a
        # good one. Remove it and raise.
        _safe_unlink(dest_disk_path)
        raise CalledProcessError(returncode=rc, cmd="qemu-img convert")
    return rc


def _pool_root(path, pool_root=None):
    """Deepest known root of ``path``: caller's mountpoint or its storage_pools dir."""
    roots = []
    if pool_root and (
        path == pool_root or path.startswith(pool_root.rstrip("/") + "/")
    ):
        roots.append(pool_root.rstrip("/") or "/")
    match = search(r"^(.*?/storage_pools/[^/]+)/", path)
    if match:
        roots.append(match.group(1))
    return max(roots, key=len) if roots else None


def _absent_on_a_live_volume(path, pool_root=None):
    """True if the disk's directory exists or its pool root is a non-empty mount."""
    if isdir(dirname(path)):
        return True
    root = _pool_root(path, pool_root)
    if root is None or not isdir(root):
        return False
    os.statvfs(root)
    with os.scandir(root) as entries:
        return next(entries, None) is not None


@_changes_backing
def delete(
    path,
    pool_root=None,
    covered_paths=None,
    live_uuids=None,
    purge_ref=None,
    desktop_disk=False,
):
    """
    Delete disk.

    :param path: Path to disk
    :type path: str
    :param pool_root: Mountpoint of the disk's storage pool, from the caller
    :type pool_root: str
    :param covered_paths: The paths this pass also deletes (the recycle-bin
        purge, a migration's release); a child among them never blocks. The
        worker refuses (``BackingInUseError``) while ``path`` still backs any
        other disk on disk.
    :type covered_paths: list or None
    :param live_uuids: active storage ids from the enqueuer (which has the
        database); only a child whose own id is live blocks, so a junk or
        recycled qcow2 never does. ``None`` means unknown -> block on any.
    :type live_uuids: list or None
    :param purge_ref: the purge pass's stored lists, instead of ``covered_paths`` and ``live_uuids``
    :type purge_ref: str or None
    """
    covered_paths, live_uuids = _purge_context(purge_ref, covered_paths, live_uuids)
    _refuse_if_base(
        "delete", path, covered_paths, live_uuids, desktop_disk=desktop_disk
    )
    if isfile(path):
        remove(path)
        return

    if _absent_on_a_live_volume(path, pool_root):
        log.info(f"delete: {path} absent on a live volume, skipping")
        return
    raise FileNotFoundError(f"delete: {path} absent and its volume is unreachable")


def virt_win_reg(storage_path, registry_patch, desktop_disk=False):
    """
    Copy reg file to tmp
    Apply registry patch to qcow2 storage_id disk using virt-win-reg
    Remove reg file from tmp

    :param storage_id: Storage ID
    :type storage_id: str
    :param registry_patch: Registry patch
    :type registry_patch: str
    :return: Exit code of regedit command
    :rtype: int
    """
    # Safe-cancel: virt-win-reg edits the hive in place via guestfish,
    # so killing it mid-run can corrupt the disk. Work on a sibling copy and
    # atomically swap it in only on success — a cancel/failure never touches
    # the live disk.
    #
    # ⚠ The copy MUST be a byte-for-byte file copy (``cp``): the qcow2 header
    # carries the backing-file reference, so a plain copy preserves the
    # backing chain. NEVER use ``qemu-img convert -O qcow2`` here — that
    # FLATTENS the chain (drops the backing link), doubling disk usage and
    # breaking the template→desktop relationship.
    _refuse_if_base("virt_win_reg", storage_path, desktop_disk=desktop_disk)
    tmp_path = storage_path + ".regtmp"
    _safe_unlink(tmp_path)  # clear a stale sibling from a prior crashed run
    try:
        with task_heartbeat("virt_win_reg", storage_path=storage_path):
            copy_disk_file(storage_path, tmp_path, report_progress=False)
            with tempfile.NamedTemporaryFile() as fp:
                fp.write(registry_patch.encode())
                fp.flush()
                _run_cancellable(["virt-win-reg", "--merge", tmp_path, fp.name])
        # Atomic swap onto the live disk (same directory → same filesystem).
        rename(tmp_path, storage_path)
        return 0
    except CalledProcessError as cpe:
        # Returning an error string publishes job_status="finished" for a
        # failed merge, marking the disk ready. Log stderr (captured into the
        # CalledProcessError output by _run_cancellable), discard the temp so
        # the live disk is untouched, and re-raise.
        log.error(
            "virt-win-reg failed for %s (exit %s): %s",
            storage_path,
            cpe.returncode,
            (cpe.stderr or cpe.output or "").strip() or "No error message provided.",
        )
        _safe_unlink(tmp_path)
        raise
    except BaseException:
        # Cancel (rc 130) or failure: discard the temp, live disk untouched.
        _safe_unlink(tmp_path)
        raise


def resize(storage_path, increment, desktop_disk=False):
    """
    Increase disk size

    :param storage_path: Path to disk
    :type storage_id: str
    :param increment: Size of the increment in GB
    :type increment: int
    :return: Exit code of qemu-img command
    :rtype: int
    """
    # Cancel intentionally not wired: qemu-img resize is bounded by the action's
    # own budget, and killing a shrink mid-run risks truncating live qcow2 data.
    _refuse_if_base("resize", storage_path, desktop_disk=desktop_disk)
    try:
        return run(
            [
                "qemu-img",
                "resize",
                storage_path,
                f"+{increment}G",
            ],
            timeout=_qemu_img_write_timeout("resize"),
            check=True,  # Raise on a non-zero qemu-img rc
        ).returncode
    except Exception:
        # Do NOT return the exception: a returned value is published as
        # job_status="finished", so a failed resize would be recorded as a
        # success. Log and re-raise so the chain fails.
        log.exception("qemu-img resize failed for %s", storage_path)
        raise


def find(storage_id, storage_path, full_walk=False):
    """
    Find storage path from storage_id recursively in base_path.
    It assumes any isard-storage will have all mountpoints in /isard.

    When full_walk is False (default), checks the expected storage_path
    directly (O(1)) and returns immediately if found. Falls back to a
    full walk only when the file is missing from the expected path.
    When full_walk is True, always walks the entire /isard tree to
    discover duplicates, moved files, and invalid copies.

    :param storage_id: Storage ID
    :type storage_id: str
    :param storage_path: Expected storage path
    :type storage_path: str
    :param full_walk: Force a full filesystem walk
    :type full_walk: bool
    :return: Dict with storage id, status, and list of matching files
    :rtype: dict
    """
    # Cancel intentionally not wired: admin-only filesystem walk; the
    # fast path is O(1) and the full walk has no user-facing waiter.
    try:
        root_dir = "/isard"
        matching_files = []
        status = "deleted"

        # Fast path: check expected location directly (O(1) on NFS)
        if not full_walk and isfile(storage_path):
            try:
                modified_time = getmtime(storage_path)
            except OSError:
                modified_time = None
            if storage_path.endswith(".qcow2") and not basename(
                storage_path
            ).startswith("."):
                storage_data = qemu_img_info_backing_chain(storage_id, storage_path)
            else:
                storage_data = None
            matching_files.append(
                {
                    "path": storage_path,
                    "mtime": modified_time,
                    "storage_data": storage_data,
                }
            )
            if storage_data:
                status = storage_data.get("status")
            return {
                "id": storage_id,
                "status": status,
                "matching_files": matching_files,
            }

        # Full walk: file not at expected path, or full_walk explicitly requested.
        # Heartbeat surfaces "still walking" while the recursive scan runs — on
        # large /isard trees this can take minutes and otherwise looks identical
        # to a stuck worker in the logs.
        with task_heartbeat("find", storage_id=storage_id, full_walk=full_walk):
            for root, _, files in walk(root_dir):
                for filename in files:
                    if storage_id in filename:
                        file_path = join(root, filename)
                        try:
                            modified_time = getmtime(file_path)
                        except OSError:
                            modified_time = None
                        # Skip if the file is not a qcow2 file or it is a hidden file (starts with a dot)
                        if not file_path.endswith(".qcow2") or basename(
                            file_path
                        ).startswith("."):
                            storage_data = None
                        else:
                            storage_data = qemu_img_info_backing_chain(
                                storage_id, file_path
                            )
                        matching_files.append(
                            {
                                "path": file_path,
                                "mtime": modified_time,
                                "storage_data": storage_data,
                            }
                        )
                        if storage_path == file_path and storage_data:
                            status = storage_data.get("status")
            return {
                "id": storage_id,
                "status": status,
                "matching_files": matching_files,
            }
    except Exception:
        log.error(
            "task.find failed: storage_id=%s storage_path=%s full_walk=%s\n%s",
            storage_id,
            storage_path,
            full_walk,
            traceback.format_exc(),
        )
        raise


def touch(path):
    """
    Update the access and modification times of a file.

    :param path: Path to file
    :type path: str
    """
    if isfile(path):
        Path(path).touch()


def _get_disk_usage(path):
    """Return disk usage in 1K-blocks (int) using du -s."""
    result = run(
        ["du", "-s", path],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip().split("\t")[0])


def _format_size(kb):
    """Format size in 1K-blocks to human-readable string."""
    if kb < 1024:
        return f"{kb} KB"
    elif kb < 1024 * 1024:
        return f"{kb / 1024:.1f} MB"
    else:
        return f"{kb / (1024 * 1024):.2f} GB"


def sparsify(storage_path, desktop_disk=False):
    """
    Sparsify disk
    `du` is used to get the actual disk usage of the file instead of the apparent size.

    :param storage_path: Path to disk
    :type storage_path: str
    :return: Exit code of virt-sparsify command and saved space
    :rtype: dict
    """
    _refuse_if_base("sparsify", storage_path, desktop_disk=desktop_disk)
    try:
        old_size = _get_disk_usage(storage_path)
    except Exception as e:
        log.warning(
            "Failed to get disk usage before sparsify for %s: %s", storage_path, e
        )
        old_size = 0

    log.info(
        "Starting sparsify: %s (disk usage: %s)",
        storage_path,
        _format_size(old_size),
    )

    # Safe-cancel: sparsify the disk on a sibling copy and atomically
    # swap it in only on success, so a cancel/failure never corrupts the live
    # disk. The copy MUST be a byte-for-byte ``cp`` (preserves the qcow2
    # backing header) — never ``qemu-img -O qcow2`` (which flattens the chain).
    #
    # Trade-off: the copy needs ~old_size free in the same filesystem. sparsify
    # is often run *because* space is tight, so when there isn't headroom we
    # fall back to the classic in-place op (un-cancellable) rather than fail.
    tmp_path = storage_path + ".sparsetmp"
    # Clear a stale sibling from a prior crashed run before measuring: it holds
    # a whole disk image of space on the very filesystem being measured.
    _safe_unlink(tmp_path)
    free = _free_space(dirname(storage_path))
    need = int(old_size) * 1024  # _get_disk_usage is KB, _free_space is bytes
    safe_cancel = old_size > 0 and free is not None and free > need * 1.1
    kept_original = False
    try:
        with task_heartbeat("sparsify", storage_path=storage_path):
            if safe_cancel:
                copy_disk_file(storage_path, tmp_path, report_progress=False)
                _run_cancellable(["virt-sparsify", "--in-place", tmp_path])
                new_size = _get_disk_usage(tmp_path)
                if new_size < old_size:
                    rename(tmp_path, storage_path)  # atomic swap
                else:
                    # a trim over clusters only the backing holds adds zero-cluster metadata
                    log.info(
                        "sparsify: %s would grow (%s -> %s); keeping it as it was",
                        storage_path,
                        _format_size(old_size),
                        _format_size(new_size),
                    )
                    _safe_unlink(tmp_path)
                    new_size = old_size
                    kept_original = True
            else:
                log.warning(
                    "sparsify: no headroom for a safe-cancel copy (free=%s need~%s); "
                    "running in-place, cancel not wired",
                    free,
                    need,
                )
                result = run(
                    ["virt-sparsify", "--in-place", storage_path],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                if result.stderr:
                    log.info(
                        "virt-sparsify stderr for %s: %s",
                        storage_path,
                        result.stderr.strip(),
                    )
                new_size = _get_disk_usage(storage_path)
    except CalledProcessError as cpe:
        # A returned value publishes job_status="finished", recording a failed
        # sparsify as success. Log stderr (in .stderr on the in-place fallback,
        # captured into .output by _run_cancellable), discard any temp, re-raise.
        log.error(
            "virt-sparsify failed for %s (exit %s): %s",
            storage_path,
            cpe.returncode,
            (cpe.stderr or cpe.output or "").strip() or "No error message",
        )
        _safe_unlink(tmp_path)
        raise
    except BaseException:
        # Cancel (rc 130) or failure: discard the temp; in the fallback path
        # there is no temp and the in-place op already raised.
        _safe_unlink(tmp_path)
        raise

    saved = int(old_size) - int(new_size)
    log.info(
        "Sparsify complete: %s | before: %s | after: %s | saved: %s",
        storage_path,
        _format_size(old_size),
        _format_size(new_size),
        _format_size(saved) if saved >= 0 else f"-{_format_size(-saved)}",
    )

    return {
        "exit_code": 0,
        "saved_space": saved,
        "old_size": old_size,
        "new_size": new_size,
        "kept_original": kept_original,
    }


def _content_digest(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        return disk_copy.content_digest(fd, os.fstat(fd).st_size)
    finally:
        os.close(fd)


#: Job meta key set just before a dig starts writing the file.
DIG_HOLES_PUNCH_META = "dig_holes_punch"


def _mark_punch_started():
    job = get_current_job()
    if job is not None:
        job.meta[DIG_HOLES_PUNCH_META] = "started"
        job.save_meta()


def _refuse_if_in_use(action, storage_path):
    # the product parked the disk when it queued this; a guest may have opened
    # the file since by a path the product does not see, so ask the file itself
    in_use, lock_err = _storage_qcow().is_file_in_use(storage_path)
    if in_use:
        raise RuntimeError(
            f"{action} refused: {storage_path} is in use by a hypervisor: {lock_err}"
        )


def _punch(storage_path):
    try:
        allocated = os_stat(storage_path).st_blocks * 512
        for _ in range(16):
            _run_cancellable(["fallocate", "--dig-holes", storage_path])
            now = os_stat(storage_path).st_blocks * 512
            if now >= allocated:
                break
            allocated = now
        return zeros.punch_unwritten(storage_path)
    except CalledProcessError as e:
        said = b"".join(
            x if isinstance(x, bytes) else str(x).encode()
            for x in (e.output, e.stderr)
            if x
        )
        if b"not supported" not in said and b"unsupported" not in said:
            raise
    except OSError as e:
        if e.errno != errno.EOPNOTSUPP:
            raise
    raise RuntimeError(f"dig_holes: {storage_path} {zeros.DIG_HOLES_UNSUPPORTED}")


def zero_scan(storage_path):
    """Count exactly the zeros a dig could give back; reads, never writes."""
    if not isfile(storage_path):
        raise RuntimeError(f"zero_scan: {storage_path} does not exist")
    _refuse_if_in_use("zero_scan", storage_path)
    with task_heartbeat("zero_scan", storage_path=storage_path):
        return zeros.scan_zeros(storage_path)


def dig_holes(storage_path, verify=False, desktop_disk=False):
    """Punch holes where whole blocks are zeros; no writer may hold or open the file meanwhile."""
    if not isfile(storage_path):
        raise RuntimeError(f"dig_holes: {storage_path} does not exist")
    # a verified dig fails unless the file reads the same after it, as its children read it
    if not verify:
        _refuse_if_base("dig_holes", storage_path, desktop_disk=desktop_disk)
    before = os_stat(storage_path).st_blocks * 512
    try:
        with qemu_locks.no_writers(storage_path), task_heartbeat(
            "dig_holes", storage_path=storage_path
        ):
            digest = _content_digest(storage_path) if verify else None
            _mark_punch_started()
            unwritten = _punch(storage_path)
            if verify and _content_digest(storage_path) != digest:
                raise RuntimeError(
                    f"dig_holes: {storage_path} reads differently after the dig"
                )
    except qemu_locks.WriterPresent as e:
        raise RuntimeError(f"dig_holes refused: {e}") from None
    after = os_stat(storage_path).st_blocks * 512
    log.info(
        "dig_holes complete: %s | before: %s | after: %s",
        storage_path,
        _format_size(before // 1024),
        _format_size(after // 1024),
    )
    return {
        "before": before,
        "after": after,
        "reclaimed": before - after,
        "unwritten_punched": unwritten,
        "verified": bool(verify),
    }


#: the transformations a base change applies to its copy
BASE_CHANGES = ("dig_holes", "repair_leaks", "repair_all")


def pending_copy_path(storage_path):
    """Where a base change keeps its verified copy, beside the base."""
    directory, name = os.path.split(storage_path)
    return os.path.join(directory, f".{name}.pending")


def _fingerprint(path):
    st = os_stat(path)
    # strings: the database keeps numbers as doubles, which cannot hold a nanosecond time
    return {
        "inode": str(st.st_ino),
        "size": str(st.st_size),
        "mtime_ns": str(st.st_mtime_ns),
        "ctime_ns": str(st.st_ctime_ns),
    }


def _header(path):
    info = loads(
        run(
            ["qemu-img", "info", "-U", "--output=json", path],
            stdout=PIPE,
            stderr=PIPE,
            text=True,
            timeout=QEMU_IMG_TIMEOUT,
            check=True,
        ).stdout
    )
    return {
        "format": info.get("format"),
        "virtual-size": info.get("virtual-size"),
        "cluster-size": info.get("cluster-size"),
        "backing-filename": info.get("backing-filename"),
        "backing-filename-format": info.get("backing-filename-format"),
    }


def qemu_img_compare(source_path, copy_path):
    """``(identical, summary)``: True, False, or None when qemu-img gave no verdict."""
    try:
        result = run(
            ["qemu-img", "compare", "-U", "-f", "qcow2", "-F", "qcow2"]
            + [source_path, copy_path],
            stdout=PIPE,
            stderr=PIPE,
            text=True,
            timeout=_qemu_img_write_timeout("prepare_base_change"),
        )
    except (TimeoutExpired, OSError) as exc:
        return None, f"qemu-img compare could not run: {exc}"
    tail = (result.stdout or result.stderr or "").strip().splitlines()
    summary = tail[-1] if tail else f"rc={result.returncode}"
    if result.returncode == 0:
        return True, summary
    if result.returncode == 1:
        return False, summary
    return None, summary


def _fsync_file(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _verify_copy(
    storage_path, copy_path, change, original, header, check_before, digest
):
    """Every reason the copy may not stand in for the original, empty when it may."""
    problems = []
    check = _storage_qcow().qemu_img_check_report(copy_path)
    leaks_allowed = 0 if change != "dig_holes" else int(check_before.get("leaks") or 0)
    if not check["ok"] or int(check.get("leaks") or 0) > leaks_allowed:
        problems.append(f"qemu-img check: {check['summary']}")
    identical, summary = qemu_img_compare(storage_path, copy_path)
    if identical is not True:
        problems.append(f"qemu-img compare: {summary}")
    if digest is not None and _content_digest(copy_path) != digest:
        problems.append("the copy does not read byte for byte like the original")
    if _header(copy_path) != header:
        problems.append("the copy's header differs from the original's")
    if _fingerprint(storage_path) != original:
        problems.append("the original changed while the copy was made")
    return problems, check, summary


def _can_punch(directory):
    fd, probe = tempfile.mkstemp(dir=directory, prefix=".punch-probe.")
    try:
        os.write(fd, bytes(1 << 17))
        return disk_copy.punch(fd, 0, 1 << 16)
    finally:
        os.close(fd)
        _safe_unlink(probe)


def discard_base_copy(storage_path, older_than=None):
    """Remove a base's prepared copy and what a killed copy left beside it; never the base."""
    copy_path = pending_copy_path(storage_path)
    removed = []
    for path in [copy_path] + glob.glob(
        join(
            glob.escape(dirname(storage_path)), f".{glob.escape(basename(copy_path))}.*"
        )
    ):
        try:
            if older_than is not None and os_stat(path).st_ctime >= older_than:
                continue
        except FileNotFoundError:
            continue
        _safe_unlink(path)
        removed.append(path)
    return {"removed": removed}


def prepare_base_change(storage_path, change, min_free_bytes=None):
    """Make, transform and verify a copy of a base beside it; the base is only read."""
    if change not in BASE_CHANGES:
        raise ValueError(f"prepare_base_change: unknown change {change!r}")
    if not isfile(storage_path):
        raise RuntimeError(f"prepare_base_change: {storage_path} does not exist")
    copy_path = pending_copy_path(storage_path)
    directory = dirname(storage_path)
    discard_base_copy(storage_path)
    if change == "dig_holes" and not _can_punch(directory):
        raise RuntimeError(f"dig_holes: {storage_path} {zeros.DIG_HOLES_UNSUPPORTED}")
    qcow = _storage_qcow()
    try:
        with qemu_locks.no_writers(storage_path), task_heartbeat(
            "prepare_base_change", storage_path=storage_path, change=change
        ):
            original = _fingerprint(storage_path)
            header = _header(storage_path)
            check_before = qcow.qemu_img_check_report(storage_path)
            digest = _content_digest(storage_path) if change == "dig_holes" else None
            copied = copy_disk_file(
                storage_path,
                copy_path,
                before_copy=lambda: _require_free_space(
                    directory,
                    storage_path,
                    min_free_bytes,
                    "prepare_base_change",
                    "copy",
                    sparse_copy=True,
                ),
                report_progress=False,
            )
            if change == "dig_holes":
                _punch(copy_path)
            else:
                try:
                    _run_cancellable(
                        ["qemu-img", "check", "-r", change[len("repair_") :]]
                        + ["--output=json", copy_path]
                    )
                except CalledProcessError as exc:
                    if exc.returncode == 130:
                        raise
            os.utime(
                copy_path,
                ns=(os_stat(storage_path).st_atime_ns, int(original["mtime_ns"])),
            )
            _fsync_file(copy_path)
            disk_copy._fsync_dir(directory)
            problems, check, compare = _verify_copy(
                storage_path, copy_path, change, original, header, check_before, digest
            )
            if problems:
                raise RuntimeError(
                    f"prepare_base_change: {BASE_CHANGE_UNVERIFIED} for {storage_path}: "
                    + "; ".join(problems)
                )
    except qemu_locks.WriterPresent as e:
        _safe_unlink(copy_path)
        raise RuntimeError(f"prepare_base_change refused: {e}") from None
    except BaseException:
        _safe_unlink(copy_path)
        raise
    allocated = os_stat(storage_path).st_blocks * 512
    copy_allocated = os_stat(copy_path).st_blocks * 512
    log.info(
        "prepare_base_change %s: %s | copy %s | now %s, after the swap %s",
        change,
        storage_path,
        copied.get("method"),
        _format_size(allocated // 1024),
        _format_size(copy_allocated // 1024),
    )
    return {
        "change": change,
        "copy_path": copy_path,
        "original": original,
        "copy": _fingerprint(copy_path),
        "method": copied.get("method"),
        "allocated": allocated,
        "copy_allocated": copy_allocated,
        "check_before": check_before["summary"],
        "check": check["summary"],
        "compare": compare,
    }


def _copy_to_expect(storage_path, copy_path, copy):
    """The fingerprint the copy must have at the rename: the prepared one, or the current one if only its times moved and it still reads like the base."""
    now = _fingerprint(copy_path)
    if now == copy:
        return copy
    if (now["inode"], now["size"]) != (copy["inode"], copy["size"]):
        return None
    # an NFS 4.2 client holding a write delegation keeps its own times, which the server replaces later
    log.warning("swap_base %s: the copy's times moved, verifying it again", copy_path)
    if (
        qemu_img_compare(storage_path, copy_path)[0] is True
        and _storage_qcow().qemu_img_check_report(copy_path)["ok"]
    ):
        return now
    return None


def swap_base(storage_path, copy_path, original, copy, parked_paths):
    """Rename a prepared copy over its base while every disk reading the base is parked."""
    _refuse_if_base("swap_base", storage_path, parked=parked_paths)
    if copy_path != pending_copy_path(storage_path):
        raise ValueError(f"swap_base: {copy_path} is not the copy of {storage_path}")
    if not isfile(copy_path):
        raise RuntimeError(f"swap_base: {BASE_CHANGE_STALE}: {copy_path} is gone")
    before = os_stat(storage_path).st_blocks * 512
    if _header(copy_path) != _header(storage_path):
        raise RuntimeError(f"swap_base: {BASE_CHANGE_STALE}: the headers differ")
    expected = _copy_to_expect(storage_path, copy_path, copy)
    try:
        with qemu_locks.exclusive([storage_path, copy_path, *parked_paths]):
            if (
                expected is None
                or _fingerprint(storage_path) != original
                or _fingerprint(copy_path) != expected
            ):
                raise RuntimeError(
                    f"swap_base: {BASE_CHANGE_STALE}: {storage_path} or its copy changed"
                )
            rename(copy_path, storage_path)
            disk_copy._fsync_dir(dirname(storage_path))
    except qemu_locks.OpenByOther as e:
        raise RuntimeError(f"swap_base refused: {e}") from None
    after = os_stat(storage_path).st_blocks * 512
    unopenable = [
        path
        for path in parked_paths
        if isfile(path)
        and run(
            ["qemu-img", "info", "-U", "--backing-chain", path],
            stdout=PIPE,
            stderr=PIPE,
            timeout=QEMU_IMG_TIMEOUT,
        ).returncode
        != 0
    ]
    if unopenable:
        log.error("swap_base %s: chains that do not open: %s", storage_path, unopenable)
    log.info(
        "swap_base complete: %s | before: %s | after: %s | %d parked",
        storage_path,
        _format_size(before // 1024),
        _format_size(after // 1024),
        len(parked_paths),
    )
    return {
        "before": before,
        "after": after,
        "reclaimed": before - after,
        "unopenable": unopenable,
    }


@_changes_backing
def disconnect(
    storage_path,
    *,
    cluster_size,
    extended_l2,
    lazy_refcounts,
    preallocation,
    min_free_bytes=None,
    desktop_disk=False,
):
    """
    Disconnect storage_id from backing file

    :param storage_id: Storage ID
    :type storage_id: str
    :param cluster_size: qcow2 cluster size, resolved by the enqueuer
    :type cluster_size: str
    :param extended_l2: qcow2 extended_l2 (``on``/``off``), resolved by the enqueuer
    :type extended_l2: str
    :param lazy_refcounts: qcow2 lazy_refcounts (``on``/``off``), resolved by the enqueuer
    :type lazy_refcounts: str
    :param preallocation: qcow2 preallocation, resolved by the enqueuer
    :type preallocation: str
    :param min_free_bytes: Headroom to leave on the filesystem holding the disk.
        ``None`` uses :data:`DEFAULT_MIN_FREE_BYTES`, ``0`` disables the check.
    :type min_free_bytes: int | None
    :return: Exit code of qemu-img command
    :rtype: int
    """
    # Cancel intentionally not wired: single-layer qemu-img convert into
    # a sibling temp file followed by an atomic rename; the operation is
    # short and the temp-file cleanup on cancel would need its own logic.
    _refuse_if_base("disconnect", storage_path, desktop_disk=desktop_disk)
    disconnected_path = storage_path + ".wo_chain"
    _safe_unlink(disconnected_path)  # clear a stale sibling from a prior crashed run

    # The output is flat and rename()d over the live disk, so without ``-o`` the disconnect
    # rebuilds it at qemu-img defaults.
    options = qcow2_geometry.create_options(
        {
            "cluster_size": cluster_size,
            "extended_l2": extended_l2,
            "lazy_refcounts": lazy_refcounts,
            "preallocation": preallocation,
        },
        has_backing_file=False,
    )

    # The flattened sibling is written next to the live disk, so the filesystem
    # this can fill is the one already holding it. Measured AFTER the unlink
    # above: a stale sibling holds a whole disk image of the very space being
    # measured, so probing first would refuse on space about to be released.
    # The source is a disk we control, so pin its format rather than probe a guest-writable header.
    _require_free_space(
        dirname(storage_path),
        storage_path,
        min_free_bytes,
        "disconnect",
        "disconnect",
        measure_options=options if preallocation != "off" else None,
        source_format="qcow2",
    )

    try:
        run(
            [
                "qemu-img",
                "convert",
                "-f",
                "qcow2",
                "-O",
                "qcow2",
                "-o",
                options,
                storage_path,
                disconnected_path,
            ],
            check=True,
        )
    except BaseException:
        # Do NOT return an error string: a returned value is published as
        # job_status="finished", so a failed disconnect would be recorded as a
        # success. Clean the partial sibling and re-raise.
        _safe_unlink(disconnected_path)
        raise
    # One atomic rename replaces the original in place. Do NOT remove() the
    # original first: a crash between the remove and the rename would leave the
    # disk missing and dangle any child that backs onto this path.
    rename(disconnected_path, storage_path)
    return 0
