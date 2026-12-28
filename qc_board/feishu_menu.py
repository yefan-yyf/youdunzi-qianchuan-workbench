#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书机器人自定义菜单：把菜单点击事件翻译成文本指令。

职责边界（很重要）：
- 本模块是纯函数：不发网络请求、不读写文件、不 import feishu_bot；
- 菜单只能在「飞书开放平台 → 应用 → 机器人 → 机器人自定义菜单」后台配置，
  代码没法写入；配置步骤见 docs/45_飞书机器人菜单配置.md；
- feishu_bot.handle_event 收到非消息事件后调用 to_command(body)，
  返回命令字符串就交给 run_command 执行并回复；返回 None 就忽略。

飞书官方事件 application.bot.menu_v6 的事件体（v2 schema）::

    {
      "schema": "2.0",
      "header": {"event_type": "application.bot.menu_v6", ...},
      "event": {
        "operator": {"operator_id": {"open_id": "ou_xxx"}},
        "event_key": "status",
        "timestamp": 1669364458
      }
    }

兼容的输入写法（方便单测和不同调用点）::

    {"event": {"type": "application.bot.menu_v6", "event_key": "status"}}
    {"type": "application.bot.menu_v6", "event_key": "status"}
    event_type 写成 "application/bot/menu_v6" 也认

注意：
- event_key 大小写敏感，必须和后台「推送事件」里填的标识完全一致；
- 菜单事件本身不带 chat_id（只有 operator.open_id），回复时由调用方决定
  用 open_id 发（单聊），见文档「与 handle_event 的接入约定」。
"""
from __future__ import annotations

MENU_EVENT = "application.bot.menu_v6"

# key -> 实际发给 run_command 的文本。
# key 必须与飞书后台「推送事件」的标识一致（1~30 字符，官方限制）。
MENU = {
    "status": "状态",
    "accounts": "户",
    "plans": "计划",
    "daily": "帮助",      # TODO: 待主会话接「日报」命令后改成 "日报"
    "demo": "演示",
    "help": "帮助",
}

# key -> 后台菜单项显示名称（文档表格也引用这里，保持一处维护）。
MENU_LABELS = {
    "status": "状态",
    "accounts": "账户",
    "plans": "计划",
    "daily": "日报",
    "demo": "演示",
    "help": "帮助",
}

# 日报暂未接入：feishu_bot.run_command 目前没有「日报」分支。
DAILY_PENDING_NOTE = "日报命令待主会话接入，当前临时指向「帮助」"


def _normalize_event_type(value):
    """大小写、/、_、- 归一化；只返回菜单事件的标准值，其他返回空串。"""
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    for sep in ("/", "_", "-"):
        text = text.replace(sep, ".")
    while ".." in text:
        text = text.replace("..", ".")
    return text if text == "application.bot.menu.v6" else ""


def _has_menu_type(ev):
    """在 body(header.event_type) / event.type / 顶层 type 三处找事件类型。"""
    header = ev.get("header")
    if isinstance(header, dict):
        if (_normalize_event_type(header.get("event_type"))
                or _normalize_event_type(header.get("type"))):
            return True

    inner = ev.get("event")
    if isinstance(inner, dict):
        if (_normalize_event_type(inner.get("event_type"))
                or _normalize_event_type(inner.get("type"))):
            return True

    return bool(_normalize_event_type(ev.get("event_type"))
                or _normalize_event_type(ev.get("type")))


def _get_event_key(ev):
    """取 event.event_key；对 event.event.event_key 这类多包一层也做兼容。"""
    inner = ev.get("event")
    if isinstance(inner, dict):
        key = inner.get("event_key")
        if isinstance(key, str) and key:
            return key
        deeper = inner.get("event")
        if isinstance(deeper, dict):
            key = deeper.get("event_key")
            if isinstance(key, str) and key:
                return key

    key = ev.get("event_key")
    if isinstance(key, str) and key:
        return key
    return ""


def to_command(ev) -> str | None:
    """菜单事件 dict -> 命令字符串；不是菜单事件 / 未知 key / 结构异常 -> None。

    永不抛异常：事件是外部输入，宁可忽略也不能把回调线程打挂。
    """
    try:
        if not isinstance(ev, dict):
            return None
        if not _has_menu_type(ev):
            return None
        key = _get_event_key(ev)
        if not key:
            return None
        # 不做 strip/大小写归一：后台填什么就必须是什么，避免误命中
        return MENU.get(key)
    except Exception:
        return None


def menu_rows():
    """按 MENU 顺序返回 (key, 中文名, 命令)，给文档/自检用。"""
    return [(key, MENU_LABELS[key], MENU[key]) for key in MENU]
