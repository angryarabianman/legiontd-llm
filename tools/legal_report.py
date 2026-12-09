#!/usr/bin/env python3
"""Разбор недопустимых действий модели: на что приходятся отказы, без игры.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/legal_report.py \
        ~/Projects/legiontd-llm/runs/final/model.pt --data ~/Projects/legiontd-llm/runs/final/corpus.jsonl \
        [--pauses 600] [--temperature 0.8] [--goal 0] [--corpus-only]

Берутся отложенные партии (каждая двадцатая, как в tools/pretrain.py). На каждую выбранную паузу модель получает
историю партии, состояние и цель и пишет ход целиком, без отбора. Каждое действие проверяется ltd.offline и
получает причину отказа, уточнённую по состоянию:

- build / not_rolled: юнит был в наборе прошлой паузы; юнит такого вида стоит на поле; улучшенная форма
  (её не строят, а получают улучшением); прочее;
- build / used_up: сколько раз за ход модель строит одного юнита;
- build / occupied: клетка занята с начала паузы или занята этим же ходом;
- upgrade, sell, насадка / empty: «следом за отказом» — раньше в этом ходе модель пыталась строить в эту клетку
  и получила отказ (ошибка-следствие); иначе клетка просто пустая;
- no_gold: сколько золота не хватило.

`--corpus-only` — модель не нужна: проверяется сам корпус. Сколько в нём действий с отказом игры (они в токены
не идут, см. ltd.tokens.encode) и сколько принятых игрой действий проверка ltd.offline считает недопустимыми
(ложные отказы самой проверки).
"""

import argparse
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ltd import offline, tokens  # noqa: E402
from ltd.match import UNITS  # noqa: E402


def detail(state: dict, prev_roll: set[str], actions: list[list], reasons: list[str]) -> list[str]:
    """Уточнённая причина для каждого действия ("" — допустимо)."""
    board = {(c, r): code for c, r, code, _ in state["board"]}
    kinds_on_board = {UNITS[code].get("base", code) for code in board.values()}
    failed_cells: set[tuple[int, int]] = set()  # клетки, куда модель в этом ходе пыталась строить и получила отказ
    built_cells: set[tuple[int, int]] = set()
    built: Counter = Counter()
    gold = state["gold"]
    out = []
    for a, reason in zip(actions, reasons):
        name = a[0]
        if not reason:
            if name == "build":
                built[a[1]] += 1
                built_cells.add((a[2], a[3]))
                gold -= UNITS[a[1]]["gold"]
            elif name == "upgrade":
                gold -= UNITS[a[3]]["gold"]
            out.append("")
            continue
        tag = f"{name}/{reason}"
        if name == "build":
            code, cell = a[1], (a[2], a[3])
            u = UNITS.get(code, {})
            if not u.get("attach"):
                failed_cells.add(cell)
            if reason == "not_rolled":
                if code in prev_roll:
                    tag += ": из набора прошлой волны"
                elif u.get("kind") != "fighter":
                    tag += ": не боец"
                elif u.get("base", code) != code:
                    tag += ": улучшенная форма"
                elif code in kinds_on_board:
                    tag += ": такой стоит на поле"
                else:
                    tag += ": прочее"
            elif reason == "used_up":
                tag += f": {built[code] + 1}-я постройка юнита за ход"
            elif reason == "occupied":
                tag += ": занята этим же ходом" if cell in built_cells else ": занята с начала паузы"
            elif reason == "no_gold":
                tag += ": " + short(u["gold"] - gold)
            elif reason == "empty":
                tag += ": насадка следом за отказом" if cell in failed_cells else ": насадка на пустую клетку"
        elif name in ("upgrade", "sell"):
            cell = (a[1], a[2])
            if reason == "empty":
                tag += ": следом за отказом постройки" if cell in failed_cells else ": клетка пуста"
            elif reason == "no_gold":
                tag += ": " + short(UNITS[a[3]]["gold"] - gold)
        out.append(tag)
    return out


def short(n: int) -> str:
    return "не хватило до 20" if n <= 20 else "не хватило до 100" if n <= 100 else "не хватило больше 100"


def table(title: str, counter: Counter, total: int, top: int = 40) -> None:
    print(f"\n{title} (всего {total})")
    for key, n in counter.most_common(top):
        print(f"  {n:6d}  {n / max(total, 1):6.1%}  {key}")


def corpus_report(games: list[dict]) -> None:
    refused: Counter = Counter()
    false: Counter = Counter()
    acts = ok = 0
    for g in games:
        for p in g["pauses"]:
            acts += len(p["actions"])
            done = [a["a"] for a in p["actions"] if a["ok"]]
            ok += len(done)
            refused.update(f"{a['a'][0]}/{a['reason']}" for a in p["actions"] if not a["ok"])
            false.update(f"{a[0]}/{r}" for a, r in zip(done, offline.check_move(p["state"], done)) if r)
    print(f"партий {len(games)}, действий {acts}, из них принято игрой {ok} ({ok / max(acts, 1):.2%})")
    table("отказы игры в сырой записи (в токены не идут)", refused, acts)
    table("принятые игрой действия, которые ltd.offline считает недопустимыми", false, ok)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", nargs="?", default="")
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--pauses", type=int, default=600)
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--goal", type=int, default=0)  # -1 — без цели
    ap.add_argument("--all-games", action="store_true")  # не только отложенные
    ap.add_argument("--corpus-only", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    from pretrain import GPT, generate, load_games, pause_prefix
    games = load_games(args.data)
    if args.corpus_only:
        corpus_report(games)
        return 0
    import torch
    val = games if args.all_games else games[19::20]
    device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    ck = torch.load(Path(args.model).expanduser(), map_location=device)
    c = ck["cfg"]
    model = GPT(c["vocab"], c["block"], c["layers"], c["heads"], c["width"], c["dropout"]).to(device)
    model.load_state_dict(ck["model"])
    model.eval()
    rng = random.Random(args.seed)
    pauses = [(g, i) for g in val for i in range(len(g["pauses"]))]
    rng.shuffle(pauses)
    pauses = pauses[:args.pauses]
    gen = torch.Generator().manual_seed(args.seed)
    goal = None if args.goal < 0 else args.goal

    why: Counter = Counter()
    coarse: Counter = Counter()
    first: Counter = Counter()  # первая ошибка хода
    by_wave_bad: Counter = Counter()
    by_wave_all: Counter = Counter()
    by_verb_bad: Counter = Counter()
    by_verb_all: Counter = Counter()
    parsed = acts = bad = clean_moves = 0
    for g, i in pauses:
        state = g["pauses"][i]["state"]
        got = generate(model, pause_prefix(g, i, goal), {"GO"}, 120, device, args.temperature, gen)
        try:
            actions = tokens.decode_actions(got)
            if got[-1:] != ["GO"]:
                raise tokens.FormatError("ход не закончен")
        except tokens.FormatError:
            continue
        parsed += 1
        reasons = offline.check_move(state, actions)
        prev_roll = {code for code, _ in g["pauses"][i - 1]["state"]["roll"]} if i else set()
        tags = detail(state, prev_roll, actions, reasons)
        acts += len(tags)
        bad += sum(bool(t) for t in tags)
        clean_moves += not any(tags)
        why.update(t for t in tags if t)
        coarse.update(t.split(":")[0] for t in tags if t)
        first.update(t for t in tags[:next((k + 1 for k, t in enumerate(tags) if t), 0)] if t)
        for a, t in zip(actions, tags):
            by_wave_all[state["wave"]] += 1
            by_verb_all[a[0]] += 1
            if t:
                by_wave_bad[state["wave"]] += 1
                by_verb_bad[a[0]] += 1
    n = len(pauses)
    print(f"пауз {n}, ход читается {parsed / n:.1%}; действий {acts} ({acts / max(parsed, 1):.1f} на ход), "
          f"допустимых {1 - bad / max(acts, 1):.1%}, ходов целиком допустимых {clean_moves / n:.1%}; "
          f"температура {args.temperature}, цель {args.goal}")
    table("причины отказа, доля от недопустимых действий", coarse, bad)
    table("то же подробно", why, bad)
    table("первая ошибка хода (без ошибок-следствий), доля от ходов с ошибкой", first, parsed - clean_moves)
    print("\nпо видам действий: недопустимых / всего")
    for verb, total in by_verb_all.most_common():
        print(f"  {verb:9s} {by_verb_bad[verb]:5d} / {total:5d}  {by_verb_bad[verb] / total:6.1%}")
    print("\nпо волнам: недопустимых / всего")
    for wave in sorted(by_wave_all):
        print(f"  волна {wave:2d} {by_wave_bad[wave]:5d} / {by_wave_all[wave]:5d}  {by_wave_bad[wave] / by_wave_all[wave]:6.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
