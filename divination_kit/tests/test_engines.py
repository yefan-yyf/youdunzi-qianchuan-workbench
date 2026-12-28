# -*- coding: utf-8 -*-
"""Offline tests for the casting API, runtime failures and coin toss helper.

Run from the package root::

    python3 -B -m unittest discover -s tests -v
"""

import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

# tests/ lives inside the divination_kit package directory; its parent's
# parent is the directory that must be on sys.path for ``import divination_kit``.
PACKAGE_PARENT = Path(__file__).resolve().parents[2]
if str(PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_PARENT))

import divination_kit as dk
from divination_kit import engines, node_runtime
from divination_kit.errors import DivinationKitError

QIMEN_TIME = "2026-12-27T12:00:00+08:00"
LIUYAO_TIME = "2026-12-27T11:30:00+08:00"
COINS = [[1, 1, 0], [0, 0, 0], [0, 0, 1], [1, 0, 1], [0, 1, 0], [1, 1, 1]]


class TestQimenCast(unittest.TestCase):
    def test_golden_20261227_1200(self):
        res = dk.cast_qimen(QIMEN_TIME)
        self.assertIs(res["ok"], True)
        self.assertEqual(res["module"], "qimen")
        board = res["board"]
        self.assertEqual(board["four_pillars"],
                         {"year": "丙午", "month": "庚子", "day": "乙亥", "hour": "壬午"})
        self.assertEqual(board["method"]["dunju"], "阳遁4局·下元")
        self.assertEqual(board["method"]["dun"], "阳遁")
        self.assertEqual(board["method"]["ju"], 4)
        self.assertEqual(board["zhi_fu"]["star"], "天禽")
        self.assertEqual(board["zhi_fu"]["palace"], 8)
        self.assertEqual(board["zhi_shi"]["door"], "死门")
        self.assertEqual(board["zhi_shi"]["palace"], 4)
        self.assertEqual(board["xun_shou"], "甲戌")
        self.assertEqual(board["solar_term"]["name"], "冬至")
        self.assertEqual(board["tian_qin"]["host_star"], "天芮")
        self.assertEqual(board["tian_qin"]["palace"], 8)
        self.assertEqual(len(board["palaces"]), 9)
        center = [p for p in board["palaces"] if p["palace"] == 5][0]
        self.assertTrue(center["is_center"])
        self.assertEqual(center["door"], "")
        self.assertEqual(center["deity"], "")
        self.assertEqual(board["center"]["palace"], 5)
        self.assertEqual(board["center"]["door"], "")
        # Coins of the board are the raw engine output, including source/time
        # fields that the AI layer strips. Those fields stay on the record.
        self.assertEqual(board["datetime"], "2026-12-27 12:00")
        self.assertEqual(board["timezone"], "Asia/Shanghai")
        self.assertIn("source", board)

    def test_zi_initial_day_boundary(self):
        before = dk.cast_qimen("2026-12-27T22:59:00+08:00")["board"]
        after = dk.cast_qimen("2026-12-27T23:00:00+08:00")["board"]
        self.assertEqual(before["four_pillars"]["day"], "乙亥")
        self.assertEqual(after["four_pillars"]["day"], "丙子")
        self.assertEqual(before["four_pillars"]["hour"], "丁亥")
        self.assertEqual(after["four_pillars"]["hour"], "戊子")
        self.assertEqual(before["zhi_fu"]["star"], "天心")
        self.assertEqual(before["zhi_fu"]["palace"], 1)
        self.assertEqual(after["zhi_fu"]["palace"], 4)
        self.assertEqual(before["zhi_shi"]["door"], "开门")
        self.assertEqual(before["zhi_shi"]["palace"], 9)
        self.assertEqual(after["zhi_shi"]["palace"], 1)

    def test_solar_term_boundary(self):
        # Kit engine's own rule: 中5 寄艮2. This differs from qc_board's
        # 值符/值使落中5 convention; see HANDOFF "与 qc_board/divination.py".
        pre = dk.cast_qimen("2024-02-04T16:00:00+08:00")["board"]
        post = dk.cast_qimen("2024-02-04T17:00:00+08:00")["board"]
        self.assertEqual(pre["solar_term"]["name"], "大寒")
        self.assertEqual(pre["method"]["dunju"], "阳遁3局·上元")
        self.assertEqual(pre["zhi_fu"]["star"], "天任")
        self.assertEqual(pre["zhi_fu"]["palace"], 2)
        self.assertEqual(pre["zhi_shi"]["door"], "生门")
        self.assertEqual(post["solar_term"]["name"], "立春")
        self.assertEqual(post["method"]["dunju"], "阳遁8局·上元")
        self.assertEqual(post["zhi_fu"]["star"], "天辅")
        self.assertEqual(post["zhi_shi"]["door"], "杜门")

    def test_time_forms_are_equivalent(self):
        expected = dk.cast_qimen(QIMEN_TIME)["board"]["four_pillars"]
        # UTC instants are converted to Beijing wall-clock time.
        self.assertEqual(dk.cast_qimen("2026-12-27T04:00:00Z")["board"]["four_pillars"],
                         expected)
        aware = datetime(2026, 12, 27, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(dk.cast_qimen(aware)["board"]["four_pillars"], expected)
        naive = datetime(2026, 12, 27, 12, 0)
        self.assertEqual(dk.cast_qimen(naive)["board"]["four_pillars"], expected)
        mapping = {"year": 2026, "month": 12, "day": 27, "hour": 12,
                   "minute": 0, "timezone": "Asia/Shanghai"}
        self.assertEqual(dk.cast_qimen(mapping)["board"]["four_pillars"], expected)
        direct = dk.cast_qimen(year=2026, month=12, day=27, hour=12, minute=0)
        self.assertEqual(direct["board"]["four_pillars"], expected)
        # "+08:00" offset injected into an aware datetime with another zone.
        west = datetime(2026, 12, 26, 20, 0, tzinfo=timezone(timedelta(hours=-8)))
        self.assertEqual(dk.cast_qimen(west)["board"]["four_pillars"],
                         dk.cast_qimen("2026-12-27T12:00:00+08:00")["board"]["four_pillars"])

    def test_default_time_is_current_beijing_minute(self):
        fixed = datetime(2026, 12, 27, 12, 0, tzinfo=engines.SHANGHAI)
        with mock.patch.object(engines, "shanghai_now", return_value=fixed):
            res = dk.cast_qimen()
        self.assertEqual(res["board"]["datetime"], "2026-12-27 12:00")
        self.assertEqual(res["board"]["timezone"], "Asia/Shanghai")

    def test_invalid_inputs_are_structured(self):
        cases = [
            (lambda: dk.cast_qimen("2026-12-27T12:00:00+08:00", year=2026),
             "invalid_input", 400),
            (lambda: dk.cast_qimen("not-a-time"), "invalid_input", 400),
            (lambda: dk.cast_qimen({"year": 2026, "month": 12, "day": 27,
                                    "hour": 12, "minute": 0, "extra": 1}),
             "invalid_input", 400),
            (lambda: dk.cast_qimen({"year": "2026", "month": 12, "day": 27,
                                    "hour": 12, "minute": 0}),
             "invalid_input", 400),
            (lambda: dk.cast_qimen(year=1899, month=12, day=27, hour=12, minute=0),
             "out_of_range", 422),
            (lambda: dk.cast_qimen(year=2026, month=2, day=30, hour=12, minute=0),
             "invalid_date", 422),
            (lambda: dk.cast_qimen(year=2026, month=12, day=27, hour=24, minute=0),
             "out_of_range", 422),
            (lambda: dk.cast_qimen({"year": 2026, "month": 12, "day": 27,
                                    "hour": 12, "minute": 0,
                                    "timezone": "America/New_York"}),
             "unsupported_timezone", 422),
            (lambda: dk.cast_qimen(123), "invalid_input", 400),
            (lambda: dk.cast_qimen(year=2026), "invalid_input", 422),
        ]
        for fn, code, status in cases:
            with self.subTest(code=code):
                with self.assertRaises(DivinationKitError) as cm:
                    fn()
                self.assertEqual(cm.exception.code, code)
                self.assertEqual(cm.exception.status, status)
                self.assertTrue(cm.exception.message)
                payload = cm.exception.to_dict()
                self.assertEqual(payload["error"]["code"], code)
                self.assertEqual(payload["error"]["status"], status)

    def test_professional_layer_ju_methods_and_generic_question(self):
        default = dk.cast_qimen(QIMEN_TIME)
        chai = dk.cast_qimen(QIMEN_TIME, ju_method="chai_bu")
        zhi = dk.cast_qimen(QIMEN_TIME, ju_method="zhi_run")
        mao = dk.cast_qimen(QIMEN_TIME, ju_method="mao_shan",
                            question="这次合作如何推进？")
        # Historical default remains unpacked into the same meta.input shape.
        self.assertNotIn("ju_method", default["meta"]["input"])
        self.assertEqual(default["board"]["method"], chai["board"]["method"])
        self.assertEqual(chai["meta"]["input"]["ju_method"], "chai_bu")
        self.assertEqual((zhi["board"]["ju_method"],
                          zhi["board"]["method"]["name"],
                          zhi["board"]["method"]["dunju"]),
                         ("zhi_run", "置闰法", "阳遁4局·下元"))
        self.assertEqual((mao["board"]["ju_method"],
                          mao["board"]["method"]["name"],
                          mao["board"]["method"]["dunju"]),
                         ("mao_shan", "茅山法", "阳遁7局·中元"))
        self.assertEqual(zhi["meta"]["input"]["ju_method"], "zhi_run")
        self.assertEqual(mao["board"]["meta"],
                         {"ju_method": "mao_shan", "ju_method_label": "茅山法"})
        for res in (default, zhi, mao):
            professional = res["board"]["professional"]
            self.assertEqual(
                [s["id"] for s in professional["sections"]],
                ["ju_method", "patterns", "men_po", "ji_xing", "ru_mu",
                 "kong_wang", "wang_shuai", "yong_shen"])
            self.assertIn("定局：", professional["highlights"][0])
            self.assertIn("传统文化", professional["disclaimer"])
            self.assertTrue(professional["notes"])
        yong = mao["board"]["professional"]["sections"][-1]["items"][0]
        self.assertIn("取用类别：目标/事项/机会（matter）", yong)
        self.assertNotIn("这次合作如何推进", repr(mao))
        # A former job-specific keyword is treated as an ordinary unmatched
        # question in the standalone package (generic fallback).
        jobish = dk.cast_qimen(QIMEN_TIME, question="这次面试如何？")
        generic_yong = jobish["board"]["professional"]["sections"][-1]["items"][0]
        self.assertIn("取用类别：通用（未识别到专项主题）（general）", generic_yong)

    def test_qimen_professional_input_validation(self):
        for bad in (123, "", "chai-bu", "ZHI_RUN", "zhi_run ", True):
            expected_status = 400 if not isinstance(bad, str) else 422
            with self.subTest(ju_method=bad):
                with self.assertRaises(DivinationKitError) as cm:
                    dk.cast_qimen(QIMEN_TIME, ju_method=bad)
                self.assertEqual(cm.exception.code, "invalid_input")
                self.assertEqual(cm.exception.status, expected_status)
                self.assertIn("ju_method", cm.exception.message)
        for bad in (123, ["这次合作"], "问" * 201):
            with self.subTest(question=bad):
                with self.assertRaises(DivinationKitError) as cm:
                    dk.cast_qimen(QIMEN_TIME, question=bad)
                self.assertEqual(cm.exception.code, "invalid_input")
                self.assertEqual(cm.exception.status, 400)
        # Exactly 200 code points is accepted; the engine normalises whitespace
        # but never echoes the question in the record.
        ok = dk.cast_qimen(QIMEN_TIME, question="  " + "问" * 200 + "  ")
        self.assertIn("取用类别：通用", ok["board"]["professional"]["sections"][-1]["items"][0])
        self.assertNotIn("问" * 200, repr(ok))


class TestLiuyaoCast(unittest.TestCase):
    def test_manual_lines(self):
        res = dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 8], time=LIUYAO_TIME)
        board = res["board"]
        self.assertEqual(board["chart"]["primary"]["name"], "泽水困")
        self.assertEqual(board["chart"]["primary"]["bits"], "010110")
        self.assertEqual(board["chart"]["changed"]["name"], "水泽节")
        self.assertEqual(board["chart"]["changed"]["bits"], "110010")
        self.assertEqual(board["chart"]["meta"]["movingPositions"], [1, 4])
        self.assertEqual(res["module"], "liuyao")

    def test_coins_and_seed_are_echoed(self):
        res = dk.cast_liuyao(coin_lines=COINS, seed="seed-demo", time=LIUYAO_TIME)
        board = res["board"]
        self.assertEqual(board["chart"]["primary"]["name"], "风山渐")
        self.assertEqual(board["chart"]["primary"]["bits"], "001011")
        self.assertEqual(board["chart"]["changed"]["name"], "水风井")
        self.assertEqual(board["chart"]["changed"]["bits"], "011010")
        self.assertEqual(board["chart"]["meta"]["movingPositions"], [2, 6])
        self.assertEqual(board["seed"], "seed-demo")
        self.assertEqual(board["question"], "")
        # Initial→top order: row 1 is the bottom line; two backs one face is
        # 少阴(8), not moving. Rows 2 (three faces, 6) and 6 (three backs, 9) move.
        first = board["chart"]["primary"]["lines"][0]
        self.assertEqual(first["position"], 1)
        self.assertFalse(first["moving"])
        self.assertEqual(first["value"], 8)
        self.assertTrue(board["chart"]["primary"]["lines"][1]["moving"])
        self.assertEqual(board["chart"]["primary"]["lines"][1]["value"], 6)

    def test_question_is_echoed_verbatim_on_record(self):
        raw = "我的邮箱 me@example.com 可以帮我看看这件事吗？"
        board = dk.cast_liuyao(coin_lines=COINS, question=raw, time=LIUYAO_TIME)["board"]
        self.assertEqual(board["question"], raw)
        self.assertEqual(board["analysis"]["useSpirits"]["official"]["meaning"],
                         "所问事项的核心对象/推进条件")

    def test_professional_layer_generic_questions_and_old_analysis_compat(self):
        base = dk.cast_liuyao(coin_lines=COINS, time=LIUYAO_TIME)["board"]
        cooperation = dk.cast_liuyao(
            coin_lines=COINS, question="这次合作如何推进？", time=LIUYAO_TIME)["board"]
        budget = dk.cast_liuyao(
            coin_lines=COINS, question="预算费用怎么安排？", time=LIUYAO_TIME)["board"]
        jobish = dk.cast_liuyao(
            coin_lines=COINS, question="这次面试如何？", time=LIUYAO_TIME)["board"]

        # Legacy analysis stays question-independent and keeps its old labels.
        self.assertEqual(cooperation["analysis"], base["analysis"])
        self.assertEqual(cooperation["analysis"]["useSpirits"]["official"]["meaning"],
                         "所问事项的核心对象/推进条件")
        self.assertEqual(base["professional"]["useSpirit"]["question_status"], "empty")
        self.assertEqual(base["professional"]["useSpirit"]["category_label"], "通用默认")
        self.assertEqual(cooperation["professional"]["useSpirit"]["category_label"],
                         "目标/事项/考核/机会")
        self.assertEqual(cooperation["professional"]["useSpirit"]["liuqin"], "官鬼")
        self.assertEqual(budget["professional"]["useSpirit"]["category_label"],
                         "财物/报酬/预算")
        self.assertEqual(budget["professional"]["useSpirit"]["liuqin"], "妻财")
        self.assertEqual(len(cooperation["professional"]["sections"]), 9)
        self.assertTrue(cooperation["professional"]["highlights"])
        self.assertIn("非命结论", "\n".join(cooperation["professional"]["notes"]))
        # The professional layer does not echo free text (the top-level legacy
        # board.question echo remains intentionally untouched).
        self.assertNotIn("这次合作如何推进", repr(cooperation["professional"]))
        self.assertNotIn("预算费用怎么安排", repr(budget["professional"]))
        # Former job-specific terms are ordinary unmatched topics here.
        self.assertEqual(jobish["professional"]["useSpirit"]["question_status"],
                         "unmatched")
        self.assertEqual(jobish["professional"]["useSpirit"]["category_label"],
                         "通用默认")
        self.assertEqual(jobish["professional"]["useSpirit"]["liuqin"], "官鬼")

    def test_time_as_datetime_and_default(self):
        aware = datetime(2026, 12, 27, 11, 30, tzinfo=engines.SHANGHAI)
        a = dk.cast_liuyao(coin_lines=COINS, time=aware)["board"]
        self.assertEqual(a["time"], {"year": 2026, "month": 12, "day": 27,
                                     "hour": 11, "minute": 30})
        fixed = datetime(2026, 12, 27, 12, 0, tzinfo=engines.SHANGHAI)
        with mock.patch.object(engines, "shanghai_now", return_value=fixed):
            b = dk.cast_liuyao(coin_lines=COINS)["board"]
        self.assertEqual(b["time"]["hour"], 12)
        self.assertEqual(b["time"]["minute"], 0)

    def test_invalid_inputs_are_structured(self):
        cases = [
            (lambda: dk.cast_liuyao(time=LIUYAO_TIME), "invalid_input", 400),
            (lambda: dk.cast_liuyao(coin_lines=COINS, mode="random", time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(coin_lines=COINS[:5], time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(coin_lines=[[2, 0, 0]] * 6, time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(coin_lines=[[1, 1, 0, 0]] * 6, time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 5], time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 8][:5], time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 8], question=123,
                                    time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 8], seed=123,
                                    time=LIUYAO_TIME),
             "invalid_input", 400),
            (lambda: dk.cast_liuyao(coin_lines=COINS, lines=[6, 6, 6, 6, 6, 6],
                                    time=LIUYAO_TIME),
             "inconsistent_input", 422),
        ]
        for fn, code, status in cases:
            with self.subTest(code=code):
                with self.assertRaises(DivinationKitError) as cm:
                    fn()
                self.assertEqual(cm.exception.code, code)
                self.assertEqual(cm.exception.status, status)


class TestTossCoins(unittest.TestCase):
    def test_full_hexagram_toss(self):
        toss = dk.toss_coins()
        self.assertIs(toss["ok"], True)
        self.assertEqual(len(toss["throws"]), 6)
        self.assertRegex(toss["seed"], r"^[0-9a-f]{32}$")
        labels = {6: "老阴", 7: "少阳", 8: "少阴", 9: "老阳"}
        for row in toss["throws"]:
            self.assertEqual(len(row["coins"]), 3)
            self.assertTrue(all(c in (0, 1) for c in row["coins"]))
            self.assertEqual(row["backs"], sum(row["coins"]))
            self.assertEqual(row["value"], 6 + row["backs"])
            self.assertEqual(row["label"], labels[row["value"]])

    def test_toss_feeds_cast_and_is_recorded(self):
        toss = dk.toss_coins()
        lines = [t["coins"] for t in toss["throws"]]
        board = dk.cast_liuyao(coin_lines=lines, seed=toss["seed"],
                               time="2026-12-27T12:00:00+08:00")["board"]
        self.assertEqual(board["seed"], toss["seed"])
        # Each recorded line's coins match the 6/7/8/9 derived from them.
        for given, line in zip(toss["throws"], board["chart"]["primary"]["lines"]):
            self.assertEqual(line["value"], given["value"])

    def test_single_throw_and_bad_count(self):
        toss = dk.toss_coins(1)
        self.assertEqual(len(toss["throws"]), 1)
        for bad in (0, 2, -1, True, "6", None):
            with self.subTest(bad=bad):
                with self.assertRaises(DivinationKitError) as cm:
                    dk.toss_coins(bad)
                self.assertEqual(cm.exception.code, "invalid_input")


class TestNodeRuntime(unittest.TestCase):
    def test_node_is_found(self):
        path = dk.locate_node()
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.access(path, os.X_OK))

    def test_bad_override_fails_fast(self):
        with mock.patch.dict(os.environ, {"DIVINATION_KIT_NODE": "/nonexistent/node"},
                             clear=False):
            with self.assertRaises(DivinationKitError) as cm:
                dk.locate_node()
        self.assertEqual(cm.exception.code, "engine_unavailable")
        self.assertEqual(cm.exception.status, 503)

    def test_missing_node_maps_to_engine_unavailable(self):
        err = DivinationKitError("no node", code="engine_unavailable", status=503)
        with mock.patch.object(node_runtime, "locate_node", side_effect=err):
            with self.assertRaises(DivinationKitError) as cm:
                dk.cast_qimen(QIMEN_TIME)
        self.assertEqual(cm.exception.code, "engine_unavailable")
        self.assertEqual(cm.exception.status, 503)

    def test_timeout_maps_to_engine_timeout(self):
        with mock.patch.object(node_runtime, "locate_node", return_value="/bin/true"):
            with mock.patch.object(node_runtime.subprocess, "run",
                                   side_effect=subprocess.TimeoutExpired("node", 1)):
                with self.assertRaises(DivinationKitError) as cm:
                    dk.cast_qimen(QIMEN_TIME, timeout=0.01)
        self.assertEqual(cm.exception.code, "engine_timeout")
        self.assertEqual(cm.exception.status, 503)

    def test_nonzero_exit_and_bad_json_do_not_echo_stderr(self):
        with mock.patch.object(node_runtime, "locate_node", return_value="/bin/true"):
            with mock.patch.object(
                    node_runtime.subprocess, "run",
                    return_value=SimpleNamespace(returncode=2, stdout="",
                                                 stderr="secret-token")):
                with self.assertRaises(DivinationKitError) as cm:
                    dk.cast_qimen(QIMEN_TIME)
            self.assertEqual(cm.exception.code, "engine_failed")
            self.assertEqual(cm.exception.detail, "exit=2")
            self.assertNotIn("secret-token", str(cm.exception.to_dict()))
            with mock.patch.object(
                    node_runtime.subprocess, "run",
                    return_value=SimpleNamespace(returncode=0, stdout="not-json",
                                                 stderr="")):
                with self.assertRaises(DivinationKitError) as cm2:
                    dk.cast_qimen(QIMEN_TIME)
            self.assertEqual(cm2.exception.code, "engine_bad_json")

    def test_business_rejection_code_mapping(self):
        for raw_code, expected, status in (
                ("INVALID_INPUT", "invalid_input", 422),
                ("INVALID_DATE", "invalid_date", 422),
                ("INCONSISTENT_INPUT", "inconsistent_input", 422),
                ("INTERNAL_ERROR", "internal_error", 503),
        ):
            with self.subTest(raw_code=raw_code):
                with mock.patch.object(engines, "run_engine",
                                       return_value={"ok": False, "code": raw_code,
                                                     "error": "  引擎拒绝  "}):
                    with self.assertRaises(DivinationKitError) as cm:
                        engines._call("qimen", {}, 20)
                self.assertEqual(cm.exception.code, expected)
                self.assertEqual(cm.exception.status, status)
                self.assertEqual(cm.exception.message, "引擎拒绝")

    def test_missing_engine_script(self):
        with mock.patch.object(node_runtime, "ENGINES_DIR", Path("/nonexistent-dir")):
            with self.assertRaises(DivinationKitError) as cm:
                node_runtime.run_engine("qimen", {})
        self.assertEqual(cm.exception.code, "engine_unavailable")

    def test_run_engine_rejects_unknown_module(self):
        with self.assertRaises(ValueError):
            node_runtime.run_engine("other", {})


if __name__ == "__main__":
    unittest.main()
