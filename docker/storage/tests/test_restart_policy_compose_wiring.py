# SPDX-License-Identifier: AGPL-3.0-or-later

"""Services that exit when the DB is not ready yet are restarted by Docker."""

import re
from pathlib import Path

import pytest

_PARTS = Path(__file__).resolve().parents[3] / "docker-compose-parts"
_RESTART = re.compile(r"^    restart:\s*\"?unless-stopped\"?\s*$", re.M)


@pytest.mark.parametrize(
    "part, service",
    [
        ("apiv4.yml", "isard-apiv4"),
        ("authentication.yml", "isard-authentication"),
        ("bastion.yml", "isard-bastion"),
    ],
)
def test_db_readers_restart_unless_stopped(part, service):
    text = (_PARTS / part).read_text(encoding="utf-8")
    assert re.findall(r"^  (isard-[\w-]+):\s*$", text, re.M) == [service]
    assert _RESTART.search(text), f"{service} must restart unless stopped"
