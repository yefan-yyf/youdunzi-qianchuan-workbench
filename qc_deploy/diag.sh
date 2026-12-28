#!/bin/bash
# 油墩子千川投放助手 · 诊断包导出
# 用法：sudo bash diag.sh [--out /tmp]
# 产物：/tmp/qc-diag-<YYYYmmdd-HHMMSS>.tar.gz
set -u

APP="${QC_APP:-/opt/qc_monitor}"
OUT_DIR=/tmp
while [ $# -gt 0 ]; do
  case "$1" in
    --out)
      if [ $# -lt 2 ]; then
        echo "参数 --out 后面要跟目录，例如：--out /tmp" >&2
        exit 1
      fi
      OUT_DIR="$2"
      shift 2
      ;;
    --out=*)
      OUT_DIR="${1#*=}"
      shift
      ;;
    -h|--help)
      sed -n '2,4p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数：$1" >&2
      echo "用法：sudo bash $0 [--out /tmp]" >&2
      exit 1
      ;;
  esac
done

have() { command -v "$1" >/dev/null 2>&1; }
unavail() { echo "不可用：$*"; }

if [ "$(id -u)" -ne 0 ]; then
  echo "⚠ 当前不是 root，部分日志/配置可能读不到；建议 sudo bash $0"
fi
if ! mkdir -p "$OUT_DIR" 2>/dev/null || [ ! -w "$OUT_DIR" ]; then
  echo "✗ 输出目录不可写：$OUT_DIR" >&2
  exit 1
fi

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"

# 安全前置检查：没有可用的全量脱敏能力，就不收集/打包任何诊断数据。
if ! have python3; then
  echo "✗ 未找到 python3，无法执行全量脱敏；已中止，未生成诊断包。" >&2
  echo "  请先安装 python3 后重试（不要外发未脱敏的诊断信息）。" >&2
  exit 1
fi
if [ ! -f "$SELF_DIR/sanitize.py" ]; then
  echo "✗ 未找到全量脱敏脚本：$SELF_DIR/sanitize.py（应与 diag.sh 同目录）" >&2
  echo "  已中止，未生成诊断包。请重新解压完整安装包后再运行；不要外发未脱敏的诊断信息。" >&2
  exit 1
fi

TS="$(date +%Y%m%d-%H%M%S)"
TMP="$(mktemp -d /tmp/qc-diag.XXXXXX)" || { echo "✗ mktemp 失败" >&2; exit 1; }
PKG_TMP=""
trap 'rm -rf "$TMP"; [ -z "$PKG_TMP" ] || rm -f "$PKG_TMP"' EXIT

# ── README.txt ──────────────────────────────────────────────────────────
HOSTNAME_SHOW="$(hostname 2>/dev/null || echo unknown)"
{
  cat <<EOF
油墩子千川投放助手 · 诊断包
生成时间：$(date '+%F %T %Z')
主机名：$HOSTNAME_SHOW
安装目录：$APP

包含文件
  system.txt    系统信息（date / uname / os-release / 内存 / 磁盘 / python / systemd）
  services.txt  qc-board 服务、qc 定时器、crontab、监听端口
  journal.txt   qc-board 最近 300 行日志；qc-monitor.timer 最近 100 行
  nginx.txt     nginx 版本与完整配置（存在才收集）
  net.txt       本机看板 8899 / 80 与千川、飞书出网连通性
  cert.txt      certbot 证书列表（去掉 Private Key 行）
  config.txt    配置文件是否存在/权限 + 脱敏键值预览（不含原文）
  logs.txt      $APP/logs/*.log 每个 tail -100，总计最多 2000 行
  health.txt    qc/brand.py 品牌校验结果 + board/VERSION

脱敏说明（全量，宁可多洗不可漏洗）
  · 不打包任何原始配置文件，config.txt 只有文件权限和脱敏后的键值。
  · 所有文件生成后统一再过一遍脱敏：账户别名 → 账号1/账号2…，
    公司名 → <公司>，手机号 → <手机号>，邮箱 → <邮箱>，身份证 → <身份证>。
  · app_id / client_id / open_id / secret / token / password / api_key / Bearer / JWT
    一律 ***；12 位以上纯数字 ID（advertiser_id、room_id、aweme_id 等）→ <ID>。
  · 公网 IPv4 只保留前两段；域名只保留官方接口域名（oceanengine/feishu/douyin 等），
    其余 → <域名>；主机名 → <主机名>。
  · 外发前仍建议自己扫一眼 logs.txt，确认没有业务方额外的敏感信息。
  · 若 sanitize.py 缺失、全量脱敏失败或未完整通过，脚本会直接报错退出，不会生成诊断包。

怎么给 AI 用
  把这个压缩包发给技术支持，或直接上传给 DSH 助手，并附下面这段提示词：

  ---
  这是「油墩子千川投放助手」的服务器诊断包（已脱敏）。请帮我定位问题：
  1. 先看 system.txt / services.txt / journal.txt，判断 qc-board 服务和定时任务是否正常；
  2. 再看 net.txt 和 cert.txt，判断本机端口、域名/证书、千川与飞书出网是否正常；
  3. 结合 config.txt 的脱敏预览和 health.txt 的品牌校验结果给出原因；
  4. 输出：最可能的原因（按概率排序）、需要我执行的排查命令、修复步骤。
  我的现象是：<在这里描述：打不开看板 / 飞书收不到 / 报错文字 / 什么时候开始>
  ---
EOF
} > "$TMP/README.txt"

# ── system.txt ──────────────────────────────────────────────────────────
{
  echo "=== date ==="
  date 2>&1 || unavail "date"
  echo
  echo "=== uname -a ==="
  uname -a 2>&1 || unavail "uname"
  echo
  echo "=== /etc/os-release ==="
  if [ -r /etc/os-release ]; then cat /etc/os-release; else unavail "/etc/os-release 不存在"; fi
  echo
  echo "=== free -m ==="
  if have free; then free -m 2>&1; else unavail "free 未安装"; fi
  echo
  echo "=== df -h / ==="
  df -h / 2>&1 || unavail "df"
  echo
  echo "=== python3 -V ==="
  if have python3; then python3 -V 2>&1; else unavail "python3 未安装"; fi
  echo
  echo "=== systemctl --version（首行）==="
  if have systemctl; then systemctl --version 2>&1 | head -n1; else unavail "systemctl 未安装"; fi
} > "$TMP/system.txt"

# ── services.txt ────────────────────────────────────────────────────────
{
  echo "=== systemctl status qc-board -l --no-pager ==="
  if have systemctl; then systemctl status qc-board -l --no-pager 2>&1 || true; else unavail "systemctl 未安装"; fi
  echo
  echo "=== systemctl list-timers --all | grep -i qc ==="
  if have systemctl; then
    systemctl list-timers --all --no-pager 2>&1 | grep -i qc || echo "（没有 qc 相关 timer）"
  else
    unavail "systemctl 未安装"
  fi
  echo
  echo "=== crontab -l ==="
  if have crontab; then crontab -l 2>&1 || true; else unavail "crontab 未安装"; fi
  echo
  echo "=== ss -lntp ==="
  if have ss; then
    ss -lntp 2>&1 || true
  elif have netstat; then
    netstat -lntp 2>&1 || true
  else
    unavail "ss / netstat 都没有"
  fi
} > "$TMP/services.txt"

# ── journal.txt ─────────────────────────────────────────────────────────
{
  echo "=== journalctl -u qc-board -n 300 --no-pager ==="
  if have journalctl; then journalctl -u qc-board -n 300 --no-pager 2>&1 || true; else unavail "journalctl 未安装"; fi
  echo
  echo "=== journalctl -u qc-monitor -n 100（qc-monitor.timer 存在时才取）==="
  if have systemctl && systemctl cat qc-monitor.timer >/dev/null 2>&1; then
    if have journalctl; then journalctl -u qc-monitor -n 100 --no-pager 2>&1 || true; else unavail "journalctl 未安装"; fi
  else
    echo "qc-monitor.timer 不存在，跳过"
  fi
} > "$TMP/journal.txt"

# ── nginx.txt ───────────────────────────────────────────────────────────
{
  NGINX_BIN=""
  if have nginx; then
    NGINX_BIN="$(command -v nginx)"
  elif [ -x /usr/sbin/nginx ]; then
    NGINX_BIN=/usr/sbin/nginx
  fi
  if [ -n "$NGINX_BIN" ]; then
    echo "=== nginx -v ==="
    "$NGINX_BIN" -v 2>&1 || true
    echo
    echo "=== nginx -T（最多保留 1MB；ssl_certificate_key 只保留路径）==="
    "$NGINX_BIN" -T 2>&1 | head -c 1048576 || true
    echo
  else
    echo "未安装 nginx，跳过"
  fi
} > "$TMP/nginx.txt"

# ── net.txt ─────────────────────────────────────────────────────────────
{
  echo "=== 本机与出网 HTTP 状态码（curl -m 8）==="
  for url in \
    "http://127.0.0.1:8899/login" \
    "http://127.0.0.1/" \
    "https://open.oceanengine.com" \
    "https://api.feishu.cn"
  do
    if have curl; then
      code="$(curl -m 8 -s -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true)"
      echo "$url -> ${code:-000}"
    else
      echo "$url -> 不可用：curl 未安装"
    fi
  done
} > "$TMP/net.txt"

# ── cert.txt ────────────────────────────────────────────────────────────
{
  echo "=== certbot certificates（已去掉 Private Key 行）==="
  if have certbot; then
    certbot certificates 2>/dev/null | grep -v 'Private Key' || true
  else
    echo "未安装 certbot"
  fi
} > "$TMP/cert.txt"

# ── config.txt（绝不输出原配置）──────────────────────────────────────────
if have python3; then
  python3 - "$APP" > "$TMP/config.txt" <<'PY'
import json
import os
import pwd
import grp
import stat
import sys

app = sys.argv[1]

SENS = ("app_secret", "secret", "token", "password", "passwd",
        "api_key", "apikey", "private_key", "credential", "open_id")
ID_KEYS = ("app_id", "client_id")


def fmt_perm(path):
    st = os.stat(path)
    try:
        uid = pwd.getpwuid(st.st_uid).pw_name
    except Exception:
        uid = str(st.st_uid)
    try:
        gid = grp.getgrgid(st.st_gid).gr_name
    except Exception:
        gid = str(st.st_gid)
    return "%04o %s:%s" % (stat.S_IMODE(st.st_mode), uid, gid)


def is_sensitive(key):
    k = key.lower()
    return any(s in k for s in SENS)


def walk(obj, prefix):
    if isinstance(obj, dict):
        for k in sorted(obj, key=lambda x: str(x)):
            v = obj[k]
            p = prefix + "." + str(k) if prefix else str(k)
            if isinstance(v, dict):
                print("  %s = <object>" % p)
                walk(v, p)
            elif isinstance(v, list):
                print("  %s = <list n=%d>" % (p, len(v)))
                for i, item in enumerate(v[:3]):
                    if isinstance(item, (dict, list)):
                        walk(item, "%s[%d]" % (p, i))
                    else:
                        print("  %s[%d] = <%s>" % (p, i, type(item).__name__))
            elif is_sensitive(str(k)):
                print("  %s = ***" % p)
            elif str(k).lower() in ID_KEYS or any(
                    str(k).lower().endswith("_" + i) for i in ID_KEYS):
                print("  %s = <id len=%d>" % (p, len(str(v))))
            elif isinstance(v, str):
                print("  %s = <str len=%d>" % (p, len(v)))
            else:
                print("  %s = %r" % (p, v))
    elif isinstance(obj, list):
        print("  %s = <list n=%d>" % (prefix, len(obj)))


print("说明：本文件只含文件权限和脱敏预览，原始配置未打包。")
print()

files = [
    ("config/feishu.json", os.path.join(app, "config", "feishu.json")),
    ("qc/app.json", os.path.join(app, "qc", "app.json")),
    ("board/board.json", os.path.join(app, "board", "board.json")),
]
for rel, path in files:
    print("=== %s ===" % rel)
    if not os.path.exists(path):
        print("不存在")
        print()
        continue
    print("权限：%s" % fmt_perm(path))
    print("大小：%d 字节" % os.path.getsize(path))
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except PermissionError:
        print("读取失败：权限不足（请用 sudo 运行 diag.sh）")
        print()
        continue
    except Exception as e:
        print("解析失败：%s（不输出原文）" % type(e).__name__)
        print()
        continue
    print("脱敏预览（字符串值不打印原文）：")
    walk(data, "")
    print()

print("=== config/accounts.json ===")
p = os.path.join(app, "config", "accounts.json")
if not os.path.exists(p):
    print("不存在")
else:
    print("权限：%s" % fmt_perm(p))
    print("大小：%d 字节" % os.path.getsize(p))
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        accounts = data.get("accounts", []) if isinstance(data, dict) else data
        if not isinstance(accounts, list):
            accounts = []
        print("账户数量：%d" % len(accounts))
        for i, item in enumerate(accounts):
            # v3.7.15：别名/adv 不再输出，只留序号（全量脱敏时日志里的别名会被替换成「账号N」）
            print("  [%d] 已配置" % (i + 1))
    except PermissionError:
        print("读取失败：权限不足（请用 sudo 运行 diag.sh）")
    except Exception as e:
        print("解析失败：%s（不输出原文）" % type(e).__name__)
PY
else
  {
    echo "python3 不可用，无法生成脱敏预览。"
    for f in "config/feishu.json" "qc/app.json" "board/board.json" "config/accounts.json"; do
      p="$APP/$f"
      echo "=== $f ==="
      if [ -e "$p" ]; then
        ls -l "$p" 2>&1 || true
      else
        echo "不存在"
      fi
    done
  } > "$TMP/config.txt"
fi

# ── logs.txt ────────────────────────────────────────────────────────────
{
  echo "=== $APP/logs/*.log（每个 tail -100，总计最多 2000 行）==="
  FOUND=0
  for f in "$APP"/logs/*.log; do
    [ -f "$f" ] || continue
    FOUND=1
    echo
    echo "===== $(basename "$f") ====="
    tail -n 100 "$f" 2>&1 || true
  done
  if [ "$FOUND" -eq 0 ]; then
    echo "（没有找到 .log 文件）"
  fi
} | head -n 2000 > "$TMP/logs.txt"

# ── health.txt ──────────────────────────────────────────────────────────
{
  echo "=== python3 $APP/qc/brand.py ==="
  if [ -f "$APP/qc/brand.py" ] && have python3; then
    ( cd "$APP" && python3 "$APP/qc/brand.py" ) 2>&1
    echo "退出码：$?"
  else
    unavail "qc/brand.py 不存在或 python3 不可用"
  fi
  echo
  echo "=== $APP/board/VERSION ==="
  if [ -f "$APP/board/VERSION" ]; then
    cat "$APP/board/VERSION" 2>&1 || true
  else
    echo "无 VERSION 文件"
  fi
} > "$TMP/health.txt"

# ── 全量脱敏（v3.7.15：别名/公司名/手机号/邮箱/ID/IP/域名/主机名/密钥）────────
# 安全边界：全量脱敏失败、未完整通过或无法确认完成时一律中止，
# 不打包、不生成任何可外发包（不再退回不完整的基础脱敏）。
SAN_OUT="$TMP/.sanitize.out"
SAN_ERR="$TMP/.sanitize.err"
python3 "$SELF_DIR/sanitize.py" "$TMP" --app "$APP" \
  --hostname "$(hostname 2>/dev/null || true)" >"$SAN_OUT" 2>"$SAN_ERR"
SAN_RC=$?
if [ "$SAN_RC" -ne 0 ]; then
  echo "--- sanitize.py 输出（失败，仅供参考）---" >&2
  if [ -s "$SAN_OUT" ]; then cat "$SAN_OUT" >&2; fi
  if [ -s "$SAN_ERR" ]; then cat "$SAN_ERR" >&2; fi
  echo "✗ 全量脱敏失败（退出码 ${SAN_RC}），已中止；未生成诊断包，请勿外发任何诊断文件。" >&2
  echo "  请检查 python3 / sanitize.py 是否完整、磁盘是否有空间，处理后重试。" >&2
  exit 1
fi
# sanitize.py 对单个文件处理失败目前只告警且退出码仍为 0；这里按最坏情况处理。
if grep -q '脱敏失败' "$SAN_OUT" "$SAN_ERR" 2>/dev/null; then
  if [ -s "$SAN_ERR" ]; then cat "$SAN_ERR" >&2; fi
  echo "✗ 全量脱敏未完整通过（有文件脱敏失败），已中止；未生成诊断包，请勿外发。" >&2
  echo "  请检查磁盘空间/文件权限后重试；如仍失败，把上面的错误信息发给开发者。" >&2
  exit 1
fi
# 必须看到 sanitize.py 明确输出完成确认，避免脚本损坏/被替换时静默放行。
if ! grep -q '全量脱敏完成' "$SAN_OUT"; then
  if [ -s "$SAN_ERR" ]; then cat "$SAN_ERR" >&2; fi
  echo "✗ 未收到全量脱敏完成确认（sanitize.py 可能损坏或被替换），已中止；未生成诊断包，请勿外发。" >&2
  echo "  请重新解压完整安装包后再运行。" >&2
  exit 1
fi
if [ -s "$SAN_OUT" ]; then cat "$SAN_OUT"; fi
if [ -s "$SAN_ERR" ]; then cat "$SAN_ERR" >&2; fi

# ── 打包（仅在全量脱敏成功且确认完成后执行）──────────────────────────────
PKG="$OUT_DIR/qc-diag-$TS.tar.gz"
PKG_TMP="$PKG.part"
if ! tar czf "$PKG_TMP" -C "$TMP" \
  README.txt system.txt services.txt journal.txt nginx.txt net.txt \
  cert.txt config.txt logs.txt health.txt; then
  echo "✗ 打包失败：$PKG" >&2
  echo "  未生成诊断包。" >&2
  exit 1
fi
if [ ! -s "$PKG_TMP" ]; then
  echo "✗ 打包失败：产物为空：$PKG" >&2
  echo "  未生成诊断包。" >&2
  exit 1
fi

# 超过 5MB 就再截断一次（正常不会触发）
SIZE="$(wc -c < "$PKG_TMP" | tr -d '[:space:]')"
if [ "${SIZE:-0}" -gt 5242880 ]; then
  echo "⚠ 诊断包 ${SIZE} 字节超过 5MB，截断日志后重打"
  head -n 500 "$TMP/logs.txt" > "$TMP/logs.txt.cut" && mv "$TMP/logs.txt.cut" "$TMP/logs.txt"
  head -c 262144 "$TMP/nginx.txt" > "$TMP/nginx.txt.cut" && mv "$TMP/nginx.txt.cut" "$TMP/nginx.txt"
  if ! tar czf "$PKG_TMP" -C "$TMP" \
    README.txt system.txt services.txt journal.txt nginx.txt net.txt \
    cert.txt config.txt logs.txt health.txt; then
    echo "✗ 截断后重新打包失败：$PKG" >&2
    echo "  未生成诊断包。" >&2
    exit 1
  fi
  SIZE="$(wc -c < "$PKG_TMP" | tr -d '[:space:]')"
fi

if ! mv -f "$PKG_TMP" "$PKG"; then
  echo "✗ 诊断包落盘失败：$PKG" >&2
  echo "  未生成诊断包。" >&2
  exit 1
fi
PKG_TMP=""

echo "诊断包大小：$(awk -v s="${SIZE:-0}" 'BEGIN{printf "%.1f KB", s/1024}')"
echo "已生成：$PKG —— 把这个文件发给技术支持 / DSH 助手即可。"
