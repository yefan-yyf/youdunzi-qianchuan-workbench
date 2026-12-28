# -*- coding: utf-8 -*-
"""divination 奇门（compute_qimen）golden 与历法边界测试（完全离线）。

运行：python3 -B qc_board/tests/test_divination_qimen.py -v
      （或 python3 -B -m unittest qc_board.tests.test_divination_qimen -v）

覆盖（§3.4 / §4.5 / T-QM-01~03）：
  · golden 2026-12-27 12:00 阳遁四局下元：四柱、旬首/旬空、九宫天地盘/星/门/神、值符值使、马星。
  · 立春前后：2024-02-04 16:00（交节前，大寒阳遁3上元，值符天任/值使生门落中5 → needs_expert_review）
    与 17:00（交节后，立春阳遁8上元）。
  · 夏至后 2024-06-21 05:00 阴遁三局中元。
  · 23:00 换日：2026-12-27 22:59 vs 23:00（时柱丁亥→戊子，日柱乙亥→丙子，值符天心坎1→巽4，
    值使开门离9→坎1）。
  · 输出结构：schema/kind/engine_version/created_at/canonical/display；value.zhi_fu/zhi_shi、
    policy、ma_xing、xun、ju 字段齐全；中5 宫门/神为 None。
"""
import unittest

from qc_board.divination import (DivinationError, compute_qimen)


class TestQimenGolden(unittest.TestCase):
    """2026-12-27 12:00 拆补阳遁四局下元（规则底稿 §3.4 golden）。"""

    def setUp(self):
        self.art = compute_qimen("本直播计划收益如何？", local_datetime="2026-12-27 12:00")
        self.c = self.art["canonical"]

    def test_wrapper(self):
        self.assertEqual(self.art["schema"], "qc.divination/1")
        self.assertEqual(self.art["kind"], "qimen")
        self.assertEqual(self.art["engine_version"], "rules-0.2.0")
        self.assertEqual(self.art["created_at"], "2026-12-27T12:00:00+08:00")
        self.assertEqual(self.art["question"], "本直播计划收益如何？")
        self.assertIn("title", self.art["display"])
        self.assertTrue(self.art["display"]["sections"])

    def test_ju(self):
        ju = self.c["ju"]
        self.assertEqual(ju["dun"], "yang")
        self.assertEqual(ju["dun_label"], "阳遁")
        self.assertEqual(ju["number"], 4)
        self.assertEqual(ju["yuan"], "xia")
        self.assertEqual(ju["yuan_label"], "下元")
        self.assertEqual(ju["method"], "chaibu")
        self.assertEqual(ju["name"], "阳遁四局下元")

    def test_pillars_and_xun(self):
        cal = self.c["calendar"]
        self.assertEqual(cal["year_pillar"], "丙午")
        self.assertEqual(cal["month_pillar"], "庚子")
        self.assertEqual(cal["day_pillar"], "乙亥")
        self.assertEqual(cal["hour_pillar"], "壬午")
        xun = self.c["xun"]
        self.assertEqual(xun["xun_shou"], "甲戌")
        self.assertEqual(xun["hidden_instrument"], "己")
        self.assertEqual(xun["day_xun_kong"], ["申", "酉"])
        self.assertEqual(xun["hour_xun_kong"], ["申", "酉"])

    def test_value(self):
        v = self.c["value"]
        self.assertEqual(v["zhi_fu"]["star"], "天禽")
        self.assertEqual(v["zhi_fu"]["original_palace"], "中5")
        self.assertEqual(v["zhi_fu"]["landing_palace"], "艮8")
        self.assertEqual(v["zhi_fu"]["by_hour_stem"], "壬")
        self.assertEqual(v["zhi_shi"]["door"], "死门")
        self.assertEqual(v["zhi_shi"]["original_palace"], "中5")
        self.assertEqual(v["zhi_shi"]["landing_palace"], "巽4")
        self.assertIs(v["needs_expert_review"], False)
        self.assertEqual(v["policy"]["zhong5"], "tianqin_with_tianrui_at_kun2")
        self.assertEqual(v["policy"]["eight_gods_naming"], "qian_que_yang_bai_hu_yin")

    def test_palaces(self):
        by_no = {p["no"]: p for p in self.c["palaces"]}
        self.assertEqual(len(by_no), 9)
        # 地盘
        expect_earth = {1: "丁", 2: "丙", 3: "乙", 4: "戊", 5: "己", 6: "庚", 7: "辛", 8: "壬", 9: "癸"}
        self.assertEqual({k: by_no[k]["earth_stem"] for k in by_no}, expect_earth)
        # 天盘（禽处双干）
        self.assertEqual(by_no[1]["sky_stems"], ["癸"])
        self.assertEqual(by_no[8]["sky_stems"], ["丙", "己"])
        # 星（中5无星；8宫天禽+天芮）
        self.assertEqual(by_no[1]["star"], ["天英"])
        self.assertEqual(by_no[8]["star"], ["天禽", "天芮"])
        self.assertEqual(by_no[5]["star"], [])
        # 门（中5无门）
        expect_doors = {1: "伤门", 2: "开门", 3: "景门", 4: "死门", 5: None,
                        6: "生门", 7: "休门", 8: "杜门", 9: "惊门"}
        self.assertEqual({k: by_no[k]["door"] for k in by_no}, expect_doors)
        # 神（中5无神）
        expect_gods = {1: "九天", 2: "勾陈", 3: "螣蛇", 4: "太阴", 5: None,
                       6: "九地", 7: "朱雀", 8: "值符", 9: "六合"}
        self.assertEqual({k: by_no[k]["deity"] for k in by_no}, expect_gods)
        # flags
        self.assertIn("值符落宫", by_no[8]["flags"])
        self.assertIn("值使落宫", by_no[4]["flags"])
        self.assertIn("天禽寄坤2", by_no[5]["flags"])
        self.assertIn("禽芮同宫", by_no[8]["flags"])

    def test_ma_xing(self):
        mx = self.c["ma_xing"]
        self.assertEqual(mx["branch"], "巳")
        self.assertEqual(mx["palace"], "巽4")

    def test_tendency_none(self):
        self.assertIsNone(self.c["tendency"])  # 奇门 v1 不出倾向


class TestQimenBoundaries(unittest.TestCase):
    def test_lichun_boundary_16h(self):
        """交节前 16:00：大寒 阳遁3上元；值符天任/值使生门落中5 → needs_expert_review。"""
        art = compute_qimen("测试", local_datetime="2024-02-04 16:00")
        c = art["canonical"]
        self.assertEqual(c["calendar"]["year_pillar"], "癸卯")
        self.assertEqual(c["calendar"]["month_pillar"], "乙丑")
        self.assertEqual(c["calendar"]["day_pillar"], "戊戌")
        self.assertEqual(c["calendar"]["hour_pillar"], "庚申")
        ju, v = c["ju"], c["value"]
        self.assertEqual((ju["dun"], ju["number"], ju["yuan"]), ("yang", 3, "shang"))
        self.assertEqual(v["zhi_fu"]["star"], "天任")
        self.assertEqual(v["zhi_fu"]["landing_palace"], "中5")
        self.assertEqual(v["zhi_shi"]["door"], "生门")
        self.assertEqual(v["zhi_shi"]["landing_palace"], "中5")
        self.assertIs(v["needs_expert_review"], True)
        self.assertIn("需要专家复核", art["display"]["title"])

    def test_lichun_boundary_17h(self):
        """交节后 17:00：立春 阳遁8上元。"""
        art = compute_qimen("测试", local_datetime="2024-02-04 17:00")
        c = art["canonical"]
        self.assertEqual(c["calendar"]["year_pillar"], "甲辰")
        self.assertEqual(c["calendar"]["month_pillar"], "丙寅")
        ju = c["ju"]
        self.assertEqual((ju["dun"], ju["number"], ju["yuan"]), ("yang", 8, "shang"))
        self.assertEqual(c["value"]["needs_expert_review"], False)

    def test_xiazhi_after_0500(self):
        """夏至后：阴遁3中元。"""
        art = compute_qimen("测试", local_datetime="2024-06-21 05:00")
        c = art["canonical"]
        self.assertEqual(c["calendar"]["day_pillar"], "丙辰")
        self.assertEqual(c["calendar"]["hour_pillar"], "辛卯")
        ju, v = c["ju"], c["value"]
        self.assertEqual((ju["dun"], ju["number"], ju["yuan"]), ("yin", 3, "zhong"))
        self.assertEqual(v["zhi_fu"]["star"], "天蓬")
        self.assertEqual(v["zhi_fu"]["landing_palace"], "离9")
        self.assertEqual(v["zhi_shi"]["door"], "休门")
        self.assertEqual(v["zhi_shi"]["landing_palace"], "震3")

    def test_2330_rollover(self):
        """23:00 子初换日：22:59 vs 23:00 四柱与值符值使对照。"""
        before = compute_qimen("测试", local_datetime="2026-12-27 22:59")
        after = compute_qimen("测试", local_datetime="2026-12-27 23:00")
        cb, ca = before["canonical"], after["canonical"]
        self.assertEqual(cb["calendar"]["day_pillar"], "乙亥")
        self.assertEqual(ca["calendar"]["day_pillar"], "丙子")
        self.assertEqual(cb["calendar"]["hour_pillar"], "丁亥")
        self.assertEqual(ca["calendar"]["hour_pillar"], "戊子")
        self.assertEqual(cb["xun"]["xun_shou"], "甲申")
        self.assertEqual(ca["xun"]["xun_shou"], "甲申")
        self.assertEqual(cb["xun"]["hour_xun_kong"], ["午", "未"])
        self.assertEqual(ca["xun"]["hour_xun_kong"], ["午", "未"])
        self.assertEqual(cb["value"]["zhi_fu"]["landing_palace"], "坎1")
        self.assertEqual(ca["value"]["zhi_fu"]["landing_palace"], "巽4")
        self.assertEqual(cb["value"]["zhi_shi"]["landing_palace"], "离9")
        self.assertEqual(ca["value"]["zhi_shi"]["landing_palace"], "坎1")

    def test_datetime_formats(self):
        iso = compute_qimen("测试", local_datetime="2026-12-27T12:00:00")
        plain = compute_qimen("测试", local_datetime="2026-12-27 12:00")
        self.assertEqual(iso["canonical"]["calendar"]["hour_pillar"],
                         plain["canonical"]["calendar"]["hour_pillar"])

    def test_invalid_datetime(self):
        with self.assertRaises(DivinationError) as cm:
            compute_qimen("测试", local_datetime="2026-02-30 12:00")
        self.assertIn(cm.exception.code, ("bad_datetime", "bad_request"))
        with self.assertRaises(DivinationError):
            compute_qimen("测试", local_datetime="not-a-date")

    def test_rules_versions(self):
        c = compute_qimen("测试", local_datetime="2024-06-21 05:00")["canonical"]
        rv = c["rule_versions"]
        self.assertEqual(rv["calendar"], "lunar-python==1.5.0")
        self.assertEqual(rv["qimen_rules"], "QM-1.0.0")
        self.assertEqual(rv["engine"], "rules-0.2.0")


if __name__ == "__main__":
    unittest.main()