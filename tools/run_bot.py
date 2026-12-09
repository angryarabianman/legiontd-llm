#!/usr/bin/env python3
"""Партии ботов с записью в .jsonl.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/run_bot.py random|table|search
        [--games N] [--parallel K] [--out файл.jsonl] [--seed S] [--margin M] [--waves W] [--no-arena] [--mercs X]

--mercs X — вместе с каждой волной на игрока выходят случайные наёмники, как от противника (X — масштаб суммы,
1 — обычная; см. ltd.mega.mega_setup). Они пишутся в итог волны ("sent").

По умолчанию партия обрывается после 10 волн (--waves 31 — вся партия).

random, table, mix — по партии на копию игры, K копий сразу. mix — корпус для претрейна: табличный бот со
случайными настройками в каждой партии и доля случайных партий (--random-share, по умолчанию 0,15). search — перебор: одна партия за раз, K кандидатов
на паузу (каждый в своей копии игры). `--seed` задаёт и случайность бота, и зерно игры (для search зерно игры
нужно всегда; без --seed берётся случайное). Печатает строку на волну и сводку по партиям.
"""

import argparse
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_record import verify  # noqa: E402

from ltd import bots, record, tokens  # noqa: E402
from ltd.match import UNITS, start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402

lock = threading.Lock()


def say(*a) -> None:
    with lock:
        print(*a, flush=True)


def summary(game: dict) -> str:
    p = game["pauses"]
    acts = [a for x in p for a in x["actions"]]
    bad = sorted({a["reason"] for a in acts if not a["ok"]})
    return (f"волн {len(p)}, пропущено {sum(x['wave']['leaks'] for x in p)}, "
            f"итог {'победа' if game['winner'] == 8 else 'поражение' if game['winner'] else 'оборвана'}"
            f"{' (зависание на волне ' + str(game['stalled']) + ')' if game.get('stalled') else ''}, "
            f"ходов {sum(a['ok'] for a in acts)}, отказов {len(acts) - sum(a['ok'] for a in acts)} {bad or ''}, "
            f"токенов {len(tokens.encode(game))}")


def one_game(args, i: int, slot: str) -> dict:
    seed = args.seed + i if args.seed else 0
    rng = random.Random(seed or None)
    if args.bot == "random" or (args.bot == "mix" and rng.random() < args.random_share):
        bot = bots.RandomBot(rng)
    elif args.bot == "mix":  # табличный бот со своими настройками в каждой партии: от слабого до осторожного
        bot = bots.TableBot(rng, margin=rng.uniform(0.6, 3.0), greed=rng.randint(0, 4),
                            noise=rng.choice((0.0, 0.2, 0.5, 1.0)), front=rng.randint(3, 8))
    else:
        bot = bots.TableBot(rng, margin=args.margin)

    def on_wave(m, rep):
        if args.verbose:
            army = sum(UNITS[c]["value"] for _, c in m.fighters().values())
            sent = ", наёмники: " + " ".join(f"{UNITS[c]['name']}×{n}" for c, n in rep.sent) if rep.sent else ""
            say(f"[{slot}] волна {rep.level:2d}: убито {rep.kills:3d}, пропущено {rep.leaks:3d}, золото {rep.gold:+5d}, "
                f"доход {m.state.income:3d}, армия {army:5d}, рабочих {m.workers()}, король {rep.king_hp[1]}{sent}")

    setup = mega_setup(seed=seed, arena=not args.no_arena, mercs=args.mercs)
    try:
        with legion_game(setup, name=slot, timeout=120) as g:
            game = bots.play(start_match(g), bot, args.waves, on_wave)
    finally:
        if seed:
            setup.ensure_map().unlink(missing_ok=True)  # карта с зерном нужна на одну партию (2 МБ в кэше)
    game["seed"] = seed
    if args.no_arena:
        game["arena"] = False
    if args.mercs:
        game["mercs"] = args.mercs
    if isinstance(bot, bots.TableBot):
        game["bot_params"] = {"margin": round(bot.margin, 2), "greed": bot.greed, "noise": bot.noise, "front": bot.front}
    return game


def search(args, i: int) -> dict:
    seed = args.seed + i if args.seed else random.randrange(1, 1 << 30)
    setup = mega_setup(seed=seed, arena=not args.no_arena, mercs=args.mercs)
    names = [f"{args.name}{k}" for k in range(args.parallel)]

    def on_wave(game, alts, pick):
        w = game["pauses"][-1]["wave"]
        say(f"волна {w['level']:2d}: выбран {pick} ({alts[pick]['bot']}), пропущено {w['leaks']}, король {w['king'][1]}; "
            + "кандидаты: " + ", ".join(f"{a['bot']} −{a['wave']['leaks']}" for a in alts))

    try:
        game = bots.search_game(lambda name: legion_game(mega_setup(seed=seed, arena=not args.no_arena, mercs=args.mercs), name=name, timeout=120), names,
                                random.Random(seed), max_waves=args.waves, on_wave=on_wave)
    finally:
        setup.ensure_map().unlink(missing_ok=True)  # карта с этим зерном больше не нужна
    game["seed"] = seed
    return game


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bot", choices=("random", "table", "mix", "search"))
    ap.add_argument("--random-share", type=float, default=0.15)  # доля случайных партий в mix
    ap.add_argument("--games", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--out", default="")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--margin", type=float, default=1.5)
    ap.add_argument("--waves", type=int, default=10)  # решено 2026-12-06: пока играем первые 10 волн
    ap.add_argument("--name", default="bot")
    ap.add_argument("--no-arena", action="store_true")  # без арены после волн 10 и 20 (см. ltd.mega.mega_setup)
    ap.add_argument("--mercs", type=float, default=0.0)  # случайные наёмники с волной: масштаб суммы (0 — без них)
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()
    t0, games = time.time(), []

    def finish(game: dict) -> None:
        errs = verify(game)  # запись должна объяснять сама себя: поле и золото следующей паузы
        with lock:
            games.append(game)
            if args.out and not errs:
                record.save(game, args.out)
        if errs:
            say(f"партия не записана, запись не сходится: {errs[0]} (всего {len(errs)})")
        say(f"партия {len(games)} ({game.get('bot')}, зерно {game['seed']}): {summary(game)}"
            + (f"; всего {sum(len(g['pauses']) for g in games) / (time.time() - t0) * 3600:.0f} волн в час" if len(games) % 50 == 0 else ""))

    if args.bot == "search":
        for i in range(args.games):
            finish(search(args, i))
    else:
        slots = [f"{args.name}{k}" for k in range(args.parallel)]
        free = list(slots)

        def run(i: int) -> None:
            with lock:
                slot = free.pop()
            try:
                finish(one_game(args, i, slot))
            except Exception as e:  # сбой одной партии (не запустилась игра и т. п.) не должен останавливать сбор
                say(f"партия {i} сорвалась: {type(e).__name__}: {e}")
            finally:
                with lock:
                    free.append(slot)

        with ThreadPoolExecutor(args.parallel) as pool:
            list(pool.map(run, range(args.games)))
    waves = sum(len(g["pauses"]) for g in games)
    dt = max(time.time() - t0, 1e-9)
    say(f"всего: партий {len(games)}, волн {waves}, {dt:.0f} с, {waves / dt * 3600:.0f} волн в час")
    return 0


if __name__ == "__main__":
    sys.exit(main())
