"""Проверка хода по записи, без игры: допустим ли список действий в данном состоянии паузы.

Нужна для метрики «доля допустимых ходов» и как страховка перед тем, как отдавать ход модели в игру.
Проверяется то, что видно из состояния: выпавшие юниты и их остаток, свободные клетки, золото, дерево, еда,
цепочки улучшений, пределы экономики. Не проверяется то, чего в состоянии нет: время (успеет ли пророк до волны,
занята ли ратуша), точное количество дерева (оно прибывает во время паузы: проверка с допуском) и запас
наёмников в лавке сверх трёх штук за паузу.
"""

from __future__ import annotations

from .bots import KING_UPS, MERCS
from .lane import LANES
from .match import ECON, UNITS

_LANE = LANES[1]


def check_move(state: dict, actions: list[list]) -> list[str]:
    """Причина отказа для каждого действия по порядку ("" — допустимо). Допустимые действия применяются к
    копии состояния, так что следующие проверяются уже с учётом предыдущих."""
    gold, lumber = state["gold"], state["lumber"]
    food, cap = state["food"]
    left = {code: n for code, n in state["roll"]}
    board = {(c, r): [code, bool(inf), False] for c, r, code, inf in state["board"]}  # код, насадка, построен сейчас
    workers, lum_level = state["workers"], state["lumber_level"]
    bought: dict[str, int] = {}
    # дерево прибывает и во время паузы (рабочие носят его постоянно), поэтому проверка дерева — с допуском
    lumber += 40 + 12 * workers * (1 + lum_level // 2)
    out = []

    def one(a) -> str:
        nonlocal gold, lumber, food, cap, workers, lum_level
        name = a[0]
        if name == "build":
            _, code, col, row = a
            u = UNITS.get(code)
            if u is None or code not in left:
                return "not_rolled"
            if left[code] <= 0:
                return "used_up"
            if (col, row) not in _LANE:
                return "bad_cell"
            if u["attach"]:
                if (col, row) not in board:
                    return "empty"
                if board[col, row][1]:
                    return "infected"
            elif (col, row) in board:
                return "occupied"
            if gold < u["gold"]:
                return "no_gold"
            if food + u["food"] > cap:
                return "no_food"
            gold, food, left[code] = gold - u["gold"], food + u["food"], left[code] - 1
            if u["attach"]:
                board[col, row][1] = True
            else:
                board[col, row] = [code, False, True]
            return ""
        if name == "upgrade":
            _, col, row, code = a
            if (col, row) not in board:
                return "empty" if (col, row) in _LANE else "bad_cell"
            cur = UNITS[board[col, row][0]]
            if code not in cur["upgrades"]:
                return "bad_upgrade"
            if gold < UNITS[code]["gold"]:
                return "no_gold"
            if food + UNITS[code]["food"] - cur["food"] > cap:
                return "no_food"
            gold, food = gold - UNITS[code]["gold"], food + UNITS[code]["food"] - cur["food"]
            board[col, row][0] = code
            return ""
        if name == "sell":
            _, col, row = a
            if (col, row) not in board:
                return "empty" if (col, row) in _LANE else "bad_cell"
            code, infected, fresh = board.pop((col, row))
            u = UNITS[code]
            gold += u["value"] if fresh else u["value"] // 2
            food -= u["food"] + (1 if infected else 0)
            if fresh and u.get("base") in left:
                left[u["base"]] += 1  # продажа построенного в эту паузу возвращает право на постройку
            return ""
        if name == "worker":
            w = ECON["worker"]
            if workers >= w["max"]:
                return "max"
            if gold < w["gold"]:
                return "no_gold"
            if food + w["food"] > cap:
                return "no_food"
            gold, food, workers = gold - w["gold"], food + w["food"], workers + 1
            return ""
        if name == "research":
            r = ECON["research"].get(a[1])
            if r is None:
                return "bad_code"
            if bought.get(a[1]):
                return "busy"  # то же исследование дважды за паузу не заказать
            first = ECON["research"]["lumber_1"]["levels"]
            if a[1] == "food":
                level = 0
            elif a[1] == "lumber_1":
                if lum_level >= first:
                    return "max"
                level = lum_level
            else:
                if lum_level < first or lum_level >= first + r["levels"]:
                    return "max"
                level = lum_level - first
            g, l = r["gold"][0] + r["gold"][1] * level, r["lumber"][0] + r["lumber"][1] * level
            if gold < g:
                return "no_gold"
            if lumber < l:
                return "no_lumber"
            gold, lumber = gold - g, lumber - l
            bought[a[1]] = 1
            if a[1] != "food":
                lum_level += 1
            return ""
        if name == "king":
            if a[1] not in KING_UPS:
                return "bad_code"
            if bought.get(a[1], 0) >= 2:
                return "busy"
            cost = ECON["king_upgrades"][a[1]]["lumber"]
            if lumber < cost:
                return "no_lumber"
            lumber -= cost
            bought[a[1]] = bought.get(a[1], 0) + 1
            return ""
        if name == "merc":
            if a[1] not in MERCS:
                return "bad_code"
            if bought.get(a[1], 0) >= 3:
                return "used_up"
            if lumber < UNITS[a[1]]["lumber"]:
                return "no_lumber"
            lumber -= UNITS[a[1]]["lumber"]
            bought[a[1]] = bought.get(a[1], 0) + 1
            return ""
        return "bad_code"

    for a in actions:
        try:
            out.append(one(a))
        except (ValueError, TypeError, KeyError, IndexError):
            out.append("bad_code")
    return out
