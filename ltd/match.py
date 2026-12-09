"""Партия Legion TD Mega за пророка: состояние и действия с проверкой результата.

`Match` оборачивает запущенную игру (ltd.sim.legion_game с ltd.mega.mega_setup) и даёт:

- состояние, которого нет в наблюдении обвязки: номер волны, идёт ли она, секунды до следующей,
  доход, выпавшие юниты, пропущенные крипы, конец партии (события блока ltd.mega.STATE_JASS);
- действия: построить, улучшить, продать бойца; нанять рабочего; поднять предел еды; улучшить добычу;
  улучшить короля; купить наёмника. Каждое проверяется до приказа (клетка, золото, дерево, еда,
  фаза партии) и после него, и возвращает `Result` с причиной отказа.

Правила карты, на которые опирается код, проверены в игре 2026-12-06 (docs/mechanics.md).
"""

from __future__ import annotations

import functools
import json
from dataclasses import dataclass, field
from pathlib import Path

from warcraftsim.protocol import (Build, EventKind, ImmediateOrder, Observation, SetResources, UnitFlags, fourcc,
                                  rawcode)

from .lane import CELL, LANES, PROPHET, Lane
from .mega import EV_ECON, EV_LEAKS, EV_LEVEL, EV_MERCS, EV_ROLL, EV_WINNER, LAB_BOX

DATA = json.loads((Path(__file__).parent / "data" / "mega.json").read_text(encoding="utf-8"))
UNITS: dict[str, dict] = DATA["units"]
ECON: dict = DATA["economy"]

SELL_ORDER = 852490  # «ancestralspirit»: базовый приказ способности Sell (A008)
TOWN, FARM, BARRACKS, ADV_BARRACKS, WORKER, KING = "h023", "h024", "n011", "h05D", "e003", "h00K"
# Служебный юнит игрока, который карта держит только между волнами: он — требование (Requires) для постройки,
# улучшения и продажи бойцов. С началом волны карта заменяет его на u00D.
BUILD_PERMIT = "u004"
ARENA_AFTER = (10, 20)  # после этих волн карта проводит арену (в скрипте: nv == 10 or nv == 20)
LAST_SECONDS = 2  # за столько секунд до волны ходы с бойцами уже не начинаем: строитель может не успеть дойти


@dataclass(frozen=True)
class Result:
    ok: bool
    # "" при успехе. Отказы до приказа: "over" (партия кончилась), "wave" (идёт волна), "bad_cell",
    # "occupied", "empty" (в клетке нет бойца), "constructing" (боец ещё строится: 5 с), "infected" (на бойце
    # уже есть насадка), "not_rolled", "used_up" (в режиме -pr юнит на этот раунд уже построен положенное число раз), "bad_upgrade", "bad_code", "no_gold",
    # "no_lumber", "no_food", "max" (достигнут предел), "busy" (здание занято: ратуша не продаёт улучшения
    # короля, пока обучает или исследует; одно исследование нельзя заказать дважды подряд). После приказа: "rejected" (игра не приняла приказ
    # по неизвестной причине), "timeout", "misplaced" (здание встало не в ту клетку).
    reason: str = ""
    unit: int = 0  # id бойца, с которым выполнено действие
    gold: int = 0  # на сколько изменилось золото
    lumber: int = 0

    def __bool__(self) -> bool:
        return self.ok


@dataclass
class State:
    level: int = 0  # номер последней начавшейся волны (0 — до первой)
    in_wave: bool = False
    next_wave_in: int = 0  # секунд до следующей волны (0, пока таймер не запущен или идёт волна)
    over: bool = False
    winner: int | None = None  # игрок-король победившей команды: 8 (наша) или 9
    income: int = 0
    value: int = 0  # стоимость построенных бойцов по счёту карты
    leaks: int = 0  # пропущено крипов за партию
    kills: int = 0
    rolled: dict[int, str | None] = field(default_factory=dict)  # уровень 1–6 -> код выпавшего юнита
    left: dict[int, int] = field(default_factory=dict)  # уровень 1–6 -> сколько его ещё можно построить (999 — сколько угодно)
    sent: dict[int, list] = field(default_factory=dict)  # волна -> [[код наёмника, сколько вышло с волной], ...]


@dataclass(frozen=True)
class WaveReport:
    level: int
    seconds: float  # сколько длилась волна
    leaks: int  # пропущено крипов за эту волну
    kills: int
    gold: int  # изменение золота от начала волны до её конца (награды и доход)
    king_hp: tuple[int, int]  # здоровье своего короля до и после
    over: bool
    sent: tuple = ()  # наёмники, вышедшие на игрока вместе с волной: ((код, сколько), ...); см. mega_setup(mercs=...)


def _logged(name: str):
    """Записывать вызов действия и его итог в `Match.log`: (имя, аргументы, Result)."""
    def wrap(fn):
        @functools.wraps(fn)
        def run(self, *args, **kw):
            res = fn(self, *args, **kw)
            self.log.append((name, args, res))
            return res
        return run
    return wrap


class Match:
    def __init__(self, game, obs: Observation, player: int = 1, lane: Lane | None = None, king_owner: int = 8):
        self.game = game
        self.player = player
        self.lane = lane or LANES[player]
        self.king_owner = king_owner
        self.dt = game.setup.step_seconds
        self.state = State()
        self.builder = 0
        self.research_levels: dict[str, int] = {}  # код исследования -> сколько уровней заказано
        self.pending_workers = 0  # заказано, но ещё не обучено
        self.queue: dict[int, int] = {}  # id здания -> сколько заказов (обучение, исследования) ещё не готово
        self.researching: set[str] = set()  # коды исследований, которые сейчас в очереди
        self.infected: set[int] = set()  # id бойцов с насадкой (Parasite)
        self.log: list[tuple[str, tuple, Result]] = []  # все вызванные действия по порядку (см. ltd/record.py)
        self._last_units: dict[int, object] = {}
        self._absorb(obs)

    # --- шаги и состояние

    def _absorb(self, obs: Observation) -> None:
        self.obs = obs
        s = self.state
        for e in obs.events:
            if e.kind == EV_LEVEL:
                s.level, s.in_wave, s.over, s.next_wave_in = e.a, bool(e.b & 1), bool(e.b & 2), e.c
            elif e.kind == EV_ECON and e.a == self.player:
                s.income, s.value = e.b, e.c
            elif e.kind == EV_ROLL:
                s.rolled[e.a] = rawcode(e.b) if e.b else None
                s.left[e.a] = e.c
            elif e.kind == EV_WINNER:
                s.over, s.winner = True, e.a
            elif e.kind == EV_LEAKS and e.a == self.player:
                s.leaks, s.kills = e.b, e.c
            elif e.kind == EV_MERCS:
                s.sent.setdefault(e.a, []).append([rawcode(e.b), e.c])
            elif e.kind == EventKind.TRAIN_FINISH and e.a in self.queue:
                self.queue[e.a] = max(0, self.queue[e.a] - 1)
                if rawcode(e.c) == WORKER:
                    self.pending_workers = max(0, self.pending_workers - 1)
            elif e.kind == EventKind.RESEARCH_FINISH and e.a in self.queue:
                self.queue[e.a] = max(0, self.queue[e.a] - 1)
                self.researching.discard(rawcode(e.b))
        if obs.game_over:
            s.over = True

    def step(self, commands=()) -> Observation:
        """Один шаг игры. После конца партии игра не шагает: возвращается последнее наблюдение."""
        if self.state.over:
            return self.obs
        self._absorb(self.game.step(list(commands)))
        return self.obs

    def run(self, seconds: float, commands=()) -> Observation:
        self.step(commands)
        for _ in range(max(0, round(seconds / self.dt) - 1)):
            self.step()
        return self.obs

    @property
    def me(self):
        return self.obs.players[self.player]

    @property
    def gold(self) -> int:
        return self.me.gold

    @property
    def lumber(self) -> int:
        return self.me.lumber

    @property
    def food_left(self) -> int:
        return self.me.food_cap - self.me.food_used

    @property
    def seconds(self) -> float:
        return self.obs.game_ms / 1000

    def unit(self, uid: int):
        return next((u for u in self.obs.units if u.id == uid), None)

    def own(self, code: str) -> list:
        return [u for u in self.obs.units if u.owner == self.player and rawcode(u.type_id) == code
                and not u.flags & UnitFlags.DEAD]

    def king_hp(self) -> int:
        king = next((u for u in self.obs.units if u.owner == self.king_owner and rawcode(u.type_id) == KING), None)
        return king.hp if king else 0

    def rolled(self) -> tuple[str, ...]:
        """Шесть юнитов, выпавших пророку, по уровням (пусто, пока карта их не выдала)."""
        codes = tuple(self.state.rolled.get(t) for t in range(1, 7))
        return codes if all(codes) else ()

    def left(self, code: str) -> int:
        """Сколько раз ещё можно построить выпавшего юнита: 999 — без ограничения (режим -ph); в режиме -pr —
        остаток на этот раунд (каждого юнита дают (волна / 10) + 1 штук). 0 — юнит не выпал или кончился."""
        return next((self.state.left.get(t, 0) for t, c in self.state.rolled.items() if c == code), 0)

    def ready(self) -> bool:
        return bool(self.builder and self.unit(self.builder) and self.rolled())

    def wait_ready(self, seconds: float = 60.0) -> None:
        """Шагать, пока карта не выдаст пророка и его юниты и не запустит отсчёт до первой волны (около 20-й секунды)."""
        for _ in range(int(seconds / self.dt) + 1):
            prophet = self.own(PROPHET)
            if prophet:
                self.builder = prophet[0].id
                if self.rolled() and self.state.next_wave_in > 0:
                    return
            self.step()
        raise TimeoutError(f"пророк не появился за {seconds} с игры")

    # --- бойцы на поле

    def fighters(self) -> dict[tuple[int, int], tuple[int, str]]:
        """Клетка -> (id, код) своего бойца."""
        out = {}
        for u in self.obs.units:
            if u.owner != self.player or u.flags & UnitFlags.DEAD:
                continue
            code = rawcode(u.type_id)
            if UNITS.get(code, {}).get("kind") != "fighter" or UNITS[code]["attach"]:
                continue  # насадка стоит в той же точке, что и боец под ней, пока строится
            cell = self.lane.cell_of(u.x, u.y)
            if cell is not None and (u.x, u.y) == self.lane.center(*cell):
                out[cell] = (u.id, code)
        return out

    def free(self, col: int, row: int) -> bool:
        if (col, row) not in self.lane:
            return False
        x, y = self.lane.center(col, row)
        return not any(u.owner == self.player and u.flags & UnitFlags.STRUCTURE and not u.flags & UnitFlags.DEAD
                       and abs(u.x - x) < CELL and abs(u.y - y) < CELL for u in self.obs.units)

    # --- проверки до приказа

    def _phase(self) -> str:
        """"" — сейчас можно строить, улучшать и продавать бойцов; иначе "over" или "wave"."""
        s = self.state
        if s.over:
            return "over"
        if s.in_wave or not self.own(BUILD_PERMIT) or 0 < s.next_wave_in <= LAST_SECONDS:
            return "wave"
        return ""

    def can_act(self) -> bool:
        """Идёт ли пауза между волнами, когда разрешены ходы с бойцами."""
        return not self._phase()

    def _afford(self, gold: int = 0, lumber: int = 0, food: int = 0) -> str:
        if self.gold < gold:
            return "no_gold"
        if self.lumber < lumber:
            return "no_lumber"
        if food > 0 and self.food_left < food:
            return "no_food"
        return ""

    def _wait_event(self, kind: EventKind, timeout: float, match) -> object | None:
        for _ in range(int(timeout / self.dt) + 1):
            for e in self.obs.events:
                if e.kind == kind and match(e):
                    return e
            if self.state.over:
                return None
            self.step()
        return None

    # --- «лаборатория» (mega_setup(lab=True)): партия под управлением из Python

    any_unit = False  # строить можно любого юнита пророка, набор волны не проверяется (после lab(LAB_ALLOW))

    def lab(self, command: int, arg: int = 0) -> None:
        """Команда блоку LTD_Lab (ltd.mega: LAB_LEVEL, LAB_PAUSE, LAB_START, LAB_HEAL, LAB_FOOD, LAB_ALLOW, LAB_CLEAR) и шаг игры."""
        self.step([SetResources(LAB_BOX, command, arg)])

    def set_resources(self, gold: int, lumber: int) -> None:
        self.step([SetResources(self.player, gold, lumber)])

    # --- действия с бойцами

    def can_build(self, code: str, col: int, row: int) -> str:
        """Причина, по которой постройка невозможна, или "" если возможна."""
        if self._phase():
            return self._phase()
        if (col, row) not in self.lane:
            return "bad_cell"
        if not self.any_unit:
            if code not in self.rolled():
                return "not_rolled"
            if self.left(code) <= 0:
                return "used_up"
        if UNITS[code]["attach"]:  # насадка ставится на своего достроенного бойца без насадки
            host = self.fighters().get((col, row))
            if host is None:
                return "empty"
            if self.unit(host[0]).flags & UnitFlags.CONSTRUCTING:
                return "constructing"
            if host[0] in self.infected:
                return "infected"
        elif not self.free(col, row):
            return "occupied"
        return self._afford(UNITS[code]["gold"], food=UNITS[code]["food"])

    @_logged("build")
    def build(self, code: str, col: int, row: int, timeout: float = 15.0) -> Result:
        """Поставить выпавшего юнита `code` в клетку и дождаться начала стройки (боец готов через 5 с).

        Насадка (`UNITS[code]["attach"]`, Parasite) ставится на клетку со своим бойцом; метод ждёт конца её
        стройки, `Result.unit` — id бойца, получившего насадку.
        """
        reason = self.can_build(code, col, row)
        if reason:
            return Result(False, reason)
        x, y = self.lane.center(col, row)
        want, gold0 = fourcc(code), self.gold
        self.step([Build(self.builder, code, x, y)])
        builder = self.unit(self.builder)
        started = [e for e in self.obs.events if e.kind == EventKind.CONSTRUCT_START and e.b == want]
        if not started and (builder is None or builder.order != want):
            return Result(False, "rejected")
        e = started[0] if started else self._wait_event(EventKind.CONSTRUCT_START, timeout, lambda e: e.b == want)
        if e is None:
            self.step([ImmediateOrder(self.builder, self.game_orders["stop"])] if self.game_orders else [])
            return Result(False, "timeout")
        unit = self.unit(e.a)
        pos = (unit.x, unit.y) if unit else None
        if pos != (x, y):
            return Result(False, "misplaced", e.a, self.gold - gold0)
        if not UNITS[code]["attach"]:
            return Result(True, "", e.a, self.gold - gold0)
        host = self.fighters()[col, row][0]
        done = self._wait_event(EventKind.CONSTRUCT_FINISH, UNITS[code]["build_seconds"] + 3, lambda f: f.a == e.a)
        self.step()
        if done is None or self.gold > gold0 - UNITS[code]["gold"]:  # карта не нашла бойца и вернула золото
            return Result(False, "rejected", host, self.gold - gold0)
        self.infected.add(host)
        return Result(True, "", host, self.gold - gold0)

    def can_upgrade(self, col: int, row: int, code: str) -> str:
        if self._phase():
            return self._phase()
        fighter = self.fighters().get((col, row))
        if fighter is None:
            return "empty" if (col, row) in self.lane else "bad_cell"
        if self.unit(fighter[0]).flags & UnitFlags.CONSTRUCTING:
            return "constructing"
        current = UNITS[fighter[1]]
        if code not in current["upgrades"]:
            return "bad_upgrade"
        return self._afford(UNITS[code]["gold"], food=UNITS[code]["food"] - current["food"])

    @_logged("upgrade")
    def upgrade(self, col: int, row: int, code: str, timeout: float = 10.0) -> Result:
        """Улучшить бойца в клетке до `code` (один из `UNITS[код]["upgrades"]`). id бойца сохраняется."""
        reason = self.can_upgrade(col, row, code)
        if reason:
            return Result(False, reason)
        uid, gold0 = self.fighters()[col, row][0], self.gold
        self.step([ImmediateOrder(uid, fourcc(code))])
        want = fourcc(code)
        if self._wait_event(EventKind.UPGRADE_START, 1.0, lambda e: e.a == uid and e.b == want) is None:
            return Result(False, "rejected", uid)
        if self._wait_event(EventKind.UPGRADE_FINISH, timeout, lambda e: e.a == uid) is None:
            return Result(False, "timeout", uid, self.gold - gold0)
        return Result(True, "", uid, self.gold - gold0)

    @_logged("sell")
    def sell(self, col: int, row: int) -> Result:
        """Продать бойца за его стоимость (`UNITS[код]["value"]`): 100%, если построен в эту паузу, иначе 50%
        (и тогда нужно два приказа подряд). Насадка продаётся вместе с бойцом."""
        if self._phase():
            return Result(False, self._phase())
        fighter = self.fighters().get((col, row))
        if fighter is None:
            return Result(False, "empty" if (col, row) in self.lane else "bad_cell")
        if self.unit(fighter[0]).flags & UnitFlags.CONSTRUCTING:
            return Result(False, "constructing", fighter[0])
        uid, gold0 = fighter[0], self.gold
        for _ in range(2):  # старого бойца первый приказ только «взводит» на 2 с
            self.step([ImmediateOrder(uid, SELL_ORDER)])
            for _ in range(int(1.0 / self.dt) + 1):
                if self.unit(uid) is None:
                    return Result(True, "", uid, self.gold - gold0)
                self.step()
        return Result(False, "rejected", uid)

    # --- экономика

    game_orders: dict[str, int] | None = None  # таблица приказов из первого наблюдения (нужна только для «стоп»)

    def _building(self, code: str):
        units = self.own(code)
        return units[0] if units else None

    def busy(self, building: str) -> bool:
        """Есть ли у здания незаконченные заказы (обучение или исследование)."""
        b = self._building(building)
        return bool(b and self.queue.get(b.id, 0))

    def _order_at(self, building: str, what: str, gold: int, lumber: int, food: int, queued: bool) -> Result:
        """Приказ зданию обучить / исследовать / продать `what`. Принят ли он, видно по списанию ресурсов:
        игра списывает цену сразу, даже если заказ встал в очередь здания."""
        reason = "over" if self.state.over else self._afford(gold, lumber, food)
        if reason:
            return Result(False, reason)
        b = self._building(building)
        if b is None:
            return Result(False, "rejected")
        gold0, lumber0 = self.gold, self.lumber
        self.step([ImmediateOrder(b.id, fourcc(what))])
        for _ in range(int(1.0 / self.dt) + 1):
            # дерево за это время может вырасти от добычи, поэтому сравниваем с ценой, а не на равенство
            if (gold and self.gold <= gold0 - gold) or (lumber and self.lumber <= lumber0 - lumber + 6):
                if queued:
                    self.queue[b.id] = self.queue.get(b.id, 0) + 1
                return Result(True, "", b.id, self.gold - gold0, self.lumber - lumber0)
            self.step()
        return Result(False, "rejected", b.id)

    def workers(self) -> int:
        return len(self.own(WORKER))

    @_logged("worker")
    def train_worker(self) -> Result:
        """Нанять рабочего (добывает дерево сам). Не больше 7; обучение занимает 22 с и идёт в очереди ратуши."""
        w = ECON["worker"]
        if self.workers() + self.pending_workers >= w["max"]:
            return Result(False, "max")
        res = self._order_at(TOWN, WORKER, w["gold"], 0, w["food"], queued=True)
        if res:
            self.pending_workers += 1
        return res

    def research_cost(self, name: str) -> tuple[int, int] | None:
        """(золото, дерево) следующего уровня исследования "food" / "lumber_1" / "lumber_2"; None — предел."""
        r = ECON["research"][name]
        level = self.research_levels.get(r["code"], 0)
        if level >= r["levels"]:
            return None
        return r["gold"][0] + r["gold"][1] * level, r["lumber"][0] + r["lumber"][1] * level

    @_logged("research")
    def research(self, name: str) -> Result:
        """Заказать исследование: "food" (+8 к пределу еды), "lumber_1" и "lumber_2" (добыча дерева).

        Возвращается сразу после заказа; эффект — когда исследование дойдёт в очереди здания и займёт
        `ECON["research"][name]["seconds"]` секунд. То же исследование нельзя заказать, пока идёт прежнее ("busy").
        """
        r = ECON["research"].get(name)
        if r is None:
            return Result(False, "bad_code")
        cost = self.research_cost(name)
        if cost is None:
            return Result(False, "max")
        if name == "lumber_2" and self.research_levels.get(ECON["research"]["lumber_1"]["code"], 0) < \
                ECON["research"]["lumber_1"]["levels"]:
            return Result(False, "max")  # вторая ступень открывается после всех уровней первой
        if r["code"] in self.researching:
            return Result(False, "busy")
        res = self._order_at(r["at"], r["code"], cost[0], cost[1], 0, queued=True)
        if res:
            self.research_levels[r["code"]] = self.research_levels.get(r["code"], 0) + 1
            self.researching.add(r["code"])
        return res

    @_logged("king")
    def upgrade_king(self, code: str) -> Result:
        """Улучшение короля за дерево (u008 здоровье, u009 атака, u00A восстановление): +3 к доходу.

        Ратуша продаёт его, только когда свободна: пока она обучает рабочего или исследует — "busy".
        """
        k = ECON["king_upgrades"].get(code)
        if k is None:
            return Result(False, "bad_code")
        if self.busy(k["at"]):
            return Result(False, "busy")
        return self._order_at(k["at"], code, 0, k["lumber"], 0, queued=False)

    @_logged("merc")
    def buy_mercenary(self, code: str) -> Result:
        """Купить наёмника за дерево: прибавляет доход. Наёмник уходит к противнику."""
        m = UNITS.get(code)
        if m is None or m.get("kind") != "mercenary":
            return Result(False, "bad_code")
        return self._order_at(m["shop"], code, m["gold"], m["lumber"], 0, queued=False)

    # --- ход партии

    def wait_wave(self, timeout: float = 200.0) -> bool:
        """Шагать до начала следующей волны. False — партия кончилась или волна не началась."""
        for _ in range(int(timeout / self.dt) + 1):
            if self.state.over:
                return False
            if self.state.in_wave:
                return True
            self.step()
        return False

    def _phase_end(self, timeout: float, on_step=None) -> None:
        """Дождаться конца идущей волны (или арены) и начала следующей паузы."""
        s = self.state
        for _ in range(int(timeout / self.dt) + 1):
            if s.over or not s.in_wave:
                break
            self.step()
            if on_step:
                on_step()
        # награда за волну и доход начисляются через 3 с после её конца, тогда же карта запускает отсчёт
        # до следующей волны: ждём его (с запасом: при шаге игры меньше 0,5 с ожидания карты растягиваются)
        for _ in range(int(90 / self.dt)):
            if s.over or (s.next_wave_in > 0 and self.own(BUILD_PERMIT)):
                break
            self.step()
        # Награда иногда приходит на секунду-другую позже отсчёта (при загруженном процессоре ожидания в скрипте
        # карты растягиваются): ждём, пока золото перестанет меняться, иначе состояние паузы снимется без неё.
        gold, calm = self.gold, 0
        for _ in range(int(8 / self.dt)):
            if s.over or calm >= 3:
                break
            self.step()
            calm = calm + 1 if self.gold == gold else 0
            gold = self.gold

    stuck = ""  # "wave" — волна не кончилась за отведённое время, "arena" — арена не кончилась; иначе ""

    def play_wave(self, timeout: float = 600.0, on_step=None) -> WaveReport:
        """Дождаться начала волны и её конца; вернуть итог. Арену после волн 10 и 20 проходит `pass_arena`.
        `on_step` вызывается после каждого шага игры, пока идёт волна (нужен «лаборатории»)."""
        self.wait_wave()
        s = self.state
        level, t0, leaks0, kills0, gold0, hp0 = s.level, self.seconds, s.leaks, s.kills, self.gold, self.king_hp()
        self._phase_end(timeout, on_step)
        if s.in_wave and not s.over:
            self.stuck = "wave"
        return WaveReport(level, self.seconds - t0, s.leaks - leaks0, s.kills - kills0, self.gold - gold0,
                          (hp0, self.king_hp()), s.over, tuple((c, n) for c, n in s.sent.get(level, ())))


    def pass_arena(self, timeout: float = 600.0) -> bool:
        """После волн 10 и 20 карта проводит «арену»: короткая пауза, бой бойцов команды с боссом арены, снова
        пауза — и только потом следующая волна. Метод пропускает первую паузу и арену; ходить нужно после него.

        False — арена не кончилась за `timeout` секунд (у сильной армии в одиночной игре так бывает часто:
        2 партии из 3); играть дальше тогда нельзя, `stuck` = "arena".
        """
        s = self.state
        if s.level not in ARENA_AFTER or s.over or s.in_wave or not getattr(self.game.setup, "arena", True):
            return not s.in_wave
        level = s.level
        if self.wait_wave() and s.level == level:
            self._phase_end(timeout)
            if s.in_wave and not s.over:
                self.stuck = "arena"
                return False
        return True


def start_match(game, player: int = 1) -> Match:
    """Запустить игру и дождаться пророка. `game` — результат ltd.sim.legion_game(ltd.mega.mega_setup())."""
    obs = game.start()
    m = Match(game, obs, player)
    m.game_orders = obs.orders
    m.wait_ready()
    return m
