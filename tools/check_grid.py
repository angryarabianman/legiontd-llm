#!/usr/bin/env python3
"""Проверка сетки в игре: пророк ставит бойца в каждую из 126 клеток полосы.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_grid.py [имя копии игры]

Золото выдаётся отладочной командой, построенный боец сразу убирается отладочной командой (иначе не
хватит еды), так что это проверка обвязки, а не партия. Во время волны карта строить не даёт: скрипт ждёт её конца. Имя копии нужно,
чтобы запускать несколько проверок одновременно.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from warcraftsim.protocol import RemoveUnit, SetResources  # noqa: E402

from ltd.match import start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "grid"
    t0 = time.time()
    # юнит задан (Bone Warrior), чтобы проверка сетки не зависела от того, что выпало
    with legion_game(mega_setup(force_roll=("h01P",)), name=name, timeout=60) as g:
        m = start_match(g)
        m.step([SetResources(m.player, 50000, 5000)])
        unit = m.rolled()[0]
        # все клетки змейкой, чтобы строитель меньше ходил
        todo = [(c, r) for r in range(m.lane.rows) for c in (range(m.lane.cols) if r % 2 == 0 else
                                                             reversed(range(m.lane.cols)))]
        result = {}
        while todo and not m.state.over:
            col, row = todo[0]
            res = m.build(unit, col, row)
            if res.reason == "wave":
                m.play_wave()
                continue
            todo.pop(0)
            result[col, row] = res
            if res.unit:
                m.step([RemoveUnit(res.unit)])
        bad = {cell: r for cell, r in result.items() if not r.ok}
        for row in reversed(range(m.lane.rows)):
            print(f"ряд {row:2d} y={m.lane.center(0, row)[1]:5d} " + " ".join(
                "." if (c, row) not in result else "+" if result[c, row].ok else "X" for c in range(m.lane.cols)))
        print(f"{name}: клеток построено {len(result) - len(bad)} из {len(m.lane.cells())}; t={m.seconds:.0f} с игры; "
              f"всего {time.time() - t0:.0f} с")
        for cell, r in bad.items():
            print(f"  ОШИБКА {cell}: {r}")
        return 0 if not bad and len(result) == len(m.lane.cells()) else 1


if __name__ == "__main__":
    sys.exit(main())
