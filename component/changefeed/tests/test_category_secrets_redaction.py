# SPDX-License-Identifier: AGPL-3.0-or-later
"""Category secrets never reach the redis channel nor the socketio rooms."""

import json

import isardvdi_changefeed.table_changefeed as table_changefeed
import pytest
from isardvdi_changefeed.table_changefeed import REDACT_FIELDS, TableChangefeed

LDAP_PASSWORD = "ldap-bind-marker"
GOOGLE_SECRET = "google-oauth-marker"
CERTIFICATE = "custom-cert-and-key-marker"


def _category():
    return {
        "table": "categories",
        "id": "cat-1",
        "name": "Category",
        "authentication": {
            "ldap": {"ldap_config": {"host": "ldap", "password": LDAP_PASSWORD}},
            "google": {"google_config": {"client_secret": GOOGLE_SECRET}},
            "saml": {"saml_config": {"metadata_url": "https://idp"}},
        },
        "branding": {
            "domain": {
                "enabled": True,
                "name": "brand.example.com",
                "certificate_source": "custom",
                "certificate_data": CERTIFICATE,
            }
        },
    }


class _FakeRedis:
    def __init__(self):
        self.published = []

    async def publish(self, channel, payload):
        self.published.append((channel, payload))

    async def xadd(self, *a, **kw):
        pass


class _JsonSubscriber:
    @staticmethod
    def serialize(change):
        return json.dumps(change)


def test_categories_redact_every_stored_secret():
    paths = REDACT_FIELDS["categories"]

    assert ["authentication", "ldap", "ldap_config", "password"] in paths
    assert ["authentication", "google", "google_config", "client_secret"] in paths
    assert ["branding", "domain", "certificate_data"] in paths


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["new_val", "old_val"])
async def test_published_category_change_carries_no_secret(monkeypatch, side):
    redis = _FakeRedis()
    tcf = TableChangefeed(tables=[{"table": "categories"}], redis=redis)
    monkeypatch.setitem(
        table_changefeed.TABLE_TO_SUBSCRIBER, "categories", _JsonSubscriber
    )
    change = {"new_val": None, "old_val": None, side: _category()}

    await tcf._publish_change(change)

    assert len(redis.published) == 1
    channel, payload = redis.published[0]
    assert channel == "categories"
    for secret in (LDAP_PASSWORD, GOOGLE_SECRET, CERTIFICATE):
        assert secret not in payload
    published = json.loads(payload)[side]
    assert published["authentication"]["ldap"]["ldap_config"] == {"host": "ldap"}
    assert published["branding"]["domain"]["name"] == "brand.example.com"
