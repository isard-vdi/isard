# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pin how ``desktop_messages`` degrades when the Vue 3 locale files mounted at
``/locales`` are missing, broken or multi-region: a language with no file falls
back to English, one broken file touches only its own language, a missing
English fallback yields the placeholder, several regions pick the first
alphabetically, and a bad read never sticks in the cache."""

import importlib
import json
import logging

import pytest

_PARAMS = {"name": "Ubuntu", "date": "2026-11-30T10:15+0000", "minutes": 5}


def _desktop_messages():
    return importlib.import_module("scheduler.lib.desktop_messages")


def _write(directory, stem, description):
    (directory / f"{stem}.json").write_text(
        json.dumps(
            {"components": {"desktop-timeout-modal": {"description": description}}}
        ),
        encoding="utf-8",
    )


def _rendered(prefix):
    return f"{prefix} Ubuntu 2026-11-30T10:15+0000"


@pytest.fixture(autouse=True)
def _clear_texts_cache():
    _desktop_messages()._texts.cache_clear()
    yield
    _desktop_messages()._texts.cache_clear()


def test_language_without_a_file_falls_back_to_english(tmp_path, monkeypatch):
    dm = _desktop_messages()
    _write(tmp_path, "en-US", "EN {name} {date}")
    monkeypatch.setattr(dm, "LOCALES_DIR", tmp_path)
    dm._texts.cache_clear()

    assert dm.format_message("desktop-time-limit", "ca-ES", _PARAMS) == _rendered("EN")


def test_a_broken_file_only_affects_its_own_language(tmp_path, monkeypatch, caplog):
    dm = _desktop_messages()
    _write(tmp_path, "en-US", "EN {name} {date}")
    _write(tmp_path, "es-ES", "ES {name} {date}")
    (tmp_path / "ca-ES.json").write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(dm, "LOCALES_DIR", tmp_path)
    dm._texts.cache_clear()

    with caplog.at_level(logging.WARNING):
        ca = dm.format_message("desktop-time-limit", "ca-ES", _PARAMS)
        es = dm.format_message("desktop-time-limit", "es-ES", _PARAMS)
        en = dm.format_message("desktop-time-limit", "en-US", _PARAMS)

    assert ca == _rendered("EN")  # broken ca falls back, does not poison the rest
    assert es == _rendered("ES")
    assert en == _rendered("EN")
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] != []


def test_a_text_without_placeholders_is_not_usable_and_falls_back(
    tmp_path, monkeypatch
):
    dm = _desktop_messages()
    _write(tmp_path, "en-US", "EN {name} {date}")
    _write(tmp_path, "ca-ES", "cap marcador aqui")  # key present, no {name}/{date}
    monkeypatch.setattr(dm, "LOCALES_DIR", tmp_path)
    dm._texts.cache_clear()

    assert dm.format_message("desktop-time-limit", "ca-ES", _PARAMS) == _rendered("EN")


def test_missing_english_and_language_yields_the_unknown_placeholder(
    tmp_path, monkeypatch, caplog
):
    dm = _desktop_messages()
    _write(tmp_path, "ca-ES", "CA {name} {date}")  # only ca, no en
    monkeypatch.setattr(dm, "LOCALES_DIR", tmp_path)
    dm._texts.cache_clear()

    with caplog.at_level(logging.ERROR):
        result = dm.format_message("desktop-time-limit", "fr-FR", _PARAMS)

    assert result == dm.UNKNOWN_MESSAGE
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] != []


def test_several_regions_use_the_first_alphabetical(tmp_path, monkeypatch):
    dm = _desktop_messages()
    _write(tmp_path, "en-US", "EN {name} {date}")
    _write(tmp_path, "ca-ES", "CA-ES {name} {date}")
    _write(tmp_path, "ca-AD", "CA-AD {name} {date}")
    monkeypatch.setattr(dm, "LOCALES_DIR", tmp_path)
    dm._texts.cache_clear()

    assert dm.format_message("desktop-time-limit", "ca", _PARAMS) == _rendered("CA-AD")


def test_a_bad_read_is_cached_only_until_cleared(tmp_path, monkeypatch):
    dm = _desktop_messages()

    bad = tmp_path / "bad"
    bad.mkdir()
    _write(bad, "ca-ES", "CA {name} {date}")  # no en, so no English fallback
    monkeypatch.setattr(dm, "LOCALES_DIR", bad)
    dm._texts.cache_clear()
    first = dm.format_message("desktop-time-limit", "en-US", _PARAMS)

    good = tmp_path / "good"
    good.mkdir()
    _write(good, "en-US", "EN {name} {date}")
    monkeypatch.setattr(dm, "LOCALES_DIR", good)
    stale = dm.format_message("desktop-time-limit", "en-US", _PARAMS)
    dm._texts.cache_clear()
    fresh = dm.format_message("desktop-time-limit", "en-US", _PARAMS)

    assert first == dm.UNKNOWN_MESSAGE
    assert stale == dm.UNKNOWN_MESSAGE
    assert fresh == _rendered("EN")
