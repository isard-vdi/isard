# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sending an in-desktop notification whose text the guest code page cannot hold."""

import base64
from unittest.mock import MagicMock

import pytest

from engine.services.lib import qmp

MESSAGE = "Desktop 'Ubuntu 🚀' stops at 10:15 · àéç ŁŻ"


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def _script(cmd):
    return base64.b64decode(cmd["arguments"]["input-data"])


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(
        qmp.QMP, "exec_commands", lambda domain, desktop_id, cmds: calls.append(cmds)
    )
    return calls


@pytest.mark.parametrize("encoding", ["cp850", "cp1252", "utf-8"])
def test_text_outside_the_code_page_still_sends(monkeypatch, sent, encoding):
    monkeypatch.setattr(qmp.QMP, "get_encoding", lambda domain, desktop_id: encoding)

    qmp.Notifier.notify_desktop(MagicMock(), _b64(MESSAGE))

    assert len(sent) == 1
    linux, windows = sent[0]
    assert _script(windows).decode(encoding)
    assert _script(linux).decode(encoding)


def test_code_page_keeps_the_characters_it_has(monkeypatch, sent):
    monkeypatch.setattr(qmp.QMP, "get_encoding", lambda domain, desktop_id: "cp850")

    qmp.Notifier.notify_desktop(MagicMock(), _b64("café à"))

    windows = _script(sent[0][1]).decode("cp850")
    assert "^à" in windows


def test_code_page_is_read_once(monkeypatch, sent):
    reads = []

    def get_encoding(domain, desktop_id):
        reads.append(desktop_id)
        return "cp850"

    monkeypatch.setattr(qmp.QMP, "get_encoding", get_encoding)

    qmp.Notifier.notify_desktop(MagicMock(), _b64(MESSAGE))

    assert len(reads) == 1


def test_failure_building_the_commands_is_logged_not_raised(monkeypatch, sent):
    def get_encoding(domain, desktop_id):
        raise RuntimeError("agent gone")

    monkeypatch.setattr(qmp.QMP, "get_encoding", get_encoding)

    qmp.Notifier.notify_desktop(MagicMock(), _b64(MESSAGE))

    assert sent == []
