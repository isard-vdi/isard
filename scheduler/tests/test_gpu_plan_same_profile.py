# SPDX-License-Identifier: AGPL-3.0-or-later

"""A plan boundary that keeps the card's profile leaves its desktops alone."""

import ast
from pathlib import Path

import pytest
from isardvdi_common.lib.gpu_pool_policy import canonical_suffix, profile_suffix_from_id

_ACTIONS_PY = (
    Path(__file__).resolve().parents[1] / "src" / "scheduler" / "lib" / "actions.py"
)
_TREE = ast.parse(_ACTIONS_PY.read_text())


def _helper():
    node = next(
        n
        for n in _TREE.body
        if isinstance(n, ast.FunctionDef) and n.name == "_card_keeps_profile"
    )
    namespace = {
        "canonical_suffix": canonical_suffix,
        "profile_suffix_from_id": profile_suffix_from_id,
    }
    exec(
        compile(ast.Module(body=[node], type_ignores=[]), str(_ACTIONS_PY), "exec"),
        namespace,
    )
    return namespace["_card_keeps_profile"]


@pytest.mark.parametrize(
    "current, subitem, keeps",
    [
        ("passthrough", "NVIDIA-RTXPro6000BlackwellDC-passthrough", True),
        ("passthrough", "NVIDIA-RTXPro6000BlackwellDC-passthrough~cardb", True),
        ("8Q", "NVIDIA-A16-8Q", True),
        ("passthrough", "NVIDIA-A16-8Q", False),
        ("8Q", "NVIDIA-A16-4Q", False),
        (None, "NVIDIA-A16-8Q", False),
        ("8Q", None, False),
    ],
)
def test_card_keeps_profile(current, subitem, keeps):
    assert _helper()({"vgpu_profile": current}, subitem) is keeps


def test_card_keeps_profile_without_an_engine_answer():
    assert _helper()(None, "NVIDIA-A16-8Q") is False


def _method(name):
    return next(
        n for n in ast.walk(_TREE) if isinstance(n, ast.FunctionDef) and n.name == name
    )


def _first_line_calling(node, name):
    lines = [
        sub.lineno
        for sub in ast.walk(node)
        if isinstance(sub, ast.Call)
        and (
            (isinstance(sub.func, ast.Name) and sub.func.id == name)
            or (isinstance(sub.func, ast.Attribute) and sub.func.attr == name)
        )
    ]
    assert lines, f"{node.name} does not call {name}"
    return min(lines)


@pytest.mark.parametrize(
    "method, action",
    [("gpu_desktops_destroy", "sync_detailed"), ("gpu_desktops_notify", "_qmp_notify")],
)
def test_plan_jobs_check_the_profile_before_acting(method, action):
    node = _method(method)
    assert _first_line_calling(node, "_started_domains_on_cards") < _first_line_calling(
        node, action
    )
    assert _first_line_calling(
        _method("_started_domains_on_cards"), "_card_keeps_profile"
    )


def test_card_keeps_profile_with_a_list_answer():
    assert _helper()(["desk-1"], "NVIDIA-A16-8Q") is False
