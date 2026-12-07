#!/bin/bash
# Два окна игры: первое — случайный бот, второе — модель.
# Параметры — как у tools/watch_duel.py: --speed 5, --waves 10, --left random|table|model, --right ...
HERE="$(cd "$(dirname "$0")" && pwd)"
cd ~/Projects/warcraftsim && exec .venv/bin/python "$HERE/watch_duel.py" "$@"
