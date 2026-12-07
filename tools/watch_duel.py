#!/usr/bin/env python3
"""Два окна игры рядом: два игрока проходят одну и ту же партию, чтобы сравнить их глазами.

    cd ~/Projects/warcraftsim && .venv/bin/python ~/Projects/legiontd-llm/tools/watch_duel.py \
        [--left random] [--right model] [--speed 5] [--waves 10] [--seed S]

Игрок — random, table или model (модель из --model, по умолчанию runs/final/model.pt, цель --goal 0, с отбором
допустимых действий). У обеих партий одно зерно: пророку выпадают одни и те же юниты. Волны стартуют
одновременно: кто сходил раньше, ждёт второго (игра при этом стоит). Окна открываются там, где их ставит
система, и не забирают фокус; расставить их рядом надо мышью. Какое окно чьё — см. первую строку вывода.
Проигравшая партия остаётся на экране, пока идёт вторая.

Перед запуском лучше остановить сбор корпуса (pkill -f collect.sh; pkill -f "run_bot.py mix"): при загруженном
Маке окна рисуются рывками и скорость ниже заданной.

    --speed N      скорость игры относительно обычной (0 — как можно быстрее)
    --window WxH   размер окна, по умолчанию 800x600
    --zoom D       высота камеры (у игры 1650; 2600 — вся полоса в кадре)
    --plain        не трогать настройки графики (иначе: текстуры высокого качества, отрисовка через OpenGL)
"""

import argparse
import os
import random
import re
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("W3SIM_QUIET", "1")  # окно показано, но фокус и курсор не забирает

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from warcraftsim import paths  # noqa: E402
from warcraftsim.protocol import Camera, CameraZoom  # noqa: E402
from warcraftsim.runtime import wine  # noqa: E402
from warcraftsim.runtime.instance import _set_reg_values  # noqa: E402

from ltd import bots, record  # noqa: E402
from ltd.lane import LANES  # noqa: E402
from ltd.match import start_match  # noqa: E402
from ltd.mega import mega_setup  # noqa: E402
from ltd.sim import legion_game  # noqa: E402

say_lock = threading.Lock()


def say(text: str) -> None:
    with say_lock:
        print(text, flush=True)


def tune_prefix(name: str) -> None:
    """Графика для просмотра: текстуры и OpenGL (под Vulkan текстур нет) — в реестре префикса этой копии игры."""
    wine.ensure_template()
    reg = wine.clone_prefix(name) / "user.reg"
    text = reg.read_text(encoding="latin-1")
    text = _set_reg_values(text, r"Software\\Blizzard Entertainment\\Warcraft III\\Video", {"texquality": 2})
    text = _set_reg_values(text, r"Software\\Wine\\Direct3D", {"csmt": 1})  # ключ должен существовать
    text = re.sub(r'^"renderer"=.*\n', "", text, flags=re.M)
    text = text.replace('"csmt"=dword:00000001\n', '"csmt"=dword:00000001\n"renderer"="gl"\n', 1)
    reg.write_text(text, encoding="latin-1")


def load_model(path: str):
    import torch
    from pretrain import GPT
    device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    ck = torch.load(Path(path).expanduser(), map_location=device)
    c = ck["cfg"]
    model = GPT(c["vocab"], c["block"], c["layers"], c["heads"], c["width"], c["dropout"]).to(device)
    model.load_state_dict(ck["model"])
    model.eval()
    return model, device


def make_bot(kind: str, args, seed: int):
    if kind == "random":
        return bots.RandomBot(random.Random(seed))
    if kind == "table":
        return bots.TableBot(random.Random(seed))
    from play_model import ModelBot
    model, device = load_model(args.model)
    return ModelBot(model, device, None if args.goal < 0 else args.goal, args.temperature, seed)


def follow_camera(game, x: float, y: float, zoom: float) -> None:
    """Камера стоит на полосе: приказ камере дописывается к каждому четвёртому шагу игры."""
    step, n = game.step, [0]

    def with_camera(commands=()):
        n[0] += 1
        extra = [Camera(x, y), CameraZoom(zoom)] if n[0] % 4 == 1 else []
        return step(list(commands) + extra)

    game.step = with_camera


def play(side: str, kind: str, bot, game, args, gate: threading.Barrier, out: dict) -> None:
    try:
        m = start_match(game)
        rec = record.Recorder(m)
        rec.game["bot"] = bot.name
        if hasattr(bot, "rec"):
            bot.rec = rec
        while not m.state.over and len(rec.game["pauses"]) < args.waves:
            bot.pause(m)
            try:
                gate.wait()  # волна стартует в обоих окнах сразу
            except threading.BrokenBarrierError:
                pass  # вторая партия уже кончилась
            rep = rec.play_wave(arena=len(rec.game["pauses"]) + 1 < args.waves)
            if m.stuck:
                say(f"[{side}: {kind}] волна {rep.level}: не закончилась, партия оборвана")
                break
            say(f"[{side}: {kind}] волна {rep.level:2d}: убито {rep.kills:3d}, пропущено {rep.leaks:3d}, "
                f"король {rep.king_hp[1]}, доход {m.state.income}")
        out[side] = rec.game
    except Exception as e:  # noqa: BLE001 — вторая партия должна доиграть
        say(f"[{side}: {kind}] ошибка: {type(e).__name__}: {e}")
    finally:
        gate.abort()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    kinds = ("random", "table", "model")
    ap.add_argument("--left", choices=kinds, default="random")
    ap.add_argument("--right", choices=kinds, default="model")
    ap.add_argument("--model", default=str(ROOT / "runs" / "final" / "model.pt"))
    ap.add_argument("--goal", type=int, default=0)
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--speed", type=float, default=5.0)
    ap.add_argument("--waves", type=int, default=10)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--window", default="800x600")
    ap.add_argument("--zoom", type=float, default=2600.0)
    ap.add_argument("--hold", type=float, default=15.0)  # сколько секунд окна остаются после конца
    ap.add_argument("--plain", action="store_true")
    args = ap.parse_args()
    seed = args.seed or random.randrange(1, 1 << 30)
    size = tuple(int(v) for v in args.window.lower().split("x"))
    sides = {"слева": args.left, "справа": args.right}
    names = {"слева": "duelL", "справа": "duelR"}
    say(f"первое окно — {args.left}, второе — {args.right}; зерно {seed}, скорость ×{args.speed:g}")

    def setup():
        return mega_setup(seed=seed, draw=True, speed=args.speed or None, window=size, health_bars=True,
                          mouse_scroll=False, launch_timeout=90)

    games, threads, out = {}, [], {}
    gate = threading.Barrier(2)
    try:
        for side, kind in sides.items():
            if not args.plain:
                tune_prefix(names[side])
            bot = make_bot(kind, args, seed + len(games))
            g = games[side] = legion_game(setup(), name=names[side], timeout=180)
            x, y = LANES[1].home
            follow_camera(g, x, y, args.zoom)
            threads.append(threading.Thread(target=play, args=(side, kind, bot, g, args, gate, out), daemon=True))
        for t in threads:
            t.start()
            time.sleep(8)  # окна открываются по очереди: первое — левый игрок
        for t in threads:
            t.join()
        for side, kind in sides.items():
            p = out.get(side, {}).get("pauses", [])
            passed = len(p) >= args.waves and not p[-1]["wave"]["over"]
            say(f"итог [{side}: {kind}]: волн {len(p)}, {'прошёл все' if passed else 'не дошёл до конца'}, "
                f"без пропусков {sum(x['wave']['leaks'] == 0 for x in p)}, пропущено {sum(x['wave']['leaks'] for x in p)}")
        time.sleep(args.hold)
    except KeyboardInterrupt:
        pass
    finally:
        for g in games.values():
            g.close()
        setup().ensure_map().unlink(missing_ok=True)  # карта с зерном нужна на один показ
    return 0


if __name__ == "__main__":
    sys.exit(main())
