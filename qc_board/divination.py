# -*- coding: utf-8 -*-
"""qc_board/divination.py — 六爻 / 奇门（时家转盘·拆补法）离线规则引擎

契约：/tmp/qc_ai_impl_contract.md 第 1 节（artifact 结构：schema/kind/engine_version/created_at/question/
      canonical/display）
规则底稿：docs/47_附录_规则底稿.md（LY-1.0.0 / QM-1.0.0 草案；§3.4 奇门 JSON 草案为 golden 口径）
历法数据：qc_board/vendor/lunar_python（lunar-python 1.5.0，MIT，完整 vendored）

只依赖标准库 + vendor 内 lunar_python；全部离线、确定性（不联网、不依赖服务器本地时区）。

公开函数（契约 §1）：
  cast_lines(count=1, rng=None) -> list[dict]
  compute_liuyao(question, lines=None, method="auto", created_at=None, rng=None) -> dict
  compute_qimen(question, local_datetime=None, created_at=None, tz="Asia/Shanghai") -> dict
  class DivinationError(ValueError)   # .code ∈ {bad_request, invalid_lines, bad_datetime, out_of_range}

固定口径（底稿明确 + 待确认项）：
  * 23:00 子初换日：effective_date = 钟点 ≥23 顺延一天；日柱/日旬空/建除/六神起干/奇门符头均按 effective day；
    时柱按五鼠遁（getTimeInGanZhi 已随子时换日）。lunar-python 边界语义实测："同秒已交节"。
  * 六爻用神映射（product 初稿，**待用户确认**）：roi→妻财(原子孙/忌兄弟/仇父母)、scale→子孙、
    asset→父母、review→世爻(G规则)、competition→世爻(H规则)。预算/消耗/出价/无法归类的问法
    **不自动归类**：只出盘面、不出倾向（uncertainties 说明）。
  * 用神两现：动>临月日/有生扶>旺相>不空不破不重克>初爻优先；全部候选写入 candidate_lines。
  * 奇门：时家转盘·拆补法固定；地盘从局数宫起戊阳顺阴逆飞布 戊己庚辛壬癸丁丙乙；三元符头=最近甲/己日，
    符头支 子午卯酉=上元/寅申巳亥=中元/辰戌丑未=下元；值符=旬首宫本位星(中5→天禽寄坤2与天芮同宫)、
    随时干（甲用遁干）；值使=旬首宫本位门(中5→死门)、从旬首宫起甲阳顺阴逆数至时干；八神阳顺阴逆
    （阳遁用勾陈/朱雀，阴遁用白虎/玄武——**待确认**，取 kinqimen 0.0.6.6 命名以便交叉核对）；
    天盘干=星携原宫地盘干，禽芮同宫保留双干 [芮携干, 禽携干]（**顺序待确认**，golden 为 ["丙","己"]）；
    值符/值使落中5 → needs_expert_review，v1 不自动加吉凶。
  * 奇门 v1 无倾向：canonical["tendency"]=None；display tone=neutral / label 仅供参看。

本模块与看板模块解耦：不 import qc_board 其它文件；vendor 引导仅插入 sys.path。
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import secrets
import sys

# ---------------------------------------------------------------------------
# vendor 引导（幂等；把 qc_board/vendor 置于 sys.path 最前）
# ---------------------------------------------------------------------------
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)

from lunar_python import Solar  # noqa: E402

# ---------------------------------------------------------------------------
# 版本 / 常量
# ---------------------------------------------------------------------------
ENGINE_VERSION = "rules-0.2.0"
SCHEMA = "qc.divination/1"
LY_RULES_VERSION = "LY-1.0.0"
QM_RULES_VERSION = "QM-1.0.0"
CAL_VERSION = "lunar-python==1.5.0"
DEFAULT_TZ = "Asia/Shanghai"
MIN_YEAR, MAX_YEAR = 2000, 2100


class DivinationError(ValueError):
    """契约：code ∈ {bad_request, invalid_lines, bad_datetime, out_of_range}，message 为中文安全文案。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 干支 / 五行基础表
# ---------------------------------------------------------------------------
STEMS = list("甲乙丙丁戊己庚辛壬癸")
BRANCHES = list("子丑寅卯辰巳午未申酉戌亥")
STEM_ELEMENT = {s: e for s, e in zip(STEMS, ["木", "木", "火", "火", "土", "土", "金", "金", "水", "水"])}
#          子  丑  寅  卯  辰  巳  午  未  申  酉  戌  亥
BRANCH_ELEMENT = {b: e for b, e in zip(BRANCHES,
                                       ["水", "土", "木", "木", "土", "火", "火", "土", "金", "金", "土", "水"])}
ELEMENT_SHENG = {"木": "火", "火": "土", "土": "金", "金": "水", "水": "木"}  # 我生
ELEMENT_KE = {"木": "土", "土": "水", "水": "火", "火": "金", "金": "木"}      # 我克


def liuqin_of(house_element, line_element):
    """六亲：以本宫五行为我。"""
    if line_element == house_element:
        return "兄弟"
    if ELEMENT_SHENG[house_element] == line_element:
        return "子孙"  # 我生
    if ELEMENT_SHENG[line_element] == house_element:
        return "父母"  # 生我
    if ELEMENT_KE[house_element] == line_element:
        return "妻财"  # 我克
    return "官鬼"      # 克我


YUAN_JI_CHOU = {  # 用神六亲 -> (原神, 忌神, 仇神)
    "妻财": ("子孙", "兄弟", "父母"),
    "子孙": ("兄弟", "父母", "官鬼"),
    "父母": ("官鬼", "妻财", "子孙"),
    "兄弟": ("妻财", "子孙", "官鬼"),
    "官鬼": ("父母", "兄弟", "妻财"),
    "世爻": ("子孙", "官鬼", "父母"),  # review/competition：官鬼=风险忌神, 子孙=解忧喜神
}

CHONG = {"子": "午", "丑": "未", "寅": "申", "卯": "酉", "辰": "戌", "巳": "亥",
         "午": "子", "未": "丑", "申": "寅", "酉": "卯", "戌": "辰", "亥": "巳"}
HE6 = {"子": "丑", "丑": "子", "寅": "亥", "亥": "寅", "卯": "戌", "戌": "卯",
       "辰": "酉", "酉": "辰", "巳": "申", "申": "巳", "午": "未", "未": "午"}

XUN_KONG = ["戌亥", "申酉", "午未", "辰巳", "寅卯", "子丑"]

_WX = {
    "木": {"木": "旺", "火": "相", "水": "休", "金": "囚", "土": "死"},
    "火": {"火": "旺", "土": "相", "木": "休", "水": "囚", "金": "死"},
    "金": {"金": "旺", "水": "相", "土": "休", "火": "囚", "木": "死"},
    "水": {"水": "旺", "木": "相", "金": "休", "土": "囚", "火": "死"},
    "土": {"土": "旺", "金": "相", "火": "休", "木": "囚", "水": "死"},
}
WANG_XIANG = _WX

MU_KU = {"木": "未", "火": "戌", "金": "丑", "土": "辰", "水": "辰"}
JUE_DI = {"木": "申", "火": "亥", "金": "寅", "土": "巳", "水": "巳"}
JIN_SHEN = {("亥", "子"), ("寅", "卯"), ("巳", "午"), ("申", "酉"),
            ("丑", "辰"), ("辰", "未"), ("未", "戌"), ("戌", "丑")}

# ---------------------------------------------------------------------------
# 卦表
# ---------------------------------------------------------------------------
# 三爻（自下而上为 初、中、上）：1=阳
TRIGRAM_LINES = {"乾": (1, 1, 1), "兑": (1, 1, 0), "离": (1, 0, 1), "震": (1, 0, 0),
                 "巽": (0, 1, 1), "坎": (0, 1, 0), "艮": (0, 0, 1), "坤": (0, 0, 0)}
_TRIGRAM_BY_LINES = {v: k for k, v in TRIGRAM_LINES.items()}

_PALACE_ELEMENT = {"乾": "金", "兑": "金", "离": "火", "震": "木", "巽": "木", "坎": "水", "艮": "土", "坤": "土"}
_SHI_BY_POS = [6, 1, 2, 3, 4, 5, 4, 3]  # 八纯/一世/二世/三世/四世/五世/游魂/归魂 的世爻位

# (宫, 卦名, (上卦, 下卦))，位置序即 _SHI_BY_POS 序号
_HEXAGRAM_TABLE = [
    ("乾", "乾为天", ("乾", "乾")), ("乾", "天风姤", ("乾", "巽")), ("乾", "天山遁", ("乾", "艮")),
    ("乾", "天地否", ("乾", "坤")), ("乾", "风地观", ("巽", "坤")), ("乾", "山地剥", ("艮", "坤")),
    ("乾", "火地晋", ("离", "坤")), ("乾", "火天大有", ("离", "乾")),
    ("兑", "兑为泽", ("兑", "兑")), ("兑", "泽水困", ("兑", "坎")), ("兑", "泽地萃", ("兑", "坤")),
    ("兑", "泽山咸", ("兑", "艮")), ("兑", "水山蹇", ("坎", "艮")), ("兑", "地山谦", ("坤", "艮")),
    ("兑", "雷山小过", ("震", "艮")), ("兑", "雷泽归妹", ("震", "兑")),
    ("离", "离为火", ("离", "离")), ("离", "火山旅", ("离", "艮")), ("离", "火风鼎", ("离", "巽")),
    ("离", "火水未济", ("离", "坎")), ("离", "山水蒙", ("艮", "坎")), ("离", "风水涣", ("巽", "坎")),
    ("离", "天水讼", ("乾", "坎")), ("离", "天火同人", ("乾", "离")),
    ("震", "震为雷", ("震", "震")), ("震", "雷地豫", ("震", "坤")), ("震", "雷水解", ("震", "坎")),
    ("震", "雷风恒", ("震", "巽")), ("震", "地风升", ("坤", "巽")), ("震", "水风井", ("坎", "巽")),
    ("震", "泽风大过", ("兑", "巽")), ("震", "泽雷随", ("兑", "震")),
    ("巽", "巽为风", ("巽", "巽")), ("巽", "风天小畜", ("巽", "乾")), ("巽", "风火家人", ("巽", "离")),
    ("巽", "风雷益", ("巽", "震")), ("巽", "天雷无妄", ("乾", "震")), ("巽", "火雷噬嗑", ("离", "震")),
    ("巽", "山雷颐", ("艮", "震")), ("巽", "山风蛊", ("艮", "巽")),
    ("坎", "坎为水", ("坎", "坎")), ("坎", "水泽节", ("坎", "兑")), ("坎", "水雷屯", ("坎", "震")),
    ("坎", "水火既济", ("坎", "离")), ("坎", "泽火革", ("兑", "离")), ("坎", "雷火丰", ("震", "离")),
    ("坎", "地火明夷", ("坤", "离")), ("坎", "地水师", ("坤", "坎")),
    ("艮", "艮为山", ("艮", "艮")), ("艮", "山火贲", ("艮", "离")), ("艮", "山天大畜", ("艮", "乾")),
    ("艮", "山泽损", ("艮", "兑")), ("艮", "火泽睽", ("离", "兑")), ("艮", "天泽履", ("乾", "兑")),
    ("艮", "风泽中孚", ("巽", "兑")), ("艮", "风山渐", ("巽", "艮")),
    ("坤", "坤为地", ("坤", "坤")), ("坤", "地雷复", ("坤", "震")), ("坤", "地泽临", ("坤", "兑")),
    ("坤", "地天泰", ("坤", "乾")), ("坤", "雷天大壮", ("震", "乾")), ("坤", "泽天夬", ("兑", "乾")),
    ("坤", "水天需", ("坎", "乾")), ("坤", "水地比", ("坎", "坤")),
]

_HEX_BY_NAME = {}
for _idx, (_palace, _name, _tr) in enumerate(_HEXAGRAM_TABLE):
    _HEX_BY_NAME[_name] = {"palace": _palace, "upper": _tr[0], "lower": _tr[1],
                           "pos": _idx % 8, "shi": _SHI_BY_POS[_idx % 8]}
_HEX_BY_TRIGRAMS = {(_h["upper"], _h["lower"]): _name for _name, _h in _HEX_BY_NAME.items()}
_PALACE_PURE = {"乾": "乾为天", "兑": "兑为泽", "离": "离为火", "震": "震为雷",
                "巽": "巽为风", "坎": "坎为水", "艮": "艮为山", "坤": "坤为地"}  # 八纯卦名

# 纳甲：(宫 -> (内卦三爻干支[初二三], 外卦三爻干支[四五上]))
NAJIA = {
    "乾": (["甲子", "甲寅", "甲辰"], ["壬午", "壬申", "壬戌"]),
    "坤": (["乙未", "乙巳", "乙卯"], ["癸丑", "癸亥", "癸酉"]),
    "震": (["庚子", "庚寅", "庚辰"], ["庚午", "庚申", "庚戌"]),
    "巽": (["辛丑", "辛亥", "辛酉"], ["辛未", "辛巳", "辛卯"]),
    "坎": (["戊寅", "戊辰", "戊午"], ["戊申", "戊戌", "戊子"]),
    "离": (["己卯", "己丑", "己亥"], ["己酉", "己未", "己巳"]),
    "艮": (["丙辰", "丙午", "丙申"], ["丙戌", "丙子", "丙寅"]),
    "兑": (["丁巳", "丁卯", "丁丑"], ["丁亥", "丁酉", "丁未"]),
}

LIU_SHEN = ["青龙", "朱雀", "勾陈", "螣蛇", "白虎", "玄武"]
LIU_SHEN_START = {"甲": 0, "乙": 0, "丙": 1, "丁": 1, "戊": 2, "己": 3, "庚": 4, "辛": 4, "壬": 5, "癸": 5}

# ---------------------------------------------------------------------------
# 奇门表
# ---------------------------------------------------------------------------
QM_JU_YANG = {  # 冬至..芒种（阳遁）(上,中,下)
    "冬至": (1, 7, 4), "小寒": (2, 8, 5), "大寒": (3, 9, 6), "立春": (8, 5, 2),
    "雨水": (9, 6, 3), "惊蛰": (1, 7, 4), "春分": (3, 9, 6), "清明": (4, 1, 7),
    "谷雨": (5, 2, 8), "立夏": (4, 1, 7), "小满": (5, 2, 8), "芒种": (6, 3, 9),
}
QM_JU_YIN = {  # 夏至..大雪（阴遁）
    "夏至": (9, 3, 6), "小暑": (8, 2, 5), "大暑": (7, 1, 4), "立秋": (2, 5, 8),
    "处暑": (1, 4, 7), "白露": (9, 3, 6), "秋分": (7, 1, 4), "寒露": (6, 9, 3),
    "霜降": (5, 8, 2), "立冬": (6, 9, 3), "小雪": (5, 8, 2), "大雪": (4, 7, 1),
}
STAR_HOME = {1: "天蓬", 2: "天芮", 3: "天冲", 4: "天辅", 5: "天禽", 6: "天心", 7: "天柱", 8: "天任", 9: "天英"}
DOOR_HOME = {1: "休门", 2: "死门", 3: "伤门", 4: "杜门", 5: "死门", 6: "开门", 7: "惊门", 8: "生门", 9: "景门"}
GODS_YANG = ["值符", "螣蛇", "太阴", "六合", "勾陈", "朱雀", "九地", "九天"]
GODS_YIN = ["值符", "螣蛇", "太阴", "六合", "白虎", "玄武", "九地", "九天"]
QM_RING = ["坎", "艮", "震", "巽", "离", "坤", "兑", "乾"]            # 八宫转盘环（阳顺）
QM_STAR_RING = ["天蓬", "天任", "天冲", "天辅", "天英", "天禽", "天柱", "天心"]
QM_DOOR_RING = ["休门", "生门", "伤门", "杜门", "景门", "死门", "惊门", "开门"]
PALACE_NAME = {1: "坎", 2: "坤", 3: "震", 4: "巽", 5: "中", 6: "乾", 7: "兑", 8: "艮", 9: "离"}
NAME_PALACE = {v: k for k, v in PALACE_NAME.items()}

MA_XING = {"申": "寅", "子": "寅", "辰": "寅",
           "寅": "申", "午": "申", "戌": "申",
           "巳": "亥", "酉": "亥", "丑": "亥",
           "亥": "巳", "卯": "巳", "未": "巳"}

# 地支方位宫（驿马落宫用）：子坎1 丑艮8 寅艮8 卯震3 辰巽4 巳巽4 午离9 未坤2 申坤2 酉兑7 戌乾6 亥乾6
BRANCH_PALACE = {"子": 1, "丑": 8, "寅": 8, "卯": 3, "辰": 4, "巳": 4,
                 "午": 9, "未": 2, "申": 2, "酉": 7, "戌": 6, "亥": 6}

DUN_GAN = {0: "戊", 1: "己", 2: "庚", 3: "辛", 4: "壬", 5: "癸"}

LOCKED_NOTE = "传统数术为文化/复盘辅助视角，不构成对投放效果、收益或审核结果的预测或保证；请以实际投放数据与平台规则为准。"

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _gz_index(gan, zhi):
    """60 甲子循环序号。"""
    gi, zi = STEMS.index(gan), BRANCHES.index(zhi)
    k = ((gi - zi) % 12) // 2
    return 10 * k + gi


def _xun_of(gan, zhi):
    """干支 -> (旬首名, 旬序号 0..5)。旬首支 = (支序 - 干序) % 12。"""
    gi, zi = STEMS.index(gan), BRANCHES.index(zhi)
    xun_idx = ((gi - zi) % 12) // 2
    return "甲" + BRANCHES[(zi - gi) % 12], xun_idx


def _new_list(lst, item):
    """从 item 处循环旋转列表。"""
    i = lst.index(item)
    return lst[i:] + lst[:i]


def _fmt_iso(dt_aware):
    """ISO 8601 +08:00（冒号时区，契约 §1 ISO+08:00）。"""
    s = dt_aware.strftime("%Y-%m-%dT%H:%M:%S%z")
    return s[:-2] + ":" + s[-2:] if len(s) > 20 else s


def _elem_of_branch(branch):
    return BRANCH_ELEMENT[branch]

# ---------------------------------------------------------------------------
# 时间解析（纯数字构造，避免时区坑）
# ---------------------------------------------------------------------------
try:  # Python 3.9+ 标准库
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

_TZ_CACHE = {"Asia/Shanghai": _dt.timezone(_dt.timedelta(hours=8))}


def _get_tz(tz_name):
    if tz_name in _TZ_CACHE:
        return _TZ_CACHE[tz_name]
    if ZoneInfo is not None:
        tz = ZoneInfo(tz_name)
        _TZ_CACHE[tz_name] = tz
        return tz
    raise DivinationError("out_of_range", "不支持的时区: %s" % tz_name)


_DT_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?"
                    r"(Z|[+-]\d{2}:?\d{2})?\s*$")


def _resolve_datetime(value, tz_name, field="local_datetime"):
    """解析为 target-tz 的 aware datetime（None → 服务器当前东八区时间）。"""
    tz = _get_tz(tz_name)
    if value is None:
        return _dt.datetime.now(tz).replace(microsecond=0)
    if not isinstance(value, str):
        raise DivinationError("bad_datetime", "%s 必须是字符串" % field)
    m = _DT_RE.match(value)
    if not m:
        raise DivinationError("bad_datetime",
                              "%s 无法解析，应为 YYYY-MM-DD HH:MM 或 ISO 格式: %r" % (field, value))
    y, mo, d, h, mi, s, off = m.groups()
    h = int(h or 12)
    mi = int(mi or 0)
    s = int(s or 0)
    try:
        naive = _dt.datetime(int(y), int(mo), int(d), h, mi, s)
    except ValueError:
        raise DivinationError("bad_datetime", "%s 不是合法日期时间: %r" % (field, value))
    if off:
        if off == "Z":
            aware = naive.replace(tzinfo=_dt.timezone.utc)
        else:
            sign = 1 if off[0] == "+" else -1
            hh = int(off[1:3])
            mm = int(off[4:6]) if len(off) >= 6 else 0
            aware = naive.replace(tzinfo=_dt.timezone(sign * _dt.timedelta(hours=hh, minutes=mm)))
        aware = aware.astimezone(tz)
    else:
        aware = naive.replace(tzinfo=tz)
    if not (MIN_YEAR <= aware.year <= MAX_YEAR):
        raise DivinationError("out_of_range", "仅支持 %d–%d 年" % (MIN_YEAR, MAX_YEAR))
    return aware.replace(microsecond=0)


def _effective_date(dt_aware):
    """23:00 子初换日。"""
    d = dt_aware.date()
    if dt_aware.hour >= 23:
        d = d + _dt.timedelta(days=1)
    return d


def _solar_ymd_hms(dt_aware):
    return Solar.fromYmdHms(dt_aware.year, dt_aware.month, dt_aware.day,
                            dt_aware.hour, dt_aware.minute, dt_aware.second).getLunar()


def _lunar_midnight(effective_date):
    return Solar.fromYmd(effective_date.year, effective_date.month, effective_date.day).getLunar()

# ---------------------------------------------------------------------------
# 日历层
# ---------------------------------------------------------------------------
_JIEQI_TO_MONTH_BRANCH = {
    "立春": "寅", "惊蛰": "卯", "清明": "辰", "立夏": "巳", "芒种": "午", "小暑": "未",
    "立秋": "申", "白露": "酉", "寒露": "戌", "立冬": "亥", "大雪": "子", "小寒": "丑",
}
_JIEQI_NAMES = set(_JIEQI_TO_MONTH_BRANCH) | {"冬至", "夏至"}
# lunar-python 1.5.0 getJieQiTable 的英文键（跨年上下文）→ 中文名
_EN_JIEQI = {"DA_XUE": "大雪", "DONG_ZHI": "冬至", "XIAO_HAN": "小寒", "DA_HAN": "大寒",
             "LI_CHUN": "立春", "YU_SHUI": "雨水", "JING_ZHE": "惊蛰"}
_JIEQI_ALL = _JIEQI_NAMES | set(_EN_JIEQI.values())


def _jieqi_prev_next(asked_lunar, dt_aware):
    """遍历 getJieQiTable（value 为 Solar；中文键 + 英文键做跨年上下文），返回
    (上/当前节气名, 下一节气名, prev_time, next_time, 月建支)。
    交节同秒记为新节气；月建取最后一个"节"（寅=立春→惊蛰…，中气不算）。"""
    table = asked_lunar.getJieQiTable()
    rows = []
    for k, v in table.items():
        key = str(k)
        name = _EN_JIEQI.get(key, key)
        if name not in _JIEQI_ALL:
            continue
        try:
            sol = v.getSolar() if hasattr(v, "getSolar") else v
            ts = _dt.datetime(sol.getYear(), sol.getMonth(), sol.getDay(),
                              sol.getHour(), sol.getMinute(), sol.getSecond(),
                              tzinfo=_get_tz(DEFAULT_TZ))
        except Exception:
            continue
        rows.append((name, ts))
    if not rows:
        raise DivinationError("bad_datetime", "lunar_python 节气表为空")
    asked = _dt.datetime(dt_aware.year, dt_aware.month, dt_aware.day,
                         dt_aware.hour, dt_aware.minute, dt_aware.second,
                         tzinfo=_get_tz(DEFAULT_TZ))
    rows.sort(key=lambda r: r[1])
    prev_name, prev_ts, next_name, next_ts, month_branch = None, None, None, None, None
    for name, ts in rows:
        if ts <= asked:
            prev_name, prev_ts = name, ts
            if name in _JIEQI_TO_MONTH_BRANCH:
                month_branch = _JIEQI_TO_MONTH_BRANCH[name]
        elif next_name is None:
            next_name, next_ts = name, ts
    if prev_name is None or next_name is None or month_branch is None:
        raise DivinationError("bad_datetime", "节气数据不完整")
    return prev_name, next_name, prev_ts, next_ts, month_branch


def build_calendar(dt_aware, effective_date):
    """六爻/奇门共用日历（含节气/建除/旬空；奇门另取精简视图）。"""
    asked = _solar_ymd_hms(dt_aware)
    day_lunar = _lunar_midnight(effective_date)

    hour_pillar = asked.getTimeInGanZhi()
    prev_j, next_j, prev_t, next_t, month_branch = _jieqi_prev_next(asked, dt_aware)

    day_pillar = day_lunar.getDayInGanZhiExact()
    day_gan, day_zhi = day_pillar[0], day_pillar[1]
    _, xun_idx = _xun_of(day_gan, day_zhi)
    hour_xun_kong = list(XUN_KONG[_xun_of(hour_pillar[0], hour_pillar[1])[1]])

    return {
        "asked_at": _fmt_iso(dt_aware),
        "effective_date": effective_date.isoformat(),
        "year_pillar": asked.getYearInGanZhiExact(),
        "month_pillar": asked.getMonthInGanZhiExact(),
        "day_pillar": day_pillar,
        "hour_pillar": hour_pillar,
        "month_branch": month_branch,
        "day_branch": day_zhi,
        "day_stem": day_gan,
        "lunar_date": "%s年%s%s" % (asked.getYearInGanZhi(), asked.getMonthInChinese(), asked.getDayInChinese()),
        "zhixing": day_lunar.getZhiXing(),
        "day_xun_kong": list(XUN_KONG[xun_idx]),
        "hour_xun_kong": hour_xun_kong,
        "prev_jieqi": {"name": prev_j, "time": _fmt_iso(prev_t)},
        "next_jieqi": {"name": next_j, "time": _fmt_iso(next_t)},
        "current_jieqi": {"name": prev_j, "time": _fmt_iso(prev_t)},
    }


def build_qimen_calendar(cal):
    """奇门精简日历（契约 §3.4 草案格式）。"""
    return {
        "year_pillar": cal["year_pillar"],
        "month_pillar": cal["month_pillar"],
        "day_pillar": cal["day_pillar"],
        "hour_pillar": cal["hour_pillar"],
        "jieqi": cal["current_jieqi"]["name"],
        "jingqi_time": cal["current_jieqi"]["time"],
    }

# ---------------------------------------------------------------------------
# 起卦 / 输入归一化
# ---------------------------------------------------------------------------
def cast_lines(count=1, rng=None):
    """契约 §1：每爻三次独立 CSPRNG。返回 [{position, coins, backs, four}]（position 1..count）。"""
    if rng is None:
        rng = secrets.randbelow
    if not callable(rng):
        raise DivinationError("bad_request", "rng 必须是可调用对象")
    if not isinstance(count, int) or count < 1 or count > 100:
        raise DivinationError("bad_request", "count 必须为 1..100 的整数")
    out = []
    for pos in range(1, count + 1):
        coins = [rng(2), rng(2), rng(2)]
        backs = sum(coins)
        out.append({"position": pos, "coins": coins, "backs": backs, "four": 6 + backs})
    return out


_FOUR_META = {6: (0, True, "老阴"), 7: (1, False, "少阳"), 8: (0, False, "少阴"), 9: (1, True, "老阳")}


def _normalize_lines(lines):
    """校验六爻输入（初→上）；每条允许 coins[3个0/1] 或 four(6-9)，两者都有须一致。"""
    if not isinstance(lines, (list, tuple)) or len(lines) != 6:
        raise DivinationError("invalid_lines", "六爻需恰 6 条（初爻→上爻）")
    out = []
    for i, raw in enumerate(lines):
        if not isinstance(raw, dict):
            raise DivinationError("invalid_lines", "第 %d 爻必须是对象" % (i + 1))
        pos = i + 1
        coins, four = raw.get("coins"), raw.get("four")
        if coins is not None:
            if (not isinstance(coins, (list, tuple)) or len(coins) != 3
                    or any(c not in (0, 1) for c in coins)):
                raise DivinationError("invalid_lines", "第 %d 爻 coins 必须为 3 个 0/1" % pos)
            coins = [int(c) for c in coins]
            backs = sum(coins)
            if four is not None and four != 6 + backs:
                raise DivinationError("invalid_lines", "第 %d 爻 coins 与 four 不一致" % pos)
            four = 6 + backs
        elif four is not None:
            if four not in (6, 7, 8, 9):
                raise DivinationError("invalid_lines", "第 %d 爻 four 必须为 6/7/8/9" % pos)
            backs = four - 6
            coins = None
        else:
            raise DivinationError("invalid_lines", "第 %d 爻缺少 coins 或 four" % pos)
        out.append({"position": pos, "coins": coins, "backs": backs, "four": four})
    return out


def _pair_consistency(lines):
    """coins 缺失（仅 four 模式）时用于展示；不影响计算。"""
    return lines

# ---------------------------------------------------------------------------
# 六爻
# ---------------------------------------------------------------------------
# 保守自动归类（底稿 v1）：预算/出价/消耗/团队/无法归类 → 不自动取，只出盘面不出倾向
_QUESTION_TYPE_KEYWORDS = {
    "roi": ["收益", "roi", "回本", "盈利", "利润", "投产比", "产出比", "赚", "亏"],
    "scale": ["起量", "跑量", "放量", "流量", "转化", "成交", "出单", "单量"],
    "asset": ["素材", "内容", "展现", "资质", "认证", "开户"],
    "review": ["复盘", "策略", "审核", "违规", "封户", "限流", "处罚"],
    "competition": ["竞争", "抢量", "对手", "同行", "竞价"],
}
_QUESTION_PRIORITY = ["review", "roi", "asset", "competition", "scale"]
ROLE_LABEL = {"wife_cai": "妻财", "zi_sun": "子孙", "fu_mu": "父母", "shi": "世爻"}
QUESTION_ROLE = {"roi": "wife_cai", "scale": "zi_sun", "asset": "fu_mu", "review": "shi", "competition": "shi"}


def _classify_question(question):
    q = (question or "").lower()
    hits = []
    for t, kws in _QUESTION_TYPE_KEYWORDS.items():
        if any(kw in q for kw in kws):
            hits.append(t)
    for t in _QUESTION_PRIORITY:
        if t in hits:
            return t, hits
    return None, hits


def _trigram_of(bottom_to_top3):
    return _TRIGRAM_BY_LINES[tuple(int(p) for p in bottom_to_top3)]


def _najia_line(trigram, idx):
    """纳甲：以卦本身的上/下卦取干支（idx 0-5，下卦取内、上卦取外）。"""
    inner, outer = NAJIA[trigram]
    return (inner + outer)[idx]


def _wang_xiang_state(month_element, element):
    return WANG_XIANG[month_element][element]


class LiuYaoEngine:
    """六爻盘面 + 倾向（确定性、可单测）。"""

    def __init__(self, question, lines, created_at):
        q = question.strip() if isinstance(question, str) else ""
        if not q:
            raise DivinationError("bad_request", "question 不能为空")
        if len(q) > 300:
            raise DivinationError("bad_request", "question 过长（≤300 字）")
        self.question = q
        self.lines = _normalize_lines(lines)
        self.created_at = created_at
        self.effective_date = _effective_date(created_at)
        self.cal = build_calendar(created_at, self.effective_date)
        self.qtype, self.hits = _classify_question(q)

    # ---- 本卦 ----
    def _ben_gua(self):
        pol = [1 if l["four"] in (7, 9) else 0 for l in self.lines]
        lower = _trigram_of((pol[0], pol[1], pol[2]))
        upper = _trigram_of((pol[3], pol[4], pol[5]))
        name = _HEX_BY_TRIGRAMS[(upper, lower)]
        meta = _HEX_BY_NAME[name]
        return pol, lower, upper, name, meta

    def _ben_lines(self, pol, meta, lower, upper):
        cal = self.cal
        month_b, day_z = cal["month_branch"], cal["day_branch"]
        shi, ying = meta["shi"] - 1, meta["shi"] + 2
        if ying > 5:
            ying -= 6
        lines = []
        for i in range(6):
            gz = _najia_line(lower if i < 3 else upper, i)
            stem, branch = gz[0], gz[1]
            four = self.lines[i]["four"]
            moving = four in (6, 9)
            element = BRANCH_ELEMENT[branch]
            state = _wang_xiang_state(_elem_of_branch(month_b), element)
            dirt = {
                "index": i, "position": i + 1,
                "polarity": _FOUR_META[four][0], "value": four, "moving": moving,
                "branch": branch, "stem": stem, "element": element,
                "relative": liuqin_of(_PALACE_ELEMENT[meta["palace"]], element),
                "six_spirit": LIU_SHEN[(LIU_SHEN_START[cal["day_stem"]] + i) % 6],
                "is_shi": i == shi, "is_ying": i == ying,
                "xunkong": branch in cal["day_xun_kong"],
                "month_po": CHONG[branch] == month_b,
                "month_he": HE6.get(branch) == month_b,
                "day_chong": CHONG[branch] == day_z,
                "day_he": HE6.get(branch) == day_z,
                "state": state,
            }
            # 暗动/日破：旺相静爻逢日冲=暗动；休囚静爻逢日冲=日破（v1 仅标注不计分）
            if not moving and dirt["day_chong"] and state in ("旺", "相"):
                dirt["an_dong"] = True
                dirt["ri_po"] = False
            else:
                dirt["an_dong"] = False
                dirt["ri_po"] = bool(not moving and dirt["day_chong"] and state in ("休", "囚", "死"))
            lines.append(dirt)
        return lines

    def _six_chong_he(self, ben_lines):
        pairs = [(0, 3), (1, 4), (2, 5)]
        chong = all(CHONG[ben_lines[a]["branch"]] == ben_lines[b]["branch"] for a, b in pairs)
        he = all(HE6.get(ben_lines[a]["branch"]) == ben_lines[b]["branch"] for a, b in pairs)
        return chong, he

    # ---- 变卦 ----
    def _bian_gua(self, pol, ben_lines, meta):
        cal = self.cal
        bian_pol = []
        for i, p in enumerate(pol):
            moving = self.lines[i]["four"] in (6, 9)
            bian_pol.append(1 - p if moving else p)
        lower = _trigram_of((bian_pol[0], bian_pol[1], bian_pol[2]))
        upper = _trigram_of((bian_pol[3], bian_pol[4], bian_pol[5]))
        name = _HEX_BY_TRIGRAMS[(upper, lower)]
        bmeta = _HEX_BY_NAME[name]
        house_el = _PALACE_ELEMENT[meta["palace"]]
        month_b = cal["month_branch"]
        lines = []
        for i in range(6):
            moving = self.lines[i]["four"] in (6, 9)
            gz = _najia_line(lower if i < 3 else upper, i)
            stem, branch = gz[0], gz[1]
            element = BRANCH_ELEMENT[branch]
            d = {
                "index": i, "position": i + 1,
                "polarity": bian_pol[i],
                "branch": branch, "stem": stem, "element": element,
                "relative": liuqin_of(house_el, element),
                "from_moving": moving,
            }
            if moving:
                ob = ben_lines[i]
                bi = bian_pol[i]
                hang = ELEMENT_SHENG[element]
                hui_tou = "sheng" if hang == ob["element"] else ("ke" if ELEMENT_KE[element] == ob["element"] else "none")
                d["hui_tou"] = hui_tou
                d["hua_jin"] = (ob["branch"], branch) in JIN_SHEN
                d["hua_tui"] = (branch, ob["branch"]) in JIN_SHEN
                d["hua_kong"] = branch in cal["day_xun_kong"]
                d["hua_po"] = CHONG[branch] == month_b
                d["hua_mu"] = branch == MU_KU[element]
                d["hua_jue"] = branch == JUE_DI[element]
            else:
                d["hui_tou"] = "none"
                d["hua_jin"] = False
                d["hua_tui"] = False
                d["hua_kong"] = False
                d["hua_po"] = False
                d["hua_mu"] = False
                d["hua_jue"] = False
            lines.append(d)
        return name, bmeta, lines

    # ---- 用神 ----
    def _find_yong_shen(self, ben_lines, meta):
        qtype = self.qtype
        if qtype is None:
            return None
        role = QUESTION_ROLE[qtype]
        need = ROLE_LABEL[role]

        def cand(i):
            ln = ben_lines[i]
            state = ln["state"]
            lin = (ln["branch"] in (self.cal["month_branch"], self.cal["day_branch"])
                   or ELEMENT_SHENG[_elem_of_branch(self.cal["month_branch"])] == ln["element"]
                   or ELEMENT_SHENG[_elem_of_branch(self.cal["day_branch"])] == ln["element"])
            return {
                "moving": ln["moving"],
                "lin": lin,
                "wang": state in ("旺", "相"),
                "ok": not (ln["xunkong"] or ln["month_po"] or ln["day_chong"] or ln["ri_po"]),
            }

        cands = [i for i, ln in enumerate(ben_lines) if ln["relative"] == need]
        # review/competition：用神即世爻（应爻为对手/当局者角度）
        if role == "shi" and meta["shi"]:
            cands = [meta["shi"] - 1]
        base = {"question_type": qtype, "role": role, "role_label": need,
                "yuan_shen_relative": YUAN_JI_CHOU[need][0],
                "ji_shen_relative": YUAN_JI_CHOU[need][1],
                "chou_shen_relative": YUAN_JI_CHOU[need][2]}
        if cands:
            picked = max(cands, key=lambda i: (1 if cand(i)["moving"] else 0,
                                               1 if cand(i)["lin"] else 0,
                                               1 if cand(i)["wang"] else 0,
                                               1 if cand(i)["ok"] else 0,
                                               -i))
            return dict(base, primary_line=picked, candidate_lines=sorted(cands),
                        hidden=False, flying_line=None, flying_line_meta=None)
        # 伏神：本宫八纯卦中同六亲之爻（立于本卦同位爻=飞爻之下）
        pure_name = _PALACE_PURE[meta["palace"]]
        pmeta = _HEX_BY_NAME[pure_name]
        fu = None
        for i in range(6):
            gz = _najia_line(pmeta["palace"], i)
            stem = gz[0]
            branch = gz[1]
            element = BRANCH_ELEMENT[branch]
            if liuqin_of(_PALACE_ELEMENT[pmeta["palace"]], element) == need:
                fu = {"stem": stem, "branch": branch, "element": element,
                      "palace": pmeta["palace"], "fu_index": i}
                break
        return dict(base, primary_line=None, candidate_lines=[], hidden=True,
                    flying_line=fu["fu_index"] if fu else None, flying_line_meta=fu)

    # ---- 倾向评分（LY-1.0.0 §5.2）----
    def _score(self, ben_lines, bian_lines, meta, yong_shen):
        cal = self.cal
        month_b, day_z = cal["month_branch"], cal["day_branch"]
        month_el = _elem_of_branch(month_b)
        day_el = _elem_of_branch(day_z)
        qtype = yong_shen["question_type"] if yong_shen else None
        # 未归类问法（预算/消耗/出价/无法归类）不出倾向：返回中性壳
        if qtype is None:
            return {"tier": "中性", "score": 0, "score_capped": 0, "ruleset": LY_RULES_VERSION,
                    "evidence": [], "uncertainties": [
                        "问题未被规则自动归类（预算/消耗/出价/其它），本版本只出盘面不出倾向；"
                        "请补充用神口径后重算。"]}

        score = 0
        evidence = []
        unc = []
        capped = 0
        cat = {}

        def in_cat(c):
            if c == "score_d":
                return qtype is not None
            if c == "score_c" or c == "score_f":
                return qtype in ("roi", "scale", "asset")
            if c == "score_g":
                return qtype == "review"
            if c == "score_h":
                return qtype == "competition"
            return qtype is not None

        cap_limits = {"score_a": 3, "score_b": 1, "score_c": 3, "score_d": 2,
                      "score_e": 2, "score_f": 1, "score_g": 3, "score_h": 3}
        cap_lows = {"score_a": -3, "score_b": -2, "score_c": -3, "score_d": -3,
                    "score_e": -2, "score_f": -2, "score_g": -3, "score_h": -3}

        def ev(c, rule_id, target, delta, text):
            nonlocal score, capped
            if not in_cat(c) or delta == 0:
                return
            score += delta  # 原始（未封顶）累加
            cur = cat.get(c, 0)
            nxt = cur + delta
            lim, low = cap_limits[c], cap_lows[c]
            if nxt > lim:
                delta -= nxt - lim
            elif nxt < low:
                delta += low - nxt
            if delta == 0:
                return
            cat[c] = cat.get(c, 0) + delta
            capped += delta  # 按类封顶后的累加
            evidence.append({"id": "E%d" % (len(evidence) + 1), "rule_id": rule_id,
                             "category": c, "target_line": target, "delta": delta,
                             "polarity": "positive" if delta > 0 else "negative",
                             "text": text, "source": LY_RULES_VERSION})

        def sheng(a, b):
            return ELEMENT_SHENG[a] == b

        def ke(a, b):
            return ELEMENT_KE[a] == b

        def target_line():
            if yong_shen["hidden"]:
                return None
            return yong_shen["primary_line"]

        primary = target_line()
        tp = ben_lines[primary] if primary is not None else None
        shi = meta["shi"] - 1
        ying = meta["shi"] + 2
        if ying > 5:
            ying -= 6
        shi_ln, ying_ln = ben_lines[shi], ben_lines[ying]

        if tp is not None:
            # A 用神/世爻自身
            st = tp["state"]
            ev("score_a", "A1", primary, {"旺": 2, "相": 1, "休": 0, "囚": -1, "死": -2}[st],
               "用神%s，月令%s" % (yong_shen["role_label"], st))
            day_ok = (tp["branch"] == day_z or HE6.get(tp["branch"]) == day_z or sheng(day_el, tp["element"]))
            day_ok = day_ok or sheng(day_el, tp["element"])
            if day_ok:
                ev("score_a", "A2", primary, 1, "用神临日建/日合/日生（日类合计按 +1 计）")
            if HE6.get(tp["branch"]) == month_b:
                ev("score_a", "A3", primary, 1, "用神月合")
            if ke(day_el, tp["element"]):
                ev("score_a", "A4", primary, -1, "用神被日辰所克")
            if tp["month_po"]:
                ev("score_a", "A5", primary, -2, "用神月破")
            # B 空破
            if tp["xunkong"]:
                if tp["day_chong"]:
                    ev("score_b", "B1", primary, 1, "用神旬空逢日冲（冲空则实／出空）")
                elif tp["moving"] or tp["state"] in ("旺", "相"):
                    ev("score_b", "B2", primary, -1, "用神旬空（假空，待出空）")
                else:
                    ev("score_b", "B3", primary, -2, "用神旬空且休囚（真空）")
            # D 用神动变
            if tp["moving"]:
                ev("score_d", "D1", primary, 1, "用神发动")
                bd = bian_lines[primary]
                if bd["hui_tou"] == "sheng":
                    ev("score_d", "D2", primary, 1, "用神化回头生")
                elif bd["hui_tou"] == "ke":
                    ev("score_d", "D3", primary, -2, "用神化回头克")
                if bd["hua_jin"]:
                    ev("score_d", "D4", primary, 1, "用神化进神")
                if bd["hua_tui"]:
                    ev("score_d", "D5", primary, -1, "用神化退神")
                if bd["hua_kong"] or bd["hua_po"] or bd["hua_mu"] or bd["hua_jue"]:
                    ev("score_d", "D6", primary, -1, "用神化空/破/墓/绝")

        # C 元神/忌神/仇神（仅 roi/scale/asset，非伏藏）
        if qtype in ("roi", "scale", "asset") and not yong_shen["hidden"]:
            def rel_lines(r):
                return [i for i, ln in enumerate(ben_lines) if ln["relative"] == r]

            for i in rel_lines(yong_shen["yuan_shen_relative"]):
                ln = ben_lines[i]
                if ln["moving"]:
                    ev("score_c", "C1", i, 2, "元神发动生用")
                elif ln["state"] in ("旺", "相"):
                    ev("score_c", "C2", i, 1, "元神旺相静")
                if ln["xunkong"] or ln["month_po"]:
                    ev("score_c", "C7", i, -1, "元神空破")
                if ln["moving"] and bian_lines[i]["hui_tou"] == "ke":
                    ev("score_c", "C8", i, -1, "元神动化回头克")
            for i in rel_lines(yong_shen["ji_shen_relative"]):
                ln = ben_lines[i]
                if ln["moving"]:
                    ev("score_c", "C3", i, -2, "忌神发动克用")
                elif ln["state"] in ("旺", "相"):
                    ev("score_c", "C4", i, -1, "忌神旺相静")
                if ln["xunkong"] or ln["month_po"]:
                    ev("score_c", "C5", i, 1, "忌神空破（受制）")
                if ln["moving"] and bian_lines[i]["hui_tou"] == "ke":
                    ev("score_c", "C6", i, 1, "忌神动化回头克（受制）")
                if ln["moving"] and bian_lines[i]["hui_tou"] == "sheng":
                    ev("score_d", "D7", i, -1, "忌神动化回头生")
            for i in rel_lines(yong_shen["chou_shen_relative"]):
                ln = ben_lines[i]
                if ln["moving"]:
                    ev("score_c", "C9", i, -1, "仇神发动")
                elif ln["state"] in ("旺", "相"):
                    ev("score_c", "C10", i, -1, "仇神旺相静")

        # E 世应
        if qtype is not None:
            if qtype in ("roi", "scale", "asset") and primary is not None and primary == shi:
                ev("score_e", "E1", shi, 1, "用神持世")
            if (sheng(day_el, shi_ln["element"]) or sheng(month_el, shi_ln["element"])
                    or shi_ln["branch"] in (day_z, month_b)):
                ev("score_e", "E2", shi, 1, "世爻得日月生扶（或临日月建）")
            if shi_ln["xunkong"] or shi_ln["month_po"]:
                ev("score_e", "E3", shi, -1, "世爻空破")
            if shi_ln["moving"] and bian_lines[shi]["hui_tou"] == "ke":
                ev("score_e", "E4", shi, -1, "世爻动化回头克")
            if sheng(ying_ln["element"], shi_ln["element"]):
                ev("score_e", "E5", ying, 1, "应爻生世")
            if HE6.get(ying_ln["branch"]) == shi_ln["branch"]:
                ev("score_e", "E6", ying, 1, "世应六合")
            if ke(ying_ln["element"], shi_ln["element"]):
                ev("score_e", "E7", ying, -1, "应爻克世")
            if CHONG[ying_ln["branch"]] == shi_ln["branch"]:
                ev("score_e", "E8", ying, -1, "世应相冲")
            if qtype in ("roi", "scale", "asset"):
                for i, ln in enumerate(ben_lines):
                    if i == primary or not ln["moving"]:
                        continue
                    if sheng(ln["element"], shi_ln["element"]):
                        ev("score_e", "E9", i, 1, "动爻生世")
                    elif ke(ln["element"], shi_ln["element"]):
                        ev("score_e", "E10", i, -1, "动爻克世")

        # F 用神伏藏（T1-T3 用神不现）
        if qtype in ("roi", "scale", "asset") and yong_shen["hidden"]:
            ev("score_f", "F1", None, -1, "用神不现，取伏神（基线）")
            fu = yong_shen["flying_line_meta"]
            fly_i = yong_shen["flying_line"]
            fu_elem = fu["element"] if fu else None
            fu_branch = fu["branch"] if fu else None
            if fu_elem is not None and isinstance(fly_i, int) and 0 <= fly_i < 6:
                # 飞爻 = 本卦同位爻
                fo = ben_lines[fly_i]["element"]
                if ELEMENT_SHENG[fo] == fu_elem:
                    ev("score_f", "F2", fly_i, 1, "飞神生伏")
                elif ELEMENT_KE[fo] == fu_elem:
                    ev("score_f", "F3", fly_i, -1, "飞神克伏")
            if fu_branch in cal["day_xun_kong"] or CHONG.get(fu_branch) == month_b:
                ev("score_f", "F4", None, -1, "伏神空破")

        # G review 特殊
        if qtype == "review":
            for i, ln in enumerate(ben_lines):
                r = ln["relative"]
                if r == "官鬼":
                    if i == shi:
                        ev("score_g", "G1", i, -2, "官鬼持世（风险压力）")
                    if ln["moving"] and ke(ln["element"], shi_ln["element"]):
                        ev("score_g", "G2", i, -2, "官鬼发动克世")
                    elif ln["state"] in ("旺", "相") and i != shi:
                        ev("score_g", "G3", i, -1, "官鬼旺相静")
                elif r == "子孙":
                    if i == shi:
                        ev("score_g", "G4", i, 2, "子孙持世（解忧）")
                    if ln["moving"] and (sheng(ln["element"], shi_ln["element"]) or
                                         any(ke(ln["element"], o["element"]) for o in ben_lines
                                             if o["relative"] == "官鬼" and o["moving"])):
                        ev("score_g", "G5", i, 2, "子孙发动生世/克官鬼")
                    elif ln["state"] in ("旺", "相"):
                        ev("score_g", "G6", i, 1, "子孙旺相静")

        # H competition 特殊
        if qtype == "competition":
            if ke(ying_ln["element"], shi_ln["element"]):
                ev("score_h", "H1", ying, -2, "应克世（对手强势）")
            elif sheng(shi_ln["element"], ying_ln["element"]):
                ev("score_h", "H2", shi, 1, "世克应")
            if sheng(ying_ln["element"], shi_ln["element"]):
                ev("score_h", "H3", ying, 1, "应生世")
            elif sheng(shi_ln["element"], ying_ln["element"]):
                ev("score_h", "H4", shi, -1, "世生应（泄力）")
            if HE6.get(ying_ln["branch"]) == shi_ln["branch"]:
                ev("score_h", "H5", ying, 1, "世应六合")
            elif CHONG[ying_ln["branch"]] == shi_ln["branch"]:
                ev("score_h", "H6", ying, -1, "世应相冲")
            for i, ln in enumerate(ben_lines):
                if ln["relative"] == "兄弟":
                    if ln["moving"]:
                        ev("score_h", "H7", i, -2, "兄弟爻发动（分流/竞争消耗）")
                    elif ln["state"] in ("旺", "相"):
                        ev("score_h", "H8", i, -1, "兄弟旺相静")
                    if ln["xunkong"] or ln["month_po"]:
                        ev("score_h", "H9", i, 1, "兄弟空破（受制）")
                elif ln["relative"] == "官鬼":
                    if ln["moving"]:
                        ev("score_h", "H10", i, -1, "官鬼发动")
                    elif ln["state"] in ("旺", "相"):
                        ev("score_h", "H11", i, -1, "官鬼旺相静")

        # 三档分级
        if qtype is None:
            tier, label = "中性", "中性"
            unc.append("未识别问事类型（预算/消耗/出价等暂不自动归类），仅出盘面、未自动判倾向；请在问题中说明问事类型（收益/起量/素材/审核/竞争）。")
        elif capped >= 3:
            tier, label = "偏有利", "偏有利"
        elif capped <= -3:
            tier, label = "需重点准备", "需重点准备"
        else:
            tier, label = "中性", "中性"
        if qtype is not None:
            unc.append("倾向为规则化盘面参考，不是概率或承诺；若总分接近阈值，证据接近中性，仍以实际投放数据为准。")
            if qtype is not None and len(self.hits) > 1:
                unc.append("问题同时命中多个问事类型（%s），按优先级取 %s；如与实际意图不符，请在问题中明确问事类型。" %
                           ("、".join(self.hits), qtype))
        return {"tier": tier, "score": score, "score_capped": capped, "ruleset": LY_RULES_VERSION,
                "evidence": evidence, "uncertainties": unc}


_CN_NUM = "一二三四五六七八九"


def _ju_name(dun, number, yuan_label):
    """局名（契约 golden 中文数字，如 阳遁四局下元）。"""
    return "%s%s局%s" % ("阳遁" if dun == "yang" else "阴遁",
                         _CN_NUM[number - 1], yuan_label)


# ---------------------------------------------------------------------------
# 奇门（时家转盘·拆补法）
# ---------------------------------------------------------------------------
class QimenEngine:
    """按契约 §3 与 golden 复现（已与 kinqimen 0.0.6.6 拆补盘交叉核对）。"""

    def __init__(self, question, dt_aware):
        q = question.strip() if isinstance(question, str) else ""
        if not q:
            raise DivinationError("bad_request", "question 不能为空")
        if len(q) > 300:
            raise DivinationError("bad_request", "question 过长（≤300 字）")
        self.question = q
        self.dt = dt_aware
        self.effective = _effective_date(dt_aware)
        self.cal = build_calendar(dt_aware, self.effective)
        self.qcal = build_qimen_calendar(self.cal)
        self.flags = []
        self.uncertainties = []
        self._rule_policy()

    def _rule_policy(self):
        self.uncertainties.append("中五寄宫与值符/值使落中5的展示流派不一（统一寄坤二/阳寄艮阴寄坤/保留中5），本盘按“天禽寄坤二、与天芮同宫”展示，此类盘面标 needs_expert_review 且不自动加吉凶（待确认）。")
        self.uncertainties.append("八神命名：阳遁用勾陈/朱雀、阴遁用白虎/玄武（取 kinqimen 0.0.6.6 口径以便交叉核对；待确认）。天盘双干顺序 [芮携干, 禽携干]（待确认）。")

    # ---- 定局 ----
    def _ju(self):
        cur_jieqi = self.cal["current_jieqi"]["name"]
        if cur_jieqi in QM_JU_YANG:
            dun = "yang"
            table = QM_JU_YANG
        elif cur_jieqi in QM_JU_YIN:
            dun = "yin"
            table = QM_JU_YIN
        else:
            raise DivinationError("bad_datetime", "未知节气：%s" % cur_jieqi)
        # 三元符头：当前 effective 日及之前的最近甲/己日
        day_lunar = _lunar_midnight(self.effective)
        day_gz = day_lunar.getDayInGanZhiExact()
        g = day_gz[0]
        if g in ("甲", "己"):
            head_date = self.effective
        else:
            # 向前找甲/己日
            d = self.effective - _dt.timedelta(days=1)
            while True:
                dl = _lunar_midnight(d)
                gg = dl.getDayInGanZhiExact()[0]
                if gg in ("甲", "己"):
                    head_date = d
                    break
                d -= _dt.timedelta(days=1)
        head_lunar = _lunar_midnight(head_date)
        head_zhi = head_lunar.getDayInGanZhiExact()[1]
        yuan = {"子": "shang", "午": "shang", "卯": "shang", "酉": "shang",
                "寅": "zhong", "申": "zhong", "巳": "zhong", "亥": "zhong"}.get(head_zhi, "xia")
        yuan_label = {"shang": "上元", "zhong": "中元", "xia": "下元"}[yuan]
        number = table[cur_jieqi][{"shang": 0, "zhong": 1, "xia": 2}[yuan]]
        # 投顾：同一节气内上中下元在交节后可能从非上元开始（拆补）
        return {"dun": dun, "dun_label": "阳遁" if dun == "yang" else "阴遁",
                "number": number, "yuan": yuan, "yuan_label": yuan_label,
                "name": _ju_name(dun, number, yuan_label),
                "method": "chaibu", "yuan_head": head_lunar.getDayInGanZhiExact()}

    # ---- 地盘 ----
    def _earth(self, ju_no, dun):
        """阳顺阴逆飞布 戊己庚辛壬癸丁丙乙；返回 {宫号1..9: 干}。"""
        stems = "戊己庚辛壬癸丁丙乙"
        earth = {}
        for k, stem in enumerate(stems):
            if dun == "yang":
                pal = (ju_no - 1 + k) % 9 + 1
            else:
                pal = (ju_no - 1 - k) % 9 + 1
            earth[pal] = stem
        return earth

    # ---- 值符/值使 ----
    def _compute(self, earth, ju_no, dun):
        cal = self.cal
        hour_gan, hour_zhi = cal["hour_pillar"][0], cal["hour_pillar"][1]
        xun_shou, xun_idx = _xun_of(hour_gan, hour_zhi)
        dun_gan = DUN_GAN[xun_idx] if xun_idx in DUN_GAN else "戊"
        # 旬首宫：遁干在地盘的位置（可为中5）
        xun_palace = next(p for p, s in earth.items() if s == dun_gan)
        zhi_fu_star = STAR_HOME[xun_palace]  # 中5→天禽
        zhi_shi_door = DOOR_HOME[xun_palace]  # 中5→死门
        # 值符随时干（甲→用旬首遁干）
        drive_gan = dun_gan if hour_gan == "甲" else hour_gan
        fu_landing = next(p for p, s in earth.items() if s == drive_gan)
        # 值使：从旬首宫起甲，阳顺阴逆数到当前时干序数
        hgan = STEMS.index(hour_gan)
        if dun == "yang":
            shi_landing = (xun_palace - 1 + hgan) % 9 + 1
        else:
            shi_landing = (xun_palace - 1 - hgan) % 9 + 1
        return {
            "xun_shou": xun_shou, "xun_idx": xun_idx, "dun_gan": dun_gan,
            "xun_palace": xun_palace, "zhi_fu_star": zhi_fu_star, "zhi_shi_door": zhi_shi_door,
            "fu_landing": fu_landing, "shi_landing": shi_landing, "hgan": hgan,
        }

    # ---- 转盘 ----
    def _turn(self, seq, start_item):
        return _new_list(seq, start_item)

    def _gong_reorder(self, start_palace):
        ring = QM_RING if self.ju["dun"] == "yang" else list(reversed(QM_RING))
        if PALACE_NAME[start_palace] == "中":
            start_name = "坤"
        else:
            start_name = PALACE_NAME[start_palace]
        return _new_list(ring, start_name)

    def _star_map(self, start_star, start_palace):
        ring = QM_STAR_RING if self.ju["dun"] == "yang" else list(reversed(QM_STAR_RING))
        sr = self._turn(ring, start_star.replace("天芮", "天禽"))
        gr = self._gong_reorder(start_palace)
        return dict(zip(gr, sr))

    def _door_map(self, start_door, start_palace):
        ring = QM_DOOR_RING if self.ju["dun"] == "yang" else list(reversed(QM_DOOR_RING))
        dr = self._turn(ring, start_door)
        gr = self._gong_reorder(start_palace)
        return dict(zip(gr, dr))

    def _god_map(self, start_palace):
        gods = GODS_YANG if self.ju["dun"] == "yang" else GODS_YIN
        gr = self._gong_reorder(start_palace)
        return dict(zip(gr, gods))

    # ---- 排盘主流程 ----
    def build(self):
        ju = self._ju()
        self.ju = ju
        earth = self._earth(ju["number"], ju["dun"])
        r = self._compute(earth, ju["number"], ju["dun"])
        self._r = r
        earth_by_name = {PALACE_NAME[n]: s for n, s in earth.items()}

        fu_star = r["zhi_fu_star"].replace("天芮", "天禽")
        star_map = self._star_map(fu_star, r["fu_landing"])
        door_map = self._door_map(r["zhi_shi_door"], r["shi_landing"])
        god_map = self._god_map(r["fu_landing"])
        ring = QM_RING if ju["dun"] == "yang" else list(reversed(QM_RING))

        # 九宫（1..9；中5 只留地盘干/标记）
        palaces = []
        flags_needs_expert = False
        for no in range(1, 10):
            name = PALACE_NAME[no]
            p = {"no": no, "name": name, "earth_stem": earth[no],
                 "sky_stems": [], "star": [], "door": None, "deity": None, "flags": []}
            if no == 5:
                p["flags"].append("天禽寄坤2" if fu_star == "天禽" else "")
                p["flags"] = [f for f in p["flags"] if f]
            else:
                star = star_map.get(name)
                p["star"] = ["天禽", "天芮"] if star == "天禽" else ([star] if star else [])
                p["door"] = door_map.get(name)
                p["deity"] = god_map.get(name)
                # 天盘干 = 星携原宫地盘干；禽芮同宫保留双干 [芮携干, 禽携干]
                if star == "天禽":
                    p["sky_stems"] = [earth_by_name["坤"], earth_by_name["中"]]
                    dedup = []
                    for s in p["sky_stems"]:
                        if s not in dedup:
                            dedup.append(s)
                    p["sky_stems"] = dedup
                    p["flags"].append("禽芮同宫")
                else:
                    # 星名→本位宫：天蓬1 天任8 天冲3 天辅4 天英9 天心6 天柱7
                    home_no = {"蓬": 1, "任": 8, "冲": 3, "辅": 4, "英": 9, "心": 6, "柱": 7}.get(star[1:])
                    if home_no is not None:
                        p["sky_stems"] = [earth[home_no]]
            if no == r["fu_landing"]:
                p["flags"].append("值符落宫")
            if no == r["shi_landing"]:
                p["flags"].append("值使落宫")
            if r["fu_landing"] == 5 or r["shi_landing"] == 5:
                flags_needs_expert = True
            palaces.append(p)

        # 值符值使
        zhi_fu = {"star": r["zhi_fu_star"],
                  "original_palace": "%s%d" % (PALACE_NAME[r["xun_palace"]], r["xun_palace"]),
                  "landing_palace": "%s%d" % (PALACE_NAME[r["fu_landing"]], r["fu_landing"]),
                  "by_hour_stem": r["dun_gan"] if self.cal["hour_pillar"][0] == "甲" else self.cal["hour_pillar"][0]}
        zhi_shi = {"door": r["zhi_shi_door"],
                   "original_palace": "%s%d" % (PALACE_NAME[r["xun_palace"]], r["xun_palace"]),
                   "landing_palace": "%s%d" % (PALACE_NAME[r["shi_landing"]], r["shi_landing"])}
        policy = {"zhong5": "tianqin_with_tianrui_at_kun2",
                  "tianqin_tianrui_same_palace": fu_star == "天禽",
                  "zhong5_landing_policy": "pending",
                  "eight_gods_naming": "qian_que_yang_bai_hu_yin"}

        # 马星（按日支三合，只展示）
        ma = MA_XING.get(self.cal["day_branch"])
        ma_palace = BRANCH_PALACE.get(ma)
        ma_xing = {"branch": ma, "palace": "%s%d" % (PALACE_NAME[ma_palace], ma_palace)}

        value = {"zhi_fu": zhi_fu, "zhi_shi": zhi_shi, "policy": policy,
                 "needs_expert_review": flags_needs_expert}
        if flags_needs_expert:
            self.uncertainties.append("值符/值使落中5（%s），按寄坤二口径排布，仅作展示；请人工复核（needs_expert_review）。" %
                                      "、".join([p for p in (zhi_fu["landing_palace"], zhi_shi["landing_palace"])
                                                if p.endswith("5")]))

        evidence = [
            {"id": "E1", "rule_id": "QM-V1", "category": "value", "target_line": None,
             "delta": 0, "polarity": "neutral",
             "text": "值符%s（原%s）落%s，随时干%s" % (zhi_fu["star"], zhi_fu["original_palace"],
                                                 zhi_fu["landing_palace"], zhi_fu["by_hour_stem"]),
             "source": QM_RULES_VERSION},
            {"id": "E2", "rule_id": "QM-V2", "category": "value", "target_line": None,
             "delta": 0, "polarity": "neutral",
             "text": "值使%s（原%s）落%s" % (zhi_shi["door"], zhi_shi["original_palace"], zhi_shi["landing_palace"]),
             "source": QM_RULES_VERSION},
            {"id": "E3", "rule_id": "QM-X", "category": "xun", "target_line": None,
             "delta": 0, "polarity": "neutral",
             "text": "旬首 %s（遁%s）；日/时旬空 %s / %s" % (r["xun_shou"], r["dun_gan"],
                                                     "、".join(self.cal["day_xun_kong"]),
                                                     "、".join(self.cal["hour_xun_kong"])),
             "source": QM_RULES_VERSION},
            {"id": "E4", "rule_id": "QM-MA", "category": "ma", "target_line": None,
             "delta": 0, "polarity": "neutral",
             "text": "驿马 %s（%s，按日支三合，仅展示）" % (ma, ma_xing["palace"]),
             "source": QM_RULES_VERSION},
        ]
        return {
            "ju": ju,
            "xun": {"xun_shou": r["xun_shou"], "hidden_instrument": r["dun_gan"],
                    "day_xun_kong": self.cal["day_xun_kong"], "hour_xun_kong": self.cal["hour_xun_kong"]},
            "value": value,
            "palaces": palaces,
            "ma_xing": ma_xing,
            "evidence": evidence,
            "uncertainties": self.uncertainties,
        }


# ---------------------------------------------------------------------------
# 展示层
# ---------------------------------------------------------------------------
def _line_show(ln):
    moving = "（动）" if ln["moving"] else ""
    w = "旺" if ln["state"] in ("旺", "相") else ("休囚" if ln["state"] in ("休", "囚", "死") else "平")
    parts = ["%s爻" % ("初二三四五上"[ln["position"] - 1] if ln["position"] <= 6 else str(ln["position"])),
             "%s%s%s" % (ln["stem"], ln["branch"], _najia_line_parts(ln)),
             ln["relative"], ln["six_spirit"]]
    return " ".join(parts) + moving


def _najia_line_parts(ln):
    # 展示辅助：爻的干支已含于 stem/branch
    return ""


def build_liuyao_display(shape):
    g = shape["ben_gua"]
    lines = g["lines"]
    cal = shape["calendar"]
    yong_shen = shape["yong_shen"]
    display_lines = []
    trans = "初", "二", "三", "四", "五", "上"
    for ln in lines:
        mov = " 发动" if ln["moving"] else ""
        shi = " 世" if ln["is_shi"] else ""
        ying = " 应" if ln["is_ying"] else ""
        kong = " 旬空" if ln["xunkong"] else ""
        display_lines.append("%s爻 %s%s %s %s%s%s%s%s" % (
            trans[ln["index"]], ln["branch"], ln["stem"], ln["relative"],
            ln["six_spirit"], mov, shi, ying, kong))
    sections = [
        {"title": "本卦 %s（%s宫）" % (g["name"], g["palace"]), "lines": display_lines},
    ]
    bian = shape.get("bian_gua")
    if bian and any(ln["from_moving"] for ln in bian["lines"]):
        b_lines = []
        for ln in bian["lines"]:
            if ln["from_moving"]:
                hui = {"sheng": "回头生", "ke": "回头克"}.get(ln["hui_tou"], "")
                b_lines.append("%s爻 %s%s %s（变，%s动%s）" % (
                    trans[ln["index"]], ln["branch"], ln["stem"], ln["relative"],
                    "化%s" % hui if hui else "", "化进" if ln["hua_jin"] else ("化退" if ln["hua_tui"] else "")))
        sections.append({"title": "变卦 %s" % bian["name"], "lines": b_lines})
    y_lines = []
    if yong_shen is None:
        y_lines.append("未识别问事类型，未自动取用神")
    elif yong_shen["hidden"]:
        fu = yong_shen.get("flying_line_meta") or yong_shen.get("flying_line") or {}
        y_lines.append("用神 %s 不现，取伏神（%s%s，藏于%s宫）" % (
            yong_shen["role_label"], fu.get("stem", "？"), fu.get("branch", "？"), fu.get("palace", "？")))
    else:
        ln = lines[yong_shen["primary_line"]]
        y_lines.append("用神：%s 临%s爻（%s%s）" % (
            yong_shen["role_label"], trans[yong_shen["primary_line"]], ln["branch"], ln["stem"]))
        if len(yong_shen["candidate_lines"]) > 1:
            y_lines.append("候选用神（两现）：%s" %
                           "、".join("%d爻" % (i + 1) for i in yong_shen["candidate_lines"]))
    y_lines.append("原神 %s ／ 忌神 %s ／ 仇神 %s" % (
        yong_shen["yuan_shen_relative"], yong_shen["ji_shen_relative"], yong_shen["chou_shen_relative"]) if yong_shen else "")
    sections.append({"title": "用神与世应", "lines": [l for l in y_lines if l]})
    sections.append({"title": "月日建与空亡", "lines": [
        "月建 %s（%s—%s）" % (cal["month_branch"], cal["prev_jieqi"]["name"],
                             cal["next_jieqi"]["name"]),
        "日辰 %s%s" % (cal["day_branch"], cal["day_pillar"]),
        "旬空 %s" % "、".join(cal["day_xun_kong"]),
        "建除 %s" % cal["zhixing"],
        "四柱：%s年 %s月 %s日 %s时" % (cal["year_pillar"], cal["month_pillar"],
                                cal["day_pillar"], cal["hour_pillar"]),
    ]})
    tend = shape["tendency"]
    if tend is not None:
        sections.append({"title": "倾向（规则）", "lines": [
            "倾  向：%s（规则分 %+d%s）" % (tend["tier"], tend["score"],
                                        "，已按类封顶" if tend["score_capped"] else ""),
            LOCKED_NOTE,
        ]})
    return {
        "title": "%s%s" % (g["name"], "（变 %s）" % bian["name"] if bian and any(l["from_moving"] for l in bian["lines"]) else ""),
        "subtitle": "%s宫 · 世在%s爻 · 用神 %s" % (
            g["palace"], trans[g["shi_line"] - 1],
            (yong_shen["role_label"] if yong_shen else "未取")),
        "tone": shape["tone"], "tone_label": shape["tone_label"],
        "sections": sections,
        "evidence": [{"id": e["id"], "text": e["text"]} for e in shape["evidence"]],
    }


def build_qimen_display(q):
    rows = []
    for p in q["palaces"]:
        if p["no"] == 5:
            rows.append("中5：地盘 %s%s" % (p["earth_stem"], (" · " + " ".join(p["flags"])) if p["flags"] else ""))
            continue
        parts = ["%s%d" % (p["name"], p["no"]),
                 "天盘%s" % "/".join(p["sky_stems"]) if p["sky_stems"] else "天盘—",
                 "地%s" % p["earth_stem"],
                 "/".join(p["star"]) if p["star"] else "星—",
                 p["door"] or "门—", p["deity"] or "神—"]
        rows.append(" ".join(parts))
    sections = [
        {"title": "起局（%s）" % q["method_label"], "lines": [
            q["ju"]["name"] + " · 拆补法",
            "四柱：%s年 %s月 %s日 %s时" % (q["calendar"]["year_pillar"], q["calendar"]["month_pillar"],
                                    q["calendar"]["day_pillar"], q["calendar"]["hour_pillar"]),
            "节气：%s（交 %s）" % (q["calendar"]["jieqi"], q["calendar"]["jingqi_time"]),
            "符头 %s · 日/时旬空 %s / %s" % (
                q["ju"].get("yuan_head", ""), "/".join(q["xun"]["day_xun_kong"]),
                "/".join(q["xun"]["hour_xun_kong"])),
        ]},
        {"title": "值符值使", "lines": [
            "值符 %s（原%s）落%s" % (q["value"]["zhi_fu"]["star"], q["value"]["zhi_fu"]["original_palace"],
                               q["value"]["zhi_fu"]["landing_palace"]),
            "值使 %s（原%s）落%s" % (q["value"]["zhi_shi"]["door"], q["value"]["zhi_shi"]["original_palace"],
                               q["value"]["zhi_shi"]["landing_palace"]),
            "马星 %s（%s）" % (q["ma_xing"]["branch"], q["ma_xing"]["palace"]),
        ]},
        {"title": "九宫", "lines": rows},
        {"title": "说明", "lines": [
            LOCKED_NOTE,
            "奇门 v1 仅供参看，不构成投放倾向。",
        ]},
    ]
    title = "%s · 时家奇门（拆补）" % q["ju"]["name"]
    if q["value"].get("needs_expert_review"):
        title += "（需要专家复核）"
    return {"title": title,
            "subtitle": "%s %s时" % (q["calendar"]["day_pillar"], q["calendar"]["hour_pillar"]),
            "tone": "neutral", "tone_label": "仅供参看",
            "sections": sections,
            "evidence": [{"id": e["id"], "text": e["text"]} for e in q["evidence"]]}


# ---------------------------------------------------------------------------
# 公开 API（契约 §1）
# ---------------------------------------------------------------------------
def compute_liuyao(question, lines=None, method="auto", created_at=None, rng=None):
    """六爻排盘 + 规则倾向。lines=None → 服务端 cast_lines(6)。返回契约 artifact。"""
    if method not in ("auto", "manual"):
        raise DivinationError("bad_request", "method 仅支持 auto/manual")
    created = _resolve_datetime(created_at, DEFAULT_TZ, "created_at")
    if lines is None:
        if method == "manual":
            raise DivinationError("bad_request", "manual 模式必须传 lines")
        lines = cast_lines(6, rng=rng)
    engine = LiuYaoEngine(question, lines, created)
    pol, lower, upper, name, meta = engine._ben_gua()
    ben_lines = engine._ben_lines(pol, meta, lower, upper)
    bian_name, bian_meta, bian_lines = engine._bian_gua(pol, ben_lines, meta)
    chong, he = engine._six_chong_he(ben_lines)
    yong_shen = engine._find_yong_shen(ben_lines, meta)
    scoring = engine._score(ben_lines, bian_lines, meta, yong_shen)

    ben_gua = {
        "name": name, "palace": meta["palace"], "palace_element": _PALACE_ELEMENT[meta["palace"]],
        "upper_trigram": upper, "lower_trigram": lower,
        "shi_line": meta["shi"], "ying_line": (meta["shi"] + 2) % 6 + 1,
        "six_chong": chong, "six_he": he,
        "lines": [{"index": ln["index"], "position": ln["position"], "polarity": ln["polarity"],
                   "value": ln["value"], "moving": ln["moving"], "branch": ln["branch"],
                   "stem": ln["stem"], "element": ln["element"], "relative": ln["relative"],
                   "six_spirit": ln["six_spirit"], "is_shi": ln["is_shi"], "is_ying": ln["is_ying"],
                   "xunkong": ln["xunkong"], "month_po": ln["month_po"], "month_he": ln["month_he"],
                   "day_chong": ln["day_chong"], "day_he": ln["day_he"],
                   "an_dong": ln["an_dong"], "ri_po": ln["ri_po"]} for ln in ben_lines],
    }
    bian_gua = {
        "name": bian_name, "palace": bian_meta["palace"],
        "upper_trigram": bian_meta["upper"], "lower_trigram": bian_meta["lower"],
        "lines": [{"index": ln["index"], "position": ln["position"], "polarity": ln["polarity"],
                   "branch": ln["branch"], "stem": ln["stem"], "element": ln["element"],
                   "relative": ln["relative"], "from_moving": ln["from_moving"],
                   "hui_tou": ln["hui_tou"], "hua_jin": ln["hua_jin"], "hua_tui": ln["hua_tui"],
                   "hua_kong": ln["hua_kong"], "hua_po": ln["hua_po"], "hua_mu": ln["hua_mu"],
                   "hua_jue": ln["hua_jue"]} for ln in bian_lines],
    }
    tone_map = {"偏有利": "favorable", "中性": "neutral", "需重点准备": "caution"}
    tone = tone_map[scoring["tier"]] if scoring["tier"] in tone_map else "neutral"

    derived_ys = None
    if yong_shen is not None:
        fu = yong_shen["flying_line_meta"]
        derived_ys = {"question_type": yong_shen["question_type"], "role": yong_shen["role"],
                      "role_label": yong_shen["role_label"],
                      "primary_line": yong_shen["primary_line"],
                      "candidate_lines": yong_shen["candidate_lines"],
                      "hidden": yong_shen["hidden"],
                      "flying_line": {"stem": fu["stem"], "branch": fu["branch"],
                                      "element": fu["element"], "palace": fu["palace"]} if fu else None,
                      "yuan_shen_relative": yong_shen["yuan_shen_relative"],
                      "ji_shen_relative": yong_shen["ji_shen_relative"],
                      "chou_shen_relative": yong_shen["chou_shen_relative"]}

    canonical = {
        "rule_versions": {"calendar": CAL_VERSION, "liuyao_rules": LY_RULES_VERSION, "engine": ENGINE_VERSION},
        "question_type": engine.qtype,
        "question_type_hits": engine.hits,
        "calendar": {
            "asked_at": engine.cal["asked_at"],
            "effective_date": engine.cal["effective_date"],
            "year_pillar": engine.cal["year_pillar"],
            "month_pillar": engine.cal["month_pillar"],
            "day_pillar": engine.cal["day_pillar"],
            "hour_pillar": engine.cal["hour_pillar"],
            "month_branch": engine.cal["month_branch"],
            "day_branch": engine.cal["day_branch"],
            "day_stem": engine.cal["day_stem"],
            "day_xun_kong": engine.cal["day_xun_kong"],
            "zhixing": engine.cal["zhixing"],
            "lunar_date": engine.cal["lunar_date"],
            "prev_jieqi": engine.cal["prev_jieqi"],
            "next_jieqi": engine.cal["next_jieqi"],
        },
        "cast": {"method": method, "lines": [
            {"position": l["position"], "coins": l["coins"], "backs": l["backs"], "four": l["four"]}
            for l in engine.lines]},
        "ben_gua": ben_gua,
        "bian_gua": bian_gua,
        "yong_shen": derived_ys,
        "tendency": {"tier": scoring["tier"], "score": scoring["score"],
                     "score_capped": scoring["score_capped"], "ruleset": LY_RULES_VERSION}
        if engine.qtype is not None else None,
        "evidence": scoring["evidence"],
        "uncertainties": scoring["uncertainties"],
    }
    shape = {"ben_gua": ben_gua, "bian_gua": bian_gua, "yong_shen": derived_ys,
             "calendar": canonical["calendar"], "tendency": canonical["tendency"],
             "evidence": scoring["evidence"], "tone": tone, "tone_label": scoring["tier"]}
    display = build_liuyao_display(shape)
    return {"schema": SCHEMA, "kind": "liuyao", "engine_version": ENGINE_VERSION,
            "created_at": engine.cal["asked_at"], "question": engine.question,
            "canonical": canonical, "display": display}


def compute_qimen(question, local_datetime=None, created_at=None, tz="Asia/Shanghai"):
    """时家转盘·拆补奇门。local_datetime / created_at 二选一；无 → 当前东八区。返回契约 artifact。"""
    if created_at is not None:
        dt = _resolve_datetime(created_at, tz, "created_at")
    else:
        dt = _resolve_datetime(local_datetime, tz, "local_datetime")
    engine = QimenEngine(question, dt)
    q = engine.build()
    canonical = {
        "rule_versions": {"calendar": CAL_VERSION, "qimen_rules": QM_RULES_VERSION, "engine": ENGINE_VERSION},
        "school": "shijia_zhuanpan_chaibu",
        "time": {"asked_at": engine.cal["asked_at"], "timezone": tz,
                 "effective_date": engine.cal["effective_date"]},
        "calendar": engine.qcal,
        "ju": q["ju"],
        "xun": q["xun"],
        "value": q["value"],
        "palaces": q["palaces"],
        "ma_xing": q["ma_xing"],
        "tendency": None,
        "evidence": q["evidence"],
        "uncertainties": q["uncertainties"],
    }
    display_input = dict(q, calendar=engine.qcal, method_label="时家奇门 · 转盘 · 拆补法")
    display = build_qimen_display(display_input)
    return {"schema": SCHEMA, "kind": "qimen", "engine_version": ENGINE_VERSION,
            "created_at": engine.cal["asked_at"], "question": engine.question,
            "canonical": canonical, "display": display}


__all__ = ["DivinationError", "cast_lines", "compute_liuyao", "compute_qimen",
           "ENGINE_VERSION", "SCHEMA", "LY_RULES_VERSION", "QM_RULES_VERSION"]
