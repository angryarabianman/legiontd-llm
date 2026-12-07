#!/bin/bash
# Обучение по расписанию на том, что собрано к этому моменту, и игра обученной модели в симуляторе.
#   nohup tools/night.sh ИМЯ ЧЧ:ММ [размер] [эпох] [партий на оценку] > runs/ИМЯ.out 2>&1 &
# Ждёт указанного времени, копирует корпус в runs/ИМЯ/corpus.jsonl (сбор при этом продолжается), учит модель,
# потом модель играет с целью G0 и без цели (с отбором допустимых действий) и с целью G0 без отбора (--raw), для сравнения столько же партий играет табличный бот.
# Итог — runs/ИМЯ/summary.txt.
# ЧЧ:ММ может быть словом now — начать сразу.
# GOOD=1 — учить только на хороших партиях снимка: дошли до 10-й волны и пропустили не больше 20 крипов.
# RESUME=0 — с PAUSE_COLLECT=1 не запускать сбор в конце (если следом идёт ещё один прогон).
# BASELINES=0 — не играть партии табличного и случайного ботов.
# MAX_MINUTES=240 — обучение не дольше стольких минут (берётся лучшая точка к этому времени).
# EVAL_EVERY=2, EVAL_SAMPLES=200 — как часто (в эпохах) и на скольких паузах оценивать: оценка к концу обучения
# занимает до 20 минут на 200 паузах (модель пишет длинные ходы), из-за неё final_good 2026-12-07 успел 15 эпох из 30.
# PAUSE_COLLECT=1 — на время обучения и игры остановить сбор корпуса (tools/collect.sh) и запустить его снова в
# конце: вместе со сбором обучение идёт в 10 раз медленнее (4 тыс. токенов/с вместо 38 тыс., замер 2026-12-06).
R=$(cd "$(dirname "$0")/.." && pwd)
W=${WARCRAFTSIM_DIR:-$HOME/Projects/warcraftsim}
NAME=$1; AT=$2; SIZE=${3:-10m}; EPOCHS=${4:-10}; GAMES=${5:-24}
D=$R/runs/$NAME
mkdir -p "$D"
if [ "$AT" != now ]; then
  now=$(date +%s); target=$(date -j -f "%Y-%m-%d %H:%M" "$(date +%Y-%m-%d) $AT" +%s)
  [ "$target" -le "$now" ] && target=$((target + 86400))
  echo "жду до $AT ($(( (target - now) / 60 )) мин)"
  sleep $((target - now))
fi
cat "$R"/runs/corpus*.jsonl > "$D/corpus.jsonl"
if [ "${GOOD:-0}" = 1 ]; then
  echo "$(date '+%F %T') партий всего: $(wc -l < "$D/corpus.jsonl"), оставляю хорошие"
  "$W/.venv/bin/python" - "$D/corpus.jsonl" <<'PYEOF'
import json, sys
lines = open(sys.argv[1]).read().splitlines()
def good(g):
    p = g["pauses"]
    return len(p) >= 10 and g.get("winner") is None and sum(x["wave"]["leaks"] for x in p) <= 20
open(sys.argv[1], "w").write("".join(l + "\n" for l in lines if good(json.loads(l))))
PYEOF
fi
echo "$(date '+%F %T') партий в снимке корпуса: $(wc -l < "$D/corpus.jsonl")"
if [ "${PAUSE_COLLECT:-0}" = 1 ]; then
  pkill -f collect.sh; pkill -f "run_bot.py mix"; sleep 3
  pkill -f "Warcraft III.exe"; pkill -f wineserver; sleep 5
  echo "$(date '+%F %T') сбор остановлен на время обучения"
fi
cd "$W" || exit 1
PY="caffeinate -i .venv/bin/python"
$PY "$R/tools/pretrain.py" --data "$D/corpus.jsonl" --size "$SIZE" --epochs "$EPOCHS" --eval-every "${EVAL_EVERY:-2}" --eval-samples "${EVAL_SAMPLES:-200}" --max-minutes "${MAX_MINUTES:-0}" --out "$D" 2>&1 | grep -v -i warning
{
  cat "$D/report.txt"
  echo
  echo "Игра в симуляторе, $GAMES партий по 10 волн:"
  $PY "$R/tools/play_model.py" "$D/model.pt" --games "$GAMES" --parallel 4 --goal 0 --name "pm$NAME" --out "$D/play_g0.jsonl" 2>&1 | grep "^итог"
  $PY "$R/tools/play_model.py" "$D/model.pt" --games "$GAMES" --parallel 4 --goal -1 --name "pm$NAME" --out "$D/play_nogoal.jsonl" 2>&1 | grep "^итог"
  $PY "$R/tools/play_model.py" "$D/model.pt" --games "$GAMES" --parallel 4 --goal 0 --raw --name "pm$NAME" --out "$D/play_g0_raw.jsonl" 2>&1 | grep "^итог"
  [ "${BASELINES:-1}" = 1 ] && $PY "$R/tools/play_model.py" --baseline table --games "$GAMES" --parallel 4 --name "pm$NAME" --out "$D/play_table.jsonl" 2>&1 | grep "^итог"
  [ "${BASELINES:-1}" = 1 ] && $PY "$R/tools/play_model.py" --baseline random --games "$GAMES" --parallel 4 --name "pm$NAME" --out "$D/play_random.jsonl" 2>&1 | grep "^итог"
} > "$D/summary.txt" 2>&1
echo "$(date '+%F %T') готово: $D/summary.txt"
if [ "${PAUSE_COLLECT:-0}" = 1 ] && [ "${RESUME:-1}" = 1 ]; then
  nohup "$R/tools/collect.sh" 8 >> "$R/runs/collect.out" 2>&1 &
  echo "$(date '+%F %T') сбор запущен снова"
fi
