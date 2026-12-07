cd $HOME/Projects/legiontd-llm
# Первый ночной запуск (final_good, 02:00) упёрся в лимит времени на 15-й эпохе из 30: оценки занимали до 20 минут.
# Повтор с короткими оценками, оба обучения доходят до конца расписания.
PAUSE_COLLECT=1 RESUME=0 GOOD=1 BASELINES=0 EVAL_EVERY=3 EVAL_SAMPLES=40 MAX_MINUTES=80 tools/night.sh final_good2 now 10m 30 40 > runs/final_good2.out 2>&1
PAUSE_COLLECT=1 BASELINES=0 EVAL_EVERY=2 EVAL_SAMPLES=40 MAX_MINUTES=110 tools/night.sh final now 10m 20 40 > runs/final.out 2>&1
