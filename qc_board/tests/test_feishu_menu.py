#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书机器人菜单（qc_board/feishu_menu.py）回归。

覆盖：
  · 官方 v2 body（header.event_type + event.event_key）命中
  · 验收写法 {"event": {"type": ..., "event_key": ...}} 命中
  · application.bot.menu_v6 / application/bot/menu_v6 / 大小写变体
  · 未知 key、大小写不一致、缺字段、畸形结构 → None，且不抛异常
  · MENU 值全部为非空字符串，MENU_LABELS 与 MENU key 一一对应
  · docs/45 的菜单表与 MENU 完全一致（key/名称/命令三列）

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
或：
    cd qc_board && python3 -m unittest discover -s tests -p 'test_feishu_menu.py' -v
"""
import os
import re
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import feishu_menu  # noqa: E402
from feishu_menu import MENU, MENU_LABELS, to_command  # noqa: E402

DOC = os.path.join(ROOT, "docs", "45_飞书机器人菜单配置.md")
EVENT = "application.bot.menu_v6"


def official_body(key):
    """飞书官方 application.bot.menu_v6 事件体（v2 schema）。"""
    return {
        "schema": "2.0",
        "header": {
            "event_id": "5e3702a84e847582be8db7fb73283c02",
            "event_type": EVENT,
            "create_time": "9000000000001",
            "token": "verify-token",
            "app_id": "填这里：飞书应用 App ID（cli_ 开头）",
            "tenant_key": "2ca1d211f64f6438",
        },
        "event": {
            "operator": {
                "operator_name": "张三",
                "operator_id": {
                    "union_id": "on_8ed6aa67826108097d9ee143816345",
                    "user_id": "e33ggbyz",
                    "open_id": "填这里：你本人的飞书 open_id",
                },
            },
            "event_key": key,
            "timestamp": 1669364458,
        },
    }


def flat_event(key, event_type=EVENT):
    return {"event": {"type": event_type, "event_key": key}}


def doc_menu_rows():
    """解析 docs/45 里三列菜单表的行：| 名称 | `key` | `命令` |。"""
    rows = {}
    with open(DOC, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) != 3:
                continue
            raw_key = cells[1]
            if not (raw_key.startswith("`") and raw_key.endswith("`")):
                continue
            key = raw_key.strip("`").strip()
            if not key:
                continue
            name = cells[0].strip("`").strip()
            cmd = cells[2].strip("`").strip()
            rows[key] = (name, cmd)
    return rows


class FeishuMenuTest(unittest.TestCase):
    def test_acceptance_example_hits(self):
        """验收命令用的写法必须命中。"""
        self.assertEqual(
            to_command({"event": {"type": EVENT, "event_key": "status"}}),
            "状态",
        )

    def test_official_v2_body_all_keys(self):
        for key, cmd in MENU.items():
            with self.subTest(key=key):
                self.assertEqual(to_command(official_body(key)), cmd)

    def test_all_known_keys_flat(self):
        for key, cmd in MENU.items():
            with self.subTest(key=key):
                self.assertEqual(to_command(flat_event(key)), cmd)
                self.assertEqual(to_command({"type": EVENT, "event_key": key}), cmd)

    def test_event_type_variants(self):
        for event_type in (
            "application.bot.menu_v6",
            "application/bot/menu_v6",
            "Application.Bot.Menu_V6",
            " application.bot.menu_v6 ",
        ):
            with self.subTest(event_type=event_type):
                self.assertEqual(to_command(flat_event("help", event_type)), "帮助")

    def test_non_menu_event_ignored(self):
        msg = {
            "header": {"event_type": "im.message.receive_v1"},
            "event": {"event_key": "status", "message": {"chat_id": "oc_x"}},
        }
        self.assertIsNone(to_command(msg))
        self.assertIsNone(to_command(flat_event("status", "application.bot.menu_v6_extra")))
        self.assertIsNone(to_command(flat_event("status", "im.message.receive_v1")))

    def test_unknown_and_case_sensitive_keys(self):
        # event_key 大小写敏感：后台填大写不等于代码里的小写 key
        for key in ("unknown", "STATUS", "Status", " status ", "", "status "):
            with self.subTest(key=key):
                self.assertIsNone(to_command(flat_event(key)))
                self.assertIsNone(to_command(official_body(key)))

    def test_malformed_payloads_do_not_raise(self):
        weird = [None, [], "not-a-dict", 42, {}, {"event": None}, {"event": []},
                 {"event": {}}, {"event": {"type": EVENT}},
                 {"event": {"type": EVENT, "event_key": None}},
                 {"event": {"type": EVENT, "event_key": 123}},
                 {"event": {"type": EVENT, "event_key": ["status"]}},
                 {"event": {"type": EVENT, "event_key": {"v": "status"}}},
                 {"header": EVENT, "event": "x"},
                 {"header": {"event_type": EVENT}, "event": {"event_key": ""}}]
        for ev in weird:
            with self.subTest(ev=repr(ev)):
                try:
                    self.assertIsNone(to_command(ev))
                except Exception as e:   # 明确失败信息，方便定位
                    self.fail("to_command 抛异常了：%r -> %r" % (ev, e))

    def test_menu_values_and_labels(self):
        self.assertGreaterEqual(len(MENU), 5)
        for key, cmd in MENU.items():
            with self.subTest(key=key):
                self.assertIn(key, MENU_LABELS)
                self.assertIsInstance(cmd, str)
                self.assertTrue(cmd.strip(), "MENU[%r] 不能为空" % key)
                self.assertIsInstance(MENU_LABELS[key], str)
                self.assertTrue(MENU_LABELS[key].strip(), "MENU_LABELS[%r] 不能为空" % key)
                self.assertRegex(key, r"^[a-z][a-z0-9_]*$")
        self.assertEqual(set(MENU), set(MENU_LABELS))
        # 日报暂未接命令：先指向帮助，等主会话接好后改
        self.assertEqual(MENU["daily"], "帮助")
        self.assertTrue(feishu_menu.DAILY_PENDING_NOTE)

    def test_menu_rows_helper(self):
        self.assertEqual(
            feishu_menu.menu_rows(),
            [(k, MENU_LABELS[k], MENU[k]) for k in MENU],
        )

    def test_doc_table_matches_menu(self):
        self.assertTrue(os.path.isfile(DOC), "缺少文档：%s" % DOC)
        rows = doc_menu_rows()
        expected = {k: (MENU_LABELS[k], MENU[k]) for k in MENU}
        self.assertEqual(rows, expected, "docs/45 菜单表与 MENU 不一致")

        with open(DOC, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("application.bot.menu_v6", text)
        self.assertIn("待主会话接日报命令", text)


if __name__ == "__main__":
    unittest.main()
