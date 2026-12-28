#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书推送静默时段（标准库；网页「账号设置 → 推送设置」可改）。

配置落在 board.json 的 feishu_quiet 键：
    {"start": "00:00", "end": "07:30", "p0_bypass": true}
- start / end：HH:MM（24 小时制，北京时间，按服务器本地时间判断）。
  start > end 表示跨零点（如 23:00 → 08:00）；start == end 视为不静默（关闭）。
- p0_bypass：静默时段内是否仍发送 P0 紧急预警（空烧 / 余额 / 授权过期），默认 true。
- 键缺失 / 格式不对：回退默认 00:00–07:30、P0 穿透。本模块绝不抛异常影响发送主流程。

命令行（run_hourly.sh / run_budget.sh 用）：
    python3 quiet_hours.py   → 打印 "开始分钟 结束分钟 是否P0穿透(1/0)"
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.environ.get("QC_BOARD_CONF") or os.path.join(HERE, "board.json")
DEFAULT = {"start": "00:00", "end": "07:30", "p0_bypass": True}
_HM = re.compile(r"^\s*(\d{1,2})\s*[:：]\s*(\d{2})\s*$")


def parse_hm(value):
    """'HH:MM' → 当天第几分钟（0–1439）；非法返回 None。"""
    m = _HM.match(str(value if value is not None else ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return h * 60 + mi


def hm(minutes):
    """分钟数 → 'HH:MM'（超出 0–1439 自动按天取模）。"""
    return "%02d:%02d" % divmod(int(minutes) % 1440, 60)


def normalize(raw):
    """任意输入 → 合法的 {"start","end","p0_bypass"}；坏字段逐个回退默认值。"""
    raw = raw if isinstance(raw, dict) else {}
    s = parse_hm(raw.get("start"))
    e = parse_hm(raw.get("end"))
    p0 = raw.get("p0_bypass", True)
    return {
        "start": hm(s if s is not None else parse_hm(DEFAULT["start"])),
        "end": hm(e if e is not None else parse_hm(DEFAULT["end"])),
        "p0_bypass": p0 if isinstance(p0, bool) else True,
    }


def load(conf_path=None):
    """读 board.json 的 feishu_quiet；文件不存在 / JSON 坏 / 键缺 → 回退默认值，不抛异常。"""
    try:
        with open(conf_path or CONF_PATH, encoding="utf-8") as f:
            conf = json.load(f)
    except Exception:
        return normalize(DEFAULT)
    return normalize(conf.get("feishu_quiet") if isinstance(conf, dict) else None)


def in_window(minute, start_min, end_min):
    """minute（当天第几分钟）是否落在 [start_min, end_min) 内。

    start < end 普通区间；start > end 跨零点；start == end 视为不静默（False）。
    """
    minute = int(minute) % 1440
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= minute < end_min
    return minute >= start_min or minute < end_min


if __name__ == "__main__":
    _s = load()
    _s_min = parse_hm(_s["start"])
    _e_min = parse_hm(_s["end"])
    print(_s_min if _s_min is not None else 0,
          _e_min if _e_min is not None else 450,
          1 if _s.get("p0_bypass", True) else 0)
