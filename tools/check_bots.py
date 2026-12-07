#!/usr/bin/env python3
"""Проверка ботов на настоящих партиях.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_bots.py [быстро]

Играет две партии случайным ботом, две табличным и одну перебором (три кандидата, четыре волны; с аргументом
«быстро» перебор пропускается). Проверяется:
- запись каждой партии согласована и переводится в токены и обратно (как в check_record.py);
- боты ходят только допустимыми ходами: отказы бывают лишь "rejected" у наёмника и улучшения короля
  (запас в лавке кончился — его из наблюдения не видно);
- правило -pr: юнит построен за паузу не больше раз, чем положено (с учётом продаж);
- табличный бот проходит дальше случайного; перебор в каждой паузе выбирает кандидата с лучшей оценкой.
Около 2,5 минут, без перебора — около минуты.
"""

import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_record import verify  # noqa: E402

from ltd import bots  # noqa: E402
from ltd.match import start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402


def play(k: int) -> dict:
    rng = random.Random(1000 + k)
    bot = bots.RandomBot(rng) if k < 2 else bots.TableBot(rng)
    with legion_game(mega_setup(), name=f"cb{k}", timeout=120) as g:
        return bots.play(start_match(g), bot)


def check(game: dict) -> list[str]:
    errors = verify(game)
    for p in game["pauses"]:
        wave = p["state"]["wave"]
        for a in p["actions"]:
            if not a["ok"] and not (a["reason"] == "rejected" and a["a"][0] in ("merc", "king")):
                errors.append(f"волна {wave}: отказ {a['reason']} на {a['a']}")
        allowed = (wave - 1) // 10 + 1
        for code, _ in p["state"]["roll"]:
            done = [a["a"] for a in p["actions"] if a["ok"]]
            built = sum(a[0] == "build" and a[1] == code for a in done)
            if built > allowed + sum(a[0] == "sell" for a in done):
                errors.append(f"волна {wave}: {code} построен {built} раз при лимите {allowed}")
    return errors


def main() -> int:
    t0 = time.time()
    with ThreadPoolExecutor(4) as pool:
        games = list(pool.map(play, range(4)))
    errors = []
    for k, game in enumerate(games):
        errs = check(game)
        print(f"партия {k} ({game['bot']}): волн {len(game['pauses'])}, "
              f"ходов {sum(a['ok'] for p in game['pauses'] for a in p['actions'])}, ошибок {len(errs)}", flush=True)
        errors += [f"партия {k}: {e}" for e in errs]
    reach = [len(g["pauses"]) for g in games]
    if max(reach[:2]) >= min(reach[2:]) and not any(g.get("stalled") for g in games[2:]):
        errors.append(f"табличный бот не прошёл дальше случайного: {reach}")
    if "быстро" not in sys.argv[1:]:
        seed = 31337
        setup = mega_setup(seed=seed)
        try:
            game = bots.search_game(lambda name: legion_game(mega_setup(seed=seed), name=name, timeout=120),
                                    ["cb0", "cb1", "cb2"], random.Random(seed), max_waves=4)
        finally:
            setup.ensure_map().unlink(missing_ok=True)
        errs = check(game)
        for p in game["pauses"]:
            best = max(tuple(a["score"]) for a in p["alts"])
            if tuple(p["alts"][p["pick"]]["score"]) != best:
                errs.append(f"волна {p['state']['wave']}: выбран не лучший кандидат")
            print(f"перебор, волна {p['state']['wave']}: пропущено {p['wave']['leaks']}, у кандидатов при выборе "
                  f"{[a['wave']['leaks'] for a in p['alts']]}, выбран {p['pick']}", flush=True)
        last = game["pauses"][-1]
        if last["wave"] != last["alts"][last["pick"]]["wave"]:
            errs.append("итог последней волны не совпал с итогом выбранного кандидата")
        if len(game["pauses"]) != 4:
            errs.append(f"перебор сыграл {len(game['pauses'])} волн вместо 4")
        errors += [f"перебор: {e}" for e in errs]
    for e in errors:
        print("ОШИБКА", e)
    print(f"всего {time.time() - t0:.0f} с; " + (f"ошибок: {len(errors)}" if errors else "боты в порядке"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
