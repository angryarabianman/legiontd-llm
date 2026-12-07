"""Боты для сбора данных: случайный, по таблице «тип атаки против типа брони» и перебор.

    bot = RandomBot(random.Random(1))        # или TableBot(...)
    rec = Recorder(m)
    while not m.state.over:
        bot.pause(m)                         # ходы одной паузы между волнами
        rec.play_wave()

Общее для всех:

- `legal(m)` — все ходы, допустимые прямо сейчас, в виде действий записи (["build", код, столбец, ряд], ...).
  Нужен ботам и как страховка при игре модели.
- `do(m, действие)` — выполнить действие. Все боты ходят только через него: тогда партию можно повторить
  по записи шаг в шаг (на этом стоит перебор).
- Правило режима -pr (не больше `m.left(код)` штук каждого из шести юнитов за паузу) боты соблюдают сами:
  когда юниты кончились, золото идёт в улучшения и экономику.

Перебор (`search_game`): на каждую паузу несколько ботов-кандидатов делают ход из одного и того же состояния,
каждый — в своей копии игры; ход с лучшим итогом волны идёт в партию. Сохранения в игре нет, поэтому состояние
получается повтором: копия запускается с тем же зерном случайности и проигрывает уже выбранные ходы.
"""

from __future__ import annotations

import math
import random
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Sequence

from warcraftsim.protocol import UnitFlags

from .match import BARRACKS, DATA, ECON, LAST_SECONDS, UNITS, Match, Result, start_match
from .record import Recorder, apply, snapshot

WAVES: dict[int, dict] = {w["level"]: w for w in DATA["waves"]}
# Наёмники простых казарм: запас — 3 штуки каждого, пополняется со временем (отказ "rejected" — кончился).
# Наёмников вторых казарм (h05D) в одиночной партии игра не продаёт (проверено на волнах 1, 11, 21; причина
# не выяснена), поэтому в допустимые ходы они не входят. Улучшение короля — не чаще раза каждого вида подряд
# (в игре это перезарядка покупки около секунды, а не лимит; ждать её бот пока не умеет).
MERCS: tuple[str, ...] = tuple(c for c in DATA["mercenaries"] if UNITS[c]["shop"] == BARRACKS)
KING_UPS: tuple[str, ...] = tuple(ECON["king_upgrades"])

# Множитель урона: тип атаки -> тип брони (war3mapMisc.txt карты Mega 3.43d7, строки DamageBonus*).
# Броня "normal" — в игре «укреплённая» (у крипов волн 6, 11, 17, 22, 28, 30), "none" — без брони.
_ARMORS = ("small", "medium", "large", "fort", "normal", "hero", "divine", "none")
DAMAGE: dict[str, dict[str, float]] = {attack: dict(zip(_ARMORS, row)) for attack, row in {
    "magic": (1.10, 0.80, 1.20, 0.70, 0.70, 1.00, 1.00, 1.00),
    "normal": (0.90, 1.20, 0.90, 0.80, 0.80, 1.00, 1.00, 1.00),
    "pierce": (1.30, 0.90, 0.80, 0.70, 0.70, 1.00, 1.00, 1.00),
    "siege": (0.90, 0.90, 0.90, 1.25, 1.25, 1.00, 1.00, 1.00),
    "chaos": (1.00,) * 8,
}.items()}
ARMOR_FACTOR = 0.06  # снижение урона за единицу брони (постоянная игры)
MELEE_RANGE = 200


def bonus(attack: str, armor: str) -> float:
    return DAMAGE.get(attack, {}).get(armor, 1.0)


# --- допустимые ходы и их выполнение


def econ_reason(m: Match, action: Sequence) -> str:
    """Причина, по которой действие экономики сейчас невозможно, или ""."""
    name = action[0]
    if m.state.over:
        return "over"
    if name == "worker":
        w = ECON["worker"]
        if m.workers() + m.pending_workers >= w["max"]:
            return "max"
        return m._afford(w["gold"], 0, w["food"])
    if name == "research":
        r, cost = ECON["research"].get(action[1]), None
        if r is None:
            return "bad_code"
        cost = m.research_cost(action[1])
        first = ECON["research"]["lumber_1"]
        if cost is None or (action[1] == "lumber_2" and m.research_levels.get(first["code"], 0) < first["levels"]):
            return "max"
        if r["code"] in m.researching:
            return "busy"
        return m._afford(*cost)
    if name == "king":
        k = ECON["king_upgrades"].get(action[1])
        if k is None:
            return "bad_code"
        return "busy" if m.busy(k["at"]) else m._afford(0, k["lumber"])
    if name == "merc":
        u = UNITS.get(action[1])
        if u is None or u.get("kind") != "mercenary":
            return "bad_code"
        return m._afford(u["gold"], u["lumber"])
    return "bad_code"


def free_cells(m: Match) -> list[tuple[int, int]]:
    return [cell for cell in m.lane.cells() if m.free(*cell)]


def legal(m: Match, sells: bool = True) -> list[list]:
    """Все действия, которые игра сейчас примет."""
    out: list[list] = []
    if m.can_act():
        fighters = m.fighters()
        cells = None
        for code in m.rolled():
            u = UNITS[code]
            if m.left(code) <= 0 or m._afford(u["gold"], food=u["food"]):
                continue
            if u["attach"]:
                out += [["build", code, c, r] for (c, r), (uid, _) in fighters.items() if uid not in m.infected]
            else:
                cells = free_cells(m) if cells is None else cells
                out += [["build", code, c, r] for c, r in cells]
        hurry = 0 < m.state.next_wave_in <= LAST_SECONDS + 7  # достроиться до конца паузы боец уже не успеет
        for (c, r), (uid, code) in fighters.items():
            if hurry and m.unit(uid).flags & UnitFlags.CONSTRUCTING:
                continue
            cur = UNITS[code]
            out += [["upgrade", c, r, up] for up in cur["upgrades"]
                    if not m._afford(UNITS[up]["gold"], food=UNITS[up]["food"] - cur["food"])]
            if sells:
                out.append(["sell", c, r])
    econ = [["worker"], *(["research", k] for k in ECON["research"]), *(["king", k] for k in KING_UPS),
            *(["merc", k] for k in MERCS)]
    return out + [a for a in econ if not econ_reason(m, a)]


def _wait_built(m: Match, cell: tuple[int, int]) -> None:
    """Дождаться конца стройки бойца в клетке: улучшать, продавать и ставить насадку можно только на готового."""
    for _ in range(int(8 / m.dt)):
        f = m.fighters().get(cell)
        if f is None or not m.can_act() or not m.unit(f[0]).flags & UnitFlags.CONSTRUCTING:
            return
        m.step()


def do(m: Match, action: Sequence) -> Result:
    """Выполнить действие записи; если оно относится к бойцу, который ещё строится, сначала дождаться его."""
    name = action[0]
    if name in ("upgrade", "sell") and len(action) >= 3:
        _wait_built(m, (action[1], action[2]))
    elif name == "build" and len(action) == 4 and UNITS.get(action[1], {}).get("attach"):
        _wait_built(m, (action[2], action[3]))
    return apply(m, action)


# --- боты


class Bot:
    name = "bot"

    def pause(self, m: Match) -> None:
        """Сделать ходы одной паузы между волнами."""
        raise NotImplementedError


class RandomBot(Bot):
    """Любые допустимые ходы. У каждого бота свой «характер» (как охотно он строит, улучшает, продаёт,
    вкладывается в экономику и как рано останавливается), чтобы партии получались разными."""

    name = "random"
    KINDS = ("build", "upgrade", "sell", "worker", "research", "king", "merc")

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        r = self.rng
        self.weights = {"build": r.uniform(2, 8), "upgrade": r.uniform(0.5, 6), "sell": r.uniform(0, 0.3),
                        "worker": r.uniform(0.2, 3), "research": r.uniform(0.2, 2), "king": r.uniform(0, 1.5),
                        "merc": r.uniform(0, 1.5)}
        self.stop = r.uniform(0.01, 0.12)  # вероятность закончить паузу перед очередным ходом
        self.compact = r.random() < 0.5  # ставить бойцов кучно вокруг своей точки, а не по всему полю
        self.anchor = (r.randint(1, 7), r.randint(2, 11))

    def _pick(self, moves: list[list]) -> list:
        r = self.rng
        kinds = sorted({a[0] for a in moves})
        kind = r.choices(kinds, [self.weights[k] for k in kinds])[0]
        options = [a for a in moves if a[0] == kind]
        if kind == "build":  # сначала юнит, потом клетка: иначе выбор юнита зависел бы от числа свободных клеток
            code = r.choice(sorted({a[1] for a in options}))
            options = [a for a in options if a[1] == code]
            if self.compact and not UNITS[code]["attach"]:
                ac, ar = self.anchor
                near = sorted(options, key=lambda a: (abs(a[2] - ac) + abs(a[3] - ar), a[2], a[3]))
                options = near[:6]
        return r.choice(options)

    def pause(self, m: Match) -> None:
        for _ in range(40):
            if self.rng.random() < self.stop:
                return
            moves = legal(m)
            if not moves:
                return
            do(m, self._pick(moves))


def creep(level: int) -> dict:
    return UNITS[WAVES[min(max(level, 1), max(WAVES))]["creep"]]


def unit_power(code: str, level: int) -> tuple[float, float]:
    """(урон в секунду по крипам волны, запас здоровья против их атаки) — без способностей."""
    u, c = UNITS[code], creep(level)
    dps = sum(u["damage"]) / 2 / max(u["cooldown"], 0.1) * bonus(u["attack_type"], c["armor_type"])
    ehp = u["hp"] * (1 + ARMOR_FACTOR * max(u["armor"], 0)) / bonus(c["attack_type"], u["armor_type"])
    return dps, ehp


def wave_power(level: int, extra: int = 0) -> float:
    w, c = WAVES[min(max(level, 1), max(WAVES))], creep(level)
    n = w["count"] + extra
    return math.sqrt(n * sum(c["damage"]) / 2 / max(c["cooldown"], 0.1) * n * c["hp"] * (1 + ARMOR_FACTOR * c["armor"]))


def army_power(codes: Sequence[str], level: int) -> float:
    """Сила армии против волны: sqrt(суммарный урон в секунду × суммарный запас здоровья)."""
    pairs = [unit_power(c, level) for c in codes]
    return math.sqrt(sum(d for d, _ in pairs) * sum(h for _, h in pairs))


class TableBot(Bot):
    """Покупает то, что по таблице «атака против брони» лучше всего подходит к ближайшим волнам.

    Каждый ход — постройка или улучшение с наибольшим приростом силы армии на единицу золота; сила считается
    против следующей волны и, с убывающим весом, двух после неё. Армия растёт, пока её сила не достигнет
    `margin` × сила волны; остальное золото идёт в экономику (рабочие, добыча, доход). Ближний бой ставится
    в передние ряды, стрелки — за ним.

    `margin` — запас прочности (1,0 — примерно равные силы по грубой оценке без способностей), `greed` — сколько
    рабочих нанимать до армии, `noise` — случайный разброс оценок (для разнообразия ходов).
    """

    name = "table"
    COLS = (4, 3, 5, 2, 6, 1, 7, 0, 8)
    AHEAD = (1.0, 0.5, 0.25)  # веса следующей волны и двух после неё
    _mercs = tuple(sorted(MERCS, key=lambda c: -UNITS[c]["lumber"]))  # сначала дорогие: меньше приказов

    def __init__(self, rng: random.Random | None = None, margin: float = 1.5, greed: int = 2, noise: float = 0.0,
                 front: int = 5):
        self.rng = rng or random.Random()
        self.margin, self.greed, self.noise, self.front = margin, greed, noise, front

    # оценки

    def _power(self, codes: Sequence[str], level: int) -> float:
        return sum(w * army_power(codes, level + i) for i, w in enumerate(self.AHEAD)) / sum(self.AHEAD)

    def _cell(self, m: Match, code: str) -> tuple[int, int] | None:
        melee = UNITS[code]["range"] <= MELEE_RANGE
        rows = [self.front, self.front + 1, self.front - 1] if melee else []
        rows += [r for r in range(self.front + 2, m.lane.rows)] + [r for r in range(self.front + 1, -1, -1)]
        for row in dict.fromkeys(r for r in rows if 0 <= r < m.lane.rows):
            for col in self.COLS:
                if m.free(col, row):
                    return col, row
        return None

    def _army_move(self, m: Match, level: int) -> list | None:
        """Лучший по приросту силы на золото ход с бойцами или None."""
        fighters = m.fighters()
        army = [code for _, code in fighters.values()]
        base = self._power(army, level)
        best, best_score = None, 0.0
        options: list[tuple[list, list[str], int]] = []  # (действие, армия после него, цена)
        for code in m.rolled():
            u = UNITS[code]
            if m.left(code) <= 0 or m._afford(u["gold"], food=u["food"]):
                continue
            if u["attach"]:  # насадка: на самого дорогого бойца без неё; в оценке — как прибавка здоровья
                hosts = [(UNITS[c]["value"], cell) for cell, (uid, c) in fighters.items() if uid not in m.infected]
                if hosts:
                    options.append((["build", code, *max(hosts)[1]], army + [code], u["gold"]))
            else:
                cell = self._cell(m, code)
                if cell:
                    options.append((["build", code, *cell], army + [code], u["gold"]))
        for (col, row), (_, code) in fighters.items():
            cur = UNITS[code]
            for up in cur["upgrades"]:
                if UNITS[up]["value"] <= cur["value"]:
                    continue  # кольца «смена формы» не трогаем
                if not m._afford(UNITS[up]["gold"], food=UNITS[up]["food"] - cur["food"]):
                    after = list(army)
                    after[after.index(code)] = up
                    options.append((["upgrade", col, row, up], after, UNITS[up]["gold"]))
        for action, after, gold in options:
            score = (self._power(after, level) - base) / max(gold, 1)
            if self.noise:
                score *= math.exp(self.rng.gauss(0, self.noise))
            if score > best_score:
                best, best_score = action, score
        return best

    # экономика

    def _food(self, m: Match) -> None:
        if m.food_left < 7 and not econ_reason(m, ["research", "food"]):
            do(m, ["research", "food"])

    def _workers(self, m: Match, want: int) -> None:
        while m.workers() + m.pending_workers < want and not econ_reason(m, ["worker"]):
            if not do(m, ["worker"]):
                break

    def _spare(self, m: Match) -> None:
        """Свободное золото и дерево — в экономику."""
        self._workers(m, ECON["worker"]["max"])
        self._food(m)
        if m.workers() + m.pending_workers >= 4:
            for name in ("lumber_1", "lumber_2"):
                if not econ_reason(m, ["research", name]):
                    do(m, ["research", name])
        # Остальное дерево — в доход: улучшения короля (3 дохода за 80 дерева, только при свободной ратуше) и
        # наёмники (около 1 дохода за 20 дерева; запас каждого в лавке ограничен, отказ — «кончился»).
        reserve = ECON["research"]["food"]["lumber"][0] + 20  # дерево на следующий предел еды не тратим
        dead: set[str] = set()
        for i in range(16):
            budget = m.lumber - reserve
            kings = [["king", k] for k in KING_UPS if k not in dead and ECON["king_upgrades"][k]["lumber"] <= budget
                     and not econ_reason(m, ["king", k])]
            mercs = [["merc", c] for c in self._mercs if c not in dead and UNITS[c]["lumber"] <= budget
                     and not econ_reason(m, ["merc", c])]
            options = ([self.rng.choice(kings)] if kings else []) + mercs[:1]
            if not options:
                break
            action = options[i % len(options)]
            if not do(m, action):
                dead.add(action[1])

    def _army(self, m: Match, level: int, target: float) -> None:
        for _ in range(40):
            if not m.can_act():
                break
            army = [code for _, code in m.fighters().values()]
            if army and army_power(army, level) >= target:
                break
            move = self._army_move(m, level)
            if move is None or not do(m, move):
                break
            self._food(m)

    def pause(self, m: Match) -> None:
        level = m.state.level + 1
        target = self.margin * wave_power(level)
        self._food(m)
        self._workers(m, min(ECON["worker"]["max"], self.greed + level // 2))
        self._army(m, level, target)
        self._spare(m)
        self._army(m, level, math.inf)  # золото, которое не взяла экономика, — тоже в армию


# --- партия и перебор


def stalled(m: Match) -> bool:
    """Волна или арена после неё не кончилась за отведённое время (`Match.stuck`): играть дальше нельзя."""
    return bool(m.stuck) and not m.state.over


def play(m: Match, bot: Bot, max_waves: int = 99, on_wave: Callable | None = None) -> dict:
    """Сыграть партию ботом от текущего состояния до конца; вернуть запись (ltd.record).

    Арена после волн 10 и 20 проходится, только если партия идёт дальше. Если она не кончилась, партия
    обрывается после этой волны (в записи "stalled": номер волны, победителя нет); если зависла сама волна —
    перед ней.
    """
    rec = Recorder(m)
    rec.game["bot"] = bot.name
    while not m.state.over and len(rec.game["pauses"]) < max_waves:
        bot.pause(m)
        rep = rec.play_wave(arena=len(rec.game["pauses"]) + 1 < max_waves)
        if stalled(m):
            if m.stuck == "wave":
                rec.game["pauses"].pop()
            rec.game["stalled"], rec.game["winner"] = rep.level, None
            break
        if on_wave:
            on_wave(m, rep)
    return rec.game


def wave_score(pause: dict, after: dict | None) -> tuple:
    """Оценка хода по итогу волны: чем больше, тем лучше. Сначала — не проиграть и не пропустить крипов,
    потом здоровье короля (шагом 250), потом состояние экономики и армии после волны."""
    w = pause["wave"]
    if after is None:
        return (0 if w["over"] else 1, -w["leaks"], w["king"][1] // 250, 0)
    worth = (after["gold"] + sum(UNITS[c]["value"] for _, _, c, _ in after["board"]) + 60 * after["workers"]
             + 25 * after["income"] + 80 * after["lumber_level"] + after["lumber"] // 2)
    return (0 if w["over"] else 1, -w["leaks"], w["king"][1] // 250, worth)


def default_candidates(rng: random.Random) -> list[Bot]:
    """Кандидаты перебора на одну паузу: табличный бот с разным запасом прочности и один случайный."""
    seed = rng.randrange(1 << 30)
    return [TableBot(random.Random(seed), margin=1.0, greed=3),
            TableBot(random.Random(seed + 1), margin=1.6, greed=2),
            TableBot(random.Random(seed + 2), margin=2.5, greed=1, noise=0.3),
            TableBot(random.Random(seed + 3), margin=rng.uniform(0.8, 3.0), greed=rng.randint(1, 4), noise=0.6,
                     front=rng.randint(3, 8))]


def search_game(new_game: Callable[[str], object], names: Sequence[str], rng: random.Random | None = None,
                candidates: Callable[[random.Random], list[Bot]] = default_candidates, max_waves: int = 31,
                on_wave: Callable | None = None) -> dict:
    """Партия перебором. `new_game(имя)` запускает копию игры (ltd.sim.legion_game) — каждый раз с одним и тем же
    зерном (`mega_setup(seed=...)`); `names` — имена копий, по одной на кандидата (сколько имён, столько
    кандидатов идут одновременно).

    Повтор партии не точен: с одним зерном выпадают те же юниты, и те же ходы дают то же поле, но бой идёт чуть
    иначе, так что золото и здоровье короля у копий расходятся (а ход, на который в копии не хватило золота,
    получает отказ). Поэтому запись партии берётся целиком из копии-победителя: это настоящая сыгранная партия,
    в которой состояние, ходы и итоги согласованы. Копия, проигравшая во время повтора, в выборе не участвует.

    Итоги прошлых волн в записи — из повтора в копии-победителе, а не из первого прогона, по которому ход
    выбирали: бой шумный, и та же расстановка при повторе может пропустить больше или меньше крипов.

    В каждой паузе записи поле "alts" хранит всех кандидатов этой паузы — их состояние перед ходом, ходы, итог
    волны и оценку (пригодится для пар «лучше / хуже»), "pick" — номер выбранного.
    """
    rng = rng or random.Random()
    chosen: list[list] = []  # выбранные ходы по паузам: только принятые игрой действия

    def trial(args) -> tuple[dict, dict | None] | None:
        name, bot = args
        with new_game(name) as g:
            m = start_match(g)
            rec = Recorder(m)
            for actions in chosen:
                for a in actions:
                    do(m, a)
                if rec.play_wave().over or stalled(m):
                    return None
            bot.pause(m)
            rec.play_wave(arena=len(chosen) + 1 < max_waves)
            if m.stuck == "wave":
                return None
            return rec.game, None if m.state.over or m.stuck else snapshot(m)

    game: dict | None = None
    with ThreadPoolExecutor(len(names)) as pool:
        for _ in range(max_waves):
            bots = candidates(rng)[:len(names)]
            results = list(pool.map(trial, zip(names, bots)))
            alive = [i for i, r in enumerate(results) if r is not None]
            if not alive:
                break  # все копии проиграли на повторе: партия кончается на прошлой волне
            scores = {i: wave_score(results[i][0]["pauses"][-1], results[i][1]) for i in alive}
            pick = max(alive, key=lambda i: scores[i])
            alts = [{"bot": f"{bots[i].name}:{getattr(bots[i], 'margin', 0):.2f}", "state": p["state"],
                     "actions": p["actions"], "wave": p["wave"], "score": list(scores[i])}
                    for i in alive for p in [results[i][0]["pauses"][-1]]]
            best, after = results[pick]
            history = [x for x in (game["pauses"] if game else [])]
            # прошлые паузы — из копии-победителя (её собственный повтор), пометки перебора — из прежней записи
            pauses = [p | {k: h[k] for k in ("alts", "pick")} for p, h in zip(best["pauses"], history)]
            pauses.append(best["pauses"][-1] | {"alts": alts, "pick": alive.index(pick)})
            game = best | {"pauses": pauses, "bot": "search"}
            chosen.append([a["a"] for a in pauses[-1]["actions"] if a["ok"]])
            if on_wave:
                on_wave(game, alts, alive.index(pick))
            if after is None:
                break
    return game or {"map": DATA["map"], "mode": "pr", "pauses": [], "winner": None, "seconds": 0.0, "bot": "search"}
