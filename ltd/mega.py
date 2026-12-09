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
EV_MERCS = 205  # a=номер волны, b=код наёмника, c=сколько таких вышло на игрока вместе с волной (правка mercs)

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


# Случайные наёмники вместе с волной (mega_setup(mercs=...)). Карта держит купленных наёмников до старта волны
# в области ожидания: наёмник, посланный правой командой, — юнит игрока 10 в области sE; триггер «Warp Summons»
# (LR, на волнах 1–4 — mR) на старте волны переносит всех таких на полосы левой команды, в одиночной партии —
# на полосу агента. LTD_Mercs вызывается из функции старта волны прямо перед этим триггером и создаёт в sE
# случайный набор на сумму в дереве; что создано, сообщает событиями EV_MERCS.
# Сумма: в 30% волн ничего; в 50% — (30 + 12 × волна) × 0,3…1,2 (сколько дерева игрок добывает за волну и мог бы
# послать); в 20% — × 1,5…3,5 (копил несколько волн). Всё умножается на масштаб (%d — масштаб в процентах).
# Состав: случайная верхняя граница по цене (то много дешёвых, то несколько дорогих), дальше случайные наёмники
# не дороже остатка. Таблица наёмников — по возрастанию цены.
_MERC_GLOBALS = """
integer array ltd_mcode
integer array ltd_mcost
integer array ltd_mcnt
integer ltd_mn = 0
integer ltd_mseed = 0
"""

_MERC_FUNCTIONS = """
function LTD_Mercs takes nothing returns nothing
    local integer budget = 30 + 12 * nv
    local integer roll
    local integer hi
    local integer i = 1
    local integer tries = 0
    local unit u
    if ltd_mseed != 0 then
        call SetRandomSeed(ltd_mseed + nv * 7919)
    endif
    set roll = GetRandomInt(1, 100)
    if roll <= 30 then
        set budget = 0
    elseif roll <= 80 then
        set budget = budget * GetRandomInt(30, 120) / 100
    else
        set budget = budget * GetRandomInt(150, 350) / 100
    endif
    set budget = budget * %d / 100
    loop
        exitwhen i > ltd_mn
        set ltd_mcnt[i] = 0
        set i = i + 1
    endloop
    set hi = GetRandomInt(1, ltd_mn)
    loop
        exitwhen budget < ltd_mcost[1] or tries >= 120
        set i = GetRandomInt(1, hi)
        if ltd_mcost[i] <= budget then
            set u = CreateUnit(Player(10), ltd_mcode[i], GetRandomReal(GetRectMinX(sE), GetRectMaxX(sE)), GetRandomReal(GetRectMinY(sE), GetRectMaxY(sE)), 270.)
            call SetUnitUserData(u, 5)
            set budget = budget - ltd_mcost[i]
            set ltd_mcnt[i] = ltd_mcnt[i] + 1
        endif
        set tries = tries + 1
    endloop
    set i = 1
    loop
        exitwhen i > ltd_mn
        if ltd_mcnt[i] > 0 then
            call W3S_Ev(205, nv, ltd_mcode[i], ltd_mcnt[i])
        endif
        set i = i + 1
    endloop
    set u = null
endfunction
"""


# «Лаборатория» (mega_setup(lab=True)): управление партией из Python для боёв на случайных полях (tools/lab.py).
# Карта умеет всё нужное сама — это её отладочные команды (-level X, -pause, -start, -heal, -foodmax), но они
# вводятся в чат, а чата у обвязки нет. Поэтому команды идут через «почтовый ящик»: Python ставит золото и
# дерево неиспользуемому игроку 20 (команда обвязки SetResources), LTD_Lab раз в 0,1 с читает золото как номер
# команды, дерево — как аргумент, выполняет и обнуляет золото. %d — номер игрока-агента.
# Отсчёт до волны останавливается не паузой таймера, а перезапуском на 100000 с (LAB_PAUSE): после PauseTimer и
# ResumeTimer истёкший таймер Xv показывает остаток 80 с, и конец волны определяется неверно (проверено).
LAB_BOX = 20  # игрок-«почтовый ящик»
LAB_LEVEL, LAB_PAUSE, LAB_START, LAB_HEAL, LAB_FOOD, LAB_ALLOW, LAB_CLEAR = 1, 2, 3, 4, 5, 6, 7
# LAB_HEAL: король лечится сразу и дальше каждые 0,1 с — без улучшений он гибнет от пропусков уже на средних
# волнах, а партия должна выдержать сотни боёв. LAB_CLEAR: убрать оставшихся крипов (-clear) — когда все они
# уже убиты или пропущены, ждать, пока король добьёт пропущенных, незачем.
_LAB_GLOBALS = """
boolean ltd_heal = false
"""
_LAB_FUNCTIONS = """
function LTD_Explode takes nothing returns nothing
    call ExplodeUnitBJ(GetEnumUnit())
endfunction

function LTD_Lab takes nothing returns nothing
    local player box = Player(20)
    local player pl = Player(%d)
    local integer cmd = GetPlayerState(box, PLAYER_STATE_RESOURCE_GOLD)
    local integer arg = GetPlayerState(box, PLAYER_STATE_RESOURCE_LUMBER)
    local integer t = 1
    local integer i
    if cmd != 0 then
        call SetPlayerState(box, PLAYER_STATE_RESOURCE_GOLD, 0)
        if cmd == 1 then
            // next wave is number arg (the map's -level)
            set nv = arg - 1
        elseif cmd == 2 then
            // hold the countdown to the next wave: restart it for a very long time. Not PauseTimer (the map's
            // -pause): after PauseTimer / ResumeTimer the expired timer reports its old timeout as remaining
            call StartTimerBJ(Xv, false, 100000.)
        elseif cmd == 3 then
            // the wave starts in a second (-start)
            call StartTimerBJ(Xv, false, 1.)
        elseif cmd == 4 then
            // the team's king back to full health (-healw), now and on every tick from here on
            set ltd_heal = true
        elseif cmd == 7 then
            // remove the creeps still alive (-clear)
            call ForGroupBJ(jx, function LTD_Explode)
        elseif cmd == 5 then
            call SetPlayerState(pl, PLAYER_STATE_RESOURCE_FOOD_CAP, arg)
        elseif cmd == 6 then
            // every prophet unit may be built (mode -ph only)
            loop
                exitwhen t > 6
                set i = 1
                loop
                    exitwhen i > Wo[t]
                    call SetPlayerTechMaxAllowed(pl, LTD_Tier(t, i), -1)
                    set i = i + 1
                endloop
                set t = t + 1
            endloop
        endif
    endif
    if ltd_heal and not Ev then
        call SetUnitLifePercentBJ(Bb, 100)
        call SetUnitManaPercentBJ(Bb, 100)
    endif
    set box = null
    set pl = null
endfunction
"""


def _merc_table() -> list[tuple[str, int]]:
    """Наёмники карты (код, цена в дереве) по возрастанию цены."""
    import json
    data = json.loads((Path(__file__).parent / "data" / "mega.json").read_text(encoding="utf-8"))
    return sorted(((c, data["units"][c]["lumber"]) for c in data["mercenaries"]), key=lambda x: (x[1], x[0]))


def state_jass(player: int = 1, force_roll: tuple[str | None, ...] = (), mercs: float = 0.0, seed: int = 0,
               lab: bool = False) -> ExtraJass:
    """Блок состояния. `force_roll` — до шести кодов (по уровням; None — оставить случайный): эти юниты
    выдаются игроку вместо выпавших, как только карта раздаст свои. Для проверок и для сбора данных
    с нужным набором юнитов. `mercs` — масштаб суммы случайных наёмников вместе с волной (0 — без них).
    `lab` — команды «лаборатории» (см. _LAB_FUNCTIONS)."""
    init = "".join(f"    set ltd_force[{t}] = '{code}'\n" for t, code in enumerate(force_roll, 1) if code)
    glob, before, after = _STATE_GLOBALS, "", ""
    if mercs:
        table = _merc_table()
        init += "".join(f"    set ltd_mcode[{i}] = '{code}'\n    set ltd_mcost[{i}] = {cost}\n"
                        for i, (code, cost) in enumerate(table, 1))
        init += f"    set ltd_mn = {len(table)}\n    set ltd_mseed = {int(seed)}\n"
        glob += _MERC_GLOBALS
        before = _MERC_FUNCTIONS % round(mercs * 100)
    if lab:
        init += "    call TimerStart(CreateTimer(), 0.1, true, function LTD_Lab)\n"
        glob += _LAB_GLOBALS
        after = _LAB_FUNCTIONS % player  # после LTD_Tier, перед LTD_Init
    functions = _STATE_FUNCTIONS % (player, init)
    cut = functions.index("function LTD_Init")
    return ExtraJass(glob, before + functions[:cut] + after + functions[cut:], "LTD_Init")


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


def _mercs_patch(script: str) -> str:
    """Случайные наёмники вместе с волной: в функции старта волны (hH), прямо перед триггером переноса наёмников
    на полосы (LR при волне >= 5, иначе mR), вызывается LTD_Mercs из блока состояния — она создаёт наёмников
    в области ожидания, и карта сама выводит их на полосу, как купленных противником."""
    head = re.compile(r"(call Fc\(2\)([\r\n]+))(if\(nv>=5\)then[\r\n]+call TriggerExecute\(LR\))")
    script, n = head.subn(lambda m: f'{m.group(1)}call ExecuteFunc("LTD_Mercs"){m.group(2)}{m.group(3)}', script)
    if n != 1:
        raise ValueError("в скрипте карты не найден перенос наёмников на старте волны (hH: TriggerExecute(LR))")
    return script


def _chain(patches: list[Callable[[str], str]]) -> Callable[[str], str]:
    import inspect

    def patch(script: str) -> str:
        for p in patches:
            script = p(script)
        return script
    patch.source = "".join(inspect.getsource(p) for p in patches)  # в ключ кэша карты (LegionSetup.map_key)
    return patch


def mega_setup(step_seconds: float = 0.5, draw: bool = False, force_roll: tuple[str | None, ...] = (),
               reroll: bool | None = None, seed: int = 0, arena: bool = True, mercs: float = 0.0,
               lab: bool = False, **kw) -> LegionSetup:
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

    `mercs` — случайные наёмники вместе с каждой волной, как от противника (0 — без них; 1.0 — сумма в дереве
    примерно такая, какую игрок добывает за волну, см. _MERC_FUNCTIONS; число — масштаб суммы). Состав и сумма
    случайны; с `seed` они повторяются от партии к партии. Что вышло, приходит событиями EV_MERCS и попадает в
    итог волны (`WaveReport.sent`), а не в состояние перед ходом: до старта волны наёмников не видно.

    `lab=True` — «лаборатория» для боёв на случайных полях (tools/lab.py): в карту вшиваются команды «следующая
    волна — номер N», «остановить отсчёт», «начать волну», «вылечить короля», «предел еды», «разрешить всех
    юнитов пророка» и «убрать оставшихся крипов» (см. _LAB_FUNCTIONS и ltd.match.Match.lab). Обычно вместе с reroll=False и arena=False.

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
    patches = (([_reroll_patch(seed)] if reroll else []) + ([] if arena else [_no_arena_patch])
               + ([_mercs_patch] if mercs else []))
    tag = (("mega343pr" if reroll else "mega343") + ("" if arena else "-noarena") + ("-mercs" if mercs else "")
           + ("-lab" if lab else ""))
    setup = LegionSetup(step_seconds=step_seconds, draw=draw, patch=_chain(patches) if patches else None,
                        patch_tag=tag, seed=seed, arena=arena, mercs=mercs, **kw)
    setup.extra = state_jass(setup.agent_player, force_roll, mercs, seed, lab)
    return setup
