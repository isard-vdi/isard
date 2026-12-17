# SPDX-License-Identifier: AGPL-3.0-or-later

"""build.sh owns the monitor gate credentials the way it owns the Redis password."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "build.sh"
FUNCTIONS = (
    "default_secret",
    "has_part",
    "generate_secrets",
    "secret_unused_by_part",
    "require_secrets",
    "check_secret_charset",
    "check_monitor_addresses",
    "write_services_env",
)
VARIABLES = ("SECRET_NAMES", "PLAIN_SECRET_NAMES")

MONITOR = (
    "MONITOR_WRITE_PASSWORD",
    "MONITOR_READ_PASSWORD",
    "MONITOR_BACKUP_PASSWORD",
    "MONITOR_CONSULTA_PASSWORD",
)
# Only the gate takes it: people log in with it through a tunnel, no service does
CONSULTA = "MONITOR_CONSULTA_PASSWORD"
WEB = "network db db-stats redis apiv4 stats storage"
MONITOR_NODE = "network stats monitor monitor-proxy"
HYPERVISOR = "network video hypervisor websockify squid squid-hypervisor stats storage"
OTHER_SECRETS = {
    "API_ISARDVDI_SECRET": "own-isardvdi",
    "API_HYPERVISORS_SECRET": "own-hypervisors",
    "REDIS_PASSWORD": "0123abcd",
}


def _script():
    source = BUILD.read_text(encoding="utf-8")
    parts = []
    for name in VARIABLES:
        match = re.search(rf'^{name}="(.+)"$', source, re.M)
        assert match, f"build.sh does not define {name}"
        parts.append(f'{name}="{match.group(1)}"\n')
    for name in FUNCTIONS:
        match = re.search(rf"^{name}\(\)\s*\{{\n.*?^\}}\n", source, re.M | re.S)
        assert match, f"build.sh does not define {name}()"
        parts.append(match.group(0))
    return f"PARTS_PATH={ROOT}/docker-compose-parts\n" + "".join(parts)


def _run(tmp_path, script, **env):
    shutil.copy(ROOT / "isardvdi.cfg.example", tmp_path / "isardvdi.cfg.example")
    return subprocess.run(
        ["sh", "-c", _script() + script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **env},
    )


def _generate(tmp_path, cfg, parts=WEB):
    (tmp_path / "isardvdi.cfg").write_text(cfg, encoding="utf-8")
    done = _run(
        tmp_path,
        f'flavour_parts(){{ echo "{parts}"; }}\ngenerate_secrets isardvdi.cfg\n',
    )
    assert done.returncode == 0, done.stderr
    text = (tmp_path / "isardvdi.cfg").read_text(encoding="utf-8")
    return {name: re.findall(rf"^{name}=(.*)$", text, re.M) for name in MONITOR}


def _require(tmp_path, flavour, parts, **env):
    return _run(
        tmp_path,
        f'FLAVOUR="{flavour}"\nrequire_secrets isardvdi.cfg {parts}\n',
        **{**OTHER_SECRETS, **env},
    )


def _missing(done):
    return {name for name in MONITOR if name in done.stderr}


@pytest.fixture(autouse=True)
def _needs_sh():
    if shutil.which("sh") is None:
        pytest.skip("build.sh is shell")


def test_the_main_node_generates_every_monitor_password_in_hex_once(tmp_path):
    first = _generate(tmp_path, "FLAVOUR=web\n#MONITOR_READ_PASSWORD=\n")

    for name, values in first.items():
        assert len(values) == 1, name
        assert re.fullmatch(r"[0-9a-f]{64}", values[0]), name
    assert _generate(tmp_path, (tmp_path / "isardvdi.cfg").read_text()) == first


def _warnings(tmp_path, cfg, parts=WEB):
    (tmp_path / "isardvdi.cfg").write_text(cfg, encoding="utf-8")
    done = _run(
        tmp_path,
        f'flavour_parts(){{ echo "{parts}"; }}\ngenerate_secrets isardvdi.cfg\n',
    )
    assert done.returncode == 0, done.stderr
    return {
        re.search(r"own (\w+);", line).group(1): line
        for line in done.stderr.splitlines()
        if "generated a new one" in line
    }


def test_a_new_monitor_password_is_copied_only_where_build_sh_asks_for_it(tmp_path):
    warnings = _warnings(tmp_path, "FLAVOUR=web\n")

    for name in MONITOR:
        assert "every other host" not in warnings[name], name
        assert "asks for it" in warnings[name], name


def test_the_older_secrets_are_still_set_on_every_host(tmp_path):
    warnings = _warnings(tmp_path, "FLAVOUR=web\n")

    for name in OTHER_SECRETS:
        assert "every other host" in warnings[name], name


def test_the_main_node_keeps_the_monitor_passwords_it_has(tmp_path):
    cfg = "FLAVOUR=web\n" + "".join(f"{name}=kept-{name}\n" for name in MONITOR)

    assert _generate(tmp_path, cfg) == {name: [f"kept-{name}"] for name in MONITOR}


def test_a_monitor_node_never_generates_them(tmp_path):
    generated = _generate(tmp_path, "FLAVOUR=monitor\n", parts=MONITOR_NODE)

    assert generated == {name: [] for name in MONITOR}


def test_a_hypervisor_is_asked_only_for_the_write_password(tmp_path):
    done = _require(tmp_path, "hypervisor", HYPERVISOR, REDIS_WORKERS="0")

    assert done.returncode == 1
    assert _missing(done) == {"MONITOR_WRITE_PASSWORD"}


def test_a_hypervisor_with_the_write_password_builds(tmp_path):
    done = _require(
        tmp_path,
        "hypervisor",
        HYPERVISOR,
        REDIS_WORKERS="0",
        MONITOR_WRITE_PASSWORD="0a1b",
    )

    assert done.returncode == 0, done.stderr


def test_a_web_node_without_the_monitor_needs_write_and_read(tmp_path):
    done = _require(tmp_path, "web", WEB)

    assert done.returncode == 1
    assert _missing(done) == {"MONITOR_WRITE_PASSWORD", "MONITOR_READ_PASSWORD"}


def test_the_monitor_node_needs_all_four(tmp_path):
    done = _require(tmp_path, "monitor", MONITOR_NODE)

    assert done.returncode == 1
    assert _missing(done) == set(MONITOR)
    assert "Copy the value from the main node" in done.stderr


@pytest.mark.parametrize(("enabled", "asked"), [("true", True), ("false", False)])
def test_backupninja_needs_the_backup_password_only_for_stats(tmp_path, enabled, asked):
    done = _require(
        tmp_path,
        "backupninja",
        "network backupninja",
        BACKUP_STATS_ENABLED=enabled,
    )

    assert ("MONITOR_BACKUP_PASSWORD" in _missing(done)) is asked
    assert CONSULTA not in _missing(done)


def test_the_monitor_node_is_asked_for_the_consulta_password(tmp_path):
    env = {name: "0a1b" for name in MONITOR if name != CONSULTA}
    done = _require(tmp_path, "monitor", MONITOR_NODE, **env)

    assert done.returncode == 1
    assert _missing(done) == {CONSULTA}


def test_the_monitor_node_with_the_consulta_password_builds(tmp_path):
    env = {name: "0a1b" for name in MONITOR}

    done = _require(tmp_path, "monitor", MONITOR_NODE, **env)

    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("value", ["", "own-consulta"])
def test_the_consulta_password_is_never_asked_where_no_gate_runs(tmp_path, value):
    env = {CONSULTA: value} if value else {}
    for flavour, parts, extra in (
        ("hypervisor", HYPERVISOR, {"REDIS_WORKERS": "0"}),
        ("web", WEB, {}),
        ("backupninja", "network backupninja", {"BACKUP_STATS_ENABLED": "true"}),
    ):
        done = _require(tmp_path, flavour, parts, **extra, **env)

        assert CONSULTA not in done.stderr, flavour


@pytest.mark.parametrize("value", ['with"quote', "with space", "with$dollar", "a/b"])
@pytest.mark.parametrize("name", ["MONITOR_READ_PASSWORD", CONSULTA])
def test_a_monitor_password_with_an_odd_character_stops_the_build(
    tmp_path, name, value
):
    done = _run(tmp_path, "check_secret_charset\n", **{name: value})

    assert done.returncode == 1
    assert name in done.stderr
    assert value not in done.stderr


def test_hex_and_url_safe_monitor_passwords_pass(tmp_path):
    env = {name: f"0a1b2c-{i}._~" for i, name in enumerate(MONITOR)}

    assert _run(tmp_path, "check_secret_charset\n", **env).returncode == 0


def test_the_charset_check_leaves_the_older_secrets_alone(tmp_path):
    done = _run(
        tmp_path,
        "check_secret_charset\n",
        API_ISARDVDI_SECRET="base64/with+and=",
        REDIS_PASSWORD="any thing",
    )

    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "variable,address",
    [
        ("LOKI_ADDRESS", "http://isard-loki:3100"),
        ("VICTORIAMETRICS_ADDRESS", "http://isard-victoriametrics:8428"),
        ("PROMETHEUS_ADDRESS", "http://isard-victoriametrics:8428"),
    ],
)
def test_an_address_behind_the_gate_stops_the_build(tmp_path, variable, address):
    done = _run(tmp_path, "check_monitor_addresses\n", **{variable: address})

    assert done.returncode == 1
    assert "isard-monitor-gate" in done.stderr


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"LOKI_ADDRESS": "http://10.1.2.3:3100"},
        {"VICTORIAMETRICS_ADDRESS": "http://monitor.example:9090"},
        {"LOKI_ADDRESS": "http://isard-monitor-gate:8427"},
    ],
)
def test_addresses_that_reach_the_gate_pass(tmp_path, env):
    assert _run(tmp_path, "check_monitor_addresses\n", **env).returncode == 0


def test_services_that_take_the_whole_cfg_never_see_the_monitor_passwords(tmp_path):
    (tmp_path / ".env").write_text(
        "DOMAIN=example\n"
        + "".join(f"{name}=hidden-{name}\n" for name in MONITOR)
        + "REDIS_PASSWORD=kept\nMONITOR_WRITE_PASSWORD_HINT=kept\n",
        encoding="utf-8",
    )

    done = _run(tmp_path, "write_services_env\n")

    assert done.returncode == 0, done.stderr
    services = (tmp_path / ".env.services").read_text(encoding="utf-8")
    assert "hidden-" not in services
    assert "DOMAIN=example" in services
    assert "REDIS_PASSWORD=kept" in services
    assert "MONITOR_WRITE_PASSWORD_HINT=kept" in services
