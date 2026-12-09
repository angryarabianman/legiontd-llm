#!/bin/bash
# Долгий сбор боёв на случайных полях (tools/lab.py) с присмотром: запуски по часу, поочерёдно без наёмников
# и с ними; если запуск упал или его игры убиты, начинается следующий.
#   nohup tools/collect_lab.sh [копий] > runs/collect_lab.out 2>&1 &
# Переменные: LAB_WAVES (диапазон волн, по умолчанию 11-29), LAB_OUT (файл, по умолчанию runs/lab.jsonl),
# LAB_MERCS (масштаб суммы наёмников в «чётных» запусках, по умолчанию 1; 0 — всегда без них).
# Остановить: pkill -f collect_lab.sh; pkill -f "lab.py --out"
# Свои копии игры (имя lab*) скрипт не убивает: их закрывает сам lab.py. tools/collect.sh при перезапуске
# убивает все копии игры на машине, в том числе эти, — тогда текущий запуск срывается и начинается новый.
R=$(cd "$(dirname "$0")/.." && pwd)
W=${WARCRAFTSIM_DIR:-$HOME/Projects/warcraftsim}
N=${1:-2}
OUT=${LAB_OUT:-$R/runs/lab.jsonl}
case "$OUT" in /*) ;; *) OUT=$R/$OUT ;; esac
mkdir -p "$R/runs"
count() { [ -f "$OUT" ] && wc -l < "$OUT" | tr -d ' ' || echo 0; }
cd "$W" || exit 1
k=0
while true; do
  mercs=0
  [ $((k % 2)) = 1 ] && mercs=${LAB_MERCS:-1}
  echo "$(date '+%F %T') запуск $k (наёмники $mercs), записей в файле: $(count)"
  caffeinate -i .venv/bin/python "$R/tools/lab.py" --out "$OUT" --battles 1000000 --minutes 60 --parallel "$N" \
    --waves "${LAB_WAVES:-11-29}" --mercs "$mercs" >> "$R/runs/collect_lab.log" 2>&1
  k=$((k + 1))
  sleep 5
done
