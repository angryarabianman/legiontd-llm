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


class Position:
    """Состояние паузы, к которому по одному применяются действия: `do(действие)` возвращает причину отказа
    ("" — допустимо) и, если действие допустимо, меняет золото, дерево, еду, поле и остаток юнитов.

    `lumber_slack` — допуск на дерево, которое прибудет за паузу (рабочие носят его постоянно): так проверяются
    ходы настоящих партий. Без допуска (tools/gen_legal.py) дерево считается строго по состоянию.
    """

    def __init__(self, state: dict, lumber_slack: bool = True):
        self.gold, self.lumber = state["gold"], state["lumber"]
        self.food, self.cap = state["food"]
        self.left = {code: n for code, n in state["roll"]}
        # клетка -> [код, насадка, построен в эту паузу]
        self.board = {(c, r): [code, bool(inf), False] for c, r, code, inf in state["board"]}
        self.workers, self.lum_level = state["workers"], state["lumber_level"]
        self.bought: dict[str, int] = {}
        if lumber_slack:
            self.lumber += 40 + 12 * self.workers * (1 + self.lum_level // 2)

    def do(self, a) -> str:
        try:
            return self._do(a)
        except (ValueError, TypeError, KeyError, IndexError):
            return "bad_code"

    def _do(self, a) -> str:
        board, left, bought = self.board, self.left, self.bought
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
            if self.gold < u["gold"]:
                return "no_gold"
            if self.food + u["food"] > self.cap:
                return "no_food"
            self.gold, self.food, left[code] = self.gold - u["gold"], self.food + u["food"], left[code] - 1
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
            if self.gold < UNITS[code]["gold"]:
                return "no_gold"
            if self.food + UNITS[code]["food"] - cur["food"] > self.cap:
                return "no_food"
            self.gold, self.food = self.gold - UNITS[code]["gold"], self.food + UNITS[code]["food"] - cur["food"]
            board[col, row][0] = code
            return ""
        if name == "sell":
            _, col, row = a
            if (col, row) not in board:
                return "empty" if (col, row) in _LANE else "bad_cell"
            code, infected, fresh = board.pop((col, row))
            u = UNITS[code]
            self.gold += u["value"] if fresh else u["value"] // 2
            self.food -= u["food"] + (1 if infected else 0)
            if fresh and u.get("base") in left:
                left[u["base"]] += 1  # продажа построенного в эту паузу возвращает право на постройку
            return ""
        if name == "worker":
            w = ECON["worker"]
            if self.workers >= w["max"]:
                return "max"
            if self.gold < w["gold"]:
                return "no_gold"
            if self.food + w["food"] > self.cap:
                return "no_food"
            self.gold, self.food, self.workers = self.gold - w["gold"], self.food + w["food"], self.workers + 1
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
                if self.lum_level >= first:
                    return "max"
                level = self.lum_level
            else:
                if self.lum_level < first or self.lum_level >= first + r["levels"]:
                    return "max"
                level = self.lum_level - first
            g, l = r["gold"][0] + r["gold"][1] * level, r["lumber"][0] + r["lumber"][1] * level
            if self.gold < g:
                return "no_gold"
            if self.lumber < l:
                return "no_lumber"
            self.gold, self.lumber = self.gold - g, self.lumber - l
            bought[a[1]] = 1
            if a[1] != "food":
                self.lum_level += 1
            return ""
        if name == "king":
            if a[1] not in KING_UPS:
                return "bad_code"
            if bought.get(a[1], 0) >= 2:
                return "busy"
            cost = ECON["king_upgrades"][a[1]]["lumber"]
            if self.lumber < cost:
                return "no_lumber"
            self.lumber -= cost
            bought[a[1]] = bought.get(a[1], 0) + 1
            return ""
        if name == "merc":
            if a[1] not in MERCS:
                return "bad_code"
            if bought.get(a[1], 0) >= 3:
                return "used_up"
            if self.lumber < UNITS[a[1]]["lumber"]:
                return "no_lumber"
            self.lumber -= UNITS[a[1]]["lumber"]
            bought[a[1]] = bought.get(a[1], 0) + 1
            return ""
        return "bad_code"

    def board_list(self) -> list[list]:
        """Поле в виде записи: [столбец, ряд, код, есть ли насадка], по порядку клеток."""
        return sorted([c, r, code, int(inf)] for (c, r), (code, inf, _) in self.board.items())


def check_move(state: dict, actions: list[list]) -> list[str]:
    """Причина отказа для каждого действия по порядку ("" — допустимо). Допустимые действия применяются к
    копии состояния, так что следующие проверяются уже с учётом предыдущих."""
    pos = Position(state)
    return [pos.do(a) for a in actions]
