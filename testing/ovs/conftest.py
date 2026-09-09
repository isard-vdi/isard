# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import shutil
import tempfile

import pytest

from .dummy_switch import DummySwitch, ovs_available, ovs_version

pytestmark = pytest.mark.skipif(
    not ovs_available(), reason="needs the Open vSwitch binaries"
)


@pytest.fixture(scope="session")
def ovs():
    return ovs_version()


@pytest.fixture
def switch():
    if not ovs_available():
        pytest.skip("needs the Open vSwitch binaries")
    # Short path on purpose: a unix socket path is capped at ~108 bytes and
    # pytest's tmp_path blows past it.
    rundir = tempfile.mkdtemp(prefix="ovs", dir="/tmp")
    running = DummySwitch(rundir).start()
    try:
        yield running
    finally:
        running.stop()
        shutil.rmtree(rundir, ignore_errors=True)
