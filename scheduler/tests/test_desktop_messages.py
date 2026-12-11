# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pin the in-desktop time-limit warning now that its texts come from the Vue 3
locale files copied into the scheduler image at ``/locales``."""

import importlib
import json
import re
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCHEDULER = Path(__file__).resolve().parents[1]
_SCHEDULER_SRC = _SCHEDULER / "src"
_COMPOSE_PARTS = _REPO_ROOT / "docker-compose-parts"
_FRONTEND_LOCALES = _REPO_ROOT / "component" / "frontend" / "src" / "locales"
_DOCKERFILE = _SCHEDULER / "docker" / "Dockerfile"

# The warning text is this nested key of each Vue 3 locale file.
_KEY = ("components", "desktop-timeout-modal", "description")

_PARAMS = {"name": "Ubuntu", "date": "2026-11-30T10:15+0000", "minutes": 5}
_EN = "Important information: The 'Ubuntu' desktop will be stopped at 10:15 UTC."

# The rendered text per requested language. ca/es/en/eu come from the Vue 3
# files; pl has no file and fr/de/cs have the file but not the key, so all four
# fall back to English.
_EXPECTED = {
    "en-US": _EN,
    "ca-ES": "Informació important: L'escriptori 'Ubuntu' s'aturarà automàticament a les 10:15 UTC.",
    "es-ES": "Información importante: El escritorio 'Ubuntu' se apagará automáticamente a las 10:15 UTC.",
    "eu-ES": "Informazio garrantzitsua: 'Ubuntu' mahaigaina 10:15 UTC orduan geldituko da.",
    "pl": _EN,
    "fr-FR": _EN,
    "de-DE": _EN,
    "cs-CZ": _EN,
}


def _desktop_messages():
    return importlib.import_module("scheduler.lib.desktop_messages")


def _compose_mounts(filename):
    """Return the ``(source, target)`` pairs of a compose part's volume list."""
    mounts = []
    for raw in (_COMPOSE_PARTS / filename).read_text().splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        spec = line[2:].strip().strip("'\"")
        parts = spec.split(":")
        if len(parts) < 2:
            continue
        mounts.append((parts[0], parts[1]))
    return mounts


def _set_tz(monkeypatch, tz):
    monkeypatch.setenv("TZ", tz)
    time.tzset()


@pytest.fixture(autouse=True)
def _clear_texts_cache():
    """The texts are memoised module-wide; clear before and after each test."""
    _desktop_messages()._texts.cache_clear()
    yield
    _desktop_messages()._texts.cache_clear()


@pytest.fixture
def dm(monkeypatch):
    """desktop_messages reading the real Vue 3 locale files of the repo (the CI
    unit job has the whole tree), the way the image reads ``/locales``."""
    desktop_messages = _desktop_messages()
    monkeypatch.setattr(desktop_messages, "LOCALES_DIR", _FRONTEND_LOCALES)
    desktop_messages._texts.cache_clear()
    return desktop_messages


@pytest.mark.parametrize("lang", list(_EXPECTED), ids=lambda v: v)
def test_texts_come_from_the_frontend_locales(dm, lang):
    assert dm.format_message("desktop-time-limit", lang, _PARAMS) == _EXPECTED[lang]


def test_date_is_the_scheduler_local_time(dm, monkeypatch):
    _set_tz(monkeypatch, "Europe/Madrid")
    assert dm.format_message("desktop-time-limit", "en-US", _PARAMS) == (
        "Important information: The 'Ubuntu' desktop will be stopped at 11:15 CET."
    )


def test_unparsable_date_is_shown_as_given(dm):
    params = {**_PARAMS, "date": "soon"}
    assert dm.format_message("desktop-time-limit", "en-US", params) == (
        "Important information: The 'Ubuntu' desktop will be stopped at soon."
    )


def test_locale_without_title_sends_the_text_alone(tmp_path, monkeypatch):
    desktop_messages = _desktop_messages()
    (tmp_path / "en-US.json").write_text(
        json.dumps(
            {"components": {"desktop-timeout-modal": {"description": "{name} {date}"}}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_messages, "LOCALES_DIR", tmp_path)
    desktop_messages._texts.cache_clear()

    assert (
        desktop_messages.format_message("desktop-time-limit", "en-US", _PARAMS)
        == "Ubuntu 10:15 UTC"
    )


def test_unknown_code_keeps_todays_text(dm):
    assert dm.format_message("nope", "en-US", {}) == dm.UNKNOWN_MESSAGE


@pytest.mark.parametrize("lang", ["ca", "ca-ES", "CA", "ca_ES"], ids=lambda v: v)
def test_saved_language_is_used(dm, lang):
    assert dm.format_message("desktop-time-limit", lang, _PARAMS) == _EXPECTED["ca-ES"]


@pytest.mark.parametrize("lang", [None, ""], ids=["none", "empty"])
def test_no_saved_language_is_english(dm, lang):
    assert dm.format_message("desktop-time-limit", lang, _PARAMS) == _EN


@pytest.mark.parametrize("lang", ["pl", "fr-FR", "de-DE", "cs-CZ"], ids=lambda v: v)
def test_language_without_text_is_english(dm, lang):
    assert dm.format_message("desktop-time-limit", lang, _PARAMS) == _EN


def test_missing_param_does_not_raise(dm):
    assert (
        dm.format_message("desktop-time-limit", "en-US", {"name": "Ubuntu"})
        == dm.UNKNOWN_MESSAGE
    )


@pytest.mark.parametrize(
    "template",
    ["Hi {name.__class__}.", "Hi {name[0]}."],
    ids=["attribute", "item"],
)
def test_template_cannot_reach_attributes(tmp_path, monkeypatch, template):
    desktop_messages = _desktop_messages()
    (tmp_path / "en-US.json").write_text(
        json.dumps(
            {"components": {"desktop-timeout-modal": {"description": template}}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(desktop_messages, "LOCALES_DIR", tmp_path)
    desktop_messages._texts.cache_clear()

    assert (
        desktop_messages.format_message(
            "desktop-time-limit", "en-US", {"name": "Ubuntu"}
        )
        == desktop_messages.UNKNOWN_MESSAGE
    )


def test_scheduler_does_not_depend_on_old_frontend():
    scheduler_yml = (_COMPOSE_PARTS / "scheduler.yml").read_text()
    assert "old-frontend" not in scheduler_yml

    offenders = [
        path
        for path in _SCHEDULER_SRC.rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".json"}
        and "old-frontend" in path.read_text(errors="ignore")
    ]
    assert offenders == []


def test_scheduler_ships_no_locale_files_of_its_own():
    assert not (_SCHEDULER_SRC / "scheduler" / "locales").exists()


def test_dockerfile_copies_the_frontend_locales_in_the_runtime_stage():
    text = _DOCKERFILE.read_text()
    assert "AS runtime" in text
    runtime = text.split("AS runtime", 1)[1]
    assert re.search(
        r"(?m)^\s*COPY\s+component/frontend/src/locales\s+/locales\s*$", runtime
    )


def test_devel_mounts_the_frontend_locales_read_only():
    text = (_COMPOSE_PARTS / "scheduler.devel.yml").read_text()
    assert re.search(r"/component/frontend/src/locales:/locales:ro\b", text)


def test_production_does_not_mount_locales():
    assert "/locales" not in (_COMPOSE_PARTS / "scheduler.yml").read_text()


def test_devel_keeps_the_source_volume():
    mounts = _compose_mounts("scheduler.devel.yml")

    assert any(
        source.endswith("/scheduler/src") and target == "/src"
        for source, target in mounts
    )


@pytest.mark.parametrize(
    "lang_file", ["ca-ES.json", "es-ES.json", "en-US.json", "eu-ES.json"]
)
def test_frontend_locales_define_the_warning_with_placeholders(lang_file):
    node = json.loads((_FRONTEND_LOCALES / lang_file).read_text(encoding="utf-8"))
    for key in _KEY:
        node = node.get(key) if isinstance(node, dict) else None
    assert isinstance(node, str) and node
    assert "{name}" in node and "{date}" in node
