#!/bin/bash
# ночь 2026-12-06/07: сначала модель на хороших партиях, потом на всём корпусе; сбор запускается снова в конце
cd $HOME/Projects/legiontd-llm
PAUSE_COLLECT=1 RESUME=0 GOOD=1 MAX_MINUTES=90 tools/night.sh final_good 02:00 10m 30 40 > runs/final_good.out 2>&1
PAUSE_COLLECT=1 BASELINES=0 MAX_MINUTES=180 tools/night.sh final now 10m 20 40 > runs/final.out 2>&1
