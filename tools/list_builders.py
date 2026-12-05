#!/usr/bin/env python3
"""Напечатать строителей карты и что они строят, по извлечённому Units_CampaignUnitFunc.txt.

    python3 -I tools/list_builders.py extracted/
"""

import re
import sys
from pathlib import Path


def sections(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    current = None
    for line in text.replace("\r", "").split("\n"):
        header = re.match(r"^\[(\w{4})\]$", line)
        if header:
            current = header.group(1)
            out[current] = {}
        elif current and "=" in line:
            key, value = line.split("=", 1)
            out[current].setdefault(key, value)
    return out


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    units = sections((Path(sys.argv[1]) / "Units_CampaignUnitFunc.txt").read_text(encoding="latin-1"))

    def name(code: str) -> str:
        return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", units.get(code, {}).get("Name", "?"))

    print(f"юнитов: {len(units)}, с улучшением: {sum(1 for u in units.values() if u.get('Upgrade'))}")
    for key, title in (("Builds", "строит"), ("Trains", "нанимает")):
        print(f"\n== {title}")
        for code, unit in units.items():
            if not unit.get(key) or not code.startswith(("u0", "h0")):
                continue  # стандартные юниты игры пропускаем
            items = ", ".join(f"{c} {name(c)}" for c in unit[key].split(","))
            print(f"{code} {name(code)}: {items}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
