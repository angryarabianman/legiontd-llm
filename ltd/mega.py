"""Legion TD Mega 3.43d7: запуск и блок состояния, вшиваемый в карту.

Наблюдение обвязки не содержит того, что знает только скрипт карты: номер волны, идёт ли она, сколько
до следующей, доход, какие юниты выпали пророку, кончилась ли партия. Блок STATE_JASS читает
переменные карты (имена сжаты оптимизатором, разобраны 2026-12-06) и сообщает их изменения
событиями обвязки с номерами 200+ (W3S_Ev), так что они приходят в `Observation.events`.
"""

from __future__ import annotations

from pathlib import Path

from .sim import ExtraJass, LegionSetup

MEGA_MAP = Path.home() / "wc3" / "maps-dl" / "mega343" / "mega.w3x"

# Номера событий блока состояния (поля a, b, c)
EV_LEVEL = 200  # a=номер волны (nv), b=биты: 1 — волна идёт (Hv), 2 — партия кончилась (Ev), c=секунд до волны (Xv)
EV_ECON = 201  # a=игрок, b=доход (ax), c=стоимость построенного (qo)
EV_ROLL = 202  # a=игрок, b=уровень 1–6, c=код юнита, который разрешён игроку на этом уровне (0 — никакой)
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

function LTD_Tick takes nothing returns nothing
    local integer p = %d
    local player pl = Player(p)
    local integer flags = 0
    local integer rem = R2I(TimerGetRemaining(Xv) + 0.999)
    local integer t = 1
    local integer i
    local integer uc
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
    if not ltd_forced and rem > 0 then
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
        set uc = 0
        set i = 1
        loop
            exitwhen i > Wo[t]
            if GetPlayerTechMaxAllowed(pl, LTD_Tier(t, i)) != 0 then
                set uc = LTD_Tier(t, i)
            endif
            set i = i + 1
        endloop
        if uc != ltd_roll[t] then
            set ltd_roll[t] = uc
            call W3S_Ev(202, p, t, uc)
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


def mega_setup(step_seconds: float = 0.5, draw: bool = False, force_roll: tuple[str | None, ...] = (),
               **kw) -> LegionSetup:
    """Партия на Mega 3.43d7 за пророка (режим по умолчанию -ph), человек — игрок 1.

    Шаг игры 0,5 с — проверенный (годится и 1,0). При шаге 0,25 с ожидания в скрипте карты
    (TriggerSleepAction) растягиваются в 10–20 раз: пауза после волны длится около 30 с вместо 3.
    """
    kw.setdefault("map", str(MEGA_MAP))
    kw.setdefault("launch_timeout", 60)
    kw.setdefault("fog", False)
    setup = LegionSetup(step_seconds=step_seconds, draw=draw, patch_tag="mega343", **kw)
    setup.extra = state_jass(setup.agent_player, force_roll)
    return setup
