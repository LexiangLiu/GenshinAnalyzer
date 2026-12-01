import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from account import AccountSnapshot, AccountStore, CharacterState
from goals import AccountGoal, BuildGoal, CharacterGoal, GoalStore
from plans import PlanStore


class AccountPlanPrototypeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.character = CharacterState(
            identity="Neuvillette",
            level=90,
            ascension=6,
            constellation=0,
            talents={"auto": 10, "skill": 10, "burst": 10},
            weapon_id="Tome of the Eternal Flow",
        )
        self.snapshot = AccountSnapshot(
            source={"kind": "simulation", "reproducible_seed": 73},
            characters=[self.character],
            inventory={"artifact_count": 180},
            metadata={"game_version": "offline-test", "missing_fields": ["mora"]},
        )

    def test_snapshot_round_trip_and_update(self):
        store = AccountStore(self.root / "prototype.sqlite3")
        snapshot_id = store.save(self.snapshot, "测试账号")
        loaded = store.get(snapshot_id)
        self.assertEqual(loaded["snapshot"]["characters"][0]["identity"], "Neuvillette")
        updated = AccountSnapshot.from_dict(
            {
                **loaded["snapshot"],
                "metadata": {"missing_fields": []},
            }
        )
        store.update(snapshot_id, updated, "更新账号")
        self.assertEqual(store.get(snapshot_id)["name"], "更新账号")
        self.assertEqual(store.get(snapshot_id)["snapshot"]["metadata"]["missing_fields"], [])

    def test_goal_round_trip(self):
        goal = AccountGoal(
            name="那维莱特养成",
            horizon="mixed",
            characters=[
                CharacterGoal(
                    character_id="Neuvillette",
                    target_level=90,
                    target_constellation=0,
                    target_talents={"auto": 10, "skill": 10, "burst": 10},
                    build=BuildGoal(
                        weapon_id="Tome of the Eternal Flow",
                        weapon_target_level=90,
                        four_piece_set=15031,
                        substat_weights={"CRIT_RATE": 1.0, "CRIT_DMG": 1.0},
                    ),
                )
            ],
            status="active",
        )
        store = GoalStore(self.root / "prototype.sqlite3")
        goal_id = store.save(goal)
        loaded = store.get(goal_id)
        self.assertEqual(loaded["goal"]["characters"][0]["character_id"], "Neuvillette")
        self.assertEqual(loaded["goal"]["characters"][0]["build"]["four_piece_set"], 15031)

    def test_plan_save_compare_and_hash(self):
        store = PlanStore(self.root / "prototype.sqlite3")
        first_id = store.save(
            {"recommended_domain_id": 982, "actions": [{"type": "domain", "cost_resin": 200}]},
            name="方案 A",
        )
        second_id = store.save(
            {"recommended_domain_id": 982, "actions": [{"type": "domain", "cost_resin": 400}]},
            name="方案 B",
        )
        first = store.get(first_id)
        second = store.get(second_id)
        self.assertNotEqual(first["input_hash"], second["input_hash"])
        comparison = store.compare(first_id, second_id)
        self.assertTrue(comparison["changed"])
        self.assertEqual(comparison["first"]["name"], "方案 A")
        self.assertEqual(comparison["second"]["name"], "方案 B")
        self.assertEqual(comparison["material_differences"], [])

    def test_plan_library_metadata_is_reversible_and_does_not_change_comparison_inputs(self):
        store = PlanStore(self.root / "library.sqlite3")
        plan_id = store.save({"resources": {"lines": []}}, name="原名称")
        original = store.get(plan_id)
        archived = store.update_library(plan_id, name="  新名称  ", archived=True)
        self.assertEqual(archived["name"], "新名称")
        self.assertIsNotNone(archived["archived_at"])
        self.assertEqual(store.update_library(plan_id, archived=True)["archived_at"], archived["archived_at"])
        self.assertEqual(store.list(include_archived=False), [])
        self.assertEqual(store.compare(plan_id, plan_id)["first_hash"], original["input_hash"])
        self.assertEqual(store.get(plan_id)["data"], original["data"])
        self.assertIsNone(store.update_library(plan_id, archived=False)["archived_at"])
        self.assertEqual(store.list(include_archived=False)[0]["name"], "新名称")
        with self.assertRaisesRegex(ValueError, "归档状态"):
            store.update_library(plan_id, archived=1)
        with self.assertRaisesRegex(ValueError, "方案名称"):
            store.update_library(plan_id, name=" ")

    def test_material_comparison_preserves_unknown_gaps_and_canonicalizes_ids(self):
        store = PlanStore(self.root / "comparison.sqlite3")
        first = store.save({"comparison": {"cost": {"lines": [
            {"resource_id": 202, "name": "摩拉", "count": 100, "remaining": 80},
            {"resource_id": 104319, "name": "智识之冕", "count": 1, "remaining": None},
            {"resource_id": 113048, "name": "旧素材", "count": 2, "remaining": 2},
        ]}}})
        second = store.save({"resources": {"lines": [
            {"resource_id": "202", "name": "摩拉", "count": 130, "remaining": 40},
            {"resource_id": "104319", "name": "智识之冕", "count": 1, "remaining": 0},
            {"resource_id": 104334, "name": "新素材", "count": 3, "remaining": 3},
        ]}})
        rows = {row["name"]: row for row in store.compare(first, second)["material_differences"]}
        self.assertEqual(set(rows), {"摩拉", "智识之冕", "旧素材", "新素材"})
        self.assertEqual(rows["摩拉"]["count_change"], 30)
        self.assertEqual(rows["摩拉"]["remaining_change"], -40)
        self.assertTrue(rows["智识之冕"]["changed"])
        self.assertIsNone(rows["智识之冕"]["remaining_change"])
        self.assertEqual(rows["旧素材"]["remaining_change"], -2)
        self.assertEqual(rows["新素材"]["first_remaining"], 0)

    def test_growth_cli_calculates_an_exported_snapshot_without_writing_state(self):
        snapshot = replace(self.snapshot, characters=[replace(self.character, level=80, ascension=5)],
                           inventory={"complete": False, "items": [{"id": 202, "count": 123}]})
        goal = AccountGoal(name="离线核算", characters=[CharacterGoal(character_id="Neuvillette", target_level=90)])
        snapshot_path = self.root / "account.json"
        snapshot_path.write_text(json.dumps({"export_format": "genshin-analyzer-account", "snapshot": snapshot.to_dict()}),
                                 encoding="utf-8-sig")
        output = self.root / "result.json"
        repo = Path(__file__).resolve().parents[1]
        subprocess.run(
            [sys.executable, "-m", "artifact_sim", "--output", str(output), "growth",
             "--snapshot", str(snapshot_path), "--goal", "-"],
            cwd=repo, input=json.dumps(goal.to_dict()), encoding="utf-8", capture_output=True, check=True,
        )
        result = json.loads(output.read_text(encoding="utf-8"))
        lines = result["resources"]["lines"]
        mora = next(line for line in lines if line["resource_id"] == 202)
        self.assertEqual(mora["remaining"], mora["count"] - 123)
        self.assertTrue(any(line["remaining"] is None for line in lines))
        self.assertEqual({path.name for path in self.root.iterdir()}, {"account.json", "result.json"})

    def test_old_store_tables_are_migrated_in_place(self):
        db_path = self.root / "old.sqlite3"
        db = sqlite3.connect(db_path)
        db.executescript(
            "CREATE TABLE account_snapshots (id TEXT PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
            "CREATE TABLE account_goals (id TEXT PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
            "CREATE TABLE growth_plans (id TEXT PRIMARY KEY, name TEXT NOT NULL, account_snapshot_id TEXT, goal_id TEXT, data TEXT NOT NULL, input_hash TEXT NOT NULL, created_at TEXT NOT NULL);"
        )
        db.close()
        AccountStore(db_path)
        GoalStore(db_path)
        PlanStore(db_path)
        db = sqlite3.connect(db_path)
        for table in ("account_snapshots", "account_goals", "growth_plans"):
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
            self.assertIn("schema_version", columns)
        db.close()

    def test_external_api_kind_is_not_accepted(self):
        with self.assertRaisesRegex(ValueError, "source.kind"):
            AccountSnapshot(
                source={"kind": "external_api"},
                characters=[self.character],
            )


if __name__ == "__main__":
    unittest.main()
