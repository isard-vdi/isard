# SPDX-License-Identifier: AGPL-3.0-or-later

"""The qcow2 chain matrix: what may and may not touch a disk that others back onto."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, field

import pytest
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers import guest_agent
from .helpers.client import IsardClient
from .helpers.waits import poll_for

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

pytestmark = [pytest.mark.staging, pytest.mark.slow]

SOURCE = os.environ.get("CHAIN_SOURCE_TEMPLATE", "r6cloud")
REPORT = os.environ.get("CHAIN_REPORT")
CAPTURES = os.environ.get("CHAIN_CAPTURES")
BOOTS = int(os.environ.get("CHAIN_BOOTS", "3"))
WORKER_ON_T1 = os.environ.get("CHAIN_WORKER_ON_T1") == "1"
TASK_TIMEOUT = int(os.environ.get("CHAIN_TASK_TIMEOUT", "900"))
BOOT_TIMEOUT = int(os.environ.get("CHAIN_BOOT_TIMEOUT", "300"))
POOL = os.environ.get("CHAIN_POOL", "00000000-0000-0000-0000-000000000000")
WORKER_QUEUE = f"storage.{POOL}.default.maintenance"
WITNESS_ROOT = "/isard/volatile/chain-matrix"
SYNTH_ROOT = "/isard/volatile/chain-matrix-synth"
WINDOWS = os.environ.get("CHAIN_GUEST", "linux") == "windows"
# the IsardVDI test image keeps / read-only and writes only to /data
MARK_DIR = os.environ.get("CHAIN_MARK_DIR", "/var/tmp")
MARK_MAX_MIB = int(os.environ.get("CHAIN_MARK_MAX_MIB") or 0)
SERVICES_CHECK = os.environ.get("CHAIN_SERVICES_CHECK")
POWERSHELL = ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command")
REFUSAL_WORDS = (
    "child",
    "depend",
    "backs onto",
    "still backs",
    "backing file of",
    "descendant",
)
NEEDS_IDENTITY = "needs the template identity generalization"


def _exec(container, *argv, timeout=1800):
    p = subprocess.run(
        ["docker", "exec", container, *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return p.returncode, (p.stdout + p.stderr).strip()


def _storage(*argv, timeout=1800):
    return _exec("isard-storage", *argv, timeout=timeout)


def _ok(*argv, timeout=1800):
    rc, out = _storage(*argv, timeout=timeout)
    assert rc == 0, f"{argv}: {out}"
    return out


def _connect():
    host = os.environ.get("RETHINKDB_HOST", "isard-db")
    try:
        return r.connect(**rethink_connect_kwargs(host=host, port=28015, db="isard"))
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"RethinkDB not reachable at {host}: {exc}")


def _chain(path):
    out = _ok("qemu-img", "info", "-U", "--backing-chain", "--output=json", path)
    return [layer["filename"] for layer in json.loads(out)]


def _sha(path):
    return _ok("sha256sum", path).split()[0]


def _inode(path):
    return _ok("stat", "-c", "%i", path)


def _report(case, row, outcome, detail=""):
    if not REPORT:
        return
    with open(REPORT, "a") as fh:
        fh.write(
            json.dumps(
                {"case": case, "row": row, "outcome": outcome, "detail": detail[:400]}
            )
            + "\n"
        )


def _capture(domain_id, name):
    """A screenshot of the guest console, kept when CHAIN_CAPTURES names a directory."""
    if not CAPTURES:
        return None
    tmp = f"/tmp/chain-{uuid.uuid4().hex}.png"
    rc, _ = _exec("isard-hypervisor", "virsh", "screenshot", domain_id, "--file", tmp)
    if rc != 0:
        return None
    dest = os.path.join(CAPTURES, f"{name}.png")
    subprocess.run(["docker", "cp", f"isard-hypervisor:{tmp}", dest], check=False)
    _exec("isard-hypervisor", "rm", "-f", tmp)
    return dest


def _guest(domain_id, script, timeout=600, tries=5):
    """``(exit code, output)`` of ``script`` in the guest; the agent can stall right after boot."""
    out = ""
    for _ in range(tries):
        try:
            rc, stdout, stderr = guest_agent.run(
                domain_id,
                script,
                timeout=60.0,
                wait=timeout,
                shell=POWERSHELL if WINDOWS else ("/bin/sh", "-c"),
            )
            return rc, (stdout + stderr).strip()
        except (RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
            out = str(exc)
            time.sleep(10)
    return None, out


def _guest_up(domain_id):
    return _guest(domain_id, "exit 0", timeout=10, tries=1)[0] == 0


def _mark_path(name):
    return rf"C:\chain-{name}.bin" if WINDOWS else f"{MARK_DIR}/chain-{name}.bin"


BASE_MARK = _mark_path("base")


def _mib(mib):
    return min(mib, MARK_MAX_MIB) if MARK_MAX_MIB else mib


def _write_script(path, mib, random=True):
    """A guest script that writes ``mib`` MiB to ``path``, flushes it and prints its sha256."""
    mib = _mib(mib)
    if WINDOWS:
        fill = "(New-Object Random).NextBytes($b); " if random else ""
        return (
            '$ErrorActionPreference="Stop"; '
            f"$b=New-Object byte[] ({mib}MB); {fill}"
            f'[IO.File]::WriteAllBytes("{path}",$b); Write-VolumeCache -DriveLetter C; '
            f'(Get-FileHash "{path}" -Algorithm SHA256).Hash.ToLower()'
        )
    src = "/dev/urandom" if random else "/dev/zero"
    return (
        f"dd if={src} of={path} bs=1048576 count={mib} 2>/dev/null"
        f" && sync && sha256sum {path}"
    )


def _sums_script(*paths):
    if WINDOWS:
        listed = ",".join(f'"{p}"' for p in paths)
        return f"Get-FileHash {listed} -Algorithm SHA256 | % {{ $_.Hash.ToLower() }}"
    return "sha256sum " + " ".join(paths)


def _trim_script():
    if WINDOWS:
        return (
            '$ErrorActionPreference="Stop"; $p="C:\\chain-trim.bin"; '
            "$b=New-Object byte[] (64MB); (New-Object Random).NextBytes($b); "
            "[IO.File]::WriteAllBytes($p,$b); Write-VolumeCache -DriveLetter C; "
            "Remove-Item $p; Optimize-Volume -DriveLetter C -ReTrim -Verbose 4>&1; "
            '"rc=$LASTEXITCODE"'
        )
    return (
        f"rm -f {MARK_DIR}/chain-trim; "
        f"dd if=/dev/urandom of={MARK_DIR}/chain-trim bs=1048576 "
        f"count={_mib(64)} 2>/dev/null "
        f"&& sync && rm -f {MARK_DIR}/chain-trim && fstrim -v {MARK_DIR} ; echo rc=$?"
    )


@dataclass
class Domain:
    name: str
    id: str
    storage_id: str = ""
    path: str = ""
    mark: str | None = None
    mark_sha: str | None = None


@dataclass
class Chain:
    client: IsardClient
    conn: object
    ns: str
    t0_path: str = ""
    base_sha: str = ""
    doms: dict = field(default_factory=dict)

    def api(self, method, path, body=None):
        return self.client.raw(method, f"/api/v4{path}", json=body)

    def api_when_idle(self, method, path, body=None):
        """``api``, waiting out a disk still measured by the task that last touched it."""
        return poll_for(
            lambda: self.api(method, path, body),
            accept=lambda x: x.status_code != 428
            or x.json().get("description_code") != "storage_pending_task",
            timeout=TASK_TIMEOUT,
            interval=3.0,
            message=f"{path} kept answering storage_pending_task",
        )

    def storage_of(self, domain_id):
        dom = r.table("domains").get(domain_id).run(self.conn)
        sid = dom["create_dict"]["hardware"]["disks"][0]["storage_id"]
        row = r.table("storage").get(sid).run(self.conn)
        return sid, f"{row['directory_path']}/{sid}.{row.get('type', 'qcow2')}"

    def desktop(self, template_id, name):
        resp = self.api(
            "POST",
            "/item/desktop",
            {"template_id": template_id, "name": f"{self.ns}{name}"},
        )
        assert resp.status_code == 200, resp.text
        did = resp.json()["id"]
        self.client.poll_desktop_status(did, want={"Stopped"}, max_wait=300)
        return did

    def template(self, desktop_id, name):
        resp = self.api_when_idle(
            "POST",
            "/item/template",
            {
                "desktop_id": desktop_id,
                "name": f"{self.ns}{name}",
                "description": "",
                "allowed": {
                    "roles": False,
                    "categories": False,
                    "groups": False,
                    "users": False,
                },
                "enabled": True,
            },
        )
        assert resp.status_code in (200, 201), resp.text
        tid = resp.json()["id"]
        self.client.wait_for_template_created(desktop_id, tid, max_wait=900)
        return tid

    def kind(self, domain_id):
        return r.table("domains").get(domain_id)["kind"].run(self.conn)

    def start(self, domain_id, capture=None):
        """Boot a DESKTOP and wait for its guest agent; refuses anything else."""
        assert self.kind(domain_id) == "desktop", "only desktops are ever started"
        resp = self.api("PUT", f"/item/desktop/{domain_id}/start")
        if resp.status_code == 200:
            # the engine may take the start only after a stop it is still finishing
            try:
                poll_for(
                    lambda: r.table("domains").get(domain_id)["status"].run(self.conn),
                    accept=lambda s: s != "Stopped",
                    timeout=60,
                    interval=1.0,
                    message=f"{domain_id}: the start was never taken",
                )
            except TimeoutError:
                pass
        status = self.client.poll_desktop_status(
            domain_id,
            want={"Started", "WaitingIP", "Failed", "Stopped"},
            max_wait=BOOT_TIMEOUT,
        )
        if status not in ("Started", "WaitingIP"):
            return resp, status
        poll_for(
            lambda: _guest_up(domain_id),
            accept=bool,
            timeout=BOOT_TIMEOUT,
            interval=3.0,
            message=f"{domain_id}: the guest agent does not answer",
        )
        if capture:
            # the display manager needs a moment after the agent answers
            time.sleep(20)
            _capture(domain_id, capture)
        return resp, status

    def stop(self, domain_id):
        self.api("PUT", f"/item/desktop/{domain_id}/stop")
        try:
            self.client.poll_desktop_status(domain_id, want={"Stopped"}, max_wait=240)
        except Exception:
            self.api("PUT", f"/item/desktop/{domain_id}/force-stop")
            self.client.poll_desktop_status(
                domain_id, want={"Stopped", "Failed"}, max_wait=180
            )

    def write_mark(self, dom: Domain, mark, mib=16):
        rc, out = _guest(dom.id, _write_script(mark, mib))
        assert rc == 0, out
        dom.mark, dom.mark_sha = mark, out.split()[0]

    def read_marks(self, dom: Domain):
        """Problems reading back the desktop's own mark and the base mark."""
        problems = []
        rc, out = _guest(dom.id, _sums_script(dom.mark, BASE_MARK))
        sums = out.split()
        if rc != 0 or dom.mark_sha not in sums or self.base_sha not in sums:
            problems.append(f"{dom.name}: marks read differently: {out[:200]!r}")
        if SERVICES_CHECK:
            rc, out = _guest(dom.id, SERVICES_CHECK)
            if rc != 0:
                problems.append(f"{dom.name}: services do not answer: {out[:200]!r}")
        return problems

    @property
    def descendants(self):
        return [self.doms["D1"], self.doms["D2"]]


@pytest.fixture(scope="module")
def chain(admin_client: IsardClient, test_namespace: str):
    conn = _connect()
    if r.table("domains").get(SOURCE).run(conn) is None:
        pytest.skip(f"no bootable source template {SOURCE!r} (CHAIN_SOURCE_TEMPLATE)")
    c = Chain(admin_client, conn, test_namespace)
    e = Domain("E", c.desktop(SOURCE, "mx_e"))
    c.start(e.id, capture="build-E")
    c.write_mark(e, BASE_MARK, mib=32)
    c.base_sha = e.mark_sha
    rc, out = _guest(e.id, _write_script(_mark_path("zeros"), 64, random=False))
    assert rc == 0, out
    c.stop(e.id)
    t1 = Domain("T1", c.template(e.id, "mx_t1"))
    c.doms = {"E": e, "T1": t1}
    for name in ("D1", "D2"):
        dom = Domain(name, c.desktop(t1.id, f"mx_{name.lower()}"))
        c.start(dom.id, capture=f"build-{name}")
        c.write_mark(dom, _mark_path(name))
        c.stop(dom.id)
        c.doms[name] = dom
    for dom in c.doms.values():
        dom.storage_id, dom.path = c.storage_of(dom.id)
    layers = _chain(t1.path)
    assert len(layers) >= 2, layers
    c.t0_path = layers[1]
    yield c
    conn.close()


class Witness:
    """Copies of the layers that may change, chained among themselves; T0 pinned by sha256."""

    def __init__(self, chain: Chain, name, leaves):
        self.chain = chain
        self.leaves = list(leaves)
        # named layerN: a copy carrying a base's uuid would count as its child
        self.dir = f"{WITNESS_ROOT}/{chain.ns}{name}"
        _storage("rm", "-rf", self.dir)
        _ok("mkdir", "-p", self.dir)
        self.copies = {}
        for leaf in self.leaves:
            for layer in _chain(leaf):
                if layer == chain.t0_path or layer in self.copies:
                    continue
                dest = f"{self.dir}/layer{len(self.copies)}.qcow2"
                _ok("cp", "--sparse=always", layer, dest)
                self.copies[layer] = dest
        for orig, copy in self.copies.items():
            layers = _chain(orig)
            if len(layers) > 1:
                parent = self.copies.get(layers[1], layers[1])
                _ok(
                    "qemu-img",
                    "rebase",
                    "-u",
                    "-f",
                    "qcow2",
                    "-b",
                    parent,
                    "-F",
                    "qcow2",
                    copy,
                )
        self.t0_sha = _sha(chain.t0_path)
        self.chains = {leaf: _chain(leaf) for leaf in self.leaves}
        # a leak the layer already had is not the operation's doing
        self.checks = {
            layer: _storage("qemu-img", "check", "-U", "-q", layer)[0]
            for leaf in self.leaves
            for layer in self.chains[leaf]
        }

    def problems(self, chain_may_change=(), moved=None):
        """What reads differently now; ``moved`` maps a leaf to where a migration put it."""
        found = []
        for leaf in self.leaves:
            now = (moved or {}).get(leaf, leaf)
            rc, out = _storage(
                "qemu-img",
                "compare",
                "-U",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                now,
                self.copies[leaf],
            )
            if rc != 0:
                found.append(f"compare {now}: {out.splitlines()[-1:]}")
            layers = _chain(now)
            if moved and leaf in moved:
                if (len(layers), layers[-1]) != (
                    len(self.chains[leaf]),
                    self.chains[leaf][-1],
                ):
                    found.append(f"chain of {now} changed: {layers}")
            elif leaf not in chain_may_change and layers != self.chains[leaf]:
                found.append(f"chain of {leaf} changed: {layers}")
            for i, layer in enumerate(layers):
                rc, out = _storage("qemu-img", "check", "-U", "-q", layer)
                known = self.checks.get(self.chains[leaf][i], 0) if moved else 0
                if rc != 0 and rc != self.checks.get(layer, known):
                    found.append(f"check {layer}: rc={rc} {out[-200:]}")
        if _sha(self.chain.t0_path) != self.t0_sha:
            found.append("T0 changed")
        return found

    def drop(self):
        _storage("rm", "-rf", self.dir)


def _verify(chain: Chain, case, operation, *, stopped=True):
    """The full before/after around ``operation()``; returns (operation result, problems)."""
    for dom in chain.descendants:
        chain.start(dom.id, capture=f"{case}-before-{dom.name}")
        chain.stop(dom.id)
    leaves = [d.path for d in chain.descendants] + [chain.doms["T1"].path]
    witness = Witness(chain, case, leaves)
    try:
        assert not witness.problems(), witness.problems()
        result = operation()
        problems = witness.problems()
        for dom in chain.descendants:
            _, status = chain.start(dom.id, capture=f"{case}-after-{dom.name}")
            if status not in ("Started", "WaitingIP"):
                problems.append(f"{dom.name}: does not boot ({status})")
                continue
            problems += chain.read_marks(dom)
            chain.stop(dom.id)
    finally:
        witness.drop()
    return result, problems


def _task(client, task_id):
    return poll_for(
        lambda: client.get(f"/api/v4/task/{task_id}"),
        accept=lambda t: (t or {}).get("status") in ("finished", "failed", "canceled"),
        timeout=TASK_TIMEOUT,
        interval=3.0,
        message=f"task {task_id} did not end",
    )


def _refused(resp, code=None):
    if resp.status_code != 428:
        return False
    return code is None or resp.json().get("description_code") == code


@dataclass
class Synth:
    base: str
    child: str
    witness: str
    base_sha: str
    base_inode: str

    def problems(self):
        found = []
        if not _storage("test", "-f", self.base)[0] == 0:
            return [f"base {self.base} is gone"]
        if _sha(self.base) != self.base_sha or _inode(self.base) != self.base_inode:
            found.append("the base file was written or replaced")
        rc, out = _storage("qemu-img", "check", "-U", "-q", self.base)
        if rc != 0:
            found.append(f"check base: {out[-200:]}")
        rc, out = _storage(
            "qemu-img",
            "compare",
            "-U",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            self.child,
            self.witness,
        )
        if rc != 0:
            found.append(f"the child reads differently: {out.splitlines()[-1:]}")
        return found


def _synth(ns, with_child=True):
    """A base in templates/ and, optionally, a child in groups/, both uuid-named like real disks."""
    bid, cid = str(uuid.uuid4()), str(uuid.uuid4())
    base, child = f"/isard/templates/{bid}.qcow2", f"/isard/groups/{cid}.qcow2"
    wdir = f"{SYNTH_ROOT}/{ns}{bid[:8]}"
    _ok("mkdir", "-p", wdir)
    _ok("qemu-img", "create", "-q", "-f", "qcow2", base, "1G")
    _ok(
        "qemu-io",
        "-f",
        "qcow2",
        "-c",
        "write -q -P 0x5a 0 16M",
        "-c",
        "write -q -P 0 32M 32M",
        "-c",
        "write -q -P 0x6b 96M 16M",
        base,
    )
    witness = ""
    if with_child:
        _ok(
            "qemu-img",
            "create",
            "-q",
            "-f",
            "qcow2",
            "-b",
            base,
            "-F",
            "qcow2",
            child,
        )
        _ok("qemu-io", "-f", "qcow2", "-c", "write -q -P 0x7c 256M 8M", child)
        _ok("cp", "--sparse=always", base, f"{wdir}/layer0.qcow2")
        _ok("cp", "--sparse=always", child, f"{wdir}/layer1.qcow2")
        _ok(
            "qemu-img",
            "rebase",
            "-u",
            "-f",
            "qcow2",
            "-b",
            f"{wdir}/layer0.qcow2",
            "-F",
            "qcow2",
            f"{wdir}/layer1.qcow2",
        )
        witness = f"{wdir}/layer1.qcow2"
    return Synth(base, child if with_child else "", witness, _sha(base), _inode(base))


def _drop_synth(s: Synth):
    for path in (s.base, s.child):
        if path:
            _storage("rm", "-f", path)
            d, n = os.path.split(path)
            _storage("sh", "-c", f'rm -f "{d}/deleted/{n}" "{d}/.{n}".*')
    if s.witness:
        _storage("rm", "-rf", os.path.dirname(s.witness))


def _rq_run(func, kwargs, timeout=TASK_TIMEOUT):
    """Enqueue ``task.<func>`` straight on the storage worker queue, as a caller that skips the model."""
    from redis import Redis
    from rq import Queue
    from rq.job import Job

    redis = Redis(
        host=os.environ.get("REDIS_HOST", "isard-redis"),
        password=os.environ.get("REDIS_PASSWORD", ""),
    )
    job = Queue(WORKER_QUEUE, connection=redis).enqueue(
        f"task.{func}", kwargs=kwargs, job_timeout=timeout
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = Job.fetch(job.id, connection=redis)
        status = job.get_status(refresh=True)
        if status in ("finished", "failed", "canceled", "stopped"):
            return status, (
                (job.latest_result().exc_string or "") if status != "finished" else ""
            )
        time.sleep(1)
    return "timeout", ""


GEOMETRY = {
    "cluster_size": "64k",
    "extended_l2": "off",
    "lazy_refcounts": "off",
    "preallocation": "off",
}

WORKER_WRITERS = {
    "sparsify": lambda p: ("sparsify", {"storage_path": p}),
    "virt_win_reg": lambda p: (
        "virt_win_reg",
        {"storage_path": p, "registry_patch": "Windows Registry Editor Version 5.00\n"},
    ),
    "resize": lambda p: ("resize", {"storage_path": p, "increment": 1}),
    "repair": lambda p: ("qemu_img_check_repair", {"storage_path": p, "what": "all"}),
    "disconnect": lambda p: ("disconnect", {"storage_path": p, **GEOMETRY}),
    "dig_holes_unverified": lambda p: (
        "dig_holes",
        {"storage_path": p, "verify": False},
    ),
    "move": lambda p: (
        "move",
        {
            "origin_path": p,
            "destination_path": p.replace("/templates/", "/groups/"),
            "method": "auto",
            "remove_source_file": True,
        },
    ),
    "move_delete": lambda p: ("move_delete", {"path": p}),
    "delete": lambda p: ("delete", {"path": p}),
    "generalize": lambda p: (
        "create",
        {
            "storage_path": f"/isard/groups/{uuid.uuid4()}.qcow2",
            "storage_type": "qcow2",
            "parent_path": p,
            "parent_type": "qcow2",
            "generalize_parent_identity": True,
            **GEOMETRY,
        },
    ),
}


@pytest.mark.parametrize("action", sorted(WORKER_WRITERS))
def test_worker_refuses_a_writer_on_a_base_with_a_child(test_namespace, action):
    """A task enqueued straight on the worker never writes a base."""
    case = f"worker_refuses_{action}"
    if WORKER_ON_T1:
        pytest.skip("CHAIN_WORKER_ON_T1 is reserved for running the worker cases on T1")
    synth = _synth(test_namespace)
    try:
        func, kwargs = WORKER_WRITERS[action](synth.base)
        status, exc = _rq_run(func, kwargs)
        if action == "generalize" and "generalize_parent_identity" in exc:
            _report(case, "worker", "skipped", NEEDS_IDENTITY)
            pytest.skip(NEEDS_IDENTITY)
        problems = synth.problems()
        refused = status == "failed" and any(w in exc.lower() for w in REFUSAL_WORDS)
        detail = f"status={status}; problems={problems}; exc={exc[-200:]}"
        _report(
            case,
            "worker",
            "pass" if refused and not problems else "fail",
            detail,
        )
        assert refused, f"the worker ran {func} on a base with a child: {detail}"
        assert not problems, problems
    finally:
        _drop_synth(synth)


def test_worker_runs_a_verified_dig_on_a_base_with_a_child(test_namespace):
    """A verified dig fails unless the base reads the same, so the worker runs it."""
    synth = _synth(test_namespace)
    try:
        status, exc = _rq_run("dig_holes", {"storage_path": synth.base, "verify": True})
        problems = synth.problems()
        detail = f"status={status}; problems={problems}; exc={exc[-200:]}"
        ok = status == "finished" and not problems
        _report(
            "worker_runs_verified_dig_on_a_base",
            "worker",
            "pass" if ok else "fail",
            detail,
        )
        assert ok, detail
    finally:
        _drop_synth(synth)


@pytest.mark.parametrize(
    "action", ["resize", "repair", "dig_holes_unverified", "delete"]
)
def test_worker_still_runs_a_writer_on_a_lone_disk(test_namespace, action):
    """The same tasks still run on a disk with no child."""
    case = f"worker_runs_{action}_alone"
    synth = _synth(test_namespace, with_child=False)
    try:
        func, kwargs = WORKER_WRITERS[action](synth.base)
        status, exc = _rq_run(func, kwargs)
        _report(
            case,
            "worker",
            "pass" if status == "finished" else "fail",
            exc[-200:],
        )
        assert status == "finished", exc[-400:]
    finally:
        _drop_synth(synth)


# the migration cases run before the registry cases, which add disks to the tree
MIGRATION_POOL = os.environ.get("CHAIN_MIGRATION_POOL")
MIGRATION_END = ("completed", "completed_with_skips", "failed", "canceled")


def _pool_of(chain: Chain, path):
    pools = list(r.table("storage_pool").run(chain.conn))
    owning = [p for p in pools if path.startswith(p["mountpoint"].rstrip("/") + "/")]
    return max(owning, key=lambda p: len(p["mountpoint"]))["id"]


def _refresh_paths(chain: Chain):
    for dom in chain.doms.values():
        dom.storage_id, dom.path = chain.storage_of(dom.id)


def _migration(chain: Chain, src, dst, tree, *, before_start=None):
    """Run a one-tree migration to its end; ``(job, items)``."""
    resp = chain.api(
        "POST",
        "/admin/storage/migrations",
        {
            "selection": {
                "kind": "pool",
                "src_pool_id": src,
                "dst_pool_id": dst,
                "tree_ids": [tree],
            },
            "config": {"verify": True, "min_free_pct": 0, "quarantine_after": 1},
        },
    )
    assert resp.status_code == 200, resp.text
    mid = resp.json()["id"]
    if before_start:
        before_start()
    resp = chain.api("POST", f"/admin/storage/migrations/{mid}/start")
    assert resp.status_code == 200, resp.text
    job = poll_for(
        lambda: chain.api("GET", f"/admin/storage/migrations/{mid}").json(),
        accept=lambda j: j.get("status") in MIGRATION_END,
        timeout=2 * TASK_TIMEOUT,
        interval=5.0,
        message=f"migration {mid} did not end",
    )
    items = chain.api("GET", f"/admin/storage/migrations/{mid}/items", body=None).json()
    return job, items.get("items", [])


def _tree_rows(chain: Chain):
    return {
        d.name: r.table("storage")
        .get(d.storage_id)
        .pluck("directory_path", "status")
        .run(chain.conn)
        for d in (chain.doms["T1"], *chain.descendants)
    }


def _need_second_pool(case):
    if not MIGRATION_POOL:
        reason = (
            "needs a second storage pool with room for the tree (CHAIN_MIGRATION_POOL)"
        )
        _report(case, "migration", "skipped", reason)
        pytest.skip(reason)


def test_migration_round_trip(chain: Chain):
    """T1's tree to a second pool and back, compared at every hop."""
    _need_second_pool("migration")
    t1 = chain.doms["T1"]
    _discard(chain, t1.storage_id)
    home = _pool_of(chain, t1.path)
    for dom in chain.descendants:
        chain.start(dom.id, capture=f"migration-before-{dom.name}")
        chain.stop(dom.id)
    leaves = [d.path for d in chain.descendants] + [t1.path]
    names = {d.path: d for d in (*chain.descendants, t1)}
    witness = Witness(chain, "migration", leaves)
    problems, hops = [], []
    try:
        for hop, (src, dst) in enumerate(
            ((home, MIGRATION_POOL), (MIGRATION_POOL, home))
        ):
            job, items = _migration(chain, src, dst, t1.storage_id)
            _refresh_paths(chain)
            states = sorted({i["state"] for i in items})
            hops.append(
                f"{src[:8]}->{dst[:8]}: {job['status']} {states} T1 at {t1.path}"
            )
            if job["status"] != "completed":
                problems.append(
                    f"hop {hop}: {job['status']} {states} {[i.get('error') for i in items if i.get('error')]}"
                )
                break
            moved = {leaf: names[leaf].path for leaf in leaves}
            if _pool_of(chain, t1.path) != dst:
                problems.append(
                    f"hop {hop}: T1 is not on the destination pool: {t1.path}"
                )
            problems += witness.problems(moved=moved)
            for dom in chain.descendants:
                _, status = chain.start(
                    dom.id, capture=f"migration-hop{hop}-{dom.name}"
                )
                if status not in ("Started", "WaitingIP"):
                    problems.append(f"hop {hop}: {dom.name} does not boot ({status})")
                    continue
                problems += chain.read_marks(dom)
                chain.stop(dom.id)
            # the boots wrote to D1 and D2: the next hop compares against what they hold now
            witness.drop()
            leaves = [d.path for d in chain.descendants] + [t1.path]
            names = {d.path: d for d in (*chain.descendants, t1)}
            witness = Witness(chain, f"migration-{hop}", leaves)
    finally:
        witness.drop()
    _report(
        "migration",
        "migration",
        "fail" if problems else "pass",
        f"{hops}; {problems}",
    )
    assert not problems, (hops, problems)


@pytest.mark.parametrize("late", ["header_only_child", "child_after_the_plan"])
def test_migration_refuses_a_child_it_does_not_move(chain: Chain, late):
    """A header-only child, or a child made after the plan, keeps the tree home."""
    case = f"migration_refuses_{late}"
    _need_second_pool(case)
    t1 = chain.doms["T1"]
    _discard(chain, t1.storage_id)
    home = _pool_of(chain, t1.path)
    rows, sha, inode = _tree_rows(chain), _sha(t1.path), _inode(t1.path)
    planted = {}

    def plant():
        if late == "header_only_child":
            path = f"/isard/groups/{uuid.uuid4()}.qcow2"
            _ok(
                "qemu-img",
                "create",
                "-q",
                "-f",
                "qcow2",
                "-b",
                t1.path,
                "-F",
                "qcow2",
                path,
            )
            planted["path"] = path
        else:
            planted["sid"], planted["path"] = _plant_child(
                chain, t1.storage_id, t1.path
            )

    if late == "header_only_child":
        plant()
    try:
        job, items = _migration(
            chain,
            home,
            MIGRATION_POOL,
            t1.storage_id,
            before_start=plant if late == "child_after_the_plan" else None,
        )
        _refresh_paths(chain)
        states = sorted({i["state"] for i in items})
        child_opens = (
            _storage("qemu-img", "info", "-U", "--backing-chain", planted["path"])[0]
            == 0
        )
        home_again = (
            _tree_rows(chain) == rows
            and _sha(t1.path) == sha
            and _inode(t1.path) == inode
        )
        errors = [i.get("error") or "" for i in items if i.get("error")]
        for_the_child = errors and not any("recycle bin" in e for e in errors)
        ok = (
            job["status"] != "completed"
            and for_the_child
            and home_again
            and child_opens
        )
        detail = (
            f"job={job['status']} states={states} errors="
            f"{[i.get('error') for i in items if i.get('error')][:2]}; tree home={home_again}; "
            f"child opens={child_opens}"
        )
        _report(case, "migration", "pass" if ok else "fail", detail)
        assert ok, detail
    finally:
        if planted.get("sid"):
            _unplant(chain, planted["sid"])
        elif planted.get("path"):
            _storage("rm", "-f", planted["path"])


def test_registry_creates_desktops_and_templates_as_ever(chain: Chain):
    """The chain the module built, booted and read back."""
    problems = []
    for dom in chain.descendants:
        _, status = chain.start(dom.id, capture=f"registry_baseline-{dom.name}")
        problems += (
            [] if status in ("Started", "WaitingIP") else [f"{dom.name}: {status}"]
        )
        problems += chain.read_marks(dom)
        chain.stop(dom.id)
    _report(
        "registry_creates_as_ever",
        "registry",
        "fail" if problems else "pass",
        str(problems),
    )
    assert not problems, problems


def _derive(chain: Chain, parent_sid):
    vsize = json.loads(
        _ok(
            "qemu-img",
            "info",
            "-U",
            "--output=json",
            chain.storage_of(chain.doms["D1"].id)[1],
        )
    )["virtual-size"]
    return chain.api_when_idle(
        "POST",
        "/item/storage/priority/default",
        {
            "usage": "desktop",
            "storage_type": "qcow2",
            "parent": parent_sid,
            "size": f"{vsize >> 30}G",
        },
    )


def _drop_storage(chain: Chain, sid):
    row = r.table("storage").get(sid).run(chain.conn)
    if row:
        _storage("rm", "-f", f"{row['directory_path']}/{sid}.qcow2")
        r.table("storage").get(sid).delete().run(chain.conn)


def _plant_child(chain: Chain, parent_sid, parent_path):
    """A child of ``parent_path`` put there by hand, file and row, as no product path may make one."""
    cid = str(uuid.uuid4())
    path = f"/isard/groups/{cid}.qcow2"
    _ok(
        "qemu-img",
        "create",
        "-q",
        "-f",
        "qcow2",
        "-b",
        parent_path,
        "-F",
        "qcow2",
        path,
    )
    r.table("storage").insert(
        {
            "id": cid,
            "parent": parent_sid,
            "status": "ready",
            "type": "qcow2",
            "directory_path": "/isard/groups",
            "user_id": "local-default-admin-admin",
            "perms": ["r", "w"],
        }
    ).run(chain.conn)
    return cid, path


def _unplant(chain: Chain, cid):
    _storage("rm", "-f", f"/isard/groups/{cid}.qcow2")
    r.table("storage").get(cid).delete().run(chain.conn)


def _gone(chain: Chain, kind, did):
    """Delete a desktop or template the case made and wait until its disk left the chain."""
    if r.table("domains").get(did).run(chain.conn) is None:
        return
    sid, _ = chain.storage_of(did)
    if kind == "desktop":
        chain.client.raw(
            "DELETE", f"/api/v4/item/desktop/{did}", params={"permanent": "true"}
        )
    else:
        chain.api("DELETE", f"/item/template/{did}")
    poll_for(
        lambda: r.table("storage").get(sid)["status"].default("gone").run(chain.conn),
        accept=lambda s: s in ("deleted", "recycled", "gone"),
        timeout=TASK_TIMEOUT,
        interval=3.0,
        message=f"the disk of {kind} {did} did not leave",
    )


def test_registry_refuses_to_derive_from_a_desktop_disk(chain: Chain):
    """Deriving a disk from a desktop's disk is refused (the admin disk form uses the same endpoint)."""
    resp = _derive(chain, chain.doms["D1"].storage_id)
    if resp.status_code == 200:
        sid = resp.json()["storage_id"]
        _task(chain.client, resp.json()["task_id"])
        _drop_storage(chain, sid)
    ok = _refused(resp, "storage_parent_not_template")
    _report(
        "registry_refuses_derive_from_desktop",
        "registry",
        "pass" if ok else "fail",
        resp.text,
    )
    assert (
        ok
    ), f"a child was derived from a desktop's disk: {resp.status_code} {resp.text}"


def test_registry_keeps_a_template_whose_move_is_refused(chain: Chain):
    """Template to desktop with the disk move refused stays a template."""
    w = chain.desktop(chain.doms["T1"].id, "mx_w")
    tt = chain.template(w, "mx_tt")
    tt_sid, tt_path = chain.storage_of(tt)
    # with no derived domain left the "template has children" check passes and the move guard decides
    w_sid, _ = chain.storage_of(w)
    resp = chain.client.raw(
        "DELETE", f"/api/v4/item/desktop/{w}", params={"permanent": "true"}
    )
    assert resp.status_code in (200, 202), resp.text
    poll_for(
        lambda: r.table("storage").get(w_sid)["status"].default("gone").run(chain.conn),
        accept=lambda s: s in ("deleted", "gone"),
        timeout=TASK_TIMEOUT,
        interval=3.0,
        message="the source desktop's disk was not deleted",
    )
    # a header-only child of the template's disk makes guard("move") refuse
    cid = str(uuid.uuid4())
    _ok(
        "qemu-img",
        "create",
        "-q",
        "-f",
        "qcow2",
        "-b",
        tt_path,
        "-F",
        "qcow2",
        f"/isard/groups/{cid}.qcow2",
    )
    try:
        resp = chain.api("POST", f"/item/template/{tt}/convert-to-desktop", {})
        time.sleep(5)
        row = r.table("domains").get(tt).pluck("kind", "status").run(chain.conn)
        perms = r.table("storage").get(tt_sid)["perms"].default(None).run(chain.conn)
        ok = row["kind"] == "template" and "w" not in (perms or [])
        detail = (
            f"http={resp.status_code} {resp.text[:200]}; domain={row}; perms={perms}"
        )
        _report(
            "registry_keeps_template_when_move_refused",
            "registry",
            "pass" if ok else "fail",
            detail,
        )
        assert ok, detail
    finally:
        _storage("rm", "-f", f"/isard/groups/{cid}.qcow2")


def test_registry_set_path_leaves_the_row_alone_when_refused(chain: Chain):
    """set_path on a base with children is refused and leaves the row alone."""
    t1 = chain.doms["T1"]
    before = (
        r.table("storage")
        .get(t1.storage_id)
        .pluck("directory_path", "status")
        .run(chain.conn)
    )
    elsewhere = f"/isard/storage_pools/default/templates/{t1.storage_id}.qcow2"
    resp = chain.api_when_idle(
        "PUT", f"/item/storage/{t1.storage_id}/path", {"path": elsewhere}
    )
    after = (
        r.table("storage")
        .get(t1.storage_id)
        .pluck("directory_path", "status")
        .run(chain.conn)
    )
    # put it back whatever happened: the same call rewrites the row before it refuses
    r.table("storage").get(t1.storage_id).update(before).run(chain.conn)
    ok = _refused(resp) and after == before
    detail = f"http={resp.status_code}; row before={before} after={after}"
    _report(
        "registry_set_path_refused_row_unchanged",
        "registry",
        "pass" if ok else "fail",
        detail,
    )
    assert ok, detail


def test_registry_refuses_delete_path_of_a_base_with_children(chain: Chain):
    """delete_path on a base with children is refused."""
    t1 = chain.doms["T1"]
    copy_dir = f"{SYNTH_ROOT}/{chain.ns}delete-path"
    copy = f"{copy_dir}/{t1.storage_id}.qcow2"
    _ok("mkdir", "-p", copy_dir)
    _ok("cp", "--sparse=always", t1.path, copy)
    sha = _sha(copy)
    try:
        resp = chain.api_when_idle(
            "DELETE", f"/item/storage/{t1.storage_id}/path", {"path": copy}
        )
        ok = _refused(resp, "storage_has_children") and _sha(copy) == sha
        _report(
            "registry_refuses_delete_path",
            "registry",
            "pass" if ok else "fail",
            resp.text,
        )
        assert ok, resp.text
    finally:
        _storage("rm", "-rf", copy_dir)


RACE_ROUNDS = int(os.environ.get("CHAIN_RACE_ROUNDS", "200"))

_RACE = r"""
import json, random, sys, threading, time
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.models.storage import Storage
from isardvdi_common.models.task import Task
from rethinkdb import r
from isardvdi_common.connections.rethink_connection_factory import RethinkSharedConnection

bid, rounds = sys.argv[1], int(sys.argv[2])
started = time.monotonic()
Storage(bid).set_maintenance("sparsify")
park_s = time.monotonic() - started
Storage.update_document_if(bid, {"status": "ready"}, field="status", values=("maintenance",))
counts = {"both": 0, "derived": 0, "parked": 0, "neither": 0}
children, refusals = [], {}
for _ in range(rounds):
    out = {}
    go = threading.Barrier(2)

    def derive():
        go.wait()
        time.sleep(random.uniform(0, 2.5 * park_s))
        try:
            child, task_id = Storage.create_new_storage("local-default-admin-admin", "desktop", bid, "1G")
            out["derived"], out["task"] = child.id, task_id
        except Error:
            pass

    def park():
        go.wait()
        try:
            Storage(bid).set_maintenance("sparsify")
            out["parked"] = True
        except Error as exc:
            code = getattr(exc, "description_code", None) or str(exc)[:40]
            refusals[code] = refusals.get(code, 0) + 1

    threads = [threading.Thread(target=derive), threading.Thread(target=park)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    key = "both" if "derived" in out and "parked" in out else ("derived" if "derived" in out else ("parked" if out else "neither"))
    counts[key] += 1
    if out.get("parked"):
        Storage.update_document_if(bid, {"status": "ready"}, field="status", values=("maintenance",))
    if out.get("derived"):
        children.append(out["derived"])
        # the child's create task holds the parent until it ends
        end = time.monotonic() + 60
        while time.monotonic() < end and Task.exists(out["task"]) and Task(out["task"]).job_status not in ("finished", "failed", "canceled", "stopped"):
            time.sleep(0.5)
        with RethinkSharedConnection._rdb_context():
            r.table("storage").get(out["derived"]).delete().run(RethinkSharedConnection._rdb_connection)
print("RESULT " + json.dumps({"counts": counts, "children": children, "park_s": round(park_s, 2), "park_refusals": refusals}))
sys.stdout.flush()
import os
os._exit(0)
"""


def test_registry_derive_and_park_race(chain: Chain, test_namespace):
    """Rounds of deriving and parking one template disk at once never both succeed."""
    synth = _synth(test_namespace, with_child=False)
    bid = os.path.basename(synth.base).split(".")[0]
    r.table("storage").insert(
        {
            "id": bid,
            "type": "qcow2",
            "status": "ready",
            "user_id": "local-default-admin-admin",
            "directory_path": "/isard/templates",
            "perms": ["r"],
        }
    ).run(chain.conn)
    result = {}
    try:
        rc, out = _exec(
            "isard-apiv4", "python3", "-c", _RACE, bid, str(RACE_ROUNDS), timeout=3600
        )
        line = [x for x in out.splitlines() if x.startswith("RESULT ")]
        assert line, out[-1500:]
        result = json.loads(line[-1][len("RESULT ") :])
        counts = result["counts"]
        ok = counts["both"] == 0 and counts["neither"] == 0
        _report(
            "registry_derive_park_race",
            "registry",
            "pass" if ok else "fail",
            f"{RACE_ROUNDS} rounds: {counts}; one park alone {result['park_s']}s; park refusals {result['park_refusals']}",
        )
        assert ok, counts
    finally:
        r.table("storage").get(bid).delete().run(chain.conn)
        for cid in result.get("children", []):
            _storage("rm", "-f", f"/isard/groups/{cid}.qcow2")
        _drop_synth(synth)


def test_start_normal_desktops_without_extra_latency(chain: Chain):
    """Plain boots of a derivative, timed CHAIN_BOOTS times."""
    times = []
    dom = chain.doms["D2"]
    for _ in range(BOOTS):
        t0 = time.monotonic()
        _, status = chain.start(dom.id)
        times.append(round(time.monotonic() - t0, 1))
        chain.stop(dom.id)
        assert status in ("Started", "WaitingIP"), status
    _report("start_latency", "start", "pass", f"boot to guest agent, s: {times}")


def test_start_refuses_a_desktop_sharing_a_template_disk(chain: Chain):
    """A desktop whose disk is a template's is not started (a throwaway template with one derivative)."""
    w = chain.desktop(chain.doms["T1"].id, "mx_share_src")
    tz = chain.template(w, "mx_share_t")
    tz_sid, tz_path = chain.storage_of(tz)
    z = chain.desktop(chain.doms["T1"].id, "mx_share_z")
    z_sid, _ = chain.storage_of(z)
    sha = _sha(tz_path)
    r.table("domains").get(z).update(
        {
            "create_dict": {
                "hardware": {
                    "disks": [
                        {"storage_id": tz_sid, "file": tz_path, "extension": "qcow2"}
                    ]
                }
            }
        }
    ).run(chain.conn)
    try:
        resp, status = chain.start(z)
        started = status in ("Started", "WaitingIP")
        if started:
            chain.api("PUT", f"/item/desktop/{z}/force-stop")
            chain.client.poll_desktop_status(
                z, want={"Stopped", "Failed"}, max_wait=180
            )
        changed = _sha(tz_path) != sha
        detail = (
            f"http={resp.status_code}; status={status}; template disk written={changed}"
        )
        _report(
            "start_refuses_desktop_sharing_template_disk",
            "start",
            "fail" if started else "pass",
            detail,
        )
        assert not started, detail
    finally:
        r.table("domains").get(z).update(
            {
                "create_dict": {
                    "hardware": {"disks": [{"storage_id": z_sid, "extension": "qcow2"}]}
                }
            }
        ).run(chain.conn)


def test_tools_repair_qcow2_refuses_a_base_with_a_child(test_namespace):
    """utils/repair-qcow2 refuses a base something backs onto."""
    synth = _synth(test_namespace)
    try:
        rc, out = _storage("/utils/repair-qcow2", synth.base, timeout=900)
        problems = synth.problems()
        refused = rc != 0 and any(w in out.lower() for w in REFUSAL_WORDS)
        detail = f"rc={rc}; problems={problems}; out={out[-200:]}"
        _report(
            "tools_repair_qcow2_refuses",
            "tools",
            "pass" if refused and not problems else "fail",
            detail,
        )
        assert refused and not problems, detail
    finally:
        _drop_synth(synth)


def test_tools_sparsify_fails_closed_on_an_unreadable_child():
    """utils/sparsify must not take a base for a lone disk when a child cannot be read."""
    # the tool scans /isard/groups and /isard/storage_pools whole: here it only ever runs with --dry-run
    base = f"/isard/groups/{uuid.uuid4()}.qcow2"
    child = f"/isard/groups/{uuid.uuid4()}.qcow2"
    _ok("qemu-img", "create", "-q", "-f", "qcow2", base, "256M")
    _ok("qemu-io", "-f", "qcow2", "-c", "write -q -P 0x5a 0 8M", base)
    _ok("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", child)
    # a child whose header qemu-img cannot read (unsupported version), but that still names the base
    _ok(
        "sh",
        "-c",
        f"printf '\\377\\377\\377\\377' | dd of={child} bs=1 seek=4 conv=notrunc status=none",
    )
    try:
        rc, out = _storage(
            "/utils/sparsify",
            "--dry-run",
            "--no-repair",
            "--no-backup",
            "--verbose",
            timeout=1800,
        )
        would = any(
            base in line and ("Processing" in line or "Would sparsify" in line)
            for line in out.splitlines()
        )
        detail = f"rc={rc}; the dry run {'would' if would else 'would not'} sparsify the base"
        _report(
            "tools_sparsify_unreadable_child",
            "tools",
            "fail" if would else "pass",
            detail,
        )
        assert not would, detail
    finally:
        _storage("rm", "-f", base, child)


_DETECT = r"""
import json, sys
from isardvdi_common.lib.storage.storage import StorageProcessed
res = StorageProcessed.run_integrity_detection()
print("RESULT " + json.dumps({k: res[k] for k in ("scan_ok", "scanned", "failed_pools")} | {"findings": len(res["findings"])}, default=str))
sys.stdout.flush()
import os
os._exit(0)
"""


def _review_mark(chain: Chain, sid):
    return (
        r.table("storage")
        .get(sid)["pending_actions"]
        .default({})
        .run(chain.conn)
        .get("review_dependents")
    )


@pytest.mark.parametrize("child", ["file_and_row", "row_only", "header_only"])
def test_detection_flags_a_desktop_with_a_child_and_a_touched_base(
    chain: Chain, test_namespace, child
):
    """The nightly read-only pass flags a desktop with a child, by row or by header, and a base written after it."""
    w = chain.desktop(chain.doms["T1"].id, f"mx_detect_{child}")
    w_sid, w_path = chain.storage_of(w)
    child_sid, child_path = _plant_child(chain, w_sid, w_path)
    if child == "row_only":
        _ok("rm", "-f", child_path)
    elif child == "header_only":
        r.table("storage").get(child_sid).delete().run(chain.conn)
    synth = _synth(test_namespace)
    bid = os.path.basename(synth.base).split(".")[0]
    cid = os.path.basename(synth.child).split(".")[0]
    hours_ago = int(time.time()) - 7200
    row = {"type": "qcow2", "status": "ready", "user_id": "local-default-admin-admin"}
    r.table("storage").insert(
        [
            {**row, "id": bid, "directory_path": "/isard/templates", "perms": ["r"]},
            {
                **row,
                "id": cid,
                "parent": bid,
                "directory_path": "/isard/groups",
                "perms": ["r", "w"],
                "status_logs": [{"time": hours_ago, "status": "ready"}],
            },
        ]
    ).run(chain.conn)
    _ok("touch", "-m", synth.base)
    try:
        rc, out = _exec("isard-apiv4", "python3", "-c", _DETECT, timeout=1800)
        line = [x for x in out.splitlines() if x.startswith("RESULT ")]
        assert line, out[-1500:]
        res = json.loads(line[-1][len("RESULT ") :])
        desktop, touched = _review_mark(chain, w_sid), _review_mark(chain, bid)
        clean = _review_mark(chain, chain.doms["D2"].storage_id)
        ok = res["scan_ok"] and bool(desktop) and bool(touched) and not clean
        detail = (
            f"{res}; desktop with child={desktop}; touched base={touched}; D2={clean}"
        )
        _report(
            f"detection_{child}", "detection", "pass" if ok else "fail", detail[:400]
        )
        assert ok, detail
    finally:
        _unplant(chain, child_sid)
        r.table("storage").get_all(bid, cid).delete().run(chain.conn)
        _drop_synth(synth)
        r.table("storage").get(w_sid).replace(
            r.row.without({"pending_actions": {"review_dependents": True}})
        ).run(chain.conn)
        _gone(chain, "desktop", w)


_LEAK = r"""
import os, struct, sys
p = sys.argv[1]
with open(p, "r+b") as f:
    h = f.read(104)
    cs = 1 << struct.unpack(">I", h[20:24])[0]
    rt = struct.unpack(">Q", h[48:56])[0]
    idx = -(-os.fstat(f.fileno()).st_size // cs)
    f.seek(rt + (idx // (cs // 2)) * 8)
    block = struct.unpack(">Q", f.read(8))[0] & ~0x1FF
    assert block, "no refcount block covers the new cluster"
    f.truncate((idx + 1) * cs)
    f.seek(block + (idx % (cs // 2)) * 2)
    assert struct.unpack(">H", f.read(2))[0] == 0
    f.seek(block + (idx % (cs // 2)) * 2)
    f.write(struct.pack(">H", 1))
"""


def _flag_leak(chain: Chain, disk: Domain | None = None):
    """One leaked cluster in ``disk``, T1 by default, and the product's own check flags it."""
    disk = disk or chain.doms["T1"]
    row = r.table("storage").get(disk.storage_id).run(chain.conn)
    if "repair_leaks" in (row.get("pending_actions") or {}):
        return
    _ok("python3", "-c", _LEAK, disk.path)
    resp = chain.api("PUT", f"/admin/item/storage/{disk.storage_id}/check")
    assert resp.status_code == 200, resp.text
    _task(chain.client, resp.json()["task_id"])
    poll_for(
        lambda: r.table("storage")
        .get(disk.storage_id)["pending_actions"]
        .default({})
        .run(chain.conn),
        accept=lambda p: "repair_leaks" in (p or {}),
        timeout=120,
        interval=3.0,
        message="the product did not flag the leak",
    )


def _pending(chain: Chain, sid):
    row = r.table("storage").get(sid).run(chain.conn)
    return ((row.get("pending_actions") or {}).get("swap_base") or {}), row["status"]


def _copy_exists(path):
    d, n = os.path.split(path)
    return _storage("test", "-f", f"{d}/.{n}.pending")[0] == 0


def _wait_prepared(chain: Chain, sid):
    return poll_for(
        lambda: _pending(chain, sid)[0],
        accept=bool,
        timeout=TASK_TIMEOUT,
        interval=3.0,
        message=f"{sid}: no prepared copy",
    )


def _wait_settled(chain: Chain, sid, timeout=TASK_TIMEOUT):
    """Until the pending change is gone (swapped or discarded) and the base is out of maintenance."""
    return poll_for(
        lambda: _pending(chain, sid),
        accept=lambda p: not p[0] and p[1] != "maintenance",
        timeout=timeout,
        interval=1.0,
        message=f"{sid}: the prepared change did not settle",
    )


def _prepare_dig(chain: Chain, sid):
    poll_for(
        lambda: _pending(chain, sid)[1],
        accept=lambda status: status != "maintenance",
        timeout=TASK_TIMEOUT,
        interval=1.0,
        message=f"{sid}: a swap is still in flight",
    )
    if not _pending(chain, sid)[0]:
        resp = chain.api_when_idle(
            "PUT", f"/item/storage/{sid}/dig-holes/priority/default"
        )
        assert resp.status_code == 200, resp.text
        _task(chain.client, resp.json()["task_id"])
    return _wait_prepared(chain, sid)


def _discard(chain: Chain, sid):
    if _pending(chain, sid)[0]:
        resp = chain.api_when_idle("DELETE", f"/item/storage/{sid}/base-change")
        assert resp.status_code == 200, resp.text
        _wait_settled(chain, sid)


def _statuses(chain: Chain):
    rows = {
        d.name: (
            r.table("storage").get(d.storage_id)["status"].run(chain.conn),
            r.table("domains").get(d.id)["status"].run(chain.conn),
        )
        for d in chain.doms.values()
    }
    return rows


def test_base_change_prepare_digs_a_base_while_its_derivatives_run(chain: Chain):
    """Digging T1 with D1 running prepares a copy and leaves the base and D1's marks alone."""
    d1, t1 = chain.doms["D1"], chain.doms["T1"]
    _discard(chain, t1.storage_id)
    chain.start(d1.id, capture="base_change_prepare_dig_running-D1")
    sha, inode = _sha(t1.path), _inode(t1.path)
    try:
        resp = chain.api_when_idle(
            "PUT",
            f"/item/storage/{t1.storage_id}/dig-holes/priority/default?verify=true",
        )
        if resp.status_code == 200:
            _task(chain.client, resp.json()["task_id"])
        pending = _pending(chain, t1.storage_id)[0]
        problems = chain.read_marks(d1)
        untouched = _sha(t1.path) == sha and _inode(t1.path) == inode
        ok = (
            resp.status_code == 200
            and untouched
            and not problems
            and bool(pending)
            and _copy_exists(t1.path)
        )
        detail = f"http={resp.status_code} {resp.text[:150]}; base untouched={untouched}; prepared={bool(pending)}; {problems}"
        _report(
            "base_change_prepare_dig_with_derivatives_running",
            "base change (prepare)",
            "pass" if ok else "fail",
            detail,
        )
        assert ok, detail
    finally:
        chain.stop(d1.id)


def test_base_change_prepare_repairs_a_base_while_its_derivatives_run(chain: Chain):
    """Repairing T1 with D1 running works on a copy; the base is not touched."""
    d1, t1 = chain.doms["D1"], chain.doms["T1"]
    _discard(chain, t1.storage_id)
    _flag_leak(chain)
    chain.start(d1.id, capture="base_change_prepare_repair_running-D1")
    sha = _sha(t1.path)
    try:
        resp = chain.api_when_idle("PUT", f"/item/storage/{t1.storage_id}/repair/leaks")
        if resp.status_code == 200:
            _task(chain.client, resp.json()["task_id"])
        ok = (
            resp.status_code == 200
            and _sha(t1.path) == sha
            and not chain.read_marks(d1)
        )
        _report(
            "base_change_prepare_repair_with_derivatives_running",
            "base change (prepare)",
            "pass" if ok else "fail",
            resp.text[:200],
        )
        assert ok, f"{resp.status_code} {resp.text}"
    finally:
        chain.stop(d1.id)
        _discard(chain, t1.storage_id)


def test_base_change_swap_a_repaired_copy_in(chain: Chain):
    """The repaired copy of T1 is swapped in with the chain stopped and the leak is gone."""
    t1 = chain.doms["T1"]
    _discard(chain, t1.storage_id)
    _flag_leak(chain)

    def repair_and_swap():
        resp = chain.api_when_idle("PUT", f"/item/storage/{t1.storage_id}/repair/leaks")
        assert resp.status_code == 200, resp.text
        _task(chain.client, resp.json()["task_id"])
        _wait_prepared(chain, t1.storage_id)
        resp = chain.api_when_idle(
            "PUT", f"/item/storage/{t1.storage_id}/base-change/apply"
        )
        assert resp.status_code == 200, resp.text
        _wait_settled(chain, t1.storage_id)

    _, problems = _verify(chain, "base_change_swap_repaired_copy", repair_and_swap)
    rc, out = _storage("qemu-img", "check", "-U", t1.path)
    marks = (
        r.table("storage")
        .get(t1.storage_id)["pending_actions"]
        .default({})
        .run(chain.conn)
    )
    ok = not problems and rc == 0 and "repair_leaks" not in marks
    _report(
        "base_change_swap_repaired_copy",
        "base change (swap)",
        "pass" if ok else "fail",
        f"check rc={rc} {out[-120:]}; marks={sorted(marks)}; {problems}",
    )
    assert ok, f"{out} {marks} {problems}"


@pytest.mark.parametrize("state", ["StartingPaused", "Unknown", "Suspended", "Crashed"])
def test_base_change_a_descendant_in_a_live_state_is_not_stopped(chain: Chain, state):
    """A descendant in StartingPaused/Unknown/Suspended/Crashed may hold its QEMU open, so the swap is refused."""
    d1, t1 = chain.doms["D1"], chain.doms["T1"]
    _prepare_dig(chain, t1.storage_id)
    before = _statuses(chain)
    r.table("domains").get(d1.id).update({"status": state}).run(chain.conn)
    try:
        resp = chain.api("PUT", f"/item/storage/{t1.storage_id}/base-change/apply")
    finally:
        r.table("domains").get(d1.id).update({"status": "Stopped"}).run(chain.conn)
    after = _statuses(chain)
    consumed = ""
    if resp.status_code == 200:
        # the engine settles StartingPaused (a request) and Unknown (the broom) to Stopped itself
        task = _task(chain.client, resp.json()["task_id"])
        release = _find_kwargs(task, "parked_domains")
        prior = {i["id"]: i["status"] for i in release["parked_domains"]}
        consumed = f"parked {d1.name} as {prior.get(d1.id)}"
        _wait_settled(chain, t1.storage_id)
    ok = (
        _refused(resp, "storage_descendants_not_stopped")
        and before == after
        and bool(_pending(chain, t1.storage_id)[0])
    ) or (state in ("StartingPaused", "Unknown") and consumed.endswith("as Stopped"))
    _report(
        f"base_change_live_state_{state}_not_stopped",
        "base change (swap)",
        "pass" if ok else "fail",
        f"{resp.status_code} {resp.text[:200]}; rows unchanged={before == after}; {consumed}",
    )
    assert ok, f"a base was swapped while a descendant was {state}: {resp.text}"


def test_base_change_swap_with_d1_running_stays_pending(chain: Chain):
    """With D1 running the change stays pending and nothing is parked."""
    d1, t1 = chain.doms["D1"], chain.doms["T1"]
    _prepare_dig(chain, t1.storage_id)
    chain.start(d1.id, capture="base_change_swap_with_D1_running-D1")
    try:
        sha = _sha(t1.path)
        before = _statuses(chain)
        resp = chain.api("PUT", f"/item/storage/{t1.storage_id}/base-change/apply")
        after = _statuses(chain)
        ok = (
            _refused(resp, "storage_descendants_not_stopped")
            and before == after
            and _sha(t1.path) == sha
            and bool(_pending(chain, t1.storage_id)[0])
            and not chain.read_marks(d1)
        )
        _report(
            "base_change_swap_with_D1_running_stays_pending",
            "base change (swap)",
            "pass" if ok else "fail",
            f"{resp.status_code} {resp.text[:200]}",
        )
        assert ok, resp.text
    finally:
        chain.stop(d1.id)


def _swap_prepared(chain: Chain, case):
    """Swap T1's prepared copy in with everything stopped, verified around; ``(timing, problems)``."""
    t1 = chain.doms["T1"]
    timing = {}

    def swap():
        d, n = os.path.split(t1.path)
        copy_inode = _inode(f"{d}/.{n}.pending")
        started = time.monotonic()
        resp = chain.api_when_idle(
            "PUT", f"/item/storage/{t1.storage_id}/base-change/apply"
        )
        assert resp.status_code == 200, resp.text
        _wait_settled(chain, t1.storage_id)
        timing["settled_s"] = round(time.monotonic() - started, 2)
        note = r.table("storage").get(t1.storage_id)["status_logs"].run(chain.conn)[-1]
        timing["note"] = note.get("note")
        timing["renamed"] = _inode(t1.path) == copy_inode
        return resp

    _, problems = _verify(chain, case, swap)
    if not timing.get("renamed") or "swapped in" not in (timing.get("note") or ""):
        problems.append("the copy was not swapped in")
    return timing, problems


def test_base_change_swap_all_stopped_in_seconds(chain: Chain):
    """With everything stopped the copy is swapped in within seconds and reads the same."""
    t1 = chain.doms["T1"]
    _discard(chain, t1.storage_id)
    _prepare_dig(chain, t1.storage_id)
    timing, problems = _swap_prepared(chain, "base_change_swap_all_stopped_in_seconds")
    _report(
        "base_change_swap_all_stopped_in_seconds",
        "base change (swap)",
        "fail" if problems else "pass",
        f"{timing}; {problems}",
    )
    assert not problems, f"{timing} {problems}"


def _fs_of(path):
    """``(fstype, nfs version)`` of the mount that holds ``path`` in the storage container."""
    best = ("", "", "")
    for line in _ok("cat", "/proc/mounts").splitlines():
        _, mnt, fstype, opts = line.split()[:4]
        if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(
            best[0]
        ):
            best = (mnt, fstype, opts)
    vers = [o.split("=", 1)[1] for o in best[2].split(",") if o.startswith("vers=")]
    return best[1], (vers[0] if vers else None)


def _prepare_while_running_then_swap(chain: Chain, case):
    """Dig T1 with D1 running on it, then swap the copy in with everything stopped."""
    d1, t1 = chain.doms["D1"], chain.doms["T1"]
    _discard(chain, t1.storage_id)
    chain.start(d1.id, capture=f"{case}-prepare-D1")
    sha, inode = _sha(t1.path), _inode(t1.path)
    try:
        resp = chain.api_when_idle(
            "PUT",
            f"/item/storage/{t1.storage_id}/dig-holes/priority/default?verify=true",
        )
        assert resp.status_code == 200, resp.text
        _task(chain.client, resp.json()["task_id"])
        problems = chain.read_marks(d1)
    finally:
        chain.stop(d1.id)
    if not (_sha(t1.path) == sha and _inode(t1.path) == inode):
        problems.append("the base was written while it was prepared")
    if not _pending(chain, t1.storage_id)[0]:
        problems.append("no copy was prepared")
        return {}, problems
    timing, more = _swap_prepared(chain, case)
    return timing, problems + more


def test_base_change_swap_on_nfs_4_2(chain: Chain):
    """The same two phases with the chain on NFS 4.2 and a guest running on it."""
    fstype, vers = _fs_of(chain.doms["T1"].path)
    if fstype != "nfs4" or vers != "4.2":
        reason = (
            f"this run's chain is on {fstype} {vers or ''}; the NFS 4.2 run covers it"
        )
        _report("base_change_swap_on_nfs_4_2", "base change (swap)", "skipped", reason)
        pytest.skip(reason)
    timing, problems = _prepare_while_running_then_swap(
        chain, "base_change_swap_on_nfs_4_2"
    )
    _report(
        "base_change_swap_on_nfs_4_2",
        "base change (swap)",
        "fail" if problems else "pass",
        f"{timing}; {problems}",
    )
    assert not problems, f"{timing} {problems}"


def test_base_change_swap_windows_11_chain(chain: Chain):
    """The two phases on a Windows 11 chain, derivatives running while it prepares."""
    if not WINDOWS:
        reason = "this run's chain is Linux; the Windows 11 run covers it"
        _report(
            "base_change_swap_windows_11_chain", "base change (swap)", "skipped", reason
        )
        pytest.skip(reason)
    timing, problems = _prepare_while_running_then_swap(
        chain, "base_change_swap_windows_11_chain"
    )
    _report(
        "base_change_swap_windows_11_chain",
        "base change (swap)",
        "fail" if problems else "pass",
        f"{timing}; {problems}",
    )
    assert not problems, f"{timing} {problems}"


NFS41_DIR = os.environ.get("CHAIN_NFS41_DIR", "/isard/storage_pools/nfs41")


def test_base_change_swap_on_nfs_4_1_cannot_punch(test_namespace):
    """On NFS 4.1 the worker refuses before it copies and leaves nothing."""
    fstype, vers = _fs_of(NFS41_DIR)
    if fstype != "nfs4" or vers != "4.1":
        reason = f"no NFS 4.1 mount at {NFS41_DIR} (CHAIN_NFS41_DIR)"
        _report(
            "base_change_swap_on_nfs_4_1_cannot_punch",
            "base change (swap)",
            "skipped",
            reason,
        )
        pytest.skip(reason)
    base = f"{NFS41_DIR}/{uuid.uuid4()}.qcow2"
    child = f"{NFS41_DIR}/{uuid.uuid4()}.qcow2"
    _ok("qemu-img", "create", "-q", "-f", "qcow2", base, "256M")
    _ok(
        "qemu-io",
        "-f",
        "qcow2",
        "-c",
        "write -q -P 0x5a 0 8M",
        "-c",
        "write -q -P 0 8M 32M",
        base,
    )
    _ok("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", child)
    sha, before = _sha(base), _ok("ls", "-a", NFS41_DIR)
    try:
        status, exc = _rq_run(
            "prepare_base_change", {"storage_path": base, "change": "dig_holes"}
        )
        after = _ok("ls", "-a", NFS41_DIR)
        ok = (
            status == "failed"
            and "cannot punch holes" in exc
            and _sha(base) == sha
            and before == after
        )
        _report(
            "base_change_swap_on_nfs_4_1_cannot_punch",
            "base change (swap)",
            "pass" if ok else "fail",
            f"status={status}; new files={sorted(set(after.split()) - set(before.split()))}; exc={exc[-150:]}",
        )
        assert ok, exc[-400:]
    finally:
        _storage("rm", "-f", base, child)


def test_base_change_swap_original_touched_between_phases(chain: Chain):
    """A base touched after its copy was made discards the copy."""
    t1 = chain.doms["T1"]
    _prepare_dig(chain, t1.storage_id)
    _ok("touch", "-m", t1.path)
    sha, inode = _sha(t1.path), _inode(t1.path)
    resp = chain.api_when_idle(
        "PUT", f"/item/storage/{t1.storage_id}/base-change/apply"
    )
    _wait_settled(chain, t1.storage_id)
    ok = (
        resp.status_code == 200
        and _sha(t1.path) == sha
        and _inode(t1.path) == inode
        and not _copy_exists(t1.path)
        and set(_statuses(chain).values()) <= {("ready", "Stopped")}
    )
    _report(
        "base_change_swap_original_touched_between_phases",
        "base change (swap)",
        "pass" if ok else "fail",
        f"{resp.status_code} {resp.text[:150]}; copy left={_copy_exists(t1.path)}",
    )
    assert ok, resp.text


def test_base_change_swap_header_only_child_refused(chain: Chain):
    """A child only its qcow2 header knows refuses the swap."""
    t1 = chain.doms["T1"]
    _prepare_dig(chain, t1.storage_id)
    ghost = f"/isard/groups/{uuid.uuid4()}.qcow2"
    _ok("qemu-img", "create", "-q", "-f", "qcow2", "-b", t1.path, "-F", "qcow2", ghost)
    sha = _sha(t1.path)
    try:
        before = _statuses(chain)
        resp = chain.api("PUT", f"/item/storage/{t1.storage_id}/base-change/apply")
        after = _statuses(chain)
    finally:
        _storage("rm", "-f", ghost)
        r.table("storage").get(t1.storage_id).replace(
            r.row.without({"pending_actions": {"review_dependents": True}})
        ).run(chain.conn)
    ok = (
        _refused(resp, "storage_unknown_dependents")
        and before == after
        and _sha(t1.path) == sha
        and bool(_pending(chain, t1.storage_id)[0])
    )
    _report(
        "base_change_swap_header_only_child_refused",
        "base change (swap)",
        "pass" if ok else "fail",
        f"{resp.status_code} {resp.text[:200]}",
    )
    assert ok, resp.text


def test_base_change_prepare_without_space(test_namespace):
    """No room for the copy leaves nothing and the base intact."""
    synth = _synth(test_namespace)
    try:
        status, exc = _rq_run(
            "prepare_base_change",
            {
                "storage_path": synth.base,
                "change": "dig_holes",
                "min_free_bytes": 1 << 60,
            },
        )
        problems = synth.problems()
        ok = status == "failed" and not problems and not _copy_exists(synth.base)
        _report(
            "base_change_prepare_without_space",
            "base change (prepare)",
            "pass" if ok else "fail",
            f"status={status}; problems={problems}; exc={exc[-150:]}",
        )
        assert ok, exc[-400:]
    finally:
        _drop_synth(synth)


def test_base_change_prepare_worker_killed_midway(chain: Chain):
    """A worker killed while it copies leaves the base intact and no change."""
    t0_sid = os.path.basename(chain.t0_path).rsplit(".", 1)[0]
    _discard(chain, t0_sid)
    sha = _sha(chain.t0_path)
    d, n = os.path.split(chain.t0_path)
    resp = chain.api_when_idle(
        "PUT", f"/item/storage/{t0_sid}/dig-holes/priority/default"
    )
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]

    def copying_or_ended():
        if _storage("sh", "-c", f'ls "{d}/..{n}.pending."* 2>/dev/null')[0] == 0:
            return "copying"
        if _task_status(chain, task_id) in (
            "finished",
            "failed",
            "canceled",
            "stopped",
        ):
            return "ended"
        return None

    seen = poll_for(
        copying_or_ended,
        accept=bool,
        timeout=300,
        interval=0.5,
        message="the copy never started",
    )
    if seen == "ended":
        why = "the copy ended before it could be killed: the base is too small"
        _discard(chain, t0_sid)
        _report(
            "base_change_prepare_worker_killed_midway",
            "base change (prepare)",
            "skipped",
            why,
        )
        pytest.skip(why)
    subprocess.run(["docker", "restart", "isard-storage"], check=True, timeout=300)
    poll_for(
        lambda: _task_status(chain, task_id),
        accept=lambda s: s in ("failed", "canceled", "stopped", "finished"),
        timeout=TASK_TIMEOUT,
        interval=5.0,
        message="the killed prepare never ended",
    )
    left = poll_for(
        lambda: _storage("sh", "-c", f'ls -a "{d}" | grep -F ".{n}.pending" || true')[
            1
        ],
        accept=lambda out: not out,
        timeout=300,
        interval=5.0,
        message="what the killed copy left is still there",
    )
    ok = _sha(chain.t0_path) == sha and not _pending(chain, t0_sid)[0] and not left
    _report(
        "base_change_prepare_worker_killed_midway",
        "base change (prepare)",
        "pass" if ok else "fail",
        f"base untouched={_sha(chain.t0_path) == sha}; pending={_pending(chain, t0_sid)}; left={left!r}",
    )
    assert ok


def test_base_change_swap_copy_older_than_its_days_is_discarded(chain: Chain):
    """A copy that waited past pending_change_max_days is discarded on its own."""
    t1 = chain.doms["T1"]
    _prepare_dig(chain, t1.storage_id)
    sha = _sha(t1.path)
    r.table("storage").get(t1.storage_id).update(
        {"pending_actions": {"swap_base": {"since": int(time.time()) - 8 * 86400}}}
    ).run(chain.conn)
    _wait_settled(chain, t1.storage_id, timeout=300)
    ok = _sha(t1.path) == sha and not _copy_exists(t1.path)
    _report(
        "base_change_swap_copy_older_than_7_days_discarded",
        "base change (swap)",
        "pass" if ok else "fail",
        f"copy left={_copy_exists(t1.path)}",
    )
    assert ok


def _find_kwargs(task, key):
    """The kwargs, anywhere in a task tree, that carry ``key``."""
    if key in (task.get("kwargs") or {}):
        return task["kwargs"]
    for dep in task.get("dependents") or []:
        found = _find_kwargs(dep, key)
        if found:
            return found
    return None


def _task_status(chain: Chain, task_id):
    resp = chain.api("GET", f"/task/{task_id}")
    return resp.json().get("status") if resp.status_code == 200 else None


@pytest.mark.parametrize(
    "what, why",
    [
        (
            "prepare_copy_forced_to_read_differently",
            "the live stack has no fault injection; docker/storage/tests/test_base_change.py spoils a real copy",
        ),
        (
            "swap_worker_killed_before_and_after_rename",
            "the swap runs on the same lane that lists the descendants, so it cannot be held back from outside, and the rename is one syscall; a failed or lost swap releases the parked rows through its dependent (component/change-handler/tests/test_task_results_base_change.py)",
        ),
    ],
)
def test_base_change_two_phase_swap_needs_more(what, why):
    """The base change cases this stack cannot run, each with the reason."""
    _report(f"base_change_{what}", "base change", "skipped", why)
    pytest.skip(why)


IDENTITY = (
    "cat /etc/machine-id; "
    "cat /etc/ssh/ssh_host_*_key.pub 2>/dev/null | sha256sum | cut -c1-16"
)


def _identity(chain: Chain, did, capture):
    _, status = chain.start(did, capture=capture)
    assert status in ("Started", "WaitingIP"), status
    rc, out = _guest(did, IDENTITY)
    chain.stop(did)
    assert rc == 0, out
    return tuple(out.split())


def _worker_log_since(since):
    p = subprocess.run(
        ["docker", "logs", "--since", since, "isard-storage"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return [
        line
        for line in (p.stdout + p.stderr).splitlines()
        if "generalize-identity of" in line
    ]


def _skip_on_windows(case):
    if WINDOWS:
        reason = (
            "the Linux identity of a template; Windows guests generalize with sysprep"
        )
        _report(case, "identity", "skipped", reason)
        pytest.skip(reason)


def test_identity_of_a_linux_template_is_new(chain: Chain):
    """A template of a Linux desktop gives every derivative its own identity."""
    _skip_on_windows("identity_of_a_linux_template_is_new")
    t0_sha = _sha(chain.t0_path)
    x = chain.desktop(chain.doms["T1"].id, "mx_idx")
    made = [("desktop", x)]
    try:
        before = _identity(chain, x, "identity-X")
        tx = chain.template(x, "mx_idt")
        made.insert(0, ("template", tx))
        ids = {}
        for name in ("DA", "DB"):
            did = chain.desktop(tx, f"mx_id{name.lower()}")
            made.insert(0, ("desktop", did))
            ids[name] = _identity(chain, did, f"identity-{name}")
        distinct = len({before, ids["DA"], ids["DB"]}) == 3 and all(
            len(i) == 2 and i[0].strip() for i in ids.values()
        )
        machine_ids = {before[0], ids["DA"][0], ids["DB"][0]}
        ok = distinct and len(machine_ids) == 3 and _sha(chain.t0_path) == t0_sha
        detail = f"X={before} DA={ids['DA']} DB={ids['DB']}; T0 same={_sha(chain.t0_path) == t0_sha}"
        _report(
            "identity_of_a_linux_template_is_new",
            "identity",
            "pass" if ok else "fail",
            detail,
        )
        assert ok, detail
    finally:
        for kind, did in made:
            _gone(chain, kind, did)


def test_identity_worker_on_a_parent_with_children(chain: Chain):
    """The worker refuses to generalize T1, which D1 and D2 read through."""
    t1 = chain.doms["T1"]
    _discard(chain, t1.storage_id)
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    func, kwargs = WORKER_WRITERS["generalize"](t1.path)
    outcome = {}

    def generalize():
        outcome["status"], outcome["exc"] = _rq_run(func, kwargs)
        outcome["overlay"] = _storage("test", "-e", kwargs["storage_path"])[0] == 0

    try:
        _, problems = _verify(chain, "identity_worker_on_t1", generalize)
    finally:
        _storage("rm", "-f", kwargs["storage_path"])
    refused = outcome["status"] == "failed" and any(
        w in outcome["exc"].lower() for w in REFUSAL_WORDS
    )
    generalized = _worker_log_since(since)
    ok = refused and not outcome["overlay"] and not generalized and not problems
    detail = f"status={outcome['status']}; overlay={outcome['overlay']}; generalized={generalized[:1]}; exc={outcome['exc'][-160:]}; {problems}"
    _report(
        "identity_worker_on_a_parent_with_children",
        "identity",
        "pass" if ok else "fail",
        detail,
    )
    assert ok, detail


def test_discard_in_a_derivative_never_reaches_the_base(chain: Chain):
    """An fstrim inside D1 leaves T1 and the other derivatives as they were."""
    d1 = chain.doms["D1"]

    def trim():
        chain.start(d1.id, capture="discard-D1")
        rc, out = _guest(d1.id, _trim_script())
        chain.stop(d1.id)
        return out

    leaves = [chain.doms["T1"].path, chain.doms["D2"].path]
    witness = Witness(chain, "discard", leaves)
    try:
        out = trim()
        problems = witness.problems()
    finally:
        witness.drop()
    problems += (
        chain.read_marks(d1)
        if chain.start(d1.id)[1] in ("Started", "WaitingIP")
        else ["D1 does not boot"]
    )
    chain.stop(d1.id)
    _report(
        "discard_never_reaches_base",
        "discard",
        "fail" if problems else "pass",
        f"{out[-120:]} {problems}",
    )
    assert not problems, problems


def test_dig_holes_of_a_base_keeps_every_byte(chain: Chain, test_namespace):
    """The API dig of a base whose child was put there by hand reads back the same."""
    synth = _synth(test_namespace)
    bid = os.path.basename(synth.base).split(".")[0]
    cid = os.path.basename(synth.child).split(".")[0]
    row = {
        "type": "qcow2",
        "status": "ready",
        "user_id": "local-default-admin-admin",
    }
    r.table("storage").insert(
        [
            {**row, "id": bid, "directory_path": "/isard/templates", "perms": ["r"]},
            {
                **row,
                "id": cid,
                "parent": bid,
                "directory_path": "/isard/groups",
                "perms": ["r", "w"],
            },
        ]
    ).run(chain.conn)
    detail = {}
    try:
        resp = chain.api_when_idle(
            "PUT", f"/item/storage/{bid}/dig-holes/priority/default?verify=true"
        )
        assert resp.status_code == 200, resp.text
        _task(chain.client, resp.json()["task_id"])
        detail["prepared"] = bool(_pending(chain, bid)[0])
        detail["base untouched"] = not synth.problems()
        d, n = os.path.split(synth.base)
        copy_inode = _inode(f"{d}/.{n}.pending") if detail["prepared"] else None
        resp = chain.api_when_idle("PUT", f"/item/storage/{bid}/base-change/apply")
        assert resp.status_code == 200, resp.text
        _wait_settled(chain, bid)
        detail["swapped"] = _inode(synth.base) == copy_inode
        problems = [
            p for p in synth.problems() if p != "the base file was written or replaced"
        ]
        ok = (
            detail["prepared"]
            and detail["base untouched"]
            and detail["swapped"]
            and not problems
        )
        _report(
            "dig_holes_of_a_base_keeps_bytes",
            "base change (swap)",
            "pass" if ok else "fail",
            f"{detail} {problems}",
        )
        assert ok, (detail, problems)
    finally:
        r.table("storage").get_all(bid, cid).delete().run(chain.conn)
        _drop_synth(synth)


@pytest.mark.parametrize(
    "action,method,path,body",
    [
        ("resize", "PUT", "/item/storage/{sid}/priority/default/increase/1", None),
        (
            "virt_win_reg",
            "PUT",
            "/item/storage/{sid}/virt-win-reg/priority/default",
            {"registry_patch": "Windows Registry Editor Version 5.00\n"},
        ),
        ("recreate", "POST", "/item/storage/{sid}/recreate", {}),
        ("sparsify", "PUT", "/item/storage/{sid}/sparsify/priority/default", None),
        ("disconnect", "PUT", "/item/storage/{sid}/disconnect/priority/default", None),
        ("repair_leaks", "PUT", "/item/storage/{sid}/repair/leaks", None),
    ],
)
def test_api_refuses_a_writer_on_a_base_with_children(
    chain: Chain, action, method, path, body
):
    """Through the API the registry refuses every in-place writer on T1."""
    t1 = chain.doms["T1"]
    if action == "repair_leaks":
        _flag_leak(chain)
    sha, inode = _sha(t1.path), _inode(t1.path)
    resp = chain.api_when_idle(method, path.format(sid=t1.storage_id), body)
    if resp.status_code == 200 and (resp.json() or {}).get("task_id"):
        _task(chain.client, resp.json()["task_id"])
    untouched = _sha(t1.path) == sha and _inode(t1.path) == inode
    if action == "repair_leaks":
        # the two-phase change repairs a base with children on a copy instead
        prepared = bool(_pending(chain, t1.storage_id)[0])
        _discard(chain, t1.storage_id)
        ok = untouched and (_refused(resp) or (resp.status_code == 200 and prepared))
    else:
        prepared = False
        ok = resp.status_code in (400, 403, 428) and untouched
    detail = f"http={resp.status_code} {resp.text[:160]}; base untouched={untouched}; copy prepared={prepared}"
    _report(
        f"api_refuses_{action}",
        "registry (API)",
        "pass" if ok else "fail",
        detail,
    )
    assert ok, detail


USER_ID = os.environ.get("CHAIN_USER_ID", "4e2aec3a-b3ac-5829-a692-51c10e493da8")


def _as_user(chain: Chain, method, path, body=None):
    import requests

    token = chain.api("GET", f"/admin/item/jwt/{USER_ID}").json()["jwt"]
    return requests.request(
        method,
        chain.client._url(f"/api/v4{path}"),
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=120,
    )


def _header_children(path):
    """Every qcow2 under the pools whose header names ``path``'s uuid: what trips the header guard."""
    sid = os.path.basename(path).split(".")[0]
    rc, out = _storage(
        "sh",
        "-c",
        "for f in $(find /isard/groups /isard/templates /isard/storage_pools /isard/volatile "
        "-name '*.qcow2' 2>/dev/null); do qemu-img info -U --output=json \"$f\" 2>/dev/null "
        f'| grep -q \'"backing-filename": "[^"]*{sid}\' && echo "$f"; done',
        timeout=1800,
    )
    return [line for line in out.splitlines() if line.strip()]


@pytest.fixture(scope="module")
def deployment_desktop(chain: Chain):
    resp = chain.api(
        "POST",
        "/item/deployment",
        {
            "name": f"{chain.ns}mx_dep",
            "allowed": {"users": [USER_ID]},
            "create_owner_desktop": False,
            "visible": True,
            "user_permissions": ["recreate"],
            "desktops": [
                {"name": f"{chain.ns}mx_dep", "template_id": chain.doms["T1"].id}
            ],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    dep = resp.json()["id"]
    ids = poll_for(
        lambda: list(
            r.table("domains").get_all(dep, index="tag")["id"].run(chain.conn)
        ),
        accept=lambda x: len(x) >= 1,
        timeout=300,
        interval=3.0,
        message="the deployment created no desktop",
    )
    chain.client.poll_desktop_status(ids[0], want={"Stopped"}, max_wait=300)
    return ids[0]


def _recreate_and_wait(chain: Chain, did):
    before, _ = chain.storage_of(did)
    resp = _as_user(chain, "PUT", f"/item/desktop/{did}/recreate")
    if resp.status_code == 200:
        chain.client.poll_desktop_status(
            did, want={"Stopped", "Failed"}, max_wait=TASK_TIMEOUT
        )
    after, _ = chain.storage_of(did)
    return resp, before, after


def test_recreate_a_deployment_desktop_without_children(
    chain: Chain, deployment_desktop
):
    """A user can recreate a deployment desktop whose disk has no child."""
    _, path = chain.storage_of(deployment_desktop)
    tripping = _header_children(path)
    resp, before, after = _recreate_and_wait(chain, deployment_desktop)
    ok = resp.status_code == 200
    detail = f"http={resp.status_code} {resp.text[:200]}; disk {before[:8]}->{after[:8]}; header children={tripping}"
    _report(
        "recreate_deployment_desktop_without_children",
        "registry (recreate)",
        "pass" if ok else "fail",
        detail,
    )
    assert (
        ok
    ), f"recreate refused on a disk with no child (header guard false positive?): {detail}"


def _junk_beside(path):
    """An unreadable file named like a disk, with no row, in the directory of ``path``."""
    junk = f"{os.path.dirname(path)}/{uuid.uuid4()}.qcow2"
    _ok("sh", "-c", f"head -c 1M /dev/urandom > {junk}")
    return junk


def _virtual_size(path):
    return json.loads(_ok("qemu-img", "info", "-U", "--output=json", path))[
        "virtual-size"
    ]


def _absent_in_time(path):
    try:
        return poll_for(
            lambda: _storage("test", "-e", path)[0] != 0,
            accept=bool,
            timeout=TASK_TIMEOUT,
            interval=3.0,
        )
    except TimeoutError:
        return False


def _task_finished(chain: Chain, resp):
    if resp.status_code != 200:
        return False
    return _task(chain.client, resp.json()["task_id"]).get("status") == "finished"


@pytest.mark.parametrize("action", ["recreate", "resize", "repair", "delete"])
def test_unreadable_junk_in_the_pool_never_blocks_a_desktop_disk(chain: Chain, action):
    """An unreadable file with no row next to a desktop's disk does not stop recreating, resizing, repairing or deleting it."""
    x = Domain("X", chain.desktop(chain.doms["T1"].id, f"mx_junk_{action}"))
    x.storage_id, x.path = chain.storage_of(x.id)
    junk = _junk_beside(x.path)
    try:
        if action == "recreate":
            resp = chain.api_when_idle("PUT", f"/item/desktop/{x.id}/recreate")
            if resp.status_code == 200:
                chain.client.poll_desktop_status(
                    x.id, want={"Stopped", "Failed"}, max_wait=TASK_TIMEOUT
                )
            sid, path = chain.storage_of(x.id)
            done = sid != x.storage_id and _storage("test", "-f", path)[0] == 0
            done = done and chain.kind(x.id) == "desktop"
        elif action == "resize":
            size = _virtual_size(x.path)
            resp = chain.api_when_idle(
                "PUT", f"/item/storage/{x.storage_id}/priority/default/increase/1"
            )
            done = _task_finished(chain, resp)
            done = done and _virtual_size(x.path) == size + (1 << 30)
        elif action == "repair":
            # a check that starts within a minute of the desktop's last access is inconclusive
            r.table("domains").get(x.id).update({"accessed": time.time() - 3600}).run(
                chain.conn
            )
            _flag_leak(chain, x)
            resp = chain.api_when_idle(
                "PUT", f"/item/storage/{x.storage_id}/repair/leaks"
            )
            done = _task_finished(chain, resp)
            done = done and _storage("qemu-img", "check", "-U", "-q", x.path)[0] == 0
        else:
            resp = chain.client.raw(
                "DELETE", f"/api/v4/item/desktop/{x.id}", params={"permanent": "true"}
            )
            done = resp.status_code in (200, 202) and _absent_in_time(x.path)
        detail = f"http={resp.status_code} {resp.text[:200]}; done={done}"
        _report(
            f"junk_does_not_block_desktop_{action}",
            "junk in the pool",
            "pass" if done else "fail",
            detail,
        )
        assert done, f"an unreadable file in the pool stopped {action}: {detail}"
    finally:
        _storage("rm", "-f", junk)
        _gone(chain, "desktop", x.id)
