#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""quiet_hours 单元测试：解析 / 归一化 / 窗口 / 读配置回退。"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import quiet_hours as qh  # noqa: E402


class ParseTest(unittest.TestCase):
    def test_parse_hm(self):
        self.assertEqual(qh.parse_hm("00:00"), 0)
        self.assertEqual(qh.parse_hm("07:30"), 450)
        self.assertEqual(qh.parse_hm("23:59"), 1439)
        self.assertEqual(qh.parse_hm("7:05"), 425)
        for bad in ("", None, "24:00", "12:60", "abc", "12", "12:3"):
            self.assertIsNone(qh.parse_hm(bad), bad)

    def test_hm(self):
        self.assertEqual(qh.hm(0), "00:00")
        self.assertEqual(qh.hm(450), "07:30")
        self.assertEqual(qh.hm(1440), "00:00")

    def test_normalize(self):
        n = qh.normalize({"start": "23:00", "end": "08:00", "p0_bypass": False})
        self.assertEqual(n, {"start": "23:00", "end": "08:00", "p0_bypass": False})
        self.assertEqual(qh.normalize(None), qh.normalize(qh.DEFAULT))
        n = qh.normalize({"start": "99:99", "end": "8:00", "p0_bypass": "yes"})
        self.assertEqual(n, {"start": "00:00", "end": "08:00", "p0_bypass": True})


class WindowTest(unittest.TestCase):
    def test_same_day(self):
        self.assertTrue(qh.in_window(0, 0, 450))
        self.assertTrue(qh.in_window(449, 0, 450))
        self.assertFalse(qh.in_window(450, 0, 450))
        self.assertFalse(qh.in_window(1439, 0, 450))

    def test_cross_midnight(self):
        self.assertTrue(qh.in_window(23 * 60, 23 * 60, 8 * 60))
        self.assertTrue(qh.in_window(0, 23 * 60, 8 * 60))
        self.assertTrue(qh.in_window(479, 23 * 60, 8 * 60))
        self.assertFalse(qh.in_window(480, 23 * 60, 8 * 60))
        self.assertFalse(qh.in_window(22 * 60 + 59, 23 * 60, 8 * 60))

    def test_equal_means_off(self):
        for m in (0, 450, 1439):
            self.assertFalse(qh.in_window(m, 450, 450))


class LoadTest(unittest.TestCase):
    def _conf(self, payload):
        d = tempfile.mkdtemp(prefix="qh-")
        p = os.path.join(d, "board.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return p

    def test_load_custom(self):
        p = self._conf({"password": "x", "feishu_quiet": {"start": "23:00", "end": "08:00", "p0_bypass": False}})
        self.assertEqual(qh.load(p), {"start": "23:00", "end": "08:00", "p0_bypass": False})

    def test_load_missing_falls_back(self):
        self.assertEqual(qh.load("/no/such/file/board.json"),
                         {"start": "00:00", "end": "07:30", "p0_bypass": True})
        p = self._conf({"password": "x"})
        self.assertEqual(qh.load(p), {"start": "00:00", "end": "07:30", "p0_bypass": True})
        p = self._conf({"feishu_quiet": {"start": "bad", "end": "08:00"}})
        self.assertEqual(qh.load(p), {"start": "00:00", "end": "08:00", "p0_bypass": True})


if __name__ == "__main__":
    unittest.main()
