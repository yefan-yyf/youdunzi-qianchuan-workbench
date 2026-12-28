#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账户清单：唯一的配置源 config/accounts.json

谁在读这份文件：
  board.py        —— 看板、账号设置页、飞书指令（原来写死在 board.py:ACCOUNTS）
  monitor_multi.py —— 每小时巡检（原来写死在 monitor_multi.py:ACCOUNTS）
  budget_alert.py —— 预算预警（读 last.json，账户来自这里）

字段：
  adv    千川广告主 ID（数字，唯一）
  alias  全称，飞书 / 巡检消息里用
  short  简称，看板列头用；空则回退 alias
  warn   ROI 警戒线；null = 不设警戒线（示例账户E这类只看消耗和出单）
  bal    余额来源："cash"=账户现金余额（T+1 日结）；"wallet"=共享钱包台账估算；""=不显示
  mode   预留标记，"line" = 只盯消耗/出单
  on     是否参与巡检；false = 暂停监控（看板仍能看到数据）

文件位置（按顺序找，第一个存在的即当前生效）：
  $QC_ACCOUNTS
  <qc 目录>/../config/accounts.json        # 线上 = /opt/qc_monitor/config/accounts.json
  <qc 目录>/accounts.json
  /opt/qc_monitor/config/accounts.json

文件不存在时用内置 DEFAULTS 兜底（只在内存里，不动磁盘）；第一次保存时才落盘。
"""
import json
import os
import re
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))

_LOCK = threading.Lock()
_CACHE = {"path": None, "mtime": 0.0, "data": None}

# 建站时的五个账户，作为兜底默认值（与 2026-11-19 线上一致）
DEFAULTS = [
    {"adv": 1000000000000001, "alias": "示例账户A", "short": "账户A",
     "warn": 1.8, "bal": "cash", "mode": "", "on": True, "suffix": ""},
    {"adv": 1000000000000002, "alias": "示例账户B", "short": "账户B",
     "warn": 1.8, "bal": "", "mode": "", "on": True},
    {"adv": 1000000000000003, "alias": "示例账户D", "short": "账户D",
     "warn": 4.0, "bal": "wallet", "mode": "", "on": True},
    {"adv": 1000000000000004, "alias": "示例账户C", "short": "账户C",
     "warn": 5.0, "bal": "cash", "mode": "", "on": True},
    {"adv": 1000000000000005, "alias": "示例账户E", "short": "账户E",
     "warn": None, "bal": "", "mode": "line", "on": True},
]


# v3.5.1：默认后缀改成**每个账户自己带**（acct.suffix），不再有全局默认值。
# 原来这里有一个内置默认后缀，部署给别人会跟着带过去，用户明确要求去掉。
DEFAULT_SUFFIXES = []


def _norm_sfx(raw):
    """计划名后缀清单：最多 10 个，去重，缺前缀补 _"""
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,，\s]+", raw) if x.strip()]
    if not isinstance(raw, list):
        return list(DEFAULT_SUFFIXES)
    out = []
    for x in raw:
        s = str(x or "").strip()
        if not s:
            continue
        if not re.match(r"^[_\-.]", s):
            s = "_" + s
        if s not in out:
            out.append(s)
        if len(out) >= 10:
            break
    return out or list(DEFAULT_SUFFIXES)


def suffixes():
    """建计划时可选的后缀清单（主账号在「账号设置」里维护）"""
    return list(load().get("suffixes") or DEFAULT_SUFFIXES)


def set_suffixes(raw):
    rows = all()
    p = path()
    try:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        doc = {}
    doc["suffixes"] = _norm_sfx(raw)
    doc["version"] = doc.get("version") or 1
    doc["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    doc["accounts"] = [norm(x) for x in rows]
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    _CACHE.update({"path": p, "mtime": os.path.getmtime(p), "data": {
        "updated": doc["updated"], "accounts": doc["accounts"],
        "suffixes": doc["suffixes"]}})
    return doc["suffixes"]


def _candidates():
    env = (os.environ.get("QC_ACCOUNTS") or "").strip()
    if env:
        return [env]
    return [
        os.path.join(HERE, "..", "config", "accounts.json"),
        os.path.join(HERE, "accounts.json"),
        "/opt/qc_monitor/config/accounts.json",
    ]


def path():
    """当前生效的配置文件路径（已存在优先，否则用第一个候选作为新建位置）"""
    cands = _candidates()
    for p in cands:
        if os.path.exists(p):
            return os.path.abspath(p)
    return os.path.abspath(cands[0])


def norm(raw):
    """把一条账户配置洗成标准结构，非法行返回 None"""
    if not isinstance(raw, dict):
        return None
    try:
        adv = int(str(raw.get("adv") or "").strip())
    except Exception:
        return None
    if adv <= 0:
        return None
    alias = str(raw.get("alias") or "").strip() or str(adv)
    short = str(raw.get("short") or "").strip() or alias
    w = raw.get("warn")
    if w in (None, "", False):
        warn = None
    else:
        try:
            warn = round(float(w), 2)
        except Exception:
            warn = None
        if warn is not None and warn <= 0:
            warn = None
    bal = str(raw.get("bal") or "").strip().lower()
    if bal not in ("cash", "wallet"):
        bal = ""
    mode = str(raw.get("mode") or "").strip()
    return {"adv": adv, "alias": alias, "short": short, "warn": warn,
            "bal": bal, "mode": mode, "on": bool(raw.get("on", True)),
            "guard": bool(raw.get("guard", True))}


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        return None
    rows = doc.get("accounts") if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        return None
    out, seen = [], set()
    for r in rows:
        n = norm(r)
        if not n or n["adv"] in seen:
            continue
        seen.add(n["adv"])
        out.append(n)
    return {"updated": (doc.get("updated") if isinstance(doc, dict) else "") or "",
            "accounts": out,
            "suffixes": _norm_sfx(doc.get("suffixes") if isinstance(doc, dict) else None)}


def load():
    """读取账户清单，按 mtime 缓存（网页改完立刻生效，不用重启服务）"""
    p = path()
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return {"updated": "", "accounts": [norm(x) for x in DEFAULTS],
                "suffixes": list(DEFAULT_SUFFIXES)}
    with _LOCK:
        if _CACHE["data"] is not None and _CACHE["path"] == p and _CACHE["mtime"] == mt:
            return _CACHE["data"]
        doc = _read(p)
        if doc is None:
            doc = {"updated": "", "accounts": [norm(x) for x in DEFAULTS],
                   "suffixes": list(DEFAULT_SUFFIXES)}
        _CACHE.update({"path": p, "mtime": mt, "data": doc})
        return doc


def all():
    """全部账户（含已暂停巡检的），按文件顺序"""
    return [dict(x) for x in load()["accounts"]]


def active():
    """参与巡检的账户"""
    return [dict(x) for x in load()["accounts"] if x.get("on", True)]


def get(adv):
    try:
        adv = int(adv)
    except Exception:
        return None
    for x in load()["accounts"]:
        if x["adv"] == adv:
            return dict(x)
    return None


def save(rows, note="", suffixes_=None):
    """整表写回（原子替换 + 备份上一个版本）。suffixes_ 为 None 时沿用当前后缀清单"""
    p = path()
    clean, seen = [], set()
    for r in rows:
        n = norm(r)
        if not n or n["adv"] in seen:
            continue
        seen.add(n["adv"])
        clean.append(n)
    sfx = suffixes_ if suffixes_ is not None else (load().get("suffixes") or DEFAULT_SUFFIXES)
    doc = {"version": 1,
           "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
           "note": note or "网页「账号设置」维护",
           "suffixes": _norm_sfx(sfx),
           "accounts": clean}
    d = os.path.dirname(p)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with _LOCK:
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    old = f.read()
                with open(p + ".bak", "w", encoding="utf-8") as f:
                    f.write(old)
            except Exception:
                pass
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o644)
        except Exception:
            pass
        os.replace(tmp, p)
        _CACHE.update({"path": p, "mtime": os.path.getmtime(p), "data": doc})
    return doc


def add(item):
    """新增账户，重名返回 (False, 原因)"""
    n = norm(item)
    if not n:
        return False, "广告主 ID 必须是数字"
    rows = all()
    if any(x["adv"] == n["adv"] for x in rows):
        return False, "这个账户已经在清单里了"
    rows.append(n)
    save(rows)
    return True, n


def update(adv, patch):
    """改一条（简称 / 全称 / 警戒线 / 余额来源 / 开关）"""
    adv = int(adv)
    rows = all()
    idx = next((i for i, x in enumerate(rows) if x["adv"] == adv), None)
    if idx is None:
        return False, "账户不存在"
    merged = dict(rows[idx])
    merged.update({k: v for k, v in (patch or {}).items()
                   if k in ("alias", "short", "warn", "bal", "mode", "on", "guard")})
    n = norm(merged)
    if not n:
        return False, "参数不合法"
    rows[idx] = n
    save(rows)
    return True, n


def remove(adv):
    adv = int(adv)
    rows = all()
    left = [x for x in rows if x["adv"] != adv]
    if len(left) == len(rows):
        return False, "账户不存在"
    save(left)
    return True, None


if __name__ == "__main__":
    doc = load()
    print("配置文件:", path())
    print("更新时间:", doc.get("updated") or "-")
    for x in doc["accounts"]:
        print("  %-19s %-14s 简称 %-8s 警戒线 %-5s 余额 %-7s 巡检 %s"
              % (x["adv"], x["alias"], x["short"],
                 "-" if x["warn"] is None else x["warn"],
                 x["bal"] or "-", "开" if x["on"] else "停"))
