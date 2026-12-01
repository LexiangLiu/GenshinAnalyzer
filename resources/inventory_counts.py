from __future__ import annotations

from typing import Mapping


def inventory_item_counts(inventory: Mapping[str, object] | None) -> dict[str, int]:
    if not isinstance(inventory, Mapping):
        return {}
    raw = inventory.get("items", inventory)
    result = {}
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            count = value.get("count") if isinstance(value, Mapping) else value
            if type(count) is int and count >= 0:
                result[str(key)] = count
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            count = item.get("count")
            key = item.get("id", item.get("name"))
            if key is not None and type(count) is int and count >= 0:
                result[str(key)] = count
    return result


def patch_inventory_items(
    inventory: Mapping[str, object], updates: Mapping[str | int, tuple[str | None, int | None]],
) -> dict | list:
    """Patch selected IDs and their unambiguous name aliases, preserving stored row details."""
    aliases = {name: resource_id for resource_id, (name, _) in updates.items() if name}
    aliases.update({str(resource_id): resource_id for resource_id in updates})
    pending = set(updates)
    raw = inventory.get("items", inventory)
    if isinstance(raw, (list, tuple)):
        rows = []
        for item in raw:
            key = item.get("id", item.get("name")) if isinstance(item, Mapping) else None
            resource_id = aliases.get(str(key)) if key is not None else None
            if resource_id is None:
                rows.append(item)
                continue
            pending.discard(resource_id)
            count = updates[resource_id][1]
            if count is not None:
                rows.append({**item, "count": count})
        rows.extend({"id": resource_id, "count": count}
                    for resource_id, (_, count) in updates.items() if resource_id in pending and count is not None)
        return rows

    items = dict(raw) if isinstance(raw, Mapping) else {}
    if raw is inventory:
        known = inventory_item_counts(inventory).keys() - {"complete", "artifact_count"}
        items = {key: value for key, value in items.items() if str(key) in known}
    for key in tuple(items):
        resource_id = aliases.get(str(key))
        if resource_id is None:
            continue
        pending.discard(resource_id)
        count = updates[resource_id][1]
        if count is None:
            del items[key]
        else:
            items[key] = {**items[key], "count": count} if isinstance(items[key], Mapping) else count
    items.update({str(resource_id): count
                  for resource_id, (_, count) in updates.items() if resource_id in pending and count is not None})
    return items
