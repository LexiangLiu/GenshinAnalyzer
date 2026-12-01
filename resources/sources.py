from __future__ import annotations

from data.references import get_game_record


WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def material_source(resource_id: str | int) -> dict | None:
    """Read acquisition information supported by the pinned material and domain catalogs."""
    try:
        record = get_game_record("materials", resource_id)
    except ValueError:
        return None
    schedule = None
    days = tuple(record.get("daysOfWeek") or ())
    if days and set(days) <= set(WEEKDAYS) and record.get("dropDomainId") is not None:
        try:
            domain = get_game_record("domains", record["dropDomainId"])
        except ValueError:
            domain = {}
        rewards = {item.get("id") for item in domain.get("rewardPreview", ())}
        if record["id"] in rewards and set(days) == set(domain.get("daysOfWeek") or ()):
            schedule = {
                "domain_id": domain["id"],
                "stage": domain["name"],
                "entrance": domain.get("entranceName"),
                "region": domain.get("regionName"),
                "days": [day for day in WEEKDAYS if day in days],
            }
    hints = [hint for hint in record.get("sources", ()) if hint and not hint.startswith("占位-")]
    return {
        "resource_id": record["id"],
        "name": record["name"],
        "type": record.get("typeText"),
        "rarity": record.get("rarity"),
        "hints": hints,
        "schedule": schedule,
    }
