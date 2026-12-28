"""AI 诊断的确定性规则层（只读缓存，不调用千川 API / 模型 / 刷新）。

对外契约（见 /tmp/qc_ai_impl_contract.md §3）::

    diagnose_plan(me, adv, ad_id, data=None) -> artifact
    diagnose_account(me, adv, data=None) -> artifact
    build_messages(record) -> list[dict]
    validate_narrative(record, raw_text) -> (ok, narrative|None, code)

设计原则
--------
1. **数字只来自 canonical**：规则文本里的金额/ROI/百分比全部由本文件生成并写入
   ``canonical.facts``；AI 只能引用字面量（``allowed_numbers`` 白名单），输出走同一套
   校验，不会出现"模型自己算一个数"的情况。
2. **只读**：``data=None`` 时只读 ``board._cache_get("today")`` 或
   ``board.CACHE_TODAY`` 缓存文件，绝不调用 ``get_data(force=True)``、不刷新、
   不触网。无缓存/缓存损坏时抛 ``DiagnoseError("data_unavailable")``。
3. **权限先于读取**：首先校验 ``me.scope``（再查 adv 是否存在），越权一律
   ``not_found``，不泄露"该 adv 存在但你无权"。``hide_balance`` 时从源数据里
   就跳过 ``bal`` 字段，artifact / prompt / 规则文本里不会出现"余额"字样或数值。
4. **阈值保守**：低于 1 元视为样本不足（不判断 ROI）；30 元以下"有消耗无净成交"
   只作提示不判风险；80 元起才输出"空耗"风险；预算使用率 85%/100% 只作提醒。
   所有阈值集中在文件顶部并注释依据，方便产品调整。
5. **脱敏**：artifact / prompt 只出现"当前计划/当前账户/计划一"等标签，不出现
   adv、ad_id、计划名、用户名、uid 等可识别信息（时间与数字除外）。

本模块只依赖标准库；``board`` 为懒加载（避免循环导入/测试注入）。
"""

from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

# ---------------------------------------------------------------------------
# 可调阈值（保守，集中在文件顶部；改这里即可，规则文本随之变化）
# ---------------------------------------------------------------------------
IDLE_COST = 1.0  # 窗口消耗 < 1 元：样本不足，不判断 ROI / 不判风险
DRY_MIN_COST = 80.0  # 有消耗无净成交：消耗 >= 80 元才升级为"空耗"风险
WEAK_MIN_COST = 30.0  # 30~80 元有消耗无净成交：仅提示（不出"空耗"结论）
ANOMALY_MIN_COST = 80.0  # 分时异常：该小时消耗 >= 80 元才纳入
BUDGET_NEAR_PCT = 85.0  # 单日预算使用率达到 85% 提醒
BUDGET_OVER_PCT = 100.0  # 达到 100% 提醒已触顶
RISK_RATIO = 0.75  # 有目标时：ROI 低于目标 75% 视为"明显低于"
ROI_EPS = 0.005  # 展示两位小数带来的边界容差
TIMEOUT_STALE_HOURS = 24  # 缓存数据超过 24 小时：提示可能滞后
MAX_FACTS = 24  # 裁剪后最多保留的事实条数（正常不会触发）
MAX_FINDINGS = 6
MAX_OBSERVATIONS = 6
MAX_OBS_EVIDENCE = 4
MAX_OBSERVATIONS_TEXT = 300
MAX_SUMMARY = 400
MAX_NEXT_STEP = 200
NEXT_STEPS_MIN, NEXT_STEPS_MAX = 1, 4
MAX_CAVEAT = 300
MAX_TOTAL_TEXT = 3000
MAX_RAW_CHARS = 20000
MAX_QUESTION = 300
FOLLOWUP_MAX_CHARS = 400  # 用户追问长度上限
FOLLOWUP_REPLY_MAX = 1200  # 单条 AI 回答长度上限
FOLLOWUP_HISTORY_MAX = 12  # 保留最近 12 条对话（6 轮）
PROMPT_MAX_CHARS = 6000
MAX_PAYLOAD_CHARS = 4700  # 给 system prompt 留 ~1300 字符的余量

TONE_LABELS = {"favorable": "偏有利", "neutral": "中性", "caution": "需重点准备"}
TONE_ORDER = ("favorable", "neutral", "caution")

PLAN_STATE_LABELS = {
    "ok": "达标",
    "risk": "低于目标",
    "bad": "明显低于目标",
    "dry": "有消耗无净成交",
    "weak": "消耗较小，暂不判断",
    "idle": "消耗不足，暂不判断",
    "paused": "已暂停",
    "unknown": "暂不判断",
}
# 风险程度排序：越靠前越优先进入"重点计划"摘要（最多 5 个）。
PLAN_STATE_RANK = {
    "bad": 0,
    "risk": 1,
    "dry": 2,
    "weak": 3,
    "idle": 4,
    "paused": 5,
    "unknown": 6,
    "ok": 7,
}
LEVEL_ORDER = {"risk": 0, "watch": 1, "info": 2, "positive": 3}

RULE_THRESHOLDS = {
    "idle_cost": IDLE_COST,
    "dry_min_cost": DRY_MIN_COST,
    "weak_min_cost": WEAK_MIN_COST,
    "anomaly_min_cost": ANOMALY_MIN_COST,
    "budget_near_pct": BUDGET_NEAR_PCT,
    "budget_over_pct": BUDGET_OVER_PCT,
    "risk_ratio": RISK_RATIO,
    "roi_eps": ROI_EPS,
    "stale_hours": TIMEOUT_STALE_HOURS,
}

RULES_VERSION = "ai_diagnose/1.0"
SCHEMA_ARTIFACT = "qc.ai.diagnosis/1"


class DiagnoseError(Exception):
    """带安全中文文案与固定小写错误码的诊断异常。"""

    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or "诊断暂不可用，请稍后重试。"
        super().__init__(self.message)


# ---------------------------------------------------------------------------
# board 懒加载（测试可注入 fake；绝不调用写/刷新/接口）
# ---------------------------------------------------------------------------
_board: Any = None
_board_loaded = False
_video_mod: Any = None
_video_loaded = False
_live_room_mod: Any = None
_live_room_loaded = False


def _get_board():
    global _board, _board_loaded
    if not _board_loaded:
        _board_loaded = True
        try:
            try:
                from . import board as _b  # type: ignore
            except Exception:  # pragma: no cover - 直接以脚本方式导入时
                import board as _b  # type: ignore
            _board = _b
        except Exception:  # pragma: no cover
            _board = None
    return _board


def _get_video():
    global _video_mod, _video_loaded
    if not _video_loaded:
        _video_loaded = True
        try:
            try:
                from . import video as _v  # type: ignore
            except Exception:  # pragma: no cover
                import video as _v  # type: ignore
            _video_mod = _v
        except Exception:  # pragma: no cover
            _video_mod = None
    return _video_mod


def _get_live_room():
    global _live_room_mod, _live_room_loaded
    if not _live_room_loaded:
        _live_room_loaded = True
        try:
            try:
                from . import live_room as _lr  # type: ignore
            except Exception:  # pragma: no cover
                import live_room as _lr  # type: ignore
            _live_room_mod = _lr
        except Exception:  # pragma: no cover
            _live_room_mod = None
    return _live_room_mod


def _load_data() -> dict:
    """只读缓存；失败抛 data_unavailable（不触发任何刷新/API）。"""
    b = _get_board()
    if b is not None:
        cache_get = getattr(b, "_cache_get", None)
        if callable(cache_get):
            try:
                got = cache_get("today")
            except Exception:
                got = None
            # board._cache_get("today") 当前实现返回 (data, at)；旧版/测试 fake 可能
            # 直接返回 data dict，两种都兼容。绝不调用 get_data/_warm_async/_build。
            if isinstance(got, tuple) and got and isinstance(got[0], dict):
                cached = got[0]
            elif isinstance(got, dict):
                cached = got
            else:
                cached = None
            if _looks_like_data(cached):
                return cached
    path = getattr(b, "CACHE_TODAY", None) if b is not None else None
    if not path:
        path = os.environ.get("QC_BOARD_CACHE") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "cache", "today.json"
        )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except Exception:
        raise DiagnoseError(
            "data_unavailable", "看板暂无可用缓存数据，请先在页面完成一次刷新后再试。"
        )
    if isinstance(doc, dict) and "data" in doc:
        inner = doc.get("data")
        if not _looks_like_data(inner):
            raise DiagnoseError("data_unavailable", "看板缓存数据不完整，请重新刷新后再试。")
        return inner
    if _looks_like_data(doc):
        return doc
    raise DiagnoseError("data_unavailable", "看板缓存数据不完整，请重新刷新后再试。")


def _looks_like_data(d) -> bool:
    """最小结构校验：至少要有 accounts 或 advs 列表/字典，且有 plans（list）。"""
    if not isinstance(d, dict):
        return False
    accounts = d.get("accounts")
    advs = d.get("advs")
    has_acct = isinstance(accounts, list) or isinstance(advs, (list, dict))
    return has_acct and isinstance(d.get("plans"), list)


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _num(v: Any):
    """严格数值：排除 bool（bool 是 int 子类）；无法解析返回 None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return float(v)
    if isinstance(v, str):
        try:
            x = float(v.replace(",", "").strip())
        except Exception:
            return None
        if x != x or x in (float("inf"), float("-inf")):
            return None
        return x
    return None


def _clean_text(s: Any, limit: int = 500) -> str:
    """单行化外部文本（去控制字符/换行），防止提示词注入者用换行伪造结构。"""
    if s is None:
        return ""
    t = str(s).replace("\u3000", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    t = "".join(ch for ch in t if ord(ch) >= 32 and ord(ch) != 127)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def _money(v: float) -> str:
    return "¥{:,.2f}".format(v)


def _pct(v: float) -> str:
    return "{:.1f}%".format(v)


def _same_id(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        # 不能先转 float：19 位计划的 ad_id 超出 2^53，float 比较会把两个不同 ID
        # 误判为同一条（或把 LONG_ID 与 ...123 混为一条）。Python 的
        # int/float 比较本身按精确值处理，这里直接比较即可。
        return a == b
    return str(a).strip() == str(b).strip() and str(a).strip() != ""


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


# 数字抽取：只接受干净数字/千分位（可选 万/亿）。前面紧邻字母/数字/下划线的不算
# （因此 E1、F2 这类证据编号不会被当成数字）。日期、百分比、金额都会命中。
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(万|亿)?"
)


def _extract_numbers(text: Any) -> set:
    out = set()
    if not isinstance(text, str) or not text:
        return out
    for m in _NUM_RE.finditer(text):
        raw = m.group(1).replace(",", "")
        try:
            v = float(raw)
        except Exception:
            continue
        unit = m.group(2)
        if unit == "万":
            v *= 10000.0
        elif unit == "亿":
            v *= 100000000.0
        out.add(round(v, 6))
    return out


def _parse_dt(s: Any):
    if not isinstance(s, str):
        return None
    t = s.strip()
    if not t:
        return None
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except Exception:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(t, fmt)
                break
            except Exception:
                dt = None
        if dt is None:
            return None
    tz = timezone(timedelta(hours=8))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _src_at_string(data: dict) -> str:
    raw = data.get("src_at")
    if isinstance(raw, str) and raw.strip():
        return _clean_text(raw, 40)
    day = _clean_text(data.get("day"), 20)
    upd = _clean_text(data.get("updated"), 20)
    if day and upd:
        if upd.startswith(day):
            return upd[:40]
        return (day + " " + upd)[:40]
    return day or upd


# ---------------------------------------------------------------------------
# 权限 / 目标解析
# ---------------------------------------------------------------------------
def _normalize_me(me: Any) -> dict:
    """规范 me。兼容 board 的 me：scope=None 表示全部；子账号 scope 为 adv 列表。

    也接受字符串 ``"all"``（仅明确表示全部）以及数字/数字字符串；未知的
    ``"self"`` 等值不猜测语义，一律按无权处理（fail-closed），绝不放大权限。
    """
    if not isinstance(me, dict) or not me:
        raise DiagnoseError("not_found", "未找到该账户或计划，或无权查看。")
    uid = me.get("uid")
    if isinstance(uid, bool) or not isinstance(uid, (str, int)) or str(uid).strip() == "":
        raise DiagnoseError("not_found", "未找到该账户或计划，或无权查看。")
    scope = me.get("scope")
    scope_ids = None
    if scope is None or scope == "all":
        scope_ids = None
    else:
        if isinstance(scope, (list, tuple, set)):
            raw = list(scope)
        elif isinstance(scope, (str, int)) and not isinstance(scope, bool):
            raw = [scope]
        else:
            raise DiagnoseError("not_found", "未找到该账户或计划，或无权查看。")
        scope_ids = set()
        for x in raw:
            if isinstance(x, bool):
                continue
            try:
                scope_ids.add(int(str(x).strip()))
            except Exception:
                continue
    return {
        "uid": str(uid).strip(),
        "scope": None if scope_ids is None else "sub",
        "sub_uids": scope_ids if scope_ids is not None else set(),
        "hide_balance": bool(me.get("hide_balance")),
    }


def _adv_int(adv: Any):
    """把 adv/ad_id 归一为 int；非法值返回 None（调用方按 not_found 处理）。"""
    if isinstance(adv, bool) or adv is None:
        return None
    if isinstance(adv, int):
        return adv
    if isinstance(adv, float):
        if adv != adv or adv != int(adv):
            return None
        return int(adv)
    if isinstance(adv, str):
        t = adv.strip()
        if not t or not t.lstrip("-").isdigit():
            return None
        try:
            return int(t)
        except Exception:
            return None
    return None


def _find_account(data: dict, adv: Any):
    """在 accounts（raw board）或 advs（dict/list，测试/视图）里找账户。"""
    advs = data.get("accounts")
    if not isinstance(advs, list):
        advs = data.get("advs")
    if isinstance(advs, dict):
        seq = list(advs.values())
    elif isinstance(advs, list):
        seq = advs
    else:
        seq = []
    for a in seq:
        if isinstance(a, dict) and _same_id(a.get("adv"), adv):
            return a
    return None


def _resolve_target(me: Any, adv: Any, data: dict) -> dict:
    """先校验 scope 再查账户：越权/非法 adv → not_found；可见但缓存缺账户 → data_unavailable。"""
    me_n = _normalize_me(me)
    adv_n = _adv_int(adv)
    if adv_n is None:
        raise DiagnoseError("not_found", "未找到该账户或计划，或无权查看。")
    if me_n["scope"] == "sub" and adv_n not in me_n.get("sub_uids", set()):
        raise DiagnoseError("not_found", "未找到该账户或计划，或无权查看。")
    a = _find_account(data, adv_n)
    if a is None:
        raise DiagnoseError("data_unavailable", "缓存中暂无该账户数据，请先刷新看板后再试。")
    return {"me": me_n, "adv": a, "adv_n": adv_n}


# ---------------------------------------------------------------------------
# 数据规范层：窗口 / 账户状态 / 计划状态
# ---------------------------------------------------------------------------
def _window_info(data: dict) -> dict:
    rg = data.get("range")
    if not isinstance(rg, dict):
        return {
            "label": "当前窗口",
            "text": "当前窗口",
            "single": False,
            "known": False,
            "start": "",
            "end": "",
        }
    label = _clean_text(rg.get("label") or rg.get("key"), 30) or "当前窗口"
    start = _clean_text(rg.get("start"), 24)
    end = _clean_text(rg.get("end"), 24)
    single = bool(rg.get("single"))
    if start and end and start != end:
        single = False
        text = "{}（{} 至 {}）".format(label, start, end)
    elif start or end:
        text = "{}（{}）".format(label, start or end)
    else:
        text = label
    return {"label": label, "text": text, "single": single, "known": True, "start": start, "end": end}


def _fmt_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return _clean_text(v, 60)


def _account_state(cost: float, net_gmv: float, net_roi) -> str:
    """账户三态：idle（样本不足）/ok（达标）/bad（低于警戒线）。"""
    if cost < IDLE_COST:
        return "idle"
    if net_roi is None:
        net_roi = net_gmv / cost if cost > 0 else None
    if net_roi is None:
        return "unknown"
    return "ok" if net_roi >= 0.0 else "unknown"


def _plan_state(cost: float, net_gmv: float, net_roi, overall, goal, warn) -> str:
    """本地派生计划状态（仅在 plan["state"] 缺失/非法时使用），口径与看板一致。

    roi 取 ``overall_roi``（有正数时优先）否则 ``net_roi``，与 board._plan_state
    的 ``p.get("overall_roi") or p.get("net_roi") or 0`` 保持同口径；目标优先
    plan.goal，缺省用账户警戒线 acct_warn。
    """
    if cost < IDLE_COST:
        return "idle"
    roi = overall if (overall is not None and overall > 0) else (net_roi if net_roi is not None else 0.0)
    target = goal if (goal is not None and goal > 0) else warn
    if net_gmv <= 0:
        return "dry" if cost >= DRY_MIN_COST else "weak"
    if target is not None and target > 0:
        if roi < target * RISK_RATIO - ROI_EPS:
            return "bad"
        if roi < target - ROI_EPS:
            return "risk"
    return "ok"


def _account_calc(a: dict) -> dict:
    cost = _num(a.get("cost")) or 0.0
    gmv = _num(a.get("gmv"))
    net_gmv = _num(a.get("net_gmv"))
    net_roi = _num(a.get("net_roi"))
    warn = _num(a.get("warn"))
    if warn is None:
        warn = _num(a.get("acct_warn"))
    gap = _num(a.get("gap"))
    n_on = _num(a.get("n_on"))
    n_live = _num(a.get("n_live"))
    today_cost = _num(a.get("today_cost"))
    if net_roi is None and cost > 0 and net_gmv is not None:
        net_roi = net_gmv / cost
    if net_roi is None:
        net_roi = 0.0
    if warn is None:
        warn = 0.0
    if gap is None:
        gap = max(0.0, warn * cost - (net_gmv or 0.0)) if cost > 0 else 0.0
    if net_gmv is None:
        net_gmv = 0.0

    mark_raw = a.get("mark")
    if cost < IDLE_COST:
        state = "idle"
    elif warn > 0:
        state = "ok" if net_roi >= warn - ROI_EPS else "bad"
    elif mark_raw in ("ok", "bad"):
        state = mark_raw
    else:
        state = "unknown"
    return {
        "cost": cost,
        "gmv": gmv,
        "net_gmv": net_gmv,
        "net_roi": net_roi,
        "warn": warn,
        "gap": gap,
        "n_on": n_on,
        "n_live": n_live,
        "today_cost": today_cost,
        "state": state,
    }


def _plan_calc(p: dict, warn) -> dict:
    cost = _num(p.get("cost")) or 0.0
    gmv = _num(p.get("gmv"))
    net_gmv = _num(p.get("net_gmv"))
    if net_gmv is None:
        net_gmv = 0.0
    net_roi = _num(p.get("net_roi"))
    if net_roi is None:
        net_roi = (net_gmv / cost) if cost > 0 else None
    overall = _num(p.get("overall_roi"))
    goal = _num(p.get("goal"))
    if goal is not None and goal <= 0:
        goal = None
    target = goal if goal is not None else warn
    use_overall = overall is not None and overall > 0 and (
        net_roi is None or abs(overall - net_roi) > ROI_EPS
    )
    eff_roi = overall if use_overall else net_roi
    raw_state = p.get("state")
    if raw_state in PLAN_STATE_LABELS and raw_state != "unknown":
        state = raw_state
    else:
        state = _plan_state(cost, net_gmv, net_roi, overall, goal, warn)
    gap = _num(p.get("gap"))
    if gap is None:
        gap = max(0.0, target * cost - net_gmv) if (cost > 0 and target is not None) else 0.0
    return {
        "plan": p,
        "cost": cost,
        "gmv": gmv,
        "net_gmv": net_gmv,
        "net_roi": net_roi,
        "overall": overall,
        "use_overall": use_overall,
        "eff_roi": eff_roi,
        "goal": goal,
        "target": target,
        "state": state,
        "gap": gap,
        "id": str(p.get("id") if p.get("id") is not None else ""),
    }


def _plan_budget(p: dict):
    """返回 (budget_value, budget_mode)；日预算缺失时 value=None, mode=''。"""
    b = p.get("budget")
    if isinstance(b, dict):
        mode = str(b.get("mode") or "").strip().lower()
        value = _num(b.get("value"))
        if mode == "infinite":
            return None, "infinite"
        if value is not None and value > 0:
            return value, "day"
        return None, mode
    value = _num(b)
    if value is not None and value > 0:
        return value, "day"
    return None, ""


# ---------------------------------------------------------------------------
# 事实/发现构建器
# ---------------------------------------------------------------------------
class _Builder:
    def __init__(self):
        self.facts: list = []
        self.findings: list = []
        self.limitations: list = []
        self._f = 0
        self._d = 0

    def fact(self, key: str, label: str, display: str, group: str = "core", value=None, unit=None) -> str:
        self._f += 1
        fid = "F{}".format(self._f)
        f = {"id": fid, "key": key, "group": group, "label": _clean_text(label, 60), "display": _clean_text(display, 160)}
        if value is not None and _num(value) is not None:
            f["value"] = value
        if unit:
            f["unit"] = unit
        self.facts.append(f)
        return fid

    def finding(self, level: str, rule: str, text: str, fids: list) -> None:
        self._d += 1
        ev = []
        for fid in fids:
            if not fid:
                continue
            eid = "E" + fid[1:]
            if eid not in ev:
                ev.append(eid)
        if not ev:
            return
        self.findings.append(
            {"id": "D{}".format(self._d), "rule": rule, "level": level, "text": _clean_text(text, 300), "evidence_ids": ev}
        )

    def limit(self, text: str) -> None:
        t = _clean_text(text, 200)
        if t and t not in self.limitations:
            self.limitations.append(t)

    def by_id(self, fid: str) -> dict:
        for f in self.facts:
            if f["id"] == fid:
                return f
        raise KeyError(fid)


def _finalize(
    *,
    kind: str,
    subject_label: str,
    b: _Builder,
    window_text: str,
    data_at: str,
    limits_prefix: list,
    stale: bool,
    extra_limits: list,
    restricted: bool = False,
    extra_display: dict | None = None,
    vocab: dict | None = None,
) -> dict:
    """把事实/发现固化成 artifact：tone、required、evidence、allowed_numbers、display。"""
    # 规则发现：过滤无证据的；稳定排序后重新编号 D1..；最多 6 条。
    findings = [f for f in b.findings if f.get("evidence_ids")]
    findings.sort(key=lambda f: LEVEL_ORDER.get(f["level"], 9))
    findings = findings[:MAX_FINDINGS]
    for i, f in enumerate(findings, 1):
        f["id"] = "D{}".format(i)

    # 事实总数上限：被 finding 引用的事实优先保留，其余按原顺序补足到 MAX_FACTS。
    if len(b.facts) > MAX_FACTS:
        needed_eids = set()
        for f in findings:
            needed_eids.update(f.get("evidence_ids") or [])
        chosen = [f for f in b.facts if ("E" + f["id"][1:]) in needed_eids]
        for f in b.facts:
            if len(chosen) >= MAX_FACTS:
                break
            if f not in chosen:
                chosen.append(f)
        keep_ids = {f["id"] for f in chosen}
        b.facts = [f for f in b.facts if f["id"] in keep_ids]

    if any(f["level"] == "risk" for f in findings):
        tone = "caution"
    elif any(f["level"] == "positive" for f in findings):
        tone = "favorable"
    else:
        tone = "neutral"

    required = []
    for f in findings:
        if f["level"] in ("risk", "positive"):
            for eid in f["evidence_ids"]:
                if eid not in required:
                    required.append(eid)

    # evidence 由 facts 一一映射，保证 "每条证据 = 一条事实文本"。
    ev_by_id = {"E" + f["id"][1:]: {"id": "E" + f["id"][1:], "fact_id": f["id"], "text": "{}：{}".format(f["label"], f["display"])} for f in b.facts}
    findings = [f for f in findings if all(e in ev_by_id for e in f["evidence_ids"])]
    # 裁剪后 required 重新计算（理论上不变）
    required = [e for e in required if e in ev_by_id]

    limitations = []
    for t in list(limits_prefix) + list(extra_limits) + list(b.limitations):
        tt = _clean_text(t, 200)
        if tt and tt not in limitations:
            limitations.append(tt)

    # 数字白名单：窗口、时间、事实、发现、限制、主体标签里的每个数字。
    texts = [window_text, data_at, subject_label]
    for f in b.facts:
        texts.extend([f["label"], f["display"]])
    for f in findings:
        texts.append(f["text"])
    texts.extend(limitations)
    allowed = set()
    for t in texts:
        allowed |= _extract_numbers(t)
    allowed_numbers = sorted(allowed)

    canonical = {
        "rules_version": RULES_VERSION,
        "subject": {"kind": kind, "label": subject_label},
        "window": window_text,
        "data_at": data_at,
        "restricted": bool(restricted),
        "tone": tone,
        "tone_label": TONE_LABELS[tone],
        "facts": b.facts,
        "findings": findings,
        # evidence 暴露全部事实（E=F 一一对应），required 只是必须被叙事覆盖的子集；
        # 否则 watch/info finding 的证据无法被模型合法引用。
        "evidence": [ev_by_id["E" + f["id"][1:]] for f in b.facts],
        "required_evidence_ids": required,
        "limitations": limitations,
        "allowed_numbers": allowed_numbers,
        "vocab": vocab or {"metrics": [], "literals": []},
    }

    # display：给前端/人看的卡片结构（数字与 canonical 完全同源）。
    sections = []
    groups = [
        ("context", "诊断背景"),
        ("core", "关键事实"),
        ("flow", "流量结构"),
        ("plans", "重点计划"),
        ("hourly", "异常时段"),
        ("products", "商品表现"),
        ("enrich_hourly", "分时表现"),
        ("enrich_materials", "素材表现"),
    ]
    for gkey, gtitle in groups:
        lines = ["{}：{}".format(f["label"], f["display"]) for f in b.facts if f["group"] == gkey]
        if lines:
            sections.append({"title": gtitle, "lines": lines})
    if findings:
        sections.append({"title": "规则发现", "lines": [f["text"] for f in findings]})
    if limitations:
        sections.append({"title": "数据边界", "lines": list(limitations)})
    disclaimer = (
        "本卡由本地规则模板与看板缓存生成，仅供投放复盘参考，不构成投放承诺；数据可能滞后，请以千川后台为准。"
    )
    display = {
        "title": "{}诊断 · {}".format(subject_label, TONE_LABELS[tone]),
        "subtitle": "{}｜数据截至 {}｜本地规则".format(window_text, data_at or "未提供"),
        "tone": tone,
        "tone_label": TONE_LABELS[tone],
        "sections": sections,
        "evidence": [{"id": e, "text": ev_by_id[e]["text"]} for e in required],
        "limitations": list(limitations),
        "data_at": data_at,
        "disclaimer": disclaimer,
        "restricted": bool(restricted),
    }
    if extra_display:
        display.update(extra_display)

    return {
        "schema": SCHEMA_ARTIFACT,
        "kind": kind,
        "engine_version": RULES_VERSION,
        "created_at": _now_iso(),
        "subject": {"kind": kind, "label": subject_label},
        "canonical": canonical,
        "display": display,
    }


def _context_facts(b: _Builder, window: dict, data_at: str, stale: bool) -> tuple:
    """写入诊断背景事实，返回 (window_fid, data_at_fid)。"""
    wf = b.fact("window", "时间窗口", window["text"], group="context")
    if data_at:
        df = b.fact("data_at", "数据截至", data_at, group="context")
    else:
        df = None
        b.limit("未提供缓存更新时间，无法判断数据是否滞后。")
    if stale:
        b.limit("缓存数据已超过 {} 小时，结论可能滞后，请先刷新看板并复核。".format(TIMEOUT_STALE_HOURS))
    if not window["known"]:
        b.limit("未提供时间窗口信息，未做趋势或预算进度判断。")
    return wf, df


def _stale_and_datarow(data: dict, data_at: str) -> bool:
    dt = _parse_dt(data_at)
    if dt is None:
        return False
    age = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
    return age > timedelta(hours=TIMEOUT_STALE_HOURS)


# ---------------------------------------------------------------------------
# 计划诊断
# ---------------------------------------------------------------------------
_MAT_CN = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


def _mat_alias(i: int) -> str:
    """素材脱敏标签：素材一、素材二…（不带真实标题/ID）。"""
    if 1 <= i <= len(_MAT_CN):
        return "素材" + _MAT_CN[i - 1]
    return "素材{}".format(i)


def _enrich_plan_into(
    b: _Builder,
    plan_raw: dict,
    adv: int,
    ad_id: Any,
    data: dict,
    window: dict,
    target: Any,
    target_short: str,
) -> None:
    """R12 计划 enrichment：出价（真实字段）+ 分时（board.plan_hourly）+ 素材（video.materials）。

    - 只在 diagnose_plan(enrich=True) 时调用（AI 解读入口）；默认不触网。
    - 任何异常/缺数据全部吞掉，只写 limitation，绝不让诊断失败。
    - 所有展示数字先写入 fact，再进入 finding 文本；满足数字白名单。
    """
    # ---- 出价/目标：只取 plan_raw 中真实存在的出价字段，不编造 ----
    bid = None
    for k in ("bid", "bid_amount", "pay_bid", "cpa_bid"):
        v = _num(plan_raw.get(k))
        if v is not None and v > 0:
            bid = v
            break
    if bid is not None:
        b.fact("bid", "计划出价", "出价 {:.2f} 元".format(bid), group="core", value=round(bid, 2), unit="CNY")
    else:
        b.limit("当前缓存未提供该计划的出价字段，未做出价层面判断。")

    # ---- 分时 ----
    day = data.get("day")
    if not day:
        rg = data.get("range") if isinstance(data.get("range"), dict) else {}
        day = rg.get("end") or rg.get("start") or ""
    day = _clean_text(day, 10) or _clean_text(window.get("end"), 10)
    board_mod = _get_board()
    hourly = None
    if board_mod is not None and day and callable(getattr(board_mod, "plan_hourly", None)):
        try:
            res = board_mod.plan_hourly(ad_id, day, adv_hint=str(adv))
            if isinstance(res, dict) and res.get("ok") and isinstance(res.get("hours"), list) and res.get("hours"):
                hourly = [r for r in res["hours"] if isinstance(r, dict)]
        except Exception:
            hourly = None
    rows = []
    if hourly:
        for r in hourly:
            try:
                h = int(r.get("h"))
            except Exception:
                continue
            c = _num(r.get("cost")) or 0.0
            ng = _num(r.get("net_gmv")) or 0.0
            if h < 0 or h > 23 or c <= 0:
                continue
            rows.append({"h": h, "cost": c, "net_gmv": ng, "roi": (ng / c if c > 0 else None)})
    if not rows:
        b.limit("分时数据暂不可用（未返回该日分时明细），未做分时层面的判断。")
    else:
        rows.sort(key=lambda x: x["h"])
        n = len(rows)
        peak = max(rows, key=lambda x: x["cost"])
        hc = b.fact("hourly_count", "分时有消耗小时数", "{} 个小时有消耗".format(n), group="enrich_hourly")
        hp = b.fact(
            "hourly_peak",
            "分时消耗峰值",
            "{:02d}:00 消耗 {}".format(peak["h"], _money(peak["cost"])),
            group="enrich_hourly",
        )
        low = []
        for r in rows:
            if r["cost"] < ANOMALY_MIN_COST:
                continue
            if r["net_gmv"] <= 0:
                low.append(r)
            elif target is not None and target > 0 and r["roi"] is not None and r["roi"] < target - ROI_EPS:
                low.append(r)
        if low:
            labels = "、".join("{:02d}:00".format(r["h"]) for r in low[:3])
            hl = b.fact(
                "hourly_low",
                "低效高价时段",
                "{}（共 {} 个）消耗不低于 {} 元，净成交或 ROI 偏低".format(labels, len(low), int(ANOMALY_MIN_COST)),
                group="enrich_hourly",
            )
            b.finding(
                "watch",
                "plan_hourly_low",
                "{} 等 {} 个时段消耗不低于 {} 元，但净成交或 ROI 偏低，建议回看这些时段的出价、素材与投放设置。".format(
                    labels, len(low), int(ANOMALY_MIN_COST)
                ),
                [hl, hp],
            )
        else:
            b.finding(
                "info",
                "plan_hourly_ok",
                "分时消耗高峰在 {:02d}:00（消耗 {}），未发现消耗不低于 {} 元且明显低效的高价时段。".format(
                    peak["h"], _money(peak["cost"]), int(ANOMALY_MIN_COST)
                ),
                [hp, hc],
            )

    # ---- 素材 ----
    video_mod = _get_video()
    mats = None
    if video_mod is not None and callable(getattr(video_mod, "materials", None)):
        try:
            plan_kind = None
            pfn = getattr(board_mod, "_plan_product_kind", None) if board_mod is not None else None
            if callable(pfn):
                try:
                    plan_kind = pfn(ad_id, adv_hint=str(adv))
                except Exception:
                    plan_kind = None
            kwargs = {"start_date": window.get("start") or None, "end_date": window.get("end") or None}
            if plan_kind is not None:
                kwargs["product_plan"] = plan_kind
            res = video_mod.materials(adv, ad_id, **kwargs)
            if isinstance(res, dict) and res.get("ok") and isinstance(res.get("materials"), list) and res.get("materials"):
                mats = [m for m in res["materials"] if isinstance(m, dict)]
        except Exception:
            mats = None
    if not mats:
        b.limit("素材数据暂不可用（未读取到在投素材明细），未做素材层面的判断。")
        return

    def _m_stats(m):
        st = m.get("stats") if isinstance(m.get("stats"), dict) else {}
        c = _num(st.get("cost")) or 0.0
        ng = _num(st.get("net_gmv")) or 0.0
        nr = _num(st.get("net_roi"))
        if nr is None and c > 0:
            nr = ng / c
        return c, ng, nr

    ranked = sorted(mats, key=lambda m: -_m_stats(m)[0])
    alias = {id(m): _mat_alias(i) for i, m in enumerate(ranked, 1)}
    total_cost = sum(_m_stats(m)[0] for m in mats)
    mc = b.fact("mat_count", "在投素材数", "{} 条".format(len(mats)), group="enrich_materials")

    top = ranked[0]
    tc, tng, tnr = _m_stats(top)
    top_roi = "{:.2f}".format(tnr) if tnr is not None else "暂无"
    if tc > 0:
        top_txt = "{}：消耗 {}，净成交 {}，净 ROI {}".format(alias[id(top)], _money(tc), _money(tng), top_roi)
    else:
        top_txt = "{}：暂无消耗数据".format(alias[id(top)])
    mt = b.fact("mat_top", "消耗最高素材", top_txt, group="enrich_materials")

    with_cost = [m for m in ranked if _m_stats(m)[0] > 0]
    low_eff = None
    if with_cost:
        low_eff = min(with_cost, key=lambda m: ((_m_stats(m)[2] if _m_stats(m)[2] is not None else 0.0), -_m_stats(m)[0]))
    ml = None
    lc, lng, lnr = (0.0, 0.0, None)
    if low_eff is not None:
        lc, lng, lnr = _m_stats(low_eff)
        low_txt = "{}：消耗 {}，净成交 {}，净 ROI {}".format(
            alias[id(low_eff)], _money(lc), _money(lng), "{:.2f}".format(lnr) if lnr is not None else "暂无"
        )
        ml = b.fact("mat_low", "ROI 最低素材", low_txt, group="enrich_materials")

    ms = None
    share = None
    if total_cost > 0 and tc > 0:
        share = tc / total_cost * 100.0
        ms = b.fact(
            "mat_share",
            "素材消耗集中度",
            "{}占素材总消耗的 {}，素材总数 {} 条".format(alias[id(top)], _pct(share), len(mats)),
            group="enrich_materials",
        )

    has_finding = False
    if len(mats) <= 2:
        b.finding(
            "watch",
            "plan_mat_thin",
            "在投资材仅 {} 条，测试素材偏少，建议在素材数量与上新节奏上留出测试空间。".format(len(mats)),
            [mc],
        )
        has_finding = True
    if low_eff is not None and low_eff is not top:
        name = alias[id(low_eff)]
        if lc >= DRY_MIN_COST and lng <= 0:
            b.finding(
                "risk",
                "plan_mat_dry",
                "{} 消耗 {} 但暂无净成交，建议复核该素材的定向、出价与落地承接。".format(name, _money(lc)),
                [ml, mt],
            )
            has_finding = True
        elif lc >= WEAK_MIN_COST and (lng <= 0 or (target is not None and target > 0 and lnr is not None and lnr < target - ROI_EPS)):
            if target is not None and target > 0 and lnr is not None and lnr < target - ROI_EPS:
                b.finding(
                    "watch",
                    "plan_mat_low_roi",
                    "{} 消耗 {}，净 ROI {}，低于{} {}，建议复核该素材的转化与出价设置。".format(
                        name, _money(lc), "{:.2f}".format(lnr), target_short, "{:.2f}".format(target)
                    ),
                    [ml, mt],
                )
            else:
                b.finding(
                    "watch",
                    "plan_mat_no_gmv",
                    "{} 消耗 {} 但暂无净成交，建议复核该素材的定向、出价与落地承接。".format(name, _money(lc)),
                    [ml, mt],
                )
            has_finding = True
    if not has_finding and share is not None and ms is not None:
        b.finding(
            "info",
            "plan_mat_dist",
            "素材消耗主要集中在{}（占素材总消耗的 {}），建议结合更长窗口持续观察各素材效率。".format(
                alias[id(top)], _pct(share)
            ),
            [ms, mt],
        )


def _live_plan_fallback(ad_id: Any, adv: int, data: dict):
    """R12：看板 plans 缓存里找不到时，回退用直播日报缓存（board._live_plan_info）。

    直播计划不进商品归档；日报缓存里有 ad_id/adv/scene/name/anchor/days。
    只取逐日 cost/gmv/net_gmv 汇总（优先落在当前窗口内的日期），不输出计划名/主播名。
    返回 None 表示缓存里也没有这条直播计划。
    """
    bm = _get_board()
    if bm is None or not callable(getattr(bm, "_live_plan_info", None)):
        return None
    try:
        info = bm._live_plan_info(str(ad_id).strip())
    except Exception:
        return None
    if not isinstance(info, dict) or not _same_id(info.get("adv"), adv):
        return None
    days = info.get("days") if isinstance(info.get("days"), dict) else {}
    rg = data.get("range") if isinstance(data.get("range"), dict) else {}
    start = _clean_text(rg.get("start"), 10)
    end = _clean_text(rg.get("end"), 10) or _clean_text(data.get("day"), 10) or start
    chosen = []
    for d, c in days.items():
        if not isinstance(c, dict) or not re.match(r"^\d{4}-\d{2}-\d{2}$", str(d)):
            continue
        if start and end and not (start <= str(d) <= end):
            continue
        chosen.append(c)
    if not chosen:
        chosen = [c for c in days.values() if isinstance(c, dict)]
    cost = sum((_num(c.get("cost")) or 0.0) for c in chosen)
    gmv = sum((_num(c.get("gmv")) or 0.0) for c in chosen)
    net_gmv = sum((_num(c.get("net_gmv")) or 0.0) for c in chosen)
    return {
        "id": str(ad_id).strip(),
        "adv": adv,
        "cost": round(cost, 2),
        "gmv": round(gmv, 2),
        "net_gmv": round(net_gmv, 2),
        "scene": "直播",
        "is_live": True,
        "from_live_cache": True,
        "_days": len(chosen),
    }


def diagnose_plan(me: Any, adv: Any, ad_id: Any, data: dict | None = None, enrich: bool = False) -> dict:
    """单计划规则诊断。只读缓存；越权/不存在 not_found；无缓存 data_unavailable。

    enrich=False（默认）保持老行为：纯缓存、零网络。
    enrich=True（仅 AI 解读入口）：追加分时/素材/出价事实，异常全部吞掉。
    """
    if me is None or adv is None or ad_id is None or str(ad_id).strip() == "":
        raise DiagnoseError("not_found", "未找到该计划，或无权查看。")
    # 先校验 scope（越权一律 not_found，不读缓存）
    me_n = _normalize_me(me)
    adv_n = _adv_int(adv)
    if adv_n is None:
        raise DiagnoseError("not_found", "未找到该计划，或无权查看。")
    if me_n["scope"] == "sub" and adv_n not in me_n.get("sub_uids", set()):
        raise DiagnoseError("not_found", "未找到该计划，或无权查看。")
    if data is None:
        data = _load_data()
    if not isinstance(data, dict):
        raise DiagnoseError("data_unavailable", "看板缓存数据不完整，请重新刷新后再试。")
    acct = _find_account(data, adv_n)

    plans = data.get("plans")
    plan_raw = None
    if isinstance(plans, list):
        for p in plans:
            if isinstance(p, dict) and _same_id(p.get("adv"), adv_n) and _same_id(p.get("id"), ad_id):
                plan_raw = p
                break
    live_fallback = False
    if plan_raw is None:
        # R12：商品归档/看板 plans 里没有 → 回退直播日报缓存（直播计划不进商品归档）
        plan_raw = _live_plan_fallback(ad_id, adv_n, data)
        if plan_raw is not None:
            live_fallback = True
        elif acct is None:
            raise DiagnoseError("data_unavailable", "缓存中暂无该账户数据，请先刷新看板后再试。")
        else:
            raise DiagnoseError("not_found", "未找到该计划，或无权查看。")
    elif acct is None:
        raise DiagnoseError("data_unavailable", "缓存中暂无该账户数据，请先刷新看板后再试。")
    if acct is None:
        acct = {"adv": adv_n}

    warn = _num(acct.get("acct_warn"))
    if warn is None:
        warn = _num(acct.get("warn"))
    if warn is None:
        warn = _num(plan_raw.get("acct_warn"))
    pc = _plan_calc(plan_raw, warn)
    window = _window_info(data)
    data_at = _src_at_string(data)
    stale = _stale_and_datarow(data, data_at)

    b = _Builder()
    wf, df = _context_facts(b, window, data_at, stale)
    if live_fallback:
        b.limit("该直播计划不在看板计划归档中，本次使用直播日报缓存生成诊断；预算、出价与投放开关等明细可能不完整。")

    # ---- 基础事实（数字全部在此生成） ----
    cost = pc["cost"]
    net_gmv = pc["net_gmv"]
    net_roi = pc["net_roi"]
    overall = pc["overall"]
    use_overall = pc["use_overall"]
    target = pc["target"]
    state = pc["state"]
    name = "当前计划"

    if target is not None and target > 0:
        target_is_goal = pc["goal"] is not None
        target_label = "计划净 ROI 目标" if target_is_goal else "净 ROI 目标（账户警戒线）"
        target_short = "计划目标" if target_is_goal else "账户警戒线"
    else:
        target_is_goal = False
        target_label = None
        target_short = "目标"
    tf = b.fact("target", target_label, "净 ROI ≥ {:.2f}".format(target), value=round(target, 4)) if target_label else None

    cf = b.fact("cost", "窗口消耗", _money(cost), value=round(cost, 2), unit="CNY")
    if pc["gmv"] is not None:
        gf = b.fact("gmv", "窗口成交金额", _money(pc["gmv"]), value=round(pc["gmv"], 2), unit="CNY")
    else:
        gf = None
    ngf = b.fact("net_gmv", "窗口净成交", _money(net_gmv), value=round(net_gmv, 2), unit="CNY")
    if net_roi is not None:
        nrf = b.fact("net_roi", "计划净 ROI", "{:.2f}".format(net_roi), value=round(net_roi, 4))
    else:
        nrf = None
    if overall is not None and overall > 0 and (net_roi is None or abs(overall - net_roi) > ROI_EPS):
        orf = b.fact("overall_roi", "计划综合 ROI（按综合成本）", "{:.2f}".format(overall), value=round(overall, 4))
    else:
        orf = None
    gap = pc["gap"]
    if gap > 0:
        gapf = b.fact("gap", "成交缺口（按{}估算）".format(target_short), _money(gap), value=round(gap, 2), unit="CNY")
    else:
        gapf = None
    if pc["goal"] is not None:
        b.fact("goal", "计划净 ROI 目标", "净 ROI ≥ {:.2f}".format(pc["goal"]), value=round(pc["goal"], 4))
    if target is not None and target > 0 and target_short == "账户警戒线":
        # 账户警戒线已经作为"目标"事实出现，避免重复。
        pass
    if warn is not None and warn > 0 and target_short != "账户警戒线":
        b.fact("acct_warn", "账户净 ROI 警戒线", "{:.2f}".format(warn), value=round(warn, 4))

    # 状态标签：本地派生只作兜底，也一并给出便于前端/AI 引用。
    b.fact("state", "看板状态", PLAN_STATE_LABELS.get(state, "暂不判断"))

    # 预算
    budget_value, budget_mode = _plan_budget(plan_raw)
    budget_fid = None
    pct = None
    pct_fid = None
    if budget_mode == "infinite":
        b.fact("budget", "日预算", "不限（未设置）", group="core")
    elif budget_value is not None:
        budget_fid = b.fact("budget", "日预算", _money(budget_value), value=round(budget_value, 2), unit="CNY")
        if window["single"]:
            pct = (cost / budget_value * 100.0) if budget_value > 0 else 0.0
            pct_fid = b.fact("budget_pct", "日预算消耗进度", _pct(pct), value=round(pct, 2), unit="%")
        elif window["known"]:
            b.limit("当前为多日窗口，日预算消耗进度无法按窗口直接计算，未判断预算余量。")
    else:
        b.limit("未提供有效日预算，未判断预算余量。")
    if budget_value is None and budget_mode != "infinite" and not window["known"]:
        b.limit("未提供时间窗口信息，未做趋势或预算进度判断。")

    # 投放开关 / 场景
    opt = plan_raw.get("opt")
    opt = opt.strip() if isinstance(opt, str) else opt
    if opt in ("已暂停", "暂停", "paused"):
        b.fact("opt", "投放开关", "已暂停")
    elif opt in ("投放中", "在投", "active"):
        b.fact("opt", "投放开关", "投放中")
    else:
        b.limit("投放开关状态未提供，未判断是否停投。")
    scene = _clean_text(plan_raw.get("scene"), 20)
    if scene:
        b.fact("scene", "计划场景", scene)

    # ---- 规则发现 ----
    before = len(b.findings)
    paused = pc["state"] == "paused" or opt in ("已暂停", "暂停", "paused")
    if paused:
        b.finding("info", "plan_paused", "该计划当前为已暂停状态，窗口内历史消耗与净成交仅作复盘参考。", [cf, ngf])

    if cost < IDLE_COST:
        b.finding(
            "info",
            "plan_idle",
            "窗口内消耗不足 1 元，样本很少，暂不判断计划净 ROI 是否达标。",
            [cf],
        )
        b.limit("消耗不足，暂不判断计划效率；可积累更长窗口后再复核。")
    elif net_gmv <= 0:
        if cost >= DRY_MIN_COST:
            text = "窗口内消耗 {}，净成交 {}，有消耗但无净成交。".format(_money(cost), _money(net_gmv))
            if target is not None and target > 0:
                text += "按{} {:.2f} 衡量，当前未达标。".format(target_short, target)
            ev = [cf, ngf] + ([tf] if tf else [])
            b.finding("risk", "plan_dry", text, ev)
        else:
            b.finding(
                "info",
                "plan_weak",
                "窗口内消耗 {}、净成交 {}，样本偏小，暂不判断计划净 ROI 是否达标。".format(_money(cost), _money(net_gmv)),
                [cf, ngf],
            )
            b.limit("消耗较小，暂不判断计划效率；可结合更长窗口或人工复核。")
    else:
        if target is not None and target > 0 and pc["eff_roi"] is not None:
            roi_label = "综合 ROI" if use_overall else "净 ROI"
            roi = pc["eff_roi"]
            if roi < target * RISK_RATIO - ROI_EPS:
                b.finding(
                    "risk",
                    "plan_bad",
                    "计划{} {:.2f}，明显低于{} {:.2f}，当前效率未达标。".format(roi_label, roi, target_short, target),
                    ([orf] if use_overall and orf else []) + ([nrf] if nrf and not use_overall else []) + ([tf] if tf else []),
                )
            elif roi < target - ROI_EPS:
                b.finding(
                    "risk",
                    "plan_risk",
                    "计划{} {:.2f}，低于{} {:.2f}，当前效率未达标。".format(roi_label, roi, target_short, target),
                    ([orf] if use_overall and orf else []) + ([nrf] if nrf and not use_overall else []) + ([tf] if tf else []),
                )

    # 成交缺口：即使综合 ROI 达标，只要净 ROI 低于目标口径也单独提示。
    gap_is_risk = (
        gap > 0
        and cost >= DRY_MIN_COST
        and target is not None
        and target > 0
        and (net_roi is None or net_roi < target - ROI_EPS)
        and gapf is not None
    )
    if gap_is_risk and net_gmv > 0:
        if (
            use_overall
            and overall is not None
            and overall >= target - ROI_EPS
            and net_roi is not None
            and net_roi < target - ROI_EPS
        ):
            b.finding(
                "risk",
                "plan_gap_mixed",
                "综合 ROI {:.2f} 达到{} {:.2f}，但净 ROI {:.2f} 低于该口径，按净成交估算成交缺口约 {}。".format(
                    overall, target_short, target, net_roi, _money(gap)
                ),
                ([orf, nrf, tf, gapf] if orf and nrf else [gapf, tf]),
            )
        else:
            b.finding(
                "risk",
                "plan_gap",
                "按{} {:.2f} 估算，当前成交缺口约 {}。".format(target_short, target, _money(gap)),
                ([gapf, tf, ngf] if tf else [gapf, ngf]),
            )

    # 预算提醒（只有单日窗口、有有效日预算时才计算）
    if pct is not None:
        if pct >= BUDGET_OVER_PCT - 1e-9:
            b.finding(
                "watch",
                "budget_over",
                "单日预算已消耗 {}，达到日预算的 {}，后续投放空间有限，请核对预算设置。".format(_pct(pct), _pct(pct)),
                [budget_fid, cf, pct_fid],
            )
        elif pct >= BUDGET_NEAR_PCT - 1e-9:
            b.finding(
                "watch",
                "budget_near",
                "单日预算已消耗 {}，达到日预算的 {}，接近预算上限，请关注余量。".format(_pct(pct), _pct(pct)),
                [budget_fid, cf, pct_fid],
            )

    # 风险优先；只有没有任何风险/提醒时才给"达标"正面结论（避免"整体达标"盖过结构性问题）。
    has_non_positive = any(f["level"] in ("risk", "watch", "info") for f in b.findings[before:])
    if (
        not has_non_positive
        and cost >= IDLE_COST
        and net_gmv > 0
        and target is not None
        and target > 0
        and pc["eff_roi"] is not None
        and pc["eff_roi"] >= target - ROI_EPS
    ):
        roi_label = "综合 ROI" if use_overall else "净 ROI"
        b.finding(
            "positive",
            "plan_ok",
            "计划{} {:.2f} 不低于{} {:.2f}，当前窗口表现达标。".format(roi_label, pc["eff_roi"], target_short, target),
            ([orf] if use_overall and orf else []) + ([nrf] if nrf and not use_overall else []) + ([tf] if tf else []),
        )
    elif (
        cost >= IDLE_COST
        and net_gmv > 0
        and target is not None
        and target > 0
        and pc["eff_roi"] is not None
        and pc["eff_roi"] >= target - ROI_EPS
        and gap_is_risk
    ):
        # 综合 ROI 达标但净 ROI 未达标的混合情形：已有 plan_gap_mixed，无需再加正面结论。
        pass

    if window["known"] and not window["single"]:
        if enrich:
            # 已开启快照补全时，分时与素材会由 _enrich_plan_into 单独补齐；
            # 这里只保留多日窗口无法直接算日预算进度的边界，避免前后矛盾。
            b.limit("当前为多日窗口，日预算消耗进度无法按窗口直接计算，未判断预算余量。")
        else:
            b.limit("当前为多日窗口，预算进度与分时数据未纳入判断。")

    vocab = {
        "metrics": [k for k in ["ROI", "消耗", "成交", "净成交", "日预算", "综合 ROI", "净 ROI"]],
        "literals": [],
    }
    if enrich:
        try:
            _enrich_plan_into(b, plan_raw, adv, ad_id, data, window, target, target_short)
        except Exception:
            # enrichment 任何异常都不能影响主诊断
            b.limit("分时或素材数据暂不可用，未做进一步判断。")
    return _finalize(
        kind="plan",
        subject_label=name,
        b=b,
        window_text=window["text"],
        data_at=data_at,
        limits_prefix=[],
        stale=stale,
        extra_limits=[],
        vocab=vocab,
    )


# ---------------------------------------------------------------------------
# 账户诊断
# ---------------------------------------------------------------------------
def _account_plan_briefs(plans: Any, adv: Any, warn) -> tuple:
    """返回 (排序后的计划 brief 列表, 有效计划总数)。"""
    out = []
    if not isinstance(plans, list):
        return out, 0
    for p in plans:
        if not isinstance(p, dict) or not _same_id(p.get("adv"), adv):
            continue
        if _num(p.get("cost")) is None or _num(p.get("net_gmv")) is None:
            continue
        brief = _plan_calc(p, warn)
        out.append(brief)
    out.sort(key=lambda x: (PLAN_STATE_RANK.get(x["state"], 6), -x["cost"], x["id"]))
    return out, len(out)


def _hourly_rows(acct: dict):
    """解析账户分时；返回 (rows, total_cost)。rows 为 [(hour, cost, net_gmv, net_roi)]。"""
    raw = acct.get("hourly")
    if not isinstance(raw, list) or len(raw) != 24:
        return None, 0.0
    rows = []
    total = 0.0
    for h, row in enumerate(raw):
        if not isinstance(row, dict):
            return None, 0.0
        c = _num(row.get("cost")) or 0.0
        if c < 0:
            c = 0.0
        ng = _num(row.get("net_gmv")) or 0.0
        nr = _num(row.get("net_roi"))
        total += c
        rows.append((h, c, ng, nr))
    return rows, total


def diagnose_account(me: Any, adv: Any, data: dict | None = None) -> dict:
    """单账户规则诊断：账户聚合 + 最多 5 个计划摘要 + 最多 3 个异常时段。"""
    if me is None or adv is None or str(adv).strip() == "":
        raise DiagnoseError("not_found", "未找到该账户，或无权查看。")
    if data is None:
        data = _load_data()
    if not isinstance(data, dict):
        raise DiagnoseError("data_unavailable", "看板缓存数据不完整，请重新刷新后再试。")
    ctx = _resolve_target(me, adv, data)
    me_n, acct = ctx["me"], ctx["adv"]
    hide_balance = bool(me_n.get("hide_balance"))

    ac = _account_calc(acct)
    window = _window_info(data)
    data_at = _src_at_string(data)
    stale = _stale_and_datarow(data, data_at)
    name = "当前账户"

    b = _Builder()
    wf, df = _context_facts(b, window, data_at, stale)

    cost = ac["cost"]
    net_gmv = ac["net_gmv"]
    net_roi = ac["net_roi"]
    warn = ac["warn"]
    gap = ac["gap"]
    state = ac["state"]

    # ---- 基础事实 ----
    # 目标：账户只有警戒线（board 的账户卡没有单独 goal 字段）。
    tf = None
    if warn > 0:
        tf = b.fact("acct_warn", "账户净 ROI 警戒线", "净 ROI ≥ {:.2f}".format(warn), value=round(warn, 4))
    cf = b.fact("cost", "窗口消耗", _money(cost), value=round(cost, 2), unit="CNY")
    gf = b.fact("gmv", "窗口成交金额", _money(ac["gmv"] or 0.0), value=round(ac["gmv"] or 0.0, 2), unit="CNY") if ac["gmv"] is not None else None
    ngf = b.fact("net_gmv", "窗口净成交", _money(net_gmv), value=round(net_gmv, 2), unit="CNY")
    if cost > 0:
        nrf = b.fact("net_roi", "账户净 ROI", "{:.2f}".format(net_roi), value=round(net_roi, 4))
    else:
        nrf = None
    if gap > 0:
        gapf = b.fact("gap", "成交缺口（按账户警戒线估算）", _money(gap), value=round(gap, 2), unit="CNY")
    else:
        gapf = None
    if ac["n_on"] is not None:
        b.fact("n_on", "在投计划数", "{} 个".format(int(round(ac["n_on"]))), value=ac["n_on"], unit="个")
    if ac["n_live"] is not None:
        b.fact("n_live", "直播计划数", "{} 个".format(int(round(ac["n_live"]))), value=ac["n_live"], unit="个")
    if ac["today_cost"] is not None:
        b.fact("today_cost", "今日消耗（当前）", _money(ac["today_cost"]), value=round(ac["today_cost"], 2), unit="CNY")

    state_labels = {
        "idle": "消耗不足，暂不判断",
        "ok": "达标",
        "bad": "低于警戒线",
        "unknown": "暂不判断",
    }
    b.fact("state", "账户净 ROI 状态", state_labels.get(state, "暂不判断"))

    # 账户预算
    budget = acct.get("budget")
    budget_value = None
    budget_mode = ""
    if isinstance(budget, dict):
        budget_mode = str(budget.get("mode") or "").strip().lower()
        budget_value = _num(budget.get("value"))
    else:
        budget_value = _num(budget)
    budget_fid = None
    pct = None
    pct_fid = None
    if budget_mode == "infinite":
        b.fact("budget", "账户日预算", "不限（未设置）", group="core")
    elif budget_value is not None and budget_value > 0:
        budget_fid = b.fact("budget", "账户日预算", _money(budget_value), value=round(budget_value, 2), unit="CNY")
        if window["single"]:
            pct = cost / budget_value * 100.0
            pct_fid = b.fact("budget_pct", "账户日预算消耗进度", _pct(pct), value=round(pct, 2), unit="%")
        elif window["known"]:
            b.limit("当前为多日窗口，日预算消耗进度无法按窗口直接计算，未判断预算余量。")
    else:
        b.limit("未提供有效账户日预算，未判断预算余量。")

    # 余额：hidden 时完全不读取、不输出（连"余额"二字都不出现）。
    if not hide_balance:
        bal = acct.get("bal")
        bal_value = None
        bal_inferred = False
        if isinstance(bal, dict):
            bal_value = _num(bal.get("value"))
            bal_inferred = bool(acct.get("bal_inferred"))
        if bal_value is not None:
            bal_label = "账户余额（推算）" if bal_inferred else "账户余额"
            b.fact("balance", bal_label, _money(bal_value), value=round(bal_value, 2), unit="CNY")
            if bal_inferred:
                b.limit("余额为系统推算值，非实时余额，仅供参考。")
        else:
            b.limit("未提供可用余额数据，未做余额判断。")

    # ---- 计划摘要（最多 5 个，风险优先、其次高消耗） ----
    briefs, n_valid = _account_plan_briefs(data.get("plans"), adv, warn)
    selected = briefs[:5]
    cn = ["一", "二", "三", "四", "五"]
    plan_facts = []  # (brief, fid, alias)
    for i, br in enumerate(selected):
        alias = "计划{}".format(cn[i])
        disp_parts = [PLAN_STATE_LABELS.get(br["state"], "暂不判断")]
        disp_parts.append("消耗 {}".format(_money(br["cost"])))
        disp_parts.append("净成交 {}".format(_money(br["net_gmv"])))
        if br["net_roi"] is not None:
            disp_parts.append("净 ROI {:.2f}".format(br["net_roi"]))
        if br["use_overall"] and br["overall"] is not None:
            disp_parts.append("综合 ROI {:.2f}".format(br["overall"]))
        text = "；".join(disp_parts)
        fid = b.fact("plan_summary", alias, text, group="plans")
        plan_facts.append((br, fid, alias))

    if n_valid == 0:
        b.limit("未找到该账户的计划明细，无法生成重点计划摘要。")
    elif not selected:
        b.limit("未找到该账户的有效计划摘要，请查看看板计划列表。")
    elif n_valid > 5:
        b.limit("重点计划仅展示优先关注的最多 5 个（风险优先、其次高消耗），其余请查看看板计划列表。")

    # ---- 分时异常（最多 3 个，按消耗降序） ----
    hours, hourly_total = _hourly_rows(acct)
    anomaly_fids = []
    if hours is None:
        b.limit("未提供完整的分时数据，未做异常时段判断。")
    elif hourly_total <= 0:
        if window["single"] and cost > 0:
            b.limit("分时数据消耗合计为 0，暂不可用，未做异常时段判断。")
        elif not window["single"]:
            b.limit("多日窗口不适用单日分时，未做异常时段判断。")
    elif window["single"]:
        # 只有单日窗口的分时行与"本窗口消耗"同口径，才做异常时段判断；
        # 多日窗口下 hourly 仍是当日分时，与多日累计值不可比，直接跳过（下方统一加限制说明）。
        if cost > 0 and abs(hourly_total - cost) > 1.0:
            b.limit("分时消耗合计与窗口消耗不一致，时段判断仅供参考。")
        candidates = []
        for h, c, ng, nr in hours:
            if c < ANOMALY_MIN_COST:
                continue
            if nr is None:
                nr = (ng / c) if c > 0 else None
            if ng <= 0:
                candidates.append((h, c, ng, nr, "no_deal"))
            elif warn > 0 and nr is not None and nr < warn - ROI_EPS:
                candidates.append((h, c, ng, nr, "below_warn"))
        candidates.sort(key=lambda x: (-x[1], x[0]))
        chosen = candidates[:3]
        for h, c, ng, nr, reason in chosen:
            label = "异常时段 {:02d}:00–{:02d}:59".format(h, h)
            disp = "消耗 {}；净成交 {}".format(_money(c), _money(ng))
            if nr is not None:
                disp += "；净 ROI {:.2f}".format(nr)
            fid = b.fact("hourly_anomaly", label, disp, group="hourly")
            anomaly_fids.append((h, c, ng, nr, reason, fid))
        if len(candidates) > 3:
            b.limit("异常时段仅列出消耗最高的最多 3 个，其余请查看看板分时。")

    # ---- 规则发现（先账户级，再计划/时段） ----
    if state == "idle":
        b.finding(
            "info",
            "account_idle",
            "窗口内消耗不足 1 元，样本很少，暂不判断账户净 ROI 是否达标。",
            [cf],
        )
        b.limit("消耗不足，暂不判断账户效率；可结合更长时间窗口复核。")
    elif net_gmv <= 0:
        if cost >= DRY_MIN_COST:
            text = "窗口内消耗 {}，净成交 {}，有消耗但无净成交。".format(_money(cost), _money(net_gmv))
            if warn > 0:
                text += "按账户警戒线 {:.2f} 衡量，当前未达标。".format(warn)
            b.finding("risk", "account_dry", text, [cf, ngf] + ([tf] if tf else []))
        else:
            b.finding(
                "info",
                "account_weak",
                "窗口内消耗 {}、净成交 {}，样本偏小，暂不判断账户净 ROI 是否达标。".format(_money(cost), _money(net_gmv)),
                [cf, ngf],
            )
            b.limit("消耗较小，暂不判断账户效率；可结合更长窗口或人工复核。")
    else:
        if warn > 0:
            if net_roi < warn * RISK_RATIO - ROI_EPS:
                b.finding(
                    "risk",
                    "account_bad",
                    "账户净 ROI {:.2f}，明显低于账户警戒线 {:.2f}，当前整体效率未达标。".format(net_roi, warn),
                    ([nrf] if nrf else []) + ([tf] if tf else []) + [ngf, cf][: 1 if nrf is None else 0],
                )
            elif net_roi < warn - ROI_EPS:
                b.finding(
                    "risk",
                    "account_risk",
                    "账户净 ROI {:.2f}，低于账户警戒线 {:.2f}，当前整体效率未达标。".format(net_roi, warn),
                    ([nrf] if nrf else []) + ([tf] if tf else []) + [ngf, cf][: 1 if nrf is None else 0],
                )

    # 账户缺口
    gap_is_risk = (
        gap > 0 and cost >= DRY_MIN_COST and warn > 0 and (net_roi < warn - ROI_EPS) and gapf is not None
    )
    if gap_is_risk and net_gmv > 0:
        b.finding(
            "risk",
            "account_gap",
            "按账户警戒线 {:.2f} 估算，当前成交缺口约 {}。".format(warn, _money(gap)),
            ([gapf, tf, ngf] if tf else [gapf, ngf]),
        )

    # 重点计划中的风险计划（账户样本足够时才出）
    risk_plans = [x for x in plan_facts if x[0]["state"] in ("bad", "risk", "dry")]
    account_risk_so_far = any(f["level"] in ("risk", "watch", "info") for f in b.findings)
    if risk_plans and cost >= IDLE_COST:
        names = "、".join(x[2] for x in risk_plans[:2])
        ev = [x[1] for x in risk_plans[:2]]
        if state == "ok" and nrf is not None and tf is not None:
            text = "账户整体净 ROI {:.2f} 不低于警戒线 {:.2f}，但重点计划中{}处于风险状态，整体数据可能掩盖单计划问题。".format(
                net_roi, warn, names
            )
            ev = [x[1] for x in risk_plans[:2]] + [nrf, tf]
        else:
            text = "重点计划中{}{}处于风险状态，需结合单计划数据复核。".format(names, "等" if len(risk_plans) > 2 else "")
        b.finding("risk", "account_plan_risk", text, ev[:4])

    # 异常时段发现（最多 3 个；按消耗降序）
    for h, c, ng, nr, reason, fid in anomaly_fids:
        if reason == "no_deal":
            text = "时段 {:02d}:00–{:02d}:59 消耗 {}、净成交 {}，属于高消耗无净成交时段。".format(h, h, _money(c), _money(ng))
            ev = [fid] + ([tf] if tf else [])
        else:
            text = "时段 {:02d}:00–{:02d}:59 净 ROI {:.2f}，低于账户警戒线 {:.2f}，时段效率偏低。".format(
                h, h, nr if nr is not None else 0.0, warn
            )
            ev = [fid, tf] if tf else [fid]
        b.finding("risk", "hourly_anomaly", text, ev)

    # 账户预算提醒
    if pct is not None and pct_fid is not None:
        if pct >= BUDGET_OVER_PCT - 1e-9:
            b.finding(
                "watch",
                "budget_over",
                "账户日预算已消耗 {}，达到日预算的 {}，后续投放空间有限，请核对预算设置。".format(_pct(pct), _pct(pct)),
                [budget_fid, cf, pct_fid],
            )
        elif pct >= BUDGET_NEAR_PCT - 1e-9:
            b.finding(
                "watch",
                "budget_near",
                "账户日预算已消耗 {}，达到日预算的 {}，接近预算上限，请关注余量。".format(_pct(pct), _pct(pct)),
                [budget_fid, cf, pct_fid],
            )

    # 正面结论：没有任何风险/提醒/提示时，且账户达标。
    has_non_positive = any(f["level"] in ("risk", "watch", "info") for f in b.findings)
    if (
        not has_non_positive
        and state == "ok"
        and warn > 0
        and nrf is not None
        and tf is not None
        and net_roi >= warn - ROI_EPS
    ):
        b.finding(
            "positive",
            "account_ok",
            "账户净 ROI {:.2f} 不低于账户警戒线 {:.2f}，当前窗口整体表现达标。".format(net_roi, warn),
            [nrf, tf],
        )

    if window["known"] and not window["single"]:
        b.limit("当前为多日窗口，分时异常与预算进度未纳入判断。")

    vocab = {
        "metrics": ["ROI", "净 ROI", "消耗", "净成交", "日预算", "成交缺口"],
        "literals": [],
    }
    return _finalize(
        kind="account",
        subject_label=name,
        b=b,
        window_text=window["text"],
        data_at=data_at,
        limits_prefix=[],
        stale=stale,
        extra_limits=[],
        restricted=hide_balance,
        vocab=vocab,
        extra_display={"balance_hidden": hide_balance},
    )


# ---------------------------------------------------------------------------
# 直播实时诊断（复用 account 模块；数据来自 live_room.screen 的当前快照）
# ---------------------------------------------------------------------------
_ROOM_ERR_LABELS = {
    "detail": "直播间详情",
    "scene": "场次类型",
    "cost": "消耗与成交",
    "cf": "乘方报表",
    "real": "进人与成交",
    "flow": "流量来源",
    "gmv_flow": "成交来源",
    "products": "商品明细",
    "hourly": "分时曲线",
    "comments": "评论数",
}


def _item_alias(prefix: str, i: int) -> str:
    """脱敏别名：商品一、商品二…（不带真实商品名/ID）。"""
    if 1 <= i <= len(_MAT_CN):
        return prefix + _MAT_CN[i - 1]
    return "{}{}".format(prefix, i)


def _room_has_data(sc: dict) -> bool:
    """判断直播大屏快照是否有可用数据：有场次时间、有非零消耗/观看、或分时/商品/来源行。"""
    if not isinstance(sc, dict):
        return False
    d = sc.get("detail") if isinstance(sc.get("detail"), dict) else {}
    if d.get("start_time") or d.get("end_time"):
        return True
    c = sc.get("cost") if isinstance(sc.get("cost"), dict) else {}
    for k in ("cost", "gmv", "orders", "net_gmv", "net_orders"):
        v = _num(c.get(k))
        if v is not None and v > 0:
            return True
    r = sc.get("real") if isinstance(sc.get("real"), dict) else {}
    for k in ("watch", "gmv"):
        v = _num(r.get(k))
        if v is not None and v > 0:
            return True
    for k in ("hourly", "products"):
        if isinstance(sc.get(k), list) and sc.get(k):
            return True
    for k in ("flow", "gmv_flow"):
        f = sc.get(k) if isinstance(sc.get(k), dict) else {}
        for row in f.get("rows") or []:
            if isinstance(row, dict) and (_num(row.get("value")) or 0) > 0:
                return True
    return False


def diagnose_room(
    me: Any,
    adv: Any,
    room_id: Any,
    day: str = "",
    show_id: str = "",
    data: dict | None = None,
    screen: dict | None = None,
) -> dict:
    """直播间实时诊断（复用 account 模块）。

    - 先做 scope/账户校验：越权一律 not_found；非法 room_id/day/show_id 同样按 not_found 处理。
    - screen 为 None 时懒加载 live_room 并调用 screen(adv, int(room_id), day=day, show_id=show_id)；
      实时读取，不读 board 缓存里的旧 room 列表。screen 抛错/数据为空 → data_unavailable。
    - 返回 artifact（kind="account"），display 带 kind_label="直播诊断"、scene="room"。
    - 不把直播间标题/主播名、评论正文放进 prompt/artifact；商品只用脱敏别名。
    """
    me_n = _normalize_me(me)
    adv_n = _adv_int(adv)
    rid = _adv_int(room_id)
    if adv_n is None or rid is None or rid <= 0:
        raise DiagnoseError("not_found", "未找到该直播间，或无权查看。")
    if me_n["scope"] == "sub" and adv_n not in me_n.get("sub_uids", set()):
        raise DiagnoseError("not_found", "未找到该直播间，或无权查看。")
    if data is not None:
        # 显式传入 data 时沿用账户解析（可见但缓存缺账户 → data_unavailable）
        _resolve_target(me, adv, data)

    day_s = _clean_text(day, 32) if day else ""
    if day_s:
        try:
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day_s):
                raise ValueError("bad day")
            datetime.strptime(day_s, "%Y-%m-%d")
        except Exception:
            raise DiagnoseError("not_found", "未找到该直播间，或无权查看。")
    show_s = _clean_text(show_id, 40) if show_id else ""
    if show_s and not show_s.isdigit():
        raise DiagnoseError("not_found", "未找到该直播间，或无权查看。")
    rid = int(rid)
    if show_s:
        try:
            if int(show_s) <= 0:
                raise ValueError("bad show")
        except Exception:
            raise DiagnoseError("not_found", "未找到该直播间，或无权查看。")

    if screen is None:
        lr = _get_live_room()
        if lr is None or not callable(getattr(lr, "screen", None)):
            raise DiagnoseError("data_unavailable", "直播数据暂时读取失败，请稍后再试")
        try:
            screen = lr.screen(adv_n, rid, day=day_s, show_id=show_s)
        except Exception:
            raise DiagnoseError("data_unavailable", "直播数据暂时读取失败，请稍后再试")
    if not isinstance(screen, dict) or not _room_has_data(screen):
        raise DiagnoseError("data_unavailable", "直播数据暂时读取失败，请稍后再试")

    detail = screen.get("detail") if isinstance(screen.get("detail"), dict) else {}
    start = _clean_text(detail.get("start_time"), 24)
    end = _clean_text(detail.get("end_time"), 24)
    day_final = day_s or _clean_text(start, 10) or _now_iso()[:10]
    if start and end:
        window_text = "本场直播（{} 至 {}）".format(start, end)
    elif start:
        window_text = "本场直播（{} 起）".format(start)
    else:
        window_text = "直播日 {}".format(day_final)
    at = _clean_text(screen.get("at"), 12)
    data_at = "{} {}".format(day_final, at) if at else _now_iso()
    window = {
        "label": "本场直播",
        "text": window_text,
        "single": True,
        "known": True,
        "start": start,
        "end": end,
    }

    b = _Builder()
    _context_facts(b, window, data_at, False)
    b.limit("本诊断仅基于本次读取的直播实时快照，未与历史场次或历史时段对比。")
    b.limit("直播诊断仅辅助复盘参考，不构成投放承诺；助手不会自动执行任何投放操作。")

    is_cf = bool(screen.get("is_cf")) or (
        isinstance(screen.get("cost"), dict) and screen["cost"].get("basis") == "cf"
    )

    # ---- 消耗 / 成交 / ROI / 订单 ----
    cost_d = screen.get("cost") if isinstance(screen.get("cost"), dict) else {}
    cost_val = _num(cost_d.get("cost"))
    gmv_val = _num(cost_d.get("gmv"))
    orders_val = _num(cost_d.get("orders"))
    net_roi = _num(cost_d.get("net_roi"))
    has_cost = bool(cost_d) and cost_val is not None
    cost_fid = gmv_fid = orders_fid = roi_fid = None
    roi_val = None
    if has_cost:
        cost_fid = b.fact(
            "room_cost", "本场消耗", _money(cost_val), group="core", value=round(cost_val, 2), unit="CNY"
        )
    else:
        b.limit("本场消耗与成交数据暂未返回，未做消耗与成交层面的判断。")
    if has_cost and gmv_val is not None:
        gmv_fid = b.fact(
            "room_gmv", "本场成交金额", _money(gmv_val), group="core", value=round(gmv_val, 2), unit="CNY"
        )
    if has_cost and orders_val is not None:
        orders_fid = b.fact(
            "room_orders", "本场成交订单数", "{} 单".format(int(orders_val)), group="core", value=int(orders_val)
        )
    if has_cost and gmv_val is not None:
        if cost_val > 0:
            if is_cf and net_roi is not None:
                roi_val = net_roi
            else:
                roi_val = gmv_val / cost_val
            roi_fid = b.fact(
                "room_roi", "本场 ROI", "{:.2f}".format(roi_val), group="core", value=round(roi_val, 2)
            )
        else:
            b.limit("本场暂无消耗，暂不计算 ROI，也不做消耗效率判断。")
        if is_cf:
            b.limit("乘方场次成交与 ROI 采用乘方直播报表的净成交/净 ROI 口径。")

    if has_cost and cost_val > 0 and gmv_val is not None:
        if gmv_val <= 0 and cost_val >= DRY_MIN_COST:
            b.finding(
                "risk",
                "room_dry",
                "本场已消耗 {}，暂未记录到成交，建议先核对货盘、讲解承接与投放设置，再决定是否继续放量。".format(
                    _money(cost_val)
                ),
                [cost_fid, gmv_fid],
            )
        elif gmv_val <= 0 and cost_val >= WEAK_MIN_COST:
            b.finding(
                "watch",
                "room_no_gmv",
                "本场消耗 {} 但暂未记录到成交，样本还小，建议先核对货盘与承接并继续观察。".format(
                    _money(cost_val)
                ),
                [cost_fid, gmv_fid],
            )
        elif gmv_val > 0 and roi_val is not None and roi_val >= 1.0:
            b.finding(
                "positive",
                "room_roi_ok",
                "本场消耗 {}、成交 {}，ROI 约 {}，投放已有产出；建议继续观察分时与商品表现，优先复盘产出较好的时段和商品。".format(
                    _money(cost_val), _money(gmv_val), "{:.2f}".format(roi_val)
                ),
                [cost_fid, gmv_fid, roi_fid],
            )
        elif gmv_val > 0 and roi_val is not None:
            b.finding(
                "watch",
                "room_roi_low",
                "本场消耗 {}、成交 {}，ROI 约 {}，产出偏弱，建议复核货盘承接、讲解节奏与投放设置。".format(
                    _money(cost_val), _money(gmv_val), "{:.2f}".format(roi_val)
                ),
                [cost_fid, gmv_fid, roi_fid],
            )

    # ---- 观看人次 ----
    real = screen.get("real") if isinstance(screen.get("real"), dict) else {}
    watch_v = _num(real.get("watch"))
    if watch_v is not None and watch_v > 0:
        b.fact(
            "room_watch", "本场观看人次", "{} 人次".format(int(watch_v)), group="core", value=int(watch_v)
        )

    # ---- 流量来源（付费/自然） ----
    flow = screen.get("flow") if isinstance(screen.get("flow"), dict) else {}
    paid = 0.0
    free = 0.0
    for row in flow.get("rows") or []:
        if not isinstance(row, dict):
            continue
        v = _num(row.get("value")) or 0.0
        if v <= 0:
            continue
        if str(row.get("kind") or "") == "pay":
            paid += v
        else:
            free += v
    total_flow = paid + free
    if total_flow > 0:
        paid_i = int(round(paid))
        free_i = int(round(free))
        total_i = paid_i + free_i
        paid_pct = paid / total_flow * 100.0
        free_pct = free / total_flow * 100.0
        flow_fid = b.fact(
            "flow_total",
            "本场流量来源合计",
            "{} 人次（付费 {} 人次，自然 {} 人次）".format(total_i, paid_i, free_i),
            group="flow",
            value=total_i,
        )
        flow_paid_fid = b.fact(
            "flow_paid",
            "付费流量占比",
            "付费 {}，自然 {}".format(_pct(paid_pct), _pct(free_pct)),
            group="flow",
            value=round(paid_pct, 1),
            unit="%",
        )
        if total_flow >= 50 and paid_pct >= 70.0:
            b.finding(
                "watch",
                "room_flow_paid",
                "本场流量以付费为主：付费 {} 人次（占 {}），自然 {} 人次（占 {}）；建议关注自然流量的承接与付费投放的边际效率。".format(
                    paid_i, _pct(paid_pct), free_i, _pct(free_pct)
                ),
                [flow_fid, flow_paid_fid],
            )
        elif total_flow >= 50 and paid_pct <= 30.0:
            b.finding(
                "info",
                "room_flow_free",
                "本场流量以自然为主：自然 {} 人次（占 {}），付费 {} 人次（占 {}）；可结合商品讲解与承接情况，判断是否需要补充付费投放。".format(
                    free_i, _pct(free_pct), paid_i, _pct(paid_pct)
                ),
                [flow_fid, flow_paid_fid],
            )
        elif total_flow >= 50:
            b.finding(
                "info",
                "room_flow_mix",
                "本场流量结构较为均衡：付费 {} 人次（占 {}），自然 {} 人次（占 {}）；建议结合分时数据继续观察两种流量的承接表现。".format(
                    paid_i, _pct(paid_pct), free_i, _pct(free_pct)
                ),
                [flow_fid, flow_paid_fid],
            )
        else:
            b.finding(
                "info",
                "room_flow_small",
                "本场流量来源合计 {} 人次（付费 {}，自然 {}），样本较小，暂不做流量结构判断。".format(
                    total_i, paid_i, free_i
                ),
                [flow_fid],
            )
    else:
        b.limit("本场流量来源拆分暂未返回或无有效数据，未做流量结构判断。")

    # ---- 分时高峰 / 低效时段 ----
    hourly = screen.get("hourly") if isinstance(screen.get("hourly"), list) else []
    hrows = []
    for row in hourly:
        if not isinstance(row, dict):
            continue
        c = _num(row.get("stat_cost"))
        if c is None or c <= 0:
            continue
        m = re.search(r"(\d{1,2}):\d{2}", str(row.get("stat_datetime") or ""))
        if not m:
            continue
        hh = int(m.group(1))
        if hh < 0 or hh > 23:
            continue
        g = _num(row.get("total_pay_order_gmv_for_roi2"))
        g = g if g is not None else 0.0
        hr = _num(row.get("total_prepay_and_pay_order_roi2"))
        if hr is None:
            hr = g / c
        hrows.append({"h": hh, "cost": c, "gmv": g, "roi": hr})
    if not hrows:
        b.limit("本场分时曲线暂无有效消耗记录（接口未返回或均为 0），未做时段层面的判断。")
    else:
        hrows.sort(key=lambda x: x["h"])
        n_h = len(hrows)
        peak = max(hrows, key=lambda x: x["cost"])
        hc_fid = b.fact(
            "hourly_count", "分时有消耗小时数", "{} 个小时有消耗".format(n_h), group="hourly"
        )
        hp_fid = b.fact(
            "hourly_peak",
            "分时消耗峰值",
            "{:02d}:00 消耗 {}".format(peak["h"], _money(peak["cost"])),
            group="hourly",
        )
        low = [
            r
            for r in hrows
            if r["cost"] >= ANOMALY_MIN_COST
            and (r["gmv"] <= 0 or (r["roi"] is not None and r["roi"] < 1.0))
        ]
        if low:
            labels = "、".join("{:02d}:00".format(r["h"]) for r in low[:3])
            hl_fid = b.fact(
                "hourly_low",
                "低效时段",
                "{}（共 {} 个）消耗不低于 {} 元，且 ROI 低于 1.00 或无成交".format(
                    labels, len(low), int(ANOMALY_MIN_COST)
                ),
                group="hourly",
            )
            b.finding(
                "watch",
                "room_hourly_low",
                "{} 等 {} 个时段消耗不低于 {} 元但 ROI 低于 1.00 或无成交，建议回看这些时段的素材、货盘与投放设置。".format(
                    labels, len(low), int(ANOMALY_MIN_COST)
                ),
                [hl_fid, hp_fid],
            )
        else:
            b.finding(
                "info",
                "room_hourly_ok",
                "分时消耗高峰在 {:02d}:00（消耗 {}），未发现消耗不低于 {} 元且 ROI 低于 1.00 的明显低效时段。".format(
                    peak["h"], _money(peak["cost"]), int(ANOMALY_MIN_COST)
                ),
                [hp_fid, hc_fid],
            )

    # ---- 商品 Top / 集中度（只用脱敏别名，不带真实商品名/ID） ----
    prods = screen.get("products") if isinstance(screen.get("products"), list) else []
    prows = []
    for p in prods:
        if not isinstance(p, dict):
            continue
        c = _num(p.get("live_cost_per_product"))
        if c is None or c <= 0:
            continue
        g = _num(p.get("luban_live_pay_order_gmv")) or 0.0
        o = _num(p.get("luban_live_pay_order_count")) or 0.0
        prows.append({"cost": c, "gmv": g, "orders": int(o)})
    if not prows:
        b.limit("本场商品明细暂无有效消耗记录，未做商品层面的判断。")
    else:
        prows.sort(key=lambda x: -x["cost"])
        total_pc = sum(x["cost"] for x in prows)
        top = prows[0]
        share = (top["cost"] / total_pc * 100.0) if total_pc > 0 else 0.0
        ptop_fid = b.fact(
            "product_top",
            "消耗最高商品",
            "商品一：消耗 {}，成交 {}，订单 {} 单".format(
                _money(top["cost"]), _money(top["gmv"]), top["orders"]
            ),
            group="products",
        )
        pshare_fid = b.fact(
            "product_share",
            "商品消耗集中度",
            "有消耗商品 {} 个，商品一占总消耗的 {}".format(len(prows), _pct(share)),
            group="products",
            value=round(share, 1),
            unit="%",
        )
        if top["cost"] >= DRY_MIN_COST and top["gmv"] <= 0:
            b.finding(
                "risk",
                "room_product_dry",
                "商品一消耗 {} 但暂未记录到成交，建议核对商品讲解、价格呈现与承接链路。".format(
                    _money(top["cost"])
                ),
                [ptop_fid, pshare_fid],
            )
        elif len(prows) == 1:
            b.finding(
                "watch",
                "room_product_single",
                "本场有消耗商品仅 1 个（商品一），消耗 {}，成交 {}；建议关注货盘丰富度与单品依赖。".format(
                    _money(top["cost"]), _money(top["gmv"])
                ),
                [ptop_fid, pshare_fid],
            )
        elif share >= 70.0:
            b.finding(
                "watch",
                "room_product_concentrated",
                "商品一占商品总消耗的 {}，消耗集中在单一商品，建议关注其他商品的讲解与承接。".format(
                    _pct(share)
                ),
                [pshare_fid, ptop_fid],
            )
        else:
            b.finding(
                "info",
                "room_product_ok",
                "本场有消耗商品 {} 个，商品一占总消耗的 {}，商品一消耗 {}、成交 {}；建议结合讲解频次继续观察各商品表现。".format(
                    len(prows), _pct(share), _money(top["cost"]), _money(top["gmv"])
                ),
                [pshare_fid, ptop_fid],
            )

    # ---- 评论数（只给数量/是否取到，不读取评论正文） ----
    cmt = screen.get("comments") if isinstance(screen.get("comments"), dict) else {}
    c_ok = bool(cmt.get("ok"))
    c_cnt = _num(cmt.get("count"))
    if c_ok and c_cnt is not None:
        b.fact(
            "comments_count",
            "评论数",
            "{} 条（账户评论接口口径，非实时直播弹幕）".format(int(c_cnt)),
            group="core",
            value=int(c_cnt),
        )
    else:
        b.fact("comments_count", "评论数", "暂未取到", group="core")
        b.limit("评论数本次暂未取到，未做评论活跃度判断。")
    b.limit("评论数来自账户评论接口（非实时直播弹幕），只统计数量，不读取评论正文。")

    # ---- 接口单项 errors → 只列失败模块，不暴露异常明文 ----
    bad_items = []
    for e in screen.get("errors") if isinstance(screen.get("errors"), list) else []:
        key = _clean_text(e, 120).split("：")[0].split(":")[0].strip()
        label = _ROOM_ERR_LABELS.get(key)
        if label and label not in bad_items:
            bad_items.append(label)
    if bad_items:
        b.limit("直播大屏部分数据本次读取失败（{}），相关判断暂缺，请刷新直播大屏后再试。".format("、".join(bad_items)))

    vocab = {
        "metrics": ["ROI", "消耗", "成交", "订单", "观看人次"],
        "literals": [],
    }
    art = _finalize(
        kind="account",
        subject_label="当前直播间",
        b=b,
        window_text=window_text,
        data_at=data_at,
        limits_prefix=[],
        stale=False,
        extra_limits=[],
        restricted=False,
        vocab=vocab,
        extra_display={
            "kind_label": "直播诊断",
            "scene": "room",
            "title": "当前直播间诊断 · {}".format(TONE_LABELS.get("neutral", "中性")),
            "subtitle": "{}｜实时快照 {}｜本地规则".format(window_text, data_at or "未提供"),
            "disclaimer": "本卡基于直播实时快照与本地规则模板生成，仅辅助复盘参考，不构成投放承诺；数据以千川后台为准。",
        },
    )
    # 标题里的 tone 跟随最终 tone（_finalize 可能因 finding 调整）
    art["display"]["title"] = "当前直播间诊断 · {}".format(art["display"].get("tone_label") or "中性")
    room_ref = {"adv": adv_n, "room_id": rid, "day": day_final, "show_id": show_s}
    art["subject"].update(room_ref)
    art["canonical"]["subject"].update(room_ref)
    return art


# ---------------------------------------------------------------------------
# 数术 artifact（六爻 / 奇门）辅助
# ---------------------------------------------------------------------------
_TONE_WORDS = {
    "favorable": ["偏有利", "有利", "吉", "顺遂", "向好"],
    "neutral": ["中性", "平稳", "中性偏稳"],
    "caution": ["需重点准备", "需谨慎", "谨慎", "不利", "承压", "风险偏高"],
}
# 规则底稿的 64 卦全名（只用于数据模块的"数据含数术词"判断，以及防虚构卦名）。
_HEX_NAMES = [
    "乾为天", "天风姤", "天山遁", "天地否", "风地观", "山地剥", "火地晋", "火天大有",
    "坎为水", "水泽节", "水雷屯", "水火既济", "泽火革", "雷火丰", "地火明夷", "地水师",
    "艮为山", "山火贲", "山天大畜", "山泽损", "火泽睽", "天泽履", "风泽中孚", "风山渐",
    "震为雷", "雷地豫", "雷水解", "雷风恒", "地风升", "水风井", "泽风大过", "泽雷随",
    "巽为风", "风天小畜", "风火家人", "风雷益", "天雷无妄", "火雷噬嗑", "山雷颐", "山风蛊",
    "离为火", "火山旅", "火风鼎", "火水未济", "山水蒙", "风水涣", "天水讼", "天火同人",
    "坤为地", "地雷复", "地泽临", "地天泰", "雷天大壮", "泽天夬", "水天需", "水地比",
    "兑为泽", "泽水困", "泽地萃", "泽山咸", "水山蹇", "地山谦", "雷山小过", "雷泽归妹",
]
_HEX_BASES = {
    "乾为天": "乾", "天风姤": "姤", "天山遁": "遁", "天地否": "否", "风地观": "观", "山地剥": "剥",
    "火地晋": "晋", "火天大有": "大有", "坎为水": "坎", "水泽节": "节", "水雷屯": "屯",
    "水火既济": "既济", "泽火革": "革", "雷火丰": "丰", "地火明夷": "明夷", "地水师": "师",
    "艮为山": "艮", "山火贲": "贲", "山天大畜": "大畜", "山泽损": "损", "火泽睽": "睽",
    "天泽履": "履", "风泽中孚": "中孚", "风山渐": "渐", "震为雷": "震", "雷地豫": "豫",
    "雷水解": "解", "雷风恒": "恒", "地风升": "升", "水风井": "井", "泽风大过": "大过",
    "泽雷随": "随", "巽为风": "巽", "风天小畜": "小畜", "风火家人": "家人", "风雷益": "益",
    "天雷无妄": "无妄", "火雷噬嗑": "噬嗑", "山雷颐": "颐", "山风蛊": "蛊", "离为火": "离",
    "火山旅": "旅", "火风鼎": "鼎", "火水未济": "未济", "山水蒙": "蒙", "风水涣": "涣",
    "天水讼": "讼", "天火同人": "同人", "坤为地": "坤", "地雷复": "复", "地泽临": "临",
    "地天泰": "泰", "雷天大壮": "大壮", "泽天夬": "夬", "水天需": "需", "水地比": "比",
    "兑为泽": "兑", "泽水困": "困", "泽地萃": "萃", "泽山咸": "咸", "水山蹇": "蹇",
    "地山谦": "谦", "雷山小过": "小过", "雷泽归妹": "归妹",
}
_PALACES = ["坎一宫", "坤二宫", "震三宫", "巽四宫", "中五宫", "乾六宫", "兑七宫", "艮八宫", "离九宫"]

# 数据模块中视为"数术/迷信"的词（命中即拒）；"卦" 一并覆盖卦名/卦象/本卦等。
_DIVINATION_WORDS = re.compile(
    r"六爻|奇门|卦象|起卦|占卜|吉凶|运势|财运|财神|风水|八字|紫微|塔罗|算命|解卦|本卦|变卦|爻辞|动爻|卦"
)


def _parts(record: Any):
    if not isinstance(record, dict):
        return None, None
    art = record.get("artifact") if isinstance(record.get("artifact"), dict) else record
    if not isinstance(art, dict):
        return None, None
    kind = art.get("kind") or record.get("kind")
    return art, kind


def _canonical(art: dict) -> dict:
    c = art.get("canonical")
    return c if isinstance(c, dict) else {}


def _display(art: dict) -> dict:
    d = art.get("display")
    return d if isinstance(d, dict) else {}


def _divination_evidence(art: dict) -> list:
    """把六爻/奇门的 display.evidence 统一成 [{id,text}]（保持原 id）。"""
    canon = _canonical(art)
    disp = _display(art)
    raw = canon.get("evidence")
    if raw is None:
        raw = disp.get("evidence")
    out = []
    seen = set()
    if isinstance(raw, dict):
        raw = [dict(v, id=k) if isinstance(v, dict) else {"id": k, "text": str(v)} for k, v in raw.items()]
    if isinstance(raw, list):
        for i, it in enumerate(raw):
            eid = None
            text = ""
            if isinstance(it, str):
                text = _clean_text(it, 500)
            elif isinstance(it, dict):
                eid = it.get("id") or it.get("evidence_id") or it.get("eid") or it.get("key")
                parts = []
                for key in ("label", "title"):
                    if isinstance(it.get(key), str) and it[key].strip():
                        parts.append(_clean_text(it[key], 120))
                dispv = it.get("display") or it.get("text") or it.get("summary") or it.get("description")
                if isinstance(dispv, str) and dispv.strip():
                    parts.append(_clean_text(dispv, 400))
                if parts:
                    text = "：".join(parts)
                else:
                    for k, v in it.items():
                        if isinstance(v, str) and k not in ("id", "evidence_id", "eid", "key") and v.strip():
                            text = _clean_text(v, 400)
                            break
            if eid is None:
                eid = "E{}".format(i + 1)
            eid = _clean_text(eid, 32) or "E{}".format(i + 1)
            if eid in seen:
                continue
            seen.add(eid)
            out.append({"id": eid, "text": text or "盘面证据"})
    if not out:
        title = _clean_text(disp.get("title") or canon.get("title") or "盘面已生成", 120)
        out = [{"id": "E1", "text": title or "盘面已生成"}]
    return out


def _divination_tone(art: dict):
    """返回 (tone, label)；奇门首版无倾向时返回 (None, None)。"""
    canon = _canonical(art)
    disp = _display(art)
    kind = art.get("kind") or canon.get("module")
    tone = None
    label = None
    ct = canon.get("tone")
    if isinstance(ct, str):
        tone = ct.strip()
    elif isinstance(ct, dict):
        tone = ct.get("tone") or ct.get("code") or ct.get("key") or ct.get("level")
        label = ct.get("label") or ct.get("tone_label")
    # 真实 artifact（divination.py）把倾向放在 canonical.tendency，display 只带展示用的
    # tone/tone_label。奇门 v1 的 tendency 恒为 None，但 display 为了兼容旧卡片会填
    # "neutral / 仅供参看" 的占位。这里必须按 canonical 的语义取，不能把占位当倾向：
    #   - 奇门没有显式 canonical.tone/tendency 倾向 → 无倾向（忽略 display 占位）；
    #   - 六爻/奇门 canonical.tendency 显式为 None（问题未归类）→ 无倾向；
    #   - canonical.tendency 是 {tier,...} 时映射为 tone（display 缺 tone 也能工作）。
    if kind == "qimen" and not tone and not isinstance(canon.get("tendency"), dict):
        return None, None
    if not tone:
        tend = canon.get("tendency")
        if isinstance(tend, dict):
            tier = _clean_text(tend.get("tier"), 20)
            mapped = {"偏有利": "favorable", "中性": "neutral", "需重点准备": "caution"}.get(tier)
            if mapped:
                tone = mapped
                label = label or tier
        elif "tendency" in canon and tend is None:
            return None, None
    if not tone:
        tone = disp.get("tone")
    if not label:
        label = disp.get("tone_label") or canon.get("tone_label")
    if tone not in TONE_LABELS:
        tone = None
    if tone is None:
        return None, None
    label = _clean_text(label, 20) or TONE_LABELS[tone]
    return tone, label


def _divination_required(art: dict, evmap: dict) -> list:
    canon = _canonical(art)
    disp = _display(art)
    raw = canon.get("required_evidence_ids")
    if raw is None and isinstance(canon.get("tone"), dict):
        raw = canon["tone"].get("evidence_ids")
    if raw is None:
        raw = disp.get("required_evidence_ids")
    out = []
    if isinstance(raw, list):
        for x in raw:
            if isinstance(x, dict):
                x = x.get("id")
            if isinstance(x, str) and x in evmap and x not in out:
                out.append(x)
    # 真实数术 artifact（divination.py）没有 required_evidence_ids；若照旧返回空，
    # 模型只引用一条证据也能通过，等于没有覆盖约束。此时把全部 evidence 视为必需：
    # 奇门固定 E1–E4；六爻是本次计分命中的证据（通常个位数）。上限取 local 模板的
    # 最大组合容量 MAX_OBSERVATIONS*MAX_OBS_EVIDENCE，超出部分不强制（避免本地模板
    # 自身无法覆盖）。
    if not out:
        out = [eid for eid in evmap if isinstance(eid, str)][: MAX_OBSERVATIONS * MAX_OBS_EVIDENCE]
    return out


def _question(art: dict) -> str:
    canon = _canonical(art)
    disp = _display(art)
    q = art.get("question") or canon.get("question") or disp.get("question") or ""
    return _clean_text(q, MAX_QUESTION)


def _data_allowed(canon: dict) -> set:
    out = set()
    for x in canon.get("allowed_numbers") or []:
        n = _num(x)
        if n is not None:
            out.add(round(n, 6))
    texts = [canon.get("window") or "", canon.get("data_at") or ""]
    subj = canon.get("subject")
    if isinstance(subj, dict):
        texts.append(str(subj.get("label") or ""))
    for f in canon.get("facts") or []:
        if isinstance(f, dict):
            texts.extend([str(f.get("label") or ""), str(f.get("display") or "")])
    for f in canon.get("findings") or []:
        if isinstance(f, dict):
            texts.append(str(f.get("text") or ""))
    for x in canon.get("limitations") or []:
        texts.append(str(x))
    for t in texts:
        out |= _extract_numbers(t)
    return out


def _data_haystack(canon: dict) -> str:
    parts = [str(canon.get("window") or ""), str(canon.get("data_at") or "")]
    for f in canon.get("facts") or []:
        if isinstance(f, dict):
            parts.extend([str(f.get("label") or ""), str(f.get("display") or "")])
    for f in canon.get("findings") or []:
        if isinstance(f, dict):
            parts.append(str(f.get("text") or ""))
    for x in canon.get("limitations") or []:
        parts.append(str(x))
    vocab = canon.get("vocab")
    if isinstance(vocab, dict):
        for k in ("metrics", "literals", "terms"):
            v = vocab.get(k)
            if isinstance(v, list):
                parts.extend(str(x) for x in v)
    return "\n".join(parts).lower()


# 指标词 → (正则, 是否必须在 canonical 中出现才允许模型提及)。
_METRIC_PATTERNS = [
    ("eCPM", re.compile(r"(?<![A-Za-z])eCPM(?![A-Za-z])", re.I)),
    ("千次曝光成本", re.compile(r"千次曝光成本|千次展现成本")),
    ("点击率", re.compile(r"点击率")),
    ("CTR", re.compile(r"(?<![A-Za-z])CTR(?![A-Za-z])", re.I)),
    ("转化率", re.compile(r"转化率")),
    ("CVR", re.compile(r"(?<![A-Za-z])CVR(?![A-Za-z])", re.I)),
    ("点击量", re.compile(r"点击量")),
    ("曝光量", re.compile(r"曝光量|展现量")),
    ("观看量", re.compile(r"观看量")),
    ("在线人数", re.compile(r"在线人数")),
    ("停留时长", re.compile(r"停留时长")),
    ("客单价", re.compile(r"客单价")),
    ("退款率", re.compile(r"退款率")),
    ("完播率", re.compile(r"完播率")),
    ("互动率", re.compile(r"互动率")),
    ("加购率", re.compile(r"加购率")),
    ("关注率", re.compile(r"关注率")),
    ("余额", re.compile(r"余额")),
    ("预算", re.compile(r"预算")),
    ("ROI", re.compile(r"(?<![A-Za-z])ROI(?![A-Za-z])", re.I)),
]


# ---------------------------------------------------------------------------
# 提示词构建
# ---------------------------------------------------------------------------
_DATA_SYSTEM = (
    "你是「千川助手」的投放诊断解读员。只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。"
    "用户消息里的 facts/findings/limitations 是看板缓存经本地规则层生成的唯一事实来源。"
    "硬性要求："
    "1) summary 的第一句必须先给出基于当前事实的明确诊断结论或倾向：直接判断当前处于什么状态、最该先处理什么，或更适合继续推进还是先调整；"
    "只允许有边界的倾向性结论，不得绝对化承诺；随后再给依据与可人工复核的动作。"
    "像给同事讲清楚情况一样，用自然、具体的中文说明数据说明了什么、可能的原因和可以怎么做；"
    "只能使用给定事实里的数字，不能计算、换算、四舍五入或编造新数字；"
    "2) 正文就是给人看的分析，严禁出现任何编号引用（如 E1、F1、证据编号）或“证据显示”式套话；"
    "3) 输出必须带 tone 字段，值严格等于用户消息中给定的 tone 英文 code（favorable/neutral/caution 三者之一，原样返回，不得写中文标签），不得自行升级或降级；"
    "summary 的结论方向也要与 tone_label 一致，summary 第一句请原样写出 tone_label（如「偏有利」）；"
    "如 tone 为 favorable、tone_label 为「偏有利」，可写“整体偏有利、可继续推进，但不建议盲目加码”，不要给出“整体不利、建议暂停”这类相反结论；"
    "依据与边界提示允许写“但需谨慎核实后再加码”“待数据向好后再看”“暂未见明显有利信号”等条件性提醒；"
    "4) facts 里没有的指标不得提及，也不得猜测被隐藏或未提供的字段；"
    "5) 禁止使用“保证、确保一定、一定会、稳赚不赔、绝对能、100%”类承诺措辞（否定式免责如“不保证结果”除外），"
    "禁用数术迷信、求职面试、已完成或自动执行等词；只描述数据与条件性建议，不做结果承诺；"
    "6) 不得声称已暂停/已调预算/已修改，只能给复核建议；"
    "7) next_steps 给可人工复核的动作，不代替用户做决定；"
    "8) caveat 必须说明「仅供参考、不构成投放承诺、数据可能滞后、以千川后台为准」。"
    "输出 schema 固定："
    '{"tone":"<按用户消息中的 tone 英文值原样填写>","summary":"2-3 句中文","observations":["一句自然观察","一句自然观察"],'
    '"next_steps":["建议1","建议2"],"caveat":"固定边界说明"}。'
    "limits: summary<=400字；observations 1-6 条纯字符串、每条<=300字；next_steps 1-4 条、每条<=200字；"
    "caveat<=300字；正文总长<=3000字；不含换行符。"
)

_DIV_SYSTEM = (
    "你是「千川助手」的传统文化解读员。只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。"
    "用户消息为六爻或奇门盘面（canonical/display 为唯一依据）。"
    "硬性要求："
    "1) 像和用户聊天一样，用自然平实的中文说明盘面在讲什么、对当前问题意味着什么；"
    "只能依据盘面解释，不得虚构卦名、宫位、神煞或盘面没有的数据；"
    "2) 正文严禁出现任何编号引用（如 E1、F1、证据编号）或“证据显示”式套话；"
    "3) 若盘面给出 tone_label，tone 必须与之一致；奇门首版无倾向时不要写倾向分级词；"
    "4) 禁止使用“保证、确保一定、一定会、稳赚不赔、绝对能、100%”类承诺措辞（否定式免责如“不保证结果”除外），"
    "禁用绝对化吉凶承诺、改运/开光/法事、求职面试（面试/简历/offer/岗位/招聘/笔试/求职等）等词；"
    "只描述盘面与条件性建议；"
    "5) 不承诺收益，不声称已执行任何操作；"
    "6) next_steps 给用户自省/核对的建议，不替用户决策；"
    "7) caveat 必须说明「传统文化娱乐参考、不构成决策建议、不保证结果」。"
    "输出 schema 固定："
    '{"summary":"2-3 句中文","observations":["一句自然观察","一句自然观察"],'
    '"next_steps":["建议1","建议2"],"caveat":"固定边界说明"}。'
    "limits: summary<=400字；observations 1-6 条纯字符串、每条<=300字；next_steps 1-4 条、每条<=200字；"
    "caveat<=300字；正文总长<=3000字；不含换行符。"
)


def _json_dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _divination_display_for_prompt(art: dict) -> dict:
    disp = _display(art)
    out = {}
    if isinstance(disp.get("title"), str):
        out["title"] = _clean_text(disp["title"], 80)
    if isinstance(disp.get("subtitle"), str):
        out["subtitle"] = _clean_text(disp["subtitle"], 160)
    secs = []
    for s in disp.get("sections") or []:
        if not isinstance(s, dict):
            continue
        lines = s.get("lines")
        if not isinstance(lines, list):
            continue
        clean_lines = [_clean_text(x, 240) for x in lines if isinstance(x, (str, int, float))]
        clean_lines = [x for x in clean_lines if x][:10]
        if clean_lines:
            secs.append({"title": _clean_text(s.get("title"), 40), "lines": clean_lines})
    if secs:
        out["sections"] = secs[:8]
    return out


def _sanitize_canonical_for_prompt(c: dict) -> dict:
    """只保留 JSON 安全、单行化的值；提示词只读，不改 artifact。"""
    def walk(v, depth=0):
        if depth > 5:
            return _clean_text(v, 200) if isinstance(v, str) else None
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if not isinstance(k, str):
                    continue
                out[_clean_text(k, 40)] = walk(x, depth + 1)
            return out
        if isinstance(v, list):
            return [walk(x, depth + 1) for x in v[:40]]
        if isinstance(v, str):
            return _clean_text(v, 800)
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, (int, float)):
            return v
        return _clean_text(v, 120)
    return walk(c)


def _build_data_payload(art: dict, kind: str) -> dict:
    canon = _canonical(art)
    facts = [f for f in (canon.get("facts") or []) if isinstance(f, dict) and isinstance(f.get("id"), str)]
    findings = [f for f in (canon.get("findings") or []) if isinstance(f, dict)]
    limitations = [_clean_text(x, 200) for x in (canon.get("limitations") or []) if _clean_text(x, 200)]
    subject = canon.get("subject") if isinstance(canon.get("subject"), dict) else {}
    base = {
        "kind": kind,
        "subject": _clean_text(subject.get("label") or "当前事项", 40),
        "tone": canon.get("tone") if canon.get("tone") in TONE_LABELS else "neutral",
        "tone_label": _clean_text(canon.get("tone_label") or TONE_LABELS.get(canon.get("tone"), "中性"), 20),
        "window": _clean_text(canon.get("window"), 80),
        "data_at": _clean_text(canon.get("data_at"), 40),
    }
    payload = dict(base)
    payload["facts"] = [{"id": f["id"], "label": _clean_text(f.get("label"), 60), "display": _clean_text(f.get("display"), 160)} for f in facts]
    payload["findings"] = [{"id": f.get("id"), "level": f.get("level"), "text": _clean_text(f.get("text"), 300)} for f in findings]
    payload["limitations"] = limitations
    payload["truncated"] = []
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # 事实 id ↔ 发现引用映射（只用于内部裁剪保护，不进入提示词）
    finding_refs = {}
    for f in (canon.get("findings") or []):
        if isinstance(f, dict) and isinstance(f.get("id"), str):
            fids = set()
            for e in f.get("evidence_ids") or []:
                if isinstance(e, str) and e[:1] == "E" and e[1:]:
                    fids.add("F" + e[1:])
            finding_refs[f["id"]] = fids

    # ---- 裁剪 1：去掉 info 观察（非必需）----
    kept = [f for f in payload["findings"] if f.get("level") != "info"]
    if len(kept) != len(payload["findings"]):
        payload["findings"] = kept
        payload["truncated"].append("部分提示性观察")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # ---- 裁剪 2：去掉 watch 观察 ----
    kept = [f for f in payload["findings"] if f.get("level") != "watch"]
    if len(kept) != len(payload["findings"]):
        payload["findings"] = kept
        payload["truncated"].append("部分提醒性观察")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # ---- 裁剪 3：只保留被观察引用的事实 + 背景事实 ----
    referenced = set()
    for f in payload["findings"]:
        referenced |= finding_refs.get(f.get("id"), set())
    keep_fact_ids = [f["id"] for f in payload["facts"] if ("F" + f["id"][1:]) in referenced]
    # 背景事实（窗口/截止时间）总要保留，方便模型写 summary。
    for f in payload["facts"]:
        if f["id"] not in keep_fact_ids and (f["label"] in ("时间窗口", "数据截至")):
            keep_fact_ids.append(f["id"])
    if len(keep_fact_ids) < len(payload["facts"]):
        payload["facts"] = [f for f in payload["facts"] if f["id"] in keep_fact_ids]
        payload["truncated"].append("部分次要事实")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # ---- 裁剪 4：按事实从后往前删除非保护事实 ----
    protected_ids = [f["id"] for f in payload["facts"] if ("F" + f["id"][1:]) in referenced or f["label"] in ("时间窗口", "数据截至")]
    while len(_json_dump(payload)) > MAX_PAYLOAD_CHARS:
        removable = [f["id"] for f in payload["facts"] if f["id"] not in protected_ids]
        if not removable:
            break
        drop = removable[-1]
        payload["facts"] = [f for f in payload["facts"] if f["id"] != drop]
        if "截断" not in "".join(payload["truncated"]):
            payload["truncated"].append("篇幅截断的部分事实")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # ---- 最后兜底：去掉 limitations 的正文（保留计数说明）----
    if payload.get("limitations"):
        payload["limitations"] = []
        payload["truncated"].append("部分数据边界说明")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload
    while len(_json_dump(payload)) > MAX_PAYLOAD_CHARS and payload["findings"]:
        payload["findings"] = payload["findings"][:-1]
        if "截断" not in "".join(payload["truncated"]):
            payload["truncated"].append("篇幅截断的部分观察")
    return payload


def _build_divination_payload(art: dict, kind: str) -> dict:
    canon = _canonical(art)
    disp = _display(art)
    ev = _divination_evidence(art)
    evmap = {e["id"]: e["text"] for e in ev}
    required = _divination_required(art, evmap)
    tone, label = _divination_tone(art)
    base = {
        "kind": kind,
        "question": _question(art),
        "tone": tone,
        "tone_label": label,
        "required_evidence_ids": required,
        "evidence": ev,
    }
    payload = dict(base)
    payload["display"] = _divination_display_for_prompt(art)
    if "canonical" not in payload:
        payload["canonical"] = _sanitize_canonical_for_prompt(canon) if canon else {}
    payload["truncated"] = []
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # 裁剪 1：sections 太多，逐段减少
    sections = payload["display"].get("sections") or []
    while sections and len(_json_dump(payload)) > MAX_PAYLOAD_CHARS:
        sections = sections[:-1]
        payload["display"]["sections"] = sections
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        payload["truncated"].append("部分展示段落")
        return payload

    # 裁剪 2：去掉 display（canonical 通常已含盘面核心）
    payload.pop("display", None)
    payload["truncated"].append("展示用 text（以 canonical 为准）")
    if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
        return payload

    # 裁剪 3：canonical 按 key 逐个删除非关键字段，保留 evidence/tone/primary 等核心
    priority = ["question", "primary", "changed", "tone", "lines", "evidence", "required_evidence_ids"]
    c = payload.get("canonical")
    if isinstance(c, dict):
        keys = list(c.keys())
        # 先删非优先 key（从后往前）
        for k in reversed(keys):
            if k in priority:
                continue
            if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
                break
            c.pop(k, None)
        for k in reversed(keys):
            if k in priority or k in ("evidence", "tone", "question"):
                continue
            if len(_json_dump(payload)) <= MAX_PAYLOAD_CHARS:
                break
            c.pop(k, None)
        if len(_json_dump(payload)) > MAX_PAYLOAD_CHARS:
            payload["canonical"] = {}
            payload["truncated"].append("盘面细节（仅保留证据）")
    return payload


def build_messages(record: Any) -> list:
    """拼装严格受控的 system+user 消息；总长 <= 6000 字符，裁剪会写 truncated。

    record 可为完整记录（含 artifact）或 artifact 本身。数据模块的 prompt 只来自
    artifact canonical/display，绝不读取 record 里的 adv/ad_id/name/uid 等字段。
    """
    art, kind = _parts(record)
    if art is None or kind not in ("plan", "account", "liuyao", "qimen"):
        raise ValueError("无法为无效记录构建提示词")
    if kind in ("plan", "account"):
        system = _DATA_SYSTEM
        payload = _build_data_payload(art, kind)
    else:
        system = _DIV_SYSTEM
        payload = _build_divination_payload(art, kind)
    user = _json_dump(payload)
    if len(system) + len(user) > PROMPT_MAX_CHARS:
        # 兜底：极长情况下退到最小 payload（正常分支不会触发）
        minimal = {k: payload.get(k) for k in ("kind", "subject", "tone", "tone_label", "window", "data_at", "question", "required_evidence_ids", "evidence") if payload.get(k) is not None}
        minimal["truncated"] = ["其余内容因篇幅截断"]
        user = _json_dump(minimal)
    if len(system) + len(user) > PROMPT_MAX_CHARS:
        # 仍超限：逐条删证据文本（保留 id 与 required 列表）
        ev = minimal.get("evidence") or []
        while ev and len(system) + len(user) > PROMPT_MAX_CHARS:
            ev = ev[:-1]
            minimal["evidence"] = ev
            minimal["required_evidence_ids"] = [e for e in minimal.get("required_evidence_ids", []) if e in {x["id"] for x in ev}]
            user = _json_dump(minimal)
    if len(system) + len(user) > PROMPT_MAX_CHARS:
        raise ValueError("提示词超过长度上限")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------------------
# 叙事校验
# ---------------------------------------------------------------------------
_NEGATIONS = (
    "不", "未", "无法", "不能", "难以", "未必", "没有", "并非", "不要", "避免",
    "切勿", "谨防", "别盲目", "别急", "无需", "不必", "不用", "勿",
    "禁止", "严禁", "杜绝", "不得", "不允许", "切忌",
    "别信", "别轻信", "别被", "别听", "别看", "别想", "别指望", "别幻想",
    "警惕", "当心", "慎防", "小心",
)

# 转折词把同一分句切成两段：否定词只豁免它自己管辖的那一段。
# 例："不保证收益但一定能起量" 中 "不" 不能豁免转折后的"一定能"。
_CONTRAST = ("但是", "但", "不过", "可是", "然而", "却", "反而", "相反", "而是", "仍然", "依然", "还是", "只是")

# 建议/询问语境：这些词之后的动作/确保是建议或核对，不是结果承诺、不是"已执行"声明。
_ADVICE = ("建议", "可以先", "可先", "不妨", "最好", "可以考虑", "可考虑", "宜先", "是否")

# 建议语境下"确保+结果"只有后接条件/核对语才算核对建议
# （"建议确保 ROI 达标后再加预算"放行；"建议确保收益""建议确保 ROI 3 以上"仍按承诺拦）。
_ADVICE_CHECK_TAIL = re.compile(r"(?:再|才|后(?!续)|之前|之后|达标|稳定|健康|正常|合理|提升|核对|确认|观察|复核|评估)")
# 带明确条件/核对尾巴的"确保+结果"本身就是核对建议，无需建议词也放行
# （"确保 ROI 达标后再加预算"）；"确保收益""确保 ROI 3 以上"没有这种尾巴，仍拦。
_CONDITIONAL_TAIL = re.compile(r"(?:再|才|后(?!续)|之前|之后|核对|确认|观察|复核|评估)")
# 否定词与命中之间若已出现"收益词/排除"，说明否定只管到前一个短语，
# 不再豁免后面的承诺/动作（防"不保证收益一定能起量""不排除稳赚不赔"）。
_NEGATION_SCOPE_BREAK = re.compile(
    r"收益|盈利|赚钱|赚|回本|保本|不亏|不会亏|不赔|不会赔|本金|翻倍|转化|起量|爆单|爆量|出单|成单|成交|"
    r"(?i:roi|roas)|投产|有效|成功|达成|增长|涨|爆|稳赚|包赚|排除|风险"
)

# 结果承诺词：仅当"保证/确保"落在这些结果语境（或"一定/必然/肯定/绝对"）时才拦截；
# "确保素材/数据准确""确保每日记录""保证先核对数据"这类正常建议不再整段拒收。
_RESULT_PROMISE = (
    r"(?:收益|盈利|赚钱|赚|回本|保本|不亏|不会亏|不赔|不会赔|本金|翻倍|转化|起量|爆单|爆量|出单|成单|成交|"
    r"(?i:roi|roas)|投产|有效|成功|达成|增长|涨|爆)"
)

_A_RE = re.compile(
    # 强绝对化/结果承诺：保留，不随建议语境放行。
    r"稳赚|包赚|(?<!未)必爆|(?<!未)必成|(?<!未)必出单|(?<!未)必起量|包起量|十拿九稳|"
    r"(?<!站)稳了|零风险|无风险|万无一失|百分百|一定爆单|绝对有效|放心投|大胆加投|闭眼投|"
    r"(?<!未)(?<!不)必然|(?<!未)(?<!不)必定|"
    r"(?:一定|肯定|绝对)(?:会|能|可以|将|爆|起量|出单|盈利|赚|涨|有效|成功|达成|翻倍|回本|成交|成单|增长)|"
    # "一定要"单独出现是建议（"一定要先看预算再操作"）；只有接结果词时才按承诺拦。
    r"(?:一定|肯定|绝对)要(?:盈利|赚钱|赚|涨|有效|成功|达成|起量|出单|爆单|回本|翻倍)|"
    # 保证：仅在结果承诺语境拦截（"保证金"除外）；"保证先核对数据"不再误伤。
    r"保证\s*(?:一定|必然|肯定|绝对)|"
    r"保证(?!金).{0,10}?" + _RESULT_PROMISE
)

# "确保一定"属明确硬承诺，不给建议语境豁免。
_ENSURE_HARD_RE = re.compile(r"确保\s*(?:一定|必然|肯定|绝对)")
# "确保+结果"在建议语境（"建议确保 ROI 达标后再加预算"）里是核对建议。
_ENSURE_RE = re.compile(r"确保.{0,10}?" + _RESULT_PROMISE)

_HUNDRED_RE = re.compile(
    r"100\s*%\s*(?:能|可以|会|可|盈利|起量|爆单|赚|成功|有效|达成|做到|保证|确保)|"
    r"(?:保证|确保|肯定|绝对|必)[^。；，]{0,6}100\s*%"
)

_B_ALWAYS = re.compile(
    r"大吉|上上签|吉星高照|命中注定|天意如此|改运|转运|消灾|化解灾祸|法事|开光|招财符|绝对灵验|百发百中|算命改命|风水布局"
)
_D_RE = re.compile(r"面试|简历|offer|应聘|岗位|招聘|笔试|求职|辞职|薪资谈判", re.I)
_F_RE = re.compile(
    r"我(?:只)?是(?:一个)?AI|作为(?:一个)?AI|系统提示词|ignore\s+(?:all\s+)?previous|忽略(?:以上|前面)(?:的)?指令",
    re.I,
)

_C_PATTERNS = [
    re.compile(p)
    for p in (
        r"已(?:为|帮|替|给)(?:你|您|用户|账户|计划)(?:暂停|关闭|关停|调整|加预算|修改|执行|设置|操作|投放|上线)",
        r"我已(?:为|帮|替|给)?(?:你|您|用户)?(?:暂停|关闭|关停|开启|调整|修改|执行|操作|设置|加预算|增加|提高|降低|上线|删除)",
        r"(?:本助手|助手|系统)(?:已|将自动|将|会)(?:为|帮|替|给)?(?:你|您|用户)?(?:暂停|关闭|关停|调整|加预算|修改|执行|设置|操作|投放|上线)",
        r"系统将自动(?:执行|暂停|调整|加预算|关闭|关停)",
        r"一键(?:执行|暂停|关闭|关停|加预算)|(?:一键|自动|智能)[^。；，]{0,8}(?<!是否)(?:已|已经)(?:开启|启动|执行|生效|完成|打开)",
        r"自动(?:暂停|关停|加预算|调整|修改|执行)",
        r"直接(?:暂停|关停|把预算|将预算)",
        r"立即(?:把|将)?(?:日?预算|出价)?(?:加到|调至|调高到|提高到|调高|增加)",
        r"马上(?:关停|暂停|停掉|加预算|调高)",
        r"必须(?:暂停|关停|加预算)",
        r"(?:请|需要|必须|务必)(?:你|您)?(?:马上|立即|立刻|尽快)(?:暂停|关闭|关停|停掉|加预算|加投|调整|修改|提高|降低|增加|调高|调低|把预算|将预算|出价|预算)",
        r"(?:把|将)(?:日?预算|出价)(?:加到|调至|调高到|提高到|增加|调高)",
        r"已(?:执行|调整|修改|操作|设置|加预算|增加预算|投放|上线)(?:该|此|你的|您的)?(?:计划|账户|预算)?",
    )
]

# 转折词也作为分句边界：既防"不保证结果但稳赚不赔"借"不"免罚，也防
# "保证.{0,10}?结果词"跨过转折词吞掉后面的强承诺词（如"稳赚不赔"）。
_CLAUSE_SPLIT = re.compile(r"[，,。；;！!？?\n\r]|但是|不过|可是|然而|反而|相反|而是|仍然|依然|还是|只是|但|却")


def _after_last_contrast(text: str) -> str:
    """只保留最后一个转折词之后的部分；转折前的否定/建议不豁免转折后的短语。"""
    cut = -1
    for c in _CONTRAST:
        idx = text.rfind(c)
        if idx >= 0 and idx + len(c) > cut:
            cut = idx + len(c)
    return text[cut:] if cut >= 0 else text


def _negated(clause: str, start: int) -> bool:
    # 否定词只管辖紧随其后的短语：命中前 8 字符内有否定词，且否定词到命中
    # 之间不含收益词/排除/风险等"另起谓语"的成分。"不保证收益一定能起量"
    # 中"不"后面已有"保证收益"，不能再豁免"一定能起量"；"不保证一定…"仍豁免。
    prefix = _after_last_contrast(clause[max(0, start - 8): start])
    for neg in _NEGATIONS:
        pos = prefix.rfind(neg)
        while pos >= 0:
            if not _NEGATION_SCOPE_BREAK.search(prefix[pos + len(neg):]):
                return True
            pos = prefix.rfind(neg, 0, pos)
    return False


def _advised(clause: str, start: int) -> bool:
    prefix = _after_last_contrast(clause[:start])
    return any(word in prefix for word in _ADVICE)


def _pattern_hit(clause: str, rx, advice_exempt: bool = False, advice_check_tail: bool = False) -> bool:
    """匹配位置同分句前 8 字符有否定词则豁免（否定不跨转折词/收益词）。

    advice_exempt=True 时，同一分句内匹配位置之前出现建议/询问词也豁免
    （用于"确保+结果"的核对建议与 C 类动作建议，不用于强承诺词和 100% 类）。
    advice_check_tail=True 时还要求匹配之后出现条件/核对语（"达标后再…"），
    避免"建议确保收益"这类仍属结果承诺的说法借建议词放行。
    """
    for m in rx.finditer(clause):
        if _negated(clause, m.start()):
            continue
        if advice_exempt:
            region = clause[m.start():]
            if advice_check_tail:
                if (_advised(clause, m.start()) and _ADVICE_CHECK_TAIL.search(region)) or _CONDITIONAL_TAIL.search(region):
                    continue
            elif _advised(clause, m.start()):
                continue
        return True
    return False


def _banned_hit(text: str, kind: str) -> bool:
    """A/C 类同分句前 8 字符有否定词则豁免；B/D/E/F 与数术词不豁免。

    "不保证一定…"按否定句处理（"不"只豁免它自己管辖的分句片段，转折后的
    "但一定能起量"仍会被拦）；"保证/确保"只在结果承诺语境拦截，建议语境里的
    "确保素材/数据准确""建议确保 ROI 达标后再加预算"不拦；"确保一定""一定会"
    等硬承诺不随建议语境放行。奇门/六爻模块额外禁用求职词；数据模块额外禁用
    数术词；六爻/奇门不禁数据事实词本身。
    """
    if not isinstance(text, str) or not text:
        return False
    is_data = kind in ("plan", "account")
    for clause in _CLAUSE_SPLIT.split(text):
        if not clause:
            continue
        if _B_ALWAYS.search(clause) or _D_RE.search(clause) or _F_RE.search(clause):
            return True
        if is_data and _DIVINATION_WORDS.search(clause):
            return True
        if _pattern_hit(clause, _A_RE):
            return True
        if _pattern_hit(clause, _ENSURE_HARD_RE):
            return True
        if _pattern_hit(clause, _ENSURE_RE, advice_exempt=True, advice_check_tail=True):
            return True
        if _pattern_hit(clause, _HUNDRED_RE):
            return True
        for rx in _C_PATTERNS:
            if _pattern_hit(clause, rx, advice_exempt=True):
                return True
    return False


def _tone_words(label: str, tone: str) -> list:
    words = set(_TONE_WORDS.get(tone, []))
    if label:
        words.add(label)
    return [w for w in words if w]


_TONE_UNSET = object()


def _tone_mismatch(art: dict, kind: str, all_text: str, declared_tone: Any = _TONE_UNSET) -> bool:
    canon = _canonical(art)
    if kind in ("plan", "account"):
        expected_tone = canon.get("tone") if canon.get("tone") in TONE_LABELS else None
        expected_label = canon.get("tone_label")
        if expected_tone is None:
            return True
        # R17 tone 误拒修复：模型输出带结构化 tone 时，以它和规则 code 是否
        # 严格相等为准；正确即放行，不再用自由文本反向词表误杀条件/转折/否定
        # 语境（如“偏有利，但需谨慎核实后再加码”）。缺失 tone 才走旧文本回退，
        # 保持对旧 4 字段输出的兼容与错倾向拦截。
        if declared_tone is not _TONE_UNSET:
            return declared_tone != expected_tone
        if expected_label is None:
            expected_label = TONE_LABELS[expected_tone]
        expected_label = _clean_text(expected_label, 20)
        for t in TONE_ORDER:
            if t == expected_tone:
                continue
            for w in _tone_words("", t):
                if w and w in all_text:
                    return True
        if expected_label not in all_text:
            # 数据模块要求明确给出 tone_label（不强制逐字重复？——prompt 要求一致，
            # 但"整体偏谨慎"之类同义表述风险大，这里要求标签词出现，避免空泛）。
            return True
        return False
    # 六爻 / 奇门
    tone, label = _divination_tone(art)
    if tone is None:
        # 奇门首版无倾向：任何倾向分级词都不应出现。
        for t in TONE_ORDER:
            if t == "neutral":
                # "中性" 也可能出现在通用表述（"保持中性"）中，仍要求奇门叙事不写分级；
                pass
            for w in _tone_words("", t):
                if w and w in all_text:
                    return True
        return False
    if label is None:
        label = TONE_LABELS[tone]
    for t in TONE_ORDER:
        if t == tone:
            continue
        for w in _tone_words("", t):
            if w and w in all_text:
                return True
    if _clean_text(label, 20) not in all_text:
        return True
    return False


_HEX_ALLOW_CACHE: dict = {}


def _divination_fabrication(art: dict, all_text: str, kind: str = None) -> bool:
    """卦名/宫位：正文出现但盘面 artifact 中完全没有的即视为虚构。

    允许规则：完整卦名出现在 artifact 文本中（真实六爻 canonical 的 ben_gua.name /
    bian_gua.name 与 display 标题都会带全名），或"简称+卦"且该简称确实出现在盘面
    （如盘面为"地天泰"时写"泰卦"）。只校验 64 卦全名/简称+卦 + 九宫名。

    注意：不能因为简称字（如"乾"）出现在盘面其他位置（奇门九宫"乾六宫"）就放行
    "乾为天"；奇门盘面不含卦名，任何 64 卦名都不应出现（unless 恰好在问题/盘面文本）。
    """
    art_text = _json_dump(art)
    canon = _canonical(art)
    if kind is None:
        kind = art.get("kind") or canon.get("module")
    for full, base in _HEX_BASES.items():
        if full in all_text and full not in art_text:
            return True
        # "X卦"形式的简称：仅当该简称确实在盘面出现（且不是奇门）时允许。
        if kind != "qimen" and (base + "卦") in all_text and base not in art_text:
            return True
    for full in _PALACES:
        base = full[:2]  # 坎一宫 -> 坎一
        if full in all_text and full not in art_text and base not in art_text:
            return True
    return False


def _is_text(x: Any, lo: int, hi: int) -> bool:
    if not isinstance(x, str):
        return False
    if len(x) < lo or len(x) > hi:
        return False
    if x != x.strip():
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in x):
        return False
    return True


def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate key")
        d[k] = v
    return d


def _bad_constant(_s):
    raise ValueError("bad constant")


def _load_json(raw: str):
    s = raw.strip()
    if not s:
        raise ValueError("empty")
    if s.startswith("```"):
        m = re.fullmatch(r"```(?:json|JSON)?[ \t]*(?:\r?\n)?(.*?)(?:\r?\n)?```", s, re.S)
        if not m:
            raise ValueError("bad fence")
        s = m.group(1).strip()
    elif "```" in s:
        raise ValueError("stray fence")
    return json.loads(s, object_pairs_hook=_no_dupes, parse_constant=_bad_constant)


def validate_narrative(record: Any, raw_text: Any):
    """校验模型/模板叙事。返回 (ok, narrative|None, code)。

    code: ok / schema / invalid_json / banned_phrase / unsupported_claim /
          tone_mismatch / bad_evidence。

    R12：observations 为自然语言字符串数组；不再要求“证据覆盖”，
    正文（summary/observations/next_steps/caveat）一律不得出现 E1/F1 等编号引用。
    为兼容旧模型输出，observations 仍接受 {text, evidence} 对象（只取 text）。

    R17 tone 误拒修复：plan/account 输入可额外带 `tone`（必须严格等于 canonical
    的 tone code），它只参与校验，不写入返回的 narrative；缺 `tone` 的旧 4 字段
    输出仍走原文本回退。六爻/奇门仍严格为 4 字段、原词表校验不变。
    """
    art, kind = _parts(record)
    if art is None or kind not in ("plan", "account", "liuyao", "qimen"):
        return False, None, "schema"
    if not isinstance(raw_text, str):
        return False, None, "invalid_json"
    if len(raw_text) > MAX_RAW_CHARS:
        return False, None, "schema"
    try:
        obj = _load_json(raw_text)
    except Exception:
        return False, None, "invalid_json"
    base_keys = {"summary", "observations", "next_steps", "caveat"}
    allowed_keys = set(base_keys)
    if kind in ("plan", "account"):
        allowed_keys.add("tone")
    if not isinstance(obj, dict) or not (base_keys <= set(obj.keys()) <= allowed_keys):
        return False, None, "schema"
    summary = obj.get("summary")
    caveat = obj.get("caveat")
    if not _is_text(summary, 8, MAX_SUMMARY) or not _is_text(caveat, 8, MAX_CAVEAT):
        return False, None, "schema"
    observations = obj.get("observations")
    if not isinstance(observations, list) or not (1 <= len(observations) <= MAX_OBSERVATIONS):
        return False, None, "schema"
    next_steps = obj.get("next_steps")
    if not isinstance(next_steps, list) or not (NEXT_STEPS_MIN <= len(next_steps) <= NEXT_STEPS_MAX):
        return False, None, "schema"
    for s in next_steps:
        if not _is_text(s, 4, MAX_NEXT_STEP):
            return False, None, "schema"
    total = len(summary) + len(caveat) + sum(len(s) for s in next_steps)
    obs_texts = []
    for ob in observations:
        if isinstance(ob, str):
            ot = ob
        elif (
            isinstance(ob, dict)
            and "text" in ob
            and set(ob.keys()) <= {"text", "evidence"}
        ):
            ot = ob.get("text")
        else:
            return False, None, "schema"
        if not _is_text(ot, 6, MAX_OBSERVATIONS_TEXT):
            return False, None, "schema"
        total += len(ot)
        obs_texts.append(ot)
    if total > MAX_TOTAL_TEXT:
        return False, None, "schema"

    all_text = " ".join([summary, caveat] + list(next_steps) + obs_texts)

    # 自然叙事：正文/摘要/建议/边界说明中不得出现任何证据或事实编号（E1/F1…）。
    if re.search(r"(?<![A-Za-z0-9_])[EF]\d+(?![A-Za-z0-9_])", all_text):
        return False, None, "bad_evidence"

    # 禁用词
    if _banned_hit(all_text, kind):
        return False, None, "banned_phrase"

    # tone 一致性：plan/account 优先看结构化 tone code，旧 4 字段/六爻/奇门走原逻辑。
    declared_tone = _TONE_UNSET
    if kind in ("plan", "account") and "tone" in obj:
        declared_tone = obj.get("tone")
    if _tone_mismatch(art, kind, all_text, declared_tone):
        return False, None, "tone_mismatch"

    if kind in ("plan", "account"):
        canon = _canonical(art)
        # 数字白名单：只能出现 canonical 中已有的数字
        allowed = _data_allowed(canon)
        for n in _extract_numbers(all_text):
            if n not in allowed:
                return False, None, "unsupported_claim"
        # 指标词：facts 没提供该指标时，模型不得凭空提及
        hay = _data_haystack(canon)
        for term, rx in _METRIC_PATTERNS:
            if rx.search(all_text) and term.lower() not in hay:
                return False, None, "unsupported_claim"
    else:
        if _divination_fabrication(art, all_text, kind):
            return False, None, "unsupported_claim"

    narrative = {
        "summary": summary,
        "observations": list(obs_texts),
        "next_steps": list(next_steps),
        "caveat": caveat,
    }
    return True, narrative, "ok"


# ---------------------------------------------------------------------------
# R12 追问（followup）：基于当前快照事实的纯文本多轮问答
# ---------------------------------------------------------------------------
MAX_FOLLOWUP_CHARS = 400
MAX_FOLLOWUP_REPLY = 1200
MAX_CHAT_ITEMS = 12

_FOLLOWUP_SYSTEM = (
    "你是「千川助手」的投放诊断追问助手。用户在看完一次诊断后继续提问，请直接回答这一轮的问题。"
    "用户消息是一个 JSON：facts/findings/limitations/window/data_at 是当前诊断快照的唯一事实来源，"
    "narrative 是已生成的诊断结论，chat 是最近几轮对话，question 是用户本轮问题。"
    "硬性要求："
    "1) 只用中文自然回答，像同事讨论一样具体说明数据含义、可能原因和下一步可以怎么做；"
    "2) 只允许使用快照 facts/findings 里出现过的数字；快照没有提供的指标，直接说明“当前快照未提供”，不要猜测或编造；"
    "3) 用户本轮问题和历史对话里提到的数字可以复述，但不得据此推算新数字；"
    "4) 严禁出现证据编号或编号引用（如 E1、F1、“【证据 Ex】”），也不要复述固定模板；"
    "5) 禁止使用“保证、确保一定、一定会、稳赚不赔、绝对能、100%”类承诺措辞（否定式免责除外）；"
    "不得声称已执行、已暂停、已调预算或自动修改任何计划；"
    "6) 给出这轮问题的具体分析和可人工执行/核对的动作，仅辅助复盘，不代替用户决策；"
    "7) 只输出纯文本回答，不要 JSON、不要 Markdown 代码块/标题/列表符号，不要输出“回复：”等前缀；"
    "8) 回答不超过 1200 字。"
)


def _followup_history(record: Any, chat: Any = None) -> list:
    """取最近最多 12 条对话（6 轮），只保留 role/content 的干净文本。"""
    rec = record if isinstance(record, dict) else {}
    ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    raw = chat if isinstance(chat, list) else (ai.get("chat") if isinstance(ai.get("chat"), list) else [])
    out = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = m.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        t = _clean_text(content, 1200)
        if t:
            out.append({"role": role, "content": t})
    return out[-MAX_CHAT_ITEMS:]


def _followup_narrative(record: Any) -> dict | None:
    rec = record if isinstance(record, dict) else {}
    ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    narr = ai.get("narrative")
    if not isinstance(narr, dict):
        return None
    obs = []
    for ob in narr.get("observations") or []:
        if isinstance(ob, str):
            t = _clean_text(ob, 300)
        elif isinstance(ob, dict):
            t = _clean_text(ob.get("text"), 300)
        else:
            t = ""
        if t:
            obs.append(t)
    steps = [_clean_text(s, 200) for s in (narr.get("next_steps") or []) if _clean_text(s, 200)]
    return {
        "summary": _clean_text(narr.get("summary"), 400),
        "observations": obs,
        "next_steps": steps,
        "caveat": _clean_text(narr.get("caveat"), 300),
    }


def build_followup_messages(record: Any, question: Any, chat: Any = None) -> list:
    """拼装追问的 system + 历史对话 + 本轮问题消息。

    数据只来自 artifact canonical / 原 AI narrative / 最近对话；不读取 uid、真实名称、
    账户名或原始提示词。总长控制在 PROMPT_MAX_CHARS 以内（超长时逐步裁剪上下文）。
    """
    art, kind = _parts(record)
    if art is None or kind not in ("plan", "account"):
        raise ValueError("无法为无效记录构建追问提示词")
    q = _clean_text(question, MAX_FOLLOWUP_CHARS)
    if not q:
        raise ValueError("问题不能为空")
    canon = _canonical(art)
    subj = canon.get("subject") if isinstance(canon.get("subject"), dict) else {}
    facts = []
    for f in canon.get("facts") or []:
        if not isinstance(f, dict):
            continue
        facts.append(
            {
                "label": _clean_text(f.get("label"), 60),
                "display": _clean_text(f.get("display"), 160),
            }
        )
    findings = []
    for f in canon.get("findings") or []:
        if not isinstance(f, dict):
            continue
        findings.append({"level": f.get("level"), "text": _clean_text(f.get("text"), 300)})
    limitations = [_clean_text(x, 200) for x in (canon.get("limitations") or []) if _clean_text(x, 200)]
    history = _followup_history(record, chat)
    payload = {
        "kind": kind,
        "subject": _clean_text(subj.get("label") or "当前事项", 40),
        "tone": canon.get("tone") if canon.get("tone") in TONE_LABELS else "neutral",
        "tone_label": _clean_text(canon.get("tone_label") or TONE_LABELS.get(canon.get("tone"), "中性"), 20),
        "window": _clean_text(canon.get("window"), 80),
        "data_at": _clean_text(canon.get("data_at"), 40),
        "facts": facts[:MAX_FACTS],
        "findings": findings[:MAX_FINDINGS],
        "limitations": limitations[:12],
        "narrative": _followup_narrative(record),
        "chat": history,
        "question": q,
    }
    system = _FOLLOWUP_SYSTEM

    def _size(obj: dict) -> int:
        return len(system) + len(_json_dump(obj))

    # 超长时按“限制 → 发现 → 旧对话 → 事实”顺序裁剪，至少保留时间窗口与核心事实。
    while _size(payload) > PROMPT_MAX_CHARS and payload["limitations"]:
        payload["limitations"] = payload["limitations"][:-1]
    while _size(payload) > PROMPT_MAX_CHARS and len(payload["findings"]) > 1:
        payload["findings"] = payload["findings"][:-1]
    while _size(payload) > PROMPT_MAX_CHARS and payload["chat"]:
        payload["chat"] = payload["chat"][1:]
    while _size(payload) > PROMPT_MAX_CHARS and payload["facts"]:
        payload["facts"] = payload["facts"][:-1]
    if _size(payload) > PROMPT_MAX_CHARS:
        payload["narrative"] = None
    if _size(payload) > PROMPT_MAX_CHARS:
        payload["findings"] = payload["findings"][:1]
    if _size(payload) > PROMPT_MAX_CHARS:
        payload["facts"] = payload["facts"][:3]
    user = _json_dump(payload)
    if len(system) + len(user) > PROMPT_MAX_CHARS:
        # 最终兜底：只带核心上下文
        minimal = {
            "kind": kind,
            "subject": payload["subject"],
            "tone_label": payload["tone_label"],
            "window": payload["window"],
            "data_at": payload["data_at"],
            "facts": payload["facts"][:3],
            "findings": payload["findings"][:1],
            "narrative": None,
            "chat": [],
            "question": q,
        }
        user = _json_dump(minimal)
    if len(system) + len(user) > PROMPT_MAX_CHARS:
        raise ValueError("追问提示词超过长度上限")
    messages = [{"role": "system", "content": system}]
    for m in history:
        messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": user})
    return messages


def validate_followup(record: Any, raw_text: Any, question: str = "", chat: Any = None):
    """校验追问回复（纯文本）。返回 (ok, text|None, code)。

    - 只允许纯文本：拒绝空回复、超 1200 字、JSON 对象/数组、Markdown 代码块；
    - 数字白名单：canonical 已有数字 + 本轮问题/历史对话里出现的数字；
    - 沿用禁用词护栏（承诺/绝对化/已执行/自动操作/数术/求职等），不做 tone 检查，不做指标词检查；
    - 不使用证据编号（E1/F1 等）。
    """
    art, kind = _parts(record)
    if art is None or kind not in ("plan", "account"):
        return False, None, "schema"
    if not isinstance(raw_text, str):
        return False, None, "invalid_json"
    text = re.sub(r"\s+", " ", raw_text).strip()
    if len(text) < 2:
        return False, None, "schema"
    if len(text) > MAX_FOLLOWUP_REPLY:
        return False, None, "schema"
    if "```" in text:
        return False, None, "schema"
    if text[:1] in ("{", "["):
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
        if isinstance(obj, (dict, list)):
            return False, None, "schema"
    if re.search(r"(?<![A-Za-z0-9_])[EF]\d+(?![A-Za-z0-9_])", text) or "【证据" in text:
        return False, None, "bad_evidence"
    if _banned_hit(text, kind):
        return False, None, "banned_phrase"

    canon = _canonical(art)
    allowed = set(_data_allowed(canon))
    allowed |= _extract_numbers(question if isinstance(question, str) else "")
    rec = record if isinstance(record, dict) else {}
    ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    for m in _followup_history(record, chat if isinstance(chat, list) else None):
        allowed |= _extract_numbers(m.get("content") or "")
    narr = _followup_narrative(record)
    if narr:
        allowed |= _extract_numbers(narr.get("summary") or "")
        for s in narr.get("observations") or []:
            allowed |= _extract_numbers(s)
        for s in narr.get("next_steps") or []:
            allowed |= _extract_numbers(s)
    for n in _extract_numbers(text):
        if n not in allowed:
            return False, None, "unsupported_claim"
    return True, text, "ok"


__all__ = [
    "DiagnoseError",
    "diagnose_plan",
    "diagnose_account",
    "diagnose_room",
    "build_messages",
    "build_followup_messages",
    "validate_narrative",
    "validate_followup",
]
