"""Legion TD под обвязкой warcraftsim.

warcraftsim умеет вшивать свою JASS-обвязку только в стандартные «мили»-карты. Здесь она вшивается
в кастомную карту: те же глобальные переменные и функции обвязки плюс вызов W3S_Init() в конце main,
но без замен MeleeStartingAI / MeleeInitVictoryDefeat (их в карте нет). Победу обвязка не судит
(victory="none"): исход определяет сама карта.

Карта собирается в кэш warcraftsim под тем ключом, под которым её ищет GameInstance, поэтому сам
warcraftsim менять не нужно.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from warcraftsim import paths
from warcraftsim.data.mapbuild import (HarnessConfig, MapBuildError, _split_harness, harness_source, lambda_repl,
                                       pjass_check)
from warcraftsim.data.mpq import MpqArchive, MpqError
from warcraftsim.data.wgc import Wgc, WgcSlot
from warcraftsim.runtime import wine

from .mpqpatch import replace_file
from warcraftsim.runtime.display import NATIVE_DISPLAY
from warcraftsim.runtime.instance import GameInstance, GameSetup, Slot, _winpath

DEFAULT_MAP = Path(os.environ.get("LTD_MAP", Path.home() / "Projects" / "warcraftsim" / "LegionTD X3 2.9(p).w3x"))

# Правка скрипта карты до вшивания обвязки: (скрипт) -> скрипт. Меняет поведение самой карты
# (старт без чата и т.п.); входит в ключ кэша через `patch_tag`.
ScriptPatch = Callable[[str], str]


@dataclass(frozen=True)
class ExtraJass:
    """Свой JASS, вшиваемый в карту вместе с обвязкой: глобальные переменные, функции (им доступны
    и переменные карты, и функции обвязки вроде W3S_Ev) и имя функции, запускаемой в конце main."""

    globals: str
    functions: str
    init: str


def inject_custom(script: str, cfg: HarnessConfig, extra: ExtraJass | None = None, seed: int = 0) -> str:
    """Скрипт карты с вшитой полной обвязкой (w3sim.j), без «мили»-замен.

    `seed` — зерно случайности игры: ставится в конце main, до первых случайных решений карты (юниты пророка
    выпадают на 18-й секунде). Две партии с одним зерном и одинаковыми приказами идут одинаково.
    """
    j = script.replace("\r\n", "\n")
    glob, body = _split_harness(harness_source(), cfg)
    start = (f"call SetRandomSeed({int(seed)})\n" if seed else "") + 'call ExecuteFunc("W3S_Init")\n'
    if extra is not None:
        glob += extra.globals.strip("\n") + "\n"
        body += "\n" + extra.functions.strip("\n") + "\n"
        start += f'call ExecuteFunc("{extra.init}")\n'

    def sub_once(pattern: str, repl, text: str, what: str) -> str:
        out, n = re.subn(pattern, repl, text, count=1, flags=re.M)
        if n != 1:
            raise MapBuildError(f"скрипт карты: не найдено: {what}")
        return out

    main_head = "function main takes nothing returns nothing"
    if re.search(r"^endglobals\s*$", j, flags=re.M) and re.search(r"^" + main_head + r"$", j, flags=re.M):
        j = sub_once(r"^endglobals\s*$", lambda_repl(glob + "endglobals\n" + body), j, "конец блока globals")
        # последняя строка main: в этой карте RunInitializationTriggers встроен оптимизатором, поэтому
        # цепляемся не за его вызов, а за конец функции. ExecuteFunc — новый поток JASS со своим лимитом
        # операций: main этой карты огромный, и прямой вызов W3S_Init обрывался по лимиту
        return sub_once(r"(^" + main_head + r"\n(?:.*\n)*?)(^endfunction)",
                        lambda m: m.group(1) + start + m.group(2), j, "функция main")
    # Скрипт сжат оптимизатором: операторы идут подряд без переводов строк (Legion TD Mega 3.43). Правим по
    # подстрокам: глобальные — перед endglobals, функции обвязки — перед main, вызов — перед концом main.
    g, m = j.find("endglobals"), j.find(main_head)
    if g < 0 or m < 0:
        raise MapBuildError("скрипт карты: не найдены endglobals или main")
    end = j.find("endfunction", m)
    return (j[:g] + "\n" + glob + j[g:m] + "\n" + body + "\n" + j[m:end] + "\n" + start + j[end:])


def build_custom_map(source: Path, dest: Path, cfg: HarnessConfig, patch: ScriptPatch | None = None,
                     check: bool = True, extra: ExtraJass | None = None, seed: int = 0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # карту могут собирать сразу несколько потоков
    shutil.copyfile(source, tmp)
    try:
        name = "war3map.j"
        with MpqArchive(tmp) as m:
            if name not in m:  # часть карт держит скрипт в папке Scripts
                name = "Scripts\\war3map.j"
            script = m.read(name).decode("latin-1").replace("\r\n", "\n")
        if patch is not None:
            script = patch(script)
        out = inject_custom(script, cfg, extra, seed)
        if check:
            pjass_check(out.replace("\r", "\n"))  # в сжатых скриптах встречается одиночный \r как перевод строки
        data = out.replace("\n", "\r\n").encode("latin-1")
        try:
            with MpqArchive(tmp, writable=True) as m:
                m.write(name, data)
        except MpqError:  # защищённый архив StormLib открывает только для чтения
            replace_file(tmp, name, data)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


@dataclass
class LegionSetup(GameSetup):
    """Одна партия Legion TD: агент — человек в слоте `agent_slot`."""

    agent_slot: int = 0  # слот в .wgc
    # Номер игрока в самой игре: человек из слота 0 оказывается игроком 1 (синим); так показали наблюдения
    # 2026-12-05, причина не выяснена. По этому номеру обвязка принимает приказы.
    agent_player: int = 1
    # В .wgc указывается только слот человека. Компьютеров (слоты 8 и 9: короли и крипы) карта создаёт сама;
    # если перечислить их или занять пустые слоты компьютерами, игра карту не загружает (проверено 2026-12-05).
    computer_slots: Sequence[int] = ()
    total_slots: int = 10
    fill_slots: bool = False
    patch: ScriptPatch | None = None
    patch_tag: str = ""
    pjass: bool = True
    extra: ExtraJass | None = None  # свой JASS рядом с обвязкой (для Mega — ltd.mega.STATE_JASS)
    arena: bool = True  # карта проводит арену после волн 10 и 20 (False — отключена правкой, см. ltd.mega)
    mercs: float = 0.0  # масштаб суммы случайных наёмников вместе с волной (0 — без них, см. ltd.mega)

    def __post_init__(self):
        self.map = str(self.map if Path(self.map).exists() else DEFAULT_MAP)
        self.slots = (Slot("agent", "human"),)
        self.warm_spare = False
        self.engine_restart = False  # перезапуск — новым процессом: карта не рассчитана на RestartGame

    @property
    def agent_players(self) -> tuple[int, ...]:
        return (self.agent_player,)

    def harness_config(self) -> HarnessConfig:
        return HarnessConfig(self.step_seconds, self.agent_players, self.max_game_seconds, victory="none",
                             send_destructables=False, obs_full=self.obs_full)

    def wgc(self, map_path: str) -> Wgc:
        slots = []
        for i in range(self.total_slots):  # все слоты карты по порядку, как в лобби
            if i == self.agent_slot:
                slots.append(WgcSlot.user(i, "human", team=0))
            elif i in self.computer_slots or self.fill_slots:
                slots.append(WgcSlot.computer(i, "human", "normal", team=0 if i in (1, 2, 3, 8) else 1))
        return Wgc(map_path, slots, game_speed=self.wgc_speed, flags=0 if self.fog_enabled else 1)

    def map_key(self, source: str | None = None) -> str:
        import hashlib
        base = super().map_key(source)
        jass = hashlib.sha1(repr(self.extra).encode()).hexdigest()[:8] if self.extra else ""
        if self.patch is not None:  # текст правки скрипта тоже в ключе: иначе после её изменения берётся старая карта
            import inspect
            source = getattr(self.patch, "source", None) or inspect.getsource(self.patch)  # у цепочки правок — тексты всех
            jass += hashlib.sha1(source.encode()).hexdigest()[:8]
        extra = f"ltd:{jass}:{self.seed}:{self.patch_tag}:{self.agent_slot}:{self.agent_player}:{tuple(self.computer_slots)}:{Path(self.map).stat().st_size}"
        return hashlib.sha1((base + extra).encode()).hexdigest()[:12]

    def ensure_map(self) -> Path:
        cached = paths.CACHE_DIR / "maps" / f"{self.map_key()}.w3x"
        if not cached.exists():
            build_custom_map(Path(self.map), cached, self.harness_config(), self.patch, check=self.pjass,
                             extra=self.extra, seed=self.seed)
        return cached


PRESSKEY = Path(__file__).resolve().parent.parent / "tools" / "win" / "presskey.exe"


class LegionGame(GameInstance):
    """GameInstance для кастомной карты.

    После загрузки кастомной карты игра 1.29 стоит на экране «Press any key to continue» и не начинает
    партию (у «мили»-карт этого экрана нет). Пока обвязка не вышла на связь, раз в `key_period` секунд
    окну игры посылается нажатие клавиши: tools/win/presskey.exe, запущенный в том же префиксе Wine.
    """

    key_first = 3.0
    key_period = 1.5

    def _launch_once(self):
        stop = threading.Event()

        def presser():
            if stop.wait(self.key_first):
                return
            while not stop.is_set() and self._conn is None:
                try:
                    subprocess.run(["wine", _winpath(PRESSKEY), "1"], env=wine.wine_env(self.prefix), timeout=30,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.SubprocessError):
                    pass
                stop.wait(self.key_period)

        thread = threading.Thread(target=presser, name=f"presskey-{self.name}", daemon=True)
        thread.start()
        try:
            return super()._launch_once()
        finally:
            stop.set()

    _closed = False

    def close(self) -> None:
        """Закрыть игру — один раз. Базовый close() убивает все процессы префикса Wine, а префикс у партий
        с одним именем общий: повторный вызов (его делает `__del__`, когда старый объект игры собирается
        сборщиком мусора — обычно уже после запуска следующей партии) убивал новую игру."""
        if self._closed:
            return
        self._closed = True
        super().close()

    def start(self):
        if not self._display:
            self._display = NATIVE_DISPLAY if not paths.LINUX else self._display
        return super().start()


def legion_game(setup: LegionSetup, name: str = "ltd", timeout: float = 180.0) -> LegionGame:
    if not PRESSKEY.exists():
        raise FileNotFoundError(f"нет {PRESSKEY}: i686-w64-mingw32-gcc -O2 -static -o presskey.exe presskey.c")
    setup.ensure_map()
    return LegionGame(setup, name=name, timeout=timeout)
