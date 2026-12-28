#!/bin/bash
# 每小时一轮：拉 5 个千川账户 → 逐户推送飞书
# cron: 5 * * * *
# 另含预警/故障告警：静默时段默认 00:00-07:30（网页「推送设置」可改，board.json feishu_quiet）；
# 默认 P0 仍可穿透，其余级别攒到时段结束后补发
set -u
export TZ=Asia/Shanghai
export PYTHONIOENCODING=utf-8
export LANG=C.UTF-8

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
mkdir -p logs qc/monitor

# 与 systemd 的 qc-board 用同一套路径（否则预警会读 board/monitor 旧快照 + 旧缓存，
# 出现「数据停在几天前」「计划名只剩 计划·末6位」）。
export QC_BOARD_SNAP="${QC_BOARD_SNAP:-$ROOT/qc/monitor}"
export QC_BOARD_CONF="${QC_BOARD_CONF:-$ROOT/board/board.json}"
export QC_BOARD_WEB="${QC_BOARD_WEB:-$ROOT/board/web}"
export PYTHONPATH="${PYTHONPATH:-$ROOT/qc}"

LOG="logs/hourly-$(date +%Y%m%d).log"
ts() { date '+%F %T'; }

# 品牌完整性校验（运行期）：名称 / logo / 宠物形象被移除或篡改就不跑。
# 版本 A 没有看板常驻进程，巡检脚本是唯一会定期执行的东西，所以校验放这里。
if ! python3 qc/brand.py --quiet >> "$LOG" 2>&1; then
  echo "[$(ts)] ✗ 品牌完整性校验失败，「油墩子千川投放助手」名称 / logo / 宠物形象被移除或篡改，本轮中止" >> "$LOG"
  python3 qc/brand.py >> "$LOG" 2>&1
  exit 1
fi

# 静默时段：默认 00:00–07:30 不推送飞书（数据照常采集，否则早上第一条会把整夜当一轮，误报激增/断流）
# 时段可在网页「账号设置 → 推送设置」里改（board.json 的 feishu_quiet），这里每轮现读
# quiet_hours.py（读不到就用默认 0 450）。开始<结束为普通区间，开始>结束跨零点（如 23:00→08:00），
# 开始=结束表示不静默。P0 是否穿透由 feishu_notify 按同一份配置决定。
# 临时要推：./run_hourly.sh --force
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
QUIET_START_HM=$(printf '%02d:%02d' $((QUIET_START_MIN/60)) $((QUIET_START_MIN%60)))
QUIET_END_HM=$(printf '%02d:%02d' $((QUIET_END_MIN/60)) $((QUIET_END_MIN%60)))
QUIET=0
if [ $FORCE -eq 0 ]; then
  if [ "$QUIET_START_MIN" -lt "$QUIET_END_MIN" ]; then
    [ $mins -ge $QUIET_START_MIN ] && [ $mins -lt $QUIET_END_MIN ] && QUIET=1
  elif [ "$QUIET_START_MIN" -gt "$QUIET_END_MIN" ]; then
    { [ $mins -ge $QUIET_START_MIN ] || [ $mins -lt $QUIET_END_MIN ]; } && QUIET=1
  fi
fi

# 全局文件锁：上一轮没跑完就跳过本轮
# （脚本内另有 900 秒锁，两层一起防共享钱包台账被重复扣减）
exec 9>qc/monitor/hourly.flock
if ! flock -n 9; then
  echo "[$(ts)] 上一轮仍在运行，本轮跳过" >> "$LOG"
  exit 0
fi

echo "[$(ts)] ===== 开始 =====" >> "$LOG"

NOTIFY="$ROOT/board/feishu_notify.py"
[ -f "$NOTIFY" ] || NOTIFY="$ROOT/../qc_board/feishu_notify.py"

out=$(python3 qc/monitor_multi.py 2>&1)
rc=$?
echo "$out" >> "$LOG"

if [ $rc -ne 0 ]; then
  echo "[$(ts)] ✗ 关键采集失败：monitor_multi.py 退出码 ${rc}；本轮不执行业务预警与业务推送（避免推送旧快照），仅保留故障/授权通知；最终退出码 ${rc}" >> "$LOG"
  # 采集失败时只发故障/授权通知（--faults-only 不读业务数据，避免推送旧快照）。
  # 原 quiet/force 原样透传；通知失败只记日志，不能覆盖原采集退出码。
  FAULT_ARGS=(--send --faults-only)
  [ $FORCE -eq 1 ] && FAULT_ARGS+=(--force)
  [ $QUIET -eq 1 ] && FAULT_ARGS+=(--quiet)
  if [ -f "$NOTIFY" ]; then
    if ! python3 "$NOTIFY" "${FAULT_ARGS[@]}" >> "$LOG" 2>&1; then
      echo "[$(ts)] 警告：故障/授权通知失败（不改变采集退出码 ${rc}）" >> "$LOG"
    fi
  else
    echo "[$(ts)] 警告：未找到 feishu_notify.py，跳过故障/授权通知（不改变采集退出码 ${rc}）" >> "$LOG"
  fi
  exit "$rc"
fi

# 脚本内锁判定本轮跳过时，不要推送上一轮的旧消息
if printf '%s' "$out" | grep -q "本次跳过"; then
  echo "[$(ts)] 本轮被脚本内锁跳过，不推送" >> "$LOG"
  exit 0
fi

# 预警 / 故障告警（v2）：业务预警每小时扫；故障 = 每周一次只读探测 + 授权倒计时。
# 静默时段里 P0 默认穿透、其余由 feishu_notify 按同一份 feishu_quiet 配置过滤；失败只记日志，不中断本轮。
ALERT_ARGS=(--send)
[ $FORCE -eq 1 ] && ALERT_ARGS+=(--force)
[ $QUIET -eq 1 ] && ALERT_ARGS+=(--quiet)
if ! python3 "$NOTIFY" "${ALERT_ARGS[@]}" >> "$LOG" 2>&1; then
  echo "[$(ts)] 警告：预警/故障告警失败（不中断本轮）" >> "$LOG"
fi

if [ $QUIET -eq 1 ]; then
  echo "[$(ts)] 静默时段（${QUIET_START_HM}-${QUIET_END_HM}），数据已采集，不推送" >> "$LOG"
  exit 0
fi

python3 qc/notify.py >> "$LOG" 2>&1
nrc=$?
echo "[$(ts)] notify 退出码 $nrc" >> "$LOG"

# v2.2 素材审核巡检：计划可能「投放中」但素材被拒审，单独推一条，同日同素材去重
python3 qc/material_audit.py >> "$LOG" 2>&1
mrc=$?
echo "[$(ts)] material_audit 退出码 $mrc" >> "$LOG"

# v2.2 成本保障（赔付）预估：只写缓存供看板显示，不单独推送
python3 qc/cost_guard.py >> "$LOG" 2>&1
grc=$?
echo "[$(ts)] cost_guard 退出码 $grc" >> "$LOG"

# 日预算进度预警已独立成 run_budget.sh（每半小时，cron 5,35），这里不再重复跑

# 日志只留 30 天
find logs -name 'hourly-*.log' -mtime +30 -delete 2>/dev/null

exit 0
