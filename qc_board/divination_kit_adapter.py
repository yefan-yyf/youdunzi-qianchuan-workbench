# -*- coding: utf-8 -*-
"""divination_kit → 旧版六爻/奇门 canonical（qc.divination/1）适配层。

盘面事实一律来自 ``divination_kit``；旧 ``divination.compute_*`` 只保留作
旧记录/旧测试兼容，不再作为运行时的盘面来源。六爻只有在旧盘与 kit 盘
（卦名、四柱、六爻、变卦）完全一致时才沿用旧规则的问题类型/用神/倾向
与展示；不一致或旧引擎不可用时，倾向置空并标注“仅供参看”。

奇门只来自 kit：八神沿用 kit 归一口径（白虎/玄武），值符/值使入中按
kit 规则寄坤二宫回报（palace=2、in_center=true）；kit 没有马星字段，
本适配层不伪造马星（ma_xing=None）。
"""
from __future__ import annotations

import os
import re
import sys

# qc_board 独立启动（python board/board.py）时脚本目录不会自动包含仓库根；
# 支持 divination_kit 放在仓库根（生产 /opt/qc_monitor/divination_kit）或 board 目录内。
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
for _candidate in (_HERE, os.path.dirname(_HERE)):
    if (os.path.isdir(os.path.join(_candidate, "divination_kit"))
            and _candidate not in sys.path):
        # 追加而非插到最前，避免仓库根目录下的模块遮蔽 board 目录内的同名模块。
        sys.path.append(_candidate)

import divination as _legacy
import divination_kit as _kit
from divination_kit import ai as _kit_ai
from divination_kit import local as _kit_local

DEFAULT_TZ = "Asia/Shanghai"
_SHANGHAI = _legacy._get_tz(DEFAULT_TZ) if hasattr(_legacy, "_get_tz") else None
if _SHANGHAI is None:  # pragma: no cover - 旧引擎一定提供 _get_tz
    import datetime as _dt
    _SHANGHAI = _dt.timezone(_dt.timedelta(hours=8))

_LINE_NAMES = ("初爻", "二爻", "三爻", "四爻", "五爻", "上爻")
_CN_NUM = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九"}
_BRANCHES = ("子", "丑", "寅", "卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥")
_ZHIXING = ("建", "除", "满", "平", "定", "执", "破", "危", "成", "收", "开", "闭")

# 奇门宫位/九星/八门固定本宫（只用于旧 canonical 字段 original_palace 的补全）
_QM_NUM_BY_NAME = {"坎": 1, "坤": 2, "震": 3, "巽": 4, "中": 5, "乾": 6, "兑": 7, "艮": 8, "离": 9}
_QM_NAME_BY_NUM = {v: k for k, v in _QM_NUM_BY_NAME.items()}
_STAR_HOME = {"天蓬": "坎1", "天芮": "坤2", "天冲": "震3", "天辅": "巽4", "天禽": "中5",
              "天心": "乾6", "天柱": "兑7", "天任": "艮8", "天英": "离9"}
_DOOR_HOME = {"休门": "坎1", "生门": "艮8", "伤门": "震3", "杜门": "巽4", "景门": "离9",
              "死门": "坤2", "惊门": "兑7", "开门": "乾6"}
_BRANCH_PALACE = {"子": "坎", "丑": "艮", "寅": "艮", "卯": "震", "辰": "巽", "巳": "巽",
                  "午": "离", "未": "坤", "申": "坤", "酉": "兑", "戌": "乾", "亥": "乾"}
_XUN_HIDDEN = {"甲子": "戊", "甲戌": "己", "甲申": "庚", "甲午": "辛", "甲辰": "壬", "甲寅": "癸"}
_SIX_SPIRIT_ALIAS = {"腾蛇": "螣蛇"}

_KIT_VERSION = str(getattr(_kit, "__version__", "unknown"))
_ENGINE_LABEL = "divination_kit/" + _KIT_VERSION

_KIT_ENGINE_MESSAGES = {
    "engine_unavailable": "排盘引擎暂不可用（未找到可用的 Node.js 运行环境），请稍后重试或联系管理员",
    "engine_timeout": "排盘引擎响应超时，请稍后重试",
    "engine_failed": "排盘引擎执行失败，请稍后重试",
    "engine_bad_json": "排盘引擎返回的数据格式异常，请稍后重试",
}

_LIUYAO_KIT_NOTES = (
    "六神“腾蛇”按旧口径归一为“螣蛇”；盘面来自 divination_kit。",
    "kit 未提供的变卦化进/化退/化墓/化绝字段置 null，不伪造。",
    "kit 未提供农历日期，lunar_date 置 null（旧规则展示与倾向一致时沿用旧展示）。",
)
_QIMEN_KIT_NOTES = (
    "八神名称沿用 divination_kit 归一口径（白虎/玄武），不做旧别名替换。",
    "值符/值使入中按 kit 规则寄坤二宫回报（palace=2、in_center=true），不另立中宫门神。",
    "divination_kit 未输出马星（驿马），ma_xing=null，不伪造马星。",
    "值符原宫按九星本宫、值使原宫按符首地盘落宫自 kit 盘面推得；kit 未直接输出原宫字段。",
)

# 奇门定局法（divination_kit 0.2.0）：None 默认拆补法；旧 canonical `ju.method` 保持
# chaibu，其余映射 zhirun / maoshan。专业盘解节统一加前缀，便于前端与旧段区分。
_QM_JU_METHODS = {
    "chai_bu": {"label": "拆补法", "short": "拆补", "legacy": "chaibu"},
    "zhi_run": {"label": "置闰法", "short": "置闰", "legacy": "zhirun"},
    "mao_shan": {"label": "茅山法", "short": "茅山", "legacy": "maoshan"},
}
_QM_LEGACY_JU_METHODS = {v["legacy"]: k for k, v in _QM_JU_METHODS.items()}
_QM_DEFAULT_JU_METHOD = "chai_bu"
_QM_KIT_QUESTION_MAX = 200
_PROFESSIONAL_TITLE_PREFIX = "专业盘解 · "


# --------------------------------------------------------------------------- #
# 错误 / preflight
# --------------------------------------------------------------------------- #
def locate_node():
    """Node 定位统一走 kit；保留 DIVINATION_KIT_NODE 覆盖语义。"""
    return _kit.locate_node()


def _engine_error(exc):
    """把 kit 的异常翻译成旧 DivinationError（HTTP 503/400 由 ai_http 统一映射）。"""
    code = getattr(exc, "code", "") if isinstance(getattr(exc, "code", ""), str) else ""
    if code in ("invalid_lines", "invalid_lines_input"):
        msg = getattr(exc, "message", "") or "六爻需恰 6 条（初爻→上爻）"
        return _legacy.DivinationError("invalid_lines", msg)
    if code in ("invalid_input", "bad_request", "invalid_question"):
        msg = getattr(exc, "message", "") or "排盘输入不合法"
        return _legacy.DivinationError("bad_request", msg)
    if code == "invalid_date":
        return _legacy.DivinationError("bad_datetime", getattr(exc, "message", "") or "排盘时间格式不正确")
    if code == "out_of_range":
        return _legacy.DivinationError("out_of_range", getattr(exc, "message", "") or "时间超出支持范围")
    if code in _KIT_ENGINE_MESSAGES:
        return _legacy.DivinationError(code, _KIT_ENGINE_MESSAGES[code])
    return _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])


def _preflight():
    """任何需要 Node 的排盘前先探测运行环境；缺失/不可执行给出中文 503 错误。"""
    try:
        return locate_node()
    except _legacy.DivinationError:
        raise
    except Exception as exc:
        raise _engine_error(exc) from exc


def _kit_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except _legacy.DivinationError:
        raise
    except Exception as exc:
        raise _engine_error(exc) from exc


# --------------------------------------------------------------------------- #
# 通用校验 / 时间
# --------------------------------------------------------------------------- #
def _validate_question(question):
    if not isinstance(question, str) or not question.strip():
        raise _legacy.DivinationError("bad_request", "question 不能为空")


def _normalize_ju_method(ju_method):
    """校验奇门定局法：None→chai_bu；非字符串/非法值在排盘前抛 bad_request。"""
    if ju_method is None:
        return _QM_DEFAULT_JU_METHOD
    if not isinstance(ju_method, str):
        raise _legacy.DivinationError(
            "bad_request",
            "ju_method 格式不正确，仅支持 chai_bu（拆补法）、zhi_run（置闰法）、mao_shan（茅山法），或省略使用默认拆补法")
    if ju_method not in _QM_JU_METHODS:
        raise _legacy.DivinationError(
            "bad_request", "ju_method 仅支持 chai_bu（拆补法）、zhi_run（置闰法）、mao_shan（茅山法）")
    return ju_method


def _ju_method_from_canonical(canonical):
    """从 canonical["ju"] 取定局法 code：新记录看 method_code，旧记录按 method 映射，缺省拆补。"""
    ju = canonical.get("ju") if isinstance(canonical, dict) else None
    if not isinstance(ju, dict):
        return _QM_DEFAULT_JU_METHOD
    code = ju.get("method_code")
    if isinstance(code, str) and code in _QM_JU_METHODS:
        return code
    legacy = ju.get("method")
    if isinstance(legacy, str) and legacy in _QM_LEGACY_JU_METHODS:
        return _QM_LEGACY_JU_METHODS[legacy]
    return _QM_DEFAULT_JU_METHOD


def _kit_question(question):
    """kit 只接受 trim 后 ≤200 字的主题提示；返回清洗后的 question（可能为空）。"""
    if not isinstance(question, str):
        return ""
    return question.strip()[:_QM_KIT_QUESTION_MAX]


def _kit_professional(board):
    """取 kit board.professional；缺失/非 dict 时返回 None（内容只能来自 kit）。"""
    prof = board.get("professional") if isinstance(board, dict) else None
    return prof if isinstance(prof, dict) else None


def _professional_sections(professional, title_prefix=_PROFESSIONAL_TITLE_PREFIX):
    """把 kit board.professional.sections 的 {id,title,items} 转成 display 的 {title,lines}。"""
    if not isinstance(professional, dict):
        return []
    raw = professional.get("sections")
    if not isinstance(raw, list):
        return []
    out = []
    for sec in raw:
        if not isinstance(sec, dict):
            continue
        title = sec.get("title")
        items = sec.get("items")
        if not isinstance(title, str) or not title.strip() or not isinstance(items, list):
            continue
        lines = []
        for item in items:
            text = str(item).strip() if item is not None else ""
            if text:
                lines.append(text)
        out.append({"title": title_prefix + title.strip(), "lines": lines})
    return out


# R18：六爻专业规则层每条正文尾部都会带上的机械推导/非命结论边界标签。
# 这些标签在 canonical.professional 中保留原文；只清理 display 展示文本。
_BOUNDARY_TAG_RE = re.compile(
    r"[〔【](?:"
    r"规则机械推导[ \t\u3000]*[，,][ \t\u3000]*口径[ \t\u3000]*(?:明确|有流派差异)"
    r"[ \t\u3000]*[；;][ \t\u3000]*非命结论"
    r"|规则边界说明[ \t\u3000]*[，,][ \t\u3000]*机械推导[ \t\u3000]*[；;][ \t\u3000]*非命结论"
    r"|规则推导[ \t\u3000]*[；;][ \t\u3000]*非命结论"
    r")[〕】]"
)
_DISPLAY_NOTE = "注：以上专业盘解均为传统规则机械推导；口径差异与边界说明仅作提示，均为非命结论。"
_DISPLAY_NOTE_MARKER = "以上专业盘解均为传统规则机械推导"


def normalize_display_sections(display):
    """R18：清理 display.sections 行内重复边界标签，并合并为一次汇总说明。

    纯函数、幂等、不修改入参：
      * 只移除四类「〔规则机械推导…非命结论〕」边界标签，其余正文/顺序/数字原样保留；
      * 仅当确实移除了标签时，才在已有「说明」节末尾（无则新追加「说明」节）
        补一句汇总说明；同一说明已存在则不重复添加；
      * 不改 canonical.professional，也不处理 plan/account（调用方按 kind 限定）。
    """
    if not isinstance(display, dict):
        return display
    sections = display.get("sections")
    if not isinstance(sections, list):
        return display
    removed = 0
    new_sections = []
    for sec in sections:
        if not isinstance(sec, dict) or not isinstance(sec.get("lines"), list):
            new_sections.append(sec)
            continue
        lines = sec["lines"]
        new_lines = []
        changed = False
        for line in lines:
            if isinstance(line, str) and _BOUNDARY_TAG_RE.search(line):
                cleaned = _BOUNDARY_TAG_RE.sub("", line)
                cleaned = re.sub(r"[ \t\u3000]{2,}", " ", cleaned).strip()
                # 标签后若还跟着句号/分号，且正文已有同种标点，去除重复标点。
                cleaned = re.sub(r"([。；，、！？])\1+", r"\1", cleaned)
                removed += 1
                changed = True
                if cleaned:
                    new_lines.append(cleaned)
                continue
            new_lines.append(line)
        if changed:
            if not new_lines:
                continue
            new_sec = dict(sec)
            new_sec["lines"] = new_lines
            new_sections.append(new_sec)
        else:
            new_sections.append(sec)
    if not removed:
        return display
    has_note = any(
        isinstance(line, str) and _DISPLAY_NOTE_MARKER in line
        for sec in new_sections
        if isinstance(sec, dict) and isinstance(sec.get("lines"), list)
        for line in sec["lines"]
    )
    if not has_note:
        idx = next(
            (i for i, sec in enumerate(new_sections)
             if isinstance(sec, dict) and isinstance(sec.get("title"), str)
             and sec["title"].strip() == "说明"),
            None,
        )
        if idx is not None:
            target = dict(new_sections[idx])
            target_lines = list(target.get("lines") or [])
            target_lines.append(_DISPLAY_NOTE)
            target["lines"] = target_lines
            new_sections[idx] = target
        else:
            new_sections.append({"title": "说明", "lines": [_DISPLAY_NOTE]})
    out = dict(display)
    out["sections"] = new_sections
    return out


def _display_with_professional(display, professional, title_prefix=_PROFESSIONAL_TITLE_PREFIX):
    """复制 display 并在「说明」节前追加专业盘解节（不修改传入的 display 对象）。"""
    new_display = dict(display) if isinstance(display, dict) else {}
    existing = display.get("sections") if isinstance(display, dict) else None
    sections = list(existing) if isinstance(existing, list) else []
    extra = _professional_sections(professional, title_prefix)
    if extra:
        idx = next((i for i, sec in enumerate(sections)
                    if isinstance(sec, dict) and sec.get("title") == "说明"), len(sections))
        sections[idx:idx] = extra
    new_display["sections"] = sections
    return normalize_display_sections(new_display)


def _validate_count(count):
    if isinstance(count, bool) or not isinstance(count, int) or count not in (1, 6):
        raise _legacy.DivinationError("bad_request", "count 仅支持 1 或 6")


def _iso_kit_time(value):
    """kit 的 'YYYY-MM-DD HH:MM:SS'（上海墙钟）→ ISO 8601 带 +08:00。"""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z") or re.search(r"[+-]\d{2}:?\d{2}$", s):
        return s
    if "T" in s:
        return s + "+08:00"
    return s.replace(" ", "T") + "+08:00"


def _iso_or_none(value):
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return _iso_kit_time(value)


def _zhixing(month_branch, day_branch):
    if month_branch in _BRANCHES and day_branch in _BRANCHES:
        idx = (_BRANCHES.index(day_branch) - _BRANCHES.index(month_branch)) % 12
        return _ZHIXING[idx]
    return None


# --------------------------------------------------------------------------- #
# 铜钱映射
# --------------------------------------------------------------------------- #
def cast_coins(count=6):
    """kit toss_coins → 旧前端/旧记录需要的 [{position,coins,backs,four}]。

    铜钱是纯 Python 的 CSPRNG，不依赖 Node；count 支持 1/6。
    """
    _validate_count(count)
    toss = _kit_call(_kit.toss_coins, count)
    throws = toss.get("throws") if isinstance(toss, dict) else None
    if not isinstance(throws, list) or len(throws) != count:
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
    out = []
    for i, row in enumerate(throws):
        coins = row.get("coins") if isinstance(row, dict) else None
        if (not isinstance(coins, (list, tuple)) or len(coins) != 3
                or any(isinstance(c, bool) or not isinstance(c, int) or c not in (0, 1) for c in coins)):
            raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
        coins = [int(c) for c in coins]
        backs = sum(coins)
        four = 6 + backs
        out.append({"position": i + 1, "coins": coins, "backs": backs, "four": four})
    return out


def _toss_raw(count):
    toss = _kit_call(_kit.toss_coins, count)
    throws = toss.get("throws") if isinstance(toss, dict) else None
    if not isinstance(throws, list) or len(throws) != count:
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
    rows = []
    for i, row in enumerate(throws):
        coins = row.get("coins") if isinstance(row, dict) else None
        if (not isinstance(coins, (list, tuple)) or len(coins) != 3
                or any(isinstance(c, bool) or not isinstance(c, int) or c not in (0, 1) for c in coins)):
            raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
        rows.append({"position": i + 1, "coins": [int(c) for c in coins]})
    return rows, (toss.get("seed") if isinstance(toss, dict) else None)


# --------------------------------------------------------------------------- #
# 六爻
# --------------------------------------------------------------------------- #
def _normalize_input_lines(lines):
    """接受旧 {position,coins,backs,four} / four 数字，沿用旧 _normalize_lines 校验文案。"""
    if not isinstance(lines, (list, tuple)) or len(lines) != 6:
        raise _legacy.DivinationError("invalid_lines", "六爻需恰 6 条（初爻→上爻）")
    items = []
    for i, item in enumerate(lines):
        if isinstance(item, bool):
            raise _legacy.DivinationError("invalid_lines", "第 %d 爻必须是对象或 6/7/8/9 数字" % (i + 1))
        if isinstance(item, int):
            items.append({"four": item})
        elif isinstance(item, dict):
            items.append(dict(item))
        else:
            raise _legacy.DivinationError("invalid_lines", "第 %d 爻必须是对象或 6/7/8/9 数字" % (i + 1))
    try:
        return _legacy._normalize_lines(items)
    except _legacy.DivinationError:
        raise
    except Exception as exc:
        raise _legacy.DivinationError("invalid_lines", "第 1 爻格式不正确") from exc


def _kit_line_to_legacy(y, i):
    flags = y.get("flags") or {}
    moving = bool(y.get("moving"))
    day_chong = bool(flags.get("dayClash"))
    month_state = y.get("monthState")
    return {
        "index": i,
        "position": int(y.get("position", i + 1)),
        "polarity": 1 if y.get("yinYang") == "阳" else 0,
        "value": y.get("value"),
        "moving": moving,
        "branch": y.get("zhi"),
        "stem": y.get("gan"),
        "element": y.get("wuxing"),
        "relative": y.get("liuqin"),
        "six_spirit": _SIX_SPIRIT_ALIAS.get(y.get("liushen"), y.get("liushen")),
        "is_shi": y.get("shiYing") == "世",
        "is_ying": y.get("shiYing") == "应",
        "xunkong": bool(y.get("void") or flags.get("void")),
        "month_po": bool(flags.get("monthBreak")),
        "month_he": bool(flags.get("monthCombine")),
        "day_chong": day_chong,
        "day_he": bool(flags.get("dayCombine")),
        "an_dong": bool((not moving) and day_chong and month_state in ("旺", "相")),
        "ri_po": bool((not moving) and day_chong and month_state in ("休", "囚", "死")),
    }


def _kit_bian_line(y, i, primary_line):
    flags = y.get("flags") or {}
    moving = bool(y.get("fromMoving"))
    hui_tou = "none"
    if moving and isinstance(primary_line, dict):
        rel = (primary_line.get("change") or {}).get("relation")
        hui_tou = {"huitouSheng": "sheng", "huitouKe": "ke"}.get(rel, "none")
    return {
        "index": i,
        "position": int(y.get("position", i + 1)),
        "polarity": 1 if y.get("yinYang") == "阳" else 0,
        "branch": y.get("zhi"),
        "stem": y.get("gan"),
        "element": y.get("wuxing"),
        "relative": y.get("liuqin"),
        "from_moving": moving,
        "hui_tou": hui_tou,
        # kit 未提供化进/化退/化墓/化绝，置 null 不伪造；化空/化破取 kit 变爻标志。
        "hua_jin": None,
        "hua_tui": None,
        "hua_kong": bool(y.get("void") or flags.get("void")),
        "hua_po": bool(flags.get("monthBreak")),
        "hua_mu": None,
        "hua_jue": None,
    }


def _liuyao_chart_from_kit(kit_board):
    """kit board.chart → 旧 canonical 的 ben_gua/bian_gua（旧字段名）。"""
    chart = kit_board.get("chart") or {}
    primary = chart.get("primary") or {}
    p_lines = primary.get("lines") or []
    if not isinstance(p_lines, list) or len(p_lines) != 6:
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
    ben_lines = [_kit_line_to_legacy(y, i) for i, y in enumerate(p_lines)]
    ben = {
        "name": primary.get("name"),
        "palace": primary.get("palace"),
        "palace_element": primary.get("palaceElement"),
        "upper_trigram": primary.get("upperTrigram"),
        "lower_trigram": primary.get("lowerTrigram"),
        "shi_line": primary.get("shi"),
        "ying_line": primary.get("ying"),
        "six_chong": bool((primary.get("relations") or {}).get("liuChong")),
        "six_he": bool((primary.get("relations") or {}).get("liuHe")),
        "lines": ben_lines,
    }
    changed = chart.get("changed")
    if isinstance(changed, dict):
        c_lines = changed.get("lines") or []
        if not isinstance(c_lines, list) or len(c_lines) != 6:
            raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
        bian_lines = [_kit_bian_line(y, i, p_lines[i]) for i, y in enumerate(c_lines)]
        bian = {
            "name": changed.get("name"),
            "palace": changed.get("palace"),
            "upper_trigram": changed.get("upperTrigram"),
            "lower_trigram": changed.get("lowerTrigram"),
            "lines": bian_lines,
        }
    else:
        # 静卦：旧引擎的 bian_gua 与本卦同名同宫同干支，from_moving 全 False。
        bian_lines = [{
            "index": ln["index"], "position": ln["position"], "polarity": ln["polarity"],
            "branch": ln["branch"], "stem": ln["stem"], "element": ln["element"],
            "relative": ln["relative"], "from_moving": False, "hui_tou": "none",
            "hua_jin": None, "hua_tui": None, "hua_kong": False, "hua_po": False,
            "hua_mu": None, "hua_jue": None,
        } for ln in ben_lines]
        bian = {
            "name": ben["name"], "palace": ben["palace"],
            "upper_trigram": ben["upper_trigram"], "lower_trigram": ben["lower_trigram"],
            "lines": bian_lines,
        }
    return ben, bian


def _liuyao_calendar_from_kit(kit_board, created):
    cal = kit_board.get("calendar") or {}
    meta = ((kit_board.get("chart") or {}).get("meta")) or {}
    term = cal.get("solarTerm") or {}
    next_term = cal.get("nextSolarTerm") or {}
    effective = created + _dt_timedelta_days(1) if created.hour >= 23 else created
    return {
        "asked_at": created.isoformat(),
        "effective_date": effective.date().isoformat(),
        "year_pillar": cal.get("yearGanzhi"),
        "month_pillar": cal.get("monthGanzhi"),
        "day_pillar": cal.get("dayGanzhi"),
        "hour_pillar": cal.get("timeGanzhi"),
        "month_branch": cal.get("monthBranch"),
        "day_branch": meta.get("dayBranch"),
        "day_stem": meta.get("dayStem"),
        "day_xun_kong": meta.get("xunKong") or [],
        "zhixing": _zhixing(cal.get("monthBranch"), meta.get("dayBranch")),
        "lunar_date": None,
        "prev_jieqi": {"name": term.get("name"), "time": _iso_kit_time(term.get("time"))},
        "next_jieqi": {"name": next_term.get("name"), "time": _iso_kit_time(next_term.get("time"))},
    }


def _dt_timedelta_days(days):
    import datetime as _dt
    return _dt.timedelta(days=days)


def _liuyao_compat_mismatches(new_c, old_c):
    """逐字段比较 kit 映射盘与旧规则盘；返回可读差异列表（空 = 完全一致）。"""
    diffs = []

    def cmp(label, a, b):
        if a != b:
            diffs.append("%s：kit=%s，旧=%s" % (label, a, b))

    for side, key in (("本卦", "ben_gua"), ("变卦", "bian_gua")):
        n = new_c.get(key) or {}
        o = old_c.get(key) or {}
        for label, field in (("卦名", "name"), ("宫位", "palace"), ("上卦", "upper_trigram"),
                             ("下卦", "lower_trigram")):
            cmp("%s%s" % (side, label), n.get(field), o.get(field))
        if side == "本卦":
            for label, field in (("世爻", "shi_line"), ("应爻", "ying_line"),
                                 ("六冲", "six_chong"), ("六合", "six_he")):
                cmp("本卦" + label, n.get(field), o.get(field))
        n_lines = n.get("lines") or []
        o_lines = o.get("lines") or []
        if len(n_lines) != len(o_lines):
            cmp(side + "爻数", len(n_lines), len(o_lines))
            continue
        for i, (nl, ol) in enumerate(zip(n_lines, o_lines)):
            row = "%s第%d爻" % (side, i + 1)
            fields = (("position", "position"), ("polarity", "polarity"), ("branch", "branch"),
                      ("stem", "stem"), ("element", "element"), ("relative", "relative"))
            if side == "本卦":
                fields = fields + (("value", "value"), ("moving", "moving"), ("six_spirit", "six_spirit"),
                                   ("is_shi", "is_shi"), ("is_ying", "is_ying"), ("xunkong", "xunkong"),
                                   ("month_po", "month_po"), ("month_he", "month_he"),
                                   ("day_chong", "day_chong"), ("day_he", "day_he"),
                                   ("an_dong", "an_dong"), ("ri_po", "ri_po"))
            else:
                fields = fields + (("from_moving", "from_moving"), ("hui_tou", "hui_tou"))
            for label, field in fields:
                cmp(row + label, nl.get(field), ol.get(field))
    nc = new_c.get("calendar") or {}
    oc = old_c.get("calendar") or {}
    for label, field in (("年柱", "year_pillar"), ("月柱", "month_pillar"), ("日柱", "day_pillar"),
                         ("时柱", "hour_pillar"), ("月建", "month_branch"), ("日支", "day_branch"),
                         ("日干", "day_stem"), ("旬空", "day_xun_kong"), ("建除", "zhixing")):
        cmp("历法" + label, nc.get(field), oc.get(field))
    cmp("历法起卦日期", nc.get("effective_date"), oc.get("effective_date"))
    return diffs


def _kit_signal_evidence(canonical, kit_board, limit=4):
    analysis = kit_board.get("analysis") or {}
    ben = canonical["ben_gua"]
    bian = canonical["bian_gua"]
    moving = [ln["position"] for ln in ben["lines"] if ln.get("moving")]
    shi = next((ln for ln in ben["lines"] if ln.get("is_shi")), None)
    ying = next((ln for ln in ben["lines"] if ln.get("is_ying")), None)
    ev = []

    def add(rule_id, category, text):
        ev.append({"id": "E%d" % (len(ev) + 1), "rule_id": rule_id, "category": category,
                   "target_line": None, "delta": 0, "polarity": "neutral", "text": text,
                   "source": "divination_kit"})

    facts = "本卦%s（%s宫）" % (ben.get("name"), ben.get("palace"))
    if shi:
        facts += "，世在%s" % _line_label(shi.get("position"))
    if ying:
        facts += "，应在%s" % _line_label(ying.get("position"))
    if moving:
        facts += "；动爻：%s" % "、".join(_line_label(p) for p in moving)
        if bian.get("name") and bian.get("name") != ben.get("name"):
            facts += "，变卦%s" % bian.get("name")
    else:
        facts += "；静卦（无动爻）"
    add("KIT-LY-CHART", "chart", facts)

    use = analysis.get("useSpirits") or {}
    parts = []
    for key, label in (("official", "官鬼"), ("parent", "父母")):
        item = use.get(key) or {}
        pos = item.get("positions") or []
        if pos:
            parts.append("%s临%s" % (item.get("liuqin") or label, "、".join(_line_label(p) for p in pos)))
    for key, label in (("self", "世"), ("other", "应")):
        item = use.get(key) or {}
        if item:
            text = "%s临%s" % (label, _line_label(item.get("position")))
            if item.get("liuqin"):
                text += "·" + str(item.get("liuqin"))
            if item.get("ganzhi"):
                text += "（%s）" % item.get("ganzhi")
            parts.append(text)
    if parts:
        add("KIT-LY-USESPIRITS", "yong_shen", "kit 用神启发：" + "；".join(parts))

    for sig in (analysis.get("signals") or []):
        if len(ev) >= 2 + limit:
            break
        if not isinstance(sig, dict):
            continue
        label = str(sig.get("label") or "").strip()
        detail = str(sig.get("detail") or "").strip()
        text = (label + "：" + detail) if label and detail else (label or detail)
        if not text:
            continue
        if len(text) > 160:
            text = text[:159] + "…"
        add("KIT-LY-" + str(sig.get("id") or "SIGNAL"), str(sig.get("domain") or "signal"), text)
    return ev


def _line_label(position):
    try:
        idx = int(position) - 1
    except (TypeError, ValueError):
        return "—"
    return _LINE_NAMES[idx] if 0 <= idx < len(_LINE_NAMES) else "—"


def _liuyao_kit_display(canonical):
    ben = canonical["ben_gua"]
    bian = canonical["bian_gua"]
    cal = canonical["calendar"]
    ev = canonical.get("evidence") or []
    moving = [ln["position"] for ln in ben["lines"] if ln.get("moving")]
    title = ben.get("name") or ""
    if moving and bian.get("name") and bian.get("name") != ben.get("name"):
        title += "（变 %s）" % bian.get("name")
    shi = ben.get("shi_line")
    ying = ben.get("ying_line")
    subtitle = "%s宫 · 世在%s · 仅供参看" % (ben.get("palace"), _line_label(shi) if shi else "—")
    lines = []
    for ln in ben["lines"]:
        s = "%s %s%s %s %s" % (_line_label(ln["position"]), ln.get("branch") or "—",
                               ln.get("stem") or "—", ln.get("relative") or "—",
                               ln.get("six_spirit") or "—")
        if ln.get("moving"):
            s += " 发动"
        if ln.get("xunkong"):
            s += " 旬空"
        if ln.get("is_shi"):
            s += " 世"
        elif ln.get("is_ying"):
            s += " 应"
        lines.append(s)
    sections = [{"title": "本卦 %s（%s宫）" % (ben.get("name"), ben.get("palace")),
                 "lines": lines}]
    if moving:
        blines = []
        for ln in bian["lines"]:
            if not ln.get("from_moving"):
                continue
            rel = ln.get("hui_tou")
            tail = "（变，化回头生）" if rel == "sheng" else ("（变，化回头克）" if rel == "ke" else "（变）")
            blines.append("%s %s%s %s%s" % (_line_label(ln["position"]), ln.get("branch") or "—",
                                            ln.get("stem") or "—", ln.get("relative") or "—", tail))
        sections.append({"title": "变卦 %s" % (bian.get("name") or ""), "lines": blines})
    use_lines = ["世在%s · 应在%s" % (_line_label(shi) if shi else "—", _line_label(ying) if ying else "—")]
    use_lines.append("动爻：%s" % ("、".join(_line_label(p) for p in moving) if moving else "无（静卦）"))
    use_lines.append("用神/倾向：旧规则盘面与 kit 不一致或旧引擎不可用，未复用，仅供参看")
    sections.append({"title": "用神与世应", "lines": use_lines})
    cal_lines = [
        "月建 %s（%s—%s）" % (cal.get("month_branch") or "—",
                              (cal.get("prev_jieqi") or {}).get("name") or "—",
                              (cal.get("next_jieqi") or {}).get("name") or "—"),
        "日辰 %s%s" % (cal.get("day_branch") or "—", cal.get("day_pillar") or "—"),
        "旬空 %s" % ("、".join(cal.get("day_xun_kong") or []) or "—"),
        "建除 %s" % (cal.get("zhixing") or "—"),
        "四柱：%s年 %s月 %s日 %s时" % (cal.get("year_pillar") or "—", cal.get("month_pillar") or "—",
                                      cal.get("day_pillar") or "—", cal.get("hour_pillar") or "—"),
    ]
    sections.append({"title": "月日建与空亡", "lines": cal_lines})
    sections.append({"title": "说明", "lines": [
        "本盘盘面由 divination_kit 生成；旧规则盘面与 kit 不一致或旧引擎不可用，未复用旧用神/倾向，仅供参看。",
        "传统数术为文化/复盘辅助视角，不构成对投放效果、收益或审核结果的预测或保证；请以实际投放数据与平台规则为准。",
    ]})
    return _display_with_professional({
        "title": title,
        "subtitle": subtitle,
        "tone": "neutral",
        "tone_label": "仅供参看",
        "sections": sections,
        "evidence": [{"id": e.get("id"), "text": e.get("text")} for e in ev],
    }, canonical.get("professional"))


def compute_liuyao(question, lines=None, method="auto", created_at=None, tz="Asia/Shanghai"):
    """六爻排盘：盘面/铜钱来自 kit；仅当旧盘与 kit 盘一致时沿用旧业务倾向与展示。"""
    _validate_question(question)
    if method not in ("auto", "manual"):
        raise _legacy.DivinationError("bad_request", "method 仅支持 auto/manual")
    if lines is not None and not isinstance(lines, (list, tuple)):
        # 兼容旧路由先校验 lines 类型；adapter 直接调用也给出同码错误。
        raise _legacy.DivinationError("bad_request", "lines 格式不正确")
    if method == "manual" and lines is None:
        raise _legacy.DivinationError("bad_request", "manual 模式必须传 lines")

    created = _legacy._resolve_datetime(created_at, tz, "created_at")
    created = created.astimezone(_SHANGHAI).replace(microsecond=0)

    # 铜钱/输入先归一，再 preflight：无 Node 时也能保持输入校验错误优先。
    seed = None
    if lines is None:
        # method == "auto" 且未传 lines：服务端用 kit 铜钱起卦（CSPRNG，不依赖 Node）。
        rows, seed = _toss_raw(6)
        normalized = []
        for row in rows:
            backs = sum(row["coins"])
            normalized.append({"position": row["position"], "coins": row["coins"],
                               "backs": backs, "four": 6 + backs})
        kit_mode = "coins"
        kit_kwargs = {"coin_lines": [row["coins"] for row in normalized], "mode": "coins"}
    else:
        normalized = _normalize_input_lines(lines)
        all_coins = all(isinstance(row.get("coins"), list) for row in normalized)
        if all_coins:
            kit_mode = "coins"
            kit_kwargs = {"coin_lines": [row["coins"] for row in normalized], "mode": "coins"}
        else:
            kit_mode = "manual"
            kit_kwargs = {"lines": [row["four"] for row in normalized], "mode": "manual"}

    _preflight()
    kit_doc = _kit_call(_kit.cast_liuyao, question=question, time=created.isoformat(), **kit_kwargs)
    kit_board = kit_doc.get("board") if isinstance(kit_doc, dict) else None
    if not isinstance(kit_board, dict):
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
    professional = _kit_professional(kit_board)
    ben, bian = _liuyao_chart_from_kit(kit_board)
    calendar = _liuyao_calendar_from_kit(kit_board, created)
    kit_meta = kit_doc.get("meta") or {}

    # 旧引擎只用于兼容分支的业务规则；盘面事实不取旧引擎输出。
    old_art = None
    try:
        old_art = _legacy.compute_liuyao(question, lines=[dict(r) for r in normalized],
                                         method=method, created_at=created.isoformat())
    except Exception:
        old_art = None
    old_c = old_art.get("canonical") if isinstance(old_art, dict) else None
    new_c = {"ben_gua": ben, "bian_gua": bian, "calendar": calendar}
    if isinstance(old_c, dict) and isinstance(old_art.get("display"), dict):
        diffs = _liuyao_compat_mismatches(new_c, old_c)
        if diffs:
            compat = {"legacy": "mismatch", "legacy_business": "not_reused", "diffs": diffs[:20],
                      "note": "旧规则盘面与 kit 盘不一致，未沿用旧问题类型/用神/倾向，仅供参看。"}
        else:
            compat = {"legacy": "match", "legacy_business": "reused", "diffs": [],
                      "note": "旧规则盘面与 kit 盘一致，沿用旧问题类型/用神/倾向与展示。"}
    else:
        compat = {"legacy": "unavailable", "legacy_business": "not_reused",
                  "diffs": ["旧规则引擎不可用或输出不完整，未沿用旧问题类型/用神/倾向。"],
                  "note": "旧规则引擎不可用，仅供 kit 盘面参看。"}

    reuse = compat["legacy_business"] == "reused"
    warnings = [str(w) for w in (kit_doc.get("warnings") or []) if isinstance(w, str) and w.strip()]
    canonical = {
        "rule_versions": {
            "calendar": kit_meta.get("calendar_basis"),
            "liuyao_rules": kit_meta.get("rule_version"),
            "engine": _ENGINE_LABEL,
            "business_rules": _legacy.LY_RULES_VERSION if reuse else None,
            "legacy_engine": _legacy.ENGINE_VERSION if reuse else None,
        },
        "source": "divination_kit",
        "compat": compat,
        "question_type": old_c.get("question_type") if reuse else None,
        "question_type_hits": (old_c.get("question_type_hits") or []) if reuse else [],
        "calendar": calendar,
        "cast": {"method": method, "lines": normalized, "source": "divination_kit",
                 "mode": kit_mode, "seed": seed},
        "ben_gua": ben,
        "bian_gua": bian,
        "yong_shen": old_c.get("yong_shen") if reuse else None,
        "tendency": old_c.get("tendency") if reuse else None,
        "evidence": [],
        "uncertainties": [],
        "professional": professional,
    }
    if reuse:
        canonical["evidence"] = old_c.get("evidence") or []
        canonical["uncertainties"] = list(old_c.get("uncertainties") or []) + warnings + list(_LIUYAO_KIT_NOTES)
        # 兼容分支保留旧展示语义，但不改旧对象：复制后追加 kit 专业盘解节。
        display = _display_with_professional(old_art["display"], professional)
    else:
        canonical["evidence"] = _kit_signal_evidence(canonical, kit_board)
        canonical["uncertainties"] = list(warnings) + list(_LIUYAO_KIT_NOTES)
        display = _liuyao_kit_display(canonical)
    return {
        "schema": _legacy.SCHEMA,
        "kind": "liuyao",
        "engine_version": _ENGINE_LABEL,
        "created_at": calendar["asked_at"],
        "question": question,
        "canonical": canonical,
        "display": display,
    }


# --------------------------------------------------------------------------- #
# 奇门
# --------------------------------------------------------------------------- #
def _qimen_origin_palace(kit_board, stem, fallback=None):
    """从 kit 原始地盘（source.raw.地盤）找符首落宫；找不到回退门/星本宫。"""
    src = kit_board.get("source") or {}
    raw = src.get("raw") or {}
    di = raw.get("地盘") if isinstance(raw.get("地盘"), list) else raw.get("地盤")
    order = src.get("order") or []
    pby = src.get("palace_by_position") or {}
    if isinstance(di, list) and isinstance(order, list) and len(di) == len(order):
        for name, earth in zip(order, di):
            if earth == stem:
                no = pby.get(name) if isinstance(pby, dict) else None
                if no is None:
                    no = _QM_NUM_BY_NAME.get(name)
                if no is not None:
                    return "%s%d" % (name, int(no))
    return fallback


def _qimen_evidence(canonical):
    ju = canonical["ju"]
    cal = canonical["calendar"]
    value = canonical["value"]
    xun = canonical["xun"]
    zf = value["zhi_fu"]
    zs = value["zhi_shi"]
    center = canonical.get("center") or {}
    ev = []

    def add(rule_id, category, text):
        ev.append({"id": "E%d" % (len(ev) + 1), "rule_id": rule_id, "category": category,
                   "target_line": None, "delta": 0, "polarity": "neutral", "text": text,
                   "source": "divination_kit"})

    ju_method_label = ju.get("method_label") if isinstance(ju.get("method_label"), str) and ju.get("method_label").strip() else _QM_JU_METHODS[_ju_method_from_canonical(canonical)]["label"]
    add("KIT-QM-JU", "ju", "局式：%s%s局%s（%s，时家转盘）" % (
        ju.get("dun_label"), _CN_NUM.get(ju.get("number"), str(ju.get("number"))),
        ju.get("yuan_label"), ju_method_label))
    zf_text = "值符 %s 原宫%s，落%s，随时干%s" % (
        zf.get("star"), zf.get("original_palace") or "—", zf.get("landing_palace") or "—",
        zf.get("by_hour_stem") or "—")
    if zf.get("in_center"):
        zf_text += "（入中，按 kit 规则寄坤二宫回报）"
    add("KIT-QM-ZHIFU", "value", zf_text)
    zs_text = "值使 %s 原宫%s，落%s" % (
        zs.get("door"), zs.get("original_palace") or "—", zs.get("landing_palace") or "—")
    if zs.get("in_center"):
        zs_text += "（入中，按 kit 规则寄坤二宫回报）"
    add("KIT-QM-ZHISHI", "value", zs_text)
    add("KIT-QM-XUN", "xun", "旬首 %s（遁%s）；日旬空 %s / 时旬空 %s" % (
        xun.get("xun_shou") or "—", xun.get("hidden_instrument") or "—",
        "、".join(xun.get("day_xun_kong") or []) or "—",
        "、".join(xun.get("hour_xun_kong") or []) or "—"))
    if center.get("ji_gong"):
        add("KIT-QM-CENTER", "center", "天禽寄%s%s，与%s同宫；中五宫无独立门神" % (
            center.get("ji_gong"), center.get("ji_gong_palace"),
            center.get("host_star") or "天芮"))
    return ev


def _qimen_palaces(kit_board, value):
    zf = value["zhi_fu"]
    zs = value["zhi_shi"]
    void = kit_board.get("void") or {}
    void_names = set()
    for branch in list(void.get("day") or []) + list(void.get("hour") or []):
        if branch in _BRANCH_PALACE:
            void_names.add(_BRANCH_PALACE[branch])
    center = kit_board.get("center") or {}
    ji_gong = center.get("ji_gong")
    ji_num = center.get("ji_gong_palace")
    zf_palace = zf.get("palace")
    zs_palace = zs.get("palace")
    palaces = []
    for p in sorted(kit_board.get("palaces") or [], key=lambda x: int(x.get("palace") or 0)):
        no = int(p.get("palace") or 0)
        name = p.get("name") or _QM_NAME_BY_NUM.get(no) or ""
        if p.get("is_center") or no == 5:
            flags = []
            if ji_gong and ji_num is not None:
                flags.append("天禽寄%s%d" % (ji_gong, int(ji_num)))
            elif p.get("star"):
                flags.append("天禽本宫")
            palaces.append({"no": no, "name": name, "deity": None, "sky_stems": [],
                            "star": [], "door": None, "earth_stem": p.get("earth_stem"),
                            "flags": flags})
            continue
        sky = []
        if p.get("heaven_stem"):
            sky.append(p["heaven_stem"])
        if p.get("ji_stem"):
            sky.append(p["ji_stem"])
        stars = []
        if p.get("ji_star"):
            stars.append(p["ji_star"])
        if p.get("star"):
            stars.append(p["star"])
        flags = []
        if p.get("ji_star"):
            if {p.get("ji_star"), p.get("star")} == {"天禽", "天芮"}:
                flags.append("禽芮同宫")
            else:
                flags.append("%s寄%s同宫" % (p.get("ji_star"), p.get("star") or ""))
        if zf_palace is not None and no == zf_palace:
            flags.append("值符落宫")
        if zs_palace is not None and no == zs_palace:
            flags.append("值使落宫")
        if name in void_names:
            flags.append("空亡")
        palaces.append({"no": no, "name": name, "deity": p.get("deity") or None,
                        "sky_stems": sky, "star": stars, "door": p.get("door") or None,
                        "earth_stem": p.get("earth_stem"), "flags": flags})
    return palaces


def _qimen_display(canonical):
    ju = canonical["ju"]
    cal = canonical["calendar"]
    value = canonical["value"]
    xun = canonical["xun"]
    center = canonical.get("center") or {}
    ev = canonical.get("evidence") or []
    label = "%s%s局%s" % (ju.get("dun_label"), _CN_NUM.get(ju.get("number"), str(ju.get("number"))),
                          ju.get("yuan_label"))
    method_code = _ju_method_from_canonical(canonical)
    method_info = _QM_JU_METHODS[method_code]
    method_label = ju.get("method_label") if isinstance(ju.get("method_label"), str) and ju.get("method_label").strip() else method_info["label"]
    method_short = method_info["short"]
    # 默认拆补沿用旧标题「（拆补）」保持兼容；置闰/茅山用全称「（置闰法）/（茅山法）」。
    title_tag = method_short if method_code == _QM_DEFAULT_JU_METHOD else method_label
    zf = value["zhi_fu"]
    zs = value["zhi_shi"]
    sections = []

    def add(title, lines):
        sections.append({"title": title, "lines": lines})

    add("起局（时家奇门 · 转盘 · %s）" % method_label, [
        "局式：%s · %s（时家转盘）" % (label, method_label),
        "四柱：%s年 %s月 %s日 %s时" % (cal.get("year_pillar") or "—", cal.get("month_pillar") or "—",
                                      cal.get("day_pillar") or "—", cal.get("hour_pillar") or "—"),
        "节气：%s（交 %s）" % (cal.get("jieqi") or "—", cal.get("jingqi_time") or "—"),
        "符头 %s · 日旬空 %s · 时旬空 %s" % (xun.get("xun_shou") or "—",
                                          "、".join(xun.get("day_xun_kong") or []) or "—",
                                          "、".join(xun.get("hour_xun_kong") or []) or "—"),
    ])
    zf_line = "值符：%s（原%s）落%s" % (zf.get("star"), zf.get("original_palace") or "—",
                                       zf.get("landing_palace") or "—")
    if zf.get("in_center"):
        zf_line += "（入中，按 kit 规则寄坤二宫回报）"
    zs_line = "值使：%s（原%s）落%s" % (zs.get("door"), zs.get("original_palace") or "—",
                                       zs.get("landing_palace") or "—")
    if zs.get("in_center"):
        zs_line += "（入中，按 kit 规则寄坤二宫回报）"
    add("值符值使", [zf_line, zs_line])
    board_lines = []
    for p in canonical.get("palaces") or []:
        if p.get("no") == 5:
            ji_flag = next((f for f in (p.get("flags") or []) if f.startswith("天禽寄")), None)
            base = "中5：地盘 %s" % (p.get("earth_stem") or "—")
            if ji_flag:
                base += " · " + ji_flag
            board_lines.append(base)
            continue
        parts = ["%s%d" % (p.get("name") or "", p.get("no"))]
        parts.append("天盘" + ("/".join(p.get("sky_stems") or []) if p.get("sky_stems") else "—"))
        parts.append("地" + (p.get("earth_stem") or "—"))
        if p.get("star"):
            parts.append("/".join(p.get("star") or []))
        if p.get("door"):
            parts.append(p.get("door"))
        if p.get("deity"):
            parts.append(p.get("deity"))
        line = " ".join(parts)
        if p.get("flags"):
            line += "（" + "、".join(p.get("flags") or []) + "）"
        board_lines.append(line)
    add("九宫", board_lines)
    # 专业盘解 8 节只来自 kit board.professional；缺失时安全跳过，不崩。
    sections.extend(_professional_sections(canonical.get("professional")))
    add("说明", [
        "定局法：%s（%s）；同法择时与 AI 重排沿用本盘定局法。" % (method_label, method_code),
        "盘面由 divination_kit 生成；八神按 kit 归一口径（白虎/玄武），值符/值使入中按 kit 规则寄坤二宫回报。",
        "奇门 v1 仅供参看，不构成投放倾向；请以实际投放数据与平台规则为准。",
        "传统数术为文化/复盘辅助视角，不构成对投放效果、收益或审核结果的预测或保证。",
    ])
    return normalize_display_sections({
        "title": label + " · 时家奇门（%s）" % title_tag,
        "subtitle": "%s %s时" % (cal.get("day_pillar") or "—", cal.get("hour_pillar") or "—"),
        "tone": "neutral",
        "tone_label": "仅供参看",
        "sections": sections,
        "evidence": [{"id": e.get("id"), "text": e.get("text")} for e in ev],
    })


def compute_qimen(question, local_datetime=None, created_at=None, tz="Asia/Shanghai", ju_method=None):
    """奇门排盘：只来自 kit，映射旧 canonical/display；tendency=None。

    ``ju_method``：None 默认拆补法（旧调用语义）；也可显式传
    chai_bu / zhi_run / mao_shan。非法或非字符串在排盘前抛 bad_request。
    """
    _validate_question(question)
    requested_code = _normalize_ju_method(ju_method)
    if created_at is not None:
        field, raw = "created_at", created_at
    else:
        field, raw = "local_datetime", local_datetime
    aware = _legacy._resolve_datetime(raw, tz, field)
    bj = aware.astimezone(_SHANGHAI).replace(microsecond=0)
    _preflight()
    kit_kwargs = {"time": bj.isoformat(), "question": _kit_question(question)}
    if ju_method is not None:
        kit_kwargs["ju_method"] = requested_code
    kit_doc = _kit_call(_kit.cast_qimen, **kit_kwargs)
    if not isinstance(kit_doc, dict) or not isinstance(kit_doc.get("board"), dict):
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])
    board = kit_doc["board"]
    kit_meta = kit_doc.get("meta") or {}
    board_meta = board.get("meta") if isinstance(board.get("meta"), dict) else {}
    professional = _kit_professional(board)
    actual_code = board.get("ju_method")
    if not (isinstance(actual_code, str) and actual_code in _QM_JU_METHODS):
        actual_code = requested_code
    method_info = _QM_JU_METHODS[actual_code]
    method_label = board_meta.get("ju_method_label") or kit_meta.get("ju_method_label")
    if not isinstance(method_label, str) or not method_label.strip():
        method_label = method_info["label"]
    method = board.get("method") or {}
    fp = board.get("four_pillars") or {}
    term = board.get("solar_term") or {}
    zf = board.get("zhi_fu") or {}
    zs = board.get("zhi_shi") or {}
    kit_void = board.get("void") or {}
    center_raw = board.get("center") or {}
    tian_qin = board.get("tian_qin") or {}
    if not isinstance(board.get("palaces"), list) or len(board["palaces"]) != 9:
        raise _legacy.DivinationError("engine_failed", _KIT_ENGINE_MESSAGES["engine_failed"])

    hour_pillar = fp.get("hour") or ""
    hour_stem = hour_pillar[:1] if isinstance(hour_pillar, str) else ""
    dun = str(method.get("dun") or "")
    dun_label = dun if "遁" in dun else (dun + "遁" if dun else "—")
    yuan_label = method.get("yuan") or "—"
    yuan_code = {"上元": "shang", "中元": "zhong", "下元": "xia"}.get(yuan_label)
    ju_number = method.get("ju")
    hidden = board.get("fu_shou") or _XUN_HIDDEN.get(board.get("xun_shou") or "")
    zf_landing_name = zf.get("palace_name") or _QM_NAME_BY_NUM.get(zf.get("palace"), "")
    zs_landing_name = zs.get("palace_name") or _QM_NAME_BY_NUM.get(zs.get("palace"), "")
    zf_landing = "%s%s" % (zf_landing_name, zf.get("palace")) if zf.get("palace") is not None else None
    zs_landing = "%s%s" % (zs_landing_name, zs.get("palace")) if zs.get("palace") is not None else None
    zf_origin = _STAR_HOME.get(zf.get("star"))
    zs_origin = _qimen_origin_palace(board, hidden, _DOOR_HOME.get(zs.get("door")))
    zf_in_center = bool(zf.get("in_center"))
    zs_in_center = bool(zs.get("in_center"))

    value = {
        "zhi_fu": {"star": zf.get("star"), "original_palace": zf_origin,
                   "landing_palace": zf_landing, "by_hour_stem": hour_stem,
                   "in_center": zf_in_center, "palace": zf.get("palace")},
        "zhi_shi": {"door": zs.get("door"), "original_palace": zs_origin,
                    "landing_palace": zs_landing, "in_center": zs_in_center,
                    "palace": zs.get("palace")},
    }
    effective = bj + _dt_timedelta_days(1) if bj.hour >= 23 else bj
    calendar = {
        "year_pillar": fp.get("year"),
        "month_pillar": fp.get("month"),
        "day_pillar": fp.get("day"),
        "hour_pillar": fp.get("hour"),
        "jieqi": term.get("name"),
        "jingqi_time": _iso_kit_time(term.get("time")),
    }
    default_school = _legacy.QM_SCHOOL if hasattr(_legacy, "QM_SCHOOL") else "shijia_zhuanpan_chaibu"
    canonical = {
        "rule_versions": {
            "calendar": "lunar-javascript@1.7.8",
            "qimen_rules": kit_meta.get("rule_version") or "qimen-chaibu-hybrid-v1",
            "engine": _ENGINE_LABEL,
        },
        "source": "divination_kit",
        "school": default_school if actual_code == _QM_DEFAULT_JU_METHOD else "shijia_zhuanpan_" + actual_code,
        "time": {"asked_at": bj.isoformat(), "timezone": DEFAULT_TZ,
                 "effective_date": effective.date().isoformat()},
        "calendar": calendar,
        "ju": {"dun": "yang" if "阳" in dun_label else "yin", "dun_label": dun_label,
               "number": ju_number, "yuan": yuan_code, "yuan_label": yuan_label,
               "name": "%s%s局%s" % (dun_label, ju_number, yuan_label),
               "method": method_info["legacy"], "method_code": actual_code,
               "method_label": method_label, "yuan_head": board.get("xun_shou")},
        "xun": {"xun_shou": board.get("xun_shou"), "hidden_instrument": hidden,
                "day_xun_kong": context_list(kit_void.get("day")),
                "hour_xun_kong": context_list(kit_void.get("hour"))},
        "value": value,
        "palaces": [],
        "center": {
            "ji_gong": center_raw.get("ji_gong"),
            "ji_gong_palace": center_raw.get("ji_gong_palace"),
            "host_star": tian_qin.get("host_star"),
            "host_palace": tian_qin.get("palace"),
        },
        "policy": {
            "zhong5": "tianqin_with_tianrui_at_kun2",
            "tianqin_tianrui_same_palace": bool(tian_qin.get("host_star") == "天芮"),
            "zhong5_landing_policy": "kit_in_center_reports_kun2",
            "eight_gods_naming": "kit_normalized_baihu_xuanwu",
            "needs_expert_review": bool(zf_in_center or zs_in_center),
            "source": "divination_kit",
        },
        "ma_xing": None,
        "tendency": None,
        "evidence": [],
        "uncertainties": [],
        "professional": professional,
    }
    canonical["palaces"] = _qimen_palaces(board, value)
    canonical["evidence"] = _qimen_evidence(canonical)
    warnings = [str(w) for w in (kit_doc.get("warnings") or []) if isinstance(w, str) and w.strip()]
    canonical["uncertainties"] = warnings + list(_QIMEN_KIT_NOTES)
    display = _qimen_display(canonical)
    return {
        "schema": _legacy.SCHEMA,
        "kind": "qimen",
        "engine_version": _ENGINE_LABEL,
        "created_at": canonical["time"]["asked_at"],
        "question": question,
        "canonical": canonical,
        "display": display,
    }


def context_list(value):
    """把 kit 的旬空列表规整为字符串列表（缺省 []）。"""
    if not isinstance(value, (list, tuple)):
        return []
    return [str(x) for x in value]


# ---------------------------------------------------------------------------
# R15：六爻/奇门 AI 解读改用 divination_kit 交接包（prompt / 校验 / 本地摘要）
# ---------------------------------------------------------------------------
_KIT_AI_KINDS = ("liuyao", "qimen")

_KIT_REASON_CODES = {
    "bad-json": "invalid_json",
    "missing-conclusion": "missing_conclusion",
    # R16 择时模式：未给出首选/备选时段，或说无法判断/另起一卦 → 未给出明确结论。
    "timing-choice": "missing_conclusion",
    "timing-refusal": "missing_conclusion",
    # R17 直断放宽后的安全底线（仅 relaxed 模式会触发）。
    "auto-execute": "auto_execute",
    "prompt-leak": "prompt_leak",
}
_KIT_GUARD_REASONS = (
    "date", "percent", "html", "link", "markdown", "contact", "control",
    "not-chinese",
)


def _kit_record_parts(record):
    """取出 (kind, artifact)；旧记录/旧 artifact 结构不完整时抛 ValueError。"""
    if not isinstance(record, dict):
        raise ValueError("invalid record")
    art = record.get("artifact") if isinstance(record.get("artifact"), dict) else record
    kind = record.get("kind") or art.get("kind")
    if kind not in _KIT_AI_KINDS or not isinstance(art.get("canonical"), dict):
        raise ValueError("invalid divination record")
    return kind, art


def _kit_rebuild_board(kind, art):
    """由既有记录里的起卦信息重建 kit board（不重新随机起卦，不修改原记录）。

    六爻：优先沿用 kit 记录的 mode；旧记录没有 mode 时，有六组成组铜钱即按
    coins 重建，否则按 six 爻数值（four）以 manual 重建。奇门：用记录的
    created_at / asked_at 与定局法重排同一时辰、同一方法的盘（旧记录缺省拆补）。
    """
    canon = art.get("canonical") or {}
    question_raw = art.get("question") if isinstance(art.get("question"), str) else ""
    if kind == "liuyao":
        question = question_raw[:200]
        created = art.get("created_at")
        if not isinstance(created, str) or not created:
            cal = canon.get("calendar") if isinstance(canon.get("calendar"), dict) else {}
            created = cal.get("asked_at")
        if not isinstance(created, str) or not created:
            raise ValueError("record missing created_at")
        cast = canon.get("cast") if isinstance(canon.get("cast"), dict) else {}
        rows = [r for r in (cast.get("lines") or []) if isinstance(r, dict)]
        if len(rows) != 6:
            raise ValueError("cast lines incomplete")
        mode = cast.get("mode") if cast.get("mode") in ("coins", "manual") else None
        has_coins = all(
            isinstance(r.get("coins"), (list, tuple)) and len(r.get("coins")) == 3
            for r in rows
        )
        if mode == "coins" or (mode is None and has_coins):
            coin_lines = [[int(x) for x in r["coins"]] for r in rows]
            doc = _kit.cast_liuyao(coin_lines=coin_lines, mode="coins",
                                   question=question, time=created)
        else:
            values = []
            for r in rows:
                v = r.get("four", r.get("value"))
                if v is None:
                    raise ValueError("cast line value missing")
                values.append(int(v))
            doc = _kit.cast_liuyao(lines=values, mode="manual",
                                   question=question, time=created)
    else:
        created = art.get("created_at")
        if not isinstance(created, str) or not created:
            tm = canon.get("time") if isinstance(canon.get("time"), dict) else {}
            created = tm.get("asked_at")
        if not isinstance(created, str) or not created:
            raise ValueError("record missing created_at")
        # AI 重排同一记录：必须带原盘定局法与清洗后的 question，保证同法盘。
        ju_method = _ju_method_from_canonical(canon)
        doc = _kit.cast_qimen(time=created, ju_method=ju_method,
                              question=_kit_question(question_raw))
    board = doc.get("board") if isinstance(doc, dict) else None
    if not isinstance(board, dict):
        raise ValueError("empty kit board")
    return board


def kit_ai_bundle(record, *, direct=False):
    """为已有六爻/奇门记录构建 kit 交接包：{kind, messages, payload}。

    board 由记录重建，local 用 kit 本地摘要；奇门且命中择时意图时额外逐时辰
    初筛 48 小时窗口并把 timing 放进 payload/prompt。失败（记录不完整/引擎不可用/
    择时排盘失败）抛异常，由调用方转成 failed/安全文案，不出本地规则内容。
    ``direct=True`` 用于六爻/奇门初读：prompt 切换为允许按盘面直断的版本；
    默认 False 保持原有安全 prompt 兼容（追问不走本函数）。
    """
    kind, art = _kit_record_parts(record)
    board = _kit_rebuild_board(kind, art)
    art_question = art.get("question") if isinstance(art.get("question"), str) else ""
    rec_question = record.get("question") if isinstance(record, dict) and isinstance(record.get("question"), str) else ""
    question = art_question or rec_question
    local = _kit_local.build_local(kind, board, question=question)
    timing = None
    if kind == "qimen":
        import qimen_timing as _qimen_timing
        if any(_qimen_timing.detect_timing_question(q) for q in (art_question, rec_question)):
            timing = _qimen_timing.build_timing(record, art, question or rec_question)
    payload = _kit_ai.build_ai_payload(kind, board, question=question, local=local, timing=timing)
    messages = _kit_ai.build_messages(kind, board, question=question, local=local,
                                      timing=timing, direct=direct)
    return {"kind": kind, "messages": messages, "payload": payload}


def kit_reject_code(reason):
    """把 kit 的拒绝 reason 归一到旧前端/记录认识的 rejection code。"""
    r = reason if isinstance(reason, str) else ""
    if r.startswith("banned:"):
        return "banned_phrase"
    if r.startswith("term:"):
        return "banned_term"
    if r in _KIT_REASON_CODES:
        return _KIT_REASON_CODES[r]
    if r in _KIT_GUARD_REASONS:
        return "output_guard"
    return "schema"


def kit_validate(record, text, payload, *, content_mode="strict", enforce_style=None):
    """用 kit 校验模型输出；返回 (ok, narrative, code)。

    通过后 shape：{summary, tips, strengths, cautions}（source 由调用方补）。
    ``content_mode="strict"``（默认）保持 kit 原有内容规则并叠加旧 ai_diagnose 的
    承诺/绝对化用语护栏（如“稳赚不赔”“必爆单”）。仅六爻/奇门初读显式传
    ``"relaxed"``：放开承诺/语气、日期、数字/百分比、术语/用神等按盘面推导的
    内容规则，仅保留格式/schema/长度/核心判断与 HTML、链接、Markdown、联系方式、
    自动执行/改盘声称、提示泄露等安全底线。``enforce_style`` 仅为旧调用兼容。
    """
    if enforce_style is not None:
        content_mode = "strict" if enforce_style else "relaxed"
    if content_mode not in ("strict", "relaxed"):
        raise ValueError("content_mode must be 'strict' or 'relaxed'")
    try:
        kind, _art = _kit_record_parts(record)
    except ValueError:
        return False, None, "schema"
    if not isinstance(payload, dict):
        return False, None, "schema"
    try:
        parsed = _kit_ai.validate_ai_output(text, payload,
                                            content_mode=content_mode)
    except _kit.AIOutputError as exc:
        return False, None, kit_reject_code(getattr(exc, "reason", ""))
    except Exception:  # noqa: BLE001 - 任何异常都按格式问题拒收，不外泄
        return False, None, "schema"
    summary = parsed.get("summary") if isinstance(parsed, dict) else None
    tips = parsed.get("tips") if isinstance(parsed, dict) else None
    if not isinstance(summary, str) or not isinstance(tips, list):
        return False, None, "schema"
    if content_mode == "strict":
        combined = summary + "\n" + "\n".join(str(t) for t in tips)
        try:
            import ai_diagnose as _diag
            if _diag._banned_hit(combined, kind):
                return False, None, "banned_phrase"
        except Exception:  # noqa: BLE001 - 旧护栏不可用时保留 kit 自身校验结果
            pass
    local = payload.get("local") if isinstance(payload.get("local"), dict) else {}
    strengths = [str(x) for x in (local.get("strengths") or []) if str(x).strip()][:5]
    cautions = [str(x) for x in (local.get("cautions") or []) if str(x).strip()][:5]
    narrative = {
        "summary": summary,
        "tips": [str(t) for t in tips],
        "strengths": strengths,
        "cautions": cautions,
    }
    return True, narrative, "ok"
