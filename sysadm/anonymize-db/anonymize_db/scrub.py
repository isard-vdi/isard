"""Per-table scrubbers + a defensive recursive sweep.

Operates on already-parsed JSON (lists of dicts loaded from
`<dump>/<db>/<table>.json`). Returns the scrubbed list and a count of
fields touched (for `--dry-run` reporting).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import re
import secrets
from collections.abc import Callable
from functools import partial
from typing import Any

import bcrypt
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from faker import Faker

log = logging.getLogger(__name__)

# Built-in admin must stay loginable in dev; it shares the run's user password.
ADMIN_ID = "local-default-admin-admin"

# Default guest_properties.credentials kept verbatim (matches the well-known
# IsardVDI demo VM credentials so dev viewers still work out of the box).
GUEST_DEFAULT_USERNAME = "isard"
GUEST_DEFAULT_PASSWORD = "pirineus"

# Keys whose value is sensitive when found anywhere in the tree.
# The optional `<word>_` / `<word>-` prefix is what makes this a net rather than
# a list: a fully anchored alternation misses every composite name a new field
# can be given (`smtp_password`, `bind_password`, `refresh_token`, `api_token`).
# Excluded names are FK-like ids and a few known non-sensitive keys.
_SENSITIVE_KEY_RE = re.compile(
    r"^(?:[a-z0-9]+[_-])?"
    r"(?:password|passwd|passphrase|secret|client_secret|api_key|api-key|"
    r"private_key|private_code|access_key|secret_key|bearer|token|"
    r"auth_token|access_token)$",
    re.IGNORECASE,
)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
_PATH_FIXED_COMPONENTS = frozenset(
    {
        "",
        ".",
        "..",
        "isard",
        "storage_pools",
        "default",
        "groups",
        "templates",
        "desktops",
        "bases",
        "media",
        "volatile",
        "backups",
        "local",
        "ldap",
        "saml",
        "google",
    }
)
_DISK_EXTENSIONS = frozenset(
    {"qcow2", "qcow", "raw", "img", "iso", "vmdk", "vdi", "vhd", "vhdx", "fd"}
)
_EXT = "(?:" + "|".join(sorted(_DISK_EXTENSIONS)) + ")"
_DISK_ROOTS = "groups|templates|desktops|bases|media|volatile|backups|storage_pools"
_REL_DISK_PATH_RE = re.compile(
    rf"^(?:(?:{_DISK_ROOTS})/.+|(?:[^/\n]+/)+[^/\n]+\.{_EXT})$", re.I
)
_DISK_REF_KEYS = frozenset(
    {
        "id",
        "storage_id",
        "directory_path",
        "file",
        "filename",
        "backing-filename",
        "full-backing-filename",
        "parent",
    }
)
_PATH_KEYS = _DISK_REF_KEYS | {"path", "mountpoint"}
_ROOT = "/isard/"
_PATH_STOP_RE = re.compile(r"[\n\"<>]")
_PATH_WORD_RE = re.compile(r"[^\s'\",;:|()\[\]{}<>]*")
_PATH_CLOSE_RE = re.compile(rf"/|\.{_EXT}\b|:(?=\s|$)", re.I)
_QUOTE_END_RE = re.compile(r"'(?!\w)")
_PATH_PREFIX_RE = re.compile(r"([\"'])[^\s\"'<>=]*$")
_PUBLIC_REPO_RE = re.compile(
    r"(?:^|[\s\"'(=])(?:https?://)?(?:registry\.)?gitlab\.com$", re.I
)
_EXCLUDED_TOKEN_KEYS = {
    "email_verification_token",  # already handled in users scrubber
    "password_reset_token",  # already handled in users scrubber
    "password_history",  # handled in users scrubber
    "password_last_updated",  # timestamp, not a secret
}


class IdRemap:
    """Records old→new value rewrites so a final cross-table pass can fix
    any other table that stored the old value (referential consistency).

    Namespaces are closed value sets (e.g. user.uid, category.uid). A leaf
    string equal to a known old value is replaced with its mapped new value.
    Lookup checks namespaces in insertion order; first hit wins.
    """

    def __init__(self):
        self.maps: dict[str, dict[str, str]] = {}

    # Minimum length for a value to be eligible for cross-table rewriting.
    # Short strings (e.g. "admin", "iso", "ide", "default") collide with
    # catalog table primary keys; never register them.
    MIN_REMAP_LEN = 12

    def remap(self, namespace: str, old: str, new: str) -> str:
        if (
            isinstance(old, str)
            and old
            and old != new
            and len(old) >= self.MIN_REMAP_LEN
        ):
            self.maps.setdefault(namespace, {})[old] = new
        return new

    def lookup(self, value: str) -> str | None:
        for m in self.maps.values():
            if value in m:
                return m[value]
        return None


class Scrubber:
    """Holds the deterministic state used by all scrubbers."""

    def __init__(self, seed: int = 0, user_password: str | None = None):
        self.user_password = user_password or secrets.token_urlsafe(18)
        self.faker = Faker()
        self.faker.seed_instance(seed)
        self._bcrypt_cache: dict[str, str] = {}
        self.counts: dict[str, int] = {}
        self.remap = IdRemap()
        self._hyp_aliases: dict[str, str] = {}
        self._mac_aliases: dict[str, str] = {}
        # Per-run key so the mapping cannot be reversed from the output alone.
        self._mac_key = secrets.token_bytes(16)
        self._path_key = secrets.token_bytes(16)
        self._path_known: set[str] = set(_PATH_FIXED_COMPONENTS)
        self._path_logins: dict[str, str] = {}
        self._path_cache: dict[str, str] = {}
        self._disk_ids: set[str] = set()
        self._odd_count = -1
        self._odd_re: re.Pattern | None = None

    # ---- helpers ----
    def _bump(self, table: str, n: int = 1) -> None:
        self.counts[table] = self.counts.get(table, 0) + n

    def _bcrypt(self, plaintext: str) -> str:
        if plaintext not in self._bcrypt_cache:
            self._bcrypt_cache[plaintext] = bcrypt.hashpw(
                plaintext.encode(), bcrypt.gensalt(rounds=10)
            ).decode()
        return self._bcrypt_cache[plaintext]

    @staticmethod
    def _wg_keypair() -> tuple[str, str]:
        priv = X25519PrivateKey.generate()
        priv_raw = priv.private_bytes_raw()
        pub_raw = priv.public_key().public_bytes_raw()
        return (
            base64.b64encode(priv_raw).decode(),
            base64.b64encode(pub_raw).decode(),
        )

    def _mac_alias(self, mac: str) -> str:
        """Replacement for one real MAC, in the locally-administered `02:` range.

        Keyed on the address itself rather than on the row's position: the cli
        streams each table one document at a time, so a position-derived value
        collides across every row. One interface is described in the hardware
        block, in create_dict and in the libvirt xml, and all three must land on
        the same replacement or a restored database contradicts itself.
        """
        alias = self._mac_aliases.get(mac)
        if alias is None:
            digest = hashlib.blake2b(
                mac.encode(), digest_size=5, key=self._mac_key
            ).digest()
            alias = "02:" + ":".join(f"{b:02x}" for b in digest)
            self._mac_aliases[mac] = alias
        return alias

    def _scrub_interface_macs(self, hardware: Any) -> None:
        if not isinstance(hardware, dict):
            return
        for ifc in hardware.get("interfaces") or []:
            if isinstance(ifc, dict) and isinstance(ifc.get("mac"), str):
                ifc["mac"] = self._mac_alias(ifc["mac"])

    def _path_alias(self, value: str) -> str:
        digest = hmac.new(self._path_key, value.encode(), hashlib.sha256)
        return f"x-{digest.hexdigest()[:12]}"

    def _path_component(self, comp: str) -> str:
        comp = html.unescape(comp)
        if comp in self._path_known or _UUID_RE.match(comp):
            return comp
        if comp in self._path_logins:
            return self._path_logins[comp]
        stem, dot, ext = comp.rpartition(".")
        if dot and stem and ext.lower() in _DISK_EXTENSIONS:
            if stem in self._path_known or _UUID_RE.match(stem):
                return comp
            new_stem = self._path_logins.get(stem) or self._path_alias(stem)
            return f"{new_stem}.{ext}"
        return self._path_alias(comp)

    def anon_disk_path(self, path: str) -> str:
        """Rewrite every path component that is not structure, a uuid or a known id."""
        new = self._path_cache.get(path)
        if new is None:
            new = "/".join(self._path_component(c) for c in path.split("/"))
            self._path_cache[path] = new
        return new

    def _path_end(self, value: str, start: int, stop: int) -> int:
        """End of the disk path at `start`; a name may hold blanks, quotes or commas."""
        hard = _PATH_STOP_RE.search(value, start, stop)
        stop = hard.start() if hard else stop
        if hard and value[stop - 1] == "\\":
            stop -= 1
        before = _PATH_PREFIX_RE.search(value[max(0, start - 200) : start])
        opening = before.group(1) if before else ""
        if opening == '"':
            return stop
        if opening == "'":
            quote = _QUOTE_END_RE.search(value, start, stop)
            return quote.start() if quote else stop
        pos = start + len(_ROOT)
        while True:
            end = _PATH_WORD_RE.match(value, pos, stop).end()
            if value[pos:end].rpartition(".")[2].lower() in _DISK_EXTENSIONS:
                return end
            close = _PATH_CLOSE_RE.search(value, end, stop)
            in_name = close is not None and not value[close.start() - 1].isspace()
            if in_name and close.group() == "/":
                pos = close.end()
            elif in_name and close.group() != ":":
                return close.end()
            elif _UUID_RE.match(value[pos:end].rpartition("/")[2]):
                return end
            else:
                tail = value[end : close.start() if close else stop]
                return end + len(tail.rstrip())

    def _anon_disk_paths_in(self, value: str) -> str:
        odd = self._odd_login_re()
        if odd is not None:
            value = odd.sub(
                lambda m: "/" + self._path_logins[html.unescape(m.group(1))], value
            )
        out, done = [], 0
        start = value.find(_ROOT)
        while start >= 0:
            following = value.find(_ROOT, start + len(_ROOT) - 1)
            end = self._path_end(
                value, start, following if following >= 0 else len(value)
            )
            path = value[start:end]
            parts = path.split("/")
            public = (
                parts[2] not in _PATH_FIXED_COMPONENTS
                and _PUBLIC_REPO_RE.search(value[max(0, start - 40) : start])
                and not any(c in self._path_logins for c in parts)
            )
            if not public:
                out += [value[done:start], self.anon_disk_path(path)]
                done = end
            start = following
        out.append(value[done:])
        return "".join(out)

    def _odd_login_re(self) -> re.Pattern | None:
        """Matcher for registered logins a path cannot be split around."""
        if self._odd_count != len(self._path_logins):
            self._odd_count = len(self._path_logins)
            self._path_known.update(self._path_logins.values())
            odd = {v for v in self._path_logins if not _PATH_WORD_RE.fullmatch(v)}
            odd |= {html.escape(v).replace("&#x27;", "&apos;") for v in odd}
            alts = "|".join(re.escape(v) for v in sorted(odd, key=len, reverse=True))
            self._odd_re = re.compile(rf"/({alts})(?!\w)") if odd else None
        return self._odd_re

    def _is_rootless_disk_path(self, key: Any, value: str) -> bool:
        if "://" in value:
            return False
        if (
            key in _DISK_REF_KEYS
            or value in self._disk_ids
            or _REL_DISK_PATH_RE.match(value)
        ):
            return True
        parts = value.split("/")
        return len(parts) > 2 and any(c in self._path_logins for c in parts)

    def _anon_path_leaf(self, key: Any, value: str) -> str:
        if key in _PATH_KEYS and not _PATH_STOP_RE.search(value) and "{" not in value:
            at = value.index(_ROOT)
            return value[:at] + self.anon_disk_path(value[at:])
        return self._anon_disk_paths_in(value)

    # ---- defensive sweep ----
    def defensive_sweep(self, table: str, obj: Any, _path: tuple[str, ...] = ()) -> Any:
        if isinstance(obj, dict):
            # Special case: leave guest_properties.credentials untouched here.
            # The per-table scrubber for `domains` rewrites it to a known
            # demo guest default so dev viewers work out of the box.
            if (
                _path
                and _path[-1] == "credentials"
                and len(_path) >= 2
                and _path[-2] == "guest_properties"
            ):
                return obj
            for k, v in list(obj.items()):
                if (
                    isinstance(k, str)
                    and k not in _EXCLUDED_TOKEN_KEYS
                    and _SENSITIVE_KEY_RE.match(k)
                    and isinstance(v, (str, bytes))
                    and v not in ("", None)
                ):
                    # Replace with a fresh non-empty token so consumers that
                    # check truthiness still see a populated field, but the
                    # value bears no relation to the original secret.
                    obj[k] = f"anon-{secrets.token_urlsafe(12)}"
                    self._bump(table)
                else:
                    obj[k] = self.defensive_sweep(table, v, _path + (k,))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                obj[i] = self.defensive_sweep(table, v, _path)
        return obj

    # ---- per-table scrubbers ----
    def _scrub_wireguard(self, vpn_block: Any) -> None:
        """Scrub a wireguard sub-tree wherever it appears.

        Regenerates keypair, blanks Address / endpoint / remote_ip /
        remote_port. Safe to call on missing/partial blocks.
        """
        if not isinstance(vpn_block, dict):
            return
        wg = vpn_block.get("wireguard")
        if not isinstance(wg, dict):
            return
        if isinstance(wg.get("keys"), dict):
            priv, pub = self._wg_keypair()
            wg["keys"]["private"] = priv
            wg["keys"]["public"] = pub
        for k in ("Address", "address", "endpoint", "remote_ip", "remote_port"):
            if k in wg:
                wg[k] = None

    def users(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            uid = r.get("id", "")
            short = uid[:8] if uid else self.faker.pystr(8, 8)
            r["password"] = self._bcrypt(self.user_password)
            if uid != ADMIN_ID:
                # email, name, username and uid are all registered for the
                # final cross-table rewrite pass, so anywhere IsardVDI
                # denormalizes them by value (e.g. domains.username, owner_*
                # snapshots, the user_storage sub-doc) receives the SAME
                # replacement. IdRemap only registers values >= MIN_REMAP_LEN
                # (12) and the rewrite replaces whole string leaves only, so
                # short catalog ids (e.g. roles.id "advanced") cannot collide.
                old_email = r.get("email")
                if isinstance(old_email, str) and old_email:
                    self._path_logins[old_email] = f"user-{short}@example.test"
                r["email"] = self.remap.remap(
                    "user.email",
                    old_email if isinstance(old_email, str) else "",
                    f"user-{short}@example.test",
                )
                old_name = r.get("name")
                r["name"] = self.remap.remap(
                    "user.name",
                    old_name if isinstance(old_name, str) else "",
                    self.faker.name(),
                )
                r["photo"] = ""
                for key in ("username", "uid"):
                    if isinstance(r.get(key), str):
                        if r[key]:
                            self._path_logins[r[key]] = f"user-{short}"
                        r[key] = self.remap.remap(
                            f"user.{key}", r[key], f"user-{short}"
                        )
            else:
                for key in ("username", "uid"):
                    if isinstance(r.get(key), str):
                        self._path_known.add(r[key])
            r["password_history"] = []
            r["password_reset_token"] = ""
            r["email_verification_token"] = ""
            r["email_verified"] = True
            r["api_key"] = ""
            r["accessed"] = 0
            if isinstance(r.get("bastion_ssh_key"), str):
                r["bastion_ssh_key"] = ""
            # Admin-authored free-text note about the person.
            if isinstance(r.get("description"), str):
                r["description"] = ""
            # The user_storage sub-doc (Nextcloud sync) mirrors the user's
            # email and real name (displayname). Re-point them at the already
            # scrubbed values so no PII survives and they stay consistent with
            # the top-level fields. `password`/`quota` here are handled by the
            # defensive sweep / left untouched respectively.
            us = r.get("user_storage")
            if isinstance(us, dict):
                if isinstance(us.get("email"), str) and isinstance(r.get("email"), str):
                    us["email"] = r["email"]
                if isinstance(us.get("displayname"), str) and isinstance(
                    r.get("name"), str
                ):
                    us["displayname"] = r["name"]
            self._scrub_wireguard(r.get("vpn"))
            self._bump("users")
        return rows

    def _scrub_domain(self, r: dict, i: int) -> None:
        """Scrub one domain object in place. Reused for embedded domain
        snapshots — e.g. storage.last_domain_attached, which is a full domain
        carrying the owner username/email, name, viewer secrets, guest creds
        and libvirt xml."""
        from .xml_scrub import scrub_libvirt_xml

        uid = r.get("id", "")
        short = uid[:8] if uid else f"{i}"
        r["name"] = f"desktop-{short}"
        r["description"] = ""
        r["hyp_started"] = False
        r["history_domain"] = []
        # Denormalized owner username: derive from the `user` FK so it
        # equals the owner's scrubbed users.username (user-<user_id8>),
        # NOT the domain id. Falls back to the domain id only if the FK
        # is missing.
        if isinstance(r.get("username"), str):
            owner = r.get("user")
            owner8 = owner[:8] if isinstance(owner, str) and owner else short
            r["username"] = f"user-{owner8}"
        # `tag` is deployments.id, read through the domains `tag` secondary
        # index — a uuid, not identity. Preserve it; rebuild the denormalized
        # `tag_name` from it so it matches the scrubbed deployments.name.
        if isinstance(r.get("tag_name"), str):
            tag = r.get("tag")
            r["tag_name"] = (
                f"deployment-{tag[:8]}" if isinstance(tag, str) and tag else ""
            )
        if isinstance(r.get("jumperurl"), str):
            r["jumperurl"] = secrets.token_urlsafe(16)
        cd = r.get("create_dict")
        for sub in cd if isinstance(cd, list) else [cd]:
            if not isinstance(sub, dict):
                continue
            if isinstance(sub.get("name"), str):
                sub["name"] = r["name"]
            if isinstance(sub.get("description"), str):
                sub["description"] = ""
            hw = sub.get("hardware") or {}
            if isinstance(hw, dict):
                for snap_key in ("interfaces", "isos", "floppies"):
                    snap = hw.get(snap_key)
                    if isinstance(snap, list):
                        for s in snap:
                            if not isinstance(s, dict):
                                continue
                            if isinstance(s.get("name"), str):
                                s["name"] = ""
                            if isinstance(s.get("description"), str):
                                s["description"] = ""
        # `hardware` block at the top level mirrors create_dict.hardware
        hw = r.get("hardware")
        if isinstance(hw, dict):
            for snap_key in ("interfaces", "isos", "floppies"):
                snap = hw.get(snap_key)
                if isinstance(snap, list):
                    for s in snap:
                        if not isinstance(s, dict):
                            continue
                        if isinstance(s.get("name"), str):
                            s["name"] = ""
                        if isinstance(s.get("description"), str):
                            s["description"] = ""
        v = r.get("viewer")
        if isinstance(v, dict):
            for k in list(v.keys()):
                if k in {
                    "guest_ip",
                    "session_id",
                    "passwd",
                    "ticket",
                    "tls_port",
                    "port",
                }:
                    v[k] = None
            tls = v.get("tls")
            if isinstance(tls, dict):
                for k in ("certificate", "server-cert", "host-subject", "key"):
                    if k in tls:
                        tls[k] = ""
        gp = r.get("guest_properties") or {}
        if isinstance(gp.get("credentials"), dict):
            gp["credentials"] = {
                "username": GUEST_DEFAULT_USERNAME,
                "password": GUEST_DEFAULT_PASSWORD,
            }
        # Bastion SSH config: each authorized_key's comment is typically the
        # owner's email (ssh-ed25519 AAAA... user@host).
        ssh = r.get("ssh")
        if isinstance(ssh, dict) and isinstance(ssh.get("authorized_keys"), list):
            ssh["authorized_keys"] = []
        # The same interface is described in the top-level hardware block, in
        # create_dict and in the libvirt xml; `_mac_alias` keeps all three in
        # agreement.
        self._scrub_interface_macs(r.get("hardware"))
        cd = r.get("create_dict")
        for sub in cd if isinstance(cd, list) else [cd]:
            if isinstance(sub, dict):
                self._scrub_interface_macs(sub.get("hardware"))
        xml = r.get("xml")
        if isinstance(xml, str) and xml:
            r["xml"] = scrub_libvirt_xml(xml, self._mac_alias)

    def domains(self, rows: list[dict]) -> list[dict]:
        for i, r in enumerate(rows):
            self._scrub_domain(r, i)
            self._bump("domains")
        return rows

    def storage(self, rows: list[dict]) -> list[dict]:
        # Paths are rewritten in the cross-table pass, once every login is known.
        for i, r in enumerate(rows):
            if isinstance(r.get("id"), str):
                self._disk_ids.add(r["id"])
            lda = r.get("last_domain_attached")
            if isinstance(lda, dict):
                self._scrub_domain(lda, i)
            self._bump("storage")
        return rows

    def usage_consumption(self, rows: list[dict]) -> list[dict]:
        # `item_name` denormalizes the consumed item's name; for user/desktop
        # items that is the owner email or login (PII), and it survives for
        # deleted users. Rebuild it from the non-PII item_type + item_id.
        for r in rows:
            if isinstance(r.get("item_name"), str):
                it = r.get("item_type") or "item"
                iid = r.get("item_id")
                r["item_name"] = (
                    f"{it}-{iid[:8]}" if isinstance(iid, str) and iid else ""
                )
            self._bump("usage_consumption")
        return rows

    def _drop_table(self, name: str, rows: list[dict]) -> list[dict]:
        n = len(rows)
        if n:
            self._bump(name, n)
        return []

    def hypervisors(self, rows):
        # Hostnames, VPN endpoints, hardware identifiers all leak site
        # topology. Local dev recreates them on first `isard-engine` boot.
        return self._drop_table("hypervisors", rows)

    def vgpus(self, rows):
        # Discovered vGPU devices, tied to a real hypervisor. Drop.
        return self._drop_table("vgpus", rows)

    def gpus(self, rows):
        # Auto-discovered physical GPUs (id prefix `auto-`). Drop.
        return self._drop_table("gpus", rows)

    def engine(self, rows):
        # Runtime thread state referencing real hypervisor names.
        return self._drop_table("engine", rows)

    def hypervisors_pools(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            v = r.get("viewer")
            if isinstance(v, dict):
                for k in ("certificate", "server-cert", "host-subject"):
                    if k in v:
                        v[k] = ""
            self._bump("hypervisors_pools")
        return rows

    def targets(self, rows: list[dict]) -> list[dict]:
        for i, r in enumerate(rows):
            tid = r.get("id", "") or f"{i}"
            ssh = r.get("ssh")
            if isinstance(ssh, dict) and "authorized_keys" in ssh:
                ssh["authorized_keys"] = []
            # Public bastion hostnames: a user-chosen label on the install's
            # own domain. `desktop_id` / `user_id` are FKs and stay.
            doms = r.get("domains")
            if isinstance(doms, list):
                r["domains"] = [
                    f"target-{tid[:8]}-{j}.example.test" for j in range(len(doms))
                ]
            self._bump("targets")
        return rows

    def user_storage(self, rows: list[dict]) -> list[dict]:
        # Storage-provider rows (Nextcloud/WebDAV), not per-user data — the
        # users.user_storage sub-doc is handled in users(). `password` is
        # already covered by the defensive sweep; the URL names the customer's
        # server and `user` is an admin account.
        for i, r in enumerate(rows):
            pid = r.get("id", "") or f"{i}"
            if isinstance(r.get("urlprefix"), str):
                r["urlprefix"] = f"https://storage-{pid[:8]}.example.test"
            if isinstance(r.get("user"), str):
                r["user"] = "storage-admin"
            self._bump("user_storage")
        return rows

    def secrets(self, rows: list[dict]) -> list[dict]:
        n = len(rows)
        if n:
            self._bump("secrets", n)
        return []

    def remotevpn(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            rid = r.get("id", "")
            short = rid[:8] if rid else self.faker.pystr(8, 8)
            if isinstance(r.get("name"), str):
                r["name"] = f"vpn-{short}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            self._scrub_wireguard(r.get("vpn"))
            self._bump("remotevpn")
        return rows

    def media(self, rows: list[dict]) -> list[dict]:
        for i, r in enumerate(rows):
            mid = r.get("id", "")
            short = mid[:8] if mid else f"{i}"
            r["url-web"] = ""
            r["url-isard"] = False
            if isinstance(r.get("name"), str):
                r["name"] = f"media-{short}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            if isinstance(r.get("path"), str):
                r["path"] = f"anon/{short}"
            if isinstance(r.get("path_downloaded"), str):
                new_pd = f"/isard/media/{mid}" if mid else ""
                r["path_downloaded"] = self.remap.remap(
                    "media.path_downloaded", r["path_downloaded"], new_pd
                )
            if isinstance(r.get("username"), str):
                r["username"] = "admin"
            self._bump("media")
        return rows

    # ---- authentication provider configs ----
    # Field names come from `authentication/model/config.go` (LDAPConfig,
    # SAMLConfig, GoogleConfig) — the authoritative shape. The pydantic
    # schemas and the frontend name some of these differently; writing this
    # against those is how `idp_url` / `x509cert` ended up here scrubbing keys
    # the database never had.
    #
    # The SAME three blocks appear twice: globally under `config.auth.<p>` and
    # per category under `categories[].authentication.<p>`. `_scrub_provider_configs`
    # walks the whole tree so both are covered by one rule, and so a future
    # nesting change cannot silently drop coverage.
    #
    # Only free strings a customer fills in are replaced. Booleans, enums, the
    # `field_*` directory-attribute mappings and `role_default` are schema
    # shape, not identity, and stay — a dev restore should still exercise the
    # same code paths.
    _PROVIDER_CONFIG_FIXED: dict[str, dict[str, str]] = {
        "ldap_config": {
            "name": "ldap",
            "host": "ldap.example.test",
            "bind_dn": "cn=anon,dc=example,dc=test",
            "base_search": "dc=example,dc=test",
            "filter": "(&(objectClass=person)(uid=%s))",
            "role_list_search_base": "dc=example,dc=test",
            "role_list_filter": "(&(objectClass=posixGroup)(memberUid=%s))",
        },
        "saml_config": {
            "name": "saml",
            "metadata_url": "https://idp.example.test/metadata",
            "metadata_file": "",
            "entity_id": "https://isard.example.test/saml",
            "key_file": "",
            "cert_file": "",
            "logout_redirect_url": "",
        },
        "google_config": {
            "name": "google",
            "client_id": "000000000000-anonymized.apps.googleusercontent.com",
        },
    }
    # Group/role identifiers a customer pastes in: real AD group DNs or SSO
    # role names. Emptied — the auth provider is unusable in dev anyway, and
    # nothing else in the database joins on them.
    _PROVIDER_CONFIG_BLANK = (
        "role_admin_ids",
        "role_manager_ids",
        "role_advanced_ids",
        "role_user_ids",
    )
    # Customer-authored regexes are the one place org patterns get pasted
    # (`^(ACME-.*)$`, `^acme-corp\.cat$`). Reset to the schema default.
    _PROVIDER_CONFIG_REGEX_DEFAULT = ".*"

    def _scrub_provider_config(self, kind: str, cfg: dict) -> None:
        for key, value in self._PROVIDER_CONFIG_FIXED[kind].items():
            if key in cfg and cfg[key]:
                cfg[key] = value
        for key in self._PROVIDER_CONFIG_BLANK:
            if isinstance(cfg.get(key), str) and cfg[key]:
                cfg[key] = ""
            elif isinstance(cfg.get(key), list) and cfg[key]:
                cfg[key] = []
        for key, value in list(cfg.items()):
            if key.startswith("regex_") and isinstance(value, str) and value:
                cfg[key] = self._PROVIDER_CONFIG_REGEX_DEFAULT
        # `password` / `client_secret` are already gone via the defensive
        # sweep; re-assert them here so this function is correct on its own.
        for key in ("password", "client_secret"):
            if isinstance(cfg.get(key), str) and cfg[key]:
                cfg[key] = f"anon-{secrets.token_urlsafe(12)}"

    def _scrub_provider_configs(self, obj: Any) -> None:
        """Scrub every `{ldap,saml,google}_config` block found anywhere in the
        tree — the global `config.auth.*` copy and the per-category
        `categories[].authentication.*` copy alike."""
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in self._PROVIDER_CONFIG_FIXED and isinstance(v, dict):
                    self._scrub_provider_config(k, v)
                else:
                    self._scrub_provider_configs(v)
        elif isinstance(obj, list):
            for v in obj:
                self._scrub_provider_configs(v)

    @staticmethod
    def _blank_email_domain_restrictions(obj: Any) -> None:
        """Rewrite every `email_domain_restriction.allowed` list found anywhere
        in the tree (real path is authentication.{ldap,saml,...}.
        email_domain_restriction.allowed) — those allowed SSO domains identify
        the customer organisation."""
        if isinstance(obj, dict):
            for k, v in obj.items():
                if (
                    k == "email_domain_restriction"
                    and isinstance(v, dict)
                    and isinstance(v.get("allowed"), list)
                ):
                    v["allowed"] = ["example.test"] if v["allowed"] else []
                else:
                    Scrubber._blank_email_domain_restrictions(v)
        elif isinstance(obj, list):
            for v in obj:
                Scrubber._blank_email_domain_restrictions(v)

    def categories(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            cid = r.get("id", "") or self.faker.pystr(8, 8)
            self._path_known.add(cid)
            # Allowed SSO/registration email domains identify the customer org.
            # Applies to the default category too (before the early-continue).
            self._blank_email_domain_restrictions(r)
            # A category may carry its own copy of the LDAP/SAML/Google config
            # (`config_source: "custom"`), holding the customer's directory
            # host, the service account DN and the IdP endpoints. Same rule as
            # the global block, and likewise before the early-continue.
            self._scrub_provider_configs(r.get("authentication"))
            # A category can also carry its own login banners, the per-category
            # twin of config.login. Same operator-authored copy, same rule, and
            # like the email domain restriction it applies to the default
            # category too — hence before the early-continue.
            self._blank_login_free_text(r.get("login_notification"))
            # The category's own bastion hostname, same class as branding.domain.
            if isinstance(r.get("bastion_domain"), str) and r["bastion_domain"]:
                r["bastion_domain"] = ""
            if cid == "default":
                # built-in default category: names public, but its uid may
                # still hold an SSO-mapped value (e.g. `Isard_Admins`).
                if isinstance(r.get("uid"), str):
                    r["uid"] = self.remap.remap("category.uid", r["uid"], cid)
                continue
            if isinstance(r.get("name"), str):
                r["name"] = f"category-{cid}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            if isinstance(r.get("custom_url_name"), str):
                r["custom_url_name"] = cid
            if isinstance(r.get("uid"), str):
                r["uid"] = self.remap.remap("category.uid", r["uid"], cid)
            br = r.get("branding") or {}
            dom = br.get("domain") if isinstance(br, dict) else None
            if isinstance(dom, dict) and isinstance(dom.get("name"), str):
                dom["name"] = ""
            self._bump("categories")
        return rows

    def groups(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            gid = r.get("id", "") or self.faker.pystr(8, 8)
            self._path_known.add(gid)
            if isinstance(r.get("name"), str):
                r["name"] = f"group-{gid[:12]}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            if isinstance(r.get("uid"), str):
                r["uid"] = self.remap.remap("group.uid", r["uid"], gid)
            self._bump("groups")
        return rows

    def deployments(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            did = r.get("id", "") or self.faker.pystr(8, 8)
            short = did[:8]
            if isinstance(r.get("name"), str):
                r["name"] = f"deployment-{short}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            if isinstance(r.get("tag_name"), str):
                r["tag_name"] = f"deployment-{short}"
            cd = r.get("create_dict")
            for sub in cd if isinstance(cd, list) else [cd]:
                if not isinstance(sub, dict):
                    continue
                if isinstance(sub.get("name"), str):
                    sub["name"] = f"deployment-{short}"
                if isinstance(sub.get("description"), str):
                    sub["description"] = ""
                gp = sub.get("guest_properties")
                if isinstance(gp, dict) and isinstance(gp.get("credentials"), dict):
                    gp["credentials"] = {
                        "username": GUEST_DEFAULT_USERNAME,
                        "password": GUEST_DEFAULT_PASSWORD,
                    }
            self._bump("deployments")
        return rows

    def notifications_data(self, rows: list[dict]) -> list[dict]:
        # `vars`: snapshotted user text; keys and non-strings stay so templates format.
        for r in rows:
            v = r.get("vars")
            if isinstance(v, dict):
                for k in list(v.keys()):
                    if isinstance(v[k], str):
                        v[k] = ""
            self._bump("notifications_data")
        return rows

    def bookings(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            if isinstance(r.get("title"), str):
                r["title"] = ""
            self._bump("bookings")
        return rows

    def interfaces(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            iid = r.get("id", "") or self.faker.pystr(8, 8)
            if isinstance(r.get("name"), str):
                r["name"] = f"iface-{iid[:12]}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            self._bump("interfaces")
        return rows

    def vouchers(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            if "code" in r:
                r["code"] = secrets.token_urlsafe(16)
            self._bump("vouchers")
        return rows

    def users_migrations(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            if "token" in r:
                r["token"] = secrets.token_urlsafe(32)
            self._bump("users_migrations")
        return rows

    # Keys whose string values get blanked anywhere in recycle_bin nested trees.
    # Exact names first, then anchored suffixes for the `owner_user_name` /
    # `guest_ip` family. Anchoring matters: an unanchored `ip` alternative also
    # matches `chipset` and `clipboard`, which carry no identity.
    _RB_BLANK_KEYS = frozenset(
        {
            "authorized_keys",
            "certificate",
            "description",
            "host-subject",
            "jumperurl",
            "password_history",
            "server-cert",
        }
    )
    # `(?:^|_)uid$` catches the SSO `uid` (== email for many installs) without
    # matching `uuid`.
    _RB_BLANK_SUFFIX_RE = re.compile(
        r"(?:^|_)(?:name|email|username|ip|hostname|title|comment|uid)$",
        re.I,
    )
    # Only these two are list-valued; every other match blanks a string.
    _RB_BLANK_LISTS = frozenset({"authorized_keys", "password_history"})

    @classmethod
    def _rb_should_blank(cls, key: str) -> bool:
        return key.lower() in cls._RB_BLANK_KEYS or bool(
            cls._RB_BLANK_SUFFIX_RE.search(key)
        )

    def _recycle_walk(self, obj: Any, path: tuple[str, ...] = ()) -> Any:
        if isinstance(obj, dict):
            # WireGuard sub-trees: regenerate keys + blank addresses.
            if "wireguard" in obj and isinstance(obj.get("wireguard"), dict):
                self._scrub_wireguard(obj)
            # Domain-style guest_properties.credentials → demo creds.
            if (
                path
                and path[-1] == "credentials"
                and len(path) >= 2
                and path[-2] == "guest_properties"
            ):
                obj["username"] = GUEST_DEFAULT_USERNAME
                obj["password"] = GUEST_DEFAULT_PASSWORD
                return obj
            for k, v in list(obj.items()):
                if isinstance(k, str) and self._rb_should_blank(k):
                    if isinstance(v, str):
                        obj[k] = ""
                        continue
                    if isinstance(v, list) and k.lower() in self._RB_BLANK_LISTS:
                        obj[k] = []
                        continue
                obj[k] = self._recycle_walk(v, path + (k,))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                obj[i] = self._recycle_walk(v, path)
        return obj

    def recycle_bin(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            self._recycle_walk(r)
            self._bump("recycle_bin")
        return rows

    # The logs_* tables denormalize a display name next to its FK. Rebuilding
    # each name from the FK keeps the grouping dimension usable after
    # anonymization, the same way usage_consumption.item_name is rebuilt.
    # (field to rebuild) -> (FK field, prefix, id truncation)
    _LOG_NAME_FROM_FK: dict[str, tuple[str, str, int | None]] = {
        "owner_user_name": ("owner_user_id", "user-", 8),
        "owner_category_name": ("owner_category_id", "category-", None),
        "owner_group_name": ("owner_group_id", "group-", 12),
        "desktop_name": ("desktop_id", "desktop-", 8),
        "deployment_name": ("deployment_id", "deployment-", 8),
    }

    def _hyp_alias(self, value: Any) -> Any:
        """Stable per-dump alias for a hypervisor id. The literal id names a
        real host, but the field is the placement dimension — an alias keeps
        rows groupable without leaking the topology."""
        if not isinstance(value, str) or not value:
            return value
        alias = self._hyp_aliases.get(value)
        if alias is None:
            alias = f"hyp-{len(self._hyp_aliases) + 1:02d}"
            self._hyp_aliases[value] = alias
        return alias

    def _rebuild_log_names(self, r: dict) -> None:
        for name_key, (fk_key, prefix, cut) in self._LOG_NAME_FROM_FK.items():
            if not isinstance(r.get(name_key), str):
                continue
            fk = r.get(fk_key)
            if isinstance(fk, str) and fk:
                r[name_key] = f"{prefix}{fk[:cut] if cut else fk}"
            else:
                r[name_key] = ""

    def logs_users(self, rows: list[dict]) -> list[dict]:
        # Keep rows for realistic dev/analytics volume. Owner names are
        # rebuilt from their FKs; the request fingerprint is dropped.
        for r in rows:
            self._rebuild_log_names(r)
            for k in (
                "request_ip",
                "request_agent_browser",
                "request_agent_platform",
                "request_agent_version",
            ):
                if isinstance(r.get(k), str):
                    r[k] = ""
        if rows:
            self._bump("logs_users", len(rows))
        return rows

    def logs_desktops(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            self._rebuild_log_names(r)
            for k in ("hyp_started", "hyp_forced"):
                if isinstance(r.get(k), str):
                    r[k] = self._hyp_alias(r[k])
            for k in (
                "request_ip",
                "stopping_ip",
                "request_agent_browser",
                "request_agent_platform",
                "request_agent_version",
                "stopping_agent_browser",
                "stopping_agent_platform",
            ):
                if isinstance(r.get(k), str):
                    r[k] = ""
            evs = r.get("events")
            if isinstance(evs, list):
                for e in evs:
                    if not isinstance(e, dict):
                        continue
                    for k in (
                        "request_ip",
                        "request_agent_browser",
                        "request_agent_platform",
                        "request_agent_version",
                    ):
                        if isinstance(e.get(k), str):
                            e[k] = ""
        if rows:
            self._bump("logs_desktops", len(rows))
        return rows

    # ---- final cross-table consistency pass ----
    def cross_table_rewrite(self, rows: list[dict]) -> int:
        """Replace registered values and anonymize disk paths in every string leaf.

        Returns the number of leaves changed.
        """
        lookup = self.remap.lookup
        replaced = 0

        def rewrite(k: Any, v: str) -> str | None:
            new = lookup(v)
            if new is None and "/" in v:
                if "/isard/" in v:
                    new = self._anon_path_leaf(k, v)
                elif self._is_rootless_disk_path(k, v):
                    new = self.anon_disk_path(v)
            return new if new is not None and new != v else None

        def walk(o):
            nonlocal replaced
            items = o.items() if isinstance(o, dict) else enumerate(o)
            for k, v in list(items):
                if isinstance(v, str):
                    new = rewrite(k, v)
                    if new is not None:
                        o[k] = new
                        replaced += 1
                elif isinstance(v, (dict, list)):
                    walk(v)

        for r in rows:
            if isinstance(r, (dict, list)):
                walk(r)
        return replaced

    def config(self, rows: list[dict]) -> list[dict]:
        anon = lambda: f"anon-{secrets.token_urlsafe(12)}"
        for r in rows:
            # Global authentication providers. Same routine as the per-category
            # copy in categories(); the field list lives with it.
            self._scrub_provider_configs(r.get("auth"))
            self._blank_email_domain_restrictions(r.get("auth"))
            # `smtp` block lives at the top of config in IsardVDI
            smtp = r.get("smtp")
            if isinstance(smtp, dict):
                # disable SMTP in dev so mails don't actually fire, but keep
                # plausibly-anonymized values in the secret-bearing fields.
                smtp["enabled"] = False
                smtp["host"] = "smtp.example.test"
                smtp["from"] = "noreply@example.test"
                smtp["username"] = "noreply@example.test"
                smtp["password"] = anon()
                # Pre-v175 key names. The v175 migration writes the new shape
                # with a rethinkdb update(), which deep-merges, so an install
                # upgraded from an older schema keeps these alongside.
                for legacy, value in (
                    ("server", "smtp.example.test"),
                    ("sender_address", "noreply@example.test"),
                    ("sender_name", "IsardVDI"),
                ):
                    if isinstance(smtp.get(legacy), str) and smtp[legacy]:
                        smtp[legacy] = value
            # server-wide WireGuard blocks (keys + Address/endpoint)
            for blob_key in ("vpn_hypers", "vpn_users"):
                self._scrub_wireguard(r.get(blob_key))
            # site-custom strings
            eng = r.get("engine") or {}
            graf = eng.get("grafana") if isinstance(eng, dict) else None
            if isinstance(graf, dict):
                if isinstance(graf.get("hostname"), str):
                    graf["hostname"] = "isard-grafana"
                # The Grafana URL names the customer's own monitoring host.
                if isinstance(graf.get("url"), str) and graf["url"]:
                    graf["url"] = "https://grafana.example.test"
            res = r.get("resources")
            if isinstance(res, dict):
                if isinstance(res.get("url"), str):
                    res["url"] = "https://repository.example.test"
                # Shared repository tokens. `code` is too generic a name to put
                # in the defensive sweep (`status_code`, `description_code`),
                # so it is named here.
                for k in ("code", "private_code"):
                    if isinstance(res.get(k), str) and res[k]:
                        res[k] = anon()
            mt = r.get("maintenance_text")
            if isinstance(mt, dict):
                if isinstance(mt.get("title"), str):
                    mt["title"] = ""
                if isinstance(mt.get("body"), str):
                    mt["body"] = ""
            # The login screen is entirely operator-authored: the service
            # title, the two notification banners and the per-provider
            # descriptions. In the field they name the organisation and link
            # to its own portal. Same treatment as maintenance_text.
            self._blank_login_free_text(r.get("login"))
            self._blank_login_free_text(r.get("notification_form"))
            self._bump("config")
        return rows

    # Operator-authored copy inside config.login and the top-level
    # notification_form. Everything else there — `enabled`, `icon`, the
    # `extra_styles` CSS, `locale`, `display_providers` — is presentation or a
    # flag and carries no identity, so it stays.
    _LOGIN_FREE_TEXT_KEYS = frozenset(
        {"title", "description", "text", "url", "submit_text", "body"}
    )

    @classmethod
    def _blank_login_free_text(cls, obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in cls._LOGIN_FREE_TEXT_KEYS and isinstance(v, str):
                    obj[k] = ""
                else:
                    cls._blank_login_free_text(v)
        elif isinstance(obj, list):
            for v in obj:
                cls._blank_login_free_text(v)

    # Catalog / resource tables whose `name`/`description` are admin- or
    # user-authored free text. Verified against the IsardVDI schema: every one
    # of these is referenced elsewhere ONLY by primary-key id (domains store
    # hardware ids, qos_id, etc. — never the catalog name), so the rename needs
    # no cross-table propagation. Blanket-rename name + blank description,
    # matching the interfaces()/media() idiom (built-in default names are
    # public anyway; admin-custom names are the leak). Primary-key `id` is left
    # untouched (e.g. disk_bus ids "virtio"/"sata" are the canonical values).
    _CATALOG_NAME_PREFIX = {
        "user_networks": "usernet",
        "qos_net": "qosnet",
        "qos_disk": "qosdisk",
        "graphics": "graphics",
        "videos": "video",
        "boots": "boot",
        "disk_bus": "diskbus",
        "virt_install": "virtinstall",
        "desktops_priority": "dpriority",
        "bookings_priority": "bpriority",
        "storage_pool": "pool",
        "scheduler_jobs": "job",
        "roles": "role",
        "notification_tmpls": "ntmpl",
    }

    def storage_pool(self, rows: list[dict]) -> list[dict]:
        # Usage sub-paths are relative and joined to disk paths verbatim.
        for r in rows:
            for paths in (r.get("paths") or {}).values():
                for entry in paths if isinstance(paths, list) else []:
                    if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                        self._path_known.update(entry["path"].split("/"))
        return self._scrub_catalog("storage_pool", rows)

    def _scrub_catalog(self, table: str, rows: list[dict]) -> list[dict]:
        prefix = self._CATALOG_NAME_PREFIX[table]
        for r in rows:
            rid = r.get("id", "") or self.faker.pystr(8, 8)
            if isinstance(r.get("name"), str):
                r["name"] = f"{prefix}-{rid[:12]}"
            if isinstance(r.get("description"), str):
                r["description"] = ""
            self._bump(table)
        return rows


# ----- dispatch -----
def get_scrubbers(s: Scrubber) -> dict[str, Callable[[list[dict]], list[dict]]]:
    scrubbers: dict[str, Callable[[list[dict]], list[dict]]] = {
        "users": s.users,
        "domains": s.domains,
        "storage": s.storage,
        "usage_consumption": s.usage_consumption,
        "hypervisors": s.hypervisors,
        "hypervisors_pools": s.hypervisors_pools,
        "targets": s.targets,
        "user_storage": s.user_storage,
        "secrets": s.secrets,
        "remotevpn": s.remotevpn,
        "media": s.media,
        "vouchers": s.vouchers,
        "users_migrations": s.users_migrations,
        "recycle_bin": s.recycle_bin,
        "logs_users": s.logs_users,
        "logs_desktops": s.logs_desktops,
        "config": s.config,
        "categories": s.categories,
        "groups": s.groups,
        "deployments": s.deployments,
        "bookings": s.bookings,
        "interfaces": s.interfaces,
        "notifications_data": s.notifications_data,
        "vgpus": s.vgpus,
        "gpus": s.gpus,
        "engine": s.engine,
    }
    # Generic name/description scrubbers for the id-referenced catalog tables.
    for table in s._CATALOG_NAME_PREFIX:
        scrubbers[table] = partial(s._scrub_catalog, table)
    scrubbers["storage_pool"] = s.storage_pool
    return scrubbers
