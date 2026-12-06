#!/usr/bin/env python3
"""Честная партия за пророка от начала до конца простым ботом — проверка симулятора целиком.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/play_game.py [имя партии] [ph]

По умолчанию режим -pr (новые юниты каждую волну), с аргументом ph — один набор на партию.
Без отладочных ресурсов: только действия Match. Бот — не стратегия, а нагрузка на обвязку: в каждую
паузу растит добычу и предел еды, остальное золото тратит на самого дорогого доступного бойца
и улучшения. Печатает итог каждой волны; код возврата 0, если партия дошла до конца игры без
неожиданных отказов.
"""

import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ltd.match import ECON, UNITS, start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402

# клетки в порядке застройки: от середины дорожки крипов (столбцы 3–5) в стороны, с 4-го ряда назад
CELLS = [(c, r) for r in range(4, 14) for c in (4, 3, 5, 2, 6, 1, 7, 0, 8)]
EXPECTED = {"no_gold", "no_lumber", "no_food", "wave", "busy", "max"}  # отказы, которые бот сам вызывает


def pause(m, reasons: Counter) -> None:
    """Ходы одной паузы между волнами."""
    rolled = [c for c in m.rolled() if not UNITS[c]["attach"]]

    def note(res):
        if not res:
            reasons[res.reason] += 1
        return res

    if m.workers() + m.pending_workers < ECON["worker"]["max"] and m.food_left >= 1:
        note(m.train_worker())
    if m.food_left < 4:
        note(m.research("food"))
    if m.workers() >= 4 and not m.busy("h023"):
        note(m.research("lumber_1"))
    if m.lumber >= 200 and not m.busy("h023"):
        note(m.upgrade_king("u008"))
    while m.can_act():
        # сначала улучшения стоящих бойцов, потом новые: самое дорогое, на что хватает золота и еды
        moves = []
        for (col, row), (_, code) in m.fighters().items():
            for up in UNITS[code]["upgrades"]:
                if UNITS[up]["value"] > UNITS[code]["value"] and not m.can_upgrade(col, row, up):
                    moves.append((UNITS[up]["gold"], "upgrade", up, col, row))
        cell = next(((c, r) for c, r in CELLS if m.free(c, r)), None)
        if cell:
            for code in rolled:
                if not m.can_build(code, *cell):
                    moves.append((UNITS[code]["gold"], "build", code, *cell))
        if not moves:
            break
        _, what, code, col, row = max(moves)
        res = m.build(code, col, row) if what == "build" else m.upgrade(col, row, code)
        if not note(res):
            break
        if what == "build":
            m.run(UNITS[code]["build_seconds"] + 0.5)  # улучшать и продавать можно только достроенного


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "play"
    t0 = time.time()
    reasons: Counter = Counter()
    with legion_game(mega_setup(reroll="ph" not in sys.argv[2:]), name=name, timeout=120) as g:
        m = start_match(g)
        s = m.state
        print("выпали:", ", ".join(f"{UNITS[c]['name']} ({UNITS[c]['gold']})" for c in m.rolled()), flush=True)
        while not s.over and m.seconds < 7200:
            pause(m, reasons)
            army = sum(UNITS[c]["value"] for _, c in m.fighters().values())
            rep = m.play_wave()
            print(f"волна {rep.level:2d}: {rep.seconds:4.0f} с, убито {rep.kills:3d}, пропущено {rep.leaks:3d}, "
                  f"золото {rep.gold:+5d}, доход {s.income:3d}, армия {army:5d}, еда {m.me.food_used}/{m.me.food_cap}, "
                  f"рабочих {m.workers()}, король {rep.king_hp[1]}", flush=True)
        print(f"конец: волна {s.level}, победитель — игрок {s.winner} ({'мы' if s.winner == 8 else 'противник'}), "
              f"t={m.seconds:.0f} с игры, {time.time() - t0:.0f} с; отказы: {dict(reasons)}")
    odd = set(reasons) - EXPECTED
    if odd or not s.over:
        print("ОШИБКА: неожиданные отказы" if odd else "ОШИБКА: партия не кончилась", odd or "")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
