# -*- coding: utf-8 -*-
"""R13：divination_kit 排盘 adapter 回归测试。

覆盖：
  * 固定 lines 的 kit golden 对照（六爻卦名/变卦/世应/纳甲/六亲/六神；奇门局/九宫）；
  * 铜钱 1/6 映射、概率分布与 CSPRNG 来源；
  * Node 缺失/错误/超时的中文错误映射（不 500）；
  * /cast /liuyao /qimen HTTP 路由与 _build_divination_payload / 本地解读兼容；
  * 旧引擎与 kit 相同/不一致/不可用三种兼容分支。

运行：
    python3 -B -m unittest qc_board.tests.test_divination_kit_adapter -v
或：
    python3 -B qc_board/tests/test_divination_kit_adapter.py -v
"""
import copy
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
if BOARD_ROOT not in sys.path:
    sys.path.insert(0, BOARD_ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ai_diagnose  # noqa: E402
import ai_core  # noqa: E402
import ai_narrative_fixtures as F  # noqa: E402
import divination_kit as kit  # noqa: E402
import divination_kit_adapter as adapter  # noqa: E402
from test_ai_http import _HttpBase  # noqa: E402

DivinationError = adapter._legacy.DivinationError

QUESTION = "这个项目收益如何？"
LINES = [9, 7, 8, 9, 7, 8]
TIME = "2026-12-27 12:00"
ISO = "2026-12-27T12:00:00+08:00"
QIMEN_QUESTION = "今天财运如何"


def _kit_liuyao():
    return kit.cast_liuyao(question=QUESTION, time=ISO, lines=LINES)


def _kit_qimen():
    return kit.cast_qimen(time=ISO)


def _liuyao_art(**kw):
    params = {"lines": LINES, "method": "manual", "created_at": TIME}
    params.update(kw)
    return adapter.compute_liuyao(QUESTION, **params)


def _qimen_art(**kw):
    params = {"local_datetime": TIME}
    params.update(kw)
    return adapter.compute_qimen(QIMEN_QUESTION, **params)


# --------------------------------------------------------------------------- #
# 一、六爻 kit golden 对照
# --------------------------------------------------------------------------- #
class LiuyaoKitGoldenTest(unittest.TestCase):

    def test_liuyao_fixed_lines_matches_kit_chart(self):
        """固定 lines 的六爻盘面逐项与 kit 原始输出（及显式 golden）一致。"""
        kd = _kit_liuyao()
        self.assertTrue(kd.get("ok"))
        kchart = kd["board"]["chart"]
        kp, kc = kchart["primary"], kchart["changed"]
        art = _liuyao_art()
        can = art["canonical"]

        self.assertEqual(art["schema"], "qc.divination/1")
        self.assertEqual(art["kind"], "liuyao")
        self.assertTrue(art["engine_version"].startswith("divination_kit/"))
        self.assertEqual(art["created_at"], ISO)
        self.assertEqual(can["source"], "divination_kit")
        self.assertEqual(can["cast"]["source"], "divination_kit")
        self.assertEqual(can["cast"]["mode"], "manual")
        self.assertEqual([x["four"] for x in can["cast"]["lines"]], LINES)
        self.assertEqual([x["position"] for x in can["cast"]["lines"]], [1, 2, 3, 4, 5, 6])

        # 本卦：卦名/宫/世应/六冲六合与 kit 一致，并锁定用户熟悉的 golden。
        ben = can["ben_gua"]
        self.assertEqual(ben["name"], kp["name"])
        self.assertEqual(ben["name"], "兑为泽")
        self.assertEqual(ben["palace"], kp["palace"])
        self.assertEqual(ben["palace"], "兑")
        self.assertEqual(ben["upper_trigram"], kp["upperTrigram"])
        self.assertEqual(ben["lower_trigram"], kp["lowerTrigram"])
        self.assertEqual(ben["shi_line"], kp["shi"])
        self.assertEqual(ben["shi_line"], 6)
        self.assertEqual(ben["ying_line"], kp["ying"])
        self.assertEqual(ben["ying_line"], 3)
        self.assertIs(ben["six_chong"], bool(kp["relations"]["liuChong"]))
        self.assertIs(ben["six_chong"], True)
        self.assertIs(ben["six_he"], bool(kp["relations"]["liuHe"]))
        self.assertIs(ben["six_he"], False)

        # 纳甲、六亲、六神、世应、旬空、动爻逐爻与 kit 对齐。
        golden_najia = ["丁巳", "丁卯", "丁丑", "丁亥", "丁酉", "丁未"]
        golden_liuqin = ["官鬼", "妻财", "父母", "子孙", "兄弟", "父母"]
        golden_spirits = ["青龙", "朱雀", "勾陈", "螣蛇", "白虎", "玄武"]
        self.assertEqual(len(ben["lines"]), 6)
        for i, (line, kline) in enumerate(zip(ben["lines"], kp["lines"])):
            self.assertEqual(line["position"], i + 1)
            self.assertEqual(line["position"], kline["position"])
            self.assertEqual(line["stem"], kline["gan"])
            self.assertEqual(line["branch"], kline["zhi"])
            self.assertEqual(line["stem"] + line["branch"], golden_najia[i])
            self.assertEqual(line["element"], kline["wuxing"])
            self.assertEqual(line["relative"], kline["liuqin"])
            self.assertEqual(line["relative"], golden_liuqin[i])
            # kit 的“腾蛇”在旧口径里是“螣蛇”，其余六神同名。
            expected_spirit = "螣蛇" if kline["liushen"] == "腾蛇" else kline["liushen"]
            self.assertEqual(line["six_spirit"], expected_spirit)
            self.assertEqual(line["six_spirit"], golden_spirits[i])
            self.assertEqual(line["value"], kline["value"])
            self.assertEqual(line["polarity"], 1 if kline["yinYang"] == "阳" else 0)
            self.assertIs(line["moving"], kline["moving"])
            self.assertEqual(line["is_shi"], kline["shiYing"] == "世")
            self.assertEqual(line["is_ying"], kline["shiYing"] == "应")
            self.assertEqual(line["xunkong"], bool(kline["void"]))
            self.assertEqual(line["month_po"], bool(kline["flags"]["monthBreak"]))
            self.assertEqual(line["month_he"], bool(kline["flags"]["monthCombine"]))
            self.assertEqual(line["day_chong"], bool(kline["flags"]["dayClash"]))
            self.assertEqual(line["day_he"], bool(kline["flags"]["dayCombine"]))
        self.assertEqual([x["moving"] for x in ben["lines"]],
                         [True, False, False, True, False, False])
        self.assertEqual([x["position"] for x in ben["lines"] if x["is_shi"]], [6])
        self.assertEqual([x["position"] for x in ben["lines"] if x["is_ying"]], [3])
        self.assertEqual([x["position"] for x in ben["lines"] if x["xunkong"]], [5])

        # 变卦：卦名/宫与 kit 一致；动爻的化回头生/化空由 kit change 映射。
        bian = can["bian_gua"]
        self.assertEqual(bian["name"], kc["name"])
        self.assertEqual(bian["name"], "坎为水")
        self.assertEqual(bian["palace"], kc["palace"])
        self.assertEqual(bian["palace"], "坎")
        self.assertEqual(bian["upper_trigram"], kc["upperTrigram"])
        self.assertEqual(bian["lower_trigram"], kc["lowerTrigram"])
        golden_bian_najia = ["戊寅", "戊辰", "戊午", "戊申", "戊戌", "戊子"]
        golden_bian_liuqin = ["妻财", "父母", "官鬼", "兄弟", "父母", "子孙"]
        for i, (line, kline, kprimary) in enumerate(zip(bian["lines"], kc["lines"], kp["lines"])):
            self.assertEqual(line["position"], i + 1)
            self.assertEqual(line["stem"], kline["gan"])
            self.assertEqual(line["branch"], kline["zhi"])
            self.assertEqual(line["stem"] + line["branch"], golden_bian_najia[i])
            self.assertEqual(line["relative"], kline["liuqin"])
            self.assertEqual(line["relative"], golden_bian_liuqin[i])
            self.assertIs(line["from_moving"], bool(kline["fromMoving"]))
            self.assertEqual(line["from_moving"], bool(kprimary["moving"]))
            if kline["fromMoving"]:
                rel = (kprimary.get("change") or {}).get("relation")
                expected_ht = {"huitouSheng": "sheng", "huitouKe": "ke"}.get(rel, "none")
                self.assertEqual(line["hui_tou"], expected_ht)
                self.assertEqual(line["hua_kong"], bool(kline["void"]))
            else:
                self.assertEqual(line["hui_tou"], "none")
        self.assertEqual([x["from_moving"] for x in bian["lines"]],
                         [True, False, False, True, False, False])
        self.assertEqual([x["hui_tou"] for x in bian["lines"]],
                         ["sheng", "none", "none", "sheng", "none", "none"])
        self.assertIs(bian["lines"][3]["hua_kong"], True)
        # kit 未输出化进/化退/化墓/化绝，不伪造。
        for line in bian["lines"]:
            for key in ("hua_jin", "hua_tui", "hua_mu", "hua_jue"):
                self.assertIsNone(line[key], key)

        # 历法四柱/旬空/建除与 kit 一致。
        kcal = kd["board"]["calendar"]
        cal = can["calendar"]
        self.assertEqual(cal["asked_at"], ISO)
        self.assertEqual(cal["effective_date"], "2026-12-27")
        self.assertEqual(cal["year_pillar"], kcal["yearGanzhi"])
        self.assertEqual(cal["month_pillar"], kcal["monthGanzhi"])
        self.assertEqual(cal["day_pillar"], kcal["dayGanzhi"])
        self.assertEqual(cal["hour_pillar"], kcal["timeGanzhi"])
        self.assertEqual(cal["day_pillar"], "乙亥")
        self.assertEqual(cal["hour_pillar"], "壬午")
        self.assertEqual(cal["month_branch"], "子")
        self.assertEqual(cal["day_branch"], "亥")
        self.assertEqual(cal["day_stem"], "乙")
        self.assertEqual(cal["day_xun_kong"], ["申", "酉"])
        self.assertEqual(cal["zhixing"], "闭")


# --------------------------------------------------------------------------- #
# 二、奇门 kit golden 对照
# --------------------------------------------------------------------------- #
class QimenKitGoldenTest(unittest.TestCase):

    def test_qimen_fixed_time_matches_kit_palaces_and_ju(self):
        """固定时间奇门：局/旬/值符值使/九宫关键字段与 kit 原始输出一致。"""
        kd = _kit_qimen()
        self.assertTrue(kd.get("ok"))
        kb = kd["board"]
        art = _qimen_art()
        can = art["canonical"]

        self.assertEqual(art["schema"], "qc.divination/1")
        self.assertEqual(art["kind"], "qimen")
        self.assertEqual(can["source"], "divination_kit")
        self.assertEqual(can["time"]["asked_at"], ISO)
        self.assertEqual(can["time"]["effective_date"], "2026-12-27")

        # 局式与历法。
        ju = can["ju"]
        self.assertEqual(ju["dun"], "yang")
        self.assertEqual(ju["dun_label"], "阳遁")
        self.assertEqual(ju["number"], 4)
        self.assertEqual(ju["yuan"], "xia")
        self.assertEqual(ju["yuan_label"], "下元")
        self.assertEqual(ju["name"], "阳遁4局下元")
        self.assertEqual(ju["method"], "chaibu")
        self.assertEqual(ju["yuan_head"], kb["xun_shou"])
        self.assertEqual(ju["yuan_head"], "甲戌")
        cal = can["calendar"]
        self.assertEqual(cal["year_pillar"], kb["four_pillars"]["year"])
        self.assertEqual(cal["month_pillar"], kb["four_pillars"]["month"])
        self.assertEqual(cal["day_pillar"], kb["four_pillars"]["day"])
        self.assertEqual(cal["hour_pillar"], kb["four_pillars"]["hour"])
        self.assertEqual(cal["year_pillar"], "丙午")
        self.assertEqual(cal["month_pillar"], "庚子")
        self.assertEqual(cal["day_pillar"], "乙亥")
        self.assertEqual(cal["hour_pillar"], "壬午")
        self.assertEqual(cal["jieqi"], kb["solar_term"]["name"])
        self.assertEqual(cal["jieqi"], "冬至")
        self.assertEqual(cal["jingqi_time"], "2026-12-22T04:50:14+08:00")

        # 旬首、旬空与值符值使落宫。
        xun = can["xun"]
        self.assertEqual(xun["xun_shou"], kb["xun_shou"])
        self.assertEqual(xun["hidden_instrument"], kb["fu_shou"])
        self.assertEqual(xun["day_xun_kong"], kb["void"]["day"])
        self.assertEqual(xun["hour_xun_kong"], kb["void"]["hour"])
        self.assertEqual(xun["xun_shou"], "甲戌")
        self.assertEqual(xun["hidden_instrument"], "己")
        self.assertEqual(xun["day_xun_kong"], ["申", "酉"])
        self.assertEqual(xun["hour_xun_kong"], ["申", "酉"])

        zf, zs = can["value"]["zhi_fu"], can["value"]["zhi_shi"]
        self.assertEqual(zf["star"], kb["zhi_fu"]["star"])
        self.assertEqual(zf["palace"], kb["zhi_fu"]["palace"])
        self.assertEqual(zf["in_center"], kb["zhi_fu"]["in_center"])
        self.assertEqual(zs["door"], kb["zhi_shi"]["door"])
        self.assertEqual(zs["palace"], kb["zhi_shi"]["palace"])
        self.assertEqual(zs["in_center"], kb["zhi_shi"]["in_center"])
        self.assertEqual(zf["star"], "天禽")
        self.assertEqual(zf["original_palace"], "中5")
        self.assertEqual(zf["landing_palace"], "艮8")
        self.assertEqual(zf["by_hour_stem"], "壬")
        self.assertEqual(zf["palace"], 8)
        self.assertIs(zf["in_center"], False)
        self.assertEqual(zs["door"], "死门")
        self.assertEqual(zs["original_palace"], "中5")
        self.assertEqual(zs["landing_palace"], "巽4")
        self.assertEqual(zs["palace"], 4)
        self.assertIs(zs["in_center"], False)

        # 九宫：9 宫齐全、每宫字段与 kit 逐项对齐（含天禽寄宫/同宫拼接）。
        palaces = can["palaces"]
        self.assertEqual(len(palaces), 9)
        self.assertEqual([p["no"] for p in palaces], [1, 2, 3, 4, 5, 6, 7, 8, 9])
        by_no = {p["no"]: p for p in palaces}
        for kp in kb["palaces"]:
            p = by_no[kp["palace"]]
            self.assertEqual(p["name"], kp["name"])
            self.assertEqual(p["earth_stem"], kp["earth_stem"])
            if kp["palace"] == 5:
                # 中五宫无独立门神/星，天禽寄宫到值符落宫并打标（同旧盘约定）。
                self.assertIsNone(p["deity"])
                self.assertIsNone(p["door"])
                self.assertEqual(p["sky_stems"], [])
                self.assertEqual(p["star"], [])
                continue
            self.assertEqual(p["deity"], kp["deity"] or None)
            self.assertEqual(p["door"], kp["door"])
            expected_sky = [kp["heaven_stem"]]
            expected_star = [kp["star"]]
            if kp.get("ji_stem"):
                expected_sky.append(kp["ji_stem"])
            if kp.get("ji_star"):
                expected_star.insert(0, kp["ji_star"])
            self.assertEqual(p["sky_stems"], expected_sky)
            self.assertEqual(p["star"], expected_star)

        # 关键宫位 golden：值符落艮 8（与天禽/天芮同宫）、值使落巽 4、空亡坤 2/兑 7。
        p8 = by_no[8]
        self.assertEqual(p8["name"], "艮")
        self.assertEqual(p8["deity"], "值符")
        self.assertEqual(p8["sky_stems"], ["丙", "己"])
        self.assertEqual(p8["star"], ["天禽", "天芮"])
        self.assertEqual(p8["door"], "杜门")
        self.assertEqual(p8["earth_stem"], "壬")
        self.assertEqual(p8["flags"], ["禽芮同宫", "值符落宫"])
        self.assertEqual(by_no[4]["flags"], ["值使落宫"])
        self.assertEqual(by_no[2]["flags"], ["空亡"])
        self.assertEqual(by_no[7]["flags"], ["空亡"])
        self.assertEqual(by_no[5]["flags"], ["天禽寄艮8"])
        for no in (1, 3, 6, 9):
            self.assertEqual(by_no[no]["flags"], [], no)
        # UI（qimenPalace/renderQimenBody）依赖的标记齐全。
        all_flags = [f for p in palaces for f in p["flags"]]
        for mark in ("值符", "值使", "空亡"):
            self.assertTrue(any(mark in f for f in all_flags), mark)

        # 中宫寄宫字段与 kit 一致；马星不伪造；倾向为空。
        center = can["center"]
        self.assertEqual(center["ji_gong"], kb["center"]["ji_gong"])
        self.assertEqual(center["ji_gong_palace"], kb["center"]["ji_gong_palace"])
        self.assertEqual(center["ji_gong"], "艮")
        self.assertEqual(center["ji_gong_palace"], 8)
        self.assertIsNone(can["ma_xing"])
        self.assertIsNone(can.get("tendency"))
        self.assertNotIn("马星", " ".join(e["text"] for e in can["evidence"]))
        self.assertEqual([e["id"] for e in can["evidence"]], ["E1", "E2", "E3", "E4", "E5"])
        for ev in can["evidence"]:
            self.assertEqual(ev["source"], "divination_kit")
        self.assertTrue(can["evidence"][0]["text"].startswith("局式：阳遁四局下元"))
        self.assertEqual(art["display"]["tone"], "neutral")
        self.assertIn("仅供参看", art["display"]["tone_label"])
        self.assertIn("阳遁四局下元", art["display"]["title"])
        self.assertIn("九宫", [s["title"] for s in art["display"]["sections"]])

    def test_qimen_central_palace_policy_in_center(self):
        """值符/值使入中：按 kit 归一口径落坤 2，并保留入中说明与人工复核标记。"""
        # 值符入中：天禽落坤 2，值使落坎 1。
        zf_in = _qimen_art(local_datetime="2026-01-01 06:30")
        can = zf_in["canonical"]
        zf, zs = can["value"]["zhi_fu"], can["value"]["zhi_shi"]
        self.assertIs(zf["in_center"], True)
        self.assertEqual(zf["palace"], 2)
        self.assertEqual(zf["landing_palace"], "坤2")
        self.assertEqual(zs["palace"], 1)
        by_no = {p["no"]: p for p in can["palaces"]}
        self.assertEqual(by_no[2]["flags"], ["禽芮同宫", "值符落宫", "空亡"])
        self.assertEqual(by_no[1]["flags"], ["值使落宫"])
        self.assertEqual(by_no[5]["flags"], ["天禽寄坤2"])
        self.assertEqual(by_no[7]["flags"], ["空亡"])
        self.assertIs(can["policy"]["needs_expert_review"], True)
        self.assertIsNone(can["ma_xing"])

        # 值使入中：值使落坤 2，值符落离 9。
        zs_in = _qimen_art(local_datetime="2026-01-01 14:30")
        can = zs_in["canonical"]
        zf, zs = can["value"]["zhi_fu"], can["value"]["zhi_shi"]
        self.assertIs(zs["in_center"], True)
        self.assertEqual(zs["palace"], 2)
        self.assertEqual(zs["landing_palace"], "坤2")
        self.assertEqual(zf["palace"], 9)
        by_no = {p["no"]: p for p in can["palaces"]}
        self.assertEqual(by_no[2]["flags"], ["值使落宫", "空亡"])
        self.assertEqual(by_no[9]["flags"], ["禽芮同宫", "值符落宫"])
        self.assertEqual(by_no[5]["flags"], ["天禽寄离9"])
        self.assertEqual(by_no[7]["flags"], ["空亡"])

        # 旧奇门引擎不应被调用（奇门只来自 kit）。
        with mock.patch.object(adapter._legacy, "compute_qimen",
                               wraps=adapter._legacy.compute_qimen) as old_spy:
            _qimen_art(local_datetime=TIME)
        old_spy.assert_not_called()


# --------------------------------------------------------------------------- #
# 三、铜钱映射 / 概率 / CSPRNG
# --------------------------------------------------------------------------- #
class CoinTossTest(unittest.TestCase):

    def test_cast_coins_one_and_six_mapping(self):
        with mock.patch.object(kit, "toss_coins", wraps=kit.toss_coins) as spy:
            one = adapter.cast_coins(1)
            six = adapter.cast_coins(6)
        self.assertEqual(spy.call_count, 2)
        self.assertEqual([c.args[0] for c in spy.call_args_list], [1, 6])
        self.assertEqual(len(one), 1)
        self.assertEqual(len(six), 6)
        rows = one + six
        for idx, row in enumerate(rows):
            self.assertEqual(set(row.keys()), {"position", "coins", "backs", "four"})
            self.assertIsInstance(row["position"], int)
            self.assertIsInstance(row["coins"], list)
            self.assertEqual(len(row["coins"]), 3)
            for coin in row["coins"]:
                self.assertIs(type(coin), int)
                self.assertIn(coin, (0, 1))
            self.assertEqual(row["backs"], sum(row["coins"]))
            self.assertIn(row["backs"], (0, 1, 2, 3))
            self.assertEqual(row["four"], 6 + row["backs"])
            self.assertIn(row["four"], (6, 7, 8, 9))
        self.assertEqual([r["position"] for r in one], [1])
        self.assertEqual([r["position"] for r in six], [1, 2, 3, 4, 5, 6])
        # 铜钱/四值映射：一背两字=少阳7，两背一字=少阴8，三背=老阳9，三字=老阴6。
        for bad in (0, 2, 7, -1, True, False, "6", 1.0, None):
            with self.assertRaises(DivinationError) as ctx:
                adapter.cast_coins(bad)
            self.assertEqual(ctx.exception.code, "bad_request")

    def test_cast_coins_distribution_matches_four_values(self):
        """三个公平铜钱（各 1/2）的四值理论分布：6:1/8, 7:3/8, 8:3/8, 9:1/8。"""
        total = 3600
        counts = Counter()
        for _ in range(total // 6):
            for row in adapter.cast_coins(6):
                counts[row["four"]] += 1
        self.assertEqual(sum(counts.values()), total)
        for four, expected in ((6, 0.125), (7, 0.375), (8, 0.375), (9, 0.125)):
            # 3600 样本下允许 ±0.05 的宽松统计波动（>6σ），只验证无系统性偏差。
            self.assertAlmostEqual(counts[four] / float(total), expected, delta=0.05,
                                   msg="four=%d counts=%d" % (four, counts[four]))

    def test_toss_source_is_csprng(self):
        """kit 铜钱必须使用 secrets（CSPRNG），不得走可预测 random。"""
        src = inspect.getsource(kit.toss_coins)
        self.assertIn("secrets.randbits(1)", src)
        self.assertIn("secrets.token_hex(16)", src)
        self.assertNotIn("random.", src)
        self.assertNotIn("random(", src)
        # adapter 的 cast_coins 走 kit.toss_coins（不自行生成随机数）。
        self.assertIn("_kit.toss_coins", inspect.getsource(adapter.cast_coins))

    def test_cast_coins_malformed_toss_is_engine_failed(self):
        with mock.patch.object(kit, "toss_coins", return_value={"throws": []}):
            with self.assertRaises(DivinationError) as ctx:
                adapter.cast_coins(1)
        self.assertEqual(ctx.exception.code, "engine_failed")


# --------------------------------------------------------------------------- #
# 四、Node 缺失 / 错误映射
# --------------------------------------------------------------------------- #
class NodeRuntimeTest(unittest.TestCase):

    def test_locate_node_override_and_missing(self):
        node = adapter.locate_node()
        self.assertIsInstance(node, str)
        self.assertTrue(os.path.isfile(node), node)
        tmp = tempfile.mkdtemp(prefix="qc_node_")
        try:
            fake = os.path.join(tmp, "fake-node")
            with open(fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(fake, 0o755)
            with mock.patch.dict(os.environ, {"DIVINATION_KIT_NODE": fake}):
                self.assertEqual(adapter.locate_node(), fake)
            missing = os.path.join(tmp, "definitely-missing-node")
            with mock.patch.dict(os.environ, {"DIVINATION_KIT_NODE": missing}):
                with self.assertRaises(kit.DivinationKitError) as ctx:
                    adapter.locate_node()
                self.assertEqual(ctx.exception.code, "engine_unavailable")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_node_missing_maps_to_chinese_divination_error(self):
        missing = "/definitely/not/a/node-for-r13-test"
        with mock.patch.dict(os.environ, {"DIVINATION_KIT_NODE": missing}):
            # 铜钱不依赖 Node，仍可用。
            self.assertEqual(len(adapter.cast_coins(1)), 1)
            for label, call in (
                    ("qimen", lambda: _qimen_art()),
                    ("liuyao-manual", lambda: _liuyao_art()),
                    ("liuyao-auto", lambda: adapter.compute_liuyao(QUESTION, created_at=TIME))):
                with self.subTest(label=label):
                    with self.assertRaises(DivinationError) as ctx:
                        call()
                    exc = ctx.exception
                    self.assertEqual(exc.code, "engine_unavailable")
                    self.assertIn("排盘引擎", str(exc))
                    self.assertIn("Node", str(exc))
                    self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in str(exc)))

    def test_kit_engine_errors_map_to_divination_error(self):
        cases = (
            ("engine_timeout", "超时"),
            ("engine_failed", "执行失败"),
            ("engine_bad_json", "数据格式异常"),
            ("engine_unavailable", "Node.js"),
        )
        for code, token in cases:
            with self.subTest(code=code):
                err = kit.DivinationKitError("模拟 kit 错误", code=code, status=503)
                with mock.patch.object(kit, "cast_qimen", side_effect=err):
                    with self.assertRaises(DivinationError) as ctx:
                        _qimen_art()
                exc = ctx.exception
                self.assertEqual(exc.code, code)
                self.assertIn(token, str(exc))
                # 未知 kit 错误统一为 engine_failed，不泄露 500。
                with mock.patch.object(kit, "cast_qimen",
                                       side_effect=kit.DivinationKitError("boom", code="weird")):
                    with self.assertRaises(DivinationError) as ctx2:
                        _qimen_art()
                self.assertEqual(ctx2.exception.code, "engine_failed")

    def test_liuyao_kit_engine_error_maps(self):
        err = kit.DivinationKitError("模拟超时", code="engine_timeout", status=503)
        with mock.patch.object(kit, "cast_liuyao", side_effect=err):
            with self.assertRaises(DivinationError) as ctx:
                _liuyao_art()
        self.assertEqual(ctx.exception.code, "engine_timeout")
        self.assertIn("超时", str(ctx.exception))


# --------------------------------------------------------------------------- #
# 五、旧引擎与 kit 兼容分支
# --------------------------------------------------------------------------- #
class AdapterImportPathTest(unittest.TestCase):

    def test_import_with_only_board_dir_on_sys_path(self):
        """生产独立启动 board.py 时只有 board 目录在 sys.path，adapter 仍能找到仓库根的 divination_kit。"""
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        code = ("import sys; sys.path.insert(0, %r); "
                "import divination_kit_adapter as a; "
                "print(a._kit.__file__); "
                "print(a.locate_node())" % BOARD_ROOT)
        proc = subprocess.run([sys.executable, "-B", "-c", code],
                              cwd=tempfile.gettempdir(), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=30)
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, stderr)
        lines = [x for x in stdout.splitlines() if x.strip()]
        self.assertEqual(len(lines), 2, stdout)
        self.assertTrue(lines[0].endswith(os.path.join("divination_kit", "__init__.py")), lines[0])
        self.assertTrue(os.path.isfile(lines[1]), lines[1])


class LegacyCompatBranchTest(unittest.TestCase):

    def test_same_chart_reuses_legacy_business_and_display(self):
        old = adapter._legacy.compute_liuyao(
            QUESTION, lines=[{"four": v} for v in LINES], method="manual",
            created_at=ISO)
        art = _liuyao_art()
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "match")
        self.assertEqual(can["compat"]["legacy_business"], "reused")
        self.assertEqual(can["compat"]["diffs"], [])
        # 业务字段（问题类型/用神/倾向/证据/展示）沿用旧 engine，保持用户熟悉的倾向。
        self.assertEqual(can["tendency"], old["canonical"]["tendency"])
        self.assertEqual(can["tendency"]["tier"], "偏有利")
        self.assertEqual(can["tendency"]["score"], 5)
        self.assertEqual(can["yong_shen"], old["canonical"]["yong_shen"])
        self.assertEqual(can["question_type"], old["canonical"]["question_type"])
        self.assertEqual(can["question_type"], "roi")
        self.assertEqual(can["evidence"], old["canonical"]["evidence"])
        # 兼容分支保留旧展示语义，并追加 kit 专业盘解 9 节（旧对象不被修改）。
        display = art["display"]
        for key in ("title", "subtitle", "tone", "tone_label", "evidence"):
            self.assertEqual(display[key], old["display"][key], key)
        old_sections = old["display"]["sections"]
        self.assertEqual(display["sections"][:len(old_sections)], old_sections)
        extra = display["sections"][len(old_sections):]
        # R16：专业盘解 9 节；R18：旧盘无「说明」节时末尾追加 1 个汇总说明节。
        self.assertEqual(len(extra), 10)
        prof = extra[:9]
        self.assertTrue(all(s["title"].startswith("专业盘解 · ") for s in prof))
        self.assertTrue(all(isinstance(s["lines"], list) and s["lines"] for s in prof))
        for s in prof:
            for line in s["lines"]:
                self.assertNotIn("非命结论", line)
        self.assertEqual(extra[-1]["title"], "说明")
        self.assertEqual(extra[-1]["lines"], [
            "注：以上专业盘解均为传统规则机械推导；口径差异与边界说明仅作提示，均为非命结论。"])
        self.assertEqual(len(can["professional"]["sections"]), 9)
        self.assertEqual(art["display"]["tone"], "favorable")
        self.assertIn("偏有利", art["display"]["tone_label"])
        # 盘面/历法仍以 kit 映射为准（并非直接返回旧 canonical）。
        self.assertEqual(can["ben_gua"]["name"], "兑为泽")
        self.assertEqual(can["calendar"]["day_pillar"], "乙亥")
        self.assertEqual(can["source"], "divination_kit")

    def test_compat_helper_detects_chart_calendar_and_line_diffs(self):
        art = _liuyao_art()
        new_c = {"ben_gua": art["canonical"]["ben_gua"],
                 "bian_gua": art["canonical"]["bian_gua"],
                 "calendar": art["canonical"]["calendar"]}
        old_c = adapter._legacy.compute_liuyao(
            QUESTION, lines=[{"four": v} for v in LINES], method="manual",
            created_at=ISO)["canonical"]
        self.assertEqual(adapter._liuyao_compat_mismatches(new_c, old_c), [])
        cases = (
            ("本卦卦名", lambda c: c["ben_gua"].__setitem__("name", "乾为天")),
            ("本卦第1爻", lambda c: c["ben_gua"]["lines"][0].__setitem__("branch", "午")),
            ("变卦卦名", lambda c: c["bian_gua"].__setitem__("name", "乾为天")),
            ("历法日柱", lambda c: c["calendar"].__setitem__("day_pillar", "甲子")),
            ("历法旬空", lambda c: c["calendar"].__setitem__("day_xun_kong", ["戌", "亥"])),
        )
        for label, mutate in cases:
            with self.subTest(label=label):
                broken = copy.deepcopy(old_c)
                mutate(broken)
                diffs = adapter._liuyao_compat_mismatches(new_c, broken)
                self.assertTrue(diffs, label)
                self.assertTrue(any(label in d for d in diffs), (label, diffs))

    def test_mismatch_does_not_reuse_legacy_tendency_or_display(self):
        old = adapter._legacy.compute_liuyao(
            QUESTION, lines=[{"four": v} for v in LINES], method="manual",
            created_at=ISO)
        old = copy.deepcopy(old)
        old["canonical"]["ben_gua"]["name"] = "乾为天"
        old["canonical"]["tendency"] = {"tier": "偏不利", "score": -5, "score_capped": -5,
                                       "ruleset": "LY-1.0.0"}
        old["canonical"]["evidence"] = [{"id": "E1", "rule_id": "OLD", "category": "score",
                                        "target_line": 1, "delta": -5, "polarity": "negative",
                                        "text": "旧规则证据", "source": "LY-1.0.0"}]
        old["display"]["tone"] = "unfavorable"
        old["display"]["tone_label"] = "偏不利"
        old["display"]["title"] = "旧标题（不应出现）"
        with mock.patch.object(adapter._legacy, "compute_liuyao", return_value=old):
            art = _liuyao_art()
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "mismatch")
        self.assertEqual(can["compat"]["legacy_business"], "not_reused")
        self.assertTrue(can["compat"]["diffs"])
        self.assertTrue(any("本卦卦名" in d for d in can["compat"]["diffs"]))
        # kit 盘面保持不变；旧倾向/用神/问题类型/证据/展示全部不沿用。
        self.assertEqual(can["ben_gua"]["name"], "兑为泽")
        self.assertIsNone(can["tendency"])
        self.assertIsNone(can["yong_shen"])
        self.assertIsNone(can["question_type"])
        self.assertEqual(can["question_type_hits"], [])
        self.assertTrue(can["evidence"])
        self.assertEqual([e["id"] for e in can["evidence"]], ["E1", "E2", "E3", "E4", "E5", "E6"])
        for ev in can["evidence"]:
            self.assertEqual(ev["source"], "divination_kit")
            self.assertNotEqual(ev["text"], "旧规则证据")
        self.assertNotIn("偏不利", json.dumps(can, ensure_ascii=False))
        self.assertNotEqual(art["display"]["title"], "旧标题（不应出现）")
        self.assertEqual(art["display"]["title"], "兑为泽（变 坎为水）")
        self.assertEqual(art["display"]["tone"], "neutral")
        self.assertIn("仅供参看", art["display"]["tone_label"])
        self.assertIn("用神/倾向", " ".join(
            line for s in art["display"]["sections"] for line in s["lines"]))
        self.assertIn("仅供参看", json.dumps(art["display"], ensure_ascii=False))

        # 不一致分支进入 AI payload 时不得输出有利/不利倾向，证据来自 kit。
        payload = ai_diagnose._build_divination_payload(art, "liuyao")
        self.assertIsNone(payload["tone"])
        self.assertIsNone(payload["tone_label"])
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5", "E6"])
        self.assertTrue(all(e["text"] != "旧规则证据" for e in payload["evidence"]))
        self.assertEqual(ai_diagnose._divination_tone(art), (None, None))
        # R16：本地叙事生成器已删除；用无倾向的静态合法 fixture 校验该盘面输出。
        ln = F.qimen_narrative()
        ok, _cleaned, code = ai_diagnose.validate_narrative(art, json.dumps(ln, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_unavailable_legacy_engine_falls_back_to_kit_only(self):
        with mock.patch.object(adapter._legacy, "compute_liuyao",
                               side_effect=RuntimeError("legacy boom")):
            art = _liuyao_art()
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "unavailable")
        self.assertEqual(can["compat"]["legacy_business"], "not_reused")
        self.assertEqual(can["compat"]["diffs"], [
            "旧规则引擎不可用或输出不完整，未沿用旧问题类型/用神/倾向。"])
        self.assertEqual(can["ben_gua"]["name"], "兑为泽")
        self.assertIsNone(can["tendency"])
        self.assertIsNone(can["yong_shen"])
        self.assertIsNone(can["question_type"])
        self.assertTrue(all(e["source"] == "divination_kit" for e in can["evidence"]))
        self.assertEqual(art["display"]["tone"], "neutral")
        self.assertIn("仅供参看", art["display"]["tone_label"])
        payload = ai_diagnose._build_divination_payload(art, "liuyao")
        self.assertIsNone(payload["tone"])
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5", "E6"])

    def test_static_hexagram_matches_legacy_without_moving_line(self):
        """静卦（无动爻）：kit changed=None 时合成静态变卦，仍可与旧引擎匹配。"""
        lines = [7, 8, 7, 8, 7, 8]
        art = adapter.compute_liuyao(QUESTION, lines=lines, method="manual", created_at=TIME)
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "match")
        self.assertEqual(can["compat"]["legacy_business"], "reused")
        ben, bian = can["ben_gua"], can["bian_gua"]
        self.assertEqual(ben["name"], "水火既济")
        self.assertEqual(bian["name"], ben["name"])
        self.assertEqual([x["position"] for x in ben["lines"] if x["moving"]], [])
        self.assertFalse(any(x["from_moving"] for x in bian["lines"]))
        self.assertTrue(all(x["hui_tou"] == "none" for x in bian["lines"]))
        self.assertEqual(can["tendency"], {"tier": "中性", "score": -2,
                                           "score_capped": -1, "ruleset": "LY-1.0.0"})
        self.assertEqual(art["display"]["tone"], "neutral")


# --------------------------------------------------------------------------- #
# 六、AI payload / 静态合法叙事兼容
# --------------------------------------------------------------------------- #
class AiPayloadCompatTest(unittest.TestCase):

    def test_matching_liuyao_ai_payload_and_static_narrative(self):
        art = _liuyao_art()
        payload = ai_diagnose._build_divination_payload(art, "liuyao")
        self.assertEqual(payload["kind"], "liuyao")
        self.assertEqual(payload["question"], QUESTION)
        self.assertEqual(payload["tone"], "favorable")
        self.assertEqual(payload["tone_label"], "偏有利")
        self.assertEqual(ai_diagnose._divination_tone(art), ("favorable", "偏有利"))
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5", "E6"])
        self.assertEqual([e["id"] for e in payload["evidence"]],
                         [e["id"] for e in art["canonical"]["evidence"]])
        self.assertEqual(payload["canonical"]["ben_gua"]["name"], "兑为泽")
        self.assertEqual(payload["canonical"]["ben_gua"]["palace"], "兑")
        # 变卦在完整 artifact 中保留；AI payload 的 canonical 仅取截断投影。
        self.assertEqual(art["canonical"]["bian_gua"]["name"], "坎为水")
        self.assertEqual(payload["canonical"]["cast"]["lines"][0]["four"], 9)
        ln = F.liuyao_narrative("偏有利")
        self.assertEqual(set(ln.keys()), {"summary", "observations", "next_steps", "caveat"})
        self.assertIsInstance(ln["observations"], list)
        self.assertTrue(ln["observations"])
        ok, cleaned, code = ai_diagnose.validate_narrative(art, json.dumps(ln, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertIsInstance(cleaned, dict)
        msgs = ai_diagnose.build_messages(art)
        self.assertEqual(len(msgs), 2)
        joined = json.dumps(msgs, ensure_ascii=False)
        self.assertIn("兑为泽", joined)
        self.assertNotIn("E1", ln["summary"])

    def test_qimen_ai_payload_has_no_tendency_and_kit_evidence(self):
        art = _qimen_art()
        payload = ai_diagnose._build_divination_payload(art, "qimen")
        self.assertEqual(payload["kind"], "qimen")
        self.assertEqual(payload["question"], QIMEN_QUESTION)
        self.assertIsNone(payload["tone"])
        self.assertIsNone(payload["tone_label"])
        self.assertEqual(ai_diagnose._divination_tone(art), (None, None))
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5"])
        self.assertEqual(len(payload["evidence"]), 5)
        self.assertTrue(all(e["id"].startswith("E") for e in payload["evidence"]))
        self.assertNotIn("马星", json.dumps(payload["evidence"], ensure_ascii=False))
        self.assertEqual(payload["canonical"]["ju"]["name"], "阳遁4局下元")
        self.assertEqual(len(payload["canonical"]["palaces"]), 9)
        self.assertNotIn("display", payload.get("truncated", []))
        ln = F.qimen_narrative()
        self.assertEqual(set(ln.keys()), {"summary", "observations", "next_steps", "caveat"})
        self.assertTrue(ln["observations"])
        ok, _cleaned, code = ai_diagnose.validate_narrative(art, json.dumps(ln, ensure_ascii=False))
        self.assertTrue(ok, code)
        msgs = ai_diagnose.build_messages(art)
        self.assertEqual(len(msgs), 2)
        self.assertIn("阳遁4局下元", json.dumps(msgs, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# 七、HTTP 路由（真实 board.Handler + 临时 board，不触网）
# --------------------------------------------------------------------------- #
class DivinationKitHttpTest(_HttpBase):

    def test_http_cast_one_and_six_uses_kit_toss(self):
        with mock.patch.object(kit, "toss_coins", wraps=kit.toss_coins) as spy:
            j1 = self._ok(self._post("/api/divination/liuyao/cast",
                                     {"count": 1}, cookie=self.primary))
            j6 = self._ok(self._post("/api/divination/liuyao/cast",
                                     {"count": 6}, cookie=self.primary))
        self.assertEqual(spy.call_count, 2)
        self.assertEqual([c.args[0] for c in spy.call_args_list], [1, 6])
        self.assertEqual(j1["count"], 1)
        self.assertEqual(j6["count"], 6)
        self.assertEqual(len(j1["lines"]), 1)
        self.assertEqual(len(j6["lines"]), 6)
        for i, row in enumerate(j6["lines"]):
            self.assertEqual(row["position"], i + 1)
            self.assertEqual(len(row["coins"]), 3)
            self.assertEqual(row["backs"], sum(row["coins"]))
            self.assertEqual(row["four"], 6 + row["backs"])
            self.assertIn(row["four"], (6, 7, 8, 9))
        # 旧校验语义保持不变。
        for bad in ({"count": 2}, {"count": 0}, {"count": "6"}, {"count": True}):
            self._err(self._post("/api/divination/liuyao/cast", bad, cookie=self.primary),
                      400, "bad_request")

    def test_http_liuyao_route_uses_kit_records_and_ai_payload(self):
        # 六爻盘面的日辰会随时钟变化（23:00 换日柱），并影响六爻候选中命中的
        # evidence 条数（如 2026-12-29 只有 E1..E5，2026-12-28 20:00 为 E1..E6）。
        # 本测试断言固定的 6 条证据，故用固定 created_at 冻结日辰，避免跨日偶发失败。
        fixed_created = "2026-12-28T20:00:00+08:00"
        real_compute = adapter.compute_liuyao

        def _compute_with_fixed_day(*args, **kwargs):
            kwargs.setdefault("created_at", fixed_created)
            return real_compute(*args, **kwargs)

        with mock.patch.object(kit, "cast_liuyao", wraps=kit.cast_liuyao) as kit_spy, \
                mock.patch.object(adapter._legacy, "compute_liuyao",
                                  wraps=adapter._legacy.compute_liuyao) as old_spy, \
                mock.patch.object(adapter, "compute_liuyao",
                                  side_effect=_compute_with_fixed_day):
            j = self._ok(self._post("/api/divination/liuyao", {
                "question": QUESTION, "method": "manual", "lines": LINES,
            }, cookie=self.primary))
        self.assertTrue(kit_spy.called)
        self.assertEqual(kit_spy.call_args.kwargs.get("lines"), LINES)
        self.assertEqual(kit_spy.call_args.kwargs.get("mode"), "manual")
        old_spy.assert_called_once()
        rec = j["record"]
        self.assertEqual(rec["kind"], "liuyao")
        self.assertEqual(rec["question"], QUESTION)
        self.assertEqual(rec["ai_status"], "off")
        art = rec["artifact"]
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "match")
        self.assertEqual(can["compat"]["legacy_business"], "reused")
        self.assertEqual(can["ben_gua"]["name"], "兑为泽")
        self.assertEqual(can["bian_gua"]["name"], "坎为水")
        self.assertEqual(can["cast"]["source"], "divination_kit")
        self.assertEqual(can["tendency"]["tier"], "偏有利")
        self.assertTrue(art["display"]["title"])
        # 真实落盘记录仍能驱动 AI payload 与静态合法叙事校验。
        raw = ai_core.get_record("primary", rec["id"])
        self.assertEqual(raw["kind"], "liuyao")
        payload = ai_diagnose._build_divination_payload(raw["artifact"], "liuyao")
        self.assertEqual(payload["tone"], "favorable")
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5", "E6"])
        ln = F.liuyao_narrative("偏有利")
        ok, _cleaned, code = ai_diagnose.validate_narrative(
            raw["artifact"], json.dumps(ln, ensure_ascii=False))
        self.assertTrue(ok, code)

        # 旧前端 /cast 的 {position,coins,backs,four} 可直接回传 /liuyao。
        casts = self._ok(self._post("/api/divination/liuyao/cast", {"count": 6},
                                    cookie=self.primary))["lines"]
        with mock.patch.object(kit, "cast_liuyao", wraps=kit.cast_liuyao) as kit_spy2:
            j2 = self._ok(self._post("/api/divination/liuyao", {
                "question": "旧格式铜钱", "method": "manual", "lines": casts,
            }, cookie=self.primary))
        self.assertTrue(kit_spy2.called)
        kw2 = kit_spy2.call_args.kwargs
        self.assertEqual(kw2.get("coin_lines"), [r["coins"] for r in casts])
        self.assertEqual(kw2.get("mode"), "coins")
        rec2 = j2["record"]
        can2 = rec2["artifact"]["canonical"]
        self.assertEqual(can2["cast"]["mode"], "coins")
        self.assertEqual([r["four"] for r in can2["cast"]["lines"]],
                         [r["four"] for r in casts])
        self.assertEqual(can2["compat"]["legacy"], "match")
        self.assertEqual(rec2["ai_status"], "off")

    def test_http_qimen_route_uses_only_kit_and_ai_payload(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as kit_spy, \
                mock.patch.object(adapter._legacy, "compute_qimen",
                                  wraps=adapter._legacy.compute_qimen) as old_spy:
            j = self._ok(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "local_datetime": TIME,
            }, cookie=self.primary))
        self.assertTrue(kit_spy.called)
        self.assertEqual(kit_spy.call_args.kwargs.get("time"), ISO)
        old_spy.assert_not_called()
        rec = j["record"]
        self.assertEqual(rec["kind"], "qimen")
        self.assertEqual(rec["question"], QIMEN_QUESTION)
        self.assertEqual(rec["ai_status"], "off")
        art = rec["artifact"]
        can = art["canonical"]
        self.assertEqual(can["source"], "divination_kit")
        self.assertEqual(can["ju"]["name"], "阳遁4局下元")
        self.assertEqual(len(can["palaces"]), 9)
        self.assertEqual(can["value"]["zhi_fu"]["palace"], 8)
        self.assertEqual(can["value"]["zhi_fu"]["landing_palace"], "艮8")
        self.assertEqual(can["value"]["zhi_shi"]["landing_palace"], "巽4")
        self.assertEqual(can["palaces"][7]["flags"], ["禽芮同宫", "值符落宫"])
        self.assertIsNone(can["ma_xing"])
        self.assertIsNone(can["tendency"])
        self.assertTrue(art["display"]["title"])
        raw = ai_core.get_record("primary", rec["id"])
        payload = ai_diagnose._build_divination_payload(raw["artifact"], "qimen")
        self.assertIsNone(payload["tone"])
        self.assertEqual(payload["required_evidence_ids"], ["E1", "E2", "E3", "E4", "E5"])
        ln = F.qimen_narrative()
        ok, _cleaned, code = ai_diagnose.validate_narrative(
            raw["artifact"], json.dumps(ln, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_http_node_missing_returns_503_chinese_not_500(self):
        missing = os.path.join(self.tmp, "no-such-node")
        with mock.patch.dict(os.environ, {"DIVINATION_KIT_NODE": missing}):
            j = self._err(self._post("/api/divination/qimen", {"question": QIMEN_QUESTION},
                                     cookie=self.primary), 503, "engine_unavailable")
            self.assertIn("排盘引擎", j["error"]["message"])
            self.assertIn("Node", j["error"]["message"])
            j = self._err(self._post("/api/divination/liuyao", {
                "question": QUESTION, "method": "manual", "lines": LINES,
            }, cookie=self.primary), 503, "engine_unavailable")
            self.assertIn("Node", j["error"]["message"])
            self._err(self._post("/api/divination/liuyao", {
                "question": QUESTION, "method": "auto",
            }, cookie=self.primary), 503, "engine_unavailable")
            # /cast 是纯 CSPRNG 铜钱，不需要 Node，仍应成功。
            cast = self._ok(self._post("/api/divination/liuyao/cast", {"count": 1},
                                       cookie=self.primary))
            self.assertEqual(len(cast["lines"]), 1)
            # 失败请求不落盘。
            self.assertEqual(self._history()["total"], 0)

    def test_http_engine_errors_map_to_503_json(self):
        err = kit.DivinationKitError("模拟超时", code="engine_timeout", status=503)
        with mock.patch.object(kit, "cast_qimen", side_effect=err):
            j = self._err(self._post("/api/divination/qimen", {"question": QIMEN_QUESTION},
                                     cookie=self.primary), 503, "engine_timeout")
        self.assertIn("超时", j["error"]["message"])
        err2 = kit.DivinationKitError("bad json", code="engine_bad_json", status=503)
        with mock.patch.object(kit, "cast_liuyao", side_effect=err2):
            j2 = self._err(self._post("/api/divination/liuyao", {
                "question": QUESTION, "method": "manual", "lines": LINES,
            }, cookie=self.primary), 503, "engine_bad_json")
        self.assertIn("数据格式异常", j2["error"]["message"])
        self.assertEqual(self._history()["total"], 0)


if __name__ == "__main__":
    unittest.main()
