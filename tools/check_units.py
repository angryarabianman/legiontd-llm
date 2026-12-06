#!/usr/bin/env python3
"""Проверка всех бойцов пророка в игре: постройка, каждое улучшение, продажа.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_units.py [сколько партий сразу] [номера партий]

15 партий: в партии k пророку принудительно выдаётся k-й юнит каждого из шести уровней. Для каждого
базового юнита и каждой ветки улучшений: построить, дождаться конца стройки, улучшить по цепочке,
продать. Сверяются цена, еда, код юнита после улучшения, место постройки и возврат при продаже
с ltd/data/mega.json. Золото и предел еды выдаются отладочно. Около трёх минут при пяти партиях сразу.
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from warcraftsim.protocol import SetResources  # noqa: E402

from ltd.lane import PROPHET_TIERS  # noqa: E402
from ltd.match import UNITS, start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402


def covering(base: str) -> list[list[str]]:
    """Цепочки улучшений от базового юнита, которые вместе проходят каждое улучшение (пару «из — в»)
    хотя бы раз. У части юнитов улучшения замкнуты в кольцо (переключение формы): цепочка идёт по
    кольцу, пока есть непройденные пары, поэтому юниты в ней могут повторяться."""
    ups = lambda c: UNITS[c]["upgrades"]  # noqa: E731
    todo, stack, seen = set(), [base], {base}
    while stack:
        c = stack.pop()
        for up in ups(c):
            todo.add((c, up))
            if up not in seen:
                seen.add(up)
                stack.append(up)
    if not todo:
        return [[base]]

    def route(src: str) -> list[str] | None:
        """Кратчайший путь от src до юнита, у которого есть непройденное улучшение."""
        queue, prev = [src], {src: None}
        for c in queue:
            if any((c, up) in todo for up in ups(c)):
                out = []
                while c is not None:
                    out.append(c)
                    c = prev[c]
                return out[::-1]
            for up in ups(c):
                if up not in prev:
                    prev[up] = c
                    queue.append(up)
        return None

    out = []
    while todo:
        path = [base]
        while (r := route(path[-1])) is not None:
            path += r[1:]
            nxt = next(up for up in ups(path[-1]) if (path[-1], up) in todo)
            todo.discard((path[-1], nxt))
            path.append(nxt)
        out.append(path)
    return out


def attachment(m, code: str, host: str, col: int, row: int, act) -> list[str]:
    """Насадка (Parasite): на пустую клетку нельзя, на бойца — можно один раз."""
    errors = []
    name = f"{code} {UNITS[code]['name']}"
    if m.build(code, col, row).reason != "empty":
        errors.append(f"{name}: на пустой клетке ожидался отказ empty")
    h = act("build", lambda: m.build(host, col, row))
    if not h:
        return errors + [f"{name}: не построен боец под насадку: {h}"]
    if m.build(code, col, row).reason != "constructing":
        errors.append(f"{name}: на строящемся бойце ожидался отказ constructing")
    m.run(UNITS[host]["build_seconds"] + 1)
    food0 = m.me.food_used
    r = act("build", lambda: m.build(code, col, row))
    m.run(0.5)
    if not r or r.unit != h.unit or r.gold != -UNITS[code]["gold"] or m.me.food_used - food0 != UNITS[code]["food"]:
        errors.append(f"{name}: насадка на бойца: {r}, еда {m.me.food_used - food0}")
    if m.fighters().get((col, row)) != (h.unit, host):
        errors.append(f"{name}: после насадки в клетке {m.fighters().get((col, row))}")
    if m.build(code, col, row).reason != "infected":
        errors.append(f"{name}: вторая насадка: ожидался отказ infected")
    s = act("sell", lambda: m.sell(col, row))
    if not s:
        errors.append(f"{name}: продажа бойца с насадкой: {s}")
    else:
        print(f"   {name}: боец с насадкой продан за {s.gold} (боец {UNITS[host]['gold']}, насадка {UNITS[code]['gold']})")
    return errors


def game(k: int) -> list[str]:
    roll = tuple(tier[k] for tier in PROPHET_TIERS)
    errors: list[str] = []
    done = 0
    with legion_game(mega_setup(force_roll=roll), name=f"units{k}", timeout=90) as g:
        m = start_match(g)
        if m.rolled() != roll:
            return [f"партия {k}: выданы {m.rolled()} вместо {roll}"]

        def act(what, fn):
            """Выполнить действие; если мешает волна — переждать её и повторить."""
            for _ in range(4):
                res = fn()
                if res.reason != "wave":
                    return res
                m.play_wave()
            return res

        cell = 0
        for base in roll:
            for path in covering(base):
                if m.state.over:
                    return errors + [f"партия {k}: кончилась на волне {m.state.level}, не проверены {path}"]
                col, row = cell % 9, 13 - (cell // 9) % 12
                cell += 1
                m.step([SetResources(m.player, 20000, 1000)])
                while m.food_left < 12 and m.research("food"):
                    m.run(9)
                level0, food0 = m.state.level, m.me.food_used
                if UNITS[base]["attach"]:
                    errors.extend(attachment(m, base, next(c for c in roll if not UNITS[c]["attach"]), col, row, act))
                    done += 1
                    continue
                r = act("build", lambda: m.build(base, col, row))
                if not r or r.gold != -UNITS[base]["gold"]:
                    errors.append(f"{base} {UNITS[base]['name']}: постройка в {(col, row)}: {r}")
                    continue
                m.run(UNITS[base].get("build_seconds", 5) + 1)
                ok = True
                for prev, up in zip(path, path[1:]):
                    r = act("upgrade", lambda: m.upgrade(col, row, up))
                    now = m.fighters().get((col, row), (0, None))[1]
                    if not r or r.gold != -UNITS[up]["gold"] or now != up:
                        errors.append(f"{prev} -> {up} {UNITS[up]['name']}: улучшение: {r}, в клетке {now}")
                        ok = False
                        break
                last = path[-1] if ok else m.fighters().get((col, row), (0, base))[1]
                m.run(0.5)
                food = m.me.food_used - food0
                if ok and food != UNITS[last]["food"]:
                    errors.append(f"{last} {UNITS[last]['name']}: еда {food}, в данных {UNITS[last]['food']}")
                same_pause = m.state.level == level0 and not m.state.in_wave
                r = act("sell", lambda: m.sell(col, row))
                want = UNITS[last]["value"] if same_pause and m.state.level == level0 else None
                if not r or (want is not None and ok and r.gold != want):
                    errors.append(f"{last} {UNITS[last]['name']}: продажа: {r}, ожидалось {want}")
                done += ok
    print(f"партия {k}: {roll[0]}…: цепочек проверено {done}, ошибок {len(errors)}", flush=True)
    return errors


def main() -> int:
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    games = [int(x) for x in sys.argv[2:]] or range(15)  # номера партий, по умолчанию все
    t0 = time.time()
    with ThreadPoolExecutor(workers) as pool:
        errors = [e for errs in pool.map(game, games) for e in errs]
    for e in errors:
        print("ОШИБКА", e)
    print(f"всего {time.time() - t0:.0f} с; " + (f"ошибок: {len(errors)}" if errors else "все бойцы проверены"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
