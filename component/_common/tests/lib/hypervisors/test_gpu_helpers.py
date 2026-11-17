#
#   Copyright © 2026 IsardVDI
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pin the three GPU-catalog helpers added to ``HypervisorsProcessed``.

``resolve_gpu_models`` / ``ensure_gpu_profiles`` / ``ensure_gpu_cards``
are the api-half of the cross-branch fix-set tracked by main
``6f7f8ea24`` (lock GPU card model to prevent catalog drift) and the
identity hardening from main ``7e88b182b`` (anchor GPU card identity to
``gpu_uuid``). The engine half landed in 2026-05-03; this skill-set is
the apiv4 / ``_common`` counterpart that auto-populates the catalog
from hypervisor discovery.

The tests use a tiny in-memory rdb store so the chained ``r.table(X)
.get(id).run(conn)`` / ``.filter(...).limit(1).run(conn)`` /
``.insert(row).run(conn)`` flows in the helpers exercise without
hitting a real database.
"""

from unittest.mock import MagicMock

import pytest

# ── Tiny in-memory rdb store ────────────────────────────────────────────


class _Table:
    """Pretend RethinkDB table. Backs a dict keyed by row id."""

    def __init__(self, name: str, rows: dict[str, dict]):
        self.name = name
        self.rows = rows
        self.insert_log: list[dict] = []
        self.update_log: list[tuple[str, dict]] = []
        self.delete_log: list[str] = []
        self._pending_filter = None

    def get(self, row_id: str):
        return _Row(self, row_id)

    def filter(self, criteria):
        # Result of `.filter(...)` is itself terminal-able with .limit().run()
        # OR with .pluck("id").run(). The two helpers cover both shapes.
        return _Filter(self, criteria)

    def get_all(self, key, index):
        # `.get_all(key, index=...).update(fields).run(conn)` — used by the
        # slot-move path to repoint resource_planner rows to the new card id.
        return _GetAll(self, key, index)

    def insert(self, row, conflict=None):
        return _Insert(self, row, conflict=conflict)


class _Row:
    def __init__(self, table: _Table, row_id: str):
        self.table = table
        self.row_id = row_id

    def run(self, conn):
        return self.table.rows.get(self.row_id)

    def update(self, fields):
        return _Update(self.table, self.row_id, fields)

    def pluck(self, *fields):
        # `.get(id).pluck(...).run(conn)` — ensure_gpu_cards reads the
        # hypervisor row's hostname/pci_devices for the passthrough label.
        outer = self

        class _RowPluck:
            def run(self, conn):
                row = outer.table.rows.get(outer.row_id)
                if row is None:
                    return None
                return {f: row.get(f) for f in fields}

        return _RowPluck()

    def delete(self):
        return _Delete(self.table, self.row_id)


class _GetAll:
    def __init__(self, table: _Table, key, index):
        self.table = table
        self.key = key
        self.index = index

    def update(self, fields):
        outer = self

        class _RunSet:
            def run(self, conn):
                replaced = 0
                for row in outer.table.rows.values():
                    if row.get(outer.index) == outer.key:
                        row.update(fields)
                        replaced += 1
                outer.table.update_log.append((f"{outer.index}={outer.key}", fields))
                return {"replaced": replaced}

        return _RunSet()


class _Filter:
    def __init__(self, table: _Table, criteria):
        self.table = table
        self.criteria = criteria

    def _matches(self, row):
        return all(row.get(k) == v for k, v in self.criteria.items())

    def limit(self, n):
        return _Limit(self.table, self.criteria, n)

    def pluck(self, *fields):
        return _Pluck(self.table, self.criteria, fields)


class _Limit:
    def __init__(self, table: _Table, criteria, n):
        self.table = table
        self.criteria = criteria
        self.n = n

    def run(self, conn):
        matched = [
            row
            for row in self.table.rows.values()
            if all(row.get(k) == v for k, v in self.criteria.items())
        ]
        return matched[: self.n]


class _Pluck:
    def __init__(self, table: _Table, criteria, fields):
        self.table = table
        self.criteria = criteria
        self.fields = fields

    def run(self, conn):
        out = []
        for row in self.table.rows.values():
            if all(row.get(k) == v for k, v in self.criteria.items()):
                out.append({f: row.get(f) for f in self.fields})
        return out


class _Insert:
    def __init__(self, table: _Table, row, conflict=None):
        self.table = table
        self.row = row
        self.conflict = conflict

    def run(self, conn):
        self.table.insert_log.append(self.row)
        # Mirror RethinkDB's conflict="update": shallow merge by id.
        row_id = self.row["id"]
        if self.conflict == "update" and row_id in self.table.rows:
            merged = dict(self.table.rows[row_id])
            merged.update(self.row)
            self.table.rows[row_id] = merged
        else:
            self.table.rows[row_id] = dict(self.row)
        return {"inserted": 1, "replaced": 0}


class _Update:
    def __init__(self, table: _Table, row_id: str, fields: dict):
        self.table = table
        self.row_id = row_id
        self.fields = fields

    def run(self, conn):
        self.table.update_log.append((self.row_id, self.fields))
        if self.row_id in self.table.rows:
            self.table.rows[self.row_id].update(self.fields)
        return {"replaced": 1}


class _Delete:
    def __init__(self, table: _Table, row_id: str):
        self.table = table
        self.row_id = row_id

    def run(self, conn):
        self.table.delete_log.append(self.row_id)
        self.table.rows.pop(self.row_id, None)
        return {"deleted": 1}


@pytest.fixture
def stub_rdb(monkeypatch):
    """Wires a tiny in-memory rdb store onto ``HypervisorsProcessed``."""
    from isardvdi_common.lib.hypervisors import hypervisors as mod

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(
        mod.HypervisorsProcessed, "_rdb_context", classmethod(lambda cls: _Ctx())
    )
    monkeypatch.setattr(
        type(mod.HypervisorsProcessed),
        "_rdb_connection",
        property(lambda self: MagicMock(name="conn")),
    )

    tables = {
        "gpus": _Table("gpus", {}),
        "gpu_profiles": _Table("gpu_profiles", {}),
        "resource_planner": _Table("resource_planner", {}),
        # ensure_gpu_cards reads hostname+pci_devices for the auto
        # passthrough_variant label (upstream !4544); an absent row is fine.
        "hypervisors": _Table("hypervisors", {}),
    }
    monkeypatch.setattr(mod.r, "table", lambda name: tables[name])
    from isardvdi_common.models import planning

    groups = {"exist": False}

    class _Exist:
        def run(self, conn):
            return groups["exist"]

    monkeypatch.setattr(planning, "group_reservables_exist", lambda rdb=None: _Exist())
    return {"tables": tables, "Processed": mod.HypervisorsProcessed, "groups": groups}


# ── Fixture data ────────────────────────────────────────────────────────


def _gpu(
    pci="00000000:3b:00.0",
    name="NVIDIA A100",
    uuid="GPU-aaa",
    memory_mb=40960,
    vgpu_profiles=None,
    mig_profiles=None,
):
    """Match the shape ``discover_gpus()`` emits: nvidia-smi 8-char
    domain prefix (e.g. ``00000000:3b:00.0``). The helper
    ``_gpu_pci_name`` normalises this to ``pci_0000_3b_00_0``."""
    return {
        "pci_bus_id": pci,
        "name": name,
        "gpu_uuid": uuid,
        "memory_total_mb": memory_mb,
        "vgpu_profiles": vgpu_profiles or [],
        "mig_profiles": mig_profiles or [],
    }


# ── resolve_gpu_models ──────────────────────────────────────────────────


class TestResolveGpuModels:
    def test_first_sight_no_existing_card_derives_model(self, stub_rdb):
        gpus = [_gpu()]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        assert gpus[0]["_resolved_model"] == "A100"
        # No existing row → no insert/update path here (ensure_gpu_cards
        # owns row creation).
        assert stub_rdb["tables"]["gpus"].update_log == []

    def test_uuid_match_keeps_persisted_model_across_slot_move(self, stub_rdb):
        # Card was previously seen at 3b:00.0; same uuid now at 5e:00.0.
        old_card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        stub_rdb["tables"]["gpus"].rows[old_card_id] = {
            "id": old_card_id,
            "model": "OperatorCuratedModel",
            "gpu_uuid": "GPU-aaa",
        }
        gpus = [_gpu(pci="00000000:5e:00.0", name="NVIDIA A100", uuid="GPU-aaa")]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        assert gpus[0]["_resolved_model"] == "OperatorCuratedModel"
        # Row migrated to new slot id.
        new_card_id = "auto-isard-hypervisor-pci_0000_5e_00_0"
        assert new_card_id in stub_rdb["tables"]["gpus"].rows
        assert old_card_id not in stub_rdb["tables"]["gpus"].rows

    @pytest.mark.parametrize("groups", [False, True])
    def test_slot_move_repoints_group_plans_only_with_group_reservables(
        self, stub_rdb, groups
    ):
        stub_rdb["groups"]["exist"] = groups
        old_card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        stub_rdb["tables"]["gpus"].rows[old_card_id] = {
            "id": old_card_id,
            "model": "A100",
            "gpu_uuid": "GPU-aaa",
        }
        gpus = [_gpu(pci="00000000:5e:00.0", uuid="GPU-aaa")]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        keys = [k for k, _ in stub_rdb["tables"]["resource_planner"].update_log]
        assert ("item_id=" + old_card_id) in keys
        assert (("item_ids=" + old_card_id) in keys) is groups

    def test_pci_anchored_card_with_persisted_model_is_trusted(self, stub_rdb):
        card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "model": "LegacyName",
            "gpu_uuid": "GPU-aaa",
        }
        gpus = [_gpu()]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        # Persisted model wins over freshly-derived "A100".
        assert gpus[0]["_resolved_model"] == "LegacyName"

    def test_card_swap_resets_model_and_logs(self, stub_rdb):
        card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        # Same slot, but the persisted uuid differs from the discovered one
        # — physical card was swapped.
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "model": "OldModel",
            "gpu_uuid": "GPU-old",
        }
        gpus = [_gpu(pci="00000000:3b:00.0", name="NVIDIA A100", uuid="GPU-new")]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        assert gpus[0]["_resolved_model"] == "A100"
        # Row was updated with the fresh model + new uuid.
        assert stub_rdb["tables"]["gpus"].rows[card_id]["model"] == "A100"
        assert stub_rdb["tables"]["gpus"].rows[card_id]["gpu_uuid"] == "GPU-new"

    def test_passthrough_model_swap_without_uuid_rewrites_card(
        self, stub_rdb, monkeypatch
    ):
        card_id = "auto-isard-hypervisor-pci_0000_41_00_0"
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "name": "RTX4000_41",
            "model": "RTXPRO4000Blackwell",
            "memory": "24 GB",
            "description": "Auto-discovered from NVIDIA RTX PRO 4000 Blackwell",
            "pci_device_id": "10de:2c34",
            "profiles_enabled": ["NVIDIA-RTXPRO4000Blackwell-passthrough~n0b41"],
        }
        calls = []
        api_ri = MagicMock()
        api_ri.enable_subitems.side_effect = lambda *a: calls.append(("enable", a))
        api_rp = MagicMock()
        api_rp.delete_subitem.side_effect = lambda *a: calls.append(("delete", a))
        monkeypatch.setattr(
            "isardvdi_common.lib.bookings.reservables.Reservables", lambda: api_ri
        )
        monkeypatch.setattr(
            "isardvdi_common.lib.bookings.reservables_planner."
            "ReservablesPlannerProccess",
            api_rp,
        )
        gpu = _gpu(pci="00000000:41:00.0", name="Tesla T4", uuid=None, memory_mb=16384)
        gpu["pci_device_id"] = "10de:1eb8"
        processed = stub_rdb["Processed"]
        expected = processed._canonical_gpu_model("Tesla T4", [], "10de:1eb8")
        processed.resolve_gpu_models("isard-hypervisor", [gpu])

        row = stub_rdb["tables"]["gpus"].rows[card_id]
        assert expected != "RTXPRO4000Blackwell"
        assert gpu["_resolved_model"] == expected
        assert row["model"] == expected
        assert row["name"] == f"NVIDIA {expected} (pci_0000_41_00_0)"
        assert row["memory"] == "16 GB"
        assert row["description"] == "Auto-discovered from Tesla T4"
        assert row["pci_device_id"] == "10de:1eb8"
        old_profile = "NVIDIA-RTXPRO4000Blackwell-passthrough~n0b41"
        assert calls == [
            ("delete", ("gpus", card_id, old_profile)),
            ("enable", ("gpus", card_id, old_profile, False)),
        ]

    def test_same_model_replacement_without_uuid_keeps_card(
        self, stub_rdb, monkeypatch
    ):
        card_id = "auto-isard-hypervisor-pci_0000_41_00_0"
        original = {
            "id": card_id,
            "name": "T4_41",
            "model": "T4",
            "memory": "16 GB",
            "description": "curated",
            "pci_device_id": "10de:1eb8",
            "profiles_enabled": ["NVIDIA-T4-passthrough~n0b41"],
        }
        stub_rdb["tables"]["gpus"].rows[card_id] = dict(original)
        disabled = []
        monkeypatch.setattr(
            stub_rdb["Processed"],
            "_disable_card_profiles",
            classmethod(lambda cls, cid, profiles: disabled.append((cid, profiles))),
        )
        gpu = _gpu(pci="00000000:41:00.0", name="Tesla T4", uuid=None, memory_mb=16384)
        gpu["pci_device_id"] = "10de:1eb8"
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", [gpu])

        assert gpu["_resolved_model"] == "T4"
        assert stub_rdb["tables"]["gpus"].rows[card_id] == original
        assert disabled == []

    @staticmethod
    def _capture_disables(stub_rdb, monkeypatch):
        disabled = []
        monkeypatch.setattr(
            stub_rdb["Processed"],
            "_disable_card_profiles",
            classmethod(lambda cls, cid, profiles: disabled.append((cid, profiles))),
        )
        return disabled

    def test_half_swapped_row_with_foreign_profile_is_repaired(
        self, stub_rdb, monkeypatch
    ):
        card_id = "auto-isard-hypervisor-pci_0000_41_00_0"
        foreign = "NVIDIA-RTXPRO4000Blackwell-passthrough~isardhypervisorn0b41"
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "name": "RTX4000_41",
            "model": "GRIDT4",
            "memory": "23 GB",
            "description": "Auto-discovered from NVIDIA RTX PRO 4000 Blackwell",
            "pci_device_id": "10de:1eb8",
            "profiles_enabled": [foreign, "NVIDIA-GRIDT4-passthrough"],
        }
        disabled = self._capture_disables(stub_rdb, monkeypatch)
        gpu = _gpu(pci="00000000:41:00.0", name="Tesla T4", uuid=None, memory_mb=16384)
        gpu["pci_device_id"] = "10de:1eb8"
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", [gpu])

        row = stub_rdb["tables"]["gpus"].rows[card_id]
        assert gpu["_resolved_model"] == "GRIDT4"
        assert row["model"] == "GRIDT4"
        assert row["name"] == "NVIDIA GRIDT4 (pci_0000_41_00_0)"
        assert row["memory"] == "16 GB"
        assert row["description"] == "Auto-discovered from Tesla T4"
        assert disabled == [(card_id, [foreign])]

    def test_half_swapped_row_with_model_of_other_device_is_repaired(
        self, stub_rdb, monkeypatch
    ):
        card_id = "auto-isard-hypervisor-pci_0000_41_00_0"
        other_id = "auto-other-hypervisor-pci_0000_3b_00_0"
        old_profile = "NVIDIA-RTXPRO4000Blackwell-passthrough~n0b41"
        gpus_rows = stub_rdb["tables"]["gpus"].rows
        gpus_rows[card_id] = {
            "id": card_id,
            "model": "RTXPRO4000Blackwell",
            "pci_device_id": "10de:1eb8",
            "profiles_enabled": [old_profile],
        }
        gpus_rows[other_id] = {
            "id": other_id,
            "model": "RTXPRO4000Blackwell",
            "pci_device_id": "10de:2c34",
        }
        disabled = self._capture_disables(stub_rdb, monkeypatch)
        gpu = _gpu(pci="00000000:41:00.0", name="Tesla T4", uuid=None, memory_mb=16384)
        gpu["pci_device_id"] = "10de:1eb8"
        processed = stub_rdb["Processed"]
        expected = processed._canonical_gpu_model("Tesla T4", [], "10de:1eb8")
        processed.resolve_gpu_models("isard-hypervisor", [gpu])

        assert expected != "RTXPRO4000Blackwell"
        assert gpu["_resolved_model"] == expected
        assert gpus_rows[card_id]["model"] == expected
        assert gpus_rows[card_id]["name"] == f"NVIDIA {expected} (pci_0000_41_00_0)"
        assert gpus_rows[other_id]["model"] == "RTXPRO4000Blackwell"
        assert disabled == [(card_id, [old_profile])]

    def test_coherent_row_with_legacy_model_token_is_untouched(
        self, stub_rdb, monkeypatch
    ):
        card_id = "auto-isard-hypervisor-pci_0000_41_00_0"
        other_id = "auto-other-hypervisor-pci_0000_3b_00_0"
        gpus_rows = stub_rdb["tables"]["gpus"].rows
        original = {
            "id": card_id,
            "name": "T4_41",
            "model": "GRIDT4",
            "memory": "16 GB",
            "description": "curated",
            "pci_device_id": "10de:1eb8",
            "profiles_enabled": ["NVIDIA-GRIDT4-passthrough~n0b41"],
        }
        gpus_rows[card_id] = dict(original)
        gpus_rows[other_id] = {
            "id": other_id,
            "model": "GRIDT4",
            "pci_device_id": "10de:1eb8",
        }
        disabled = self._capture_disables(stub_rdb, monkeypatch)
        gpu = _gpu(pci="00000000:41:00.0", name="Tesla T4", uuid=None, memory_mb=16384)
        gpu["pci_device_id"] = "10de:1eb8"
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", [gpu])

        assert gpu["_resolved_model"] == "GRIDT4"
        assert gpus_rows[card_id] == original
        assert disabled == []

    def test_legacy_row_without_uuid_backfills(self, stub_rdb):
        card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "model": "LegacyName",
            # No gpu_uuid — legacy row pre-uuid-tracking.
        }
        gpus = [_gpu()]
        stub_rdb["Processed"].resolve_gpu_models("isard-hypervisor", gpus)
        assert gpus[0]["_resolved_model"] == "LegacyName"
        assert stub_rdb["tables"]["gpus"].rows[card_id]["gpu_uuid"] == "GPU-aaa"


# ── ensure_gpu_profiles ─────────────────────────────────────────────────


class TestEnsureGpuProfiles:
    def test_empty_input_is_noop(self, stub_rdb):
        stub_rdb["Processed"].ensure_gpu_profiles([])
        assert stub_rdb["tables"]["gpu_profiles"].insert_log == []

    def test_missing_resolved_model_raises(self, stub_rdb):
        gpus = [_gpu()]  # no _resolved_model
        with pytest.raises(RuntimeError, match="missing _resolved_model"):
            stub_rdb["Processed"].ensure_gpu_profiles(gpus)

    def test_creates_passthrough_profile_for_each_model(self, stub_rdb):
        gpus = [_gpu()]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        rows = stub_rdb["tables"]["gpu_profiles"].rows
        assert "NVIDIA-A100" in rows
        profiles = rows["NVIDIA-A100"]["profiles"]
        # passthrough entry is unconditional.
        assert any(p["profile"] == "passthrough" for p in profiles)

    def test_includes_vgpu_profiles_dedup(self, stub_rdb):
        gpus = [
            _gpu(
                vgpu_profiles=[
                    {
                        "name": "NVIDIA A100-4Q",
                        "framebuffer_mb": 4096,
                        "max_instances": 8,
                    }
                ]
            ),
            _gpu(
                pci="00000000:5e:00.0",
                uuid="GPU-bbb",
                vgpu_profiles=[
                    # Same suffix on the second card — must not dup.
                    {
                        "name": "NVIDIA A100-4Q",
                        "framebuffer_mb": 4096,
                        "max_instances": 8,
                    }
                ],
            ),
        ]
        for g in gpus:
            g["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        profiles = stub_rdb["tables"]["gpu_profiles"].rows["NVIDIA-A100"]["profiles"]
        suffixes = [p["profile"] for p in profiles]
        # passthrough + 4Q, no duplicate 4Q from the second card.
        assert suffixes.count("4Q") == 1
        assert "passthrough" in suffixes

    def test_plain_gi_mig_profiles_are_not_bookable(self, stub_rdb):
        # Since upstream !4496/!4519 plain GI-name MIG profiles ("1g.10gb",
        # "+gfx"/"+me" variants) are deliberately NOT exposed as bookable
        # reservables: a plain GI carve strands the rest of the card. Only
        # passthrough, time-sliced vGPU ("<mem>Q") and MIG-backed vGPU
        # ("<slices>_<mem>Q", discovered as Q-series mdev types) enter the
        # catalog.
        gpus = [
            _gpu(
                mig_profiles=[
                    {
                        "name": "1g.10gb",
                        "profile_id": "1",
                        "memory_gib": 10,
                        "max_instances": 7,
                    }
                ]
            )
        ]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        profiles = stub_rdb["tables"]["gpu_profiles"].rows["NVIDIA-A100"]["profiles"]
        assert [p for p in profiles if p.get("mode") == "mig"] == []
        # The passthrough entry is still seeded.
        assert any(p.get("profile") == "passthrough" for p in profiles)

    @staticmethod
    def _suffix_units(stub_rdb, model):
        return {
            p["profile"]: p["units"]
            for p in stub_rdb["tables"]["gpu_profiles"].rows[f"NVIDIA-{model}"][
                "profiles"
            ]
        }

    def test_timesliced_units_are_framebuffer_limited_not_vf_ceiling(self, stub_rdb):
        # vfio_variant (SR-IOV) time-sliced "<fb>Q" profiles report
        # max_instances=0 and available_instances=<SR-IOV VF ceiling> (e.g.
        # 48). units MUST be the framebuffer count (card_total // profile_fb),
        # NOT 48 — else the booking planner over-allocates (books far more
        # desktops than can ever start). RTX PRO 6000 Blackwell = 96 GB
        # (reports 97887 MB): 48Q -> 2, 8Q -> 12, 6Q -> 16.
        gpus = [
            _gpu(
                name="NVIDIA RTX PRO 6000 Blackwell",
                memory_mb=97887,
                vgpu_profiles=[
                    {
                        "name": "NVIDIA RTXPro6000-48Q",
                        "framebuffer_mb": 49152,
                        "max_instances": 0,
                        "available_instances": 48,
                    },
                    {
                        "name": "NVIDIA RTXPro6000-8Q",
                        "framebuffer_mb": 8192,
                        "max_instances": 0,
                        "available_instances": 48,
                    },
                    {
                        "name": "NVIDIA RTXPro6000-6Q",
                        "framebuffer_mb": 6144,
                        "max_instances": 0,
                        "available_instances": 48,
                    },
                ],
            )
        ]
        gpus[0]["_resolved_model"] = "RTXPro6000"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        units = self._suffix_units(stub_rdb, "RTXPro6000")
        assert units["48Q"] == 2
        assert units["8Q"] == 12
        assert units["6Q"] == 16

    def test_vf_ceiling_caps_small_timesliced_profile(self, stub_rdb):
        # A 1Q profile fits 96 by framebuffer, but the card exposes only 48
        # SR-IOV VFs; units must cap at the VF ceiling (available_instances).
        gpus = [
            _gpu(
                memory_mb=97887,
                vgpu_profiles=[
                    {
                        "name": "NVIDIA RTXPro6000-1Q",
                        "framebuffer_mb": 1024,
                        "max_instances": 0,
                        "available_instances": 48,
                    }
                ],
            )
        ]
        gpus[0]["_resolved_model"] = "RTXPro6000"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        assert self._suffix_units(stub_rdb, "RTXPro6000")["1Q"] == 48

    def test_positive_max_instances_is_authoritative(self, stub_rdb):
        # MIG-backed and legacy-mdev profiles report a correct max_instances;
        # keep it verbatim (do not recompute from framebuffer).
        gpus = [
            _gpu(
                vgpu_profiles=[
                    {
                        "name": "NVIDIA A100-4Q",
                        "framebuffer_mb": 4096,
                        "max_instances": 8,
                        "available_instances": 8,
                    }
                ]
            )
        ]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        assert self._suffix_units(stub_rdb, "A100")["4Q"] == 8

    def test_zero_card_total_falls_back_to_available_no_zerodiv(self, stub_rdb):
        # A discovery that omits/zeroes memory_total_mb must NOT divide by zero;
        # fall back to available_instances (the VF ceiling) rather than crash
        # the whole hypervisor registration on one malformed card.
        gpus = [
            _gpu(
                memory_mb=0,
                vgpu_profiles=[
                    {
                        "name": "NVIDIA RTXPro6000-8Q",
                        "framebuffer_mb": 8192,
                        "max_instances": 0,
                        "available_instances": 48,
                    }
                ],
            )
        ]
        gpus[0]["_resolved_model"] = "RTXPro6000"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        assert self._suffix_units(stub_rdb, "RTXPro6000")["8Q"] == 48

    def test_full_blackwell_catalog_units_map_regression(self, stub_rdb):
        # Regression lock for the production RTX PRO 6000 Blackwell DC catalog
        # (96 GB, reports 97887 MB) as VALIDATED LIVE 2026-06-28: a single
        # ensure_gpu_profiles call must exercise BOTH unit-derivation paths at
        # once and reproduce the exact framebuffer-correct map. The time-sliced
        # "<fb>Q" profiles (vfio_variant SR-IOV: max_instances=0,
        # available_instances=48) are framebuffer-capped; the MIG-backed
        # "<slices>_<fb>Q" profiles report a real max_instances (the GI count)
        # and are kept verbatim; passthrough is always 1. Pre-fix every Q
        # profile seeded units=48 (the VF ceiling) -> the booking planner
        # over-allocated (e.g. 48x 48Q when only 2 fit). One call, both paths,
        # so a future change to either branch can't silently regress the other.
        q_tiers = {
            "96Q": 98304,
            "48Q": 49152,
            "32Q": 32768,
            "24Q": 24576,
            "16Q": 16384,
            "12Q": 12288,
            "8Q": 8192,
            "6Q": 6144,
            "4Q": 4096,
            "3Q": 3072,
        }
        vgpu_profiles = [
            {
                "name": f"NVIDIA RTXPro6000-{suffix}",
                "framebuffer_mb": fb,
                "max_instances": 0,
                "available_instances": 48,
            }
            for suffix, fb in q_tiers.items()
        ]
        # MIG-backed vGPU types report a real max_instances == GI count.
        vgpu_profiles += [
            {
                "name": "NVIDIA RTXPro6000-1_24Q",
                "framebuffer_mb": 24576,
                "max_instances": 4,
                "available_instances": 4,
            },
            {
                "name": "NVIDIA RTXPro6000-2_48Q",
                "framebuffer_mb": 49152,
                "max_instances": 2,
                "available_instances": 2,
            },
            {
                "name": "NVIDIA RTXPro6000-4_96Q",
                "framebuffer_mb": 98304,
                "max_instances": 1,
                "available_instances": 1,
            },
        ]
        gpus = [
            _gpu(
                name="NVIDIA RTX PRO 6000 Blackwell",
                memory_mb=97887,
                vgpu_profiles=vgpu_profiles,
            )
        ]
        gpus[0]["_resolved_model"] = "RTXPro6000BlackwellDC"
        stub_rdb["Processed"].ensure_gpu_profiles(gpus)
        units = self._suffix_units(stub_rdb, "RTXPro6000BlackwellDC")
        assert units == {
            "passthrough": 1,
            "96Q": 1,
            "48Q": 2,
            "32Q": 3,
            "24Q": 4,
            "16Q": 6,
            "12Q": 8,
            "8Q": 12,
            "6Q": 16,
            "4Q": 24,
            "3Q": 32,
            "1_24Q": 4,
            "2_48Q": 2,
            "4_96Q": 1,
        }


# ── ensure_gpu_cards ────────────────────────────────────────────────────


class TestEnsureGpuCards:
    def test_empty_input_is_noop(self, stub_rdb):
        stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", [])
        assert stub_rdb["tables"]["gpus"].insert_log == []

    def test_missing_resolved_model_raises(self, stub_rdb):
        gpus = [_gpu()]
        with pytest.raises(RuntimeError, match="missing _resolved_model"):
            stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", gpus)

    def test_creates_card_when_no_existing_row(self, stub_rdb):
        gpus = [_gpu()]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", gpus)
        card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        assert card_id in stub_rdb["tables"]["gpus"].rows
        new_card = stub_rdb["tables"]["gpus"].rows[card_id]
        assert new_card["physical_device"] == "isard-hypervisor-pci_0000_3b_00_0"
        assert new_card["model"] == "A100"
        assert new_card["gpu_uuid"] == "GPU-aaa"

    def test_updates_physical_device_when_card_exists(self, stub_rdb):
        card_id = "auto-isard-hypervisor-pci_0000_3b_00_0"
        stub_rdb["tables"]["gpus"].rows[card_id] = {
            "id": card_id,
            "model": "A100",
            "physical_device": None,
            "gpu_uuid": "GPU-aaa",
        }
        gpus = [_gpu()]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", gpus)
        # Existing card got physical_device set; not a fresh insert.
        assert stub_rdb["tables"]["gpus"].insert_log == []
        assert (
            stub_rdb["tables"]["gpus"].rows[card_id]["physical_device"]
            == "isard-hypervisor-pci_0000_3b_00_0"
        )

    def test_skips_when_physical_device_already_assigned(self, stub_rdb):
        # Different card_id already owns this physical_device.
        existing_id = "operator-curated-card"
        stub_rdb["tables"]["gpus"].rows[existing_id] = {
            "id": existing_id,
            "model": "A100",
            "physical_device": "isard-hypervisor-pci_0000_3b_00_0",
            "gpu_uuid": "GPU-aaa",
        }
        gpus = [_gpu()]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", gpus)
        # No auto-card created and the existing card untouched.
        assert (
            "auto-isard-hypervisor-pci_0000_3b_00_0"
            not in stub_rdb["tables"]["gpus"].rows
        )
        assert stub_rdb["tables"]["gpus"].rows[existing_id]["physical_device"] == (
            "isard-hypervisor-pci_0000_3b_00_0"
        )

    def test_assigns_to_unassigned_card_with_matching_model(self, stub_rdb):
        # An existing unassigned card with the same brand/model gets the
        # discovered physical device — this is how operators pre-declare
        # cards before they're physically wired up.
        unassigned_id = "operator-pre-declared"
        stub_rdb["tables"]["gpus"].rows[unassigned_id] = {
            "id": unassigned_id,
            "brand": "NVIDIA",
            "model": "A100",
            "physical_device": None,
        }
        gpus = [_gpu()]
        gpus[0]["_resolved_model"] = "A100"
        stub_rdb["Processed"].ensure_gpu_cards("isard-hypervisor", gpus)
        # No auto-card created; the pre-declared one was bound instead.
        assert (
            "auto-isard-hypervisor-pci_0000_3b_00_0"
            not in stub_rdb["tables"]["gpus"].rows
        )
        assert stub_rdb["tables"]["gpus"].rows[unassigned_id]["physical_device"] == (
            "isard-hypervisor-pci_0000_3b_00_0"
        )


class TestNormalizeGpuModel:
    """Lock the ``_common`` mirror of ``normalize_gpu_model`` against drift.

    Stays in lockstep with
    ``docker/hypervisor/src/isardvdi_hypervisor/gpu_discovery.py::normalize_gpu_model``
    and ``component.apiv4.api.services.admin.hypervisors.
    AdminHypervisorsService._normalize_gpu_model``. The model is
    embedded verbatim in a URL path segment, so the output must be
    space-, dash- AND slash-free.
    """

    @staticmethod
    def _normalize(gpu_name, vgpu_profiles=None):
        from isardvdi_common.lib.hypervisors.hypervisors import HypervisorsProcessed

        return HypervisorsProcessed._normalize_gpu_model(gpu_name, vgpu_profiles)

    @pytest.mark.parametrize(
        "gpu_name, expected",
        [
            ("NVIDIA A16", "A16"),
            ("NVIDIA RTX A6000", "RTXA6000"),
            ("NVIDIA GA107GL [A2 / A16]", "GA107GL[A2A16]"),
            ("GA107GL[A2/A16]", "GA107GL[A2A16]"),
        ],
    )
    def test_name_path_is_clean(self, gpu_name, expected):
        result = self._normalize(gpu_name)
        assert result == expected
        assert "/" not in result
        assert "-" not in result
        assert " " not in result

    @pytest.mark.parametrize(
        "profile_name, expected",
        [
            # Classic time-sliced profile suffix
            ("A16-2Q", "A16"),
            # MIG slot-notation suffix (handled by the ``_common`` mirror's
            # MIG-aware regex)
            ("A100-1-5C", "A100"),
            # Slash inside model name
            ("GA107GL[A2/A16]-2Q", "GA107GL[A2A16]"),
        ],
    )
    def test_profile_path_is_clean(self, profile_name, expected):
        result = self._normalize("irrelevant", vgpu_profiles=[{"name": profile_name}])
        assert result == expected
        assert "/" not in result
        assert "-" not in result
        assert " " not in result
