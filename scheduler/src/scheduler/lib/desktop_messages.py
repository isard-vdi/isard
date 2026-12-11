#
#   Copyright © 2026 Josep Maria Viñolas Auquer
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Texts of the notifications sent into a desktop, read from the frontend locales."""

import functools
import json
import logging
import os
import re
import string
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

LOCALES_DIR = Path(os.environ.get("SCHEDULER_LOCALES_DIR", "/locales"))
UNKNOWN_MESSAGE = "Desktop notification message with unknown code."


class _SafeFormatter(string.Formatter):
    """Allow only plain key substitution, rejecting attribute and item access."""

    def get_field(self, field_name, args, kwargs):
        if not field_name.isidentifier():
            raise ValueError(f"Invalid format field: {field_name!r}")
        return super().get_field(field_name, args, kwargs)


_formatter = _SafeFormatter()
_KEY = ("components", "desktop-timeout-modal", "description")
_TITLE_KEY = ("components", "desktop-timeout-modal", "title")
_MESSAGE_CODES = {"desktop-time-limit": _KEY}
_DATE_FORMAT = "%Y-%m-%dT%H:%M%z"


def _dig(data, path):
    for part in path:
        data = data[part]
    return data


def _usable(template):
    return isinstance(template, str) and "{name}" in template and "{date}" in template


@functools.cache
def _texts():
    texts = {}
    for path in sorted(LOCALES_DIR.glob("*.json"), key=lambda p: p.name):
        lang = path.stem.split("-")[0].lower()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            template = _dig(data, _KEY)
        except Exception:
            log.warning("Skipping unreadable locale file %s", path, exc_info=True)
            continue
        if _usable(template):
            try:
                title = _dig(data, _TITLE_KEY)
            except (KeyError, TypeError):
                title = None
            texts.setdefault(
                lang, (title if isinstance(title, str) else None, template)
            )
    return texts


def local_time(value):
    """Return a stored date as local time, or unchanged if it does not parse."""
    try:
        return datetime.strptime(value, _DATE_FORMAT).astimezone().strftime("%H:%M %Z")
    except (TypeError, ValueError):
        return value


def saved_lang(read, user_id):
    """Return the saved language from ``read()``, or None if unset or unreadable."""
    try:
        return read().get("lang")
    except Exception:
        log.warning("Cannot read the saved language of %s", user_id, exc_info=True)
        return None


def normalize_lang(lang: str | None) -> str:
    """Return the lower-case language part of a code like ``ca-ES``, or ``en``."""
    if not isinstance(lang, str):
        return "en"
    return re.split(r"[-_]", lang.strip().lower())[0] or "en"


def format_message(msg_code: str, lang: str | None, params: dict) -> str:
    """Return the text of ``msg_code`` in ``lang`` with ``params`` filled in."""
    try:
        if msg_code not in _MESSAGE_CODES:
            log.error("Unknown msg code %s", msg_code)
            return UNKNOWN_MESSAGE
        texts = _texts()
        text = texts.get(normalize_lang(lang)) or texts.get("en")
        if not text:
            log.error("No text for msg code %s in %s nor in en", msg_code, lang)
            return UNKNOWN_MESSAGE
        title, template = text
        if "date" in params:
            params = {**params, "date": local_time(params["date"])}
        body = _formatter.format(template, **params)
        return f"{title}: {body}" if title else body
    except Exception:
        log.exception("Cannot format message %s in %s", msg_code, lang)
        return UNKNOWN_MESSAGE
