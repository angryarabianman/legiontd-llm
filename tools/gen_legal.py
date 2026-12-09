#!/usr/bin/env python3
"""Данные о допустимости ходов без игры: случайные состояния паузы и допустимые ходы для них.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/gen_legal.py \
        --out ~/Projects/legiontd-llm/runs/syn.jsonl --games 20000 [--seed 1] [--max-tokens 1400] [--check]

Зачем. Модель после претрейна на партиях ботов пишет недопустимые действия (tools/legal_report.py): строит
юнита не из набора волны, строит одного юнита больше положенного, не дотягивает по золоту на несколько монет,
продаёт и улучшает пустые клетки, ставит в занятую. Здесь таких ситуаций много, они дёшевы (движок не нужен) и
покрывают волны 1–30, которых в корпусе партий нет.

Что порождается. «Партия» вида "syn" (ltd.tokens: первый токен SYN) — цепочка пауз: состояние, допустимый ход,
следующее состояние получается из предыдущего и хода (поле, еда, рабочие, добыча — точно; золото и дерево —
остаток плюс случайная прибавка), новый набор ROLL, волна + 1. Итога волны нет ("wave": null). Цепочка
кончается на волне 30 или когда набралось `--max-tokens` токенов.

Упор на трудные случаи:
- набор ROLL новый в каждой паузе, строятся только юниты из него и не больше (волна − 1) / 10 + 1 штук каждого
  (продажа построенного в эту паузу возвращает право на постройку);
- золота впритык: в части пауз золото подогнано к цене одного из возможных действий (± несколько монет), а ход
  в части пауз идёт «до упора» — пока есть хоть одно допустимое действие с бойцами;
- почти заполненное и полное поле (свободных клеток 0–15), продажа и улучшение только существующих бойцов,
  насадка Parasite только на бойца без неё;
- еда впритык к пределу, дерево впритык к ценам исследований, улучшений короля и наёмников.

Каждое действие проверяется ltd.offline.Position (та же проверка, что check_move), дерево — строго, без допуска
на прибывающее за паузу. `--check` дополнительно сверяет каждую цепочку: токены читаются обратно, все действия
допустимы по check_move, поле следующей паузы получается из хода.
"""

import argparse
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ltd import offline, tokens  # noqa: E402
from ltd.bots import KING_UPS, MERCS  # noqa: E402
from ltd.lane import LANES, PROPHET_TIERS  # noqa: E402
from ltd.match import DATA, ECON, UNITS  # noqa: E402

LANE = LANES[1]
CELLS = LANE.cells()
MAX_ACTS = 40
FOOD_STEP = ECON["research"]["food"]["food_cap"]
FOOD_MAX = ECON["start"]["food_cap"] + FOOD_STEP * ECON["research"]["food"]["levels"]
BASES = [c for tier in PROPHET_TIERS for c in tier if not UNITS[c]["attach"]]
ECON_ACTIONS = {"worker": [["worker"]], "research": [["research", k] for k in ECON["research"]],
                "king": [["king", k] for k in KING_UPS], "merc": [["merc", k] for k in MERCS]}


def random_fighter(rng: random.Random) -> str:
    """Любой боец, какой может стоять на поле: базовый или улучшенный (до двух шагов по цепочке улучшений)."""
    code = rng.choice(BASES)
    for _ in range(2):
        ups = UNITS[code]["upgrades"]
        if not ups or rng.random() < 0.5:
            break
        code = rng.choice(ups)
    return code


def random_board(rng: random.Random, wave: int) -> list[list]:
    kind = rng.random()
    if kind < 0.08:
        n = len(CELLS)  # полное поле: строить некуда
    elif kind < 0.32:
        n = len(CELLS) - rng.randint(1, 15)  # почти заполненное
    elif kind < 0.38:
        n = 0
    else:
        n = max(0, round(rng.gauss(2.0 * wave, 2 + wave * 0.6)))
    n = min(n, len(CELLS))
    if rng.random() < 0.6:  # кучно вокруг своей точки, как ставят боты
        ac, ar = rng.randint(0, 8), rng.randint(0, 13)
        cells = sorted(CELLS, key=lambda c: abs(c[0] - ac) + abs(c[1] - ar) + rng.random() * 3)[:n]
    else:
        cells = rng.sample(CELLS, n)
    infect = rng.choice((0.0, 0.0, 0.05, 0.3))
    return sorted([c, r, random_fighter(rng), int(rng.random() < infect)] for c, r in cells)


def prices(roll: list[list], board: list[list]) -> list[int]:
    """Цены действий, к которым стоит подгонять золото: юниты набора, улучшения стоящих бойцов, рабочий."""
    out = [UNITS[c]["gold"] for c, _ in roll] + [ECON["worker"]["gold"]]
    out += [UNITS[up]["gold"] for _, _, code, _ in board[:12] for up in UNITS[code]["upgrades"]]
    return out


def pick_gold(rng: random.Random, wave: int, have: int, options: list[int]) -> int:
    """Золото паузы: не меньше `have` (остаток прошлой). Впритык к цене, обычное или большое."""
    kind = rng.random()
    if kind < 0.40:  # впритык: цена одного-двух действий ± несколько монет
        target = sum(rng.sample(options, min(len(options), rng.choice((1, 1, 2, 3))))) + rng.randint(-12, 12)
        if target >= have:
            return target
    if kind < 0.85:
        return have + max(0, round(rng.gauss(110 + 24 * wave, 40 + 8 * wave)))
    return have + rng.randint(0, 300 * wave)


def pick_lumber(rng: random.Random, wave: int, have: int) -> int:
    if rng.random() < 0.35:  # впритык к ценам за дерево: 20…200
        target = rng.choice((20, 40, 60, 80, 100, 120, 140, 160, 180, 200, 240)) + rng.randint(-6, 6)
        if target >= have:
            return target
    return have + rng.randint(0, 60 + 25 * wave)


def food_cap(rng: random.Random, used: int, floor: int = 0) -> int:
    """Предел еды не меньше занятой и прежнего предела: впритык или с запасом."""
    cap = max(floor, ECON["start"]["food_cap"])
    while cap < used:
        cap += FOOD_STEP
    return min(FOOD_MAX, cap + FOOD_STEP * rng.choice((0, 0, 0, 1, 1, 2)))


def new_roll(rng: random.Random, wave: int) -> list[list]:
    return [[rng.choice(tier), (wave - 1) // 10 + 1] for tier in PROPHET_TIERS]


def first_state(rng: random.Random, wave: int) -> dict:
    board = random_board(rng, wave)
    workers = min(7, max(1, round(rng.gauss(1 + wave * 0.45, 2))))
    used = workers + sum(UNITS[code]["food"] + inf for _, _, code, inf in board)
    while used > FOOD_MAX:  # поле не помещается в предел еды: убрать лишних
        _, _, code, inf = board.pop(rng.randrange(len(board)))
        used -= UNITS[code]["food"] + inf
    roll = new_roll(rng, wave)
    return {"wave": wave, "roll": roll, "gold": pick_gold(rng, wave, 0, prices(roll, board)),
            "lumber": pick_lumber(rng, wave, 0), "food": [used, food_cap(rng, used)],
            "income": max(0, round(rng.gauss(wave ** 1.5, 2 + wave))) if wave > 1 else 0,
            "king": 5000 if rng.random() < 0.5 else rng.randint(30, 5000 + 250 * wave),
            "workers": workers, "lumber_level": min(15, max(0, round(rng.gauss(wave / 6, 1.2)))),
            "board": board, "incoming": [], "extra": 0}


def proposals(rng: random.Random, pos: offline.Position, kind: str, anchor: tuple[int, int] | None) -> list[list]:
    """Кандидаты одного вида в случайном порядке; допустимость решает Position.do."""
    if kind == "build":
        codes = [c for c, n in pos.left.items() if n > 0 and UNITS[c]["gold"] <= pos.gold]
        if not codes:
            return []
        code = rng.choice(codes)
        if UNITS[code]["attach"]:
            cells = [cell for cell, v in pos.board.items() if not v[1]]
        else:
            cells = [cell for cell in CELLS if cell not in pos.board]
            if anchor and cells:
                cells = sorted(cells, key=lambda c: abs(c[0] - anchor[0]) + abs(c[1] - anchor[1]))[:6]
        return [["build", code, *rng.choice(cells)]] if cells else []
    if kind == "upgrade":
        options = [["upgrade", c, r, up] for (c, r), v in pos.board.items() for up in UNITS[v[0]]["upgrades"]
                   if UNITS[up]["gold"] <= pos.gold]
        return [rng.choice(options)] if options else []
    if kind == "sell":
        return [["sell", *rng.choice(list(pos.board))]] if pos.board else []
    return rng.sample(ECON_ACTIONS[kind], len(ECON_ACTIONS[kind]))


def random_move(rng: random.Random, state: dict) -> tuple[list[dict], offline.Position]:
    """Допустимый ход: список действий записи и положение после него."""
    pos = offline.Position(state, lumber_slack=False)
    weights = {"build": rng.uniform(2, 8), "upgrade": rng.uniform(0.5, 6), "sell": rng.uniform(0, 0.6),
               "worker": rng.uniform(0.2, 2), "research": rng.uniform(0.2, 1.5), "king": rng.uniform(0, 1),
               "merc": rng.uniform(0, 1.5)}
    to_the_end = rng.random() < 0.4  # ход «до упора»: пока есть допустимые действия с бойцами
    stop = 0.0 if to_the_end else rng.uniform(0.03, 0.3)
    if to_the_end:
        weights["sell"] = 0.0  # иначе продажи возвращают золото, и ход не кончается
    anchor = (rng.randint(0, 8), rng.randint(0, 13)) if rng.random() < 0.5 else None
    limit = rng.randint(6, MAX_ACTS)
    actions: list[dict] = []
    fails = 0
    while len(actions) < limit and fails < 8:
        if actions and rng.random() < stop:
            break
        kind = rng.choices(list(weights), list(weights.values()))[0]
        done = False
        for a in proposals(rng, pos, kind, anchor):
            gold, lumber = pos.gold, pos.lumber
            if not pos.do(a):
                actions.append({"a": a, "ok": True, "reason": "", "gold": pos.gold - gold, "lumber": pos.lumber - lumber})
                done = True
                break
        fails = 0 if done else fails + 1
    return actions, pos


def next_state(rng: random.Random, state: dict, actions: list[dict], pos: offline.Position) -> dict:
    wave = state["wave"] + 1
    board = pos.board_list()
    roll = new_roll(rng, wave)
    foods = sum(a["a"] == ["research", "food"] for a in actions)
    income = state["income"] + sum(ECON["king_upgrades"][a["a"][1]]["income"] if a["a"][0] == "king"
                                   else UNITS[a["a"][1]]["income"] if a["a"][0] == "merc" else 0 for a in actions)
    king = state["king"] if rng.random() < 0.6 else max(30, state["king"] + rng.randint(-2500, 600))
    return {"wave": wave, "roll": roll, "gold": pick_gold(rng, wave, pos.gold, prices(roll, board)),
            "lumber": pick_lumber(rng, wave, pos.lumber),
            "food": [pos.food, min(FOOD_MAX, pos.cap + FOOD_STEP * foods)], "income": income, "king": king,
            "workers": pos.workers, "lumber_level": pos.lum_level, "board": board, "incoming": [], "extra": 0}


def chain(rng: random.Random, max_tokens: int, last_wave: int = 30) -> dict:
    if rng.random() < 0.25:  # начало партии, как в игре: пустое поле, 300 золота, один рабочий
        wave = 1
        state = {"wave": 1, "roll": new_roll(rng, 1), "gold": ECON["start"]["gold"], "lumber": rng.randint(95, 100),
                 "food": [1, ECON["start"]["food_cap"]], "income": 0, "king": 5000, "workers": 1, "lumber_level": 0,
                 "board": [], "incoming": [], "extra": 0}
    else:
        wave = rng.randint(1, last_wave)
        state = first_state(rng, wave)
    pauses, size = [], 2
    while True:
        actions, pos = random_move(rng, state)
        pause = {"state": state, "actions": actions, "wave": None}
        size += len(tokens.encode_state(state)) + sum(len(tokens.encode_action(a["a"])) for a in actions) + 1
        if pauses and size > max_tokens:
            break
        pauses.append(pause)
        if state["wave"] >= last_wave:
            break
        state = next_state(rng, state, actions, pos)
    return {"kind": "syn", "map": DATA["map"], "mode": "pr", "pauses": pauses, "winner": None}


def verify(game: dict) -> list[str]:
    errors = []
    if tokens.decode(tokens.ids(tokens.encode(game))) != tokens.reduced(game):
        errors.append("токены не читаются обратно в ту же запись")
    for i, p in enumerate(game["pauses"]):
        done = [a["a"] for a in p["actions"]]
        bad = [r for r in offline.check_move(p["state"], done) if r]
        if bad:
            errors.append(f"пауза {i}: недопустимые действия {bad}")
        if i + 1 < len(game["pauses"]):
            nxt = game["pauses"][i + 1]["state"]
            if tokens.replay_board(p["state"]["board"], done) != nxt["board"]:
                errors.append(f"пауза {i}: поле следующей паузы не получается из хода")
            if nxt["gold"] < p["state"]["gold"] + sum(a["gold"] for a in p["actions"]):
                errors.append(f"пауза {i}: золото следующей паузы меньше остатка")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--games", type=int, default=1000)  # сколько цепочек
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-tokens", type=int, default=1400)  # длина цепочки: чтобы входила в окно модели
    ap.add_argument("--last-wave", type=int, default=30)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    t0, n_tokens, n_pauses, n_acts, errors = time.time(), 0, 0, 0, 0
    with out.open("w", encoding="utf-8") as f:
        for k in range(args.games):
            game = chain(rng, args.max_tokens, args.last_wave)
            game["seed"] = args.seed
            if args.check:
                errs = verify(game)
                errors += len(errs)
                for e in errs[:3]:
                    print(f"цепочка {k}: {e}")
            n_tokens += len(tokens.encode(game))
            n_pauses += len(game["pauses"])
            n_acts += sum(len(p["actions"]) for p in game["pauses"])
            f.write(json.dumps(game, ensure_ascii=False, separators=(",", ":")) + "\n")
    dt = max(time.time() - t0, 1e-9)
    print(f"цепочек {args.games}, пауз {n_pauses}, действий {n_acts}, токенов {n_tokens} "
          f"({n_tokens / args.games:.0f} на цепочку); {dt:.1f} с, {n_tokens / dt * 60 / 1e6:.2f} млн токенов в минуту"
          + (f"; ошибок проверки: {errors}" if args.check else ""))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
