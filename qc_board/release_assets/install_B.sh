#!/bin/bash
# 油墩子千川投放助手 · 独立看板版 · 一键安装
set -u
APP=${QC_APP:-/opt/qc_monitor}
PORT=${QC_BOARD_PORT:-80}
SRC="$(cd "$(dirname "$0")" && pwd)"
QC_FORCE="${QC_FORCE:-0}"
for arg in "$@"; do
  [ "$arg" = "--force" ] && QC_FORCE=1
done
echo "== 油墩子千川投放助手 · 独立看板版 安装 =="
# 预检：只在有 FAIL（退出码 1）时拦截；仅 WARN（退出码 2）继续
if [ -f "$SRC/preflight.sh" ]; then
  bash "$SRC/preflight.sh"
  _PF=$?
  if [ "$_PF" -eq 1 ]; then
    echo "预检有 FAIL 项，加 --force 可跳过（不建议）"
    [ "$QC_FORCE" = "1" ] || exit 1
  fi
fi
command -v python3 >/dev/null || { echo "✗ 没有 python3，先装：apt install -y python3"; exit 1; }
command -v systemctl >/dev/null || { echo "✗ 没有 systemd（需要 systemd 系统）"; exit 1; }
timedatectl set-timezone Asia/Shanghai 2>/dev/null || true
mkdir -p "$APP/board/web" "$APP/qc" "$APP/config" "$APP/logs" "$APP/qc/monitor" "$APP/qc/daily"
cp -f "$SRC/board/"*.py "$APP/board/"
cp -f "$SRC/board/web/"* "$APP/board/web/"
cp -f "$SRC/qc/"*.py "$APP/qc/"
# 把排障脚本一并装进 APP，用户以后不用回解压目录
for f in preflight.sh diag.sh sanitize.py; do
  [ -f "$SRC/$f" ] && cp -f "$SRC/$f" "$APP/" || true
done
chmod +x "$APP/preflight.sh" "$APP/diag.sh" 2>/dev/null || true
for f in app token; do [ -f "$APP/qc/$f.json" ] || cp -f "$SRC/qc/$f.json.example" "$APP/qc/$f.json"; done
[ -f "$APP/config/accounts.json" ] || cp -f "$SRC/config/accounts.json.example" "$APP/config/accounts.json"
[ -f "$APP/board/board.json" ]    || cp -f "$SRC/board/board.json.example"    "$APP/board/board.json"
chmod 600 "$APP/qc/app.json" "$APP/qc/token.json" 2>/dev/null
python3 "$APP/qc/brand.py" || { echo "✗ 品牌完整性校验失败，安装中止"; exit 1; }
UNIT=/etc/systemd/system/qc-board.service
cat > "$UNIT" <<UEOF
[Unit]
Description=QC Qianchuan Board（油墩子千川投放助手）
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP/board
Environment=QC_BOARD_SNAP=$APP/qc/monitor
Environment=QC_BOARD_WEB=$APP/board/web
Environment=QC_BOARD_CONF=$APP/board/board.json
Environment=QC_BOARD_PORT=$PORT
Environment=QC_ALLOW_WRITE=1
Environment=PYTHONPATH=$APP/qc
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP/board/board.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UEOF
systemctl daemon-reload
systemctl enable --now qc-board 2>/dev/null || systemctl start qc-board
cat <<MSG

============ 装好了，还需要填写 3 个文件 ============
出问题先跑：sudo bash $APP/diag.sh   （解压目录删了也能跑）
1. $APP/qc/app.json        千川开放平台应用 ID / Secret
2. $APP/qc/token.json      千川授权 refresh_token
3. $APP/config/accounts.json  账户清单

看板登录密码无需手改 board.json：首次打开看板时按页面提示设置（至少 8 位），设置后自动进入。
填完重启：systemctl restart qc-board
打开看板：http://<服务器IP>:$PORT/
详细步骤见本目录《安装说明.md》
MSG
