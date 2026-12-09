#!/usr/bin/env python3
"""Обученная модель играет партии в симуляторе.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/play_model.py \
        ~/Projects/legiontd-llm/runs/pre10m/model.pt --games 20 --parallel 4 --goal 0 [--out файл.jsonl]

В каждую паузу модель получает историю партии, состояние и цель (--goal 0..4: какой долей пропущенных крипов
должна кончиться волна; 0 — «никого не пропустить»; -1 — без цели) и пишет ход по одному действию до токена GO.
Действие, недопустимое по ltd.offline, отбрасывается, и модель пишет другое (см. ModelBot.pick_move). С --raw
модель пишет ход целиком, недопустимые действия просто выбрасываются. Отказы игры видны в записи.
Печатает по партиям и в сумме: сколько волн пройдено, долю волн без пропусков, средний пропуск, долю
отброшенных действий. Для сравнения: --baseline table | random играет те же партии ботом.
"""

import argparse
import math
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pretrain import GPT, generate  # noqa: E402

from ltd import bots, offline, record, tokens  # noqa: E402
from ltd.match import start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402

lock = threading.Lock()  # модель одна на все партии
MAX_ACTS, MAX_REJECTS = 40, 12
# что идёт после глагола: U — юнит, C — столбец, R — строка
SHAPE = {"BUILD": "UCR", "UP": "CRU", "SELL": "CR", "WORKER": "", "RES_FOOD": "", "RES_LUM1": "", "RES_LUM2": "",
         "KINGUP": "U", "MERC": "U"}


class ModelBot(bots.Bot):
    name = "model"

    def __init__(self, model: GPT, device: str, goal: int | None, temperature: float, seed: int, pick: bool = True):
        self.model, self.device, self.goal, self.temperature, self.pick = model, device, goal, temperature, pick
        self.gen = torch.Generator().manual_seed(seed)
        self.rec: record.Recorder | None = None
        self.dropped = self.written = self.unparsed = 0

    def pause(self, m) -> None:
        game = self.rec.game
        prefix = tokens.encode(game)[:-1] + tokens.encode_state(record.snapshot(m), self.goal)
        state = record.snapshot(m)
        if self.pick:
            with lock:
                actions = self.pick_move(prefix, state)
            for a in actions:
                bots.do(m, a)
            return
        with lock:
            got = generate(self.model, prefix, {"GO"}, 120, self.device, self.temperature, self.gen)
        try:
            actions = tokens.decode_actions(got)
        except tokens.FormatError:
            self.unparsed += 1
            return
        for a, reason in zip(actions, offline.check_move(state, actions)):
            self.written += 1
            if reason:
                self.dropped += 1
            else:
                bots.do(m, a)

    @torch.no_grad()
    def _next(self, ids: list[int], allowed: list[str]) -> str:
        """Следующий токен только из `allowed` (остальным вероятность 0)."""
        logits = self.model(torch.tensor([ids[-self.model.block:]], device=self.device))[0, -1].cpu()
        mask = torch.full_like(logits, -math.inf)
        idx = [tokens.ID[t] for t in allowed]
        mask[idx] = 0
        logits = logits + mask
        if self.temperature > 0:
            return tokens.VOCAB[int(torch.multinomial(torch.softmax(logits / self.temperature, -1), 1, generator=self.gen))]
        return tokens.VOCAB[int(logits.argmax())]

    def pick_move(self, prefix: list[str], state: dict) -> list[list]:
        """Ход по одному действию: модель пишет действие (токены только нужного вида, для BUILD — только юниты
        из набора волны), недопустимое по ltd.offline отбрасывается, и модель пишет другое. Ход кончается на GO,
        после MAX_ACTS действий или MAX_REJECTS отказов подряд."""
        ids = tokens.ids(tokens.window(prefix, self.model.block - 200))
        rolled = [f"U_{code}" for code, n in state["roll"]]
        actions: list[list] = []
        rejects = 0
        while len(actions) < MAX_ACTS and rejects < MAX_REJECTS:
            verb = self._next(ids, tokens.VERBS + ["GO"])
            if verb == "GO":
                break
            toks = [verb]
            for kind in SHAPE[verb]:
                allowed = {"U": rolled if verb == "BUILD" else tokens.UNIT_TOKENS, "C": tokens.COLS, "R": tokens.ROWS}[kind]
                toks.append(self._next(ids + tokens.ids(toks), allowed))
            a = tokens.decode_actions(toks)[0]
            self.written += 1
            if offline.check_move(state, actions + [a])[-1]:
                self.dropped += 1
                rejects += 1
                continue
            rejects = 0
            actions.append(a)
            ids += tokens.ids(toks)
        return actions


def one_game(args, model, device, k: int) -> dict:
    slot = f"{args.name}{k % args.parallel}"
    rng = random.Random(args.seed + k)
    if args.baseline == "table":
        bot = bots.TableBot(rng)
    elif args.baseline == "random":
        bot = bots.RandomBot(rng)
    else:
        bot = ModelBot(model, device, None if args.goal < 0 else args.goal, args.temperature, args.seed + k, not args.raw)
    with legion_game(mega_setup(arena=not args.no_arena, mercs=args.mercs), name=slot, timeout=120) as g:
        m = start_match(g)
        rec = record.Recorder(m)
        rec.game["bot"] = bot.name
        if isinstance(bot, ModelBot):
            bot.rec = rec
        while not m.state.over and len(rec.game["pauses"]) < args.waves:
            bot.pause(m)
            rec.play_wave(arena=len(rec.game["pauses"]) + 1 < args.waves)
            if m.stuck:
                break
    game = rec.game
    if isinstance(bot, ModelBot):
        game["model"] = {"goal": args.goal, "written": bot.written, "dropped": bot.dropped, "unparsed": bot.unparsed}
    return game


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", nargs="?", default="")
    ap.add_argument("--games", type=int, default=8)
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--goal", type=int, default=0)
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--waves", type=int, default=10)
    ap.add_argument("--baseline", choices=("", "table", "random"), default="")
    ap.add_argument("--raw", action="store_true")  # без отбора: ход пишется целиком, недопустимое выбрасывается
    ap.add_argument("--out", default="")
    ap.add_argument("--name", default="pm")
    ap.add_argument("--no-arena", action="store_true")  # без арены после волн 10 и 20
    ap.add_argument("--mercs", type=float, default=0.0)  # случайные наёмники с волной (масштаб суммы)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    model, device = None, "cpu"
    if not args.baseline:
        device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
        ck = torch.load(Path(args.model).expanduser(), map_location=device)
        c = ck["cfg"]
        model = GPT(c["vocab"], c["block"], c["layers"], c["heads"], c["width"], c["dropout"]).to(device)
        model.load_state_dict(ck["model"])
        model.eval()
    t0 = time.time()
    # по одной партии на копию игры одновременно
    games = []
    for start in range(0, args.games, args.parallel):
        with ThreadPoolExecutor(args.parallel) as pool:
            batch = list(pool.map(lambda k: one_game(args, model, device, k), range(start, min(start + args.parallel, args.games))))
        for game in batch:
            games.append(game)
            p = game["pauses"]
            extra = ""
            if "model" in game:
                mm = game["model"]
                extra = f", действий написано {mm['written']}, отброшено {mm['dropped']}, нечитаемых ходов {mm['unparsed']}"
            print(f"партия {len(games)}: волн {len(p)}, без пропусков {sum(x['wave']['leaks'] == 0 for x in p)}, "
                  f"пропущено {sum(x['wave']['leaks'] for x in p)}, король {p[-1]['wave']['king'][1] if p else 0}{extra}", flush=True)
            if args.out:
                record.save(game, args.out)
    waves = [x for g in games for x in g["pauses"]]
    written = sum(g.get("model", {}).get("written", 0) for g in games)
    dropped = sum(g.get("model", {}).get("dropped", 0) for g in games)
    refused = sum(not a["ok"] for x in waves for a in x["actions"])
    who = args.baseline or f"модель, цель {args.goal}, {'ход целиком' if args.raw else 'с отбором допустимых действий'}"
    print(f"итог ({who}): партий {len(games)}, прошли все {args.waves} волн "
          f"{sum(len(g['pauses']) >= args.waves and not g['pauses'][-1]['wave']['over'] for g in games)}, "
          f"волн сыграно {len(waves)}, без пропусков {sum(x['wave']['leaks'] == 0 for x in waves) / max(len(waves), 1):.0%}, "
          f"средний пропуск {sum(x['wave']['leaks'] for x in waves) / max(len(waves), 1):.1f}"
          + (f", отброшено до игры {dropped / max(written, 1):.0%} действий, отказов игры {refused}" if not args.baseline else "")
          + f"; {time.time() - t0:.0f} с")
    return 0


if __name__ == "__main__":
    sys.exit(main())
