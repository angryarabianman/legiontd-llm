#!/bin/bash
# Долгий сбор корпуса с присмотром: гоняет tools/run_bot.py mix и перезапускает его, если он завершился или
# за 10 минут не прибавилось ни одной партии.
#   nohup tools/collect.sh [копий] > runs/collect.out 2>&1 &
# Переменные: WAVES (волн в партии, по умолчанию 10), NO_ARENA=1 (без арены после волн 10 и 20),
# MERCS (случайные наёмники вместе с волной: масштаб суммы, например MERCS=1; по умолчанию без них),
# CORPUS (файл корпуса, по умолчанию runs/corpus.jsonl). Сбор на 20 волн:
#   WAVES=20 NO_ARENA=1 CORPUS=runs/corpus20.jsonl nohup tools/collect.sh 8 > runs/collect20.out 2>&1 &
# Остановить: pkill -f collect.sh; pkill -f "run_bot.py mix"
# При перезапуске убиваются ВСЕ копии игры на машине (и чужие прогоны тоже): по имени копии их не отличить.
R=$(cd "$(dirname "$0")/.." && pwd)
W=${WARCRAFTSIM_DIR:-$HOME/Projects/warcraftsim}
N=${1:-8}
OUT=${CORPUS:-$R/runs/corpus.jsonl}
case "$OUT" in /*) ;; *) OUT=$R/$OUT ;; esac
EXTRA="--waves ${WAVES:-10}"
[ "${NO_ARENA:-0}" = 1 ] && EXTRA="$EXTRA --no-arena"
[ -n "${MERCS:-}" ] && [ "${MERCS}" != 0 ] && EXTRA="$EXTRA --mercs $MERCS"
mkdir -p "$R/runs"
count() { [ -f "$OUT" ] && wc -l < "$OUT" | tr -d ' ' || echo 0; }
cd "$W" || exit 1
while true; do
  echo "$(date '+%F %T') запуск сбора, партий в корпусе: $(count)"
  caffeinate -i .venv/bin/python "$R/tools/run_bot.py" mix --games 200000 --parallel "$N" --name col $EXTRA --out "$OUT" >> "$R/runs/collect.log" 2>&1 &
  pid=$!
  last=$(count)
  while kill -0 $pid 2>/dev/null; do
    sleep 600
    now=$(count)
    if [ "$now" = "$last" ]; then
      echo "$(date '+%F %T') за 10 минут партий не прибавилось ($now): перезапуск"
      kill $pid 2>/dev/null
      break
    fi
    last=$now
  done
  sleep 3
  pkill -f "Warcraft III.exe"; pkill -f wineserver
  sleep 5
done
