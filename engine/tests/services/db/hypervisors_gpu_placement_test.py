"""vGPU card placement of get_hypers_gpu_online across two hosts, on an in-memory vgpus table."""

import ast
import copy
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
import pytz
from isardvdi_common.lib import gpu_pool_policy
from tests.helpers import ENGINE_SRC

from engine.models import _gpu_card_pending, balancers

_SRC = ENGINE_SRC / "services" / "db" / "hypervisors.py"
_FUNCS = {
    "get_hypers_gpu_online",
    "update_vgpu_rr_last",
    "_vgpus_rr_last",
    "_host_rr_cursor",
    "_planned_cards_now",
}
PROFILE = "NVIDIA-A40-4Q"
GROUP_PROFILE = "NVIDIA-A40-4Q~nvl2"
CARD_A = "pci_0000_41_00_0"
CARD_B = "pci_0000_86_00_0"


class _Expr:
    def __init__(self, fn):
        self.fn = fn

    def __getitem__(self, key):
        return _Expr(lambda d: self.fn(d)[key])

    def default(self, value):
        def fn(d):
            try:
                return self.fn(d)
            except (KeyError, TypeError):
                return value

        return _Expr(fn)

    def contains(self, value):
        return _Expr(lambda d: value in self.fn(d))

    def __le__(self, value):
        return _Expr(lambda d: self.fn(d) <= value)

    def __ge__(self, value):
        return _Expr(lambda d: self.fn(d) >= value)

    def __and__(self, other):
        return _Expr(lambda d: self.fn(d) and other.fn(d))


def _has(doc, spec):
    for key, sub in spec.items():
        if not isinstance(doc, dict) or key not in doc:
            return False
        if isinstance(sub, dict) and not _has(doc[key], sub):
            return False
    return True


def _merge(dst, patch):
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _merge(dst[key], value)
        else:
            dst[key] = copy.deepcopy(value)


class _Query:
    def __init__(self, db, table, key=None, rows=None, single=False, fallback=None):
        self.db, self.table, self.key = db, table, key
        self.rows, self.single, self.fallback = rows, single, fallback

    def _docs(self):
        if self.rows is not None:
            return self.rows
        return list(self.db[self.table].values())

    def filter(self, pred):
        if isinstance(pred, dict):
            test = lambda d: all(d.get(k) == v for k, v in pred.items())
        else:
            expr = pred if isinstance(pred, _Expr) else pred(_Expr(lambda d: d))
            test = expr.fn
        return _Query(self.db, self.table, rows=[d for d in self._docs() if test(d)])

    def has_fields(self, spec):
        return _Query(
            self.db, self.table, rows=[d for d in self._docs() if _has(d, spec)]
        )

    def pluck(self, *_fields):
        return self

    def get(self, key):
        return _Query(self.db, self.table, key=key, single=True)

    def get_all(self, keys):
        return _Query(
            self.db, self.table, rows=[d for d in self._docs() if d["id"] in keys]
        )

    def default(self, value):
        return _Query(self.db, self.table, key=self.key, single=True, fallback=value)

    def update(self, patch):
        _merge(self.db[self.table][self.key], patch)
        return self

    def run(self, _conn=None):
        if self.single:
            doc = self.db[self.table].get(self.key)
            return copy.deepcopy(doc) if doc is not None else self.fallback
        return copy.deepcopy(self._docs())


class _FakeR:
    def __init__(self, db):
        self.db = db
        self.row = _Expr(lambda d: d)
        self.args = list
        self.unreadable = set()

    def table(self, name):
        if name in self.unreadable:
            raise ConnectionError(name)
        return _Query(self.db, name)


def _mdevs(n):
    free = {"created": True, "domain_reserved": False, "domain_started": False}
    return {f"uuid{i}": dict(free) for i in range(n)}


def _db(placement, free_a=4, free_b=4):
    db = {
        "hypervisors": {},
        "gpus": {},
        "vgpus": {},
        "reservables_vgpus": {},
        "resource_planner": {},
    }
    db["reservables_vgpus"][PROFILE] = {"id": PROFILE, "placement": placement}
    for host in ("h1", "h2"):
        db["hypervisors"][host] = {
            "id": host,
            "status": "Online",
            "hypervisors_pools": ["default"],
            "enabled_virt_pools": ["sp"],
            "info": {"nvidia": {CARD_A: "A40", CARD_B: "A40"}},
            "pci_devices": {},
            "numa_topology": {},
        }
        for pci, free in ((CARD_A, free_a), (CARD_B, free_b)):
            gpu_id = f"{host}-{pci}"
            db["gpus"][gpu_id] = {
                "id": gpu_id,
                "physical_device": gpu_id,
                "profiles_enabled": [PROFILE],
            }
            db["vgpus"][gpu_id] = {
                "id": gpu_id,
                "vgpu_profile": "4Q",
                "changing_to_profile": False,
                "mdevs": {"4Q": _mdevs(free)},
                "info": {},
            }
    return db


class _Engine:
    """The selection and commit halves of a GPU start, as the balancer chains them."""

    def __init__(self, db, monkeypatch):
        self.db = db
        self.ns = self._load(db)
        if "update_vgpu_rr_last" in self.ns:
            monkeypatch.setattr(
                balancers,
                "update_vgpu_rr_last",
                self.ns["update_vgpu_rr_last"],
                raising=False,
            )

    @staticmethod
    def _load(db):
        tree = ast.parse(open(_SRC).read())
        fns = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in _FUNCS
        ]

        @contextmanager
        def rethink_conn():
            yield None

        def get_vgpus_mdevs(gpu_id, profile):
            row = db["vgpus"][gpu_id]
            return (
                row["vgpu_profile"],
                {profile: copy.deepcopy(row["mdevs"].get(profile, {}))},
                row.get("changing_to_profile", False),
            )

        ns = {
            "r": _FakeR(db),
            "time": time,
            "datetime": datetime,
            "pytz": pytz,
            "logs": MagicMock(),
            "rethink_conn": rethink_conn,
            "new_rethink_connection": lambda: None,
            "close_rethink_connection": lambda _c: None,
            "filter_degraded_hypers": lambda hypers: hypers,
            "filter_outofmem_hypers": lambda hypers: hypers,
            "get_vgpus_mdevs": get_vgpus_mdevs,
            "PLACEMENT_DEFAULT": gpu_pool_policy.PLACEMENT_DEFAULT,
            "apply_pending": gpu_pool_policy.apply_pending,
            "order_free_cards": gpu_pool_policy.order_free_cards,
            "profile_suffix_from_id": gpu_pool_policy.profile_suffix_from_id,
        }
        exec(compile(ast.Module(body=fns, type_ignores=[]), _SRC, "exec"), ns)
        return ns

    def offers(self, profile=PROFILE):
        hypers = self.ns["get_hypers_gpu_online"](
            gpu_brand_model_profile=profile, storage_pool_id="sp"
        )
        return {h["id"]: h["gpu_selected"]["next_gpu_id"] for h in hypers}

    def start(self, host, domain):
        hypers = self.ns["get_hypers_gpu_online"](
            gpu_brand_model_profile=PROFILE, storage_pool_id="sp"
        )
        selected = next(h for h in hypers if h["id"] == host)["gpu_selected"]
        extra = balancers._parse_extra_gpu_info(selected)
        balancers.BalancerInterface._commit_gpu_card_placement(None, extra)
        card = self.db["vgpus"][extra["gpu_id"]]["mdevs"]["4Q"][extra["uid"]]
        card["domain_started"] = domain
        return extra["gpu_id"].split("-", 1)[1], (extra["gpu_id"], extra["uid"])

    def stop(self, binding):
        gpu_id, uid = binding
        self.db["vgpus"][gpu_id]["mdevs"]["4Q"][uid]["domain_started"] = False

    def restart(self):
        _gpu_card_pending.reset()
        self.ns = self._load(self.db)


@pytest.fixture(autouse=True)
def _clean_registry():
    _gpu_card_pending.reset()
    yield
    _gpu_card_pending.reset()


def test_round_robin_rotates_per_host_when_starts_alternate_hosts(monkeypatch):
    engine = _Engine(_db("round_robin"), monkeypatch)
    picked = {"h1": [], "h2": []}
    for n in range(6):
        host = ("h1", "h2")[n % 2]
        picked[host].append(engine.start(host, f"d{n}")[0])
    assert picked == {
        "h1": [CARD_A, CARD_B, CARD_A],
        "h2": [CARD_A, CARD_B, CARD_A],
    }


def test_round_robin_keeps_rotating_after_stops(monkeypatch):
    engine = _Engine(_db("round_robin"), monkeypatch)
    picked = []
    for n in range(4):
        card, binding = engine.start("h1", f"d{n}")
        picked.append(card)
        engine.stop(binding)
    assert picked == [CARD_A, CARD_B, CARD_A, CARD_B]


def test_round_robin_survives_an_engine_restart(monkeypatch):
    engine = _Engine(_db("round_robin"), monkeypatch)
    first = engine.start("h1", "d0")[0]
    engine.start("h2", "d1")
    engine.restart()
    assert (first, engine.start("h1", "d2")[0]) == (CARD_A, CARD_B)
    assert engine.start("h2", "d3")[0] == CARD_B


def test_round_robin_stamps_only_the_committed_card(monkeypatch):
    db = _db("round_robin")
    engine = _Engine(db, monkeypatch)
    engine.start("h2", "d0")
    stamped = {g for g, row in db["vgpus"].items() if PROFILE in row.get("rr_last", {})}
    assert stamped == {f"h2-{CARD_A}"}


@pytest.mark.parametrize("mode", ["pack", "spread"])
def test_other_modes_leave_no_rotation_state(monkeypatch, mode):
    db = _db(mode)
    engine = _Engine(db, monkeypatch)
    for n in range(4):
        engine.start(("h1", "h2")[n % 2], f"d{n}")
    assert not any("rr_last" in row for row in db["vgpus"].values())


def test_pack_fills_the_first_card_of_each_host(monkeypatch):
    engine = _Engine(_db("pack", free_a=2, free_b=4), monkeypatch)
    picked = [engine.start("h1", f"d{n}")[0] for n in range(3)]
    assert picked == [CARD_A, CARD_A, CARD_B]
    assert engine.start("h2", "d9")[0] == CARD_A


def test_spread_picks_the_emptiest_card_of_the_host(monkeypatch):
    engine = _Engine(_db("spread", free_a=1, free_b=3), monkeypatch)
    card, binding = engine.start("h1", "d0")
    assert card == CARD_B
    engine.stop(binding)
    assert engine.start("h2", "d1")[0] == CARD_B


def _plan(db, cards, profile, start=-1, end=1):
    now = datetime.now(pytz.utc)
    db["resource_planner"]["plan"] = {
        "id": "plan",
        "item_id": cards[0],
        "item_ids": cards,
        "subitem_id": profile,
        "start": now + timedelta(hours=start),
        "end": now + timedelta(hours=end),
    }


def test_a_single_card_start_skips_the_cards_planned_for_another_profile(monkeypatch):
    db = _db("pack")
    _plan(db, [f"h1-{CARD_A}"], GROUP_PROFILE)
    assert _Engine(db, monkeypatch).offers() == {
        "h1": f"h1-{CARD_B}",
        "h2": f"h2-{CARD_A}",
    }


def test_a_host_whose_cards_are_all_planned_for_a_group_is_not_offered(monkeypatch):
    db = _db("pack")
    _plan(db, [f"h1-{CARD_A}", f"h1-{CARD_B}"], GROUP_PROFILE)
    assert _Engine(db, monkeypatch).offers() == {"h2": f"h2-{CARD_A}"}


@pytest.mark.parametrize(
    "profile, start, end", [(PROFILE, -1, 1), (GROUP_PROFILE, 1, 2)]
)
def test_an_own_or_a_future_plan_keeps_the_card_available(
    monkeypatch, profile, start, end
):
    db = _db("pack")
    _plan(db, [f"h1-{CARD_A}"], profile, start, end)
    assert _Engine(db, monkeypatch).offers()["h1"] == f"h1-{CARD_A}"


def test_a_start_is_refused_when_the_group_size_cannot_be_read(monkeypatch):
    engine = _Engine(_db("pack"), monkeypatch)
    assert engine.offers()
    engine.ns["r"].unreadable.add("reservables_vgpus")
    assert engine.offers() == {}
