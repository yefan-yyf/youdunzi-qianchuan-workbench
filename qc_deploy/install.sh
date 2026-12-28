#!/bin/bash
# 千川五账户巡检 · 服务器一键安装
# 用法：sudo bash install.sh [--no-cron]
set -u

APP=/opt/qc_monitor
SRC="$(cd "$(dirname "$0")" && pwd)"
QC_FORCE="${QC_FORCE:-0}"
NO_CRON=0
for arg in "$@"; do
  case "$arg" in
    --no-cron) NO_CRON=1 ;;
    --force)   QC_FORCE=1 ;;
  esac
done

die() { echo "✗ $*" >&2; exit 1; }
ok()  { echo "✓ $*"; }

# 预检：只在有 FAIL（退出码 1）时拦截；仅 WARN（退出码 2）继续
if [ -f "$SRC/preflight.sh" ]; then
  bash "$SRC/preflight.sh"
  _PF=$?
  if [ "$_PF" -eq 1 ]; then
    echo "预检有 FAIL 项，加 --force 可跳过（不建议）"
    [ "$QC_FORCE" = "1" ] || exit 1
  fi
fi

echo "== 1/6 环境检查"
command -v python3 >/dev/null || die "没有 python3，先装：apt install -y python3"
python3 -c 'import sys; assert sys.version_info >= (3, 6)' || die "python3 需要 3.6 以上"
command -v flock >/dev/null || die "没有 flock，先装：apt install -y util-linux"
command -v crontab >/dev/null || die "没有 crontab，先装：apt install -y cron"
ok "python3 $(python3 -V 2>&1 | awk '{print $2}')、flock、cron 都在"

echo "== 2/6 时区（必须，否则「今日」会差 8 小时）"
if command -v timedatectl >/dev/null; then
  timedatectl set-timezone Asia/Shanghai 2>/dev/null
else
  ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
fi
ok "当前时间 $(date '+%F %T %Z')"

echo "== 3/6 检查配置"
for f in app.json token.json feishu.json; do
  [ -f "$SRC/config/$f" ] || die "缺 config/$f（参考 config/${f}.example）"
done
python3 - "$SRC/config/feishu.json" <<'PY' || exit 1
import json, sys
c = json.load(open(sys.argv[1], encoding="utf-8"))
bad = [k for k in ("app_id", "app_secret", "open_id")
       if not (c.get(k) or "").strip() or str(c.get(k)).startswith("填")]
if bad:
    sys.exit("feishu.json 这些字段没填：%s" % ", ".join(bad))
print("✓ feishu.json 字段齐全")
PY

echo "== 4/6 安装到 $APP"
mkdir -p "$APP/qc/monitor" "$APP/config" "$APP/logs"
cp -f "$SRC/qc/"*.py "$APP/qc/"
cp -f "$SRC/run_hourly.sh" "$APP/run_hourly.sh"
# 把排障脚本一并装进 APP，用户以后不用回解压目录
for f in preflight.sh diag.sh sanitize.py; do
  [ -f "$SRC/$f" ] && cp -f "$SRC/$f" "$APP/" || true
done
chmod +x "$APP/preflight.sh" "$APP/diag.sh" 2>/dev/null || true
chmod +x "$APP/run_hourly.sh"
cp -f "$SRC/config/feishu.json" "$APP/config/feishu.json"
cp -f "$SRC/config/app.json"   "$APP/qc/app.json"
cp -f "$SRC/config/token.json" "$APP/qc/token.json"
if [ -f "$SRC/config/wallet_base.json" ] && [ ! -f "$APP/qc/monitor/wallet_base.json" ]; then
  cp -f "$SRC/config/wallet_base.json" "$APP/qc/monitor/wallet_base.json"
  ok "共享钱包台账已初始化"
elif [ -f "$APP/qc/monitor/wallet_base.json" ]; then
  ok "共享钱包台账已存在，保留不覆盖"
fi
chmod 600 "$APP/config/feishu.json" "$APP/qc/app.json" "$APP/qc/token.json"
chmod 700 "$APP/config"
ok "文件已就位（密钥 600 权限）"

echo "== 5/6 飞书凭据自检"
cd "$APP" || die "进不去 $APP"
python3 qc/notify.py --selftest || die "飞书凭据不可用，见上面的错误信息"
ok "飞书凭据通了"

echo "== 6/6 配定时任务"
if [ "$NO_CRON" -eq 1 ]; then
  echo "  跳过（--no-cron），手动跑：$APP/run_hourly.sh"
else
  ( crontab -l 2>/dev/null | grep -v "qc_monitor/run_hourly.sh"
    echo "5 * * * * $APP/run_hourly.sh" ) | crontab -
  crontab -l | grep qc_monitor | sed 's/^/  /'
  ok "每小时第 5 分钟执行"
fi

cat <<EOF

============ 装好了 ============
目录：$APP
出问题先跑：sudo bash $APP/diag.sh   （解压目录删了也能跑）
手动跑一轮：$APP/run_hourly.sh
看日志：    tail -f $APP/logs/hourly-\$(date +%Y%m%d).log
只验发送：  cd $APP && python3 qc/notify.py --dry
先发一轮试试（会真的推到飞书）：
  $APP/run_hourly.sh && tail -20 $APP/logs/hourly-\$(date +%Y%m%d).log

⚠️ 最后一步必须做：把这台 Mac 上的定时任务停掉，
   否则两边各刷各的 refresh_token，会互相踢掉授权。
EOF
