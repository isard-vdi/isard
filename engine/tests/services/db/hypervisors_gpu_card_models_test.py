# SPDX-License-Identifier: AGPL-3.0-or-later
"""get_gpu_card_models reads the model of every card bound to a slot."""

import importlib.util as _ilu
import re
import sys as _sys
import types as _types
from unittest.mock import MagicMock as _MagicMock

from tests.helpers import ENGINE_SRC

_saved = {
    _m: _sys.modules.get(_m)
    for _m in ("engine.services.db", "engine.services.db.hypervisors", "rethinkdb")
}
_pkg = _types.ModuleType("engine.services.db")
_pkg.__path__ = []
_pkg.MAX_LEN_PREV_STATUS_HYP = 10
for _name in (
    "cleanup_hypervisor_gpus",
    "close_rethink_connection",
    "new_rethink_connection",
    "rethink_conn",
):
    setattr(_pkg, _name, _MagicMock())
_sys.modules["engine.services.db"] = _pkg
_sys.modules.pop("rethinkdb", None)

_spec = _ilu.spec_from_file_location(
    "engine.services.db.hypervisors",
    str(ENGINE_SRC / "services" / "db" / "hypervisors.py"),
)
mod = _ilu.module_from_spec(_spec)
_sys.modules[_spec.name] = mod
_spec.loader.exec_module(mod)

for _m, _prev in _saved.items():
    if _prev is None:
        _sys.modules.pop(_m, None)
    else:
        _sys.modules[_m] = _prev

_MISSING = object()


class _Val:
    """The few ReQL terms the gpus filters use, evaluated on a plain value."""

    def __init__(self, value):
        self.value = value

    def __getitem__(self, key):
        if isinstance(self.value, dict):
            return _Val(self.value.get(key, _MISSING))
        return _Val(_MISSING)

    def default(self, fallback):
        return _Val(fallback if self.value in (_MISSING, None) else self.value)

    def match(self, regex):
        return isinstance(self.value, str) and bool(re.search(regex, self.value))

    def ne(self, other):
        return self.value != other


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, predicate):
        return _Query([row for row in self.rows if predicate(_Val(row))])

    def pluck(self, *fields):
        return _Query(
            [{k: v for k, v in row.items() if k in fields} for row in self.rows]
        )

    def run(self, _conn):
        return list(self.rows)


def _models(monkeypatch, hyper_id, gpus):
    fake_r = _MagicMock()
    fake_r.table = lambda name: _Query(gpus if name == "gpus" else [])
    monkeypatch.setattr(mod, "r", fake_r)
    return mod.get_gpu_card_models(hyper_id)


def _manual(row_id, physical_device, model):
    return {
        "id": row_id,
        "brand": "NVIDIA",
        "model": model,
        "physical_device": physical_device,
        "profiles_enabled": [f"NVIDIA-{model}-passthrough"],
    }


def _auto(hyper_id, pci, model, bound=True):
    return {
        "id": f"auto-{hyper_id}-{pci}",
        "brand": "NVIDIA",
        "model": model,
        "physical_device": f"{hyper_id}-{pci}" if bound else None,
        "profiles_enabled": [],
    }


def test_manual_card_bound_to_the_slot_gives_its_model(monkeypatch):
    """Two hand-made cards bound to the slots by ``physical_device``."""
    gpus = [
        _manual("manual-card-1", "hv1-pci_0000_01_00_0", "L40"),
        _manual("manual-card-2", "hv1-pci_0000_82_00_0", "L40"),
    ]

    assert _models(monkeypatch, "hv1", gpus) == {
        "pci_0000_01_00_0": "L40",
        "pci_0000_82_00_0": "L40",
    }


def test_auto_card_keeps_its_stored_model(monkeypatch):
    """A catalog that uses the die label keeps it."""
    gpus = [_auto("hyp2", "pci_0000_81_00_0", "AD102GL[L40S]")]

    assert _models(monkeypatch, "hyp2", gpus) == {"pci_0000_81_00_0": "AD102GL[L40S]"}


def test_detached_auto_card_is_still_read_by_its_id(monkeypatch):
    gpus = [_auto("hyp1", "pci_0000_41_00_0", "A40", bound=False)]

    assert _models(monkeypatch, "hyp1", gpus) == {"pci_0000_41_00_0": "A40"}


def test_card_bound_to_the_slot_wins_over_a_stale_auto_row(monkeypatch):
    gpus = [
        _auto("hv1", "pci_0000_01_00_0", "AD102GL[L40]", bound=False),
        _manual("manual-card-1", "hv1-pci_0000_01_00_0", "L40"),
    ]

    assert _models(monkeypatch, "hv1", gpus) == {"pci_0000_01_00_0": "L40"}


def test_cards_of_other_hypervisors_are_left_out(monkeypatch):
    """A hypervisor whose id prefixes another one reads only its own cards."""
    gpus = [
        _manual("a", "hv10-pci_0000_01_00_0", "A16"),
        _manual("b", "hv1-b-pci_0000_02_00_0", "A40"),
        _manual("c", "other-pci_0000_03_00_0", "L40S"),
    ]

    assert _models(monkeypatch, "hv1", gpus) == {}


def test_unbound_or_modelless_manual_cards_are_skipped(monkeypatch):
    gpus = [
        _manual("a", None, "L40"),
        {"id": "b", "physical_device": "hv1-pci_0000_01_00_0", "model": ""},
        {"id": "c", "physical_device": "hv1-pci_0000_02_00_0"},
    ]

    assert _models(monkeypatch, "hv1", gpus) == {}
