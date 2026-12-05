#!/usr/bin/env python3
"""Достать файлы из карты Warcraft III (.w3x) по известным именам.

Карта — это MPQ-архив с заголовком HM3W на 512 байт. Защищённые карты не содержат
списка файлов, поэтому читаем по стандартным именам.

    python3 -m venv venv && venv/bin/pip install mpyq
    venv/bin/python -I tools/extract_map.py "LegionTD X3 2.9(p).w3x" extracted/

Карта — чужой файл из интернета: запускать с -I и не из папки, куда идёт распаковка.
"""

import sys
from pathlib import Path

import mpyq

NAMES = [
    "war3map.j", "Scripts\\war3map.j", "war3map.w3i", "war3map.wts",
    "war3map.w3u", "war3map.w3t", "war3map.w3a", "war3map.w3b", "war3map.w3q", "war3map.w3h",
    "war3map.w3e", "war3map.doo", "war3mapUnits.doo", "war3map.w3r", "war3map.wpm",
    "war3mapMisc.txt", "war3mapSkin.txt", "war3mapExtra.txt",
    "Units\\UnitData.slk", "Units\\UnitBalance.slk", "Units\\UnitWeapons.slk", "Units\\UnitUI.slk",
    "Units\\UnitAbilities.slk", "Units\\AbilityData.slk", "Units\\UpgradeData.slk", "Units\\ItemData.slk",
    "Units\\CampaignUnitFunc.txt", "Units\\CampaignUnitStrings.txt",
    "Units\\CampaignAbilityFunc.txt", "Units\\CampaignAbilityStrings.txt",
]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    offset = data.find(b"MPQ\x1a")
    if offset < 0:
        print("в файле нет MPQ-архива")
        return 1
    mpq_path = out / "map.mpq"
    mpq_path.write_bytes(data[offset:])
    archive = mpyq.MPQArchive(str(mpq_path), listfile=False)
    print(f"архив со смещения {offset}, файлов в таблице: {archive.header['block_table_entries']}")
    for name in NAMES:
        try:
            content = archive.read_file(name)
        except Exception as error:  # неизвестное сжатие и т.п.
            print(f"{name}: ошибка {type(error).__name__}: {error}")
            continue
        if content is None:
            continue
        (out / name.replace("\\", "_")).write_bytes(content)
        print(f"{name}: {len(content)} байт")
    return 0


if __name__ == "__main__":
    sys.exit(main())
