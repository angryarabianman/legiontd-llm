"""Чтение таблиц данных из карты Warcraft III: SLK-таблицы и текстовые профили юнитов.

Карта Legion TD Mega собрана оптимизатором: данные объектов лежат не в war3map.w3u, а в готовых
таблицах `Units\\*.slk` и профилях `Units\\*Func.txt` / `*Strings.txt`. Читаем их через StormLib
из warcraftsim (архив защищён: списка файлов нет, имена известны заранее).
"""

from __future__ import annotations

import re
from pathlib import Path

SLK_FILES = ("UnitBalance", "UnitWeapons", "UnitData", "UnitAbilities", "UnitUI", "AbilityData", "UpgradeData",
             "ItemData")
PROFILE_RACES = ("Human", "Orc", "Undead", "NightElf", "Neutral", "Campaign")
PROFILE_KINDS = ("UnitFunc", "UnitStrings", "AbilityFunc", "AbilityStrings", "UpgradeFunc", "UpgradeStrings")


def parse_slk(text: str) -> dict[str, dict[str, str]]:
    """SLK -> {id строки: {имя столбца: значение}}. Первая строка таблицы — заголовки, первый столбец — id."""
    cells: dict[int, dict[int, str]] = {}
    x = y = 0
    for line in text.replace("\r", "").split("\n"):
        if not line.startswith("C;"):
            continue
        value = None
        for part in _split_fields(line[2:]):
            if part[:1] == "X":
                x = int(part[1:])
            elif part[:1] == "Y":
                y = int(part[1:])
            elif part[:1] == "K":
                value = part[1:]
        if value is None:
            continue
        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        cells.setdefault(y, {})[x] = value
    header = cells.get(1, {})
    out: dict[str, dict[str, str]] = {}
    for y, row in cells.items():
        if y == 1 or 1 not in row:
            continue
        out[row[1]] = {header[x]: v for x, v in row.items() if x in header and x != 1}
    return out


def _split_fields(s: str) -> list[str]:
    """Поля записи SLK разделены «;», но внутри кавычек «;» — часть значения."""
    out, cur, quoted = [], [], False
    for ch in s:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def parse_profile(text: str) -> dict[str, dict[str, str]]:
    """Текстовый профиль ([код] и строки ключ=значение) -> {код: {ключ: значение}}."""
    out: dict[str, dict[str, str]] = {}
    cur = None
    for line in text.replace("\r", "").split("\n"):
        m = re.match(r"^\[(\w{4})\]\s*$", line)
        if m:
            cur = out.setdefault(m.group(1), {})
        elif cur is not None and "=" in line and not line.startswith("//"):
            key, value = line.split("=", 1)
            cur.setdefault(key.strip(), value.strip().strip('"'))
    return out


class MapData:
    """Таблицы карты, слитые по коду объекта: `units["h01P"]["goldcost"]`."""

    def __init__(self, map_path: str | Path):
        from warcraftsim.data.mpq import MpqArchive

        self.slk: dict[str, dict[str, dict[str, str]]] = {}
        self.profile: dict[str, dict[str, str]] = {}
        with MpqArchive(Path(map_path).expanduser()) as m:
            for name in SLK_FILES:
                path = f"Units\\{name}.slk"
                self.slk[name] = parse_slk(m.read(path).decode("latin-1")) if path in m else {}
            for race in PROFILE_RACES:
                for kind in PROFILE_KINDS:
                    path = f"Units\\{race}{kind}.txt"
                    if path in m:
                        for code, fields in parse_profile(m.read(path).decode("utf-8", "replace")).items():
                            self.profile.setdefault(code, {}).update(fields)
            script = "war3map.j" if "war3map.j" in m else "Scripts\\war3map.j"
            self.script = m.read(script).decode("latin-1").replace("\r\n", "\n")

    def unit(self, code: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for name in ("UnitBalance", "UnitWeapons", "UnitData", "UnitAbilities", "UnitUI"):
            out.update(self.slk[name].get(code, {}))
        out.update(self.profile.get(code, {}))
        return out
