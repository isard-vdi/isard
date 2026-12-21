# SPDX-License-Identifier: AGPL-3.0-or-later

"""QMP notification actions must use the engine endpoint that delivers them.

``actions.py`` is not importable in this rig (see ``conftest.py``), so the
actions are extracted from the real source and run against fakes.
"""

import ast
import contextlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from isardvdi_common.lib.gpu_pool_policy import canonical_suffix, profile_suffix_from_id

_ACTIONS_PY = (
    Path(__file__).resolve().parents[1] / "src" / "scheduler" / "lib" / "actions.py"
)
_TREE = ast.parse(_ACTIONS_PY.read_text())
_WANTED = {
    "_card_keeps_profile",
    "gpu_desktops_notify",
    "domain_qmp_notification",
    "deployment_qmp_notification",
}


def _load(engine_client, rows):
    picked = []
    for node in ast.walk(_TREE):
        if isinstance(node, ast.FunctionDef) and (
            node.name in _WANTED
            or node.name.startswith(("_qmp_", "_job_card_ids", "_started_domains"))
        ):
            picked.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id.startswith("GPU_NOTIFY_")
            for t in node.targets
        ):
            picked.append(node)
    r = MagicMock()
    r.table.return_value.get.return_value.run.return_value = rows.get("deployment")
    r.table.return_value.get.return_value.pluck.return_value.run.return_value = {
        "physical_device": "isard-hypervisor-pci_0000_e6_00_0"
    }
    r.table.return_value.get_all.return_value.__getitem__.return_value.coerce_to.return_value.run.return_value = rows.get(
        "tag_domains", []
    )
    app = MagicMock()
    app.app_context.return_value = contextlib.nullcontext()
    namespace = {
        "app": app,
        "r": r,
        "db": MagicMock(),
        "engine_client": engine_client,
        "log": MagicMock(),
        "Error": Exception,
        "canonical_suffix": canonical_suffix,
        "profile_suffix_from_id": profile_suffix_from_id,
        "traceback": MagicMock(),
    }
    exec(
        compile(ast.Module(body=picked, type_ignores=[]), str(_ACTIONS_PY), "exec"),
        namespace,
    )
    return namespace


def _notified(engine_client):
    engine_client.put.assert_not_called()
    out = []
    for call in engine_client.post.call_args_list:
        url, body = call.args
        assert url == "/engine/qmp/notify/" + body["desktop_id"]
        out.append((body["desktop_id"], body["message"]))
    return out


@pytest.fixture
def engine_client():
    client = MagicMock()
    client.get.return_value = ["desk-1", "desk-2"]
    return client


def test_gpu_desktops_notify_posts_message_to_every_started_desktop(engine_client):
    ns = _load(engine_client, {})
    ns["gpu_desktops_notify"](item_id="card-e6", message="stopping in 5 minutes")
    engine_client.get.assert_called_once_with(
        "/engine/profile/gpu/started_domains/isard-hypervisor-pci_0000_e6_00_0"
    )
    assert _notified(engine_client) == [
        ("desk-1", "stopping in 5 minutes"),
        ("desk-2", "stopping in 5 minutes"),
    ]


def test_gpu_desktops_notify_job_without_message_still_warns(engine_client):
    # jobs registered before the message was put into kwargs
    ns = _load(engine_client, {})
    ns["gpu_desktops_notify"](
        item_type="gpus", plan_id="p", item_id="card-e6", subitem_id="x"
    )
    sent = _notified(engine_client)
    assert [d for d, _ in sent] == ["desk-1", "desk-2"]
    assert all(m for _, m in sent)


def test_gpu_desktops_notify_one_failure_does_not_skip_the_rest(engine_client):
    engine_client.post.side_effect = [Exception("engine 500"), True]
    ns = _load(engine_client, {})
    ns["gpu_desktops_notify"](item_id="card-e6", message="m")
    assert engine_client.post.call_count == 2


def test_domain_qmp_notification_posts(engine_client):
    ns = _load(engine_client, {})
    ns["domain_qmp_notification"](domain_id="desk-9", message="hello")
    assert _notified(engine_client) == [("desk-9", "hello")]


def test_deployment_qmp_notification_posts_each_desktop(engine_client):
    ns = _load(
        engine_client, {"deployment": {"id": "dep"}, "tag_domains": ["d1", "d2"]}
    )
    ns["deployment_qmp_notification"](deployment_id="dep", message="hi")
    assert _notified(engine_client) == [("d1", "hi"), ("d2", "hi")]
