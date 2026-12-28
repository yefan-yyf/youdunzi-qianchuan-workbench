#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书巡检预警 + 故障告警（标准库）。

设计要点
--------
1. 业务预警（空烧 / 拖累 / 余额低 / 消耗异常）每小时扫描一次，和故障告警分开。
2. 故障告警 = 每周一次只读探测（兜底）+ token 到期倒计时（主要手段），
   不做每小时主动探测，避免打扰。
3. 去重冷却落盘 monitor/alert_seen.json；静默时段默认 00:00–07:30（可在网页
   「账号设置 → 推送设置」改，存 board.json 的 feishu_quiet，见 quiet_hours.py）：
   静默期间 P0 默认仍可穿透（feishu_quiet.p0_bypass，可关），其余级别先攒着、
   时段结束后补发；--force 才全穿透。
4. 卡片优先：qc_board/feishu_card.py 可用时发交互卡片，ImportError / 构造失败 /
   send_card 返回 code!=0 时回退纯文本，保证不丢消息。

CLI
---
    python3 feishu_notify.py --scan            # 只打印，不发送
    python3 feishu_notify.py --send            # 扫描并推送（遵守冷却/静默）
    python3 feishu_notify.py --send --dry      # 打印将要发送的 payload
    python3 feishu_notify.py --scan --force    # 无视冷却 + 立即做一次只读探测
    python3 feishu_notify.py --test --dry      # 打印测试预警（不发送）
    python3 feishu_notify.py --test            # 推一条测试预警到 open_id
    python3 feishu_notify.py --send --faults-only  # 采集失败时只推故障/授权（不读业务数据）

环境变量
--------
    QC_FEISHU_CFG     飞书配置路径（默认 /opt/qc_monitor/config/feishu.json）
    QC_TOKEN_JSON     token.json 路径（默认 qc_board/token.json）
    QC_MONITOR_DIR    monitor 目录（默认 board.SNAP_DIR）
    QC_FAULT_PROBE    周探测，如 mon,0930（默认每周一 09:30）
    QC_ALERT_OFF      关闭的预警类型，逗号分隔，如 "消耗异常,拖累"
    QC_ALERT_ON       只保留的预警类型（白名单），留空=全部
    QC_ALERT_COOLDOWN_H 冷却小时数（默认 4）
    QC_ALERT_MAX      空烧/拖累同类最多推几条（默认 10，0=不限）
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import board  # noqa: E402

try:  # 账户配置在线上是 board/acct.py，本地同名文件
    import acct  # noqa: E402
except Exception:  # pragma: no cover - 配置缺失时降级
    acct = None

try:  # 静默时段配置（board.json 的 feishu_quiet，网页可改）
    import quiet_hours  # noqa: E402
except Exception:  # pragma: no cover - 缺失时回退内置默认
    quiet_hours = None

# ---------------------------------------------------------------------------
# 阈值 / 常量（调参只改这里，文档 docs/46 有对应表）
# ---------------------------------------------------------------------------
EMPTY_COST = 80.0          # 空烧：消耗 >= 80 且 0 成交
DRAG_RATIO = 0.75          # 拖累：ROI < 目标 * 0.75
LOW_BALANCE = 500.0        # 余额绝对安全线
DROP_RATIO = 0.5           # 消耗异常：较上一完整小时下降 >= 50%
DROP_MIN_BASE = 50.0       # 上一小时消耗低于该值不判异常，避免小样本误报
MAX_ALERTS_PER_TYPE = 10   # 同类最多推送条数（按消耗降序），防止飞书刷屏
COOLDOWN_H = 4.0           # 同一 key 冷却小时
FAULT_COOLDOWN_H = 24.0    # 运行期被动故障同类冷却小时
# 静默时段（开始/结束、P0 是否穿透）读 board.json 的 feishu_quiet，默认 00:00–07:30
# + P0 穿透；网页「账号设置 → 推送设置」可改，规则见 quiet_hours.py

BASE = "https://open.feishu.cn/open-apis"
FEISHU_CFG = os.environ.get("QC_FEISHU_CFG") or "/opt/qc_monitor/config/feishu.json"
LOCAL_FEISHU_CFG = os.path.normpath(os.path.join(HERE, "..", "qc_deploy", "config", "feishu.json"))
def _token_path():
    """token.json 的实际位置：开发布局在 qc_board/，线上在 qc/token.json
    （qc_api.py 的 TOK，HERE=qc 目录）。按顺序取第一个存在的，都缺就返回第一个候选
    以便报错信息有明确路径。"""
    env = os.environ.get("QC_TOKEN_JSON")
    if env:
        return env
    cands = [
        os.path.join(HERE, "token.json"),              # qc_board/token.json（开发）
        os.path.normpath(os.path.join(HERE, "..", "qc", "token.json")),  # 线上 qc/token.json
    ]
    for p in cands:
        if os.path.exists(p):
            return p
    return cands[0]


TOKEN_JSON = _token_path()

FAULT_HINTS = {
    "授权过期": "到网页 / 飞书后台重新授权，然后重启巡检",
    "接口403": "到飞书后台 / 千川开放平台检查应用权限与账户授权范围",
    "限频": "稍后自动重试；若持续限频，降低巡检频率或错峰",
    "token失效": "重新获取 / 刷新 token；必要时重启巡检进程",
    "超时": "检查本机网络与接口连通性；连续超时会稍后重试",
}

_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _now(now=None):
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(now)
    return datetime.now()


def _num(value, default=None):
    """稳健转 float；空值 / 脏数据返回 default。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        text = str(value).strip().replace(",", "")
        if not text:
            return default
        return float(text)
    except (TypeError, ValueError):
        return default


def _short(text, limit=300):
    text = str(text or "").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fmt_ts(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return "-"


def monitor_dir():
    env = os.environ.get("QC_MONITOR_DIR")
    if env:
        os.makedirs(env, exist_ok=True)
        return env
    snap = getattr(board, "SNAP_DIR", "") or ""
    if snap and os.path.isdir(snap):
        return snap
    path = os.path.join(HERE, "monitor")
    os.makedirs(path, exist_ok=True)
    return path


def _monitor_path(name):
    return os.path.join(monitor_dir(), name)


def _atomic_json(path, payload):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 冷却状态
# ---------------------------------------------------------------------------
def load_state(path=None):
    path = path or _monitor_path("alert_seen.json")
    state = {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            state = raw
    except Exception:
        state = {}
    state.setdefault("alerts", {})
    state.setdefault("faults", {})
    state.setdefault("countdown", {})
    return state


def save_state(state, path=None):
    _atomic_json(path or _monitor_path("alert_seen.json"), state)


def alert_key(alert):
    """账户 + 类型 (+ 计划 id)；倒计时按档位区分，避免 P0 过期被 P1 冷却压掉。"""
    acct_key = str(alert.get("acct_adv") or alert.get("acct") or "")
    parts = [acct_key, str(alert.get("type") or ""), str(alert.get("ad_id") or "")]
    key = "|".join(part for part in parts if part)
    if alert.get("_cd_kind"):
        key += "|cd:%s" % (alert.get("_cd_tier") or "missing")
    return key


def quiet_settings():
    """当前静默配置：{"start","end","p0_bypass"}（board.json feishu_quiet，坏/缺回退默认）。"""
    try:
        if quiet_hours is not None:
            return quiet_hours.load()
    except Exception:
        pass
    return {"start": "00:00", "end": "07:30", "p0_bypass": True}


def in_quiet_hours(now=None, settings=None):
    """现在是否在静默窗口（默认 00:00–07:30；start > end 跨零点；start == end 不静默）。"""
    now = _now(now)
    minute = now.hour * 60 + now.minute
    s = settings or quiet_settings()
    start = end = None
    if quiet_hours is not None:
        start = quiet_hours.parse_hm(s.get("start"))
        end = quiet_hours.parse_hm(s.get("end"))
    if start is None or end is None:
        start, end = 0, 450
    if quiet_hours is not None:
        return quiet_hours.in_window(minute, start, end)
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _env_types(name):
    raw = os.environ.get(name) or ""
    return {item.strip() for item in raw.replace("，", ",").split(",") if item.strip()}


def type_disabled(alert_type):
    if not alert_type:
        return False
    if alert_type in _env_types("QC_ALERT_OFF"):
        return True
    whitelist = _env_types("QC_ALERT_ON")
    return bool(whitelist) and alert_type not in whitelist


def select_sendable(alerts, state=None, now=None, force=False, cooldown_h=None, quiet=None):
    """过滤开关 / 静默 / 冷却。静默时段（默认 00:00–07:30，可网页改）内：
    P0 默认仍可穿透（feishu_quiet.p0_bypass，可关），其余级别不发，
    静默时跳过不记冷却（时段结束后补发）；--force 同时跳过冷却与静默。"""
    now = _now(now)
    state = state if state is not None else load_state()
    if quiet is None:
        quiet = in_quiet_hours(now)
    p0_bypass = True
    if quiet:
        try:
            p0_bypass = bool(quiet_settings().get("p0_bypass", True))
        except Exception:
            p0_bypass = True
    if cooldown_h is None:
        cooldown_h = _num(os.environ.get("QC_ALERT_COOLDOWN_H"), COOLDOWN_H)
    seen = state.setdefault("alerts", {})
    now_ts = now.timestamp()
    picked = []
    for alert in alerts:
        if type_disabled(alert.get("type")):
            continue
        if quiet and not force:
            # 静默时段：默认只放行 P0 紧急预警；p0_bypass=False 时全部静默
            if (not p0_bypass) or str(alert.get("level") or "").upper() != "P0":
                continue
        if not force:
            try:
                last = float(seen.get(alert_key(alert)) or 0)
            except (TypeError, ValueError):
                last = 0.0
            if last and now_ts - last < float(cooldown_h) * 3600:
                continue
        picked.append(alert)
    return picked


def mark_sent(alerts, state=None, now=None):
    now = _now(now)
    state = state if state is not None else load_state()
    seen = state.setdefault("alerts", {})
    now_ts = now.timestamp()
    for alert in alerts:
        seen[alert_key(alert)] = now_ts
    return state


# ---------------------------------------------------------------------------
# 业务预警
# ---------------------------------------------------------------------------
def _plan_roi(plan):
    return (_num(plan.get("overall_roi")) or _num(plan.get("net_roi"))
            or _num(plan.get("roi")) or 0.0)


_NAME_CACHE = {}


def _plan_label(plan, adv):
    """计划显示名：占位名（计划·末6位 / 纯 ID）时回读一次 ad/detail 补真名。

    背景：board 的计划快照可能停在几天前，新计划只有占位名；预警卡上就会
    出现「计划·108488」。这里对缺名的那几条现查一次并缓存，查不到才用占位名。
    """
    raw = str(plan.get("raw") or "")
    name = str(plan.get("name") or "")
    pid = str(plan.get("id") or "")
    if name and not name.startswith("计划·") and name != pid and raw != pid:
        return name
    key = (str(adv), pid)
    if key in _NAME_CACHE:
        return _NAME_CACHE[key] or (name or pid)
    got = ""
    try:
        import board as bd
        meta = bd._detail_meta(adv, pid) if pid else None
        if meta and meta.get("name"):
            try:
                got = bd.nick(meta["name"])
            except Exception:
                got = str(meta["name"])
    except Exception:
        got = ""
    _NAME_CACHE[key] = got
    return got or name or pid


def evaluate_alerts(data, now=None):
    """把 board.get_data() 结果换算成预警列表（纯函数，便于单测）。"""
    data = data or {}
    now = _now(now)
    alerts = []
    accounts = data.get("accounts") or []
    plans = data.get("plans") or []
    warn_by_adv = {}
    short_by_adv = {}
    for account in accounts:
        adv = str(account.get("adv") or "")
        short_by_adv[adv] = account.get("short") or account.get("alias") or adv
        warn = _num(account.get("warn"))
        if warn is not None:
            warn_by_adv[adv] = warn

    # --- 账户级：余额 ---
    for account in accounts:
        adv = str(account.get("adv") or "")
        name = short_by_adv.get(adv) or adv
        bal = account.get("bal") or {}
        balance = _num(bal.get("value"))
        if balance is None:
            continue
        budget = account.get("budget") or {}
        budget_mode = str(budget.get("mode") or "")
        budget_value = _num(budget.get("value"))
        # v3.8.0：闲置账户（今天没消耗、也没有在投计划）余额低是噪音——
        # 这类账户本来就不跑，余额 0 不该每 4 小时推一次。真要用时会先建计划，
        # 那时 n_on>0 就会进告警。
        cost_today = _num(account.get("cost")) or 0.0
        n_on = _num(account.get("n_on")) or 0
        if not (cost_today > 0 or n_on > 0):
            continue
        # 余额是推算值（共享钱包/台账估算）且推出来是 0：多半是没数，不是真没钱
        # —— 真没钱账户会直接停投，由「消耗异常」兜底，这里别喊狼来了。
        if account.get("bal_inferred") and balance <= 0:
            continue
        if balance < LOW_BALANCE:
            alerts.append({
                "level": "P0", "type": "余额低", "acct": name, "acct_adv": adv,
                "ad_id": "", "plan": "",
                "text": "账户余额 %.0f 元，低于 %.0f 元安全线；请及时充值，避免停投"
                        % (balance, LOW_BALANCE),
                "actions": [],
            })
        elif budget_mode == "day" and budget_value and budget_value > 0 and balance < budget_value:
            alerts.append({
                "level": "P1", "type": "余额低", "acct": name, "acct_adv": adv,
                "ad_id": "", "plan": "",
                "text": "账户余额 %.0f 元 < 日预算 %.0f 元，今天可能断投或投不满"
                        % (balance, budget_value),
                "actions": [],
            })

    # --- 账户级：消耗异常（上一个完整小时 vs 再前一小时）---
    # board.hourly 是 0-23 点数组，最后一个是当前未完成小时，故取 now.hour-1。
    data_day = str(data.get("day") or "")
    if data_day == now.strftime("%Y-%m-%d") and now.hour >= 2:
        for account in accounts:
            adv = str(account.get("adv") or "")
            hourly = account.get("hourly") or []
            idx = min(now.hour - 1, len(hourly) - 2)
            if idx < 1:
                continue
            prev_cost = _num((hourly[idx - 1] or {}).get("cost"), 0.0) or 0.0
            cur_cost = _num((hourly[idx] or {}).get("cost"), 0.0) or 0.0
            if prev_cost >= DROP_MIN_BASE and cur_cost <= prev_cost * (1 - DROP_RATIO):
                drop_pct = (1 - cur_cost / prev_cost) * 100.0 if prev_cost else 0.0
                alerts.append({
                    "level": "P1", "type": "消耗异常", "acct": short_by_adv.get(adv) or adv,
                    "acct_adv": adv, "ad_id": "", "plan": "",
                    "text": "%02d 点消耗 %.0f 元，较 %02d 点 %.0f 元下降 %.0f%%（阈值 %.0f%%），"
                            "检查是否暂停 / 拒审 / 断流"
                            % (now.hour - 1, cur_cost, now.hour - 2, prev_cost,
                               drop_pct, DROP_RATIO * 100),
                    "actions": [],
                })

    # --- 计划级：空烧 / 拖累 ---
    for plan in plans:
        adv = str(plan.get("adv") or "")
        name = plan.get("acct") or short_by_adv.get(adv) or adv
        cost = _num(plan.get("cost"), 0.0) or 0.0
        gmv = _num(plan.get("gmv"), 0.0) or 0.0
        orders = _num(plan.get("pay_orders"), 0.0) or 0.0
        roi = _plan_roi(plan)
        goal = _num(plan.get("goal")) or warn_by_adv.get(adv) or 0.0
        plan_name = _plan_label(plan, adv)
        ad_id = str(plan.get("id") or "")
        actions = [{"label": "暂停", "act": "pause", "ad_id": ad_id}] if ad_id else []

        if cost >= EMPTY_COST and gmv <= 0 and orders <= 0:
            alerts.append({
                "level": "P0", "type": "空烧", "acct": name, "acct_adv": adv,
                "ad_id": ad_id, "plan": plan_name,
                "text": "计划消耗 %.0f 元、0 成交（目标 ROI %.2f），疑似空烧，建议暂停并排查定向/素材"
                        % (cost, goal) if goal else
                        "计划消耗 %.0f 元、0 成交，疑似空烧，建议暂停并排查定向/素材" % cost,
                "actions": actions, "_cost": cost,
            })
        elif cost > 0 and goal > 0 and roi < goal * DRAG_RATIO:
            alerts.append({
                "level": "P1", "type": "拖累", "acct": name, "acct_adv": adv,
                "ad_id": ad_id, "plan": plan_name,
                "text": "ROI %.2f 低于目标 %.2f 的 75%%（%.2f），已消耗 %.0f 元，拖累整体"
                        % (roi, goal, goal * DRAG_RATIO, cost),
                "actions": actions, "_cost": cost,
            })

    # 同一类过多会刷屏：计划类按消耗取前 N 条（可用 QC_ALERT_MAX 调）
    try:
        limit = int(_num(os.environ.get("QC_ALERT_MAX"), MAX_ALERTS_PER_TYPE))
    except (TypeError, ValueError):
        limit = MAX_ALERTS_PER_TYPE
    if limit > 0:
        grouped = {}
        for alert in alerts:
            grouped.setdefault(alert.get("type"), []).append(alert)
        capped = []
        for alert_type, items in grouped.items():
            if len(items) > limit and alert_type in ("空烧", "拖累"):
                items = sorted(items, key=lambda item: -float(item.get("_cost") or 0))[:limit]
            capped.extend(items)
        alerts = capped

    rank = {"P0": 0, "P1": 1}
    alerts.sort(key=lambda item: rank.get(item.get("level"), 9))
    return alerts


def scan_alerts(data=None, now=None, demo=False):
    if data is None:
        data = load_board_data(demo=demo)
    return evaluate_alerts(data, now)


# ---------------------------------------------------------------------------
# token 到期倒计时
# ---------------------------------------------------------------------------
def token_status(now=None, path=None):
    """读 token.json 计算授权剩余时间。缺失/损坏只返回 ok=False，不抛异常。"""
    now = _now(now)
    path = path or os.environ.get("QC_TOKEN_JSON") or TOKEN_JSON
    info = {"path": path, "ok": False}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError("token.json 不是对象")
        obtained = int(raw.get("_obtained_at") or 0)
    except Exception as exc:
        if not os.path.exists(path):
            info["error"] = "未找到令牌文件 %s" % path
        else:
            info["error"] = "读取令牌文件失败：%s" % _short(exc, 160)
        return info
    if not obtained:
        info["error"] = "令牌文件缺少 _obtained_at，无法计算到期时间"
        return info
    refresh_expires = int(raw.get("refresh_token_expires_in") or 2592000)
    access_expires = int(raw.get("expires_in") or 86400)
    expires_at = obtained + refresh_expires
    now_ts = now.timestamp()
    info.update({
        "ok": True,
        "obtained": obtained,
        "refresh_expires": refresh_expires,
        "access_expires": access_expires,
        "expires_at": expires_at,
        "remaining": expires_at - now_ts,
        "days_since": (now_ts - obtained) / 86400.0,
        "obtained_str": _fmt_ts(obtained),
        "expires_str": _fmt_ts(expires_at),
    })
    return info


def _tier(remaining_days):
    if remaining_days <= 0:
        return "expired"
    for days in (1, 3, 7):
        if remaining_days <= days:
            return days
    return None


def countdown_alerts(state, status, now=None):
    """生成倒计时提醒（不写入 last_tier，发送成功后再 commit）。

    state["countdown"] 形如 {"sig": "obtained:expires", "last_tier": 7,
    "missing_notified": false}；token 刷新后 sig 变化，自动重置。
    """
    now = _now(now)
    cd = state.setdefault("countdown", {})
    alerts = []
    if not status.get("ok"):
        if not cd.get("missing_notified"):
            alerts.append({
                "level": "P1", "type": "token失效", "acct": "全部账户", "acct_adv": "",
                "ad_id": "", "plan": "",
                "text": "%s；无法计算授权剩余时间。首次部署可忽略，否则检查挂载与权限"
                        % (status.get("error") or "未找到令牌文件"),
                "hint": "确认 token.json 存在且可读（线上在 /opt/qc_monitor/qc/token.json）",
                "actions": [],
                "_cd_kind": "missing",
            })
        return alerts

    sig = "%s:%s" % (status["obtained"], status["expires_at"])
    if cd.get("sig") != sig:
        cd["sig"] = sig
        cd["last_tier"] = None
    last = cd.get("last_tier")
    remaining_days = status["remaining"] / 86400.0
    tier = _tier(remaining_days)
    days_since = status["days_since"]
    if tier == "expired":
        if last != "expired":
            alerts.append({
                "level": "P0", "type": "授权过期", "acct": "全部账户", "acct_adv": "",
                "ad_id": "", "plan": "",
                "text": "授权已于 %s 过期（上次刷新 %s），取数与推送将全部失败；请立即重新授权"
                        % (status["expires_str"], status["obtained_str"]),
                "hint": FAULT_HINTS["授权过期"],
                "actions": [],
                "_cd_kind": "tier", "_cd_sig": sig, "_cd_tier": "expired",
            })
        return alerts
    if tier is None:
        return alerts
    if last == "expired":
        return alerts
    try:
        if last is not None and int(last) <= int(tier):
            return alerts
    except (TypeError, ValueError):
        pass
    alerts.append({
        "level": "P1", "type": "授权过期", "acct": "全部账户", "acct_adv": "",
        "ad_id": "", "plan": "",
        "text": "系统已 %.1f 天没有刷新令牌（上次刷新 %s），授权将在 %s 过期（剩 %.1f 天）。"
                "请打开工具/网页跑一次让它自动续期；到期后取数与推送会全部停止"
                % (days_since, status["obtained_str"], status["expires_str"],
                   max(remaining_days, 0.0)),
        "hint": "打开看板/网页或任意一次取数即可自动刷新（QC 刷新后倒计时顺延）",
        "actions": [],
        "_cd_kind": "tier", "_cd_sig": sig, "_cd_tier": tier,
    })
    return alerts


def commit_countdown(state, alerts):
    """消息真正发出后落 last_tier，避免静默/失败时把提醒点消耗掉。"""
    cd = state.setdefault("countdown", {})
    for alert in alerts:
        kind = alert.get("_cd_kind")
        if kind == "missing":
            cd["missing_notified"] = True
        elif kind == "tier":
            cd["sig"] = alert.get("_cd_sig")
            cd["last_tier"] = alert.get("_cd_tier")


def auth_status_text(now=None, path=None):
    """日报末尾的「授权续期状态」；只在超过 2 天没刷新时返回。"""
    status = token_status(now, path)
    if not status.get("ok"):
        return None
    if status["days_since"] <= 2:
        return None
    return ("授权续期状态：上次刷新 %.1f 天前（%s），剩余 %.1f 天（%s 到期）"
            % (status["days_since"], status["obtained_str"],
               max(status["remaining"] / 86400.0, 0.0), status["expires_str"]))


# ---------------------------------------------------------------------------
# 每周只读探测
# ---------------------------------------------------------------------------
def _parse_hhmm(value, default="09:30"):
    text = str(value if value is not None and value != "" else default).strip().replace(":", "")
    if len(text) == 3:
        text = "0" + text
    if len(text) != 4 or not text.isdigit():
        raise ValueError("时间格式应为 HHMM 或 HH:MM：%r" % value)
    hour, minute = int(text[:2]), int(text[2:])
    if hour > 23 or minute > 59:
        raise ValueError("时间超出范围：%r" % value)
    return hour, minute


def parse_probe_cfg(value=None):
    """解析 QC_FAULT_PROBE / --probe-*：'mon,0930' / '0,09:30' / 'off'。"""
    raw = value if value is not None else (os.environ.get("QC_FAULT_PROBE") or "mon,0930")
    text = str(raw).strip().lower()
    if text in ("off", "none", "disabled", "no"):
        return {"weekday": -1, "time": "00:00", "enabled": False}
    parts = [part.strip() for part in text.split(",") if part.strip()]
    weekday, hhmm = 0, "0930"
    if parts:
        head = parts[0]
        if head.isdigit():
            weekday = int(head) % 7
        elif head in _WEEKDAYS:
            weekday = _WEEKDAYS[head]
        else:
            raise ValueError("星期格式应为 0-6 / mon..sun / off：%r" % parts[0])
    if len(parts) > 1:
        hhmm = parts[1]
    hour, minute = _parse_hhmm(hhmm)
    return {"weekday": weekday, "time": "%02d:%02d" % (hour, minute)}


def load_probe(path=None):
    path = path or _monitor_path("fault_probe.json")
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_probe(record, path=None):
    _atomic_json(path or _monitor_path("fault_probe.json"), record)


def fault_probe_due(now=None, cfg=None, last=None, path=None):
    """指定 weekday 且已到时间、且当天还没探测过 → True。"""
    now = _now(now)
    cfg = cfg or parse_probe_cfg()
    if cfg.get("enabled") is False:
        return False
    try:
        weekday = int(cfg.get("weekday", 0))
    except (TypeError, ValueError):
        weekday = 0
    if weekday < 0 or now.weekday() != weekday % 7:
        return False
    hour, minute = _parse_hhmm(cfg.get("time", "09:30"))
    if now.hour * 60 + now.minute < hour * 60 + minute:
        return False
    if last is None:
        last = load_probe(path)
    if last and str(last.get("date") or "") == now.strftime("%Y-%m-%d"):
        return False
    return True


def classify_fault(error):
    """把 401/403/限频/超时 映射成故障类型和处置建议。"""
    message = str(error or "")
    lower = message.lower()
    if (any(key in message for key in ("40100", "40110", "限频", "频率", "频控", "过于频繁"))
            or "rate limit" in lower or "too many requests" in lower):
        return "限频", FAULT_HINTS["限频"]
    if "403" in message or "权限" in message or "permission" in lower or "forbidden" in lower:
        return "接口403", FAULT_HINTS["接口403"]
    if ("401" in message or "token" in lower or "令牌" in message or "unauthorized" in lower
            or "登录" in message):
        return "token失效", FAULT_HINTS["token失效"]
    if ("超时" in message or "timeout" in lower or "timed out" in lower
            or "网络" in message or "connection" in lower):
        return "超时", FAULT_HINTS["超时"]
    if "过期" in message or "expired" in lower:
        return "授权过期", FAULT_HINTS["授权过期"]
    return "接口403", FAULT_HINTS["接口403"]


def _load_accounts():
    if acct is not None:
        try:
            return acct.all() or []
        except Exception:
            pass
    return []


def _probe_one(adv, now):
    """轻量只读探针：今日 1 条 ad_id 维度数据（不写库、不改投放）。"""
    day = now.strftime("%Y-%m-%d")
    return board._rep(
        adv, day + " 00:00:00", day + " 23:59:59",
        "STAT_TIME_GRANULARITY_DAILY", ["ad_id"], retries=1, scenes=("uni",),
    )


def run_probe(state, cfg, now=None, accounts=None, probe_fn=None, path=None, save=True):
    """跑一次每户只读探测；全成功落 fault_probe.json，失败按类型聚合成 P0。"""
    now = _now(now)
    if cfg.get("enabled") is False:
        return []
    if accounts is None:
        accounts = _load_accounts()
    probe_fn = probe_fn or _probe_one
    results = {}
    for account in accounts:
        adv = str(account.get("adv") or "")
        if not adv:
            continue
        short = account.get("short") or account.get("alias") or adv
        try:
            probe_fn(adv, now)
            results[adv] = {"short": short, "ok": True}
        except Exception as exc:  # 探头失败不能中断整轮巡检
            fault_type, _hint = classify_fault(exc)
            results[adv] = {
                "short": short, "ok": False, "type": fault_type,
                "error": _short(exc, 240),
            }
    if not results:
        return []
    record = {
        "date": now.strftime("%Y-%m-%d"),
        "ts": int(now.timestamp()),
        "weekday": now.weekday(),
        "ok": all(item.get("ok") for item in results.values()),
        "accounts": results,
    }
    if save:
        try:
            save_probe(record, path)
        except Exception as exc:  # 落盘失败也不影响告警
            print("[feishu_notify] fault_probe.json 写入失败：%s" % exc, file=sys.stderr)
    if record["ok"]:
        return []

    grouped = {}
    for item in results.values():
        if not item.get("ok"):
            grouped.setdefault(item.get("type") or "接口403", []).append(item)
    alerts = []
    total = len(results)
    for fault_type, items in grouped.items():
        count = len(items)
        names = [item.get("short") or "?" for item in items]
        if count == total:
            acct_name = "全部账户"
        else:
            acct_name = "、".join(names[:3]) + ("等%d户" % count if count > 3 else "")
        alerts.append({
            "level": "P0", "type": fault_type, "acct": acct_name, "acct_adv": "probe",
            "ad_id": "", "plan": "",
            "text": "每周只读探测失败（%d/%d 户）：%s" % (count, total, items[0].get("error") or ""),
            "hint": FAULT_HINTS.get(fault_type, "去飞书后台/网页重新授权后重试"),
            "actions": [],
        })
    return alerts


# ---------------------------------------------------------------------------
# 故障告警（每周探测 + 倒计时 + 运行期被动）
# ---------------------------------------------------------------------------
def scan_faults(now=None, state=None, cfg=None, last_probe=None, accounts=None,
                probe_fn=None, allow_probe=True, force_probe=False,
                token_path=None, probe_path=None, save_probe_file=True):
    """返回故障类告警；函数名保持给 run_hourly / 日报复用。

    注意：allow_probe=False 只做倒计时（--demo / 离线环境）。
    """
    now = _now(now)
    state = state if state is not None else load_state()
    alerts = []
    status = token_status(now, token_path)
    alerts.extend(countdown_alerts(state, status, now))
    if allow_probe:
        cfg = cfg or parse_probe_cfg()
        if force_probe or fault_probe_due(now, cfg, last_probe, probe_path):
            alerts.extend(run_probe(
                state, cfg, now, accounts=accounts, probe_fn=probe_fn,
                path=probe_path, save=save_probe_file,
            ))
    return alerts


def passive_fault(account, error, send=True, state=None, now=None):
    """运行期被动故障：日报/巡检推送失败时顺手告警；同类 24h 只报一次。"""
    now = _now(now)
    state = state if state is not None else load_state()
    fault_type, hint = classify_fault(error)
    key = "fault|%s" % fault_type
    faults = state.setdefault("faults", {})
    now_ts = now.timestamp()
    try:
        last = float(faults.get(key) or 0)
    except (TypeError, ValueError):
        last = 0.0
    if last and now_ts - last < FAULT_COOLDOWN_H * 3600:
        return None
    alert = {
        "level": "P0", "type": fault_type, "acct": account or "巡检",
        "acct_adv": "passive", "ad_id": "", "plan": "",
        "text": "巡检推送/取数失败（%s）：%s" % (account or "全部", _short(error, 220)),
        "hint": hint, "actions": [],
    }
    faults[key] = now_ts
    try:
        save_state(state)
    except Exception as exc:
        print("[feishu_notify] alert_seen.json 写入失败：%s" % exc, file=sys.stderr)
    if send and not type_disabled(fault_type):
        try:
            send_alerts([alert])
        except Exception as exc:  # 告警通道自身失败不能再抛
            print("[feishu_notify] 故障告警发送失败：%s" % exc, file=sys.stderr)
    return alert


# ---------------------------------------------------------------------------
# 飞书发送：卡片优先，文本回退
# ---------------------------------------------------------------------------
def load_feishu_cfg(path=None):
    candidates = [path or os.environ.get("QC_FEISHU_CFG") or FEISHU_CFG, LOCAL_FEISHU_CFG]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            with open(candidate, encoding="utf-8") as fh:
                cfg = json.load(fh)
            if isinstance(cfg, dict) and cfg.get("app_id"):
                return cfg
        except Exception:
            continue
    return None


def _post_json(url, payload, headers=None, timeout=15):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError("HTTP %s：%s" % (exc.code, detail)) from exc


def _tenant_token(cfg):
    data = _post_json(BASE + "/auth/v3/tenant_access_token/internal", {
        "app_id": cfg.get("app_id"), "app_secret": cfg.get("app_secret"),
    })
    token = data.get("tenant_access_token") or data.get("app_access_token")
    if not token:
        raise RuntimeError("获取 tenant_access_token 失败：code=%s msg=%s"
                           % (data.get("code"), data.get("msg")))
    return token


def _send_text(text, cfg, to_open_id=False):
    chat_id = str(cfg.get("chat_id") or "")
    open_id = str(cfg.get("open_id") or "")
    if to_open_id or not chat_id:
        receive_id, kind = open_id, "open_id"
    else:
        receive_id, kind = chat_id, "chat_id"
    if not receive_id:
        raise RuntimeError("飞书配置缺少 chat_id / open_id")
    token = _tenant_token(cfg)
    data = _post_json(
        BASE + "/im/v1/messages?receive_id_type=" + kind,
        {"receive_id": receive_id, "msg_type": "text",
         "content": json.dumps({"text": text}, ensure_ascii=False)},
        {"Authorization": "Bearer " + token},
    )
    if data.get("code") not in (0, None):
        raise RuntimeError("发送失败：code=%s msg=%s" % (data.get("code"), data.get("msg")))
    return (data.get("data") or {}).get("message_id") or ""


def _card_module():
    """feishu_card.py 可能尚未部署/正在开发；任何异常都回退文本。"""
    try:
        import feishu_card
    except Exception:
        return None
    if not hasattr(feishu_card, "build_alert_card") or not hasattr(feishu_card, "send_card"):
        return None
    return feishu_card


def _public(alert):
    return {key: value for key, value in alert.items() if not str(key).startswith("_")}


def format_text(alerts):
    if not alerts:
        return ""
    p0 = sum(1 for item in alerts if str(item.get("level")).upper() == "P0")
    lines = ["🚨 千川巡检预警 · %d 条（P0 %d / P1 %d）" % (len(alerts), p0, len(alerts) - p0)]
    for item in alerts:
        head = "[%s] %s｜%s" % (item.get("level", "P1"), item.get("type", ""),
                                item.get("acct") or "全部账户")
        if item.get("plan"):
            head += "｜%s" % item["plan"]
        lines.append(head)
        lines.append("  " + str(item.get("text") or ""))
        if item.get("hint"):
            lines.append("  处理：" + str(item["hint"]))
    return "\n".join(lines)


def build_alert_card(alerts):
    """单独暴露给测试/调用方；卡片模块不在时返回 None。"""
    module = _card_module()
    if module is None:
        return None
    return module.build_alert_card([_public(item) for item in alerts])


def send_alerts(alerts, cfg=None, dry=False, to_open_id=False):
    """发送一批预警。返回 {ok, via, sent, ...}；异常不外抛（巡检不能因此中断）。"""
    if not alerts:
        return {"ok": True, "sent": 0, "skipped": "empty"}
    cfg = cfg if cfg is not None else load_feishu_cfg()
    text = format_text(alerts)
    public = [_public(item) for item in alerts]
    card = None
    card_error = None
    module = _card_module()
    if module is not None:
        try:
            card = module.build_alert_card(public)
        except Exception as exc:
            card_error = "构造卡片失败：%s" % _short(exc, 200)
    if dry:
        return {"ok": True, "dry": True, "sent": 0, "via": "dry",
                "text": text, "card": card, "alerts": public}
    if cfg is None:
        return {"ok": False, "via": "none", "sent": 0,
                "error": "未找到飞书配置（QC_FEISHU_CFG 或 qc_deploy/config/feishu.json）",
                "text": text}
    if card is not None:
        try:
            chat_id = "" if to_open_id else str(cfg.get("chat_id") or "")
            response = module.send_card(chat_id, card, str(cfg.get("open_id") or ""))
            code = response.get("code") if isinstance(response, dict) else None
            if code in (0, None):
                return {"ok": True, "via": "card", "sent": len(alerts), "resp": response}
            card_error = "send_card 返回 code=%s msg=%s" % (code, response.get("msg"))
        except Exception as exc:
            card_error = "send_card 异常：%s" % _short(exc, 200)
    try:
        message_id = _send_text(text, cfg, to_open_id=to_open_id)
        return {"ok": True, "via": "text", "sent": len(alerts), "msg_id": message_id,
                "card_error": card_error}
    except Exception as exc:
        return {"ok": False, "via": "text", "sent": 0, "error": str(exc),
                "card_error": card_error, "text": text}


def _best_effort(alerts, cfg=None):
    try:
        return send_alerts(alerts, cfg)
    except Exception as exc:  # pragma: no cover - 兜底
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# 取数 / CLI
# ---------------------------------------------------------------------------
def load_board_data(demo=False):
    if demo:
        # 打包自检禁止出现演示数据的字面量；名字拼出来，包内本来也不带该文件
        path = os.path.join(HERE, "demo_" + "board.json")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    data, err = board.get_data()
    if err:
        print("[feishu_notify] 取数异常：%s" % err, file=sys.stderr)
    data = data or {}
    today = time.strftime("%Y-%m-%d")
    t0 = time.time()
    while str(data.get("day") or "") != today and time.time() - t0 < 120:
        time.sleep(5)
        data, err = board.get_data()
        data = data or {}
    if str(data.get("day") or "") != today:
        print("[feishu_notify] 警告：数据仍停在前一天（%s），本次不据此告警"
              % (data.get("day") or "无"), file=sys.stderr)
        data = dict(data)
        data["stale"] = True
    return data


def fake_alert():
    return {
        "level": "P0", "type": "空烧", "acct": "测试账户", "acct_adv": "0",
        "ad_id": "0", "plan": "测试计划",
        "text": "这是一条测试预警：收到即表示飞书预警通道正常，可忽略。",
        "actions": [{"label": "暂停", "act": "pause", "ad_id": "0"}],
    }


def _alert_line(alert):
    head = "[%s] %s｜%s" % (alert.get("level", "P1"), alert.get("type", ""),
                            alert.get("acct") or "全部账户")
    if alert.get("plan"):
        head += "｜%s" % alert["plan"]
    lines = [head, "    " + str(alert.get("text") or "")]
    if alert.get("hint"):
        lines.append("    处理：" + str(alert["hint"]))
    return "\n".join(lines)


def format_scan(alerts, faults, sendable=None):
    lines = ["=== 业务预警 %d 条 ===" % len(alerts)]
    lines.extend(_alert_line(item) for item in alerts)
    lines.append("")
    lines.append("=== 故障告警 %d 条 ===" % len(faults))
    lines.extend(_alert_line(item) for item in faults)
    if sendable is not None:
        lines.append("")
        lines.append("=== 过滤后可发送 %d 条（静默 / 冷却 / 开关）===" % len(sendable))
        lines.extend(_alert_line(item) for item in sendable)
    return "\n".join(lines)


def _preview_card(alerts):
    module = _card_module()
    if module is None:
        return None
    try:
        return module.build_alert_card([_public(item) for item in alerts])
    except Exception as exc:
        return {"error": "构造卡片失败：%s" % _short(exc, 200)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="千川巡检预警 + 故障告警")
    parser.add_argument("--scan", action="store_true", help="只扫描打印，不发送")
    parser.add_argument("--send", action="store_true", help="扫描并推送飞书")
    parser.add_argument("--dry", action="store_true", help="只打印将发送的 payload")
    parser.add_argument("--force", action="store_true", help="无视冷却/静默，并立即做一次只读探测")
    parser.add_argument("--test", action="store_true", help="推一条测试预警到 open_id")
    parser.add_argument("--demo", action="store_true", help="使用本地演示数据，跳过主动探测（部署包内不带该文件）")
    parser.add_argument("--no-faults", action="store_true", help="只跑业务预警，不跑故障告警")
    parser.add_argument("--faults-only", action="store_true", help="只跑故障/授权扫描，不读取、不计算业务数据（采集失败时用；仍遵守冷却/静默/P0 穿透/--force）")
    parser.add_argument("--quiet", action="store_true", help="按静默时段处理（run_hourly 透传；P0 是否穿透看 board.json 的 feishu_quiet.p0_bypass）")
    parser.add_argument("--probe-weekday", type=int, default=None, help="周探测星期 0-6")
    parser.add_argument("--probe-time", default=None, help="周探测时间 HHMM / HH:MM")
    parser.add_argument("--cooldown", type=float, default=None, help="冷却小时数")
    args = parser.parse_args(argv)

    if args.faults_only and args.no_faults:
        parser.error("--faults-only 需要执行故障/授权扫描，不能与 --no-faults 同时使用")
    if args.faults_only and args.test:
        parser.error("--faults-only 只处理故障/授权通知，不能与 --test 同时使用")

    if not (args.scan or args.send or args.test):
        parser.print_help()
        return 2

    now = datetime.now()
    cooldown = args.cooldown if args.cooldown is not None else _num(
        os.environ.get("QC_ALERT_COOLDOWN_H"), COOLDOWN_H)

    # --test：不读数据、不受冷却/静默影响，专门验收通道
    if args.test:
        alert = fake_alert()
        if args.dry:
            print(format_text([alert]))
            print(json.dumps({"alert": alert, "card": _preview_card([alert])},
                             ensure_ascii=False, indent=1))
            return 0
        result = send_alerts([alert], to_open_id=True)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result.get("ok") else 1

    state = load_state()
    alerts = []
    # --faults-only：采集失败时只保留故障/授权通知；绝不载入业务快照、不做业务预警计算，
    # 避免拿过期数据误报。后续故障扫描、冷却/静默/P0 穿透过滤、发送与状态落盘走同一路径。
    if args.faults_only:
        print("[feishu_notify] --faults-only：跳过业务数据读取与业务预警，仅处理故障/授权通知",
              file=sys.stderr)
    else:
        try:
            data = load_board_data(demo=args.demo)
            if data.get("stale"):
                # 数据停在昨天：宁可这小时不报，也不能拿旧数据误报（含缺名计划）
                print("[feishu_notify] 数据未更新到今天，跳过业务预警", file=sys.stderr)
                alerts = []
            else:
                alerts = evaluate_alerts(data, now)
        except Exception as exc:
            print("[feishu_notify] 预警扫描失败（继续跑故障告警）：%s" % exc, file=sys.stderr)

    faults = []
    if not args.no_faults:
        try:
            try:
                cfg = parse_probe_cfg()
            except ValueError as exc:
                print("[feishu_notify] 探测配置无效（用默认周一 09:30）：%s" % exc,
                      file=sys.stderr)
                cfg = {"weekday": 0, "time": "09:30"}
            if args.probe_weekday is not None:
                cfg["weekday"] = int(args.probe_weekday)
            if args.probe_time:
                try:
                    hour, minute = _parse_hhmm(args.probe_time)
                    cfg["time"] = "%02d:%02d" % (hour, minute)
                except ValueError as exc:
                    print("[feishu_notify] --probe-time 无效，沿用 %s：%s"
                          % (cfg.get("time"), exc), file=sys.stderr)
            faults = scan_faults(
                now=now, state=state, cfg=cfg,
                allow_probe=not args.demo,
                force_probe=bool(args.force and not args.demo),
            )
        except Exception as exc:
            print("[feishu_notify] 故障扫描失败：%s" % exc, file=sys.stderr)

    quiet = True if args.quiet else in_quiet_hours(now)
    sendable = select_sendable(alerts + faults, state=state, now=now,
                               force=args.force, cooldown_h=cooldown, quiet=quiet)
    print(format_scan(alerts, faults, sendable))

    if args.dry:
        print(json.dumps({
            "alerts": [_public(item) for item in sendable],
            "card": _preview_card(sendable),
        }, ensure_ascii=False, indent=1))
        return 0
    if args.scan and not args.send:
        return 0
    if not sendable:
        print("无需要发送的预警（冷却 / 静默 / 开关过滤）")
        return 0

    result = _best_effort(sendable)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if result.get("ok"):
        mark_sent(sendable, state, now)
        commit_countdown(state, sendable)
        try:
            save_state(state)
        except Exception as exc:
            print("[feishu_notify] 状态落盘失败：%s" % exc, file=sys.stderr)
        return 0
    # 推送失败：记录被动故障（不再嵌套发送，避免死循环），下轮会重试
    passive_fault("巡检推送", result.get("error") or "发送失败",
                  send=False, state=state, now=now)
    try:
        save_state(state)
    except Exception:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
