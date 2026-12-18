"""Unit tests for the process-local GPU-card pending-start registry."""

from engine.models import _gpu_card_pending as gcp


def setup_function(_):
    gcp.reset()  # isolate tests from the process-global registry


def test_record_then_counts():
    gcp.record("h-83", now=100.0)
    gcp.record("h-83", now=100.0)
    gcp.record("h-84", now=100.0)
    assert gcp.counts(now=100.0) == {"h-83": 2, "h-84": 1}


def test_entries_expire_after_ttl():
    gcp.record("h-83", now=100.0)
    assert gcp.counts(now=100.0 + gcp.EXPIRY_SECONDS + 1) == {}


def test_partial_expiry():
    gcp.record("h-83", now=100.0)
    gcp.record("h-83", now=100.0 + gcp.EXPIRY_SECONDS)  # newer, survives
    got = gcp.counts(now=100.0 + gcp.EXPIRY_SECONDS + 0.5)
    assert got == {"h-83": 1}


def test_record_none_is_noop():
    gcp.record(None, now=100.0)
    assert gcp.counts(now=100.0) == {}
