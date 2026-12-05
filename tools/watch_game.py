"""Показать партию Legion TD в окне игры на обычной скорости.

    ~/Projects/warcraftsim/.venv/bin/python tools/watch_game.py [секунд игры] [скорость]

Агент выбирает расу Mech, ставит 12 Peewee и ждёт волны. Камера стоит на полосе игрока.

Опыты с графикой (переменные окружения; действуют на префикс экземпляра `watch`):
    LTD_TEXQ=2        качество текстур игры (0 — как для обучения, 2 — высокое)
    LTD_RENDERER=gl   отрисовщик Direct3D в Wine: gl или vulkan
"""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ltd.sim import LegionSetup, legion_game  # noqa: E402
from warcraftsim.protocol import Build, Camera, ImmediateOrder, fourcc, rawcode  # noqa: E402

ME = 1
seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 220
speed = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
STEP = 0.25
setup = LegionSetup(step_seconds=STEP, speed=speed, launch_timeout=90, draw=True, fog=False, health_bars=True,
                    mouse_scroll=False)


def tune_prefix() -> None:
    from warcraftsim import paths
    from warcraftsim.runtime.instance import _set_reg_values
    reg = paths.RUNTIME_DIR / "instances" / "watch" / "prefix" / "user.reg"
    if not reg.exists():
        return
    text = reg.read_text(encoding="latin-1")
    if os.environ.get("LTD_TEXQ"):
        text = _set_reg_values(text, r"Software\\Blizzard Entertainment\\Warcraft III\\Video",
                               {"texquality": int(os.environ["LTD_TEXQ"])})
    if os.environ.get("LTD_RENDERER"):
        text = _set_reg_values(text, r"Software\\Wine\\Direct3D", {"csmt": 1})  # ключ должен существовать
        text = re.sub(r'^"renderer"=.*\n', "", text, flags=re.M)
        text = text.replace('"csmt"=dword:00000001\n', f'"csmt"=dword:00000001\n"renderer"="{os.environ["LTD_RENDERER"]}"\n', 1)
    reg.write_text(text, encoding="latin-1")


tune_prefix()
with legion_game(setup, name="watch") as g:
    obs = g.start()
    n = 0
    for i in range(int(seconds / STEP)):
        cmds = [Camera(-5504, 1000)] if i % 4 == 0 else []
        mine = [u for u in obs.units if u.owner == ME]
        picker = [u for u in mine if rawcode(u.type_id) == "e000"]
        builder = [u for u in mine if rawcode(u.type_id) == "u000"]
        gold = obs.players[ME].gold if ME in obs.players else 0
        if picker and gold > 0 and i % 8 == 0:
            cmds.append(ImmediateOrder(picker[0].id, fourcc("u000")))
            print(f"t={obs.game_ms / 1000:.0f}s: выбираю расу Mech", flush=True)
        if builder and gold >= 25 and n < 12 and i % 8 == 0:
            x, y = -5504 + 128 * (n % 6 - 2), 1280 - 128 * (n // 6)
            n += 1
            cmds.append(Build(builder[0].id, "h00M", x, y))
            print(f"t={obs.game_ms / 1000:.0f}s: ставлю Peewee в ({x}, {y}), золото {gold}", flush=True)
        obs = g.step(cmds)
        if i % 40 == 39:
            creeps = sum(1 for u in obs.units if u.owner == 10 and u.hp > 0)
            print(f"t={obs.game_ms / 1000:.0f}s золото={gold} крипов={creeps}", flush=True)
