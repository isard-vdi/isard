# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plan-boundary GPU warnings must carry their text in the job kwargs."""

import copy
from datetime import datetime, timedelta

import pytz


def _registered_jobs(monkeypatch):
    from isardvdi_common.helpers import scheduler as mod

    jobs = []
    monkeypatch.setattr(
        mod,
        "_post_advanced_date",
        lambda type_, action, data: jobs.append((action, copy.deepcopy(data))),
    )
    start = (datetime.now(pytz.UTC) + timedelta(hours=1)).replace(microsecond=0)
    mod.Scheduler.bookings_schedule_subitem(
        "plan-1", "gpus", "card-1", "NVIDIA-H200NVL-passthrough", start
    )
    return jobs


def test_both_gpu_warnings_carry_their_message_in_kwargs(monkeypatch):
    jobs = _registered_jobs(monkeypatch)
    notify = {d["id"]: d["kwargs"] for a, d in jobs if a == "gpu_desktops_notify"}
    assert set(notify) == {"plan-1.gpu_user_advice-15", "plan-1.gpu_user_advice-5"}
    assert "15 minutes" in notify["plan-1.gpu_user_advice-15"]["message"]
    assert "5 minutes" in notify["plan-1.gpu_user_advice-5"]["message"]
    for kwargs in notify.values():
        assert kwargs["item_id"] == "card-1"


def test_destroy_and_profile_jobs_get_no_message(monkeypatch):
    jobs = _registered_jobs(monkeypatch)
    others = [d["kwargs"] for a, d in jobs if a != "gpu_desktops_notify"]
    assert len(others) == 2
    for kwargs in others:
        assert "message" not in kwargs
        assert kwargs["subitem_id"] == "NVIDIA-H200NVL-passthrough"
