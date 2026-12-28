# -*- coding: utf-8 -*-
"""奇门择时（R16）：问「什么时候」时的 48 小时逐时辰初筛。

- 仅在 kind == "qimen" 且问题命中择时意图关键词时启用。
- 以记录起盘时间（Asia/Shanghai / UTC+8）为锚点，从之后的下一个完整两小时
  时辰起点开始，逐时辰调用现有奇门引擎 compute_qimen（不改引擎规则/品牌），
  共 24 个完整时辰；不落库，重试时按原起盘时间重算（确定性）。
- 固定、透明、可测试的初筛评分：生门（营收/成交）、景门（直播/曝光）落宫，
  空亡按小时旬空映射九宫地支；宫星/八神/值使门/值符星/全盘三吉门三凶门加权。
  分值相同按时间先后；取前 8 名交给模型，不把 24 盘长表塞进 prompt。
- 初筛只做排序辅助，不保证效果；最终 narrative 仍由模型按候选盘面理由给出。
"""
from __future__ import annotations

import datetime as _dt
import re
import unicodedata

TIMING_TZ_NAME = "Asia/Shanghai"
TIMING_TZ = _dt.timezone(_dt.timedelta(hours=8))

# 择时意图关键词（去掉空白/全角归一后匹配）；不含这些词不启用，普通吉凶问题不误伤。
_TIMING_INTENT_RE = re.compile(
    r"什么时候|啥时候|何时|几点|几时|什么时间|什么时辰|哪个时辰|什么时段|哪个时段"
    r"|哪段时间|哪一天|哪天|哪日|哪一日|几号"
)
# 48 小时窗口内 24 个完整时辰（每个时辰 2 小时）。
CANDIDATE_HOURS = 48
CANDIDATE_COUNT = 24
TOP_N = 8

BASIS = "以生门（营收）与景门（直播曝光）落宫、吉星吉神、空亡、值使门做固定初筛；仅辅助参考，不保证效果"

# 九宫地支（空亡映射）：坎子、艮丑寅、震卯、巽辰巳、离午、坤未申、兑酉、乾戌亥。
BRANCH_PALACE = {
    "子": 1,
    "丑": 8, "寅": 8,
    "卯": 3,
    "辰": 4, "巳": 4,
    "午": 9,
    "未": 2, "申": 2,
    "酉": 7,
    "戌": 6, "亥": 6,
}
_GOOD_STARS = ("天辅", "天任", "天心", "天禽")
_BAD_STARS = ("天蓬", "天芮", "天柱")
_GOOD_GODS = ("值符", "太阴", "六合", "九地", "九天")
_BAD_GODS = ("腾蛇", "螣蛇", "白虎", "玄武")
_GOOD_DOORS = ("开门", "休门", "生门")
_BAD_DOORS = ("死门", "惊门", "伤门")
_SHICHEN = {
    23: "子", 0: "子", 1: "丑", 3: "寅", 5: "卯", 7: "辰", 9: "巳",
    11: "午", 13: "未", 15: "申", 17: "酉", 19: "戌", 21: "亥",
}


class TimingCastError(Exception):
    """择时排盘失败：不得悄悄跳过候选，由 _run_ai 转成 failed + 安全文案。"""

    code = "timing_cast_failed"


def _norm_text(text):
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"\s+", "", value)


def detect_timing_question(question):
    """问题是否在问时间/时段（仅奇门且命中这些词时启用择时模式）。"""
    if not isinstance(question, str) or not question.strip():
        return False
    return bool(_TIMING_INTENT_RE.search(_norm_text(question)))


def parse_anchor(record, artifact=None):
    """解析起盘时间锚点（+08:00）。优先盘面 artifact.created_at，其次记录 created_at。

    artifact.created_at 是用户选定的起盘时间（含 ``local_datetime``）；record.created_at
    只是保存记录的时间，用户回看历史起盘时不能拿保存时间替换起盘时间。
    """
    rec = record if isinstance(record, dict) else {}
    art = artifact if isinstance(artifact, dict) else {}
    raw_values = [art.get("created_at"), rec.get("created_at")]
    for raw in raw_values:
        if isinstance(raw, str) and raw.strip():
            text = raw.strip()
            try:
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                dt = _dt.datetime.fromisoformat(text)
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TIMING_TZ)
            return dt.astimezone(TIMING_TZ)
    raise TimingCastError("起盘时间缺失或格式不正确")


def next_shichen_start(anchor):
    """锚点之后的下一个完整两小时时辰起点（严格晚于锚点）。

    例：13:01 → 15:00（申时），不含已开始的未时；13:00:00 整点起盘 →
    下一个完整时辰起点 15:00（不把起盘瞬间正在开始的未时算作“之后”）。
    23:00 后跨天到次日 01:00（丑时）。
    """
    if not isinstance(anchor, _dt.datetime):
        raise TimingCastError("起盘时间无效")
    base = anchor.replace(minute=0, second=0, microsecond=0)
    cur = base
    while cur <= anchor or cur.hour % 2 == 0:
        cur = cur + _dt.timedelta(hours=1)
    return cur


def shichen_label(start):
    """易读中文标签：『12月28日 21:00–23:00（亥时）』；跨天标出结束日期。"""
    end = start + _dt.timedelta(hours=2)
    shichen = _SHICHEN.get(start.hour, "")
    if end.date() == start.date():
        span = "%s–%s" % (start.strftime("%H:%M"), end.strftime("%H:%M"))
        return "%d月%d日 %s（%s时）" % (start.month, start.day, span, shichen)
    span = "%s–%d月%d日 %s" % (
        start.strftime("%H:%M"), end.month, end.day, end.strftime("%H:%M"))
    return "%d月%d日 %s（%s时）" % (start.month, start.day, span, shichen)


def _palace_facts(canonical):
    palaces = canonical.get("palaces") if isinstance(canonical, dict) else None
    if not isinstance(palaces, list) or not palaces:
        raise TimingCastError("盘面缺少九宫数据")
    xun = canonical.get("xun") if isinstance(canonical.get("xun"), dict) else {}
    # 小时旬空：真实排盘结果在 xun.hour_xun_kong；同时兼容交接板形态 board.void.hour。
    void_doc = canonical.get("void") if isinstance(canonical.get("void"), dict) else {}
    void_branches = void_doc.get("hour")
    if not isinstance(void_branches, list):
        void_branches = xun.get("hour_xun_kong")
    if not isinstance(void_branches, list):
        void_branches = []
    void_palaces = set()
    for branch in void_branches:
        no = BRANCH_PALACE.get(str(branch).strip())
        if no:
            void_palaces.add(no)
    by_door = {}
    out = []
    for row in palaces:
        if not isinstance(row, dict):
            continue
        no = row.get("no")
        if isinstance(no, bool) or not isinstance(no, int) or no < 1 or no > 9:
            continue
        raw_star = row.get("star")
        if isinstance(raw_star, str):
            raw_stars = [raw_star]
        elif isinstance(raw_star, (list, tuple)):
            raw_stars = list(raw_star)
        else:
            raw_stars = []
        stars = [str(s) for s in raw_stars if str(s).strip()]
        item = {
            "no": no,
            "name": str(row.get("name") or ""),
            "star": stars,
            "door": str(row.get("door") or ""),
            "deity": str(row.get("deity") or ""),
            "void": no in void_palaces,
        }
        out.append(item)
        if item["door"]:
            by_door[item["door"]] = item
    if "生门" not in by_door:
        raise TimingCastError("盘面缺少生门落宫")
    if "景门" not in by_door:
        raise TimingCastError("盘面缺少景门落宫")
    value = canonical.get("value") if isinstance(canonical.get("value"), dict) else {}
    zhi_shi = value.get("zhi_shi") if isinstance(value.get("zhi_shi"), dict) else {}
    zhi_fu = value.get("zhi_fu") if isinstance(value.get("zhi_fu"), dict) else {}
    if not zhi_shi and isinstance(canonical.get("zhi_shi"), dict):
        zhi_shi = canonical["zhi_shi"]
    if not zhi_fu and isinstance(canonical.get("zhi_fu"), dict):
        zhi_fu = canonical["zhi_fu"]
    return out, by_door, zhi_fu, zhi_shi


def _door_kind(door):
    if door in _GOOD_DOORS:
        return 1
    if door in _BAD_DOORS:
        return -1
    return 0


def _star_kind(star):
    if star in _GOOD_STARS:
        return 1
    if star in _BAD_STARS:
        return -1
    return 0


def _deity_kind(deity):
    if deity in _GOOD_GODS:
        return 1
    if deity in _BAD_GODS:
        return -1
    return 0


def _fmt(n):
    return ("%g" % n)


def score_candidate(start, canonical):
    """对单个时辰盘按固定规则评分；返回 (score, doubled, candidate_parts)。

    doubled 为整数（0.5 分记 1），排序用 doubled 避免浮点误差；对外 score=doubled/2。
    """
    palaces, by_door, zhi_fu, zhi_shi = _palace_facts(canonical)
    reasons = []
    doubled = 0

    def gate_facts(door, title):
        nonlocal doubled
        p = by_door[door]
        pal_no = int(p["no"])
        star_text = "、".join(p["star"]) if p["star"] else "无"
        deity_text = p["deity"] or "无"
        facts = {"palace": pal_no, "star": star_text, "deity": deity_text,
                 "void": bool(p["void"])}
        if p["void"]:
            doubled -= 4  # -2
            reasons.append("%s落%s%d宫：逢小时空亡（-2）" % (title, p["name"], pal_no))
        else:
            doubled += 4  # +2
            reasons.append("%s落%s%d宫：不空（+2）" % (title, p["name"], pal_no))
        for star in p["star"]:
            k = _star_kind(star)
            if k > 0:
                doubled += 2
                reasons.append("%s宫星%s为吉星（+1）" % (title, star))
            elif k < 0:
                doubled -= 2
                reasons.append("%s宫星%s为凶星（-1）" % (title, star))
            else:
                reasons.append("%s宫星%s为中性星（0）" % (title, star))
        god = p["deity"]
        k = _deity_kind(god)
        if k > 0:
            doubled += 2
            reasons.append("%s宫八神%s为吉神（+1）" % (title, god))
        elif k < 0:
            doubled -= 2
            reasons.append("%s宫八神%s为凶神（-1）" % (title, god))
        elif god:
            reasons.append("%s宫八神%s为中性神（0）" % (title, god))
        return facts

    sheng = gate_facts("生门", "生门")
    jing = gate_facts("景门", "景门")

    # 值使门：开/休/生 +1，死/惊/伤 -1，其余 0；值符星吉 +1 / 凶 -1。
    zs_door = str(zhi_shi.get("door") or "")
    zs_kind = _door_kind(zs_door)
    if zs_kind > 0:
        doubled += 2
        reasons.append("值使门%s为吉门（+1）" % zs_door)
    elif zs_kind < 0:
        doubled -= 2
        reasons.append("值使门%s为凶门（-1）" % zs_door)
    else:
        reasons.append("值使门%s为中性门（0）" % (zs_door or "无"))
    zf_star = str(zhi_fu.get("star") or "")
    zf_kind = _star_kind(zf_star)
    if zf_kind > 0:
        doubled += 2
        reasons.append("值符星%s为吉星（+1）" % zf_star)
    elif zf_kind < 0:
        doubled -= 2
        reasons.append("值符星%s为凶星（-1）" % zf_star)
    else:
        reasons.append("值符星%s为中性星（0）" % (zf_star or "无"))

    # 全盘三吉门每门不空 +0.5；三凶门每门不空 -0.5。
    for p in palaces:
        door = p["door"]
        if not door or p["void"]:
            continue
        k = _door_kind(door)
        if k > 0:
            doubled += 1
            reasons.append("全盘吉门%s落%s%d宫且不空（+0.5）" % (door, p["name"], p["no"]))
        elif k < 0:
            doubled -= 1
            reasons.append("全盘凶门%s落%s%d宫且不空（-0.5）" % (door, p["name"], p["no"]))

    score = doubled / 2.0
    if score == int(score):
        score = int(score)
    zhishi = {"door": zs_door, "palace": zhi_shi.get("palace")}
    return score, doubled, {
        "sheng": sheng,
        "jing": jing,
        "zhishi": zhishi,
        "reasons": reasons,
    }


def build_timing(record, artifact, question):
    """对起盘后 24 个完整时辰逐一排盘、评分、取前 8；任一时辰排盘失败抛 TimingCastError。"""
    import divination_kit_adapter as _adapter

    anchor = parse_anchor(record, artifact)
    first_start = next_shichen_start(anchor)
    window_end = first_start + _dt.timedelta(hours=CANDIDATE_HOURS)
    q = question if isinstance(question, str) and question.strip() else "择时"
    # 每个候选时辰沿用原盘定局法（新记录 method_code / 旧记录 method 映射；缺省拆补），
    # 保证三法定局下择时候选与起盘同法。
    ju_method = _adapter._ju_method_from_canonical(
        artifact.get("canonical") if isinstance(artifact, dict) else None)
    evaluated = []
    for i in range(CANDIDATE_COUNT):
        start = first_start + _dt.timedelta(hours=2 * i)
        end = start + _dt.timedelta(hours=2)
        local = start.strftime("%Y-%m-%d %H:%M")
        try:
            art = _adapter.compute_qimen(q, local_datetime=local, ju_method=ju_method)
            canonical = art.get("canonical") if isinstance(art, dict) else None
            if not isinstance(canonical, dict):
                raise TimingCastError("时辰 %s 排盘结果缺少 canonical" % local)
            score, doubled, parts = score_candidate(start, canonical)
        except TimingCastError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一转成可识别的择时排盘失败
            raise TimingCastError("时辰 %s 排盘失败: %s" % (local, exc)) from exc
        evaluated.append({
            "start_dt": start,
            "end_dt": end,
            "doubled": doubled,
            "score": score,
            "parts": parts,
        })
    # 分数降序、时间升序；至少 1 个（正常情况下 24 个都成功）。
    evaluated.sort(key=lambda x: (-x["doubled"], x["start_dt"]))
    top = evaluated[:TOP_N]
    if not top:
        raise TimingCastError("未生成任何择时候选")
    candidates = []
    for idx, item in enumerate(top, 1):
        start = item["start_dt"]
        end = item["end_dt"]
        parts = item["parts"]
        candidates.append({
            "rank": idx,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "label": shichen_label(start),
            "score": item["score"],
            "sheng": parts["sheng"],
            "jing": parts["jing"],
            "zhishi": parts["zhishi"],
            "reasons": parts["reasons"],
        })
    window = {
        "start": first_start.isoformat(),
        "end": window_end.isoformat(),
        "label": "%d月%d日 %s 至 %d月%d日 %s（起盘后 48 小时，24 个完整时辰）" % (
            first_start.month, first_start.day, first_start.strftime("%H:%M"),
            window_end.month, window_end.day, window_end.strftime("%H:%M")),
        "timezone": TIMING_TZ_NAME,
    }
    return {
        "window": window,
        "mode": "qimen_timing",
        "basis": BASIS,
        "candidates": candidates,
    }
