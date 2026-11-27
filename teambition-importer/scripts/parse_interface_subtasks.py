"""Parse interface task breakdown Markdown into a deterministic creation manifest."""

from __future__ import annotations

import json
import re
from pathlib import Path


PARENT_PREFIX = re.compile(r"^\d+\.\s*")
CHILD_PREFIX = re.compile(r"^\d+\.\d+\s*")


def parse_breakdown(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or line.startswith("| 父任务 "):
            continue

        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) not in (3, 5, 8):
            continue

        target = cells[:3] if len(cells) == 8 else []
        values = cells[3:] if target else cells
        parent_raw, children_raw, acceptance = values[:3]
        if not re.match(r"^\d+\.\s*", parent_raw):
            continue

        children = [
            CHILD_PREFIX.sub("", child).strip()
            for child in children_raw.split("<br>")
            if child.strip()
        ]
        row = {
            "title": PARENT_PREFIX.sub("", parent_raw).strip(),
            "acceptance": acceptance,
            "subtasks": children,
        }
        if target:
            for key, value in zip(("project_name", "category", "sprint_name"), target):
                if value:
                    row[key] = value
        if len(values) == 5:
            if values[3]:
                row["product_manager"] = values[3]
            if values[4]:
                row["proposer"] = values[4]
        rows.append(row)

    return rows


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    items = parse_breakdown(root / "接口子任务拆解文档.md")
    print(
        json.dumps(
            {
                "requirements": len(items),
                "subtasks": sum(len(item["subtasks"]) for item in items),
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
