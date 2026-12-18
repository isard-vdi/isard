# SPDX-License-Identifier: AGPL-3.0-or-later

"""A download connects only to addresses it has validated, hop by hop."""

import io
import os
import socket
from unittest.mock import patch

import pytest
from isardvdi_common.helpers import url_validation


class _FakeProc:
    def __init__(self, written=b"200 ", returncode=0):
        self.returncode = returncode
        self.pid = 2**30
        self.stderr = io.BytesIO(b"")
        self.stdout = io.BytesIO(written)
        self.stdin = io.BytesIO()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


class _FakeWatcher:
    cancelled = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeJob:
    id = "job-1"
    timeout = 300
    func_name = "task.download_url"
    origin = "default"
    connection = object()

    def __init__(self):
        self.meta = {}

    def save_meta(self):
        pass


def _wire(monkeypatch, task, procs):
    commands = []

    def popen(cmd, **kwargs):
        commands.append(cmd)
        return procs.pop(0)

    monkeypatch.setattr(task, "get_current_job", lambda: _FakeJob())
    monkeypatch.setattr(task, "Popen", popen)
    monkeypatch.setattr(
        task, "TaskCancelWatcher", lambda job_id, initial_check=None: _FakeWatcher()
    )
    monkeypatch.setattr(task, "_publish_task_event", lambda *a, **k: None)
    monkeypatch.setattr(task, "_give_back_downloaded_zeros", lambda path: None)
    return commands


def _run(task, dest, url="https://downloads.example/file.iso", headers=None):
    return task._run_curl_download(
        url=url,
        dest_path=dest,
        headers=headers or [],
        insecure_ssl=True,
        google_drive_cookie=None,
        flush_progress=lambda p: None,
        is_aborting=lambda: False,
    )


def _dest(tmp_path):
    f = tmp_path / "media" / "download.iso"
    f.parent.mkdir()
    f.write_bytes(b"\x00" * 16)
    return str(f)


def _resolving_to(monkeypatch, task, addresses):
    monkeypatch.setattr(
        task, "resolve_public_address", url_validation.resolve_public_address
    )

    def getaddrinfo(host, port, *a, **k):
        found = addresses[host]
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port),
            )
            for ip in ([found] if isinstance(found, str) else found)
        ]

    return patch.object(socket, "getaddrinfo", getaddrinfo)


def _pinned(cmd):
    return cmd[cmd.index("--connect-to") + 1], cmd[cmd.index("--resolve") + 1]


def test_curl_connects_to_the_validated_address_and_follows_nothing(
    monkeypatch, tmp_path
):
    from isardvdi_storage import task

    commands = _wire(monkeypatch, task, [_FakeProc()])
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        assert _run(task, _dest(tmp_path)) is True
    cmd = commands[0]
    assert "-L" not in cmd
    assert cmd[cmd.index("--max-redirs") + 1] == "0"
    assert _pinned(cmd) == ("::pinned.invalid:443", "pinned.invalid:443:8.8.4.4")
    assert cmd[-1] == "https://downloads.example/file.iso"


@pytest.mark.parametrize("internal", ["100.127.0.20", "10.0.0.5", "127.0.0.1"])
def test_a_host_resolving_to_an_internal_address_is_never_contacted(
    monkeypatch, tmp_path, internal
):
    from isardvdi_storage import task

    commands = _wire(monkeypatch, task, [_FakeProc()])
    with _resolving_to(monkeypatch, task, {"downloads.example": internal}):
        with pytest.raises(task.DownloadError, match="not resolve to a public") as exc:
            _run(task, _dest(tmp_path))
    assert commands == []
    assert internal not in exc.value.stderr


def test_a_redirect_into_an_internal_address_is_refused(monkeypatch, tmp_path):
    from isardvdi_storage import task

    dest = _dest(tmp_path)
    commands = _wire(
        monkeypatch, task, [_FakeProc(b"302 https://internal.example/secret")]
    )
    addresses = {"downloads.example": "8.8.4.4", "internal.example": "100.127.0.20"}
    with _resolving_to(monkeypatch, task, addresses):
        with pytest.raises(task.DownloadError, match="not resolve to a public") as exc:
            _run(task, dest)
    assert "100.127.0.20" not in exc.value.stderr
    assert len(commands) == 1
    assert not os.path.exists(dest)


def test_a_public_redirect_is_followed_from_its_own_validated_address(
    monkeypatch, tmp_path
):
    from isardvdi_storage import task

    commands = _wire(
        monkeypatch,
        task,
        [_FakeProc(b"302 https://mirror.example/file.iso"), _FakeProc(b"200 ")],
    )
    addresses = {"downloads.example": "8.8.4.4", "mirror.example": "1.1.1.1"}
    with _resolving_to(monkeypatch, task, addresses):
        assert _run(task, _dest(tmp_path)) is True
    second = commands[1]
    assert _pinned(second) == ("::pinned.invalid:443", "pinned.invalid:443:1.1.1.1")
    assert second[-1] == "https://mirror.example/file.iso"


def test_too_many_redirects_fail(monkeypatch, tmp_path):
    from isardvdi_storage import task

    procs = [_FakeProc(b"302 https://downloads.example/again") for _ in range(6)]
    _wire(monkeypatch, task, procs)
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        with pytest.raises(task.DownloadError, match="too many redirects"):
            _run(task, _dest(tmp_path))


def test_custom_headers_do_not_follow_a_redirect_to_another_host(monkeypatch, tmp_path):
    from isardvdi_storage import task

    commands = _wire(
        monkeypatch,
        task,
        [_FakeProc(b"302 https://mirror.example/file.iso"), _FakeProc(b"200 ")],
    )
    addresses = {"downloads.example": "8.8.4.4", "mirror.example": "1.1.1.1"}
    with _resolving_to(monkeypatch, task, addresses):
        _run(task, _dest(tmp_path), headers=["Authorization: Bearer x"])
    assert "-K" in commands[0]
    assert "-K" not in commands[1]


@pytest.mark.parametrize(
    "location",
    ["http://downloads.example/file.iso", "https://downloads.example:8443/file.iso"],
)
def test_custom_headers_do_not_follow_a_change_of_scheme_or_port(
    monkeypatch, tmp_path, location
):
    from isardvdi_storage import task

    commands = _wire(
        monkeypatch,
        task,
        [_FakeProc(b"302 " + location.encode()), _FakeProc(b"200 ")],
    )
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        _run(task, _dest(tmp_path), headers=["Authorization: Bearer x"])
    assert "-K" in commands[0]
    assert "-K" not in commands[1]


def test_every_validated_address_is_offered_to_curl(monkeypatch, tmp_path):
    from isardvdi_storage import task

    commands = _wire(monkeypatch, task, [_FakeProc()])
    addresses = {"downloads.example": ["2001:4860:4860::8888", "8.8.4.4", "8.8.8.8"]}
    with _resolving_to(monkeypatch, task, addresses):
        _run(task, _dest(tmp_path), url="https://downloads.example:8443/file.iso")
    assert _pinned(commands[0]) == (
        "::pinned.invalid:8443",
        "pinned.invalid:8443:[2001:4860:4860::8888],8.8.4.4,8.8.8.8",
    )


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_redirects_share_one_deadline(monkeypatch, tmp_path):
    from isardvdi_storage import task

    clock = _Clock()
    monkeypatch.setattr(task, "time", clock)
    procs = [_FakeProc(b"302 https://downloads.example/again"), _FakeProc(b"200 ")]
    commands = _wire(monkeypatch, task, procs)
    popen = task.Popen

    def slow_popen(cmd, **kwargs):
        process = popen(cmd, **kwargs)
        clock.now += 200
        return process

    monkeypatch.setattr(task, "Popen", slow_popen)
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        _run(task, _dest(tmp_path))
    max_times = [cmd[cmd.index("--max-time") + 1] for cmd in commands]
    assert max_times == ["270", "70"]


def test_no_hop_starts_after_the_deadline(monkeypatch, tmp_path):
    from isardvdi_storage import task

    clock = _Clock()
    monkeypatch.setattr(task, "time", clock)
    commands = _wire(
        monkeypatch, task, [_FakeProc(b"302 https://downloads.example/again")]
    )
    popen = task.Popen

    def slow_popen(cmd, **kwargs):
        process = popen(cmd, **kwargs)
        clock.now += 300
        return process

    monkeypatch.setattr(task, "Popen", slow_popen)
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        with pytest.raises(task.DownloadError) as exc:
            _run(task, _dest(tmp_path))
    assert exc.value.returncode == 28
    assert len(commands) == 1


class _StuckProc(_FakeProc):
    def poll(self):
        return None


class _JobTimesOut:
    def readline(self):
        raise TimeoutError("the job timed out")


def test_curl_is_killed_when_the_hop_is_interrupted(monkeypatch, tmp_path):
    from isardvdi_storage import task

    proc = _StuckProc()
    proc.stderr = _JobTimesOut()
    _wire(monkeypatch, task, [proc])
    killed = []
    monkeypatch.setattr(task.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(task.os, "killpg", lambda pgid, sig: killed.append(sig))
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        with pytest.raises(TimeoutError):
            _run(task, _dest(tmp_path))
    assert killed == [task.signal.SIGKILL]


@pytest.mark.parametrize(
    "location", [b"https://downloads.example:99999/x.iso", b"http://[::1/x.iso"]
)
def test_an_unparsable_redirect_is_a_download_error(monkeypatch, tmp_path, location):
    from isardvdi_storage import task

    _wire(monkeypatch, task, [_FakeProc(b"302 " + location)])
    with _resolving_to(monkeypatch, task, {"downloads.example": "8.8.4.4"}):
        with pytest.raises(task.DownloadError):
            _run(task, _dest(tmp_path))
