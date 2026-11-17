# SPDX-License-Identifier: AGPL-3.0-or-later

"""Plan boundary jobs act on every card of a group plan, run from the extracted source."""

import ast
import contextlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_ACTIONS_PY = (
    Path(__file__).resolve().parents[1] / "src" / "scheduler" / "lib" / "actions.py"
)
_TREE = ast.parse(_ACTIONS_PY.read_text())
_WANTED = {
    "_job_card_ids",
    "_card_keeps_profile",
    "_started_domains_on_cards",
    "_gpu_profile_set_card",
    "gpu_desktops_destroy",
    "gpu_desktops_notify",
    "gpu_profile_set",
}

PAIR = ["auto-hyp-pci_0000_03_00_0", "auto-hyp-pci_0000_04_00_0"]


class _Error(Exception):
    pass


def _load(engine_client, client):
    picked = [
        n
        for n in ast.walk(_TREE)
        if isinstance(n, ast.FunctionDef) and n.name in _WANTED
    ]
    r = MagicMock()
    r.table.return_value.get.side_effect = lambda card: MagicMock(
        **{
            "pluck.return_value.run.return_value": {
                "physical_device": card.replace("auto-", "")
            }
        }
    )
    app = MagicMock()
    app.app_context.return_value = contextlib.nullcontext()
    ns = {
        "app": app,
        "r": r,
        "db": MagicMock(),
        "engine_client": engine_client,
        "log": MagicMock(),
        "Error": _Error,
        "traceback": MagicMock(),
        "GPU_NOTIFY_DEFAULT_MESSAGE": "soon",
        "_qmp_notify": client.qmp_notify,
        "build_client": lambda name: contextlib.nullcontext(client),
        "stop_desktop": client.stop_desktop,
        "raise_for_status": lambda resp: None,
        "canonical_suffix": lambda p: p,
        "profile_suffix_from_id": lambda i: i.split("-")[-1].split("~")[0],
    }
    exec(
        compile(ast.Module(body=picked, type_ignores=[]), str(_ACTIONS_PY), "exec"),
        ns,
    )
    return ns


def test_a_job_acts_on_every_card_of_a_group_plan():
    ns = _load(MagicMock(), MagicMock())
    assert ns["_job_card_ids"]({"item_id": PAIR[0], "item_ids": PAIR}) == PAIR
    assert ns["_job_card_ids"]({"item_id": PAIR[0]}) == [PAIR[0]]
    assert ns["_job_card_ids"]({"item_id": PAIR[0], "item_ids": None}) == [PAIR[0]]


def _boundary_engine(profiles):
    started = {
        "hyp-pci_0000_03_00_0": ["pair-desk"],
        "hyp-pci_0000_04_00_0": ["pair-desk", "solo-desk"],
    }
    engine = MagicMock()

    def get(url):
        card = url.rsplit("/", 1)[1]
        if "/started_domains/" in url:
            return started[card]
        return {"vgpu_profile": profiles[card]}

    engine.get.side_effect = get
    return engine


def _acted_on(client, method):
    if method == "gpu_desktops_notify":
        return [c.args[0] for c in client.qmp_notify.call_args_list]
    return [
        c.kwargs["desktop_id"] for c in client.stop_desktop.sync_detailed.call_args_list
    ]


@pytest.mark.parametrize("method", ["gpu_desktops_notify", "gpu_desktops_destroy"])
@pytest.mark.parametrize(
    "first, second, acted_on",
    [
        ("1g.18gb", "1g.18gb", ["pair-desk", "solo-desk"]),
        ("1g.18gb", "passthrough", ["pair-desk"]),
        ("passthrough", "passthrough", []),
    ],
)
def test_a_group_plan_acts_once_per_desktop_on_the_cards_that_change(
    method, first, second, acted_on
):
    engine = _boundary_engine(
        {"hyp-pci_0000_03_00_0": first, "hyp-pci_0000_04_00_0": second}
    )
    client = MagicMock()
    ns = _load(engine, client)
    ns[method](
        item_id=PAIR[0], item_ids=PAIR, subitem_id="NVIDIA-H200NVL-passthrough~nvl2"
    )
    assert _acted_on(client, method) == acted_on


def _profile_engine(current):
    engine = MagicMock()
    engine.get.side_effect = lambda url: {
        "vgpu_profile": current[url.rsplit("/", 1)[1]]
    }
    return engine


def test_profile_set_changes_only_the_card_that_needs_it():
    engine = _profile_engine(
        {"hyp-pci_0000_03_00_0": "passthrough", "hyp-pci_0000_04_00_0": "1g.18gb"}
    )
    ns = _load(engine, MagicMock())
    ns["gpu_profile_set"](
        item_id=PAIR[0], item_ids=PAIR, subitem_id="NVIDIA-H200NVL-passthrough~nvl2"
    )
    assert [c.args[0] for c in engine.put.call_args_list] == [
        "/engine/profile/gpu/hyp-pci_0000_04_00_0"
    ]


def test_profile_set_raises_only_when_every_card_already_has_it():
    engine = _profile_engine(
        {"hyp-pci_0000_03_00_0": "passthrough", "hyp-pci_0000_04_00_0": "passthrough"}
    )
    ns = _load(engine, MagicMock())
    with pytest.raises(_Error):
        ns["gpu_profile_set"](
            item_id=PAIR[0], item_ids=PAIR, subitem_id="NVIDIA-H200NVL-passthrough~nvl2"
        )
    engine.put.assert_not_called()


def test_a_single_card_job_behaves_as_before():
    engine = _profile_engine({"hyp-pci_0000_03_00_0": "1g.18gb"})
    ns = _load(engine, MagicMock())
    ns["gpu_profile_set"](item_id=PAIR[0], subitem_id="NVIDIA-H200NVL-passthrough")
    engine.put.assert_called_once_with(
        "/engine/profile/gpu/hyp-pci_0000_03_00_0",
        {"profile_id": "NVIDIA-H200NVL-passthrough"},
    )
