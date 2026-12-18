#
#   Copyright © 2026 IsardVDI
#
#   This file is part of IsardVDI.
#
#   IsardVDI is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or (at your
#   option) any later version.
#
#   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
#   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
#   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
#   details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Keep category secrets out of every response: each one becomes ``<key>_set``."""

import copy

PROVIDER_SECRET_KEYS = (
    "password",
    "client_secret",
    "secret",
    "private_key",
    "key_data",
    "token",
)
KNOWN_PROVIDERS = ("local", "ldap", "google", "saml")
BRANDING_DOMAIN_SECRET_KEYS = ("certificate_data",)


def _replace_with_flags(config: dict, keys) -> None:
    """Swap each secret key present in ``config`` for its ``<key>_set`` flag."""
    for key in keys:
        if key in config:
            config[f"{key}_set"] = bool(config.pop(key))


def strip_authentication_secrets(auth):
    """Redact the provider configs of ``auth`` in place and return it."""
    if not isinstance(auth, dict):
        return auth
    for provider_data in auth.values():
        if not isinstance(provider_data, dict):
            continue
        for config in provider_data.values():
            if isinstance(config, dict):
                _replace_with_flags(config, PROVIDER_SECRET_KEYS)
    return auth


def strip_branding_secrets(branding):
    """Redact the branding domain of ``branding`` in place and return it."""
    if not isinstance(branding, dict):
        return branding
    domain = branding.get("domain")
    if isinstance(domain, dict):
        _replace_with_flags(domain, BRANDING_DOMAIN_SECRET_KEYS)
    return branding


def redact_authentication(auth):
    """Return a redacted deep copy of a category ``authentication`` value."""
    return strip_authentication_secrets(copy.deepcopy(auth))


def redact_branding(branding):
    """Return a redacted deep copy of a category ``branding`` value."""
    return strip_branding_secrets(copy.deepcopy(branding))


def redact_category(doc):
    """Return a redacted deep copy of a category row."""
    if not isinstance(doc, dict):
        return doc
    doc = copy.deepcopy(doc)
    if "authentication" in doc:
        strip_authentication_secrets(doc["authentication"])
    if "branding" in doc:
        strip_branding_secrets(doc["branding"])
    return doc


def redact_categories(result):
    """Redact a category row or a list of them."""
    if isinstance(result, list):
        return [redact_category(item) for item in result]
    return redact_category(result)


def redact_secret_keys(value):
    """Return a deep copy with every secret key, at any depth, as ``<key>_set``."""
    if isinstance(value, list):
        return [redact_secret_keys(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        if key in PROVIDER_SECRET_KEYS or key in BRANDING_DOMAIN_SECRET_KEYS:
            out[f"{key}_set"] = bool(item)
        else:
            out[key] = redact_secret_keys(item)
    return out


def category_secret_paths() -> list:
    """Key paths of every known category secret, for leaf-only redaction."""
    paths = [
        ["authentication", provider, f"{provider}_config", key]
        for provider in KNOWN_PROVIDERS
        for key in PROVIDER_SECRET_KEYS
    ]
    paths += [["branding", "domain", key] for key in BRANDING_DOMAIN_SECRET_KEYS]
    return paths
