"""Сырая запись партии: по одной записи на паузу между волнами — состояние, действия, итог волны.

Сырая запись полная (все действия с отказами, время, id) и хранится как JSON, по партии в строке.
Перевод в токены модели — ltd/tokens.py: его можно менять, не пересобирая корпус.

    rec = Recorder(m)            # сразу после start_match
    ... действия m.build / m.research / ...   (сами попадают в m.log)
    rec.play_wave()              # закрывает паузу: состояние на её начало, действия, итог волны
    ...
    rec.save(path)               # дописать партию строкой в файл .jsonl

Партия: {"map", "mode": "pr" | "ph", "pauses": [...], "winner": 8 | 9 | None, "seconds"}.
Режим "pr" — набор юнитов меняется каждую волну и каждый юнит можно построить ограниченное число раз;
"ph" — один набор на партию. Набор лежит в состоянии каждой паузы: "roll": [[код, сколько можно построить] × 6].
Пауза:  {"state": {...}, "actions": [{"a": [имя, аргументы...], "ok", "reason", "gold", "lumber"}],
         "wave": {"level", "seconds", "kills", "leaks", "gold", "king": [до, после], "over"}}.
В "wave" бывает "sent": [[код наёмника, сколько], ...] — наёмники, вышедшие на игрока вместе с волной
(mega_setup(mercs=...)); в состоянии паузы их нет: до старта волны их не видно.
Действия: ["build", код, столбец, ряд], ["upgrade", столбец, ряд, код], ["sell", столбец, ряд],
["worker"], ["research", "food" | "lumber_1" | "lumber_2"], ["king", код], ["merc", код].
"""

from __future__ import annotations

import json
from pathlib import Path

from .match import ARENA_AFTER, DATA, ECON, Match, Result, WaveReport

ACTIONS = {"build": "build", "upgrade": "upgrade", "sell": "sell", "worker": "train_worker",
           "research": "research", "king": "upgrade_king", "merc": "buy_mercenary"}


def apply(m: Match, action) -> Result:
    """Выполнить действие в виде списка из записи: ["build", "h01P", 4, 5] и т. д."""
    name, *args = action
    if name not in ACTIONS:
        return Result(False, "bad_code")
    return getattr(m, ACTIONS[name])(*args)


def snapshot(m: Match) -> dict:
    """Состояние на начало паузы — всё, что видит модель перед ходом."""
    s = m.state
    research = ECON["research"]
    board = sorted([col, row, code, int(uid in m.infected)] for (col, row), (uid, code) in m.fighters().items())
    return {
        "wave": s.level + 1,  # волна, к которой готовимся
        "roll": [[c, m.left(c)] for c in m.rolled()],  # выпавшие юниты по уровням и сколько каждого можно построить
        "time": round(m.seconds, 1),
        "gold": m.gold,
        "lumber": m.lumber,
        "food": [m.me.food_used, m.me.food_cap],
        "income": s.income,
        "king": m.king_hp(),
        "workers": m.workers() + m.pending_workers,
        "lumber_level": sum(m.research_levels.get(research[k]["code"], 0) for k in ("lumber_1", "lumber_2")),
        "board": board,  # [столбец, ряд, код, есть ли насадка]
        "incoming": [],  # наёмники противника к этой волне: поле под игру с противником, пока пусто
        "extra": 0,  # лишние крипы сверх обычной волны (для данных «держать с запасом»), пока 0
    }


class Recorder:
    def __init__(self, m: Match):
        self.m = m
        mode = "ph" if all(m.left(c) >= 999 for c in m.rolled()) else "pr"
        self.game = {"map": DATA["map"], "mode": mode, "pauses": [], "winner": None, "seconds": 0.0}
        self._seen = len(m.log)
        self._state = snapshot(m)

    def play_wave(self, arena: bool = True) -> WaveReport:
        """Сыграть волну и закрыть паузу: действия, сделанные с прошлой волны, уходят в запись.

        `arena` — пройти и арену после волн 10 и 20 (нужно, только если партия продолжается): золото за неё
        прибавляется к итогу волны, состояние следующей паузы снимается после арены.
        """
        m = self.m
        rep = m.play_wave()
        actions = [{"a": [name, *args], "ok": res.ok, "reason": res.reason, "gold": res.gold, "lumber": res.lumber}
                   for name, args, res in m.log[self._seen:]]
        self._seen = len(m.log)
        self.game["pauses"].append({
            "state": self._state, "actions": actions,
            "wave": {"level": rep.level, "seconds": round(rep.seconds, 1), "kills": rep.kills, "leaks": rep.leaks,
                     "gold": rep.gold, "king": list(rep.king_hp), "over": rep.over}
                    | ({"sent": [list(x) for x in rep.sent]} if rep.sent else {}),
        })
        if arena and rep.level in ARENA_AFTER and not m.state.over and not m.stuck:
            gold = m.gold
            m.pass_arena()
            self.game["pauses"][-1]["wave"]["gold"] += m.gold - gold
        self._state = snapshot(m)
        self.game["winner"], self.game["seconds"] = m.state.winner, round(m.seconds, 1)
        return rep

    def save(self, path: str | Path) -> None:
        save(self.game, path)


def save(game: dict, path: str | Path) -> None:
    """Дописать партию строкой в файл .jsonl."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(game, ensure_ascii=False, separators=(",", ":")) + "\n")


def load(path: str | Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
