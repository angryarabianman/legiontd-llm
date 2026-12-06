#!/usr/bin/env python3
"""Собрать ltd/data/mega.json из карты Legion TD Mega 3.43d7: юниты пророка с улучшениями, волны,
наёмники, цены экономики.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/dump_mega_data.py

Файл лежит в git: по нему работают исполнитель ходов (цены, еда, улучшения) и будущий словарь модели.
Перезапускать нужно только при смене карты.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ltd.lane import PROPHET, PROPHET_TIERS  # noqa: E402
from ltd.mapdata import MapData  # noqa: E402
from ltd.mega import MEGA_MAP  # noqa: E402

OUT = ROOT / "ltd" / "data" / "mega.json"


def clean(text: str) -> str:
    return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", text or "").replace("|n", " ").strip()


def num(value: str | None, default=0):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return int(f) if f == int(f) else f


def main() -> int:
    d = MapData(MEGA_MAP)
    s = d.script.replace("\r", "\n")

    def ability_name(code: str) -> str:
        return clean(d.profile.get(code, {}).get("Name", code).split('","')[0])

    def unit(code: str) -> dict:
        u = d.unit(code)
        if not u:
            raise KeyError(code)
        dice, sides, plus = num(u.get("dice1")), num(u.get("sides1")), num(u.get("dmgplus1"))
        abil = [a for a in (u.get("abilList") or "").split(",") if a and a != "_"]
        return {
            "name": clean(u.get("Name", "")),
            "gold": num(u.get("goldcost")),
            "lumber": num(u.get("lumbercost")),
            "food": num(u.get("fused")),
            "hp": num(u.get("HP")),
            "armor": num(u.get("def")),
            "armor_type": u.get("defType", ""),
            "attack_type": u.get("atkType1", ""),
            "damage": [plus + dice, plus + dice * sides],
            "cooldown": num(u.get("cool1")),
            "range": num(u.get("rangeN1")),
            "speed": num(u.get("spd")),
            "flying": u.get("movetp") in ("fly", "hover"),
            "abilities": {a: ability_name(a) for a in abil},
            "upgrades": [c for c in (u.get("Upgrade") or "").split(",") if c],
        }

    units: dict[str, dict] = {}

    def add_fighter(code: str, tier: int, base: str, total: int) -> None:
        if code in units:
            return
        u = unit(code)
        u["kind"], u["tier"], u["base"] = "fighter", tier, base
        raw = d.unit(code)
        u["build_seconds"] = num(raw.get("bldtm"))
        # Ставится только поверх другого здания: это не боец, а «насадка» на своего бойца (Parasite). Карта
        # убирает её в конце стройки, бойцу под ней даёт способность Infection; на пустой клетке возвращает золото.
        u["attach"] = raw.get("requirePlace") == "unbuildable"
        # «Стоимость» бойца по счёту карты (поле points): за неё он продаётся (100% в паузу постройки, потом 50%).
        # Обычно равна цене вместе с тем, из чего улучшен; расхождения печатаются при сборке.
        u["value"] = num(raw.get("points"))
        if u["value"] != total + u["gold"]:
            print(f"  стоимость {code} {u['name']}: {u['value']}, а сумма цен по цепочке {total + u['gold']}")
        units[code] = u
        for up in u["upgrades"]:
            add_fighter(up, tier, base, total + u["gold"])

    builds = set(d.unit(PROPHET)["Builds"].split(","))
    for tier, codes in enumerate(PROPHET_TIERS, 1):
        for code in codes:
            if code not in builds:
                print(f"внимание: {code} нет в списке построек пророка")
            add_fighter(code, tier, code, 0)

    # волны: ev[уровень] — код крипа (присваивания идут по порядку), Wv — число крипов, yv — награда за одного
    creeps = re.findall(r"set ev\[iv\]='(\w{4})'", s)
    counts = [int(x) for x in re.search(r'set Wv="([^"]*)"', s).group(1).split(",") if x]
    bounty = [int(x) for x in re.search(r'set yv="([^"]*)"', s).group(1).split(",") if x]
    waves = []
    for level, code in enumerate(creeps, 1):
        if code not in units:
            units[code] = unit(code) | {"kind": "creep"}
        waves.append({
            "level": level, "creep": code, "count": counts[level - 1], "bounty": bounty[level - 1],
            "prep_seconds": 40 + level // 2,  # Zv[уровень]: пауза перед этой волной (перед первой — около 80 с)
        })

    mercs = []
    for shop in ("n011", "h05D"):
        for code in d.unit(shop)["Sellunits"].split(","):
            raw = d.unit(code)
            units[code] = unit(code) | {"kind": "mercenary", "income": num(raw.get("points")), "shop": shop}
            mercs.append(code)

    def research(code: str) -> dict:
        r = d.slk["UpgradeData"][code]
        return {"levels": num(r["maxlevel"]), "gold": [num(r["goldbase"]), num(r["goldmod"])],
                "lumber": [num(r["lumberbase"]), num(r["lumbermod"])], "seconds": [num(r["timebase"]), num(r["timemod"])]}

    wisp = d.unit("e003")
    data = {
        "map": "Legion TD Mega 3.43d7",
        "prophet": {"builder": PROPHET, "tiers": [list(t) for t in PROPHET_TIERS]},
        "units": units,
        "waves": waves,
        "mercenaries": mercs,
        "economy": {
            "start": {"gold": 300, "lumber": 100, "food_cap": 15},
            "worker": {"code": "e003", "trained_at": "h023", "gold": num(wisp["goldcost"]), "food": num(wisp["fused"]),
                       "max": 7},
            # цена уровня n (с нуля): base + mod * n
            "research": {
                "food": {"code": "R00I", "at": "h024", "food_cap": 8, **research("R00I")},
                "lumber_1": {"code": "R003", "at": "h023", **research("R003")},
                "lumber_2": {"code": "R00H", "at": "h023", **research("R00H")},
            },
            "king_upgrades": {c: {"name": clean(d.unit(c)["Name"]), "lumber": num(d.unit(c)["lumbercost"]),
                                  "income": 3, "at": "h023"} for c in ("u008", "u009", "u00A")},
            "sell_refund": {"built_this_round": 1.0, "older": 0.5},
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    kinds = {}
    for u in units.values():
        kinds[u["kind"]] = kinds.get(u["kind"], 0) + 1
    print(f"{OUT}: {kinds}, волн {len(waves)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
