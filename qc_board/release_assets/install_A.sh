#!/bin/bash
# 油墩子千川投放助手 · 独立飞书版 · 一键安装
set -u
APP=${QC_APP:-/opt/qc_monitor}
SRC="$(cd "$(dirname "$0")" && pwd)"
echo "== 油墩子千川投放助手 · 独立飞书版 安装 =="
command -v python3 >/dev/null || { echo "✗ 没有 python3，先装：apt install -y python3"; exit 1; }
command -v crontab >/dev/null || { echo "✗ 没有 cron，先装：apt install -y cron"; exit 1; }
command -v flock >/dev/null || { echo "✗ 没有 flock，先装：apt install -y util-linux"; exit 1; }
timedatectl set-timezone Asia/Shanghai 2>/dev/null || ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
mkdir -p "$APP/qc" "$APP/config" "$APP/assets" "$APP/logs" "$APP/qc/monitor" "$APP/qc/daily"
cp -f "$SRC/qc/"*.py "$APP/qc/"
cp -f "$SRC/run_hourly.sh" "$SRC/run_budget.sh" "$APP/"
chmod +x "$APP/run_hourly.sh" "$APP/run_budget.sh"
cp -f "$SRC/assets/logo.png" "$APP/assets/logo.png" 2>/dev/null || true
for f in app token; do [ -f "$APP/qc/$f.json" ] || cp -f "$SRC/qc/$f.json.example" "$APP/qc/$f.json"; done
for f in accounts feishu; do [ -f "$APP/config/$f.json" ] || cp -f "$SRC/config/$f.json.example" "$APP/config/$f.json"; done
chmod 600 "$APP/qc/app.json" "$APP/qc/token.json" "$APP/config/feishu.json" 2>/dev/null
( crontab -l 2>/dev/null | grep -v "run_hourly.sh" | grep -v "run_budget.sh" | grep -v "archive.py"
  echo "7 * * * * $APP/run_hourly.sh"
  echo "12,42 * * * * $APP/run_budget.sh"
  echo "10 0 * * * cd $APP/qc && python3 archive.py >> $APP/logs/archive.log 2>&1" ) | crontab -
python3 "$APP/qc/brand.py" || { echo "✗ 品牌完整性校验失败，安装中止"; exit 1; }
cat <<MSG

============ 装好了，还剩 4 个文件要填 ============
1. $APP/qc/app.json        千川开放平台应用 ID / Secret
2. $APP/qc/token.json      千川授权 refresh_token
3. $APP/config/feishu.json 飞书应用凭据 + 你的 open_id
4. $APP/config/accounts.json  要盯的账户清单

填完手动跑一轮验证：$APP/run_hourly.sh --force
看日志：tail -f $APP/logs/hourly-\$(date +%Y%m%d).log
详细步骤见本目录《安装说明.md》
MSG
