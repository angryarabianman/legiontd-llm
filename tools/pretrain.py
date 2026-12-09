#!/usr/bin/env python3
"""Претрейн: трансформер с нуля на токенах партий (ltd.tokens), задача — следующий токен.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/pretrain.py \
        --data ~/Projects/legiontd-llm/runs/corpus*.jsonl --size 10m --epochs 8 --out ~/Projects/legiontd-llm/runs/pre10m

Размеры (--size): tiny (0,8M параметров), 3m, 10m, 50m, 100m. Устройство выбирается само: GPU Мака (mps),
cuda или процессор.

Данные. Партия — одна последовательность. Каждая двадцатая партия откладывается на проверку. При обучении у
части пауз (--goal-drop, по умолчанию 0,3) цель GOAL убирается: модель учится и ходить под заданную цель, и
предсказывать итог волны без подсказки.

Метрики на отложенных партиях (пишутся в <out>/log.jsonl и <out>/report.txt):
- loss — ошибка предсказания следующего токена;
- итог волны: модели дают паузу без цели и ход, она пишет число пропущенных крипов. leaks_exact — доля точных
  попаданий, leaks_bucket — попаданий в одну из пяти ступеней (ни одного / до 10% / до 30% / до 60% / больше);
  рядом — те же доли у ответа «как чаще всего» (base_*);
- ход: модели дают состояние и цель G0, она пишет ход. move_parsed — доля ходов, которые читаются по формату,
  act_legal — доля допустимых действий среди написанных, move_legal — доля ходов, где допустимы все действия,
  move_empty — доля пустых ходов. Допустимость проверяется по записи (ltd.offline), без игры.
"""

import argparse
import glob
import json
import math
import random
import sys
import time
from collections import Counter
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ltd import offline, tokens  # noqa: E402

SIZES = {  # слоёв, голов, ширина
    "tiny": (4, 4, 128),
    "3m": (6, 6, 192),
    "10m": (6, 6, 384),
    "50m": (12, 8, 576),
    "100m": (14, 12, 768),
}
PAD = tokens.ID["PAD"]


class Block(nn.Module):
    def __init__(self, width: int, heads: int, dropout: float):
        super().__init__()
        self.heads, self.dropout = heads, dropout
        self.ln1, self.ln2 = nn.LayerNorm(width), nn.LayerNorm(width)
        self.qkv, self.proj = nn.Linear(width, 3 * width), nn.Linear(width, width)
        self.mlp = nn.Sequential(nn.Linear(width, 4 * width), nn.GELU(), nn.Linear(4 * width, width))
        self.drop = nn.Dropout(dropout)

    def forward(self, x):
        b, t, c = x.shape
        q, k, v = self.qkv(self.ln1(x)).view(b, t, 3, self.heads, c // self.heads).permute(2, 0, 3, 1, 4)
        y = F.scaled_dot_product_attention(q, k, v, is_causal=True, dropout_p=self.dropout if self.training else 0.0)
        x = x + self.drop(self.proj(y.transpose(1, 2).reshape(b, t, c)))
        return x + self.drop(self.mlp(self.ln2(x)))


class GPT(nn.Module):
    def __init__(self, vocab: int, block: int, layers: int, heads: int, width: int, dropout: float = 0.1):
        super().__init__()
        self.cfg = {"vocab": vocab, "block": block, "layers": layers, "heads": heads, "width": width, "dropout": dropout}
        self.block = block
        self.tok, self.pos = nn.Embedding(vocab, width), nn.Embedding(block, width)
        self.drop = nn.Dropout(dropout)
        self.blocks = nn.ModuleList(Block(width, heads, dropout) for _ in range(layers))
        self.ln = nn.LayerNorm(width)
        self.head = nn.Linear(width, vocab, bias=False)
        self.head.weight = self.tok.weight
        self.apply(self._init)
        for name, p in self.named_parameters():
            if name.endswith("proj.weight") or name.endswith("mlp.2.weight"):
                nn.init.normal_(p, std=0.02 / math.sqrt(2 * layers))

    @staticmethod
    def _init(m):
        if isinstance(m, (nn.Linear, nn.Embedding)):
            nn.init.normal_(m.weight, std=0.02)
            if getattr(m, "bias", None) is not None:
                nn.init.zeros_(m.bias)

    def forward(self, ids):
        x = self.drop(self.tok(ids) + self.pos(torch.arange(ids.shape[1], device=ids.device)))
        for b in self.blocks:
            x = b(x)
        return self.head(self.ln(x))


def load_games(patterns: list[str]) -> list[dict]:
    games = []
    for pattern in patterns:
        for path in sorted(glob.glob(str(Path(pattern).expanduser()))):
            with open(path, encoding="utf-8") as f:
                games += [json.loads(line) for line in f if line.strip()]
    return [g for g in games if g["pauses"]]


def encode(game: dict, rng: random.Random | None, goal_drop: float, block: int) -> list[int]:
    goals = True if rng is None else [rng.random() >= goal_drop for _ in game["pauses"]]
    toks = tokens.encode(game, goals)
    # партия длиннее окна: при обучении — случайный кусок с начала паузы, при оценке — начало партии
    return tokens.ids(tokens.window(toks, block, rng) if rng is not None else toks[:block])


def batch_of(games: list[dict], rng: random.Random | None, goal_drop: float, block: int, device) -> torch.Tensor:
    seqs = [encode(g, rng, goal_drop, block) for g in games]
    # ширина кратна 128 (+1 на сдвиг): на MPS каждая новая длина входа — новый граф, от разнобоя длин обучение
    # замедлялось в разы за час (final_good 2026-12-07: 23 → 5 тыс. токенов/с)
    width = min(block, -(-(max(map(len, seqs)) - 1) // 128) * 128 + 1)
    out = torch.full((len(seqs), width), PAD, dtype=torch.long)
    for i, s in enumerate(seqs):
        out[i, :len(s)] = torch.tensor(s)
    return out.to(device)


def loss_of(model: GPT, ids: torch.Tensor) -> torch.Tensor:
    logits = model(ids[:, :-1])
    return F.cross_entropy(logits.reshape(-1, logits.shape[-1]), ids[:, 1:].reshape(-1), ignore_index=PAD)


@torch.no_grad()
def generate(model: GPT, prefix: list[str], stop: set[str], limit: int, device, temperature: float = 0.0,
             rng: torch.Generator | None = None) -> list[str]:
    """Дописать токены после `prefix` до одного из `stop` (он входит в ответ) или до `limit` штук."""
    ids = tokens.ids(tokens.window(prefix, model.block - limit))
    out: list[str] = []
    for _ in range(limit):
        # добивка PAD до длины, кратной 64: внимание причинное, ответ на позиции len-1 от неё не зависит
        width = min(model.block, -(-len(ids) // 64) * 64)
        logits = model(torch.tensor([ids + [PAD] * (width - len(ids))], device=device))[0, len(ids) - 1]
        if temperature > 0:
            nxt = int(torch.multinomial(F.softmax(logits / temperature, -1).cpu(), 1, generator=rng))
        else:
            nxt = int(logits.argmax())
        ids.append(nxt)
        out.append(tokens.VOCAB[nxt])
        if out[-1] in stop:
            break
    return out


def pause_prefix(game: dict, i: int, goal: int | None) -> list[str]:
    """Токены партии до хода паузы `i`: прошлые паузы целиком (с целями), состояние этой и ACT."""
    past = tokens.encode({**game, "pauses": game["pauses"][:i]})[:-1]  # без конечного CUT
    return past + tokens.encode_state(game["pauses"][i]["state"], goal)


@torch.no_grad()
def evaluate(model: GPT, val: list[dict], device, block: int, samples: int, seed: int = 0) -> dict:
    model.eval()
    losses = [float(loss_of(model, batch_of(val[i:i + 16], None, 0.0, block, device))) for i in range(0, len(val), 16)]
    rng = random.Random(seed)
    # итог волны и ход меряются только на настоящих партиях; в loss входят все виды последовательностей
    pauses = [(g, i) for g in val if g.get("kind", "game") == "game" for i in range(len(g["pauses"]))]
    rng.shuffle(pauses)
    pauses = pauses[:samples]
    # итог волны: пауза без цели, настоящий ход, модель пишет KILLS n LEAKS n
    exact = bucket = 0
    truth = []
    for g, i in pauses:
        p = g["pauses"][i]
        s, w = p["state"], p["wave"]
        prefix = pause_prefix(g, i, None)
        for a in p["actions"]:
            if a["ok"]:
                prefix += tokens.encode_action(a["a"])
        got = generate(model, prefix + ["GO"], {"GAIN"}, 12, device)
        leaks = -1
        if "LEAKS" in got:
            digits = [t[1:] for t in got[got.index("LEAKS") + 1:] if t[:1] == "D" and t[1:].isdigit()]
            leaks = int("".join(digits)) if digits else -1
        extra = s.get("extra", 0) + sum(n for _, n in w.get("sent", ()))
        want = tokens.goal_of(s["wave"], w["leaks"], extra)
        truth.append((w["leaks"], want))
        exact += leaks == w["leaks"]
        bucket += leaks >= 0 and tokens.goal_of(s["wave"], leaks, extra) == want
    # ход: состояние и цель G0, модель пишет ход
    gen = torch.Generator().manual_seed(seed)
    parsed = legal_moves = empty = acts = legal_acts = 0
    reasons: Counter = Counter()
    for g, i in pauses:
        got = generate(model, pause_prefix(g, i, 0), {"GO"}, 120, device, temperature=0.8, rng=gen)
        try:
            actions = tokens.decode_actions(got)
            if got[-1:] != ["GO"]:
                raise tokens.FormatError("ход не закончен")
        except tokens.FormatError:
            continue
        parsed += 1
        res = offline.check_move(g["pauses"][i]["state"], actions)
        acts += len(res)
        legal_acts += sum(not r for r in res)
        legal_moves += all(not r for r in res)
        empty += not actions
        reasons.update(r for r in res if r)
    n = max(len(pauses), 1)
    model.train()
    if device == "mps":
        torch.mps.empty_cache()
    return {
        "loss": sum(losses) / max(len(losses), 1), "pauses": len(pauses),
        "leaks_exact": exact / n, "leaks_bucket": bucket / n,
        "base_exact": Counter(t[0] for t in truth).most_common(1)[0][1] / n if truth else 0,
        "base_bucket": Counter(t[1] for t in truth).most_common(1)[0][1] / n if truth else 0,
        "move_parsed": parsed / n, "move_legal": legal_moves / n, "move_empty": empty / n,
        "act_legal": legal_acts / max(acts, 1), "acts_per_move": acts / max(parsed, 1),
        "refusals": dict(reasons.most_common(6)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", choices=SIZES, default="10m")
    ap.add_argument("--epochs", type=float, default=8)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--dropout", type=float, default=0.1)
    ap.add_argument("--block", type=int, default=4096)  # партия до волны 24–25 входит целиком, длиннее — режется по паузам (tokens.window)
    ap.add_argument("--goal-drop", type=float, default=0.3)
    ap.add_argument("--eval-every", type=float, default=1.0)  # в эпохах
    ap.add_argument("--eval-samples", type=int, default=300)
    ap.add_argument("--max-minutes", type=float, default=0)  # остановиться по времени (0 — без ограничения)
    ap.add_argument("--max-games", type=int, default=0)  # взять только первые N партий (для кривой «данные — качество»)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    games = load_games(args.data)
    if args.max_games:
        games = games[:args.max_games]
    val = games[19::20]
    train = [g for i, g in enumerate(games) if i % 20 != 19]
    n_tokens = sum(len(tokens.encode(g)) for g in train)
    layers, heads, width = SIZES[args.size]
    model = GPT(len(tokens.VOCAB), args.block, layers, heads, width, args.dropout).to(device)
    params = sum(p.numel() for p in model.parameters())
    steps = max(1, int(args.epochs * len(train) / args.batch))
    every = max(1, int(args.eval_every * len(train) / args.batch))
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    head = (f"устройство {device}; партий {len(train)} + {len(val)} на проверку, токенов {n_tokens / 1e6:.2f} млн; "
            f"модель {args.size}: {params / 1e6:.1f} млн параметров; шагов {steps}")
    print(head, flush=True)
    decay = [p for p in model.parameters() if p.dim() >= 2]
    plain = [p for p in model.parameters() if p.dim() < 2]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.1}, {"params": plain, "weight_decay": 0.0}],
                            lr=args.lr, betas=(0.9, 0.95))
    warmup = min(200, steps // 10 + 1)
    log = (out / "log.jsonl").open("w", encoding="utf-8")
    t0, seen, best, history = time.time(), 0, math.inf, []
    order: list[int] = []
    for step in range(1, steps + 1):
        if len(order) < args.batch:
            order = rng.sample(range(len(train)), len(train))
        picked, order = order[:args.batch], order[args.batch:]
        ids = batch_of([train[i] for i in picked], rng, args.goal_drop, args.block, device)
        lr = args.lr * (step / warmup if step <= warmup else 0.5 * (1 + math.cos(math.pi * (step - warmup) / max(1, steps - warmup))))
        for group in opt.param_groups:
            group["lr"] = lr
        loss = loss_of(model, ids)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        seen += int((ids != PAD).sum())
        timeout = args.max_minutes and time.time() - t0 > args.max_minutes * 60
        if step % 50 == 0:
            print(f"шаг {step}/{steps}, loss {float(loss):.3f}, {seen / (time.time() - t0):.0f} токенов/с", flush=True)
        if step % every == 0 or step == steps or timeout:
            m = evaluate(model, val, device, args.block, args.eval_samples) if val else {"loss": float(loss)}
            m |= {"step": step, "epoch": round(step * args.batch / len(train), 2), "train_loss": float(loss),
                  "minutes": round((time.time() - t0) / 60, 1), "tokens_per_s": round(seen / (time.time() - t0))}
            history.append(m)
            log.write(json.dumps(m, ensure_ascii=False) + "\n")
            log.flush()
            print(json.dumps(m, ensure_ascii=False), flush=True)
            if m["loss"] < best:  # сохраняется лучшая по ошибке на отложенных партиях
                best = m["loss"]
                torch.save({"model": model.state_dict(), "cfg": model.cfg, "size": args.size, "metrics": m}, out / "model.pt")
        if timeout:
            print("остановлено по времени", flush=True)
            break
    good = min(history, key=lambda m: m["loss"])
    lines = [head, f"обучение: {history[-1]['minutes']} мин, {history[-1]['tokens_per_s']} токенов/с",
             f"лучшая точка: эпоха {good['epoch']}, loss на проверке {good['loss']:.3f} (на обучении {good['train_loss']:.3f})"]
    if "leaks_exact" in good:
        lines += [
            f"итог волны, число пропущенных: точно {good['leaks_exact']:.0%} (ответ «как чаще всего»: {good['base_exact']:.0%}), "
            f"ступень {good['leaks_bucket']:.0%} (ответ «как чаще всего»: {good['base_bucket']:.0%}); пауз {good['pauses']}",
            f"ход под цель G0: читается {good['move_parsed']:.0%}, допустимых действий {good['act_legal']:.0%}, "
            f"ходов целиком допустимых {good['move_legal']:.0%}, пустых {good['move_empty']:.0%}, "
            f"действий в ходе {good['acts_per_move']:.1f}; отказы: {good['refusals']}"]
    (out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
