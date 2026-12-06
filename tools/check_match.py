#!/usr/bin/env python3
"""Проверка симулятора в игре: все действия пророка, отказы, волна, конец партии, перезапуск, режим -pr.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_match.py

Около минуты. Часть проверок выдаёт золото и дерево отладочной командой, так что это проверка
обвязки, а не честная партия. Код возврата 0 — все проверки прошли.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from warcraftsim.protocol import SetResources  # noqa: E402

from ltd.lane import PROPHET_TIERS  # noqa: E402
from ltd.match import ECON, UNITS, start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402

FAILED = []
# Набор юнитов задан, чтобы проверка не зависела от случая (особые юниты проверяет check_units.py):
# Bone Warrior, Orc Warlock, Raider, Young Witch Doctor, Harlot, Lord of Death
ROLL = ("h01P", "h0BV", "h0BX", "h0C4", "h06Q", "h021")


def check(name: str, ok: bool, detail="") -> None:
    print(f"{'ок    ' if ok else 'ОШИБКА'} {name}" + (f"  [{detail}]" if detail != "" else ""), flush=True)
    if not ok:
        FAILED.append(name)


def mechanics() -> None:
    with legion_game(mega_setup(force_roll=ROLL), name="check", timeout=40) as g:
        m = start_match(g)
        s = m.state
        rolled = m.rolled()
        print(f"t={m.seconds:.0f} с: выпали {[(c, UNITS[c]['name'], UNITS[c]['gold']) for c in rolled]}")
        check("пророку выданы заданные юниты", rolled == ROLL)
        check("начало: волна 0, не идёт, таймер запущен", s.level == 0 and not s.in_wave and s.next_wave_in > 0,
              s.next_wave_in)
        check("стартовые ресурсы", (m.gold, m.me.food_cap) == (300, 15), (m.gold, m.lumber, m.me.food_cap))

        # --- постройка, улучшение, продажа
        t1 = rolled[0]
        u1 = UNITS[t1]
        r = m.build(t1, 4, 0)
        check("постройка: успех и цена", r.ok and r.gold == -u1["gold"], r)
        check("боец виден в клетке", m.fighters().get((4, 0)) == (r.unit, t1))
        check("отказ: занятая клетка", m.build(t1, 4, 0).reason == "occupied")
        check("отказ: клетка вне сетки", m.build(t1, 9, 0).reason == "bad_cell")
        other = next(c for c in PROPHET_TIERS[0] if c != t1)
        check("отказ: юнит не выпал", m.build(other, 5, 0).reason == "not_rolled")
        check("отказ: боец ещё строится", m.sell(4, 0).reason == "constructing"
              and m.upgrade(4, 0, u1["upgrades"][0]).reason == "constructing")
        m.run(6)  # стройка занимает 5 с
        up = u1["upgrades"][0]
        value0 = s.value
        r2 = m.upgrade(4, 0, up)
        check("улучшение: успех, цена нового юнита, тот же id", r2.ok and r2.gold == -UNITS[up]["gold"]
              and r2.unit == r.unit and m.fighters().get((4, 0)) == (r.unit, up), r2)
        m.run(1)
        check("стоимость по счёту карты выросла на цену улучшения", s.value - value0 == UNITS[up]["gold"],
              (value0, s.value))
        check("отказ: такого улучшения нет", m.upgrade(4, 0, t1).reason == "bad_upgrade")
        check("отказ: улучшать нечего", m.upgrade(5, 5, up).reason == "empty")
        r3 = m.sell(4, 0)
        check("продажа свежего бойца: 100%", r3.ok and r3.gold == UNITS[up]["value"] and (4, 0) not in m.fighters(),
              r3)
        check("золото вернулось к 300", m.gold == 300, m.gold)

        # --- золото и еда
        m.step([SetResources(m.player, u1["gold"] - 1, m.lumber)])
        check("отказ: не хватает золота", m.build(t1, 4, 0).reason == "no_gold")
        m.step([SetResources(m.player, 5000, 1000)])
        food0 = m.me.food_used
        built = 0
        eater = next(c for c in rolled if UNITS[c]["food"] > 0 and not UNITS[c]["attach"])  # мина еды не занимает
        for i in range(30):
            if not m.build(eater, i % 9, 13 - i // 9):
                break
            built += 1
        last = m.build(eater, 8, 9)
        check("отказ: не хватает еды", last.reason == "no_food" and m.food_left < UNITS[eater]["food"],
              (built, m.me.food_used, m.me.food_cap, last.reason))
        check("еда считается по данным карты", m.me.food_used - food0 == built * UNITS[eater]["food"])

        # --- экономика
        w0 = m.workers()
        cap0 = m.me.food_cap
        fr = m.research("food")
        check("исследование еды: цена", fr.ok and (fr.gold, fr.lumber) == (-24, -80), fr)
        m.run(ECON["research"]["food"]["seconds"][0] + 2)
        check("предел еды +8", m.me.food_cap == cap0 + 8, m.me.food_cap)
        inc0 = s.income
        kr = m.upgrade_king("u008")
        m.run(1)
        check("улучшение короля: 80 дерева, +3 дохода", kr.ok and kr.lumber == -80 and s.income == inc0 + 3,
              (kr, s.income))
        inc1 = s.income
        mr = m.buy_mercenary("h04O")
        m.run(2)
        check("наёмник: 20 дерева, +1 доход", mr.ok and mr.lumber == -20 and s.income == inc1 + 1, (mr, s.income))
        wr = m.train_worker()
        check("рабочий: цена", wr.ok and wr.gold == -ECON["worker"]["gold"], wr)
        check("отказ: ратуша занята", m.upgrade_king("u009").reason == "busy")
        lr = m.research("lumber_1")
        check("улучшение добычи встаёт в очередь: цена 60/60", lr.ok and lr.gold == -60 and -60 <= lr.lumber <= -54, lr)
        check("отказ: то же исследование уже заказано", m.research("lumber_1").reason == "busy")
        m.step([SetResources(m.player, m.gold, 10)])
        check("отказ: не хватает дерева", m.buy_mercenary("h04O").reason == "no_lumber")
        t_order = m.seconds

        # --- волна
        m.step([SetResources(m.player, 300, m.lumber)])
        fighters0 = dict(m.fighters())
        check("до волны можно строить", m.can_build(t1, 0, 0) in ("", "no_food"), m.can_build(t1, 0, 0))
        check("волна началась", m.wait_wave() and s.level == 1 and s.in_wave, (s.level, s.in_wave))
        check("отказ: идёт волна", m.build(t1, 0, 0).reason == "wave" and m.sell(0, 13).reason == "wave")
        lumber0, t0 = m.lumber, m.seconds
        rep = m.play_wave()
        print(f"   волна 1: {rep}")
        check("рабочий обучен, очередь ратуши пуста", m.workers() == w0 + 1 and m.pending_workers == 0
              and not m.busy("h023"), (m.workers(), m.pending_workers, f"{m.seconds - t_order:.0f} с после заказа"))
        print(f"   добыча за волну: +{m.lumber - lumber0} дерева за {m.seconds - t0:.0f} с")
        w = next(x for x in __import__('ltd.match', fromlist=['DATA']).DATA["waves"] if x["level"] == 1)
        check("отчёт о волне", rep.level == 1 and not s.in_wave and rep.kills + rep.leaks == w["count"],
              (rep.kills, rep.leaks, w["count"]))
        check("бойцы после волны на своих местах", m.fighters() == fighters0, (len(m.fighters()), len(fighters0)))
        check("отсчёт до волны 2 идёт", s.next_wave_in > 0, s.next_wave_in)
        gold0 = m.gold
        sr = m.sell(0, 13)
        check("продажа старого бойца: 50%", sr.ok and sr.gold == UNITS[eater]["value"] // 2, sr)

        # --- конец партии: продаём всё и ждём гибели короля
        for col, row in list(m.fighters()):
            m.sell(col, row)
        check("поле пустое", not m.fighters(), len(m.fighters()))
        t0 = time.time()
        while not s.over and m.seconds < 3600:
            rep = m.play_wave()
            print(f"   волна {rep.level}: {rep.seconds:.0f} с, пропущено {rep.leaks}, король {rep.king_hp}, золото "
                  f"{rep.gold:+d}", flush=True)
        check("конец партии замечен", s.over, (s.level, m.seconds))
        check("победитель — команда противника", s.winner == 9, s.winner)
        obs = m.step()
        check("после конца партии шаг не зависает", obs is m.obs)
        print(f"   партия до конца: {m.seconds:.0f} с игры, {time.time() - t0:.0f} с")


def restart() -> None:
    t0 = time.time()
    with legion_game(mega_setup(), name="check", timeout=40) as g:
        m = start_match(g)
        rolled = m.rolled()
        check("новая партия после конца прежней: случайные юниты по одному с уровня", m.state.level == 0
              and m.gold == 300 and len(rolled) == 6 and all(c in PROPHET_TIERS[i] for i, c in enumerate(rolled)),
              f"{time.time() - t0:.0f} с до первого хода")
        # --- режим -pr (по умолчанию): набор меняется каждую волну, каждого юнита — по одному
        check("-pr: каждого юнита можно построить один раз", all(m.left(c) == 1 for c in rolled),
              [m.left(c) for c in rolled])
        c = next(c for c in rolled if not UNITS[c]["attach"] and UNITS[c]["gold"] <= 150)
        r = m.build(c, 4, 6)
        check("-pr: постройка, остаток 0", r.ok and m.left(c) == 0, (r, m.left(c)))
        check("-pr: отказ — юнит на этот раунд кончился", m.build(c, 5, 6).reason == "used_up")
        m.run(UNITS[c]["build_seconds"] + 1)
        sr = m.sell(4, 6)
        m.run(1)
        check("-pr: продажа возвращает право на постройку", sr.ok and m.left(c) == 1, (sr, m.left(c)))
        check("-pr: построен снова", bool(m.build(c, 4, 6)))
        m.play_wave()
        new = m.rolled()
        check("-pr: после волны новый набор, снова по одному", new != rolled and len(new) == 6
              and all(x in PROPHET_TIERS[i] for i, x in enumerate(new)) and all(m.left(x) == 1 for x in new), new)
        check("-pr: боец прошлого набора остался на поле", m.fighters().get((4, 6), (0, ""))[1] == c)


def main() -> int:
    t0 = time.time()
    mechanics()
    restart()
    print(f"всего {time.time() - t0:.0f} с; " + (f"ОШИБОК: {len(FAILED)} — {FAILED}" if FAILED else "все проверки прошли"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
