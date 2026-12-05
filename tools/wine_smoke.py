"""Проверка Wine на этой машине без файлов игры.

Запуск (из venv warcraftsim):
    ~/Projects/warcraftsim/.venv/bin/python tools/wine_smoke.py

Что проверяется теми же функциями, которыми warcraftsim запускает игру:
  1. создаётся префикс Wine (wineboot), папки пользователя в нём — обычные, а не ссылки на ~/Documents;
  2. в реестр импортируются настройки (regedit);
  3. префикс клонируется (cp -ac на macOS);
  4. w3launch.exe вшивает w3shim.dll в 32-битный процесс, и DLL пишет лог через диск Z:.

Игру это не запускает: вместо неё берётся 32-битный cmd.exe из самого Wine.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

RUNTIME = Path("/tmp/w3smoke-runtime")
os.environ["WARCRAFTSIM_RUNTIME"] = str(RUNTIME)

from warcraftsim import paths  # noqa: E402
from warcraftsim.runtime import wine  # noqa: E402
from warcraftsim.runtime.display import Xvfb  # noqa: E402
from warcraftsim.runtime.instance import SHIM_DIR, _winpath  # noqa: E402


def step(name: str) -> float:
    print(f"== {name}", flush=True)
    return time.time()


def main() -> int:
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    prefix = wine.template_prefix()
    prefix.parent.mkdir(parents=True)
    display = Xvfb(320, 240)
    env = wine.wine_env(prefix, DISPLAY=display.display)
    try:
        t = step("wineboot")
        r = subprocess.run(["wine", "wineboot", "-i"], env=env, capture_output=True, text=True, timeout=600)
        subprocess.run(["wineserver", "-w"], env=env, check=False, timeout=600)
        print(f"   код {r.returncode}, {time.time() - t:.1f} с")
        if r.returncode or not (prefix / "system.reg").exists():
            print(r.stderr[-2000:])
            return 1

        step("папки пользователя")
        wine._unlink_home_folders(prefix)
        docs = wine.documents_dir(prefix)
        links = [p for p in (prefix / "drive_c" / "users").rglob("*") if p.is_symlink()]
        print(f"   Documents: {docs.parent} существует={docs.parent.is_dir()}, ссылок осталось: {len(links)}")
        if links or not docs.parent.is_dir():
            return 1

        step("regedit")
        reg = prefix / "drive_c" / "warcraftsim.reg"
        reg.write_text(wine._reg_file({"": wine.GAME_SETTINGS, "\\Video": wine.VIDEO_SETTINGS}), encoding="utf-16")
        subprocess.run(["wine", "regedit", "/S", "C:\\warcraftsim.reg"], env=env, check=True, timeout=300,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["wineserver", "-w"], env=env, check=False, timeout=300)
        ok = '"maxfps"=dword:00002710' in (prefix / "user.reg").read_text(encoding="latin-1")
        print(f"   настройки в user.reg: {ok}")
        if not ok:
            return 1

        t = step("клонирование префикса")
        (prefix / ".warcraftsim-template").write_text("ok\n")
        inst = wine.clone_prefix("smoke")
        print(f"   {inst} за {time.time() - t:.1f} с")

        t = step("вшивание DLL в 32-битный процесс")
        log = RUNTIME / "shim.log"
        ienv = wine.wine_env(inst, DISPLAY=display.display, W3SIM_LOG=_winpath(log), W3SIM_PORT="1")
        r = subprocess.run(["wine", _winpath(SHIM_DIR / "w3launch.exe"), _winpath(SHIM_DIR / "w3shim.dll"),
                            "C:\\windows\\syswow64\\cmd.exe", "/c", "echo", "injected-ok"],
                           env=ienv, capture_output=True, text=True, timeout=300)
        wine.kill_prefix(inst)
        print(f"   код {r.returncode}, {time.time() - t:.1f} с, вывод: {r.stdout.strip()!r}")
        text = log.read_text(errors="replace") if log.exists() else ""
        print("   лог DLL:", text.strip().splitlines()[:3] or "нет")
        if "attached" not in text:
            print(r.stderr[-2000:])
            return 1
    finally:
        wine.kill_prefix(prefix)
        display.close()
    print(f"OK (Linux={paths.LINUX})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
