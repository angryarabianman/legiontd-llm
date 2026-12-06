#!/usr/bin/env python3
"""Проверка записи партии и перевода в токены на настоящих партиях.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/check_record.py [сколько партий] [файл.jsonl]

Простой бот (tools/play_game.py) играет партии, они пишутся ltd.record.Recorder. Проверяется:
- запись -> токены -> запись даёт то же самое (ltd.tokens);
- поле следующей паузы получается из поля этой и её выполненных действий;
- золото следующей паузы = золото этой + действия + итог волны.
Около 40 с на три партии. Без имени файла партии пишутся во временный файл.
"""

import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from collections import Counter  # noqa: E402

from play_game import pause  # noqa: E402

from ltd import tokens  # noqa: E402
from ltd.match import start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.record import Recorder, load, save  # noqa: E402
from ltd.sim import legion_game  # noqa: E402


def play(k: int) -> dict:
    with legion_game(mega_setup(reroll=k % 3 != 2), name=f"rec{k}", timeout=120) as g:  # каждая третья — в режиме -ph
        m = start_match(g)
        rec = Recorder(m)
        while not m.state.over and m.seconds < 7200:
            pause(m, Counter())
            rec.play_wave()
        return rec.game


def verify(game: dict) -> list[str]:
    errors = []
    toks = tokens.encode(game)
    if tokens.decode(tokens.ids(toks)) != tokens.reduced(game):
        errors.append("запись -> токены -> запись: не совпало")
    pauses = game["pauses"]
    for p, nxt in zip(pauses, pauses[1:]):
        w, s = p["state"]["wave"], p["state"]
        done = [a for a in p["actions"] if a["ok"]]
        if tokens.replay_board(s["board"], [a["a"] for a in done]) != nxt["state"]["board"]:
            errors.append(f"волна {w}: поле следующей паузы не получается из действий")
        gold = s["gold"] + sum(a["gold"] for a in done) + p["wave"]["gold"]
        if gold != nxt["state"]["gold"]:
            errors.append(f"волна {w}: золото {nxt['state']['gold']}, по записи {gold}")
        if tokens.decode_actions(sum((tokens.encode_action(a["a"]) for a in done), []) + ["GO"]) != [a["a"] for a in done]:
            errors.append(f"волна {w}: ход не читается обратно")
    return errors


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    path = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.mkdtemp()) / "games.jsonl"
    t0 = time.time()
    with ThreadPoolExecutor(min(n, 5)) as pool:
        games = list(pool.map(play, range(n)))
    for game in games:
        save(game, path)
    errors = []
    for k, game in enumerate(load(path)[-n:]):
        errs = verify(game)
        toks = tokens.encode(game)
        per_pause = [len(tokens.encode_state(p["state"])) for p in game["pauses"]]
        acts = sum(a["ok"] for p in game["pauses"] for a in p["actions"])
        print(f"партия {k} ({game['mode']}): волн {len(game['pauses'])}, действий {acts}, токенов {len(toks)}, состояние паузы до "
              f"{max(per_pause)} токенов, ошибок {len(errs)}")
        errors += [f"партия {k}: {e}" for e in errs]
    g = games[0]
    print("начало партии:", " ".join(tokens.encode(g)[:70]), "…")
    for e in errors:
        print("ОШИБКА", e)
    print(f"словарь {len(tokens.VOCAB)} токенов; файл {path}; всего {time.time() - t0:.0f} с; "
          + (f"ошибок: {len(errors)}" if errors else "запись и токены сходятся"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
