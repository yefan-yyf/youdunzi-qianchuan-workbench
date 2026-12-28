#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断包全量脱敏：把目录下所有 .txt 洗成不含个人/账户/密钥/域名/IP 的版本。

用法：
    python3 sanitize.py <目录> [--app /opt/qc_monitor] [--hostname 主机名]

规则（宁可多洗，不可漏洗）：
  · 账户别名（accounts.json 里的 alias/short）→ 账号1、账号2 …
  · 公司名 → <公司>；负责人/姓名 → <姓名>；手机号 → <手机号>；
    邮箱 → <邮箱>；身份证 → <身份证>
  · app_id / open_id / secret / token / password / api_key / Bearer / JWT / 长十六进制 → ***
  · 12 位以上纯数字（advertiser_id、room_id、aweme_id 等）→ <ID>
  · 公网 IPv4 只留前两段；私网/回环保留（排障要用）
  · 域名：只保留官方接口域名（oceanengine/feishu/douyin 等），其余 → <域名>
  · 主机名 → <主机名>

退出码：0 已处理；1 参数/读写错误。
"""
import json
import os
import re
import socket
import sys

KEEP_DOMAIN_SUFFIX = (
    "oceanengine.com", "feishu.cn", "feishu.net", "douyin.com",
    "jinritemai.com", "bytedance.com", "ifconfig.me",
)
PRIVATE_IP_PREFIX = ("10.", "127.", "169.254.", "192.168.", "0.")

COMPANY_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,12}(?:（上海）|\(上海\))?[\u4e00-\u9fa5]{0,10}?"
    r"(?:有限公司|有限责任公司)")
NAME_LABEL_RE = re.compile(
    r"((?:负责人|姓名|联系人|操作人|投诉人|管理员)[：:\s]*)([\u4e00-\u9fa5]{2,4})")
PHONE_RE = re.compile(r"(?<![0-9A-Za-z_])1[3-9]\d{9}(?![0-9A-Za-z])")
IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CLI_RE = re.compile(r"\bcli_[A-Za-z0-9]{6,}\b")
OU_RE = re.compile(r"\bou_[A-Za-z0-9]{6,}\b")
OM_RE = re.compile(r"\bom_[A-Za-z0-9]{6,}\b")
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]{1,}){0,2}")
HEX_RE = re.compile(r"\b[A-Fa-f0-9]{32,}\b")
BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{10,}")
_SECRET_KEY = (r"(?:app_?secret|app_?id|client_?id|secret|password|passwd|"
               r"token|access_token|refresh_token|api_?key|apikey)")
# JSON 形如 "access_token":"xxx"：保留引号，只换值
KV_JSON_RE = re.compile('(?i)(\\b' + _SECRET_KEY + '\\b")(\\s*[:=]\\s*")([^"\\s]{2,})(")')
# 普通 key=value / key: value
KV_PLAIN_RE = re.compile('(?i)(\\b' + _SECRET_KEY + '\\b)(\\s*[:=]\\s*)(?!<)([^\\s"\',;}\\]]{3,})')
BIGID_RE = re.compile(r"(?<!\d)\d{12,}(?!\d)")
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
DOMAIN_RE = re.compile(
    r"\b(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:com|cn|net|org|top|xyz|vip|cc|io|shop|site|dev)\b")


def _is_private_ip(ip):
    if ip.startswith(PRIVATE_IP_PREFIX):
        return True
    parts = ip.split(".")
    try:
        if parts[0] == "172" and 16 <= int(parts[1]) <= 31:
            return True
    except (ValueError, IndexError):
        pass
    return False


def load_aliases(app):
    """从 accounts.json / board.json 收集别名。"""
    aliases = []
    for rel in ("config/accounts.json", "board/board.json"):
        p = os.path.join(app, rel)
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        accs = data.get("accounts") if isinstance(data, dict) else None
        if isinstance(accs, dict):
            accs = list(accs.values())
        if not isinstance(accs, list):
            continue
        for item in accs:
            if not isinstance(item, dict):
                continue
            for k in ("alias", "short", "name"):
                v = item.get(k)
                if isinstance(v, str) and 1 < len(v) <= 16 and v not in aliases:
                    aliases.append(v)
    return aliases


def build_replacer(aliases, hostname=None):
    alias_map = {}
    for i, a in enumerate(aliases, 1):
        # 品牌词「油墩子」同时是店铺别名时无法区分，保留品牌名
        alias_map[a] = a if a == "油墩子" else "账号%d" % i

    host = hostname or ""
    if not host:
        try:
            host = socket.gethostname() or ""
        except Exception:
            pass

    def repl(text):
        for a in sorted(alias_map, key=len, reverse=True):
            if len(a) > 1 and a in text and alias_map[a] != a:
                text = text.replace(a, alias_map[a])
        text = COMPANY_RE.sub("<公司>", text)
        text = NAME_LABEL_RE.sub(r"\1<姓名>", text)
        text = IDCARD_RE.sub("<身份证>", text)
        text = PHONE_RE.sub("<手机号>", text)
        text = EMAIL_RE.sub("<邮箱>", text)
        text = BEARER_RE.sub(r"\1***", text)
        text = JWT_RE.sub("<token>", text)
        text = CLI_RE.sub("cli_***", text)
        text = OU_RE.sub("ou_***", text)
        text = OM_RE.sub("om_***", text)
        text = HEX_RE.sub("<token>", text)
        text = KV_JSON_RE.sub(
            lambda m: m.group(1) + m.group(2) + "***" + m.group(4), text)
        text = KV_PLAIN_RE.sub(lambda m: m.group(1) + m.group(2) + "***", text)
        text = BIGID_RE.sub("<ID>", text)

        def ip_sub(m):
            ip = m.group(0)
            if _is_private_ip(ip):
                return ip
            parts = ip.split(".")
            return "%s.%s.*.*" % (parts[0], parts[1])

        text = IPV4_RE.sub(ip_sub, text)

        def dom_sub(m):
            d = m.group(0).lower()
            if d.endswith(KEEP_DOMAIN_SUFFIX):
                return m.group(0)
            return "<域名>"

        text = DOMAIN_RE.sub(dom_sub, text)
        if host and len(host) > 2:
            text = text.replace(host, "<主机名>")
        return text

    return repl


def main(argv):
    app = "/opt/qc_monitor"
    hostname = ""
    root = ""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--app":
            if i + 1 >= len(argv):
                print("--app 后面要跟安装目录", file=sys.stderr)
                return 1
            app = argv[i + 1]
            i += 2
        elif a.startswith("--app="):
            app = a.split("=", 1)[1]
            i += 1
        elif a == "--hostname":
            if i + 1 >= len(argv):
                print("--hostname 后面要跟主机名", file=sys.stderr)
                return 1
            hostname = argv[i + 1]
            i += 2
        elif a.startswith("--hostname="):
            hostname = a.split("=", 1)[1]
            i += 1
        elif a == "--strict":
            i += 1
        elif a.startswith("--"):
            i += 1
        else:
            if not root:
                root = a
            i += 1
    if not root:
        print("用法：python3 sanitize.py <目录> [--app /opt/qc_monitor] [--hostname 主机名]",
              file=sys.stderr)
        return 1
    if not os.path.isdir(root):
        print("目录不存在：%s" % root, file=sys.stderr)
        return 1
    repl = build_replacer(load_aliases(app), hostname)
    n = 0
    for name in sorted(os.listdir(root)):
        if not name.endswith(".txt"):
            continue
        p = os.path.join(root, name)
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                raw = f.read()
            out = repl(raw)
            if out != raw:
                with open(p + ".tmp", "w", encoding="utf-8") as f:
                    f.write(out)
                os.replace(p + ".tmp", p)
                n += 1
        except Exception as e:
            print("⚠ 脱敏失败：%s（%s）" % (name, type(e).__name__), file=sys.stderr)
    print("全量脱敏完成：处理 %d 个文件（目录 %s）" % (n, root))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
