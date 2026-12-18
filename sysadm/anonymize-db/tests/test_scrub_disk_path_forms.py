# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import time

import pytest
from anonymize_db.scrub import Scrubber, get_scrubbers

USER_ID = "5f0c1e2a-1111-4111-8111-aaaaaaaaaaaa"
NEW_LOGIN = "user-5f0c1e2a"
SUB = "groups/cat1/grp1/local"
ODD_LOGINS = [
    "marta garcia",
    "n'garcia",
    "garcia,marta",
    "marta(garcia)",
    "marta;garcia",
    "marta[garcia]",
    "EXAMPLE\\marta.garcia",
]


def _scrub(value, login="marta.garcia", key="directory_path", registered=True):
    users = [{"id": USER_ID, "uid": login, "username": login}] if registered else []
    tables = {
        "categories": [{"id": "cat1", "name": "C"}],
        "groups": [{"id": "grp1", "name": "G", "parent_category": "cat1"}],
        "storage": [{"id": "d0", key: value}],
        "users": users,
    }
    s = Scrubber(seed=0)
    scrubbers = get_scrubbers(s)
    for name in sorted(tables):
        rows = s.defensive_sweep(name, tables[name])
        tables[name] = scrubbers[name](rows)
    for rows in tables.values():
        s.cross_table_rewrite(rows)
    return tables["storage"][0][key]


def _assert_clean(out):
    for word in ("marta", "garcia"):
        assert word not in json.dumps(out), f"name leaked: {out!r}"


@pytest.mark.parametrize(
    "prefix",
    ["/opt", "/mnt", "nas:", "nas.example.org:", "file://", "/", "backup-", "pool_1"],
)
@pytest.mark.parametrize("tail", ["", "/w.qcow2"])
def test_a_prefix_before_the_root_does_not_hide_the_login(prefix, tail):
    out = _scrub(f"{prefix}/isard/{SUB}/marta.garcia{tail}")
    _assert_clean(out)
    assert out.startswith(f"{prefix}/isard/{SUB}/{NEW_LOGIN}")


@pytest.mark.parametrize("login", ODD_LOGINS)
@pytest.mark.parametrize("registered", [True, False])
def test_names_with_separators_are_rewritten_whole(login, registered):
    path = f"/isard/{SUB}/{login}/w.qcow2"
    out = _scrub(path, login, registered=registered)
    _assert_clean(out)
    if registered:
        assert out.startswith(f"/isard/{SUB}/{NEW_LOGIN}/")
    for text in (f"cannot open {path}: busy", f'json:{{"file":"{path}"}}'):
        embedded = _scrub(text, login, "error", registered)
        _assert_clean(embedded)


@pytest.mark.parametrize("login", ["marta garcia", "marta.garcia", "marta(garcia)"])
def test_xml_source_agrees_with_the_path_field(login):
    path = f"/isard/{SUB}/{login}/{USER_ID}.qcow2"
    xml = _scrub(f"<source file='{path}'/><target dev='vda'/>", login, "xml")
    assert xml == f"<source file='{_scrub(path, login)}'/><target dev='vda'/>"


def test_escaped_quote_in_xml_names_the_same_user():
    path = f"/isard/{SUB}/n&apos;garcia/{USER_ID}.qcow2"
    xml = _scrub(f"<source file='{path}'/>", "n'garcia", "xml")
    assert xml == f"<source file='/isard/{SUB}/{NEW_LOGIN}/{USER_ID}.qcow2'/>"


def test_file_name_with_spaces_is_rewritten():
    path = "/isard/media/cat1/Marta garcia exam.iso"
    _assert_clean(_scrub(path, registered=False).lower())
    _assert_clean(_scrub(f"deleted {path} ok", key="error", registered=False).lower())


def test_relative_directory_is_rewritten():
    assert _scrub(f"{SUB}/marta.garcia") == f"{SUB}/{NEW_LOGIN}"


def test_two_paths_in_one_message_keep_their_text():
    a, b = (f"/isard/{SUB}/{USER_ID[:-1]}{n}.qcow2" for n in "12")
    text = f"moving {a} to {b}, retry"
    assert _scrub(text, key="error") == text


@pytest.mark.parametrize(
    "text",
    [
        "https://gitlab.com/isard/isardvdi/-/releases",
        "registry.gitlab.com/isard/isardvdi/engine:main",
    ],
)
def test_web_addresses_are_kept(text):
    assert _scrub(text, key="error") == text


def test_a_web_address_does_not_shield_what_follows():
    tail = f"/isard/{SUB}/marta.garcia/w.qcow2"
    _assert_clean(_scrub(f"https://gitlab.com/isard/x, {tail}", key="error"))
    _assert_clean(_scrub("https://gitlab.com/isard/marta.garcia/x", key="error"))
    _assert_clean(_scrub("nas.example.org/isard/marta.garcia/x", key="error"))


@pytest.mark.parametrize("login", ODD_LOGINS)
@pytest.mark.parametrize("registered", [True, False])
def test_names_with_separators_in_relative_paths(login, registered):
    _assert_clean(_scrub(f"cat1/grp1/local/{login}/w.qcow2", login, "file", registered))


@pytest.mark.parametrize("login", ODD_LOGINS)
@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize(
    "text",
    [
        "cannot open {0}",
        "cannot open {0} now",
        "cannot open {0}: busy",
        "cannot open '{0}': busy",
        "moving {0} to {0}",
        "moving {0} to /opt{0} /tmp",
    ],
)
def test_name_at_the_end_of_a_message(text, login, registered):
    text = text.format(f"/isard/{SUB}/{login}")
    _assert_clean(_scrub(text, login, "error", registered))


def test_a_known_name_does_not_shield_a_longer_unknown_one():
    out = _scrub(f"cannot open /isard/{SUB}/marta garcia", "marta", "error")
    _assert_clean(out)
    kept = _scrub(f"cannot open /isard/{SUB}/marta: busy", "marta", "error")
    assert kept == f"cannot open /isard/{SUB}/{NEW_LOGIN}: busy"


@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("key", ["id", "storage_id", "parent", "error"])
@pytest.mark.parametrize("login", ["garcia:marta", "marta garcia"])
def test_unusual_names_in_identifiers(login, key, registered):
    _assert_clean(_scrub(f"/isard/{SUB}/{login}/w.qcow2", login, key, registered))
    _assert_clean(_scrub(f"/isard/{SUB}/{login}", login, key, registered))


def test_relative_ids_without_extension_are_rewritten():
    old = "default/cat1/grp1/marta.garcia/Tmpl"
    for key in ("id", "storage_id", "parent"):
        _assert_clean(_scrub(old, key=key, registered=False))
    new = _scrub(old, key="id")
    assert new.startswith(f"default/cat1/grp1/{NEW_LOGIN}/x-")
    _assert_clean(_scrub(old, key="error"))
    _assert_clean(_scrub("/mnt/disks/marta.garcia/w", key="parent", registered=False))


@pytest.mark.parametrize(
    "text",
    [
        "/isard/a" + " " * 50000,
        "/isard/a" + "( " * 50000,
        "/isard" + "/a b" * 20000,
        "open /isard/x/y.qcow2: busy, " * 20000,
        "'" * 50000 + "/isard/",
        "/isard/a b " * 20000,
    ],
)
def test_long_text_is_scanned_in_linear_time(text):
    scrubber = Scrubber(seed=0)
    began = time.monotonic()
    scrubber._anon_disk_paths_in(text)
    assert time.monotonic() - began < 5


def test_a_relative_id_agrees_wherever_it_is_listed():
    old = "default/cat1/grp1/marta.garcia/Tmpl"
    s = Scrubber(seed=0)
    disk = s.storage([{"id": old}])
    log = [{"disks": [old]}]
    s.cross_table_rewrite(disk)
    s.cross_table_rewrite(log)
    _assert_clean(disk)
    assert log[0]["disks"] == [disk[0]["id"]]
