# SPDX-License-Identifier: AGPL-3.0-or-later

"""Viewers driven against a real guest downloaded from the registry: SPICE
(channel + first image), RDP over the VPN (a FreeRDP login verified in the
guest's xrdp log) and RDP through rdpgw, each with its negative control.
The v3 image adds input per viewer, audio, fsfreeze, a frozen copy, iperf3/echo and ssh.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time

import pytest
from isardvdi_apiv4_client.api.role_admin import (
    admin_downloads_action_id,
    admin_downloads_kind,
)
from isardvdi_apiv4_client.api.role_manager import admin_list_domains
from isardvdi_apiv4_client.api.role_user import (
    delete_desktop,
    edit_desktop,
    force_stop_desktop,
    start_desktop,
)
from isardvdi_apiv4_client.models.admin_downloads_kind_kind import (
    AdminDownloadsKindKind,
)
from isardvdi_apiv4_client.models.admin_list_domains_data import AdminListDomainsData
from isardvdi_apiv4_client.models.admin_list_domains_data_kind import (
    AdminListDomainsDataKind,
)
from isardvdi_apiv4_client.models.desktop_edit_request import DesktopEditRequest
from isardvdi_apiv4_client.models.download_item import DownloadItem
from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs

from .helpers import freerdp, guest_agent, nettools
from .helpers.client import IsardClient
from .helpers.rdp import (
    CLIENT_OFFER,
    PROTOCOL_SSL,
    RdGateway,
    x224_answer,
    x224_request,
)
from .helpers.responses import expect
from .helpers.spice import SpiceError, SpiceInputs, first_display_image, playback_peak
from .helpers.vnc import VncError, WebsockifyVnc

rethinkdb = pytest.importorskip("rethinkdb")
from rethinkdb import r  # noqa: E402

pytestmark = pytest.mark.real

IMAGE_NAME = os.environ.get("E2E_TEST_IMAGE_NAME", "IsardVDI test desktop")
EXPECTED_DISK_BYTES = {
    int(size)
    for size in os.environ.get("E2E_TEST_IMAGE_BYTES", "30801408,29697024").split(",")
}
STORAGE_CONTAINER = os.environ.get("E2E_STORAGE_CONTAINER", "isard-storage")
RDPGW_HOST = os.environ.get("E2E_RDPGW_HOST", "isard-vpn")
RDPGW_PORT = int(os.environ.get("E2E_RDPGW_PORT", "1313"))
WEBSOCKIFY_HOST = os.environ.get("E2E_WEBSOCKIFY_HOST", "isard-websockify")
WEBSOCKIFY_PORT = int(os.environ.get("E2E_WEBSOCKIFY_PORT", "8080"))
# Public test credentials baked into the image (configure.sh); not secrets.
RDP_USER = os.environ.get("E2E_GUEST_USER", "isard")
RDP_PASSWORD = os.environ.get("E2E_GUEST_PASSWORD", "pirineus")

DOWNLOAD_TIMEOUT = 300
NEW_ROW_TIMEOUT = 120
BOOT_TIMEOUT = 180
STOP_TIMEOUT = 180
# Grace before the fixture restarts the desktop to re-publish its guest IP.
GUEST_IP_GRACE = 90
GUEST_IP_TIMEOUT = 150
RDP_READY_TIMEOUT = 180


def _db():
    return r.connect(
        **rethink_connect_kwargs(
            host=os.environ.get("RETHINKDB_HOST", "isard-db"),
            port=int(os.environ.get("RETHINKDB_PORT", "28015")),
            db=os.environ.get("RETHINKDB_DB", "isard"),
        )
    )


def _desktop_ids_named(admin_client: IsardClient, name: str) -> set[str]:
    rows = expect(
        admin_list_domains.sync_detailed(
            client=admin_client.apiv4(),
            body=AdminListDomainsData(kind=AdminListDomainsDataKind.DESKTOP),
        )
    )
    assert isinstance(rows, list)
    return {row.id for row in rows if (row.name or "") == name}


def _registry_entry(admin_client: IsardClient, name: str):
    entries = expect(
        admin_downloads_kind.sync_detailed(
            kind=AdminDownloadsKindKind.DOMAINS, client=admin_client.apiv4()
        )
    )
    assert isinstance(entries, list)
    for entry in entries:
        if (entry.name or "").lower() == name.lower():
            return entry
    return None


@pytest.fixture(scope="module")
def test_image(admin_client: IsardClient, test_namespace: str):
    """Download the test image from the registry; yield its desktop id."""
    # A pre-provisioned desktop (e.g. a pool-imported build not yet on the
    # registry) is driven as-is, skipping the download and the teardown.
    existing = os.environ.get("E2E_TEST_DESKTOP_ID")
    if existing:
        yield existing
        return
    entry = _registry_entry(admin_client, IMAGE_NAME)
    if entry is None:
        pytest.skip(f"{IMAGE_NAME!r} not listed at the downloads registry")
    status = entry.additional_properties.get("status")
    if status and status != "Available":
        pytest.skip(f"{IMAGE_NAME!r} not Available (status={status!r})")

    before = _desktop_ids_named(admin_client, IMAGE_NAME)
    download_id = entry.additional_properties.get("url-isard") or entry.id
    resp = admin_downloads_action_id.sync_detailed(
        action="download",
        kind="domains",
        id=download_id,
        client=admin_client.apiv4(),
        body=DownloadItem(),
    )
    assert resp.status_code in (200, 201, 204), f"download -> {resp.status_code}"

    deadline = time.monotonic() + NEW_ROW_TIMEOUT
    desktop_id = None
    while time.monotonic() < deadline:
        new = _desktop_ids_named(admin_client, IMAGE_NAME) - before
        if new:
            desktop_id = new.pop()
            break
        time.sleep(2)
    assert desktop_id, f"no new {IMAGE_NAME!r} desktop appeared after download"

    edit_desktop.sync_detailed(
        desktop_id=desktop_id,
        client=admin_client.apiv4(),
        body=DesktopEditRequest(
            name=f"{test_namespace}isard_test", description="viewers real-guest"
        ),
    )
    admin_client.poll_desktop_status(
        desktop_id, want={"Stopped"}, max_wait=DOWNLOAD_TIMEOUT
    )
    yield desktop_id

    try:
        force_stop_desktop.sync_detailed(
            desktop_id=desktop_id, client=admin_client.apiv4()
        )
        delete_desktop.sync_detailed(desktop_id=desktop_id, client=admin_client.apiv4())
    except Exception:
        pass


def _wait_guest_ip(desktop_id: str, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    with _db() as conn:
        while time.monotonic() < deadline:
            viewer = (
                r.table("domains").get(desktop_id)["viewer"].default(None).run(conn)
            )
            if viewer and viewer.get("guest_ip"):
                return viewer["guest_ip"]
            time.sleep(2)
    raise TimeoutError(f"desktop {desktop_id} never reported a guest ip")


# states in which apiv4's check_rdp_open lets the rdpgw open a channel
RDP_OPEN_STATES = ("ready", "unverified")


def _wait_rdp_open(desktop_id: str, timeout: float) -> None:
    """Wait until the engine's VPN check marks the guest's RDP reachable.

    The rdpgw owns-desktop gate refuses a channel until ``viewer.rdp.state``
    is open, so the gateway test needs this, not just a listening port."""
    deadline = time.monotonic() + timeout
    with _db() as conn:
        while time.monotonic() < deadline:
            viewer = r.table("domains").get(desktop_id)["viewer"].default({}).run(conn)
            if (viewer.get("rdp") or {}).get("state") in RDP_OPEN_STATES:
                return
            time.sleep(3)
    raise TimeoutError(f"guest {desktop_id} RDP never became reachable")


def _start_until_guest_ip(admin_client: IsardClient, desktop_id: str) -> str:
    # A desktop started right after another was deleted can have its wireguard
    # guest-IP report rejected by apiv4 and never land; one restart re-publishes it.
    for attempt in range(2):
        start_desktop.sync_detailed(desktop_id=desktop_id, client=admin_client.apiv4())
        admin_client.poll_desktop_status(
            desktop_id, want={"Started", "WaitingIP"}, max_wait=BOOT_TIMEOUT
        )
        try:
            grace = GUEST_IP_GRACE if attempt == 0 else GUEST_IP_TIMEOUT
            return _wait_guest_ip(desktop_id, grace)
        except TimeoutError:
            if attempt:
                raise
            force_stop_desktop.sync_detailed(
                desktop_id=desktop_id, client=admin_client.apiv4()
            )
            admin_client.poll_desktop_status(
                desktop_id, want={"Stopped"}, max_wait=STOP_TIMEOUT
            )
    raise TimeoutError(f"desktop {desktop_id} never reported a guest ip")


HYPERVISOR_TUNNEL_TIMEOUT = 60


def _wg0_address(hyper_id: str):
    """The IPv4 on the hypervisor's wg0, or None if the interface/container is gone."""
    out = subprocess.run(
        ["docker", "exec", hyper_id, "ip", "-4", "-o", "addr", "show", "wg0"],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        return None
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out.stdout)
    return match.group(1) if match else None


def _assert_hypervisor_tunnels(timeout: float = HYPERVISOR_TUNNEL_TIMEOUT) -> None:
    """Fail with both addresses if a hypervisor's wg0 differs from its db address or is down."""
    with _db() as conn:
        hypers = list(r.table("hypervisors").pluck("id", "vpn").run(conn))
    for hyper in hypers:
        if not ((hyper.get("vpn") or {}).get("wireguard") or {}).get("Address"):
            continue
        hyper_id = hyper["id"]
        deadline = time.monotonic() + timeout
        wg0 = db_addr = status = None
        while time.monotonic() < deadline:
            with _db() as conn:
                vpn = (r.table("hypervisors").get(hyper_id).run(conn) or {}).get(
                    "vpn"
                ) or {}
            db_addr = ((vpn.get("wireguard") or {}).get("Address") or "").split("/")[0]
            status = vpn.get("tunnel_status")
            wg0 = _wg0_address(hyper_id)
            if wg0 and wg0 == db_addr and status == "connected":
                break
            time.sleep(3)
        else:
            raise AssertionError(
                f"hypervisor {hyper_id} tunnel down: wg0={wg0}, db={db_addr}, "
                f"tunnel_status={status!r}"
            )


@pytest.fixture(scope="module")
def started(admin_client: IsardClient, test_image: str):
    """Start the downloaded desktop and wait until it serves its viewers."""
    _assert_hypervisor_tunnels()
    guest_ip = _start_until_guest_ip(admin_client, test_image)
    _wait_rdp_open(test_image, RDP_READY_TIMEOUT)
    with _db() as conn:
        viewer = r.table("domains").get(test_image)["viewer"].run(conn)
    yield {"id": test_image, "guest_ip": guest_ip, "viewer": viewer}
    try:
        guest_agent.run(test_image, f"pkill -u {RDP_USER} 2>/dev/null || true")
    except Exception:
        pass
    force_stop_desktop.sync_detailed(desktop_id=test_image, client=admin_client.apiv4())


@pytest.fixture(scope="module")
def freerdp_image():
    freerdp.ensure_image()


def _spice_target(started) -> tuple[str, int]:
    viewer = started["viewer"]
    return viewer["proxy_hyper_host"], int(viewer["base_port"])


def _current_ticket(desktop_id: str) -> str:
    with _db() as conn:
        return r.table("domains").get(desktop_id)["viewer"]["passwd"].run(conn)


@pytest.mark.slow
def test_downloaded_disk_has_the_expected_size(test_image: str):
    with _db() as conn:
        disks = (
            r.table("domains")
            .get(test_image)["create_dict"]["hardware"]["disks"]
            .run(conn)
        )
        storage_id = disks[0]["storage_id"]
        directory = r.table("storage").get(storage_id)["directory_path"].run(conn)
    path = f"{directory.rstrip('/')}/{storage_id}.qcow2"
    out = subprocess.run(
        ["docker", "exec", STORAGE_CONTAINER, "stat", "-c", "%s", path],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert out.returncode == 0, f"stat {path} -> {out.stderr.strip()}"
    assert int(out.stdout.strip()) in EXPECTED_DISK_BYTES


@pytest.mark.slow
def test_spice_channel_opens_and_shows_the_first_image(started):
    host, port = _spice_target(started)
    message = first_display_image(host, port, _current_ticket(started["id"]))
    assert message, "no first display image message returned"


@pytest.mark.slow
def test_spice_rejects_a_wrong_ticket(started):
    host, port = _spice_target(started)
    with pytest.raises(SpiceError):
        first_display_image(host, port, "not-the-ticket")


@pytest.mark.slow
def test_rdp_through_the_gateway_reaches_the_guest(admin_client, started):
    resp = admin_client.raw(
        "GET", f"/api/v4/item/desktop/{started['id']}/get-viewer/file-rdpgw"
    )
    assert resp.status_code == 200, resp.text[:300]
    token = re.search(r"^gatewayaccesstoken:s:(.+)$", resp.json()["content"], re.M)
    assert token, "no gateway token in the .rdp file"
    gateway = RdGateway(RDPGW_HOST, RDPGW_PORT)
    try:
        gateway.open_channel(token.group(1).strip(), started["guest_ip"])
        answer = gateway.rdp_exchange(x224_request(CLIENT_OFFER))
    finally:
        gateway.close()
    assert x224_answer(answer) == ("selected", PROTOCOL_SSL)


@pytest.mark.slow
def test_rdp_over_the_vpn_logs_in_and_starts_a_session(started, freerdp_image):
    _, before, _ = guest_agent.run(started["id"], "wc -l < /var/log/xrdp-sesman.log")
    freerdp.attempt_login(started["guest_ip"], RDP_USER, RDP_PASSWORD, hold=15)
    _, new_lines, _ = guest_agent.run(
        started["id"], f"tail -n +{int(before) + 1} /var/log/xrdp-sesman.log"
    )
    assert f"Access permitted for user: {RDP_USER}" in new_lines, new_lines
    assert "Starting X server on display" in new_lines, new_lines


@pytest.mark.slow
def test_rdp_over_the_vpn_rejects_a_wrong_password(started, freerdp_image):
    _, before, _ = guest_agent.run(started["id"], "wc -l < /var/log/xrdp-sesman.log")
    freerdp.attempt_login(
        started["guest_ip"], RDP_USER, f"wrong-{os.urandom(4).hex()}", hold=10
    )
    _, new_lines, _ = guest_agent.run(
        started["id"], f"tail -n +{int(before) + 1} /var/log/xrdp-sesman.log"
    )
    assert "AUTHFAIL" in new_lines, new_lines
    assert f"Access permitted for user: {RDP_USER}" not in new_lines, new_lines


# ----------------------------------------------------------------- v3 guest --
INPUT_LOG = "/run/isard/input.log"
NOTIFY_LOG = "/run/isard/notify.log"
INPUT_SETTLE = 4
KEYCODE_A = 38  # X keycode of the 'a' key (evdev 30 + 8)
COPY_PATH = "/tmp/isard-it-consistent-copy.qcow2"


@pytest.fixture(scope="module")
def guest_v3(started):
    """The started guest, or a skip when it is not the v3 test image."""
    code, out, _ = guest_agent.run(started["id"], "cat /etc/isard/version")
    version = out.strip()
    if code != 0 or not version.startswith("v") or int(version[1:] or 0) < 3:
        pytest.skip(f"guest is not the v3 test image (version {version!r})")
    return started


def _input_log_lines(desktop_id: str) -> int:
    _, out, _ = guest_agent.run(desktop_id, f"wc -l < {INPUT_LOG}")
    return int(out.strip() or 0)


def _input_events_since(desktop_id: str, line: int) -> list[str]:
    time.sleep(INPUT_SETTLE)
    _, out, _ = guest_agent.run(desktop_id, f"tail -n +{line + 1} {INPUT_LOG}")
    return [entry for entry in out.splitlines() if " Raw" in entry]


def _has(events: list[str], kind: str, detail: int, console: bool = True) -> bool:
    for entry in events:
        on_console = " disp=:0 " in entry
        if f" {kind} detail={detail} " in entry and on_console == console:
            return True
    return False


def _virsh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "exec", guest_agent.HYPER_CONTAINER, "virsh", *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def _agent(desktop_id: str, command: str) -> dict:
    out = _virsh("qemu-agent-command", desktop_id, command)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["return"]


@pytest.mark.slow
def test_send_key_control_reaches_the_console_session(guest_v3):
    """The viewer-free control: a hypervisor key reaches the kernel (evtest) and Xorg."""
    desktop = guest_v3["id"]
    before = _input_log_lines(desktop)
    code, _, err = guest_agent.run(
        desktop,
        "dev=/dev/input/$(awk '/^N: Name=\"AT Translated/ { k = 1 } k && /^H: / "
        "{ for (i = 2; i <= NF; i++) if ($i ~ /^event/) { print $i; exit } }' "
        "/proc/bus/input/devices); "
        "(timeout 6 evtest $dev > /tmp/evtest.out 2>&1 &); sleep 1",
    )
    assert code == 0, err
    assert _virsh("send-key", desktop, "KEY_A").returncode == 0
    events = _input_events_since(desktop, before)
    time.sleep(2)
    _, kernel, _ = guest_agent.run(desktop, "cat /tmp/evtest.out")
    assert "code 30 (KEY_A), value 1" in kernel, kernel
    assert _has(events, "RawKeyPress", KEYCODE_A), events


@pytest.mark.slow
def test_spice_input_reaches_the_console_session(guest_v3):
    desktop = guest_v3["id"]
    before = _input_log_lines(desktop)
    host, port = _spice_target(guest_v3)
    session = SpiceInputs(host, port, _current_ticket(desktop))
    try:
        session.click(100, 100)
        session.type_text("a")
    finally:
        session.close()
    events = _input_events_since(desktop, before)
    assert _has(events, "RawKeyPress", KEYCODE_A), events
    assert _has(events, "RawButtonPress", 1), events


def _novnc(admin_client, started, session_token=None) -> WebsockifyVnc:
    values = admin_client.raw(
        "GET", f"/api/v4/item/desktop/{started['id']}/get-viewer/browser-vnc"
    ).json()["values"]
    return WebsockifyVnc(
        WEBSOCKIFY_HOST,
        WEBSOCKIFY_PORT,
        values["vmHost"],
        int(values["vmPort"]),
        session_token or admin_client.token,
        values["token"],
        video_host=started["viewer"]["proxy_video"],
    )


@pytest.mark.slow
def test_novnc_input_reaches_the_console_session(admin_client, guest_v3):
    desktop = guest_v3["id"]
    before = _input_log_lines(desktop)
    session = _novnc(admin_client, guest_v3)
    try:
        session.click(100, 100)
        session.type_text("a")
    finally:
        session.close()
    events = _input_events_since(desktop, before)
    assert _has(events, "RawKeyPress", KEYCODE_A), events
    assert _has(events, "RawButtonPress", 1), events


@pytest.mark.slow
def test_novnc_rejects_a_foreign_session_token(admin_client, guest_v3):
    with pytest.raises(VncError):
        _novnc(admin_client, guest_v3, session_token="not-a-session").close()


@pytest.mark.slow
def test_rdp_input_reaches_the_rdp_session(guest_v3, freerdp_image):
    desktop = guest_v3["id"]
    before = _input_log_lines(desktop)
    try:
        freerdp.type_in_session(guest_v3["guest_ip"], RDP_USER, RDP_PASSWORD, "a")
        events = _input_events_since(desktop, before)
    finally:
        guest_agent.run(desktop, f"pkill -u {RDP_USER} 2>/dev/null || true")
    assert _has(events, "RawKeyPress", KEYCODE_A, console=False), events
    assert _has(events, "RawButtonPress", 1, console=False), events


@pytest.mark.slow
def test_fsfreeze_freezes_and_thaws_the_data_partition(guest_v3):
    desktop = guest_v3["id"]
    code, mounts, _ = guest_agent.run(desktop, "grep ' /data ext4 ' /proc/mounts")
    assert code == 0, "the v3 guest has no ext4 /data"
    try:
        frozen = _agent(desktop, '{"execute":"guest-fsfreeze-freeze"}')
        assert frozen >= 1
        status = _agent(desktop, '{"execute":"guest-fsfreeze-status"}')
        assert status == "frozen"
    finally:
        _agent(desktop, '{"execute":"guest-fsfreeze-thaw"}')
    assert _agent(desktop, '{"execute":"guest-fsfreeze-status"}') == "thawed"


def _backup_xml(target: str, path: str) -> str:
    return (
        f"<domainbackup><disks><disk name='{target}' backup='yes' type='file'>"
        f"<driver type='qcow2'/><target file='{path}'/></disk></disks></domainbackup>"
    )


def _wait_backup(desktop_id: str, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if re.search(r"Job type:\s+None", _virsh("domjobinfo", desktop_id).stdout):
            return
        time.sleep(1)
    raise TimeoutError("backup job did not finish")


@pytest.mark.slow
def test_frozen_point_in_time_copy_keeps_every_written_file(guest_v3):
    """Files written in the guest all verify on a frozen backup-begin copy attached back to it."""
    desktop = guest_v3["id"]
    code, out, _ = guest_agent.run(
        desktop, "isard-writer clean >/dev/null; isard-writer write 20 64", wait=60
    )
    assert code == 0 and "written=20" in out, out
    target = _virsh("domblklist", desktop).stdout.split("\n")[2].split()[0]
    _virsh("qemu-agent-command", desktop, '{"execute":"guest-ping"}')
    subprocess.run(
        ["docker", "exec", guest_agent.HYPER_CONTAINER, "rm", "-f", COPY_PATH],
        timeout=30,
    )
    xml = "/tmp/isard-it-backup.xml"
    subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            guest_agent.HYPER_CONTAINER,
            "sh",
            "-c",
            f"cat > {xml}",
        ],
        input=_backup_xml(target, COPY_PATH),
        text=True,
        check=True,
        timeout=30,
    )
    assert _virsh("domfsfreeze", desktop).returncode == 0
    try:
        begun = _virsh("backup-begin", desktop, xml)
    finally:
        _virsh("domfsthaw", desktop)
    assert begun.returncode == 0, begun.stderr
    try:
        _wait_backup(desktop)
    except TimeoutError:
        _virsh("domjobabort", desktop)
        raise
    attached = _virsh(
        "attach-disk", desktop, COPY_PATH, "vdz", "--driver", "qemu",
        "--subdriver", "qcow2", "--targetbus", "virtio", "--live",
    )  # fmt: skip
    assert attached.returncode == 0, attached.stderr
    try:
        code, out, _ = guest_agent.run(
            desktop,
            "for i in $(seq 20); do [ -b /dev/vdb4 ] && break; sleep 1; done; "
            "mkdir -p /tmp/copy && mount -t ext4 /dev/vdb4 /tmp/copy && "
            "isard-writer verify /tmp/copy/writer; echo tampered >> /tmp/copy/writer/f000001; "
            "isard-writer verify /tmp/copy/writer; umount /tmp/copy",
            wait=60,
        )
        good, tampered = (out.splitlines() + ["", ""])[:2]
        assert good.startswith("total=20 good=20 "), out
        # control: the checker does see a damaged file
        assert tampered.startswith("total=20 good=19 bad=1 "), out
    finally:
        _virsh("detach-disk", desktop, "vdz", "--live")
        subprocess.run(
            ["docker", "exec", guest_agent.HYPER_CONTAINER, "rm", "-f", COPY_PATH, xml],
            timeout=30,
        )


@pytest.fixture(scope="module")
def tools():
    box = nettools.NetTools()
    yield box
    box.close()


@pytest.mark.slow
def test_guest_listens_only_on_rdp_at_boot(guest_v3):
    _, out, _ = guest_agent.run(guest_v3["id"], "netstat -lntu | tail -n +3")
    ports = {line.split()[3].rsplit(":", 1)[1] for line in out.splitlines()}
    assert ports <= {"3389", "3350"}, out


@pytest.mark.slow
def test_iperf3_and_echo_answer_from_the_vpn_on_demand(guest_v3, tools):
    desktop, ip = guest_v3["id"], guest_v3["guest_ip"]
    refused = tools.sh(f"iperf3 -c {ip} -t 1 -J", timeout=30)
    assert refused.returncode != 0, "iperf3 answered before isard-netsvc started"
    code, out, _ = guest_agent.run(desktop, "isard-netsvc start 120")
    assert code == 0 and ":5201" in out, out
    try:
        run = tools.sh(f"iperf3 -c {ip} -t 3 -J", timeout=60)
        assert run.returncode == 0, run.stderr
        bps = json.loads(run.stdout)["end"]["sum_received"]["bits_per_second"]
        assert bps > 1_000_000, bps
        tcp = tools.sh(f"echo isard-echo | nc -w 3 {ip} 7", timeout=30)
        assert "isard-echo" in tcp.stdout, tcp
        udp = tools.sh(f"echo isard-echo | nc -u -w 3 {ip} 7", timeout=30)
        assert "isard-echo" in udp.stdout, udp
    finally:
        guest_agent.run(desktop, "isard-netsvc stop")


DIAG_PORT = 5202
NETSVC_TCP_PORTS = (7, 5201, DIAG_PORT)
PORT_WAIT = 30


def _tcp_open(tools, ip: str, port: int) -> bool:
    return tools.sh(f"nc -z -w 3 {ip} {port}", timeout=30).returncode == 0


def _ports_until(tools, ip: str, ports, want_open: bool, timeout=PORT_WAIT) -> dict:
    """Poll until every port is open (or closed) from the VPN; return the last state."""
    deadline = time.monotonic() + timeout
    while True:
        state = {port: _tcp_open(tools, ip, port) for port in ports}
        if all(v == want_open for v in state.values()) or time.monotonic() > deadline:
            return state
        time.sleep(2)


@pytest.mark.slow
def test_diag_port_serves_isard_diag_over_the_vpn_on_demand(guest_v3, tools):
    """isard-check reads the guest's diagnosis over the VPN, without the agent or the hypervisor."""
    desktop, ip = guest_v3["id"], guest_v3["guest_ip"]
    assert not _tcp_open(tools, ip, DIAG_PORT), "5202 open before isard-netsvc started"
    try:
        code, out, _ = guest_agent.run(desktop, "isard-netsvc start 120")
        assert code == 0 and f":{DIAG_PORT}" in out, out
        for _ in range(2):  # every connection gets a full run, then it is closed
            read = tools.sh(f"nc -w 10 {ip} {DIAG_PORT} </dev/null", timeout=60)
            assert "== isard-diag" in read.stdout, read
            assert "== nics" in read.stdout, read
            assert ip in read.stdout.split("== nics")[1], read.stdout
    finally:
        guest_agent.run(desktop, "isard-netsvc stop")
    closed = _ports_until(tools, ip, (DIAG_PORT,), want_open=False)
    assert closed == {DIAG_PORT: False}, "5202 still open after isard-netsvc stop"


@pytest.mark.slow
def test_console_starts_netsvc_over_spice_and_stops_it_over_novnc(
    admin_client, guest_v3, tools
):
    """tty1 is root: typed on the console, isard-netsvc opens the privileged echo port too."""
    desktop, ip = guest_v3["id"], guest_v3["guest_ip"]
    before = _ports_until(tools, ip, NETSVC_TCP_PORTS, want_open=False, timeout=0)
    assert not any(before.values()), f"open before the console typed anything: {before}"
    host, port = _spice_target(guest_v3)
    try:
        spice = SpiceInputs(host, port, _current_ticket(desktop))
        try:
            spice.click(100, 100)  # pointer over the xterm: focus follows it (no WM)
            # the leading Return runs whatever earlier input tests left on the line
            spice.type_text("\nisard-netsvc start 120\n")
        finally:
            spice.close()
        opened = _ports_until(tools, ip, NETSVC_TCP_PORTS, want_open=True)
        assert all(opened.values()), f"SPICE console start left ports closed: {opened}"

        novnc = _novnc(admin_client, guest_v3)
        try:
            novnc.click(100, 100)
            novnc.type_text("\nisard-netsvc stop\n")
        finally:
            novnc.close()
        closed = _ports_until(tools, ip, NETSVC_TCP_PORTS, want_open=False)
        assert not any(closed.values()), f"noVNC console stop left ports open: {closed}"
    finally:
        guest_agent.run(desktop, "isard-netsvc stop")


@pytest.mark.slow
def test_dropbear_takes_a_temporary_key_and_refuses_others(guest_v3, tools):
    desktop, ip = guest_v3["id"], guest_v3["guest_ip"]
    keygen = tools.sh(
        "for k in good bad; do ssh-keygen -q -t ed25519 -N '' -f /tmp/$k; done; "
        "cat /tmp/good.pub"
    )
    assert keygen.returncode == 0, keygen.stderr
    pubkey = keygen.stdout.strip()
    code, _, err = guest_agent.run(
        desktop,
        f"install -d -m 700 -o isard -g isard /home/isard/.ssh && "
        f"echo '{pubkey}' > /home/isard/.ssh/authorized_keys && "
        "chown isard:isard /home/isard/.ssh/authorized_keys && "
        "chmod 600 /home/isard/.ssh/authorized_keys && rc-service dropbear start",
        wait=40,
    )
    assert code == 0, err
    opts = (
        "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes"
    )
    try:
        good = tools.sh(f"ssh {opts} -i /tmp/good isard@{ip} cat /etc/isard/version")
        assert good.returncode == 0 and good.stdout.strip().startswith("v"), good
        bad = tools.sh(f"ssh {opts} -i /tmp/bad isard@{ip} true")
        assert bad.returncode != 0, "dropbear accepted a key it was never given"
        root = tools.sh(f"ssh {opts} -i /tmp/good root@{ip} true")
        assert root.returncode != 0, "dropbear let root in"
    finally:
        guest_agent.run(
            desktop, "rc-service dropbear stop; rm -rf /home/isard/.ssh", wait=40
        )
        tools.sh("rm -f /tmp/good /tmp/good.pub /tmp/bad /tmp/bad.pub")


@pytest.mark.slow
def test_isard_diag_reports_input_network_and_agent(guest_v3):
    code, out, _ = guest_agent.run(guest_v3["id"], "isard-diag")
    assert code == 0, out
    assert "udev: running" in out, out
    assert "QEMU QEMU USB Tablet" in out.split("== input devices (X :0)")[1], out
    assert "agent: running" in out, out
    assert guest_v3["guest_ip"] in out, out


@pytest.mark.slow
def test_notify_send_runs_as_the_session_user_through_runuser(guest_v3):
    desktop = guest_v3["id"]
    _, before, _ = guest_agent.run(desktop, f"wc -l < {NOTIFY_LOG}")
    code, _, err = guest_agent.run(
        desktop,
        "runuser -l isard -c 'notify-send -a IsardVDI -u CRITICAL title message'",
    )
    assert code == 0, err
    _, new, _ = guest_agent.run(desktop, f"tail -n +{int(before) + 1} {NOTIFY_LOG}")
    assert "user=isard" in new and "-a IsardVDI -u CRITICAL title message" in new, new


SILENCE_PEAK = 64  # |S16| below this is silence
TONE_PEAK = 4000  # isard-tone plays a +-8192 square wave


@pytest.mark.slow
def test_spice_playback_carries_the_guest_tone_and_silence_without_it(guest_v3):
    desktop = guest_v3["id"]
    host, port = _spice_target(guest_v3)
    ticket = _current_ticket(desktop)
    _, quiet_peak = playback_peak(host, port, ticket, 4)
    assert quiet_peak < SILENCE_PEAK, f"audio without isard-tone (peak {quiet_peak})"

    def tone():
        time.sleep(1)
        guest_agent.run(desktop, "isard-tone 3", wait=40)

    player = threading.Thread(target=tone)
    player.start()
    try:
        total, peak = playback_peak(host, port, ticket, 8)
    finally:
        player.join()
    assert total > 48000 * 4, f"only {total} PCM bytes reached the SPICE client"
    assert peak > TONE_PEAK, f"tone too quiet at the client (peak {peak})"
    _, log, _ = guest_agent.run(desktop, "tail -n 2 /run/isard/audio.log")
    assert "end rc=0" in log, log
