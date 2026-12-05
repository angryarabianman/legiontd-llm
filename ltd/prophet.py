"""Надёжная постройка пророком: ход «юнит в клетку» исполняется и проверяется.

Что здесь учтено (проверено в игре 2026-12-06, подробности в docs/grid.md):

- Ответ обвязки `command_results` для Build ничего не значит: он положительный и для запрещённых
  юнитов. Принят ли приказ, видно по текущему приказу строителя: у принятого он равен коду юнита.
- Обвязка, получив отказ игры, сама пробует соседние точки (W3S_Build в w3sim.j). Поэтому занятую или
  чужую клетку нельзя отдавать в игру: здание молча встанет рядом. Клетка проверяется до приказа,
  а после постройки сверяются координаты.
- Пророку разрешён один случайный юнит с каждого из шести уровней. Какие — узнаём пробными приказами
  в точку вне полосы (`rolled`).
- Пока идёт волна, карта не принимает ни одного приказа на постройку: `rolled` вернёт пустой список.
"""

from __future__ import annotations

from dataclasses import dataclass

from warcraftsim.protocol import Build, EventKind, ImmediateOrder, Observation, PointOrder, UnitFlags, fourcc, rawcode

from .lane import CELL, LANES, PROBE_POINTS, PROPHET, PROPHET_TIERS, Lane


@dataclass(frozen=True)
class BuildResult:
    ok: bool
    # "" при успехе; иначе: "bad_cell" (клетки нет в сетке), "occupied", "rejected" (игра не приняла приказ:
    # юнит не выпал, не хватает золота или еды, идёт волна), "timeout" (строитель не дошёл за отведённое
    # время), "misplaced" (здание встало не в ту клетку; при проверке клетки до приказа не случается)
    reason: str = ""
    unit: int = 0  # id построенного бойца
    pos: tuple[int, int] | None = None

    def __bool__(self) -> bool:
        return self.ok


class Prophet:
    """Строитель одного игрока. Все шаги игры идут через `step`, чтобы видеть последнее наблюдение."""

    def __init__(self, game, obs: Observation, player: int = 1, lane: Lane | None = None,
                 probe: tuple[int, int] | None = None):
        self.game = game
        self.player = player
        self.lane = lane or LANES[player]
        self.probe = probe or PROBE_POINTS[player]
        self.obs = obs
        self.dt = game.setup.step_seconds
        self._stop = obs.orders["stop"] if obs.orders else None
        self._move = obs.orders["move"] if obs.orders else None
        self.builder = 0
        self._rolled: tuple[str, ...] | None = None

    # --- шаги и наблюдение

    def step(self, commands=()) -> Observation:
        self.obs = self.game.step(list(commands))
        return self.obs

    def wait_builder(self, seconds: float = 60.0) -> int:
        """Шагать, пока карта не выдаст пророка; вернуть его id."""
        for _ in range(int(seconds / self.dt) + 1):
            unit = next((u for u in self.obs.units if u.owner == self.player and rawcode(u.type_id) == PROPHET), None)
            if unit is not None:
                self.builder = unit.id
                return unit.id
            self.step()
        raise TimeoutError(f"пророк ({PROPHET}) не появился за {seconds} с игры")

    def _me(self):
        return next(u for u in self.obs.units if u.id == self.builder)

    def _orders(self):
        if self._stop is None:
            raise RuntimeError("нужно первое наблюдение партии (в нём таблица приказов): Prophet(game, game.start())")
        return self._stop, self._move

    def fighters(self) -> dict[tuple[int, int], int]:
        """Клетка -> id своего здания, которое её занимает."""
        out = {}
        for u in self.obs.units:
            if u.owner != self.player or not u.flags & UnitFlags.STRUCTURE or u.flags & UnitFlags.DEAD:
                continue
            cell = self.lane.cell_of(u.x, u.y)
            if cell is not None:
                out[cell] = u.id
        return out

    def free(self, col: int, row: int) -> bool:
        """Клетка есть в сетке и не задета ни одним своим зданием (в том числе стоящим со сдвигом)."""
        if (col, row) not in self.lane:
            return False
        x, y = self.lane.center(col, row)
        return not any(u.owner == self.player and u.flags & UnitFlags.STRUCTURE and not u.flags & UnitFlags.DEAD
                       and abs(u.x - x) < CELL and abs(u.y - y) < CELL for u in self.obs.units)

    # --- какие юниты выпали

    def rolled(self, refresh: bool = False) -> tuple[str, ...]:
        """Юниты, которые игра сейчас даёт построить: по одному с уровня, от первого к шестому.

        Пустой кортеж — строить сейчас нельзя (идёт волна); такой ответ не запоминается. Полный ответ
        запоминается на партию (в режиме -ph набор не меняется); `refresh=True` — проверить заново.
        Занимает до 97 шагов игры: на каждый код юнита пробный приказ в точку вне полосы. Строитель
        при этом сдвигается к ней на несколько шагов, в конце возвращается в середину полосы.
        """
        if self._rolled is not None and not refresh:
            return self._rolled
        stop, move = self._orders()
        found = []
        for tier in PROPHET_TIERS:
            for code in tier:
                self.step([Build(self.builder, code, *self.probe)])
                if self._me().order == fourcc(code):
                    self.step([ImmediateOrder(self.builder, stop)])  # не дать дойти до точки и построить
                    found.append(code)
                    break
        self.step([PointOrder(self.builder, move, *self.lane.home)])
        if len(found) == len(PROPHET_TIERS):
            self._rolled = tuple(found)
        return tuple(found)

    def can_build(self) -> bool:
        """Принимает ли игра сейчас приказы на постройку (между волнами — да, во время волны — нет)."""
        code = (self._rolled or self.rolled() or (None,))[0]
        if code is None:
            return False
        stop, move = self._orders()
        self.step([Build(self.builder, code, *self.probe)])
        accepted = self._me().order == fourcc(code)
        self.step([PointOrder(self.builder, move, *self.lane.home)] if accepted else [])
        return accepted

    # --- постройка

    def build(self, code: str, col: int, row: int, timeout: float = 15.0) -> BuildResult:
        """Поставить юнита `code` в клетку (col, row) и дождаться начала стройки."""
        if (col, row) not in self.lane:
            return BuildResult(False, "bad_cell")
        if not self.free(col, row):
            return BuildResult(False, "occupied")
        stop, _ = self._orders()
        x, y = self.lane.center(col, row)
        want = fourcc(code)
        self.step([Build(self.builder, code, x, y)])
        for n in range(int(timeout / self.dt) + 1):
            for e in self.obs.events:
                if e.kind == EventKind.CONSTRUCT_START and e.b == want:
                    unit = next((u for u in self.obs.units if u.id == e.a), None)
                    if unit is None or unit.owner != self.player:
                        continue
                    pos = (unit.x, unit.y)
                    return BuildResult(pos == (x, y), "" if pos == (x, y) else "misplaced", unit.id, pos)
            if self._me().order != want:  # приказ не принят или сброшен
                return BuildResult(False, "rejected")
            self.step()
        self.step([ImmediateOrder(self.builder, stop)])
        return BuildResult(False, "timeout")
