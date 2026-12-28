#!/bin/bash
# 油墩子千川投放助手 · 安装前预检（只读，不修改系统）
# 用法：sudo bash preflight.sh [--domain your-domain.com]
# 退出码：0 全过 / 1 有 FAIL / 2 只有 WARN
set -u

PASS=0
WARN=0
FAIL=0

_pass() { PASS=$((PASS + 1)); echo "[PASS] $*"; }
_warn() { WARN=$((WARN + 1)); echo "[WARN] $*"; }
_fail() { FAIL=$((FAIL + 1)); echo "[FAIL] $*"; }

DOMAIN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain)
      if [ $# -lt 2 ]; then
        echo "参数 --domain 后面要跟域名，例如：--domain your-domain.com" >&2
        exit 1
      fi
      DOMAIN="$2"
      shift 2
      ;;
    --domain=*)
      DOMAIN="${1#*=}"
      shift
      ;;
    -h|--help)
      sed -n '2,5p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数：$1" >&2
      echo "用法：sudo bash $0 [--domain your-domain.com]" >&2
      exit 1
      ;;
  esac
done

echo "== 油墩子千川投放助手 · 安装前预检 =="
echo "时间：$(date '+%F %T %Z')"

# ── 1. 权限 ─────────────────────────────────────────────────────────────
if [ "$(id -u)" -eq 0 ]; then
  _pass "权限：root"
else
  _fail "权限：当前是 $(id -un)，请用 sudo bash $0 运行"
fi

# ── 2. systemd ──────────────────────────────────────────────────────────
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  _pass "systemd：$(systemctl --version 2>/dev/null | head -n1)"
else
  _fail "systemd：不可用（qc-board 需要 systemd；容器/非 systemd 系统请用官方支持的镜像）"
fi

# ── 3. CPU 架构 ─────────────────────────────────────────────────────────
ARCH="$(uname -m 2>/dev/null || echo unknown)"
case "$ARCH" in
  x86_64|aarch64)
    _pass "CPU 架构：$ARCH"
    ;;
  *)
    _warn "CPU 架构：${ARCH}（未验证；推荐 x86_64 或 aarch64，可能没有对应的预编译依赖）"
    ;;
esac

# ── 4. 操作系统 ─────────────────────────────────────────────────────────
OS_ID="unknown"
OS_NAME="未知"
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  OS_ID="${ID:-unknown}"
  OS_NAME="${PRETTY_NAME:-$OS_ID}"
fi
case "$OS_ID" in
  ubuntu|debian|alinux|openEuler|openeuler)
    _pass "操作系统：${OS_NAME}（${OS_ID}）"
    ;;
  *)
    _warn "操作系统：${OS_NAME}（${OS_ID}）不在已验证列表（Ubuntu 20/22/24、Debian 11+、Alibaba Cloud Linux 3、openEuler 22+）"
    ;;
esac

# ── 5. 内存 ─────────────────────────────────────────────────────────────
MEM_MB=""
if [ -r /proc/meminfo ]; then
  MEM_KB="$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null)"
  [ -n "$MEM_KB" ] && MEM_MB=$((MEM_KB / 1024))
fi
if [ -z "$MEM_MB" ]; then
  _warn "内存：读不到 /proc/meminfo，无法判断（建议 ≥2G）"
elif [ "$MEM_MB" -ge 2048 ]; then
  _pass "内存：$((MEM_MB / 1024))G（≥2G）"
elif [ "$MEM_MB" -lt 1536 ]; then
  _fail "内存：$((MEM_MB / 1024))G（低于 1.5G，看板 + 巡检容易 OOM；建议 ≥2G）"
else
  _warn "内存：$((MEM_MB / 1024))G（低于 2G，能跑但高峰期可能吃紧；建议 ≥2G）"
fi

# ── 6. /opt 可用空间 ───────────────────────────────────────────────────
DISK_PATH=/opt
[ -d /opt ] || DISK_PATH=/
AVAIL_KB="$(df -Pk "$DISK_PATH" 2>/dev/null | awk 'NR==2{print $4}')"
if [ -z "$AVAIL_KB" ]; then
  _warn "磁盘：无法读取 $DISK_PATH 可用空间（建议 ≥3G）"
else
  AVAIL_GB="$(awk -v k="$AVAIL_KB" 'BEGIN{printf "%.1f", k/1024/1024}')"
  if [ "$AVAIL_KB" -ge 3145728 ]; then
    _pass "磁盘：$DISK_PATH 可用 ${AVAIL_GB}G（≥3G）"
  elif [ "$AVAIL_KB" -lt 1048576 ]; then
    _fail "磁盘：$DISK_PATH 可用 ${AVAIL_GB}G（低于 1G，装不下日志和备份；建议 ≥3G）"
  else
    _warn "磁盘：$DISK_PATH 可用 ${AVAIL_GB}G（低于 3G，日志多了会紧张；建议 ≥3G）"
  fi
fi

# ── 7. 基础命令 ─────────────────────────────────────────────────────────
if command -v python3 >/dev/null 2>&1; then
  PYV="$(python3 -c 'import sys;print("%d.%d.%d"%sys.version_info[:3])' 2>/dev/null || true)"
  if python3 -c 'import sys;sys.exit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null; then
    _pass "python3：${PYV:-已安装}（≥3.8）"
  else
    _warn "python3：${PYV:-未知版本}（低于 3.8，部分语法可能不兼容；建议升级到 3.8+）"
  fi
else
  _fail "python3：未安装（apt install -y python3 / dnf install -y python3）"
fi

check_cmd() {
  local bin="$1" label="$2" hint="$3"
  if command -v "$bin" >/dev/null 2>&1; then
    _pass "${label}：$(command -v "$bin")"
  else
    _fail "${label}：未安装（${hint}）"
  fi
}
check_cmd curl "curl" "apt install -y curl / dnf install -y curl"
check_cmd tar "tar" "apt install -y tar / dnf install -y tar"
check_cmd flock "flock（util-linux）" "apt install -y util-linux / dnf install -y util-linux"
if command -v crontab >/dev/null 2>&1; then
  _pass "cron（crontab）：$(command -v crontab)"
else
  _warn "cron（crontab）：未安装（B 版用 systemd 定时器可忽略；C 版/install.sh 需要：apt install -y cron / dnf install -y cronie）"
fi

# ── 8. 端口占用 ─────────────────────────────────────────────────────────
check_port() {
  local p="$1" rows="" names=""
  if command -v ss >/dev/null 2>&1; then
    rows="$(ss -lntp 2>/dev/null | awk -v p="$p" '$1=="LISTEN" && $4 ~ (":" p "$")')"
    if [ -n "$rows" ]; then
      names="$(printf '%s\n' "$rows" | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | sort -u | tr '\n' ' ' | sed 's/ $//')"
    fi
  elif command -v netstat >/dev/null 2>&1; then
    rows="$(netstat -lntp 2>/dev/null | awk -v p="$p" '$6=="LISTEN" && $4 ~ (":" p "$")')"
    if [ -n "$rows" ]; then
      names="$(printf '%s\n' "$rows" | awk '{print $NF}' | sed 's#^[0-9][0-9]*/##' | sort -u | tr '\n' ' ' | sed 's/ $//')"
    fi
  else
    _warn "端口 ${p}：没有 ss/netstat，无法检查"
    return
  fi

  if [ -z "$rows" ]; then
    _pass "端口 ${p}：未占用"
    return
  fi

  if [ -n "$names" ]; then
    _warn "端口 ${p}：已被占用（进程：${names}）；若是本机已装的 qc-board 可忽略，否则先停掉或换端口"
  else
    _warn "端口 ${p}：已被占用（进程名未知，可能权限不足）；若是本机已装的 qc-board 可忽略"
  fi
}
check_port 80
check_port 443
check_port 8899

# ── 9. 时区 ─────────────────────────────────────────────────────────────
TZ_NOW=""
if command -v timedatectl >/dev/null 2>&1; then
  TZ_NOW="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
fi
if [ -z "$TZ_NOW" ] && [ -r /etc/timezone ]; then
  TZ_NOW="$(head -n1 /etc/timezone 2>/dev/null || true)"
fi
if [ -z "$TZ_NOW" ]; then
  TZ_NOW="$(date +%Z 2>/dev/null || true)"
fi
case "$TZ_NOW" in
  Asia/Shanghai|CST|CST-8)
    _pass "时区：$TZ_NOW"
    ;;
  "")
    _warn "时区：无法判断；安装器会设为 Asia/Shanghai"
    ;;
  *)
    _warn "时区：${TZ_NOW}（不是 Asia/Shanghai，安装器会改；否则「今日」会差 8 小时）"
    ;;
esac

# ── 10. 出网 ────────────────────────────────────────────────────────────
http_code() {
  curl -m 8 -s -o /dev/null -w '%{http_code}' "$1" 2>/dev/null || true
}

if command -v curl >/dev/null 2>&1; then
  CODE_QC="$(http_code https://open.oceanengine.com)"
  case "${CODE_QC:-000}" in
    2??|3??)
      _pass "出网：open.oceanengine.com（HTTP ${CODE_QC}）"
      ;;
    *)
      _fail "出网：open.oceanengine.com 返回 ${CODE_QC:-000}（千川 API 必需，检查 DNS/防火墙/安全组）"
      ;;
  esac

  CODE_FS="$(http_code https://api.feishu.cn)"
  case "${CODE_FS:-000}" in
    2??|3??)
      _pass "出网：api.feishu.cn（HTTP ${CODE_FS}）"
      ;;
    4??)
      _pass "出网：api.feishu.cn（HTTP ${CODE_FS}，根路径正常如此，能连通即可）"
      ;;
    *)
      _warn "出网：api.feishu.cn 返回 ${CODE_FS:-000}（飞书播报/指令需要；A/C 版必查）"
      ;;
  esac
else
  _fail "出网：没有 curl，无法测试（先安装 curl）"
fi

# ── 11. 域名解析（可选） ────────────────────────────────────────────────
if [ -n "$DOMAIN" ]; then
  IPS=""
  if command -v getent >/dev/null 2>&1; then
    IPS="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1}' | sort -u)"
  fi
  if [ -z "$IPS" ] && command -v python3 >/dev/null 2>&1; then
    IPS="$(python3 -c '
import socket, sys
try:
    for r in socket.getaddrinfo(sys.argv[1], None, socket.AF_INET):
        print(r[4][0])
except Exception:
    pass
' "$DOMAIN" 2>/dev/null | sort -u)"
  fi

  if [ -z "$IPS" ]; then
    _warn "域名 ${DOMAIN}：解析失败（DNS 还没生效，或域名拼错）"
  else
    PUB_IP=""
    if command -v curl >/dev/null 2>&1; then
      PUB_IP="$(curl -s -m 5 https://ifconfig.me 2>/dev/null | tr -d '[:space:]' || true)"
      [ -n "$PUB_IP" ] || PUB_IP="$(curl -4 -s -m 5 https://ifconfig.me 2>/dev/null | tr -d '[:space:]' || true)"
    fi
    IPS_SHOW="$(printf '%s' "$IPS" | tr '\n' ' ' | sed 's/ $//')"
    if [ -z "$PUB_IP" ]; then
      _warn "域名 ${DOMAIN}：解析到 ${IPS_SHOW}，但取不到本机公网 IP（ifconfig.me 不通），无法比对"
    elif printf '%s\n' "$IPS" | grep -Fqx "$PUB_IP"; then
      _pass "域名 ${DOMAIN}：解析到 ${PUB_IP}，与本机公网 IP 一致"
    else
      _warn "域名 ${DOMAIN}：解析到 ${IPS_SHOW}，本机公网 IP 是 $PUB_IP —— DNS 还没指向本机或经过 CDN"
    fi
  fi
fi

# ── 12. 固定提示 + 总结 ─────────────────────────────────────────────────
echo
echo "提醒：安全组/防火墙需在云控制台放行 80/443，脚本检测不到。"
echo "预检结果：$PASS 通过 / $WARN 警告 / $FAIL 失败"

if [ "$FAIL" -gt 0 ]; then
  exit 1
fi
if [ "$WARN" -gt 0 ]; then
  exit 2
fi
exit 0
