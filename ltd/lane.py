"""Сетка клеток полосы и юниты пророка в Legion TD Mega 3.43d7.

Всё здесь выведено из данных карты и проверено в игре 2026-12-06 (см. docs/grid.md):

- Полоса игрока 1 (человек из слота 0) — область, где карта проходимости (war3map.wpm) разрешает строить:
  x от -6272 до -5120, y от 448 до 2272. Выше (y от 2304) начинается общая середина, ниже — выход крипов.
- Бойцы — здания 128×128. Клетка сетки — 128; центр клетки (столбец 0, ряд 0) — (-6208, 512).
  Получается 9 столбцов × 14 рядов = 126 клеток. Игра допускает и сдвиг на полклетки (решётка 64),
  мы им не пользуемся: клетки не пересекаются, и ход записывается парой (столбец, ряд).
- Крипы выходят снизу (y около -500) и идут вверх, поэтому ряд 0 — передний, ряд 13 — тыл.
"""

from __future__ import annotations

from dataclasses import dataclass

CELL = 128


@dataclass(frozen=True)
class Lane:
    """Прямоугольная сетка клеток одной полосы. (x0, y0) — центр клетки (0, 0)."""

    x0: int
    y0: int
    cols: int = 9
    rows: int = 14

    def __contains__(self, cell: tuple[int, int]) -> bool:
        col, row = cell
        return 0 <= col < self.cols and 0 <= row < self.rows

    def center(self, col: int, row: int) -> tuple[int, int]:
        if (col, row) not in self:
            raise ValueError(f"клетки ({col}, {row}) нет в сетке {self.cols}×{self.rows}")
        return self.x0 + CELL * col, self.y0 + CELL * row

    def cell_of(self, x: float, y: float) -> tuple[int, int] | None:
        """Клетка, в которую попадает точка, или None за пределами полосы."""
        col = int((x - self.x0 + CELL / 2) // CELL)
        row = int((y - self.y0 + CELL / 2) // CELL)
        return (col, row) if (col, row) in self else None

    def cells(self) -> list[tuple[int, int]]:
        return [(c, r) for r in range(self.rows) for c in range(self.cols)]

    @property
    def home(self) -> tuple[int, int]:
        """Середина полосы: сюда строитель возвращается после проверок."""
        return self.x0 + CELL * (self.cols // 2), self.y0 + CELL * (self.rows // 2)


# Номер игрока в игре -> его полоса. Пока размечена только полоса игрока 1.
LANES = {1: Lane(-6208, 512)}

# Точка в общей середине над полосой игрока 1: строить там можно, но мы не строим. На неё отдаются
# пробные приказы при проверке, какие юниты выпали (см. prophet.Prophet.rolled).
PROBE_POINTS = {1: (-5696, 2816)}

PROPHET = "u00T"

# Юниты пророка по уровням 1–6 (массивы wo, yo, Yo, zo, Zo, vr в скрипте карты). В начале партии
# карта разрешает игроку по одному случайному юниту с каждого уровня, остальные запрещает.
PROPHET_TIERS: tuple[tuple[str, ...], ...] = (
    ("h010", "h01P", "h01C", "h06J", "h040", "h05N", "h00M", "h07J", "h08F", "h09L", "h0A8", "h0BC", "h0BF", "h0CF",
     "h0DX"),
    ("h012", "h01T", "h06K", "h01E", "h042", "h05S", "h00O", "h07O", "h08H", "h09W", "h0AE", "h0BE", "h0BV", "h0CI",
     "h0DW"),
    ("h014", "h06M", "h044", "h01H", "h01V", "h00P", "h05R", "h07Q", "h08N", "h09N", "h0AB", "h0BH", "h0BX", "h0CO",
     "h0DZ"),
    ("h016", "h06O", "h046", "h01I", "h01X", "h00N", "h05V", "h07S", "h09R", "h08Q", "h0AH", "h0BJ", "h0C4", "h0CQ",
     "h0E2"),
    ("h06Q", "h018", "h01K", "h048", "h00Q", "h01Z", "h05X", "h07U", "h09T", "h08V", "h0AL", "h0BM", "h0C5", "h0CW",
     "h0DQ"),
    ("h01A", "h06S", "h021", "h05Z", "h04A", "h01M", "h00S", "h07W", "h090", "h0A3", "h0AR", "h0BO", "h0C9", "h0D0",
     "h0E0"),
)
