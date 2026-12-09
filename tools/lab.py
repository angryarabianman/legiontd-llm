#!/usr/bin/env python3
"""Бои на случайных полях для волн 1–29: случайное поле на заданную сумму → ход → волна → итог.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/lab.py \
        --out ~/Projects/legiontd-llm/runs/lab.jsonl --battles 200 --parallel 4 [--waves 21-29] [--mercs 1]
        [--seed S] [--chunk 4] [--minutes M] [-v]

Зачем. Обычная партия доходит до волны N только через все предыдущие, а табличный бот проигрывает на 17–20,
так что волн 21–30 в корпусе нет. Здесь одна запущенная игра проводит подряд много независимых боёв: волна и
поле каждого боя задаются заново (карта Mega с командами «лаборатории», ltd.mega.mega_setup(lab=True)).

Один бой:
1. прошлое поле продаётся, отсчёт до волны остановлен;
2. выбирается волна и сумма поля: обычная стоимость армии к этой волне (150 + 60·w + 11·w², по корпусу волн
   1–20) × случайный множитель 0,4…2,0;
3. большая часть суммы — «прежнее поле»: случайные бойцы (несколько видов, любые из 196, с улучшениями),
   ближний бой впереди, стрелки сзади либо вразброс; строится пророком как обычно (правила карты не обходятся,
   только золота выдаётся сколько нужно и разрешены все юниты);
4. остаток суммы выдаётся золотом, выбирается набор ROLL (по юниту с уровня, предел по правилу -pr), и делается
   случайный допустимый ход из этого набора — как в настоящей паузе;
5. волна стартует (с --mercs — вместе со случайными наёмниками), итог записывается. Король всё время лечится,
   а как только все крипы волны убиты или пропущены, оставшиеся убираются: без улучшений король гибнет от
   пропусков уже на средних волнах, а одна партия должна выдержать сотни боёв. Поэтому здоровье короля в итоге
   (KING) в этих данных не показательно; убито и пропущено — настоящие. На волнах с боссами (10, 20, 30) карта
   пропущенных боссов не считает (LEAKS всегда 0, как и в обычных партиях); если счёт не меняется 150 с игры,
   оставшиеся боссы убираются, в итоге — сколько боссов поле убило к этому времени.

Волны 30 здесь нет: после неё карта переходит к финалу (уровень 31), и обычные волны в этой партии больше не
идут (проверено: каждый бой после волны 30 зависает), а сама она в лаборатории всегда кончается со счётом 0:0.

Запись — как у обычной партии (ltd.record), вид "lab": паузы между собой не связаны. В одной записи `--chunk`
боёв (чтобы последовательность помещалась в окно модели). Экономика в состоянии (доход, рабочие, дерево) — какая
есть в лабораторной партии, а не какая была бы к этой волне; итог GAIN поэтому — только награда за крипов.
Бой, в котором запись не сходится с полем (постройка «не туда», отказ игры), в файл не идёт.
"""

import argparse
import math
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from warcraftsim.protocol import ImmediateOrder, UnitFlags, fourcc  # noqa: E402

from gen_legal import new_roll, proposals  # noqa: E402

from ltd import bots, offline, record, tokens  # noqa: E402
from ltd.lane import PROPHET_TIERS  # noqa: E402
from ltd.match import DATA, SELL_ORDER, UNITS, start_match  # noqa: E402
from ltd.mega import (LAB_ALLOW, LAB_CLEAR, LAB_FOOD, LAB_HEAL, LAB_LEVEL, LAB_PAUSE, LAB_START,  # noqa: E402
                      mega_setup)
from ltd.sim import legion_game  # noqa: E402

lock = threading.Lock()
BASES = [c for tier in PROPHET_TIERS for c in tier if not UNITS[c]["attach"]]
COLS = (4, 3, 5, 2, 6, 1, 7, 0, 8)
FOOD_CEILING = 200
RICH = 500000
WAVE_TIMEOUT = 420  # секунд игры на волну; обычная волна 17–20 идёт 80–140 с
LAST_WAVE = 29  # после волны 30 карта переходит к финалу: дальше обычные волны не идут
BOSS_COUNT = 5  # волны с боссами (10, 20, 30): крипов не больше стольких
BOSS_WAIT = 150  # секунд игры без изменения счёта, после которых остаток волны с боссами убирается


def say(*a) -> None:
    with lock:
        print(*a, flush=True)


def army_value(wave: int) -> int:
    """Обычная стоимость армии к волне (медиана табличного бота на волнах 1–20, дальше — та же кривая)."""
    return 150 + 60 * wave + 11 * wave * wave


def paths() -> dict[str, list[str]]:
    """Конечная форма бойца -> цепочка кодов от базового: что построить и чем улучшать по порядку."""
    out: dict[str, list[str]] = {}
    for base in BASES:
        todo = [[base]]
        while todo:
            path = todo.pop()
            if path[-1] in out:
                continue  # кольца «смена формы»: берём первый найденный путь
            out[path[-1]] = path
            todo += [path + [up] for up in UNITS[path[-1]]["upgrades"]]
    # формы из колец «смена формы» (улучшение ведёт обратно в уже пройденную форму) берём только начальные:
    # переключение формы — не обычное улучшение, и разом по приказу оно проходит не всегда
    ring = {c for c, path in out.items() if any(up in path for up in UNITS[c]["upgrades"])}
    return {c: path for c, path in out.items() if not any(x in ring for x in path[:-1])}


PATHS = paths()


def random_field(rng: random.Random, value: int, wave: int) -> list[tuple[int, int, str]]:
    """Случайное поле примерно на `value` золота: [(столбец, ряд, код)]. Число бойцов — около обычного к этой
    волне (в партиях ботов примерно 2 на волну) с разбросом в обе стороны: от этого зависит, насколько дорогие
    юниты берутся."""
    count = max(1, (2 * wave + 2) * math.exp(rng.uniform(math.log(0.4), math.log(2.2))))
    mean = value / count
    forms = [c for c in PATHS if mean / 3 <= UNITS[c]["value"] <= mean * 3 and UNITS[c]["value"] <= value]
    if len(forms) < 2:
        forms = sorted((c for c in PATHS if UNITS[c]["value"] <= max(value, 10)),
                       key=lambda c: abs(UNITS[c]["value"] - mean))[:12]
    if not forms:
        return []
    kinds = rng.sample(forms, min(len(forms), rng.randint(2, 8)))
    picked, total, food = [], 0, 1
    for _ in range(400):
        code = rng.choice(kinds)
        u = UNITS[code]
        if total + u["value"] > value * 1.03 or food + u["food"] > FOOD_CEILING - 12 or len(picked) >= 110:
            if total >= value * 0.9 or len(picked) >= 110:
                break
            continue
        picked.append(code)
        total += u["value"]
        food += u["food"]
    cells: list[tuple[int, int]] = []
    if rng.random() < 0.25:  # вразброс
        cells = rng.sample([(c, r) for r in range(14) for c in range(9)], len(picked))
        return [(c, r, code) for (c, r), code in zip(cells, picked)]
    front = rng.randint(3, 8)
    melee_rows = [r for r in (front, front + 1, front - 1, front + 2, front - 2, front + 3, front - 3) if 0 <= r < 14]
    back_rows = [r for r in range(front + 1, 14)] + [r for r in range(front, -1, -1)]
    taken: set[tuple[int, int]] = set()
    out = []
    for code in sorted(picked, key=lambda c: UNITS[c]["range"]):
        rows = melee_rows + back_rows if UNITS[code]["range"] <= bots.MELEE_RANGE else back_rows + melee_rows
        cell = next(((c, r) for r in rows for c in COLS if (c, r) not in taken), None)
        if cell is None:
            break
        taken.add(cell)
        out.append((*cell, code))
    return out


def sell_all(m) -> bool:
    """Продать всё поле (старому бойцу нужны два приказа с промежутком). True — поле пустое."""
    for _ in range(10):
        ids = [uid for uid, _ in m.fighters().values()]
        if not ids:
            return True
        m.step([ImmediateOrder(uid, SELL_ORDER) for uid in ids])
        m.run(1.0)
    return not m.fighters()


def wait_built(m, seconds: float = 9.0) -> None:
    for _ in range(int(seconds / m.dt)):
        if not any(m.unit(uid).flags & UnitFlags.CONSTRUCTING for uid, _ in m.fighters().values()):
            return
        m.step()


def build_field(m, field: list[tuple[int, int, str]]) -> str:
    """Построить поле: базовые бойцы по одному (пророк ходит сам), улучшения — разом по ступеням.
    Возвращает "" или причину неудачи."""
    for col, row, code in field:
        res = m.build(PATHS[code][0], col, row)
        if not res:
            st = m.state
            return (f"постройка {PATHS[code][0]} в ({col}, {row}): {res.reason}; волна {st.level}, идёт {st.in_wave}, "
                    f"до следующей {st.next_wave_in} с, разрешение строить {bool(m.own('u004'))}")
    wait_built(m)
    for step in range(1, 4):
        fighters = m.fighters()
        want = {(c, r): PATHS[code][step] for c, r, code in field if len(PATHS[code]) > step}
        if not want:
            break
        for _ in range(2):  # второй заход — тем, у кого приказ не прошёл с первого раза
            todo = {cell: code for cell, code in want.items() if fighters.get(cell, (0, ""))[1] != code}
            if not todo:
                break
            m.step([ImmediateOrder(fighters[cell][0], fourcc(code)) for cell, code in todo.items() if cell in fighters])
            for _ in range(int(8 / m.dt)):
                m.step()
                fighters = m.fighters()
                if all(fighters.get(cell, (0, ""))[1] == code for cell, code in todo.items()):
                    break
    now = m.fighters()
    wrong = [(c, r, code, now.get((c, r), (0, "нет"))[1]) for c, r, code in field if now.get((c, r), (0, ""))[1] != code]
    if wrong or len(now) != len(field):
        return f"на поле не то: {wrong[:3]} (бойцов {len(now)} вместо {len(field)})"
    return ""


def random_move(rng: random.Random, state: dict) -> list[list]:
    """Случайный допустимый ход с бойцами из набора паузы (как в tools/gen_legal.py, без экономики)."""
    pos = offline.Position(state, lumber_slack=False)
    weights = {"build": rng.uniform(2, 8), "upgrade": rng.uniform(0.5, 6), "sell": rng.uniform(0, 0.3)}
    stop = rng.choice((0.0, 0.0, rng.uniform(0.05, 0.3)))
    limit = rng.randint(2, 14)  # в паузу помещается 6–12 ходов с бойцами
    actions: list[list] = []
    fails = 0
    while len(actions) < limit and fails < 8:
        if actions and rng.random() < stop:
            break
        kind = rng.choices(list(weights), list(weights.values()))[0]
        done = False
        for a in proposals(rng, pos, kind, None):
            if not pos.do(a):
                actions.append(a)
                done = True
        fails = 0 if done else fails + 1
    return actions


def battle(m, rng: random.Random, wave: int, verbose: str = "") -> dict | str:
    """Один бой. Возвращает паузу записи или причину, по которой бой не записан."""
    t0 = time.time()
    if not sell_all(m):
        return "поле не продалось"
    total = round(army_value(wave) * math.exp(rng.uniform(math.log(0.4), math.log(2.0))))
    move_gold = round(total * rng.uniform(0.03, 0.35))
    field = random_field(rng, total - move_gold, wave)
    m.lab(LAB_LEVEL, wave)
    m.lab(LAB_FOOD, FOOD_CEILING)
    m.set_resources(RICH, m.lumber)
    why = build_field(m, field)
    if why:
        return "поле не построилось: " + why
    used = m.me.food_used
    cap = min(FOOD_CEILING, 15 + 8 * (max(0, used - 15 + 7) // 8 + rng.choice((0, 0, 1, 1, 2, 3))))
    m.lab(LAB_FOOD, cap)
    m.set_resources(move_gold, m.lumber)
    m.step()
    state = record.snapshot(m)
    state["roll"] = new_roll(rng, wave)
    if state["wave"] != wave or state["gold"] != move_gold:
        return f"состояние не то: волна {state['wave']} вместо {wave}, золото {state['gold']} вместо {move_gold}"
    seen = len(m.log)
    for a in random_move(rng, state):
        bots.do(m, a)
    wait_built(m)
    actions = [{"a": [name, *args], "ok": res.ok, "reason": res.reason, "gold": res.gold, "lumber": res.lumber}
               for name, args, res in m.log[seen:]]
    done = [a["a"] for a in actions if a["ok"]]
    board = sorted([c, r, code, int(uid in m.infected)] for (c, r), (uid, code) in m.fighters().items())
    if tokens.replay_board(state["board"], done) != board or any(offline.check_move(state, done)):
        return "поле после хода не сходится с записью"
    t1 = time.time()
    m.lab(LAB_HEAL)
    state["king"] = m.king_hp()
    m.lab(LAB_START)
    s, kills0, leaks0 = m.state, m.state.kills, m.state.leaks
    count = bots.WAVES[wave]["count"]
    boss = count <= BOSS_COUNT
    mark = {"cleared": 0.0, "progress": m.seconds, "seen": 0}

    def resolved() -> None:
        """Убрать оставшихся крипов (не чаще раза в 3 с игры), когда ждать больше нечего:
        - все крипы волны и наёмники уже убиты или пропущены — остались те, кого добивает король;
        - волна с боссами (10, 20, 30), и счёт не меняется BOSS_WAIT секунд: пропущенных боссов карта не
          считает, а король без улучшений добивает их слишком долго. Убитые к этому времени — в итоге."""
        now = s.kills - kills0 + s.leaks - leaks0
        if now != mark["seen"]:
            mark["seen"], mark["progress"] = now, m.seconds
        done = now >= count + sum(n for _, n in s.sent.get(wave, ())) and m.seconds - start > 8
        if (done or (boss and m.seconds - mark["progress"] > BOSS_WAIT)) and m.seconds - mark["cleared"] >= 3:
            mark["cleared"] = m.seconds
            m.lab(LAB_CLEAR)

    start = m.seconds
    rep = m.play_wave(timeout=WAVE_TIMEOUT, on_step=resolved)
    if m.stuck:  # сессия на этом кончается: после зависшей волны следующие бои идут неверно
        return (f"волна не кончилась за {WAVE_TIMEOUT} с игры: волна {wave}, убито {s.kills - kills0}, пропущено "
                f"{s.leaks - leaks0} из {count}, поле {len(board)} бойцов на {total}")
    if not rep.over:
        m.lab(LAB_PAUSE)
    pause = {"state": state, "actions": actions,
             "wave": {"level": rep.level, "seconds": round(rep.seconds, 1), "kills": rep.kills, "leaks": rep.leaks,
                      "gold": rep.gold, "king": list(rep.king_hp), "over": rep.over}
                     | ({"sent": [list(x) for x in rep.sent]} if rep.sent else {}),
             "lab": {"value": total, "build_s": round(t1 - t0, 1), "wave_s": round(time.time() - t1, 1)}}
    if rep.level != wave:
        return f"сыграна волна {rep.level} вместо {wave}"
    if verbose:
        say(f"[{verbose}] волна {wave:2d}: поле {len(state['board']):3d} бойцов на {total - move_gold:5d} + ход "
            f"{len(done):2d} действий на {move_gold:4d}; убито {rep.kills:3d}, пропущено {rep.leaks:3d}, король "
            f"{rep.king_hp[1]:5d}{' (партия кончилась)' if rep.over else ''}; стройка {t1 - t0:.1f} с, волна "
            f"{time.time() - t1:.1f} с" + (f"; наёмники {rep.sent}" if rep.sent else ""))
    return pause


def session(args, k: int, slot: str, stats: dict) -> None:
    """Одна запущенная игра: бои подряд, пока король жив и не набрано нужное число."""
    seed = args.seed + k if args.seed else 0
    rng = random.Random(seed or None)
    lo, hi = args.wave_range
    setup = mega_setup(reroll=False, arena=False, mercs=args.mercs, lab=True, seed=seed)
    pauses: list[dict] = []

    def flush(force: bool = False) -> None:
        while len(pauses) >= args.chunk or (force and pauses):
            part, pauses[:] = pauses[:args.chunk], pauses[args.chunk:]
            game = {"kind": "lab", "map": DATA["map"], "mode": "pr", "pauses": part, "winner": None, "seed": seed}
            if args.mercs:
                game["mercs"] = args.mercs
            if tokens.decode(tokens.ids(tokens.encode(game))) != tokens.reduced(game):
                say("запись боя не читается обратно из токенов, пропущена")
                continue
            with lock:
                stats["tokens"] += len(tokens.encode(game))
                if args.out:
                    record.save(game, args.out)

    try:
        with legion_game(setup, name=slot, timeout=120) as g:
            m = start_match(g)
            m.any_unit = True
            m.lab(LAB_ALLOW)
            m.lab(LAB_PAUSE)
            fails = 0
            while not m.state.over and not m.stuck and fails < 5:
                with lock:
                    if stats["battles"] + stats["running"] >= args.battles or time.time() > stats["deadline"]:
                        break
                    stats["running"] += 1
                pause = None
                try:
                    pause = battle(m, rng, rng.randint(lo, hi), slot if args.verbose else "")
                    if isinstance(pause, str):
                        if args.verbose:
                            say(f"[{slot}] бой не записан: {pause}")
                        with lock:
                            why = pause.split(":")[0]
                            stats["why"][why] = stats["why"].get(why, 0) + 1
                        pause = None
                finally:
                    with lock:
                        stats["running"] -= 1
                        if pause:
                            stats["battles"] += 1
                            stats["by_wave"].setdefault(pause["state"]["wave"], []).append(
                                len(tokens.encode_state(pause["state"])) + 15
                                + sum(len(tokens.encode_action(a["a"])) for a in pause["actions"] if a["ok"]))
                        else:
                            stats["failed"] += 1
                if pause is None:
                    fails += 1
                    if not m.state.over:
                        m.lab(LAB_PAUSE)
                    continue
                fails = 0
                pauses.append(pause)
                flush()
            if m.state.over:
                with lock:
                    stats["deaths"] += 1
    finally:
        flush(force=True)
        if seed:
            setup.ensure_map().unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--battles", type=int, default=20)
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--waves", default="1-29")  # диапазон волн: "21-29" или одна "25"; волна 30 не поддерживается
    ap.add_argument("--mercs", type=float, default=0.0)  # случайные наёмники с волной (масштаб суммы)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--chunk", type=int, default=4)  # боёв в одной записи
    ap.add_argument("--minutes", type=float, default=0)  # остановиться по времени
    ap.add_argument("--name", default="lab")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()
    lo, _, hi = args.waves.partition("-")
    args.wave_range = (max(1, int(lo)), min(LAST_WAVE, int(hi or lo)))
    if args.wave_range[0] > args.wave_range[1]:
        ap.error(f"волны лаборатории — от 1 до {LAST_WAVE}")
    t0 = time.time()
    stats = {"battles": 0, "running": 0, "failed": 0, "deaths": 0, "tokens": 0, "by_wave": {}, "why": {},
             "deadline": t0 + args.minutes * 60 if args.minutes else math.inf}
    counter = iter(range(10 ** 9))

    def worker(i: int) -> None:
        slot = f"{args.name}{i}"
        while stats["battles"] < args.battles and time.time() < stats["deadline"]:
            with lock:
                k = next(counter)
            try:
                session(args, k, slot, stats)
            except Exception as e:  # сбой одной игры не останавливает сбор
                say(f"игра {k} сорвалась: {type(e).__name__}: {e}")

    with ThreadPoolExecutor(args.parallel) as pool:
        list(pool.map(worker, range(args.parallel)))
    dt = max(time.time() - t0, 1e-9)
    say(f"всего: боёв {stats['battles']}, не записано {stats['failed']}, партий кончилось гибелью короля "
        f"{stats['deaths']}, токенов {stats['tokens']}; {dt:.0f} с: {stats['battles'] / dt * 3600:.0f} боёв в час, "
        f"{stats['tokens'] / dt * 3600 / 1e6:.2f} млн токенов в час на {args.parallel} копиях")
    if stats["why"]:
        say("  не записано: " + ", ".join(f"{k} — {v}" for k, v in sorted(stats["why"].items(), key=lambda x: -x[1])))
    for a, b in ((1, 10), (11, 20), (21, 25), (26, 30)):
        sizes = [n for w, v in stats["by_wave"].items() if a <= w <= b for n in v]
        if sizes:
            say(f"  волны {a}–{b}: боёв {len(sizes)}, токенов на бой в среднем {sum(sizes) / len(sizes):.0f}, "
                f"от {min(sizes)} до {max(sizes)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
