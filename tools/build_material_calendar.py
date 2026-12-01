from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from data.references import game_data_info, list_game_records
from resources.sources import WEEKDAYS, material_source


def build_calendar(output: Path) -> dict:
    materials = []
    for record in list_game_records("materials"):
        source = material_source(record["id"])
        if source is not None and source["schedule"] is not None:
            materials.append({key: source[key] for key in ("resource_id", "name", "type", "rarity", "schedule")})
    if not materials:
        raise ValueError("离线图鉴没有可发布的已核对素材排期")
    materials.sort(key=lambda row: (row["schedule"]["domain_id"], row["rarity"] or 0, row["resource_id"]))
    data = {"game_version": game_data_info()["game_version"], "weekdays": WEEKDAYS, "materials": materials}
    output.mkdir(parents=True, exist_ok=True)
    javascript = Path(__file__).with_name("material_calendar.js").read_text(encoding="utf-8").encode("utf-8")
    revision = hashlib.sha256(javascript).hexdigest()[:12]
    page = Path(__file__).with_name("material_calendar.html").read_text(encoding="utf-8")
    page = page.replace('src="calendar.js"', f'src="calendar.js?v={revision}"')
    (output / "index.html").write_bytes(page.encode("utf-8"))
    (output / "calendar.js").write_bytes(javascript)
    (output / "materials.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description="生成公开材料日历的静态文件")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = build_calendar(args.output)
    print(f"离线图鉴 {data['game_version']}，已导出 {len(data['materials'])} 项材料。")


if __name__ == "__main__":
    main()
