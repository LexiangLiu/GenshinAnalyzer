from __future__ import annotations

from pathlib import Path
from typing import Mapping
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import contextmanager
from uuid import UUID

from account.models import AccountSnapshot, CharacterState
from account.store import AccountStore
from account.importer import account_snapshot_import_name, import_account_snapshot, import_account_snapshot_batch
from data.references import game_data_info
from goals.models import AccountGoal
from goals.store import GoalStore
from planning_v2.service import GROWTH_PLAN_CALCULATION_VERSION, calculate_growth_plan
from plans.store import PlanStore
from resources.inventory_counts import inventory_item_counts, patch_inventory_items
from resources.sources import WEEKDAYS, material_source
from .backup import PersistenceBackup


class PlanningService:
    """Persisted application boundary without subprocesses or external account imports."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.accounts = AccountStore(self.root / "accounts.sqlite3")
        self.goals = GoalStore(self.root / "accounts.sqlite3")
        self.plans = PlanStore(self.root / "accounts.sqlite3")
        self.persistence = PersistenceBackup(self.root)
        self._cache_db = self.root / "calculation_cache.sqlite3"
        with self._cache_connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS calculation_cache (
                    cache_key TEXT PRIMARY KEY,
                    account_snapshot_id TEXT NOT NULL,
                    goal_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_calc_cache_snapshot_goal ON calculation_cache(account_snapshot_id, goal_id)")

    @contextmanager
    def _cache_connect(self):
        db = sqlite3.connect(self._cache_db)
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute("PRAGMA journal_mode = WAL")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _cache_key(
        account_snapshot_id: str,
        goal_id: str,
        snapshot: Mapping[str, object],
        goal: Mapping[str, object],
        inventory: Mapping[str, object] | None,
        engine_results: Mapping[str, object] | None,
    ) -> str:
        payload = {
            "calculation_version": GROWTH_PLAN_CALCULATION_VERSION,
            "account_snapshot_id": account_snapshot_id,
            "goal_id": goal_id,
            "snapshot": snapshot,
            "goal": goal,
            "inventory": inventory,
            "engine_results": engine_results or {},
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def invalidate_cache(
        self,
        *,
        account_snapshot_id: str | None = None,
        goal_id: str | None = None,
    ) -> int:
        with self._cache_connect() as db:
            if account_snapshot_id is not None and goal_id is not None:
                cursor = db.execute(
                    "DELETE FROM calculation_cache WHERE account_snapshot_id = ? AND goal_id = ?",
                    (account_snapshot_id, goal_id),
                )
            elif account_snapshot_id is not None:
                cursor = db.execute(
                    "DELETE FROM calculation_cache WHERE account_snapshot_id = ?",
                    (account_snapshot_id,),
                )
            elif goal_id is not None:
                cursor = db.execute(
                    "DELETE FROM calculation_cache WHERE goal_id = ?",
                    (goal_id,),
                )
            else:
                cursor = db.execute("DELETE FROM calculation_cache")
            return cursor.rowcount

    def calculate_and_save(
        self,
        *,
        account_snapshot_id: str,
        goal_id: str,
        name: str = "养成方案",
        inventory: Mapping[str, object] | None = None,
        engine_results: Mapping[str, object] | None = None,
    ) -> dict:
        account = self.accounts.get(account_snapshot_id)
        goal_row = self.goals.get(goal_id)
        goal = AccountGoal.from_dict(goal_row["goal"])
        cache_key = self._cache_key(
            account_snapshot_id,
            goal_id,
            account["snapshot"],
            goal_row["goal"],
            inventory,
            engine_results,
        )
        with self._cache_connect() as db:
            row = db.execute(
                "SELECT plan_id FROM calculation_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is not None:
            try:
                plan = self.plans.get(row[0])
                return {
                    "plan_id": row[0],
                    "plan": plan,
                    "cache": "hit",
                    "invalidation_scope": "none",
                }
            except ValueError:
                with self._cache_connect() as db:
                    db.execute(
                        "DELETE FROM calculation_cache WHERE cache_key = ?",
                        (cache_key,),
                    )
        result = calculate_growth_plan(
            goal,
            account["snapshot"],
            inventory=inventory,
            engine_results=engine_results,
        )
        plan_id = self.plans.save(
            result,
            name=name,
            account_snapshot_id=account_snapshot_id,
            goal_id=goal_id,
        )
        with self._cache_connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO calculation_cache "
                "(cache_key, account_snapshot_id, goal_id, plan_id) VALUES (?, ?, ?, ?)",
                (cache_key, account_snapshot_id, goal_id, plan_id),
            )
        return {
            "plan_id": plan_id,
            "plan": self.plans.get(plan_id),
            "cache": "miss",
            "invalidation_scope": "account_snapshot_or_goal_changed",
        }

    def update_snapshot(
        self,
        account_snapshot_id: str,
        *,
        character_updates: Mapping[str, Mapping[str, object]] | None = None,
        inventory_updates: Mapping[str, object] | None = None,
        equipment_updates: Mapping[str, object] | None = None,
        metadata_updates: Mapping[str, object] | None = None,
        name: str | None = None,
    ) -> dict:
        """Create a new snapshot for a partial state update; retain the old snapshot."""
        if character_updates is None:
            character_updates = {}
        elif not isinstance(character_updates, Mapping) or any(
            not isinstance(update, Mapping) for update in character_updates.values()
        ):
            raise ValueError("角色状态更新必须按角色身份填写")
        account = self.accounts.get(account_snapshot_id)
        old = AccountSnapshot.from_dict(account["snapshot"])
        if character_updates.keys() - {character.identity for character in old.characters}:
            raise ValueError("账号快照中没有可更新的目标角色")
        characters = []
        changed_characters = set()
        for character in old.characters:
            update = character_updates.get(character.identity)
            if update is None:
                characters.append(character)
                continue
            changed_characters.add(character.identity)
            talents = dict(character.talents)
            if update.get("talents") is not None:
                if not isinstance(update["talents"], Mapping):
                    raise ValueError("角色天赋更新必须按天赋名称填写")
                talents.update(update["talents"])
            weapon_id = update.get("weapon_id", character.weapon_id)
            weapon_level = character.weapon_level
            if update.get("weapon_level") is not None:
                weapon_level = int(update["weapon_level"])
                if not 1 <= weapon_level <= 90:
                    raise ValueError("武器等级必须介于 1 和 90")
            weapon_ascension = character.weapon_ascension
            if weapon_id != character.weapon_id or weapon_level != character.weapon_level:
                weapon_ascension = None
            characters.append(CharacterState(
                identity=character.identity,
                level=int(update.get("level", character.level)),
                ascension=int(update.get("ascension", character.ascension)),
                constellation=int(update.get("constellation", character.constellation)),
                talents=talents,
                weapon_id=weapon_id,
                weapon_level=weapon_level,
                weapon_ascension=update.get("weapon_ascension", weapon_ascension),
                weapon_refinement=(
                    int(update["weapon_refinement"])
                    if update.get("weapon_refinement") is not None
                    else character.weapon_refinement
                ),
                equipped_artifact_ids=tuple(
                    update.get(
                        "equipped_artifact_ids",
                        character.equipped_artifact_ids,
                    )
                ),
            ))
        inventory = dict(old.inventory)
        if isinstance(inventory_updates, Mapping):
            inventory.update(inventory_updates)
        equipment = dict(old.equipment)
        if isinstance(equipment_updates, Mapping):
            equipment.update(equipment_updates)
        metadata = dict(old.metadata)
        if isinstance(metadata_updates, Mapping):
            metadata.update(metadata_updates)
        updated = AccountSnapshot(
            source=dict(old.source),
            characters=characters,
            inventory=inventory,
            equipment=equipment,
            metadata=metadata,
            schema_version=old.schema_version,
        )
        new_id = self.accounts.save(
            updated,
            name or f"{account['name']}（更新）",
        )
        invalidated = self.invalidate_cache(account_snapshot_id=account_snapshot_id)
        return {
            "previous_snapshot_id": account_snapshot_id,
            "snapshot_id": new_id,
            "snapshot": self.accounts.get(new_id),
            "changed_characters": sorted(changed_characters),
            "invalidated_cache_entries": invalidated,
            "invalidation_scope": (
                f"account_snapshot:{account_snapshot_id}"
                if changed_characters or inventory_updates or equipment_updates or metadata_updates
                else "none"
            ),
        }

    def update_goal(self, goal_id: str, goal: AccountGoal) -> dict:
        """Update a goal in place and invalidate every cache associated with it."""
        if not isinstance(goal, AccountGoal):
            raise ValueError("goal 必须是 AccountGoal")
        self.goals.update(goal_id, goal)
        invalidated = self.invalidate_cache(goal_id=goal_id)
        return {
            "goal_id": goal_id,
            "goal": self.goals.get(goal_id),
            "invalidated_cache_entries": invalidated,
            "invalidation_scope": f"goal:{goal_id}",
        }

    def recalculate(
        self,
        *,
        account_snapshot_id: str,
        goal_id: str,
        name: str = "更新后养成方案",
        inventory: Mapping[str, object] | None = None,
        engine_results: Mapping[str, object] | None = None,
    ) -> dict:
        return self.calculate_and_save(
            account_snapshot_id=account_snapshot_id,
            goal_id=goal_id,
            name=name,
            inventory=inventory,
            engine_results=engine_results,
        )

    def list_plans(self) -> list[dict]:
        return self.plans.list()

    def plan_material_sources(self, plan_id: str) -> dict:
        plan = self.plans.get(plan_id)
        lines = plan["data"].get("resources", {}).get("lines", ())
        snapshot_id = plan["account_snapshot_id"]
        inventory = self.accounts.get(snapshot_id)["snapshot"]["inventory"] if snapshot_id else {}
        counts = inventory_item_counts(inventory)
        return {
            "schema_version": 1,
            "game_version": game_data_info()["game_version"],
            "weekdays": list(WEEKDAYS),
            "inventory_complete": inventory.get("complete") is True,
            "materials": [
                {**line, "acquisition": material_source(line["resource_id"]),
                 "recorded_count": counts.get(str(line["resource_id"]), counts.get(line["name"]))}
                for line in lines
            ],
        }

    def update_plan_material_counts(self, plan_id: str, counts: Mapping[str, int | None]) -> dict:
        plan = self.plans.get(plan_id)
        snapshot_id = plan["account_snapshot_id"]
        if not snapshot_id:
            raise ValueError("方案缺少可编辑的账号快照")
        lines = {str(line["resource_id"]): line for line in plan["data"].get("resources", {}).get("lines", ())}
        if not counts or counts.keys() - lines.keys():
            raise ValueError("请选择这份方案所需的材料")
        if any(count is not None and (type(count) is not int or not 0 <= count <= 2**53 - 1) for count in counts.values()):
            raise ValueError("材料数量必须是非负整数或留空")
        names = Counter(line["name"] for line in lines.values())
        updates = {
            lines[key]["resource_id"]: (
                lines[key]["name"] if names[lines[key]["name"]] == 1 else None,
                count,
            )
            for key, count in counts.items()
        }
        inventory = self.accounts.get(snapshot_id)["snapshot"]["inventory"]
        result = self.update_snapshot(snapshot_id, inventory_updates={"items": patch_inventory_items(inventory, updates)})
        return {"snapshot_id": result["snapshot_id"], "previous_snapshot_id": snapshot_id}

    def export_snapshot(self, snapshot_id: str) -> dict:
        return self.accounts.export(snapshot_id)

    def import_snapshot(
        self, payload: Mapping[str, object], name: str | None = None, *, default_name: str = "导入账号快照",
    ) -> dict:
        snapshot = import_account_snapshot(payload)
        snapshot_id = self.accounts.save(
            snapshot,
            str(name or account_snapshot_import_name(payload, default_name)),
        )
        return {
            "snapshot_id": snapshot_id,
            "snapshot": self.accounts.get(snapshot_id),
        }

    def save_snapshot_batch(self, payload: object) -> dict:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("request_id"), str):
            raise ValueError("批量保存需要有效的批次标识")
        try:
            request_id = str(UUID(payload["request_id"]))
        except ValueError as exc:
            raise ValueError("批次标识无效") from exc
        checked = import_account_snapshot_batch(payload)
        if checked["rejected"]:
            first = checked["rejected"][0]
            raise ValueError(f"第 {first['index'] + 1} 项未通过校验：{first['error']}")
        if not checked["accepted"]:
            raise ValueError("请至少选择一份有效快照")
        rows = [(item["name"], AccountSnapshot.from_dict(item["snapshot"])) for item in checked["accepted"]]
        ids = self.accounts.save_import_batch(request_id, rows)
        return {"saved": [{"snapshot_id": saved_id, "name": name} for saved_id, (name, _) in zip(ids, rows)]}

    def health(self) -> dict:
        return self.persistence.health()

    def backup(self, destination: str | Path) -> dict:
        return self.persistence.create(destination)

    def restore(self, backup_dir: str | Path) -> dict:
        return self.persistence.restore(backup_dir, replace=True, prepare_accounts=PlanStore)

    def compare_plans(self, first_id: str, second_id: str) -> dict:
        return self.plans.compare(first_id, second_id)

    def decision_query(
        self,
        query: str,
        *,
        plan_id: str | None = None,
        second_plan_id: str | None = None,
    ) -> dict:
        if query not in (
            "weapon_or_character",
            "next_domain",
            "next_goal",
            "missing_resources",
            "plan_difference",
        ):
            raise ValueError("未知养成决策查询")
        if plan_id is None:
            plans = self.plans.list(include_archived=False)
            if not plans:
                raise ValueError("尚无可查询方案")
            plan_id = plans[0]["id"]
        plan = self.plans.get(plan_id)
        data = plan["data"]

        if query == "weapon_or_character":
            candidates = [
                action for action in data.get("actions", [])
                if action["action_type"] in ("weapon_upgrade", "character_ascension", "talent_upgrade")
            ]
            ranked = sorted(
                candidates,
                key=lambda action: (
                    action["feasibility"] not in ("ready", "cost_remaining"),
                    -float(action["priority"]),
                ),
            )
            return {
                "query": query,
                "recommendation": ranked[0] if ranked else None,
                "candidates": ranked,
                "confidence": data.get("confidence", {}),
                "coverage": data.get("coverage", {}),
                "method": data.get("method", {}),
            }
        if query == "next_domain":
            artifact_actions = [
                action for action in data.get("actions", [])
                if action["action_type"] == "artifact_farming"
            ]
            engines = data.get("engine_results") or {}
            account_farming = engines.get("monte_carlo") or {}
            budget = account_farming.get("ranking_budget")
            rankings = account_farming.get("rankings")
            account_ranking = next((
                tier.get("domains") for tier in (rankings if isinstance(rankings, list) else [])
                if isinstance(tier, Mapping) and tier.get("resin") == budget
            ), None)
            if isinstance(account_ranking, list) and account_ranking:
                source = "account_farming"
                domains = account_ranking
                recommended_id = account_farming.get("recommended_domain_id")
                gain_key = "gain_per_100_resin_pct"
            else:
                source = "single_drop"
                domain_plan = engines.get("domain_plan") or {}
                domains = domain_plan.get("domains")
                recommended_id = domain_plan.get("recommended_domain_id")
                gain_key = "score_pct_per_100_resin"
            domain_rows = [
                domain for domain in (domains if isinstance(domains, list) else [])
                if isinstance(domain, Mapping)
            ]
            recommended = next((
                domain for domain in domain_rows
                if recommended_id is not None and domain.get("domain_id") == recommended_id
            ), None)
            recommendation = None
            reason = "此方案没有刷本分析结果。请先运行秘境规划或账号刷本，再保存养成方案。"
            if domain_rows:
                reason = "当前刷本分析没有推荐秘境。"
            if recommended is not None:
                recommendation = {
                    "action_type": "artifact_farming",
                    "domain_id": recommended["domain_id"],
                    "domain_name": recommended.get("domain_name"),
                    "source": source,
                    "resin_budget": budget if source == "account_farming" else None,
                    "gain_per_100_resin_pct": recommended.get(gain_key),
                }
                reason = None
            return {
                "query": query,
                "recommendation": recommendation,
                "reason": reason,
                "candidates": artifact_actions,
                "confidence": data.get("confidence", {}),
            }
        if query == "next_goal":
            short_route = data.get("routes", {}).get("short", [])
            candidates = [
                action for action in short_route
                if action["feasibility"] in ("ready", "cost_remaining")
            ]
            return {
                "query": query,
                "recommendation": candidates[0] if candidates else None,
                "candidates": short_route,
                "missing": data.get("warnings", []),
                "confidence": data.get("confidence", {}),
            }
        if query == "missing_resources":
            return {
                "query": query,
                "lines": data.get("resources", {}).get("lines", []),
                "missing": data.get("resources", {}).get("unknown", []),
                "activities": data.get("activities", {}),
                "confidence": data.get("confidence", {}),
            }
        if not second_plan_id:
            raise ValueError("plan_difference 需要 second_plan_id")
        comparison = self.compare_plans(plan_id, second_plan_id)
        return {
            "query": query,
            "first_plan_id": plan_id,
            "second_plan_id": second_plan_id,
            "comparison": comparison,
            "confidence": {
                "first": plan["data"].get("confidence", {}),
                "second": self.plans.get(second_plan_id)["data"].get("confidence", {}),
            },
        }
