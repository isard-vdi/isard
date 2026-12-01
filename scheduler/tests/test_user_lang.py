# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pin ``desktop_messages.saved_lang`` — the reader-backed saved-language lookup
extracted from ``actions._user_lang`` so it can be unit-tested without the live
rdb/app that ``actions.py`` opens at import time.

Behaviours pinned (only ever seen live before, in INFORME-VERIFICA-6/7 and
INFORME-IMPLEMENTA-2/3):

* a read that raises (a closed/broken connection, or a missing user whose row
  comes back as ``None`` so ``.get`` raises) -> ``None``, nothing propagates,
  and exactly one WARNING carrying the user id and the traceback;
* a user with no saved language -> ``None`` with no warning;
* a user with a saved language -> that language;
* chaining a failed read into ``format_message`` yields the English text.
"""

import importlib
import logging
from pathlib import Path

import pytest

# The warning texts now live in the Vue 3 locale files; the CI unit job has the
# whole tree, so the chained check reads them from there as the image reads
# ``/locales``.
_FRONTEND_LOCALES = (
    Path(__file__).resolve().parents[2] / "component" / "frontend" / "src" / "locales"
)


def _desktop_messages():
    return importlib.import_module("scheduler.lib.desktop_messages")


class _ReadError(Exception):
    """Stand-in for a driver/connection failure raised while reading the row."""


def _raises(exc):
    """A no-argument reader that raises ``exc`` when called."""

    def read():
        raise exc

    return read


_PARAMS = {"name": "Ubuntu", "date": "2026-11-30T10:15+0000", "minutes": 5}
_ENGLISH = "Important information: The 'Ubuntu' desktop will be stopped at 10:15 UTC."


def test_saved_lang_returns_the_saved_language():
    desktop_messages = _desktop_messages()

    assert desktop_messages.saved_lang(lambda: {"lang": "ca"}, "u1") == "ca"


def test_saved_lang_is_none_and_silent_when_no_language_saved(caplog):
    desktop_messages = _desktop_messages()

    with caplog.at_level(logging.WARNING):
        result = desktop_messages.saved_lang(lambda: {}, "u1")

    assert result is None
    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(_raises(_ReadError("Connection is closed.")), id="driver-error"),
        pytest.param(_raises(RuntimeError("boom")), id="generic-exception"),
        pytest.param(lambda: None, id="missing-user-none-row"),
    ],
)
def test_saved_lang_is_none_and_warns_when_the_read_fails(read, caplog):
    desktop_messages = _desktop_messages()

    with caplog.at_level(logging.WARNING):
        result = desktop_messages.saved_lang(read, "user-42")

    assert result is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == "Cannot read the saved language of user-42"
    assert warnings[0].exc_info is not None


def test_failed_read_falls_back_to_the_english_warning_text(monkeypatch):
    desktop_messages = _desktop_messages()
    monkeypatch.setattr(desktop_messages, "LOCALES_DIR", _FRONTEND_LOCALES)
    desktop_messages._texts.cache_clear()

    lang = desktop_messages.saved_lang(_raises(_ReadError("down")), "u1")

    try:
        assert (
            desktop_messages.format_message("desktop-time-limit", lang, _PARAMS)
            == _ENGLISH
        )
    finally:
        desktop_messages._texts.cache_clear()
