"""Словарь модели и перевод записи партии (ltd/record.py) в токены и обратно.

Партия — одна последовательность:

    GAME PR | PH
    { WAVE n  GOLD n  LUMBER n  FOOD n  CAP n  INCOME n  KING n  WORKERS n  LUMLVL n  [EXTRA n]
      ROLL u u u u u u
      BOARD { u Cc Rr [INF] }   IN { u }
      [GOAL Gk]  ACT { действие }  GO
      KILLS n  LEAKS n  GAIN n  KING n }
    WIN | LOSE | CUT

- n — число цифрами D0..D9, старший разряд первым; u — юнит (U_код); Cc, Rr — столбец и ряд клетки.
- Действия: BUILD u Cc Rr · UP Cc Rr u · SELL Cc Rr · WORKER · RES_FOOD · RES_LUM1 · RES_LUM2 · KINGUP u · MERC u.
- Всё до ACT — состояние на начало паузы (вход), от ACT до GO — ход модели, после GO — итог волны.
- PR / PH — режим пророка. В PR набор ROLL каждую волну новый и каждого юнита можно построить
  (волна - 1) / 10 + 1 раз за паузу (число в токены не пишется: оно следует из номера волны); в PH набор один
  на партию и без ограничения.
- В токены идут только выполненные действия; отказы остаются в сырой записи.
- IN (наёмники противника) и EXTRA (лишние крипы) — поля под следующие ступени, пока пустые.
- GOAL Gk — цель хода: какой долей пропущенных крипов кончилась эта волна (G0 — ни одного, G1 — до 10%,
  G2 — до 30%, G3 — до 60%, G4 — больше). В обучающих данных берётся из итога волны, так что модель учится
  связи «цель -> ход»; при игре подставляется нужная цель (обычно G0). Стоит после состояния, перед ACT.
- CUT — запись оборвана (партия не доиграна).

Три вида последовательностей различаются первым токеном (поле "kind" записи; дописано 2026-12-09):

- GAME — настоящая партия (kind нет или "game"), формат выше.
- SYN — данные о допустимости без игры (kind "syn", tools/gen_legal.py): цепочка пауз «состояние, ход», после GO
  итога волны нет, сразу следующая пауза; цели GOAL нет. Конец — CUT.
- LAB — бои на случайных полях (kind "lab", tools/lab.py): паузы между собой не связаны (волна, поле и золото
  каждой заданы заново), в остальном пауза как в партии: состояние, цель, ход (случайный допустимый), итог
  волны из игры. Конец — CUT.

После GO перед KILLS может стоять SENT { u n } — наёмники, вышедшие на игрока вместе с волной (юнит и число
штук): их не видно до старта волны, поэтому они в итоге, а не в состоянии.

Словарь фиксирован данными карты (ltd/data/mega.json): порядок токенов менять нельзя, только дописывать в конец.
"""

from __future__ import annotations

from .lane import LANES
from .match import DATA, ECON, UNITS

_LANE = LANES[1]
SPECIAL = ["PAD", "GAME", "WIN", "LOSE", "CUT", "PR", "PH"]
FIELDS = ["ROLL", "WAVE", "GOLD", "LUMBER", "FOOD", "CAP", "INCOME", "KING", "WORKERS", "LUMLVL", "EXTRA", "BOARD",
          "INF", "IN", "ACT", "GO", "KILLS", "LEAKS", "GAIN"]
VERBS = ["BUILD", "UP", "SELL", "WORKER", "RES_FOOD", "RES_LUM1", "RES_LUM2", "KINGUP", "MERC"]
DIGITS = [f"D{i}" for i in range(10)]
COLS = [f"C{i}" for i in range(_LANE.cols)]
ROWS = [f"R{i}" for i in range(_LANE.rows)]
UNIT_TOKENS = [f"U_{c}" for c in sorted(UNITS)] + [f"U_{c}" for c in sorted(ECON["king_upgrades"])]

GOALS = [f"G{i}" for i in range(5)]
GOAL_SHARES = (0.0, 0.1, 0.3, 0.6)  # верхние границы доли пропущенных крипов для G0..G3; больше — G4
_WAVE_COUNT = {w["level"]: w["count"] for w in DATA["waves"]}

# дописано в конец 2026-12-06 (порядок прежних токенов не менялся)
VOCAB: list[str] = SPECIAL + FIELDS + VERBS + DIGITS + COLS + ROWS + UNIT_TOKENS + ["GOAL"] + GOALS
# дописано в конец 2026-12-09: виды последовательностей (SYN, LAB) и наёмники в итоге волны (SENT).
# Модели, обученные на 328 токенах (runs/final), по-прежнему работают: в настоящих партиях без наёмников
# новых токенов нет; новая модель учится с нуля на 331 токене.
VOCAB += ["SYN", "LAB", "SENT"]
OLD_VOCAB = 328  # размер словаря до 2026-12-09
KINDS = {"game": "GAME", "syn": "SYN", "lab": "LAB"}
_KINDS_BACK = {v: k for k, v in KINDS.items()}
ID = {t: i for i, t in enumerate(VOCAB)}
assert len(ID) == len(VOCAB)

_RESEARCH = {"food": "RES_FOOD", "lumber_1": "RES_LUM1", "lumber_2": "RES_LUM2"}
_RESEARCH_BACK = {v: k for k, v in _RESEARCH.items()}
_STATE_FIELDS = ("WAVE", "GOLD", "LUMBER", "FOOD", "CAP", "INCOME", "KING", "WORKERS", "LUMLVL")


def goal_of(level: int, leaks: int, extra: int = 0) -> int:
    """Номер цели 0..4 по итогу волны: какая доля её крипов пропущена."""
    share = leaks / max(1, _WAVE_COUNT.get(level, 1) + extra)
    return next((i for i, top in enumerate(GOAL_SHARES) if share <= top), len(GOAL_SHARES))


def pause_goal(pause: dict) -> int:
    """Цель паузы по её итогу. Наёмники, вышедшие с волной, считаются её крипами."""
    s, w = pause["state"], pause["wave"]
    return goal_of(s["wave"], w["leaks"], s.get("extra", 0) + sum(n for _, n in w.get("sent", ())))


def _num(n: int) -> list[str]:
    return [f"D{d}" for d in str(max(0, int(n)))]


def _cell(col: int, row: int) -> list[str]:
    return [f"C{col}", f"R{row}"]


def encode_action(a) -> list[str]:
    name = a[0]
    if name == "build":
        return ["BUILD", f"U_{a[1]}", *_cell(a[2], a[3])]
    if name == "upgrade":
        return ["UP", *_cell(a[1], a[2]), f"U_{a[3]}"]
    if name == "sell":
        return ["SELL", *_cell(a[1], a[2])]
    if name == "worker":
        return ["WORKER"]
    if name == "research":
        return [_RESEARCH[a[1]]]
    if name == "king":
        return ["KINGUP", f"U_{a[1]}"]
    if name == "merc":
        return ["MERC", f"U_{a[1]}"]
    raise ValueError(f"неизвестное действие {a}")


def encode_state(state: dict, goal: int | None = None) -> list[str]:
    """Состояние на начало паузы: от WAVE до ACT включительно (после него модель пишет ход).
    `goal` — цель хода 0..4 (см. goal_of); при игре обычно 0: «не пропустить никого»."""
    values = (state["wave"], state["gold"], state["lumber"], state["food"][0], state["food"][1], state["income"],
              state["king"], state["workers"], state["lumber_level"])
    out = []
    for tag, value in zip(_STATE_FIELDS, values):
        out += [tag, *_num(value)]
    if state.get("extra"):
        out += ["EXTRA", *_num(state["extra"])]
    out += ["ROLL", *(f"U_{c}" for c, _ in state["roll"]), "BOARD"]
    for col, row, code, infected in sorted(state["board"]):
        out += [f"U_{code}", *_cell(col, row)] + (["INF"] if infected else [])
    out += ["IN", *(f"U_{c}" for c in state.get("incoming", ()))]
    if goal is not None:
        out += ["GOAL", GOALS[goal]]
    return out + ["ACT"]


def encode(game: dict, goals=True) -> list[str]:
    """Партия в токены. `goals` — писать перед каждым ходом цель, взятую из итога его волны: True / False для
    всей партии или список по паузам (при обучении часть целей убирают, чтобы модель умела ходить и предсказывать
    итог и без подсказки)."""
    kind = game.get("kind", "game")
    out = [KINDS[kind], game["mode"].upper()]
    for i, p in enumerate(game["pauses"]):
        s, w = p["state"], p["wave"]
        with_goal = kind != "syn" and (goals if isinstance(goals, bool) else goals[i])
        out += encode_state(s, pause_goal(p) if with_goal else None)
        for a in p["actions"]:
            if a["ok"]:
                out += encode_action(a["a"])
        out.append("GO")
        if kind == "syn":
            continue  # данные о допустимости: итога волны нет
        if w.get("sent"):
            out.append("SENT")
            for code, n in w["sent"]:
                out += [f"U_{code}", *_num(n)]
        out += ["KILLS", *_num(w["kills"]), "LEAKS", *_num(w["leaks"]), "GAIN", *_num(w["gold"]),
                "KING", *_num(w["king"][1])]
    winner = game.get("winner")
    out.append("CUT" if winner is None else "WIN" if winner == 8 else "LOSE")
    return out


def ids(tokens: list[str]) -> list[int]:
    return [ID[t] for t in tokens]


class FormatError(ValueError):
    pass


class _Reader:
    def __init__(self, tokens):
        self.t = [VOCAB[x] if isinstance(x, int) else x for x in tokens]
        self.i = 0

    def peek(self) -> str:
        return self.t[self.i] if self.i < len(self.t) else ""

    def take(self, want: str | None = None) -> str:
        tok = self.peek()
        if not tok or (want is not None and tok != want):
            raise FormatError(f"позиция {self.i}: ожидался {want or 'токен'}, а там {tok or 'конец'}")
        self.i += 1
        return tok

    def num(self) -> int:
        digits = ""
        while self.peek()[:1] == "D" and self.peek()[1:].isdigit():
            digits += self.take()[1:]
        if not digits:
            raise FormatError(f"позиция {self.i}: ожидалось число, а там {self.peek() or 'конец'}")
        return int(digits)

    def field(self, tag: str) -> int:
        self.take(tag)
        return self.num()

    def unit(self) -> str:
        tok = self.take()
        if not tok.startswith("U_"):
            raise FormatError(f"позиция {self.i - 1}: ожидался юнит, а там {tok}")
        return tok[2:]

    def cell(self) -> tuple[int, int]:
        c, r = self.take(), self.take()
        if c not in COLS or r not in ROWS:
            raise FormatError(f"позиция {self.i - 2}: ожидалась клетка, а там {c} {r}")
        return int(c[1:]), int(r[1:])


def _read_actions(r: _Reader) -> list[list]:
    out = []
    while r.peek() in VERBS:
        verb = r.take()
        if verb == "BUILD":
            code = r.unit()
            out.append(["build", code, *r.cell()])
        elif verb == "UP":
            col, row = r.cell()
            out.append(["upgrade", col, row, r.unit()])
        elif verb == "SELL":
            out.append(["sell", *r.cell()])
        elif verb == "WORKER":
            out.append(["worker"])
        elif verb in _RESEARCH_BACK:
            out.append(["research", _RESEARCH_BACK[verb]])
        else:
            out.append(["king" if verb == "KINGUP" else "merc", r.unit()])
    return out


def decode_actions(tokens) -> list[list]:
    """Ход модели: токены действий до GO (сам GO и всё после него не обязательны) -> список действий."""
    r = _Reader(tokens)
    out = _read_actions(r)
    if r.peek() not in ("", "GO"):
        raise FormatError(f"позиция {r.i}: ожидалось действие или GO, а там {r.peek()}")
    return out


def decode(tokens) -> dict:
    """Токены партии -> запись в том же виде, что у ltd.record (только поля, которые есть в токенах)."""
    r = _Reader(tokens)
    kind = _KINDS_BACK.get(r.take())
    if kind is None:
        raise FormatError("позиция 0: ожидался вид последовательности GAME, SYN или LAB")
    mode = r.take()
    if mode not in ("PR", "PH"):
        raise FormatError(f"позиция 1: ожидался режим PR или PH, а там {mode}")
    game = {"mode": mode.lower(), "pauses": [], "winner": None}
    if kind != "game":
        game["kind"] = kind
    while r.peek() == "WAVE":
        v = [r.field(tag) for tag in _STATE_FIELDS]
        state = {"wave": v[0], "gold": v[1], "lumber": v[2], "food": [v[3], v[4]], "income": v[5], "king": v[6],
                 "workers": v[7], "lumber_level": v[8], "extra": r.field("EXTRA") if r.peek() == "EXTRA" else 0,
                 "board": [], "incoming": []}
        r.take("ROLL")
        state["roll"] = [r.unit() for _ in range(6)]
        r.take("BOARD")
        while r.peek().startswith("U_"):
            code = r.unit()
            col, row = r.cell()
            infected = r.peek() == "INF"
            if infected:
                r.take()
            state["board"].append([col, row, code, int(infected)])
        r.take("IN")
        while r.peek().startswith("U_"):
            state["incoming"].append(r.unit())
        if r.peek() == "GOAL":
            r.take()
            if r.take() not in GOALS:
                raise FormatError(f"позиция {r.i - 1}: после GOAL ожидалась цель G0..G4")
        r.take("ACT")
        actions = _read_actions(r)
        r.take("GO")
        if kind == "syn":
            game["pauses"].append({"state": state, "actions": actions, "wave": None})
            continue
        sent = []
        if r.peek() == "SENT":
            r.take()
            while r.peek().startswith("U_"):
                sent.append([r.unit(), r.num()])
        wave = {"level": state["wave"], "kills": r.field("KILLS"), "leaks": r.field("LEAKS"), "gold": r.field("GAIN"),
                "king": [state["king"], r.field("KING")]}
        if sent:
            wave["sent"] = sent
        game["pauses"].append({"state": state, "actions": actions, "wave": wave})
    end = r.take()
    if end not in ("WIN", "LOSE", "CUT") or r.peek():
        raise FormatError(f"позиция {r.i - 1}: ожидался конец партии, а там {end} {r.peek()}")
    game["winner"] = {"WIN": 8, "LOSE": 9, "CUT": None}[end]
    return game


def reduced(game: dict) -> dict:
    """Сырая запись, сведённая к тому, что несут токены: для сверки decode(encode(game)) == reduced(game)."""
    pauses = []
    for p in game["pauses"]:
        s, w = p["state"], p["wave"]
        state = {k: s[k] for k in ("wave", "gold", "lumber", "food", "income", "king", "workers", "lumber_level")}
        state |= {"roll": [c for c, _ in s["roll"]], "extra": s.get("extra", 0), "board": sorted(s["board"]), "incoming": list(s.get("incoming", ()))}
        wave = None
        if game.get("kind") != "syn":
            wave = {"level": s["wave"], "kills": w["kills"], "leaks": w["leaks"], "gold": max(0, w["gold"]),
                    "king": [s["king"], w["king"][1]]}
            if w.get("sent"):
                wave["sent"] = [list(x) for x in w["sent"]]
        pauses.append({"state": state, "actions": [a["a"] for a in p["actions"] if a["ok"]], "wave": wave})
    winner = game.get("winner")
    out = {"mode": game["mode"], "pauses": pauses, "winner": winner if winner in (8, None) else 9}
    if game.get("kind", "game") != "game":
        out["kind"] = game["kind"]
    return out


def window(toks: list[str], limit: int, rng=None) -> list[str]:
    """Кусок последовательности не длиннее `limit` токенов: первые два токена (вид и режим) и паузы подряд, начиная
    с начала одной из них (WAVE). Без `rng` — хвост: как можно больше последних пауз (так режется история при игре);
    с `rng` — случайный такой кусок (так режутся длинные партии при обучении). Короткая последовательность — целиком."""
    if len(toks) <= limit:
        return list(toks)
    starts = [i for i, t in enumerate(toks) if t == "WAVE"]
    room = limit - 2
    fit = [i for i in starts if len(toks) - i <= room]  # с этих пауз хвост помещается целиком
    if not fit:  # последняя пауза длиннее окна: остаётся её конец
        return toks[:2] + toks[-room:]
    if rng is None:
        return toks[:2] + toks[fit[0]:]
    i = rng.choice([j for j in starts if j <= fit[0]])
    return toks[:2] + toks[i:i + room]


def replay_board(board: list[list], actions: list[list]) -> list[list]:
    """Поле после выполненных действий паузы: по нему сверяется, что запись объясняет следующее состояние."""
    cells = {(col, row): [code, infected] for col, row, code, infected in board}
    for a in actions:
        if a[0] == "build":
            if UNITS[a[1]]["attach"]:
                cells[a[2], a[3]][1] = 1
            else:
                cells[a[2], a[3]] = [a[1], 0]
        elif a[0] == "upgrade":
            cells[a[1], a[2]][0] = a[3]
        elif a[0] == "sell":
            del cells[a[1], a[2]]
    return sorted([col, row, code, infected] for (col, row), (code, infected) in cells.items())


__all__ = ["VOCAB", "ID", "encode", "encode_state", "encode_action", "decode", "decode_actions", "ids", "reduced",
           "replay_board", "goal_of", "GOALS", "FormatError", "DATA", "KINDS", "OLD_VOCAB", "pause_goal", "window"]
