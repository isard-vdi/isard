# SPDX-License-Identifier: AGPL-3.0-or-later

"""The grafana ups alert rules, evaluated by vmalert-tool on the MetricsQL engine the stack runs."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.real

REPO = Path(__file__).resolve().parents[2]
GRAFANA_RULES = REPO / "docker" / "grafana" / "alerting" / "ups.yaml"
CASES = Path(__file__).with_name("grafana_ups_alerts.test.yml")
DATASOURCE = "PBFA97CFB590B2093"


@pytest.fixture(scope="module")
def provisioning() -> dict:
    return yaml.safe_load(GRAFANA_RULES.read_text())


def _rules(provisioning: dict) -> list[dict]:
    return [rule for group in provisioning["groups"] for rule in group["rules"]]


def _query(rule: dict) -> str:
    (query,) = [d for d in rule["data"] if d["refId"] == "A"]
    return query["model"]["expr"]


def test_every_rule_fires_on_any_series_of_its_query(provisioning):
    for rule in _rules(provisioning):
        steps = {d["refId"]: d for d in rule["data"]}
        assert rule["condition"] == "C", rule["title"]
        assert steps["A"]["datasourceUid"] == DATASOURCE, rule["title"]
        assert steps["A"]["model"]["instant"] is True, rule["title"]
        assert steps["B"]["model"]["type"] == "reduce", rule["title"]
        assert steps["B"]["model"]["expression"] == "A", rule["title"]
        assert steps["C"]["model"]["type"] == "math", rule["title"]
        assert steps["C"]["model"]["expression"] == "$B == $B", rule["title"]


def test_every_rule_notifies_the_ups_contact_point(provisioning):
    (contact,) = provisioning["contactPoints"]
    for rule in _rules(provisioning):
        assert rule["notification_settings"]["receiver"] == contact["name"]
        assert "$value " not in json.dumps(rule["annotations"]), rule["title"]


def test_every_rule_has_cases(provisioning):
    cases = yaml.safe_load(CASES.read_text())["tests"]
    tested = {t["alertname"] for case in cases for t in case["alert_rule_test"]}
    assert tested == {rule["title"] for rule in _rules(provisioning)}


def test_the_rules_behave_as_the_cases_expect(provisioning, tmp_path):
    if shutil.which("docker") is None:
        pytest.fail("needs the docker CLI to run vmalert-tool")
    pin = re.search(
        r"victoriametrics/vmalert:(v[0-9.]+)",
        (REPO / "docker-compose-parts" / "monitor.yml").read_text(),
    )[1]
    groups = [
        {
            "name": group["name"],
            "interval": group["interval"],
            "rules": [
                {
                    "alert": rule["title"],
                    "expr": _query(rule),
                    "for": rule["for"],
                    "labels": rule["labels"],
                }
                for rule in group["rules"]
            ],
        }
        for group in provisioning["groups"]
    ]
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "ups.rules.yml").write_text(json.dumps({"groups": groups}))
    shutil.copy(CASES, rules / "ups.test.yml")

    name = f"ups-alerts-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker",
            "create",
            "--name",
            name,
            "-w",
            "/rules",
            f"victoriametrics/vmalert-tool:{pin}",
            "unittest",
            "--files",
            "/rules/ups.test.yml",
        ],
        check=True,
        capture_output=True,
        timeout=600,
    )
    try:
        subprocess.run(
            ["docker", "cp", f"{rules}/.", f"{name}:/rules"],
            check=True,
            capture_output=True,
            timeout=60,
        )
        run = subprocess.run(
            ["docker", "start", "-a", name],
            capture_output=True,
            text=True,
            timeout=300,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
