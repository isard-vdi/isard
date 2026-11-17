"""A card without a profile has no started desktops instead of a query error."""

import ast
import contextlib
from unittest.mock import MagicMock

from tests.helpers import ENGINE_SRC

_SRC = ENGINE_SRC / "services" / "db" / "hypervisors.py"


def _load(row):
    tree = ast.parse(open(_SRC).read())
    fn = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "get_domains_started_in_vgpu"
    ]
    r = MagicMock()
    table = r.table.return_value
    table.get.return_value.pluck.side_effect = lambda spec: MagicMock(
        **{
            "run.return_value": (
                {k: v for k, v in row.items() if k == "vgpu_profile"}
                if spec == "vgpu_profile"
                else {"mdevs": row.get("mdevs", {})}
            )
        }
    )
    ns = {"r": r, "rethink_conn": lambda: contextlib.nullcontext(None)}
    exec(compile(ast.Module(body=fn, type_ignores=[]), _SRC, "exec"), ns)
    return ns["get_domains_started_in_vgpu"], table


def test_a_card_without_profile_has_no_started_desktops():
    fn, table = _load({"vgpu_profile": None})
    assert fn("hyp-pci_0000_03_00_0") == []
    assert [c.args[0] for c in table.get.return_value.pluck.call_args_list] == [
        "vgpu_profile"
    ]


def test_a_card_row_without_the_profile_field_has_no_started_desktops():
    fn, _ = _load({})
    assert fn("hyp-pci_0000_04_00_0") == []


def test_started_desktops_of_a_passthrough_card():
    fn, _ = _load(
        {
            "vgpu_profile": "passthrough",
            "mdevs": {"passthrough": {"u": {"domain_started": "desk-1"}}},
        }
    )
    assert fn("hyp-pci_0000_04_00_0") == ["desk-1"]
