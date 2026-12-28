#!/bin/bash
# 日预算预警：每半小时一轮（cron: 5,35 * * * *）
#
# 为什么单独拆出来：预算预警只读本地快照 + 对 ≥60% 的计划实时回读 ad/detail，
# 不打报表接口，很轻；半小时一次能在计划撞线前就把「要不要加预算」提醒出来，
# 不必等整点巡检。整点巡检（run_hourly.sh）不再调它，避免同一条重复推。
set -u
export TZ=Asia/Shanghai
export PYTHONIOENCODING=utf-8
export LANG=C.UTF-8

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
mkdir -p logs

ts() { date '+%F %T'; }
LOG="logs/budget-$(date +%Y%m).log"

# 静默时段（与巡检共用 board.json 的 feishu_quiet：默认 00:00–07:30，网页「推送设置」可改）
# 每轮现读 quiet_hours.py，读不到用默认 0 450；开始>结束跨零点，开始=结束表示不静默
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
mins=$((10#$(date +%H) * 60 + 10#$(date +%M)))
QUIET_START_MIN=0
QUIET_END_MIN=450
QH="$ROOT/board/quiet_hours.py"
[ -f "$QH" ] || QH="$ROOT/../qc_board/quiet_hours.py"
if [ -f "$QH" ]; then
  q_bounds=$(python3 "$QH" 2>/dev/null)
  if [ -n "$q_bounds" ]; then
    set -- $q_bounds
    case "${1:-}" in ''|*[!0-9]*) ;; *) QUIET_START_MIN=$1 ;; esac
    case "${2:-}" in ''|*[!0-9]*) ;; *) QUIET_END_MIN=$2 ;; esac
  fi
fi
QUIET=0
if [ $FORCE -eq 0 ]; then
  if [ "$QUIET_START_MIN" -lt "$QUIET_END_MIN" ]; then
    [ $mins -ge $QUIET_START_MIN ] && [ $mins -lt $QUIET_END_MIN ] && QUIET=1
  elif [ "$QUIET_START_MIN" -gt "$QUIET_END_MIN" ]; then
    { [ $mins -ge $QUIET_START_MIN ] || [ $mins -lt $QUIET_END_MIN ]; } && QUIET=1
  fi
fi
if [ $QUIET -eq 1 ]; then
  exit 0
fi

exec 9>qc/monitor/budget.flock
if ! flock -n 9; then
  echo "[$(ts)] 上一轮仍在跑，跳过" >> "$LOG"
  exit 0
fi

out=$(python3 qc/budget_alert.py 2>&1)
rc=$?
echo "[$(ts)] ===== rc=$rc =====" >> "$LOG"
echo "$out" >> "$LOG"

if [ $rc -ne 0 ]; then
  echo "[$(ts)] ✗ 日预算预警失败：budget_alert.py 退出码 ${rc}" >> "$LOG"
  exit "$rc"
fi

find logs -name 'budget-*.log' -mtime +90 -delete 2>/dev/null
exit 0
