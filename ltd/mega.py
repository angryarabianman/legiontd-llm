"""Legion TD Mega 3.43d7: запуск и блок состояния, вшиваемый в карту.

Наблюдение обвязки не содержит того, что знает только скрипт карты: номер волны, идёт ли она, сколько
до следующей, доход, какие юниты выпали пророку, кончилась ли партия. Блок STATE_JASS читает
переменные карты (имена сжаты оптимизатором, разобраны 2026-12-06) и сообщает их изменения
событиями обвязки с номерами 200+ (W3S_Ev), так что они приходят в `Observation.events`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from .sim import ExtraJass, LegionSetup

MEGA_MAP = Path.home() / "wc3" / "maps-dl" / "mega343" / "mega.w3x"

# Номера событий блока состояния (поля a, b, c)
EV_LEVEL = 200  # a=номер волны (nv), b=биты: 1 — волна идёт (Hv), 2 — партия кончилась (Ev), c=секунд до волны (Xv)
EV_ECON = 201  # a=игрок, b=доход (ax), c=стоимость построенного (qo)
EV_ROLL = 202  # a=уровень 1–6, b=код юнита, выпавшего игроку на этом уровне (0 — никакой), c=сколько его ещё
# можно построить (999 — без ограничения: режим -ph; в режиме -pr это остаток на текущий раунд)
EV_WINNER = 203  # a=номер игрока-победителя (8 или 9: король его команды устоял)
EV_LEAKS = 204  # a=игрок, b=сколько крипов он пропустил за партию (Qo), c=сколько убил (av)

# Переменные карты, которые читает блок: nv, Hv, Ev, Xv, Ro, ax, qo, Qo, av и таблицы уровней пророка
# wo, yo, Yo, zo, Zo, vr (по Wo[уровень] юнитов). %d — номер игрока-агента.
_STATE_GLOBALS = """
integer ltd_nv = -1
integer ltd_flags = -1
integer ltd_rem = -1
integer ltd_inc = -1
integer ltd_val = -1
integer ltd_win = -1
integer ltd_leak = -1
integer ltd_kill = -1
integer array ltd_roll
integer array ltd_left
integer array ltd_force
boolean ltd_forced = false
"""

_STATE_FUNCTIONS = """
function LTD_Tier takes integer t, integer i returns integer
    if t == 1 then
        return wo[i]
    elseif t == 2 then
        return yo[i]
    elseif t == 3 then
        return Yo[i]
    elseif t == 4 then
        return zo[i]
    elseif t == 5 then
        return Zo[i]
    endif
    return vr[i]
endfunction

function LTD_PrUnit takes integer t, integer k returns integer
    if t == 1 then
        return ca[k]
    elseif t == 2 then
        return Ca[k]
    elseif t == 3 then
        return da[k]
    elseif t == 4 then
        return Da[k]
    elseif t == 5 then
        return Fa[k]
    endif
    return fa[k]
endfunction

function LTD_PrLeft takes integer t, integer k returns integer
    if t == 1 then
        return ga[k]
    elseif t == 2 then
        return ha[k]
    elseif t == 3 then
        return Ha[k]
    elseif t == 4 then
        return ja[k]
    elseif t == 5 then
        return Ja[k]
    endif
    return Ga[k]
endfunction

function LTD_Tick takes nothing returns nothing
    local integer p = %d
    local player pl = Player(p)
    local integer flags = 0
    local integer rem = R2I(TimerGetRemaining(Xv) + 0.999)
    local integer t = 1
    local integer i
    local integer uc
    local integer left
    if Hv then
        set flags = 1
    endif
    if Ev then
        set flags = flags + 2
    endif
    if nv != ltd_nv or flags != ltd_flags or rem != ltd_rem then
        set ltd_nv = nv
        set ltd_flags = flags
        set ltd_rem = rem
        call W3S_Ev(200, nv, flags, rem)
    endif
    if ax[p + 1] != ltd_inc or qo[p + 1] != ltd_val then
        set ltd_inc = ax[p + 1]
        set ltd_val = qo[p + 1]
        call W3S_Ev(201, p, ltd_inc, ltd_val)
    endif
    if Qo[p + 1] != ltd_leak or av[p + 1] != ltd_kill then
        set ltd_leak = Qo[p + 1]
        set ltd_kill = av[p + 1]
        call W3S_Ev(204, p, ltd_leak, ltd_kill)
    endif
    if not ltd_forced and rem > 0 and not Na then
        // the map has dealt its units (the first countdown is running): replace them with the forced ones
        set ltd_forced = true
        loop
            exitwhen t > 6
            if ltd_force[t] != 0 then
                set i = 1
                loop
                    exitwhen i > Wo[t]
                    if LTD_Tier(t, i) == ltd_force[t] then
                        call SetPlayerTechMaxAllowed(pl, LTD_Tier(t, i), -1)
                    else
                        call SetPlayerTechMaxAllowed(pl, LTD_Tier(t, i), 0)
                    endif
                    set i = i + 1
                endloop
            endif
            set t = t + 1
        endloop
        set t = 1
    endif
    loop
        exitwhen t > 6
        if Na then
            // -pr: the unit dealt for this round and how many of it may still be built
            set uc = LTD_PrUnit(t, p + 1)
            set left = LTD_PrLeft(t, p + 1)
            if left < 0 then
                set left = 0
            endif
        else
            set uc = 0
            set left = 999
            set i = 1
            loop
                exitwhen i > Wo[t]
                if GetPlayerTechMaxAllowed(pl, LTD_Tier(t, i)) != 0 then
                    set uc = LTD_Tier(t, i)
                endif
                set i = i + 1
            endloop
        endif
        if uc != ltd_roll[t] or left != ltd_left[t] then
            set ltd_roll[t] = uc
            set ltd_left[t] = left
            call W3S_Ev(202, t, uc, left)
        endif
        set t = t + 1
    endloop
    if Ev and Ro != null and GetPlayerId(Ro) != ltd_win then
        set ltd_win = GetPlayerId(Ro)
        call W3S_Ev(203, ltd_win, 0, 0)
    endif
    set pl = null
endfunction

function LTD_Init takes nothing returns nothing
%s    call TimerStart(CreateTimer(), 0.25, true, function LTD_Tick)
endfunction
"""


def state_jass(player: int = 1, force_roll: tuple[str | None, ...] = ()) -> ExtraJass:
    """Блок состояния. `force_roll` — до шести кодов (по уровням; None — оставить случайный): эти юниты
    выдаются игроку вместо выпавших, как только карта раздаст свои. Для проверок и для сбора данных
    с нужным набором юнитов."""
    force = "".join(f"    set ltd_force[{t}] = '{code}'\n" for t, code in enumerate(force_roll, 1) if code)
    return ExtraJass(_STATE_GLOBALS, _STATE_FUNCTIONS % (player, force), "LTD_Init")


def _reroll_patch(seed: int = 0) -> Callable[[str], str]:
    def patch(script: str) -> str:
        """Режим -pr вместо режима по умолчанию -ph. Когда режим никто не ввёл, карта сама запускает триггер
        режима -ph (EA) из функции HT; подменяем его на триггер режима -pr (VA).

        С зерном — ещё и закрепляем выпадающие юниты: функция GU (раздача юнитов игроку перед волной в -pr)
        начинает с SetRandomSeed(зерно, волна, игрок). Одного зерна в начале партии мало: бой идёт от запуска
        к запуску чуть по-разному (ожидания в скрипте карты привязаны к реальному времени) и к следующей
        раздаче тратит разное число случайных чисел.
        """
        old, new = "call TriggerExecute(EA)", "call TriggerExecute(VA)"
        if script.count(old) != 1:
            raise ValueError(f"в скрипте карты не найдено место выбора режима по умолчанию: {old}")
        script = script.replace(old, new)
        if seed:
            head = re.compile(r"(function GU takes nothing returns nothing[\r\n]+local integer i=0[\r\n]+set bo=false)([\r\n])")
            script, n = head.subn(lambda m: f"{m.group(1)}{m.group(2)}call SetRandomSeed({int(seed)}+nv*1009+"
                                            f"GetPlayerId(hv)*31){m.group(2)}", script)
            if n != 1:
                raise ValueError("в скрипте карты не найдена функция раздачи юнитов режима -pr (GU)")
        return script
    return patch


def _no_arena_patch(script: str) -> str:
    """Без арены: условие «после волны 10 или 20 — арена» в конце волны (функция zH) всегда ложно, и карта
    идёт по обычной ветке — пауза и следующая волна."""
    head = re.compile(r"(function zH takes nothing returns boolean[\r\n]+)return\(nv==\$A\)or\(nv==20\)")
    script, n = head.subn(lambda m: m.group(1) + "return false", script)
    if n != 1:
        raise ValueError("в скрипте карты не найдено условие арены (zH)")
    return script


def _chain(patches: list[Callable[[str], str]]) -> Callable[[str], str]:
    def patch(script: str) -> str:
        for p in patches:
            script = p(script)
        return script
    return patch


def mega_setup(step_seconds: float = 0.5, draw: bool = False, force_roll: tuple[str | None, ...] = (),
               reroll: bool | None = None, seed: int = 0, arena: bool = True, **kw) -> LegionSetup:
    """Партия на Mega 3.43d7 за пророка, человек — игрок 1.

    `reroll=True` (по умолчанию) — режим -pr: перед каждой волной пророку выпадают новые шесть юнитов, и каждый
    можно построить (волна / 10) + 1 раз. `reroll=False` — режим -ph: один набор на партию, без ограничения
    числа; `force_roll` задаёт этот набор и потому включает -ph.

    `seed` — зерно случайности (0 — своё в каждой партии). С зерном в двух партиях выпадают одни и те же юниты
    (в -pr — перед каждой волной), но бой повторяется не в точности: итог волны может немного отличаться.
    Карта с зерном собирается и кэшируется отдельно (2 МБ на зерно).

    `arena=False` — без арены после волн 10 и 20: за ними сразу идёт обычная пауза перед следующей волной.
    В одиночной партии арена — бой с боссом арены, у сильной армии он часто не кончается, и партия обрывается
    (8 партий из 14 на 2026-12-07). Золота за арену тогда нет; двойное золото за волны 10 и 20 остаётся.

    Шаг игры 0,5 с — проверенный (годится и 1,0). При шаге 0,25 с ожидания в скрипте карты
    (TriggerSleepAction) растягиваются в 10–20 раз: пауза после волны длится около 30 с вместо 3.
    """
    if reroll is None:
        reroll = not force_roll
    if reroll and force_roll:
        raise ValueError("force_roll работает только в режиме -ph (reroll=False)")
    kw.setdefault("map", str(MEGA_MAP))
    kw.setdefault("launch_timeout", 60)
    kw.setdefault("fog", False)
    patches = ([_reroll_patch(seed)] if reroll else []) + ([] if arena else [_no_arena_patch])
    setup = LegionSetup(step_seconds=step_seconds, draw=draw, patch=(patches[0] if len(patches) == 1 else _chain(patches)) if patches else None,
                        patch_tag=("mega343pr" if reroll else "mega343") + ("" if arena else "-noarena"), seed=seed,
                        arena=arena, **kw)
    setup.extra = state_jass(setup.agent_player, force_roll)
    return setup
