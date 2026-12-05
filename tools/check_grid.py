#!/usr/bin/env python3
"""Проверка сетки и постройки в игре: пророк ставит бойца в каждую из 126 клеток полосы.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_grid.py

Золото выдаётся отладочной командой, построенный боец сразу убирается (иначе не хватит еды), так что
это проверка обвязки, а не партия. Во время волны карта строить не даёт: скрипт ждёт её конца.
Заодно проверяются отказы: клетка вне сетки, занятая клетка, юнит, который не выпал.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from warcraftsim.protocol import RemoveUnit, SetResources  # noqa: E402

from ltd.lane import PROPHET_TIERS  # noqa: E402
from ltd.prophet import Prophet  # noqa: E402
from ltd.sim import LegionSetup, legion_game  # noqa: E402

MEGA = Path.home() / "wc3" / "maps-dl" / "mega343" / "mega.w3x"


def main() -> int:
    setup = LegionSetup(map=str(MEGA), step_seconds=0.25, launch_timeout=60, draw=False, fog=False, pjass=False,
                        patch_tag="mega343")
    t0 = time.time()
    with legion_game(setup, name="grid", timeout=40) as g:
        p = Prophet(g, g.start())
        p.wait_builder()
        for _ in range(8):
            p.step()
        p.step([SetResources(p.player, 50000, 5000)])
        rolled = p.rolled()
        print(f"t={p.obs.game_ms / 1000:.0f} с: выпали {rolled}")
        if len(rolled) != 6:
            print("ОШИБКА: ожидалось шесть юнитов")
            return 1
        unit = rolled[0]

        # отказы
        checks = {
            "клетка вне сетки": p.build(unit, 9, 0).reason == "bad_cell",
            "юнит не выпал": p.build(next(c for c in PROPHET_TIERS[0] if c != unit), 4, 6).reason == "rejected",
        }
        first = p.build(unit, 4, 6)
        checks["постройка в (4, 6)"] = first.ok
        checks["занятая клетка"] = p.build(unit, 4, 6).reason == "occupied"
        checks["клетка видна как занятая"] = p.fighters().get((4, 6)) == first.unit
        p.step([RemoveUnit(first.unit)])
        for name, ok in checks.items():
            print(f"{'ок ' if ok else 'ОШИБКА'} {name}")

        # все клетки змейкой, чтобы строитель меньше ходил
        result = {}
        todo = [(c, r) for r in range(p.lane.rows) for c in (range(p.lane.cols) if r % 2 == 0 else
                                                             reversed(range(p.lane.cols)))]
        waited = 0
        while todo:
            col, row = todo[0]
            res = p.build(unit, col, row)
            if res.reason == "rejected" and not p.can_build():  # идёт волна
                for _ in range(int(5 / p.dt)):
                    p.step()
                waited += 5
                if waited > 600:
                    print("ОШИБКА: постройка не разрешилась за 600 с игры")
                    break
                continue
            todo.pop(0)
            result[col, row] = res
            if res.unit:
                p.step([RemoveUnit(res.unit)])
        bad = {cell: r for cell, r in result.items() if not r.ok}
        for row in reversed(range(p.lane.rows)):
            print(f"ряд {row:2d} y={p.lane.center(0, row)[1]:5d} " + " ".join(
                "." if (c, row) not in result else "+" if result[c, row].ok else "X" for c in range(p.lane.cols)))
        print(f"клеток построено: {len(result) - len(bad)} из {len(p.lane.cells())}; ждали волну {waited} с игры; "
              f"t={p.obs.game_ms / 1000:.0f} с; всего {time.time() - t0:.0f} с")
        for cell, r in bad.items():
            print(f"  ОШИБКА {cell}: {r}")
        return 0 if not bad and len(result) == len(p.lane.cells()) and all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
