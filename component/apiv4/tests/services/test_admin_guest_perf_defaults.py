# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

import pytest
from pydantic import ValidationError

_ALL_KEYS = (
    "disk_cache",
    "disk_io",
    "disk_discard",
    "memballoon_model",
    "cpu_mode",
    "cpu_migratable",
)


def test_guest_perf_defaults_rejects_buffered_cache_with_native_io():
    """The PUT body model rejects writeback with native io."""
    from api.schemas.admin.guest_perf_defaults import GuestPerfDefaults

    with pytest.raises(ValidationError):
        GuestPerfDefaults(disk_cache="writeback", disk_io="native")


def test_guest_perf_defaults_allows_buffered_cache_with_io_uring():
    """A buffered cache is fine with io_uring (the safe replacement)."""
    from api.schemas.admin.guest_perf_defaults import GuestPerfDefaults

    model = GuestPerfDefaults(disk_cache="writeback", disk_io="io_uring")
    assert model.disk_cache == "writeback"
    assert model.disk_io == "io_uring"


def test_get_guest_perf_defaults_returns_all_keys_and_spec():
    """GET returns every key plus the per-domain options spec."""
    from api.routes.admin.domains import _build_xml_options_spec
    from api.services.admin.guest_perf_defaults import AdminGuestPerfDefaultsService

    stored = {key: "default" for key in _ALL_KEYS}
    with patch(
        "api.services.admin.guest_perf_defaults.Config.get_guest_perf_defaults",
        return_value=stored,
    ):
        result = AdminGuestPerfDefaultsService.get_guest_perf_defaults()

    assert set(result["values"].keys()) == set(_ALL_KEYS)
    assert result["values"] == stored
    assert set(result["spec"].keys()) == set(_ALL_KEYS)
    assert result["spec"] == _build_xml_options_spec({})
    assert result["spec"]["disk_cache"]["label"] == "Disk cache"
    assert result["spec"]["disk_cache"]["values"][0] == "default"


def test_set_guest_perf_defaults_persists_via_config():
    """A valid PUT persists through Config and returns the stored values."""
    from api.services.admin.guest_perf_defaults import AdminGuestPerfDefaultsService

    data = {key: "default" for key in _ALL_KEYS}
    data["disk_cache"] = "writeback"
    data["disk_io"] = "io_uring"
    with patch(
        "api.services.admin.guest_perf_defaults.Config.set_guest_perf_defaults",
        return_value=data,
    ) as mock_set:
        result = AdminGuestPerfDefaultsService.set_guest_perf_defaults(data)
    mock_set.assert_called_once_with(data)
    assert result == data
